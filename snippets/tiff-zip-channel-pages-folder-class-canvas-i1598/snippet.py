"""Multi-page grey TIFF members of one zip at a plain URL, of differing height and width: one file per z plane
with the pages of a file as its channels (zcyx) on a canvas, and the class that each file's folder stands for as
a label on the same planes (zyx). Written for zips of very many small stacks (18,362 two-page ROIs in 373 MB):
open reads the zip's directory and one member, never one request per matched member, and a plane costs its own
member when it is read.

urls: the zip's plain url (no `::`). params.glob chooses the members by their full names (`*` also crosses
`/`), in the order of those names with digit runs as numbers; file k is plane k of the raw and of the label.

- without params.classes: zcyx, the files' dtype; plane k is the pages of file k, unchanged, at the top left of a
  canvas of params.canvas [height, width], 0 beyond them.
- with params.classes ({folder name: id 1..255}): zyx uint8; plane k is the id of the folder directly above
  file k over the file's own height x width, 0 beyond.

Both arrays come from the same list of members, the same parse of a file's header and the same place on the
canvas, so a label lies where its picture does. The sizes are not read at open: the member with the longest
unpacked length is, and a file larger than the canvas raises with its name and size when its plane is read.
"""
from __future__ import annotations

import re
import zipfile
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]
Stack = tuple[int, int, int, np.dtype, np.ndarray | None]      # pages, height, width, dtype, pixels (pages, h, w)

ENDINGS = (".tif", ".tiff")     # what a matched member must be named as (any case): open looks into one file only
MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")    # classic TIFF and BigTIFF, either byte order
DTYPES = ("uint8", "uint16", "uint32", "int8", "int16", "int32", "float32", "float64")
PAGE_AXES = "QIC"               # tifffile's letters for a leading axis that is unnamed (Q, I) or channels (C)
SHOWN = 40                      # folders or sizes listed in an error
NAMED = 5                       # member names quoted in an error
SAMPLE = 24                     # members measured for the error of a missing canvas: about 1 MiB fetched for each
SLACK = 1024                    # allowed for a local header's extra field, whose length the directory does not give


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (roi2 before roi10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not a picture."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _ending(name: str) -> str:
    base = name.rpartition("/")[2]
    return base[base.rfind("."):] if "." in base else "(none)"


def _folder(name: str) -> str:
    """The name of the folder directly above a member: its class."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _counted(count: dict[str, int], shown: int = SHOWN) -> str:
    """'name' (n), ... in natural order, cut after `shown`."""
    items = sorted(count.items(), key=lambda kv: _natural(kv[0]))
    return ", ".join(f"{k!r} ({n})" for k, n in items[:shown]) + \
        (f" and {len(items) - shown} more" if len(items) > shown else "")


def _quoted(names: list[str]) -> str:
    return ", ".join(map(repr, names[:NAMED])) + (", ..." if len(names) > NAMED else "")


def _tally(names: list[str]) -> dict[str, int]:
    count: dict[str, int] = {}
    for name in names:
        count[name] = count.get(name, 0) + 1
    return count


def _offer(files: list[zipfile.ZipInfo]) -> str:
    """What the zip holds, for an error: its folders as globs with their file counts, the globs that span the
    folders of one parent, and the endings of the names."""
    folders = _tally([i.filename.rpartition("/")[0] for i in files])
    if not folders:
        return "the zip has no file members"
    parents: dict[str, set[str]] = {}
    for folder in folders:
        if folder:
            parents.setdefault(folder.rpartition("/")[0], set()).add(folder)
    spans = {(p + "/" if p else "") + "*": sum(folders[f] for f in inside)
             for p, inside in parents.items() if len(inside) > 1}
    return (f"the zip's {len(files)} files lie in {len(folders)} folder{'s' if len(folders) > 1 else ''}: "
            + _counted({(f + "/" if f else "") + "*": n for f, n in folders.items()})
            + ("; a glob that spans the folders of one parent: " + _counted(spans) if spans else "")
            + "; the names end in " + _counted(_tally([_ending(i.filename) for i in files]), 12))


def _matching(url: str, files: list[zipfile.ZipInfo], patterns: object, count: object) -> list[zipfile.ZipInfo]:
    """The members that params.glob names (a glob whose `*` also crosses `/`, one full name, or a list of
    them), in the order of their full names. Every one must be named as a TIFF file; params.count, when given,
    is how many there must be."""
    globs = [patterns] if isinstance(patterns, str) else patterns
    if not (isinstance(globs, list) and globs and all(isinstance(g, str) and g for g in globs)):
        raise ValueError(f"{url}: set params.glob to a glob over the full member names of the zip (fnmatch syntax, "
                         f"case-sensitive, * also crosses /) such as 'data/*/*.tif', to one member's full name, or "
                         f"to a list of them; got {patterns!r}. {_offer(files)}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"{url}: params.count is the number of members params.glob must match, a whole number "
                         f"from 1; got {count!r}")
    found = sorted((i for i in files if any(i.filename == g or (fnmatchcase(i.filename, g)
                                                                 and not _sidecar(i.filename)) for g in globs)),
                   key=lambda i: _natural(i.filename))
    if not found:
        raise ValueError(f"{url}: no member matches params.glob {patterns!r}; {_offer(files)}")
    for a, b in zip(found, found[1:]):
        if a.filename == b.filename:
            raise ValueError(f"{url}: params.glob {patterns!r} matches the member name {a.filename!r}, which the "
                             "zip holds twice")
    others = [i.filename for i in found if not i.filename.lower().endswith(ENDINGS)]
    if others:
        raise ValueError(f"{url}: {len(others)} of the {len(found)} members that params.glob {patterns!r} matches "
                         f"are not named as TIFF files ({_quoted(others)}). The matched names end in "
                         f"{_counted(_tally([_ending(i.filename) for i in found]))}; this snippet takes the endings "
                         f"{', '.join(ENDINGS)} in any case and does not look into every file at open. Give "
                         "params.glob as the glob of the TIFF files, such as 'data/*/*.tif'")
    locked = [i.filename for i in found if i.flag_bits & 1]
    if locked:
        raise ValueError(f"{url}: {len(locked)} of the matched members are encrypted ({_quoted(locked)}); not read")
    if count is not None and count != len(found):
        folders = _tally([i.filename.rpartition("/")[0] + "/*" for i in found])
        raise ValueError(f"{url}: params.glob {patterns!r} matches {len(found)} members and params.count says "
                         f"{count}. The matched members lie in: {_counted(folders)}")
    return found


def _class_ids(url: str, matched: list[zipfile.ZipInfo], classes: object) -> list[int]:
    """The id that params.classes gives the folder directly above each member."""
    loose = [i.filename for i in matched if "/" not in i.filename]
    if loose:
        raise ValueError(f"{url}: {len(loose)} of the {len(matched)} members that params.glob matches lie in no "
                         f"folder, so they have no class ({_quoted(loose)}). Narrow params.glob to the files in "
                         "class folders")
    count = _tally([_folder(i.filename) for i in matched])
    lie = (f"The {len(matched)} members that params.glob matches lie in these folders (the name of the folder "
           f"directly above a file is its class): {_counted(count)}")
    ids: dict[str, int] = {}
    fits = isinstance(classes, dict) and bool(classes)
    for k, v in classes.items() if fits else ():
        # a folder named by a number ('0', '1', '2') comes from YAML as an int unless it is quoted: both name it
        if (not isinstance(k, (str, int)) or isinstance(k, bool) or not isinstance(v, int) or isinstance(v, bool)
                or not 1 <= v <= 255 or str(k) in ids):
            fits = False
            break
        ids[str(k)] = v
    if not fits:
        raise ValueError(f"{url}: params.classes must map folder names to class ids from 1 to 255 (0 is 'no "
                         f"class'), each folder once, such as {{'fused': 1, 'rejected': 2}}; got {classes!r}. {lie}")
    missing = {k: n for k, n in count.items() if k not in ids}
    if missing:
        raise ValueError(f"{url}: params.classes names no id for the folder{'s' if len(missing) > 1 else ''} "
                         f"{_counted(missing)}; it names {sorted(ids)}. {lie}. Give every folder an id in "
                         "params.classes, or narrow params.glob to the folders that are classes")
    return [ids[_folder(i.filename)] for i in matched]


class _Window:
    """The zip's file with one run of its bytes held in memory, for zipfile to read through. `io` answers every
    read from whole 1 MiB blocks, and zipfile takes a member in reads of 4 KiB: with the member's bytes held,
    they cost one read of the file. A read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
        self._f.seek(start)
        self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class _Zip:
    """The zip's directory and the bytes of single members, through one seekable file."""

    def __init__(self, f: BinaryIO, url: str):
        self.url = url
        self._f = _Window(f)
        try:
            self._zip = zipfile.ZipFile(self._f)    # zipfile needs seek, tell and read of its file, no more
        except zipfile.BadZipFile as e:
            f.seek(0)
            raise ValueError(f"{url} is not a zip file ({e}; it starts {f.read(8)!r}). urls is the plain url of "
                             "one zip, and params.glob chooses the TIFF members inside it") from e
        self.files = [i for i in self._zip.infolist() if not i.is_dir()]

    def where(self, info: zipfile.ZipInfo) -> str:
        return f"{self.url}::{info.filename}"

    def read(self, info: zipfile.ZipInfo) -> bytes:
        """The member unpacked, checked against the CRC-32 of the zip's directory."""
        start = info.header_offset
        try:
            self._f.hold(start, start + 30 + len(info.filename.encode()) + SLACK + info.compress_size)
            return self._zip.read(info)
        except (zipfile.BadZipFile, NotImplementedError, zlib.error, EOFError) as e:
            raise ValueError(f"{self.where(info)}: the member could not be unpacked from the zip "
                             f"({type(e).__name__}: {e})") from e
        finally:
            self._f.drop()


def _stack(data: bytes, where: str, decode: bool) -> Stack:
    """(pages, height, width, dtype, pixels) of a member that must be a stack of grey pages of one size: a TIFF
    of one series that tifffile reads as YX (one page) or as QYX, IYX or CYX (several), one sample per pixel,
    black as 0. The pixels are decoded with `decode` only, as (pages, height, width) in native byte order, and
    then they are checked to have the stated shape, so that a label lies where its picture does."""
    if data[:4] not in MAGIC:
        raise ValueError(f"{where} is not a TIFF file (its {len(data)} bytes start {data[:8]!r}); params.glob "
                         "must match the TIFF files only")
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            series = tif.series[0]
            axes, shape = series.axes, tuple(int(v) for v in series.shape)
            dtype = np.dtype(series.dtype).newbyteorder("=")
            page = tif.pages[0]
            what = (f"{len(tif.series)} series, the first with tifffile axes {axes!r} and shape {list(shape)}, "
                    f"{page.samplesperpixel} sample{'s' if page.samplesperpixel != 1 else ''} per pixel, {dtype}, "
                    f"photometric {getattr(page.photometric, 'name', page.photometric)}, compression "
                    f"{getattr(page.compression, 'name', page.compression)}")
            grey = (len(tif.series) == 1 and page.samplesperpixel == 1 and int(page.photometric) == 1
                    and dtype.name in DTYPES and min(shape) >= 1
                    and (axes == "YX" or (len(axes) == 3 and axes[0] in PAGE_AXES and axes[1:] == "YX")))
            pixels = np.asarray(series.asarray()) if decode and grey else None
    except MemoryError:
        raise
    except Exception as e:      # tifffile raises its own errors, struct.error and others on a damaged file
        raise ValueError(f"{where}: its TIFF could not be read ({type(e).__name__}: {e})") from e
    if not grey:
        raise ValueError(f"{where} is not a stack of grey pages as this snippet reads it (one series whose pages "
                         "are planes of one size, tifffile axes YX for one page or QYX, IYX or CYX for several, "
                         f"one sample per pixel of {', '.join(DTYPES)}, photometric MINISBLACK): it has {what}. "
                         "The pages of a file are returned as channels, so pages that the file calls Z or T, RGB "
                         "samples and palette pages are not read here. Narrow params.glob to the files that are "
                         "such stacks, or use a snippet for these")
    pages, height, width = (1, *shape) if len(shape) == 2 else shape
    if pixels is not None:
        if pixels.size != pages * height * width:
            raise ValueError(f"{where}: its header states {pages} pages of {height} x {width} pixels (height x "
                             f"width) and its pixels are {' x '.join(map(str, pixels.shape))}; not read")
        pixels = pixels.reshape(pages, height, width).astype(dtype, copy=False)
    return pages, height, width, dtype, pixels


def _said(stack: Stack) -> str:
    return f"{stack[0]} page{'s' if stack[0] != 1 else ''} of {stack[1]} x {stack[2]} {stack[3]}"


def _sizes(z: _Zip, matched: list[zipfile.ZipInfo]) -> str:
    """What a canvas has to hold, for an error. The directory states each member's unpacked length, and an
    uncompressed TIFF is as long as its pixels and a header: one member of each of the largest lengths, and of
    lengths spaced through the rest, is measured here (open otherwise reads one member)."""
    lengths: dict[int, list[zipfile.ZipInfo]] = {}
    for info in matched:
        lengths.setdefault(info.file_size, []).append(info)
    order = sorted(lengths, reverse=True)
    if len(order) > SAMPLE:
        top, rest = order[:SAMPLE // 2], order[SAMPLE // 2:]
        order = top + [rest[k * len(rest) // (SAMPLE - len(top))] for k in range(SAMPLE - len(top))]
    measured = [(_stack(z.read(lengths[n][0]), z.where(lengths[n][0]), False), n) for n in order]
    lines = [f"{_said(s)} ({lengths[n][0].filename!r}; {len(lengths[n])} of {n} bytes)" for s, n in measured]
    height, width = max(s[1] for s, _ in measured), max(s[2] for s, _ in measured)
    which = ("one file of each was measured" if len(order) == len(lengths) else
             f"one file of each of {len(order)} was measured (the {SAMPLE // 2} longest and {len(order) - SAMPLE // 2} "
             "spaced through the rest)")
    return (f"The {len(matched)} members that params.glob matches have {len(lengths)} different unpacked "
            f"length{'s' if len(lengths) != 1 else ''}, and {which}, longest first, as pages of height x width "
            f"and dtype (the file; how many files are that long): {'; '.join(lines)}. The largest measured are "
            f"{height} high and {width} wide, so a canvas of [{height}, {width}] holds every file measured. Files "
            "of one length need not be of one size (a 50 x 55 and a 55 x 50 stack are as long): a file larger "
            "than the canvas raises with its name and size when its plane is read, and the canvas is then raised "
            "to hold it. Where the lengths fall into groups by name, a glob for each group gives each its own "
            "canvas")


def _canvas(z: _Zip, matched: list[zipfile.ZipInfo], canvas: object) -> tuple[int, int]:
    """params.canvas as (height, width); the error of a missing or unfit one measures a few of the files."""
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"{z.url}: set params.canvas to the [height, width] of every plane, at least the largest "
                         f"file's; got {canvas!r}. {_sizes(z, matched)}")
    return canvas[0], canvas[1]


class _Planes:
    """The chosen members as z planes on a canvas, each file at the top left of its plane and 0 beyond it.
    Without `ids`, the pictures: plane k is the pages of file k along c. With `ids`, the label: plane k is ids[k]
    over the height x width that file k's header states. Either way the member is unpacked and its header read
    by the same code, and a file that does not fit the canvas, or differs from the file read at open in its
    number of pages or its dtype, raises. A member is read when a read first asks for its plane; the plane built
    last is kept, so the channels and patches of one plane cost one member."""

    access = "plane"            # a file is one deflated zip member: any region of a plane costs its member whole
    voxel_size_nm = None        # not read: a file's resolution is known only when its plane is read

    def __init__(self, z: _Zip, members: list[zipfile.ZipInfo], canvas: tuple[int, int], ids: list[int] | None,
                 pages: int, dtype: np.dtype, probe: zipfile.ZipInfo):
        self._zip, self._members, self._canvas, self._ids = z, members, canvas, ids
        self._pages, self._stored, self._probe = pages, dtype, probe
        self.axes = "zcyx" if ids is None else "zyx"
        self.shape = (len(members), pages, *canvas) if ids is None else (len(members), *canvas)
        self.dtype = dtype if ids is None else np.dtype(np.uint8)
        self._last: tuple[int, np.ndarray] | None = None

    def _built(self, k: int) -> np.ndarray:
        info = self._members[k]
        where = self._zip.where(info)
        stack = _stack(self._zip.read(info), where, self._ids is None)
        pages, height, width, dtype, pixels = stack
        if height > self._canvas[0] or width > self._canvas[1]:
            raise ValueError(f"{where} is {height} x {width} pixels (height x width), larger than params.canvas "
                             f"{list(self._canvas)}: give the raw and its label a canvas of at least "
                             f"[{max(height, self._canvas[0])}, {max(width, self._canvas[1])}]. The sizes are not "
                             "read at open; leave params.canvas out for the sizes of a sample of the files")
        if pages != self._pages or dtype != self._stored:
            raise ValueError(f"{where} has {_said(stack)} and the file read at open, {self._probe.filename!r}, has "
                             f"{self._pages} page{'s' if self._pages != 1 else ''} of {self._stored}: one array has "
                             "one number of channels and one dtype. Narrow params.glob to the files of one kind")
        if pixels is None:
            plane = np.zeros(self._canvas, self.dtype)
            plane[:height, :width] = self._ids[k]
        else:
            plane = np.zeros((pages, *self._canvas), self.dtype)
            plane[:, :height, :width] = pixels
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._built(k))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._members))[z])[index])   # IndexError out of range, as numpy
        planes = [np.array(self._plane(k)[index]) for k in range(len(self._members))[z]]
        if not planes:              # an empty z range, as numpy
            return np.empty((0,) + np.empty(self.shape[1:], bool)[index].shape, self.dtype)
        return np.stack(planes)


def _archive(io: IO, url: str) -> BinaryIO:
    """The zip as a seekable file: by range where its host serves ranges (or from the cache, where it lies
    whole), else whole, staged once."""
    try:
        f = io.open(url)
        f.read(4)               # a host that serves no ranges says so at the first read
        f.seek(0)
        return f
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) != 1 or urls[0].find("::", urls[0].find("://") + 3) >= 0:
        raise ValueError("urls: the plain url of one zip; the TIFF members inside it are chosen by params.glob over "
                         "their full names, not by '<url>::<member or glob>' (which the harness expands to one "
                         f"url per member, and this snippet reads the zip's directory itself). Got {urls}")
    z = _Zip(_archive(io, urls[0]), urls[0])
    matched = _matching(z.url, z.files, src.params.get("glob"), src.params.get("count"))
    classes = src.params.get("classes")
    ids = None if classes is None else _class_ids(z.url, matched, classes)
    canvas = _canvas(z, matched, src.params.get("canvas"))
    # the one member read at open, the first of those with the longest unpacked length: the number of pages and
    # the dtype of the array, that the glob names such stacks at all, and (uncompressed pages being as long as
    # their pixels) the file with the most pixels against the canvas
    probe = max(matched, key=lambda i: i.file_size)
    stack = _stack(z.read(probe), z.where(probe), False)
    if stack[1] > canvas[0] or stack[2] > canvas[1]:
        raise ValueError(f"{z.where(probe)}, the longest of the {len(matched)} members that params.glob matches, "
                         f"is {stack[1]} x {stack[2]} pixels (height x width), larger than params.canvas "
                         f"{list(canvas)}: give the raw and its label a canvas of at least [{max(stack[1], canvas[0])}"
                         f", {max(stack[2], canvas[1])}]. Nothing is cut or scaled; leave params.canvas out for "
                         "the sizes of a sample of the files")
    return _Planes(z, matched, canvas, ids, stack[0], stack[3], probe)
