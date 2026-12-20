"""A 2D time series stored as one single-page grey TIFF per time point, as ONE array with a t axis (tyx).

The files are the members of a zip that a glob names (`<zip url>::<folder>/image-*.tif`), or plain urls. The
frames are ordered by the one number in which the names differ (image-0002 before image-0010), never by name as
text. A label names its raw's files with `params.frames_of` and then presents exactly the frames whose numbers
the raw has, in the raw's order, so frame i of the label is the file with the number of the raw's frame i.

Opening reads the zip's directory and the first IFD of the FIRST file only (a deflated member is inflated from
the zip no further than its head). `read` takes one frame (`t` is an index), opens that frame's file alone and
decodes only the strips or tiles under the region. See README.md.
"""
import json
import operator
import re
import struct
import zlib
from collections import OrderedDict
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-frame-files-tyx-i1383"
HEAD = 1 << 18          # inflated bytes of a deflated member read at open: its header and first IFD
HELD = 2                # frame files kept open
NAMED = 40              # names or numbers in an error before it is cut
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
CENTIMETER = 3          # ResolutionUnit: pixels per centimetre (2 is the inch of a print size, no calibration)
UNREADABLE = (tifffile.TiffFileError, struct.error, ValueError, IndexError, OSError, TypeError, AttributeError,
              KeyError)


def _split(url: str) -> tuple[str, str | None]:
    container, sep, member = url.partition("::")
    return container, (member if sep else None)


def _name(url: str) -> str:
    container, member = _split(url)
    return member if member is not None else container


def _cut(items: list) -> str:
    return ", ".join(str(i) for i in items[:NAMED]) + (f", ... ({len(items)} in all)" if len(items) > NAMED else "")


def _series(names: list[str]) -> str:
    """Names as the series they form: each with the numbers of its file name written #, and how many files
    have it. Folders are kept as they are spelled."""
    counts: dict[str, int] = {}
    for name in names:
        folder, sep, file = name.rpartition("/")
        pattern = folder + sep + re.sub(r"\d+", "#", file)
        counts[pattern] = counts.get(pattern, 0) + 1
    return _cut([f"{pattern} ({n} file{'s' if n != 1 else ''})" for pattern, n in sorted(counts.items())])


def _expand(io: IO, urls: list[str]) -> list[str]:
    """The files the urls stand for. A glob that matches nothing is answered with what its container holds."""
    found: list[str] = []
    for url in urls:
        try:
            found += io.expand(url)
        except ValueError as e:
            try:
                names = [n for n in io.list(_split(url)[0]) if not n.endswith("/")]
            except Exception:
                raise e from None
            raise ValueError(f"{e}. It holds, file numbers written #: {_series(names)}") from None
    return found


# ------------------------------------------------------------------------------------- the order of the frames

def _numbered(urls: list[str], what: str) -> tuple[list[str], list[int] | None]:
    """The frame files in the order they were taken, and their numbers: sorted by the one number in which their
    urls differ (`image-0007.tif` is 7). One file alone has no number to differ in (None). Files whose names
    differ in anything else say no order, and are refused."""
    if not urls:
        raise ValueError(f"{what} names no file")
    if len(urls) == 1:
        return list(urls), None
    parts = [re.split(r"(\d+)", url) for url in urls]
    names = [_name(url) for url in urls]
    if any(part[0::2] != parts[0][0::2] for part in parts):
        raise ValueError(f"{NAME} orders frame files by the one number in which their names differ, and the "
                         f"{len(urls)} files of {what} differ in more than numbers. They are, file numbers written #: "
                         f"{_series(names)}. Name the files of ONE series (a narrower glob, one folder); each "
                         "other series is its own array")
    varying = [i for i in range(1, len(parts[0]), 2) if len({int(part[i]) for part in parts}) > 1]
    if len(varying) != 1:
        raise ValueError(f"{NAME} orders frame files by the one number in which their names differ, and the "
                         f"{len(urls)} files of {what} differ in {len(varying)} numbers: {_cut(names)}. With two "
                         "numbers (a position and a time point, two zips) name the files of ONE series; names "
                         "that differ only in leading zeros name no order")
    numbers = [int(part[varying[0]]) for part in parts]
    order = sorted(range(len(urls)), key=numbers.__getitem__)
    numbers = [numbers[i] for i in order]
    twice = sorted({a for a, b in zip(numbers, numbers[1:]) if a == b})
    if twice:
        raise ValueError(f"{what}: more than one file has the frame number {_cut(twice)} (names that differ in "
                         f"leading zeros only): {_cut(names)}")
    return [urls[i] for i in order], numbers


def _check_run(numbers: list[int] | None, what: str) -> None:
    """A series named by itself has a frame for every number of a run with one step. Numbers with gaps of
    different lengths leave frame i unsaid, and the series is not presented."""
    if numbers is None:
        return
    steps = {b - a for a, b in zip(numbers, numbers[1:])}
    if len(steps) > 1:
        step = min(steps)
        missing = sorted(set(range(numbers[0], numbers[-1], step)) - set(numbers))
        raise ValueError(f"{what}: the frame numbers run {numbers[0]}..{numbers[-1]} in steps of {step}, and "
                         f"{len(missing)} of them have no file: {_cut(missing)}. Frame i would not be time point "
                         "i of the series, so it is not presented; name a run of files without gaps")


def _frames(io: IO, urls: list[str], frames_of: object) -> tuple[list[str], list[int] | None, list[int]]:
    """The files to present, in frame order, with their numbers, and the numbers of files left out. Without
    `frames_of`: every file. With it: for each frame number of that other series, in its order, the file here
    that has the number; a number without a file here is refused, a file here without a frame there left out."""
    mine, numbers = _numbered(urls, "the urls")
    if frames_of is None:
        _check_run(numbers, "the urls")
        return mine, numbers, []
    globs = [frames_of] if isinstance(frames_of, str) else frames_of
    if not isinstance(globs, list) or not globs or not all(isinstance(g, str) and g for g in globs):
        raise ValueError(f"params.frames_of {frames_of!r}: it takes the urls of the series whose frames this one "
                         "follows, as the binding writes them for that array: one url (a zip member glob such as "
                         "'<zip url>::<folder>/image-*.tif') or a list of urls")
    _, theirs = _numbered(_expand(io, globs), "params.frames_of")
    _check_run(theirs, "params.frames_of")
    if theirs is None or numbers is None:
        if theirs is None and numbers is None:
            return mine, None, []       # one file each: the one frame of both
        raise ValueError(f"params.frames_of names {1 if theirs is None else len(theirs)} file(s) and the urls "
                         f"{len(mine)}: a single file has no frame number in its name, so which frame it is "
                         "cannot be told. Name the same series in both")
    by_number = dict(zip(numbers, mine))
    missing = [n for n in theirs if n not in by_number]
    if missing:
        raise ValueError(f"params.frames_of has {len(theirs)} frames, numbered {theirs[0]}..{theirs[-1]}, and "
                         f"{len(missing)} of them have no file among the urls (numbered {numbers[0]}.."
                         f"{numbers[-1]}, {len(numbers)} files): {_cut(missing)}. Frame i of this array could "
                         "not be frame i of that one, so it is not presented. If the two series count their "
                         "frames differently, the names do not say which belong together")
    return [by_number[n] for n in theirs], list(theirs), sorted(set(numbers) - set(theirs))


# ---------------------------------------------------------------------------------------------- one frame file

def _head(io: IO, url: str) -> tuple[BinaryIO | None, bool]:
    """The start of a frame file without its pixels, where the container allows, and whether a read of the file
    has to take it whole. A plain url or a stored member is a range file. A deflated member is inflated from the
    zip, read by range, only as far as HEAD bytes; None where that cannot be done (the file is then fetched)."""
    try:
        return io.open(url), False
    except NeedsFetch:
        zip_url, member = _split(url)
        if member is None:
            return None, True
        try:
            with ZipFile(io.open(zip_url)) as z, z.open(member) as inflated:
                head = inflated.read(HEAD)
        except (NeedsFetch, BadZipFile, NotImplementedError, KeyError, OSError, zlib.error):
            return None, True
        return (BytesIO(head) if _ifd_within(head) else None), True


def _ifd_within(head: bytes) -> bool:
    """Whether the first IFD of a TIFF starts within these first bytes of it, with room for its tags. libtiff
    and MATLAB write the IFD behind the pixels: such a file is opened whole."""
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or len(head) < 16:
        return False
    version = struct.unpack(order + "H", head[2:4])[0]
    if version == 42:
        offset = struct.unpack(order + "I", head[4:8])[0]
    elif version == 43:
        offset = struct.unpack(order + "Q", head[8:16])[0]
    else:
        return False
    return len(head) < HEAD or offset + (1 << 14) <= len(head)      # a file shorter than HEAD is here whole


def _facts(tif: tifffile.TiffFile) -> dict:
    """What the first IFD says, as plain data."""
    page = tif.pages[0]
    tags = page.tags
    unit = tags["ResolutionUnit"].value if "ResolutionUnit" in tags else None
    return {"shape": tuple(int(n) for n in page.shape), "axes": page.axes, "description": page.description or "",
            "dtype": None if page.dtype is None else np.dtype(page.dtype).newbyteorder("="),
            "imagej": (tif.imagej_metadata or {}) if page.is_imagej else None,
            "orientation": int(tags["Orientation"].value) if "Orientation" in tags else 1,
            "unit": None if unit is None else int(unit),
            "resolution": {tag: tags[tag].value for tag in ("YResolution", "XResolution") if tag in tags},
            "by_region": _is_plain(page) or len(page.dataoffsets) > 1}


def _check_facts(facts: dict, name: str) -> None:
    """A frame file is one grey page [y, x] whose rows run top to bottom."""
    if facts["dtype"] is None or len(facts["shape"]) != 2:
        raise ValueError(f"{name}: its first page is {facts['dtype']} {list(facts['shape'])} (tifffile axes "
                         f"{facts['axes']!r}); {NAME} reads one grey page [y, x] per frame file, not colour or "
                         "sample planes")
    if facts["orientation"] != 1:
        raise ValueError(f"{name}: its Orientation tag is {facts['orientation']}, and {NAME} reads pages stored "
                         "top row first, left column first (1)")
    imagej, pages = facts["imagej"], None
    if imagej is not None:
        pages = int(imagej.get("images", 1))
    else:
        try:
            shape = json.loads(facts["description"])["shape"]
            pages = int(np.prod(shape[:-2])) if list(shape[-2:]) == list(facts["shape"]) else None
        except (ValueError, TypeError, KeyError, IndexError):
            pages = None            # no description that counts pages: they are counted when the file is read
    if pages is not None and pages != 1:
        raise ValueError(f"{name}: its description ({facts['description'].strip()[:120]!r}) says the file holds "
                         f"{pages} pages; a frame file of {NAME} is ONE page [y, x] (a 2D time series, tyx). A "
                         "stack or a movie per file is another reader's layout")


def _voxel_size(facts: dict) -> dict[str, float] | None:
    """From X/YResolution where the file gives them a unit of length: ImageJ's `unit`, or pixels per centimetre.
    A resolution without a unit (tifffile's 1/1) or per inch (a print size) is not a voxel size."""
    imagej = facts["imagej"]
    if imagej is not None and imagej.get("unit") in NM:
        scale = NM[imagej["unit"]]
    elif facts["unit"] == CENTIMETER:
        scale = 1e7
    else:
        return None
    out = {}
    for axis, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = facts["resolution"].get(tag, (0, 0))
        if num and den:
            out[axis] = den / num * scale
    return out or None


def _is_plain(page: tifffile.TiffPage) -> bool:
    """Whether the page's rows lie in the file one after the other, uncompressed: any row is then a byte range."""
    return bool(int(page.compression) == 1 and page.is_contiguous and not page.is_tiled and page.predictor == 1
                and page.fillorder == 1 and page.samplesperpixel == 1 and page.dtype is not None
                and page.bitspersample == np.dtype(page.dtype).itemsize * 8)


def _span(sel: int | slice, n: int, axis: str) -> tuple[int, int, int | slice]:
    """The rows (or columns) [lo, hi) that a selection touches, and the selection within them."""
    if isinstance(sel, slice):
        r = range(n)[sel]
        if len(r) == 0:
            return 0, 0, slice(0, 0)
        lo = min(r[0], r[-1])
        last = r[-1] - lo + (1 if r.step > 0 else -1)
        return lo, max(r[0], r[-1]) + 1, slice(r[0] - lo, None if last < 0 else last, r.step)
    try:
        i = range(n)[operator.index(sel)]       # IndexError when out of range, like numpy
    except TypeError:
        raise ValueError(f"region[{axis!r}] takes an index or a slice, got {sel!r}") from None
    return i, i + 1, 0


class _FrameFiles:
    """Single-page frame files as one array: t, y, x."""

    def __init__(self, io: IO, urls: list[str], numbers: list[int] | None, unpaired: list[int]) -> None:
        self._io, self._urls = io, urls
        self.numbers: list[int] = list(range(len(urls))) if numbers is None else numbers    # frame t's number
        self.unpaired: list[int] = unpaired     # numbers of files left out: params.frames_of has no such frame
        self._open: OrderedDict[int, tifffile.TiffFile] = OrderedDict()
        head, whole = _head(io, urls[0])
        facts = None
        if head is not None:
            try:
                with tifffile.TiffFile(head) as tif:
                    facts = _facts(tif)
            except UNREADABLE:
                facts = None        # the first IFD is not in the head of the file: the file is opened whole
        if facts is None:
            facts = _facts(self._file(0))
        _check_facts(facts, self._label(0))
        self._page_shape: tuple[int, int] = facts["shape"]
        self.dtype: np.dtype = facts["dtype"]
        self.axes: str = "tyx"
        self.shape: tuple[int, ...] = (len(urls), *self._page_shape)
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(facts)
        # a deflated member is taken whole: a box costs its frame's file. A file read by range costs the strips
        # or tiles under the box, unless its page is one compressed strip
        self.access: str = "chunk" if not whole and facts["by_region"] else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the files' handles go with the array
        for tif in getattr(self, "_open", {}).values():
            try:
                tif.close()
            except Exception:
                pass

    def _label(self, t: int) -> str:
        return f"frame {t} ({_name(self._urls[t])})"

    def _file(self, t: int) -> tifffile.TiffFile:
        """Frame t's file, opened: by range where the container allows, else fetched whole (a deflated member)."""
        if t in self._open:
            self._open.move_to_end(t)
            return self._open[t]
        url = self._urls[t]
        try:
            try:
                tif = tifffile.TiffFile(self._io.open(url))
            except NeedsFetch:
                tif = tifffile.TiffFile(self._io.fetch(url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self._label(t)} is not a TIFF that tifffile can open: {e}") from e
        self._open[t] = tif
        while len(self._open) > HELD:
            self._open.popitem(last=False)[1].close()
        return tif

    def _page(self, t: int) -> tuple[tifffile.TiffFile, tifffile.TiffPage]:
        """Frame t's one page, checked against the first frame's."""
        tif = self._file(t)
        if len(tif.pages) != 1:
            raise ValueError(f"{self._label(t)} holds {len(tif.pages)} pages; a frame file of {NAME} is ONE page "
                             "[y, x]. A stack or a movie per file is another reader's layout")
        page = tif.pages[0]
        orientation = int(page.tags["Orientation"].value) if "Orientation" in page.tags else 1
        got = (tuple(page.shape), None if page.dtype is None else np.dtype(page.dtype).newbyteorder("="), orientation)
        if got != (self._page_shape, self.dtype, 1):
            raise ValueError(f"{self._label(t)}: its page is {got[1]} {list(got[0])}, orientation {got[2]}, and "
                             f"the first frame's is {self.dtype} {list(self._page_shape)}, orientation 1: the "
                             "files are not frames of one series")
        return tif, page

    def _box(self, t: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows [y0, y1) and columns [x0, x1) of frame t, reading and decoding only what lies under them."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if out.size == 0:
            return out
        tif, page = self._page(t)
        height, width = self._page_shape
        fh = tif.filehandle
        if _is_plain(page):         # uncompressed rows, one after the other: the rows asked for are a byte range
            stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
            row = width * stored.itemsize
            fh.seek(page.dataoffsets[0] + y0 * row)
            data = fh.read((y1 - y0) * row)
            if len(data) != (y1 - y0) * row:
                raise ValueError(f"{self._label(t)} ends before row {y1} of its page")
            out[:] = np.frombuffer(data, stored).reshape(y1 - y0, width)[:, x0:x1]
            return out
        if page.is_tiled:
            seg_h, seg_w = int(page.tilelength), int(page.tilewidth)
        else:
            seg_h, seg_w = min(int(page.rowsperstrip or height), height), width
        across, down = -(-width // seg_w), -(-height // seg_h)
        if len(page.dataoffsets) != across * down:      # a layout of segments this does not follow: tifffile's
            return np.asarray(page.asarray()[y0:y1, x0:x1]).astype(self.dtype, copy=False)
        for r in range(y0 // seg_h, (y1 - 1) // seg_h + 1):
            for c in range(x0 // seg_w, (x1 - 1) // seg_w + 1):
                i = r * across + c
                if not page.databytecounts[i]:
                    continue                            # a segment that was never written reads as zeros
                fh.seek(page.dataoffsets[i])
                seg = page.decode(fh.read(page.databytecounts[i]), i)[0]
                if seg is None:
                    continue
                seg = seg.reshape(seg.shape[-3], seg.shape[-2])     # (depth 1, rows, columns, samples 1)
                top, left = r * seg_h, c * seg_w
                a, b = max(y0, top), min(y1, top + seg.shape[0])
                p, q = max(x0, left), min(x1, left + seg.shape[1])
                out[a - y0:b - y0, p - x0:q - x0] = seg[a - top:b - top, p - left:q - left]
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise KeyError(f"region names {unknown}, and the array's axes are {self.axes!r}")
        frames = self.shape[0]
        t = region.get("t", 0 if frames == 1 else None)
        if isinstance(t, (bool, slice)) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a region names one frame: t takes an index 0..{frames - 1}, got {t!r}")
        t = range(frames)[int(t)]       # IndexError when out of range, like numpy
        y0, y1, rows = _span(region.get("y", slice(None)), self._page_shape[0], "y")
        x0, x1, cols = _span(region.get("x", slice(None)), self._page_shape[1], "x")
        return np.array(self._box(t, y0, y1, x0, x1)[rows, cols])     # a copy: contiguous, 0-d for two indexes


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"{NAME} needs urls: the TIFF frame files of one series, as a zip member glob "
                         "('<zip url>::<folder>/image-*.tif') or the files' urls")
    ordered, numbers, unpaired = _frames(io, _expand(io, list(src.urls)), src.params.get("frames_of"))
    return _FrameFiles(io, ordered, numbers, unpaired)
