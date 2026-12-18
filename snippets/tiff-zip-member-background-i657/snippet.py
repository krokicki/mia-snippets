"""One TIFF stack (multi-page or single) that is one member of a zip, read with tifffile and presented with the
TIFF's own axes (a z-stack as `zyx`); optionally with the id a label file gives its background returned as 0
(`background`).

Written for a zip of many large deflated stacks (450 members, 24.4 GB) on a host that limits requests:

- a deflated member cannot be read by range, so it is staged whole with `io.fetch(<zip>::<member>)`, which asks
  the host for that member's bytes alone. A stack that tifffile wrote (its first page carries the description
  `{"shape": [...]}`) is staged at the first `read`, not at open: the open inflates only the member's first
  bytes, through `io.open(<zip url>)`, and takes shape, dtype and voxel size from the first page. A binding may
  then name every member of the zip, and a job fetches only those it reads. What the open took from the first
  page is compared with the whole file when it is staged;
- any other deflated member (ImageJ, OME, a TIFF without that description) is staged at open;
- a stored member, or one a `harness fetch` left in the dataset cache, is read in place through `io.open`.

The voxel size is the file's: OME, ImageJ, or a description of `key=value` words that names `unit` and `spacing`
beside X/YResolution in pixels per that unit (as `tissueviewer` writes it)."""
import json
import threading
import zipfile
from io import RawIOBase
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-background-i657"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
START_MAX = 1 << 20      # bytes of a deflated member the open may inflate to find its first page
NAMES_MAX = 60           # member names one error lists
ORIENTED = (2, 3, 4, 5, 6, 7, 8)   # TIFF Orientation values that say the stored rows or columns are not the picture's

Layout = tuple[str, tuple[int, ...], np.dtype]   # tifffile's axes, the series' shape, its dtype


class _PastStart(Exception):
    """The open asked for a byte of a deflated member beyond START_MAX."""


class _Start(RawIOBase):
    """The first bytes of a deflated zip member as a seekable file. Deflate has no way in but from the start, so
    a read inflates up to its own end and keeps what it inflated. A read beyond START_MAX raises _PastStart."""

    def __init__(self, stream: BinaryIO, size: int):
        super().__init__()
        self._stream, self._size, self._data, self._pos, self.past = stream, size, bytearray(), 0, False

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end > START_MAX:
            self.past = True        # kept as well: a reader may catch what a read raises
            raise _PastStart()
        while len(self._data) < end:
            chunk = self._stream.read(1 << 16)
            if not chunk:
                raise OSError(f"the member ends after {len(self._data)} of its {self._size} bytes")
            self._data += chunk
        data = bytes(self._data[self._pos:end])
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")     # len and slicing in bytes, whatever b's item type (numpy arrays)
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


class _Stack:
    def __init__(self, io: IO, url: str, member: str, tif: tifffile.TiffFile, whole: bool, access: str,
                 layout: Layout, axes: str | None, background: int | None):
        self._io, self._url, self._member, self.access = io, url, member, access
        self._given = axes
        self._lock = threading.Lock()       # one read at a time: the planes share the file's handle
        self._tif: tifffile.TiffFile | None = tif if whole else None   # the whole file, once it is at hand
        first = tif.pages[0]
        tag = first.tags.get(274)
        if tag is not None and tag.value in ORIENTED:
            raise ValueError(f"{member!r}: the TIFF Orientation tag is {int(tag.value)}: its rows or columns are "
                             f"not stored in the picture's order, and {NAME} presents them as stored. "
                             "tiff-zip-member-i566 applies the tag")
        self._set(layout)
        self.dtype = self._stored
        if background is not None:
            offers = f"{member!r} has tifffile axes {layout[0]!r} {layout[1]}, {self.dtype.name}"
            if isinstance(background, bool) or not isinstance(background, int):
                raise ValueError(f"params.background must be an integer id, got {background!r}")
            if self.dtype.kind not in "iu":
                raise ValueError(f"params.background is set, but {offers}: it names an id of an integer label "
                                 "file. Leave it out")
            lo, hi = np.iinfo(self.dtype).min, np.iinfo(self.dtype).max
            if not lo <= background <= hi:
                raise ValueError(f"params.background {background} is not an id {self.dtype.name} holds "
                                 f"({lo} to {hi}): {offers}")
        self._background = background or None   # 0 is the background already
        self.voxel_size_nm = _voxel_size(tif, first, self.axes)
        if not whole:
            tif.close()                         # the first bytes have said what they can

    def _set(self, layout: Layout) -> None:
        """The array's axes, shape and dtype from a layout, and how its axes index the file's."""
        tiff_axes, shape, dtype = layout
        self._keep = [i for i, (a, n) in enumerate(zip(tiff_axes, shape)) if n > 1 or a in "YX"]
        kept = tuple(shape[i] for i in self._keep)
        offers = f"{self._member!r} has tifffile axes {tiff_axes!r} {shape}, {dtype.name}"
        axes = self._given
        if axes is None:
            axes = "".join(AXIS.get(tiff_axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offers}, which do not map to czyx; set params.axes, one letter of czyx per "
                                 f"axis longer than 1 (and y, x): {len(kept)} letters for {kept}")
        elif not isinstance(axes, str) or len(axes) != len(kept):
            raise ValueError(f"params.axes {axes!r} does not have one letter for each of the {len(kept)} axes "
                             f"{kept}: {offers}")
        self.axes, self.shape = axes, kept      # check_array (run by the harness) checks the letters
        self._stored, self._ndim = dtype, len(shape)

    def __del__(self):          # the harness never closes arrays; a file's handle goes with the array
        if getattr(self, "_tif", None) is not None:
            self._tif.close()

    def _file(self) -> tifffile.TiffFile:
        """The whole file. A member whose open read its first page alone is staged here, at the first read, and
        what the open presented is compared with what the whole file holds."""
        if self._tif is None:
            tif = tifffile.TiffFile(self._io.fetch(self._url))
            said = (self.axes, self.shape, self._stored)
            try:
                self._set(_whole(tif, self._member))
                if (self.axes, self.shape, self._stored) != said:
                    raise ValueError(
                        f"{self._member!r}: its first page describes an array {said[0]!r} {said[1]} "
                        f"{said[2].name}, which the open presented, but the whole file holds {self.axes!r} "
                        f"{self.shape} {self._stored.name}")
            except BaseException:
                tif.close()
                self.axes, self.shape, self._stored = said
                raise
            self._tif = tif
        return self._tif

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        with self._lock:
            tif = self._file()
            page = tuple(tif.series[0].keyframe.shape)
            n = self._ndim - len(page)
            outer = tuple(tif.series[0].shape[:n])                     # dims that index pages
            idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
            for i, a in zip(self._keep, self.axes):
                idx[i] = region.get(a, slice(None))
            keys = np.arange(int(np.prod(outer))).reshape(outer)[tuple(idx[:n])]
            within = tuple(idx[n:])
            if keys.size == 0:      # an empty run of planes: no page to read
                empty = np.broadcast_to(np.zeros((), self.dtype), page)[within]
                return np.zeros(np.shape(keys) + empty.shape, self.dtype)
            planes = [self._plane(tif, int(k), page, within) for k in np.ravel(keys)]
        out = np.stack(planes).reshape(np.shape(keys) + planes[0].shape)   # a new array, not a view of a page
        if self._background is not None:
            out[out == self._background] = 0
        return out

    def _plane(self, tif: tifffile.TiffFile, k: int, shape: tuple[int, ...],
               within: tuple[int | slice, ...]) -> np.ndarray:
        """Plane k indexed by `within`. A plane stored as plain rows one after another (uncompressed, two
        dimensions) is read at its offset, only the rows from the first to the last asked for; any other page is
        decoded whole."""
        s = tif.series[0]
        page, key = s.pages[k], s.keyframe
        size = int(np.prod(shape)) * self._stored.itemsize
        if (len(shape) == 2 and page is not None and key.compression == 1 and key.sampleformat != 5
                and key.bitspersample == self._stored.itemsize * 8 and page.is_final and page.is_contiguous
                and sum(page.databytecounts) == size):
            return self._rows(tif, int(page.dataoffsets[0]), k, shape, within)
        return tif.asarray(key=k, series=0).reshape(shape)[within]

    def _rows(self, tif: tifffile.TiffFile, start: int, k: int, shape: tuple[int, ...],
              within: tuple[int | slice, ...]) -> np.ndarray:
        rows, row, sel = shape[0], shape[1] * self._stored.itemsize, within[0]
        picked = range(rows)[sel] if isinstance(sel, slice) else [range(rows)[sel]]   # an int out of range raises
        if len(picked) == 0:
            return np.empty((0, shape[1]), self._stored)[:, within[1]]
        lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
        fh = tif.filehandle
        fh.seek(start + lo * row)
        data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self._member!r}: plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file "
                          "ends early")
        block = np.frombuffer(data, self._stored.newbyteorder(tif.byteorder)).reshape(hi - lo, shape[1])
        block = block.astype(self._stored, copy=False)                 # native byte order, as tifffile's pages
        if not isinstance(sel, slice):
            return block[0][within[1]]
        return (block if picked.step == 1 else block[np.asarray(picked) - lo])[:, within[1]]


def _whole(tif: tifffile.TiffFile, member: str) -> Layout:
    """The layout of series 0 as tifffile finds it in the whole file (it reads every IFD of a plain stack)."""
    s = tif.series[0]
    page, shape = tuple(s.keyframe.shape), tuple(int(n) for n in s.shape)
    if shape[len(shape) - len(page):] != page:
        raise ValueError(f"{member!r}: series shape {shape} does not end in its page shape {page}")
    planes = int(np.prod(shape[:len(shape) - len(page)]))
    if s.is_truncated and planes > 1:
        raise ValueError(f"{member!r}: series 0 states {planes} planes (shape {shape}, axes {s.axes!r}) and has "
                         "no page for each: a stack stored behind one IFD (ImageJ's way over 4 GiB), or a "
                         f"description that states more planes than the file holds. {NAME} does not read it; "
                         "tiff-zip-member-i566 reads a one-IFD stack")
    return s.axes, shape, np.dtype(s.dtype)


def _described(page: tifffile.TiffPage) -> tuple[dict | None, dict[str, str]]:
    """What the page's ImageDescription tags say: tifffile's own `{"shape": [...]}` (None without one), and the
    `key=value` words of a description that is neither JSON, XML nor ImageJ's."""
    shaped, words = None, {}
    for tag in page.tags.values():
        if tag.code != 270 or not isinstance(tag.value, str):
            continue
        text = tag.value.strip()
        if text.startswith("{"):
            try:
                doc = json.loads(text)
            except ValueError:
                continue
            if shaped is None and isinstance(doc, dict) and "shape" in doc:
                shaped = doc
        elif not text.startswith(("<", "ImageJ=")):
            for word in text.split():
                key, eq, value = word.partition("=")
                if eq:
                    words.setdefault(key, value)
    return shaped, words


def _first_page(tif: tifffile.TiffFile) -> Layout | None:
    """The layout of a stack that tifffile wrote, from its first page alone: the shape its description states,
    ending in the page's own. None when the first page does not say it."""
    page = tif.pages[0]
    shaped = _described(page)[0]
    if shaped is None or shaped.get("truncated") or tif.is_imagej or tif.is_ome:
        return None
    shape, last = shaped["shape"], tuple(int(n) for n in page.shape)
    if not isinstance(shape, list) or not all(type(n) is int and n > 0 for n in shape):
        return None
    shape = tuple(shape)
    if len(shape) < len(last) or shape[len(shape) - len(last):] != last:
        return None
    axes = shaped.get("axes")
    if not isinstance(axes, str) or len(axes) != len(shape):
        axes = "Q" * (len(shape) - len(last)) + page.axes       # tifffile's letter for an axis it has no name for
    return axes, shape, np.dtype(page.dtype)


def _voxel_size(tif: tifffile.TiffFile, page: tifffile.TiffPage, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize*, or from a unit and a plane spacing with X/YResolution in pixels per that unit:
    ImageJ's metadata, or a description of `key=value` words (`unit=micrometer spacing=0.3`). None when the file
    doesn't say."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
        return out or None
    said = tif.imagej_metadata if tif.is_imagej else _described(page)[1]
    scale = NM.get(str((said or {}).get("unit")))
    if scale is None:
        return None             # plain TIFF resolution tags describe print size, not voxels
    for a, code in (("y", 283), ("x", 282)):
        tag = page.tags.get(code)
        num, den = tag.value if tag is not None else (0, 0)
        if num and den:
            out[a] = den / num * scale
    try:
        spacing = float(said.get("spacing") or 0)
    except (TypeError, ValueError):
        spacing = 0.0
    if "z" in axes and spacing > 0:
        out["z"] = spacing * scale
    return out or None


def _split(url: str) -> tuple[str, str]:
    """(zip url, member) of `<zip url>::<member>`; the "::" is looked for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"{NAME} reads one member of a zip: expected <zip url>::<member>, got {url!r}")
    return url[:i], url[i + 2:]


def _absent(io: IO, zip_url: str, member: str) -> ValueError:
    """The error for a member the zip does not have: the files of the folder it names, or the zip's folders."""
    files = sorted(n for n in io.list(zip_url) if not n.endswith("/"))
    folder = member.rpartition("/")[0]
    here = [n for n in files if n.rpartition("/")[0] == folder]
    if here:
        more = len(here) - NAMES_MAX
        found = (f"its folder {folder + '/' if folder else '(top level)'} holds {len(here)} files:"
                 + "".join(f"\n  {n}" for n in here[:NAMES_MAX]) + (f"\n  ... and {more} more" if more > 0 else ""))
    else:
        inside: dict[str, int] = {}
        for n in files:
            inside[n.rpartition("/")[0]] = inside.get(n.rpartition("/")[0], 0) + 1
        more = len(inside) - NAMES_MAX
        found = (f"the zip's {len(files)} files are in these folders:"
                 + "".join(f"\n  {f + '/' if f else '(top level)'}  ({n} files)"
                           for f, n in sorted(inside.items())[:NAMES_MAX])
                 + (f"\n  ... and {more} more" if more > 0 else ""))
    return ValueError(f"no member of {zip_url} is named {member!r}; {found}")


def _start(io: IO, zip_url: str, member: str) -> tifffile.TiffFile | None:
    """A deflated member's first page, from the first bytes of the member inflated through range reads of the
    zip: tifffile on a file that holds only the member's start. None when the first page does not describe the
    whole stack, or lies beyond START_MAX."""
    try:
        with zipfile.ZipFile(io.open(zip_url)) as archive:      # the directory, from the zip's tail
            info = archive.getinfo(member)
            start = _Start(archive.open(info), info.file_size)
            try:
                tif = tifffile.TiffFile(start)
                if _first_page(tif) is None or start.past:
                    tif.close()
                    return None
                return tif
            except (_PastStart, tifffile.TiffFileError):
                return None
    except NeedsFetch:
        return None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip member, got {len(src.urls)} urls")
    url = src.urls[0]
    zip_url, member = _split(url)
    axes, background = src.params.get("axes"), src.params.get("background")
    try:
        fh = io.open(url)       # a stored member by range, or one in the dataset cache
    except KeyError:
        raise _absent(io, zip_url, member) from None
    except NeedsFetch:          # a deflated member: only its start can be had without the whole of it
        fh = None
    if fh is not None:
        tif = tifffile.TiffFile(fh)
        return _Stack(io, url, member, tif, True, "plane", _whole(tif, member), axes, background)
    first = _start(io, zip_url, member)
    if first is not None:
        return _Stack(io, url, member, first, False, "file", _first_page(first), axes, background)
    tif = tifffile.TiffFile(io.fetch(url))
    return _Stack(io, url, member, tif, True, "file", _whole(tif, member), axes, background)
