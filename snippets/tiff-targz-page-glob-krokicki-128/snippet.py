"""One page of each TIFF member of a gzip-compressed tar archive, the members chosen by a glob over their names and
stacked along z in the order of their names (numbers in a name ordered as numbers).

It is for an archive of multi-page TIFFs whose pages are different things on one grid: an OME-TIFF per field with
the image as channel 0 and its mask as channel 1. `page` picks the one of them an array is, so the raw and the
label are two arrays of the same members and the same shape.

A tar.gz has no index: a member is reached by inflating the archive from its first byte. The compressed bytes come
through `io.open` (range requests, cached in blocks, counted against the job's cap). The inflated stream is never
held: it is produced a few MiB at a time, and the inflate state is saved at the members' starts (those at least
MARK apart) and every SPAN of inflated bytes, so a plane is read again from the saved state before its member and
not from the archive's start. The arrays of one job share the archive: it is inflated once, by the first."""
import bisect
import io as stdio
import re
import tarfile
import xml.etree.ElementTree as ET
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import Any, Callable, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-targz-page-glob-krokicki-128"
READ = 8 << 20      # compressed bytes asked of the file below at a time: one range request of io
FEED = 1 << 14      # compressed bytes handed to zlib at a time: a saved state keeps what is left of them
PIECE = 4 << 20     # inflated bytes produced at a time, at most: what bounds the memory of a scan
SPAN = 32 << 20     # inflated bytes between two saved inflate states inside a long member
MARK = 2 << 20      # a member's start gets a saved state when the one before it is this far back, or further
BLOCK = 1 << 20     # bytes of a member a TIFF is read in, the last KEEP blocks of which are kept
KEEP = 8
SHOWN = 12          # pages of a member, and folders of an archive, an error lists
CUT = 60            # characters of a name a file states that an error quotes
GLOB_CHARS = "*?["
TIFF = (".tif", ".tiff")
DTYPES = ("uint8", "uint16", "uint32")      # what `dtype` may name
AXIS = {"Y": "y", "X": "x", "S": "c"}       # tifffile page axis letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "cm": 1e7}                               # ImageJ's escaped form


class _File(NamedTuple):
    """A regular file of the archive."""
    name: str
    start: int          # offset of its data in the tar (the inflated stream)
    size: int


class _Page(NamedTuple):
    """One page of a TIFF member, as its directory describes it; no pixel is read for it."""
    axes: str | None    # czyx letters, size-1 axes other than y and x dropped; None for a page that is not read
    shape: tuple[int, ...]
    stored: str         # the dtype as the file stores it, byte order included (numpy's dtype.str)
    offset: int | None  # where its pixels start in the member, when they are stored as they are (uncompressed,
                        # in one run, in the order of `shape`); None for a page that has to be decoded
    what: str           # what the file's metadata says the page is, e.g. "OME channel 'mask'"; "" when nothing

    def kind(self) -> str:
        if self.axes is None:
            return f"not read ({self.stored} {self.shape})" + (f", {self.what}" if self.what else "")
        return f"{self.axes} {self.shape} {np.dtype(self.stored).name}" + (f", {self.what}" if self.what else "")


class _Layout(NamedTuple):
    """What a TIFF member says about itself."""
    pages: tuple[_Page, ...]
    voxel: dict[str, float] | None      # y and x in nm, when the file states a pixel size
    notes: str                          # what its metadata says about the pages as a whole

    def offers(self, name: str) -> str:
        lines = [f"page {k}: {p.kind()}" for k, p in enumerate(self.pages[:SHOWN])]
        more = f"; and {len(self.pages) - SHOWN} more pages" if len(self.pages) > SHOWN else ""
        return (f"member {name!r} has {len(self.pages)} page{'s' if len(self.pages) != 1 else ''}, counted from "
                f"0: " + "; ".join(lines) + more + (f". {self.notes}" if self.notes else ""))


class _Gunzip:
    """The inflated bytes of a gzip file (one stream or several, one after the other) as a seekable read-only
    file, over a seekable file `raw` of the compressed bytes. Nothing inflated is kept: a read behind the position
    starts again from the nearest inflate state saved before it (`zlib`'s `copy`), one per SPAN of inflated bytes
    and one where `mark` asked. Its length is known only once the stream was inflated to its end. A `raw` that
    turns out not to be readable by range (NeedsFetch at a read) is replaced by `staged()`, the same bytes."""

    def __init__(self, raw: Any, staged: Callable[[], Any], what: str):
        self._raw, self._staged, self._what = raw, staged, what
        self._z: Any = zlib.decompressobj(31)
        self._chunk, self._base, self._i = memoryview(b""), 0, 0   # compressed bytes held, their offset, the next
        self._out = 0                       # inflated offset the decompressor stands at
        self._pos = 0                       # the file position
        self._size: int | None = None
        self._offsets = [0]                 # inflated offsets of the saved states, sorted
        self._states: list[tuple[int, Any]] = [(0, zlib.decompressobj(31))]   # compressed offset, decompressor

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._end() if whence == 2 else 0)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        self._goto(self._pos)
        parts: list[bytes] = []
        left = n if n is not None and n >= 0 else -1
        while left:
            piece = self._inflate(PIECE if left < 0 else min(left, PIECE))
            if not piece:
                break
            parts.append(piece)
            left -= len(piece) if left > 0 else 0
        data = b"".join(parts)
        self._pos += len(data)
        return data

    def mark(self, pos: int) -> None:
        """Save the inflate state at `pos`, so that a later read from there inflates nothing before it; not when
        a state saved less than MARK before `pos` serves nearly as well (a state is some 50 kB)."""
        k = bisect.bisect_right(self._offsets, pos)
        if pos - self._offsets[k - 1] < MARK:
            return
        self._goto(pos)
        if self._out == pos:
            self._offsets.insert(k, pos)
            self._states.insert(k, (self._base + self._i, self._z.copy()))

    def _end(self) -> int:
        while self._size is None:
            self._goto(self._out + (1 << 40))
        return self._size

    def _goto(self, pos: int) -> None:
        """Bring the decompressor to the inflated offset `pos`, or to the stream's end when that is before it:
        from where it stands when a saved state is not nearer, inflating and dropping what lies between."""
        k = bisect.bisect_right(self._offsets, pos) - 1
        if not self._offsets[k] <= self._out <= pos:
            cut, z = self._states[k]
            self._z, self._out = z.copy(), self._offsets[k]
            self._chunk, self._base, self._i = memoryview(b""), cut, 0
        while self._out < pos and self._inflate(min(pos - self._out, PIECE)):
            pass

    def _inflate(self, n: int) -> bytes:
        """The next inflated bytes, `n` at most; none at the stream's end."""
        while self._size is None or self._out < self._size:
            try:
                if self._z.eof and not self._another():
                    self._size = self._out
                    break
                if self._i == len(self._chunk):
                    self._load()
                piece = self._chunk[self._i:self._i + FEED]
                out = self._z.decompress(piece, n)
            except zlib.error as e:
                raise ValueError(f"{self._what} is not a gzip stream, or a broken one, at its byte "
                                 f"{self._base + self._i}: {e}") from None
            # what zlib left of the piece: behind a stream's end unused_data (unconsumed_tail may repeat it there)
            self._i += len(piece) - len(self._z.unused_data if self._z.eof else self._z.unconsumed_tail)
            if out:
                self._out += len(out)
                if self._out - self._offsets[-1] >= SPAN:
                    self._offsets.append(self._out)
                    self._states.append((self._base + self._i, self._z.copy()))
                return out
            if not piece:
                raise ValueError(f"{self._what} ends at its byte {self._base + self._i}, inside its gzip stream: "
                                 "the file is cut short")
        return b""

    def _load(self) -> None:
        self._base += len(self._chunk)
        try:
            self._raw.seek(self._base)
            data = self._raw.read(READ)
        except NeedsFetch:      # a server that ignores Range says so at the first read, not when the file is opened
            self._raw = self._staged()
            self._raw.seek(self._base)
            data = self._raw.read(READ)
        self._chunk, self._i = memoryview(data or b""), 0

    def _another(self) -> bool:
        """At a gzip stream's end: whether another one follows, zero padding skipped. Anything else is the end."""
        while True:
            if self._i == len(self._chunk):
                self._load()
                if not len(self._chunk):
                    return False
            rest = bytes(self._chunk[self._i:]).lstrip(b"\0")
            self._i = len(self._chunk) - len(rest)
            if rest:
                if rest[0] != 0x1f:
                    return False
                self._z = zlib.decompressobj(31)
                return True


class _Blocks(stdio.RawIOBase):
    """Bytes [start, start + size) of the inflated stream, one member of the tar, as a TIFF reader gets it: read
    in blocks of BLOCK bytes, the last KEEP of which are kept. The reader goes back and forth between a file's
    header, its directories and its pixels, and each step back in an inflated stream is an inflation from the
    saved state before it."""

    def __init__(self, whole: _Gunzip, start: int, size: int):
        super().__init__()
        self._whole, self._start, self._length, self._pos = whole, start, size, 0
        self._kept: OrderedDict[int, bytes] = OrderedDict()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        parts: list[bytes] = []
        left = n if n is not None and n >= 0 else -1
        while left:
            k, at = divmod(self._pos, BLOCK)
            if k in self._kept:
                self._kept.move_to_end(k)
            else:
                first = min(k * BLOCK, self._length)
                self._whole.seek(self._start + first)
                self._kept[k] = self._whole.read(min(BLOCK, self._length - first))
                if len(self._kept) > KEEP:
                    self._kept.popitem(last=False)
            piece = self._kept[k][at:] if left < 0 else self._kept[k][at:at + left]
            if not piece:
                break
            parts.append(piece)
            self._pos += len(piece)
            left -= len(piece) if left > 0 else 0
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _natural(name: str) -> tuple[list[Any], str]:
    """The key names are ordered by: runs of digits compare as numbers, so image_9 lies before image_10. Text and
    numbers alternate in the list, so a text is only ever compared with a text."""
    parts = re.split(r"([0-9]{1,18})", name)
    return [int(p) if i % 2 else p for i, p in enumerate(parts)], name


def _folders(names: list[str]) -> str:
    """The names by folder: each folder with its number of names and its first and last, the first SHOWN."""
    by: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        by.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    parts = [f"{folder + '/' if folder else ''}{{{files[0]}{' ... ' + files[-1] if len(files) > 1 else ''}}} "
             f"({len(files)})" for folder, files in list(by.items())[:SHOWN]]
    return "; ".join(parts) + (f"; and {len(by) - SHOWN} more folders" if len(by) > SHOWN else "")


def _quote(text: Any) -> str:
    """A string a file states, for an error: cut, and with what does not print escaped."""
    text = str(text)
    return repr(text[:CUT] + ("..." if len(text) > CUT else ""))


def _local(element: ET.Element) -> str:
    return element.tag.rpartition("}")[2]


def _ome(xml: str, n: int) -> tuple[list[str], dict[str, float] | None, str]:
    """What a member's OME-XML says: (what each of its `n` pages is, the pixel size, a note on the whole).

    A page is named only where the XML leaves no doubt which plane it is: one image whose planes differ in the
    channel alone, as many as there are pages, stored in their order (no TiffData, or TiffData that say so)."""
    nothing: tuple[list[str], dict[str, float] | None, str] = ([""] * n, None, "")
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, ValueError):
        return nothing
    pixels = [e for e in root.iter() if _local(e) == "Pixels"]
    if not pixels:
        return nothing
    first = pixels[0]
    channels = [e for e in first if _local(e) == "Channel"]
    names = [c.get("Name") for c in channels]
    note = ("Its OME-XML says " + " ".join(f"Size{a}={_quote(first.get('Size' + a))}" for a in "CZT")
            + f", DimensionOrder {_quote(first.get('DimensionOrder'))}, channel names "
            + "[" + ", ".join("none" if name is None else _quote(name) for name in names[:SHOWN]) + "]"
            + (f", in {len(pixels)} images" if len(pixels) > 1 else ""))
    voxel: dict[str, float] = {}
    for a in "yx":
        size, unit = first.get(f"PhysicalSize{a.upper()}"), first.get(f"PhysicalSize{a.upper()}Unit", "µm")
        try:
            if size is not None and unit in NM and float(size) > 0:
                voxel[a] = float(size) * NM[unit]
        except ValueError:
            pass
    what = [""] * n
    try:
        sizes = [int(first.get("Size" + a, "")) for a in "CZT"]
        planes: dict[int, int] = {}     # channel -> page
        for data in (e for e in first if _local(e) == "TiffData"):
            if len(data) or int(data.get("FirstZ", 0)) or int(data.get("FirstT", 0)):
                raise ValueError("planes of other files, or of z and t")
            page, c = int(data.get("IFD", 0)), int(data.get("FirstC", 0))
            for i in range(int(data.get("PlaneCount", 1 if "IFD" in data.attrib else n))):
                planes[c + i] = page + i
        in_order = not planes or planes == {k: k for k in range(n)}
        if len(pixels) == 1 and sizes == [n, 1, 1] and len(channels) == n and in_order:
            what = [f"OME channel {k}" + (f" {_quote(name)}" if name is not None else "")
                    for k, name in enumerate(names)]
    except ValueError:
        pass
    return what, voxel or None, note


def _tags_voxel(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from X/YResolution, in ImageJ's unit, or in centimetres where a file that is not ImageJ's says so
    (ResolutionUnit 3; inches, the tag's default, are a print resolution). None when the file says none of it."""
    out: dict[str, float] = {}
    page, imagej = tif.pages[0], tif.imagej_metadata if tif.is_imagej else None
    unit = page.tags["ResolutionUnit"].value if "ResolutionUnit" in page.tags else None
    scale = NM.get(str(imagej.get("unit"))) if imagej else 1e7 if unit == 3 else None
    if scale:
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = page.tags[tag].value if tag in page.tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
    return out or None


def _layout(tif: tifffile.TiffFile, size: int) -> _Layout:
    """The pages of a member of `size` bytes, from their directories."""
    xml = tif.ome_metadata if tif.is_ome else None
    what, voxel, notes = _ome(xml, len(tif.pages)) if xml else ([""] * len(tif.pages), None, "")
    if tif.is_imagej and tif.imagej_metadata:
        said = {k: tif.imagej_metadata[k] for k in ("images", "channels", "slices", "frames")
                if k in tif.imagej_metadata}
        notes = f"Its ImageJ metadata says {said}"
    pages = []
    for k, page in enumerate(tif.pages):
        shape = tuple(int(s) for s in page.shape)
        if page.dtype is None:
            pages.append(_Page(None, shape, f"{page.bitspersample}-bit samples of format {page.sampleformat}",
                               None, what[k]))
            continue
        keep = [i for i, (a, s) in enumerate(zip(page.axes, shape)) if s > 1 or a in "YX"]
        axes = "".join(AXIS.get(page.axes[i], "?") for i in keep)
        stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
        if "?" in axes or len(set(axes)) != len(axes) or not {"y", "x"} <= set(axes) or stored.kind not in "biuf":
            pages.append(_Page(None, shape, f"{stored.name}, TIFF axes {page.axes}", None, what[k]))
            continue
        offset = None
        if (page.is_final and not page.is_stk and not page.is_lsm and page.imagedepth == 1 and page.dataoffsets
                and page.dataoffsets[0] + int(np.prod(shape)) * stored.itemsize <= size):
            offset = int(page.dataoffsets[0])
        pages.append(_Page(axes, tuple(shape[i] for i in keep), stored.str, offset, what[k]))
    return _Layout(tuple(pages), voxel or _tags_voxel(tif), notes)


class _Archive:
    """The regular files of one tar.gz, in archive order, known as far as the archive was inflated: `walk` gives
    those already seen and inflates on only when it is asked for more. The arrays of one job share it."""

    def __init__(self, io: IO, url: str):
        def staged() -> Any:    # a server without Range or Content-Length: the archive has to be staged whole
            return open(io.fetch(url), "rb")

        try:
            raw = io.open(url)
        except NeedsFetch:
            raw = staged()
        self.url = url
        self.gz = _Gunzip(raw, staged, url)
        self._tar: tarfile.TarFile | None = None
        self._files: list[_File] = []
        self._complete = False
        self._layouts: dict[int, _Layout] = {}      # by the member's start

    def walk(self) -> Iterator[_File]:
        k = 0
        while True:
            while k < len(self._files):
                yield self._files[k]
                k += 1
            if self._complete:
                return
            try:
                if self._tar is None:
                    self._tar = tarfile.TarFile(fileobj=self.gz, mode="r")
                info = self._tar.next()
            except tarfile.TarError as e:
                raise ValueError(f"{self.url} is not a tar archive under its gzip coding: {e}") from None
            if info is None:
                self._complete = True
            elif info.isfile():
                self.gz.mark(info.offset_data)
                self._files.append(_File(info.name, info.offset_data, info.size))

    def offers(self) -> str:
        """What the archive holds, for an error: its files by folder, with the first and last name of each. It
        reads the archive to its end."""
        names = [f.name for f in self.walk()]
        tiffs = [n for n in names if n.lower().endswith(TIFF)]
        other = [n for n in names if not n.lower().endswith(TIFF)]
        return (f"the archive holds {len(names)} files, {len(tiffs)} of them named .tif or .tiff: "
                f"{_folders(tiffs) if tiffs else 'none'}" + (f"; the others: {_folders(other)}" if other else ""))

    def tiff(self, file: _File) -> tifffile.TiffFile:
        try:
            return tifffile.TiffFile(_Blocks(self.gz, file.start, file.size))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self.url} member {file.name!r} is not a TIFF file ({e}); narrow params.members "
                             "to the TIFF members") from None

    def layout(self, file: _File) -> _Layout:
        """What the member's directories say, read once: of every page, so that a second array of another page
        does not inflate the archive again."""
        if file.start not in self._layouts:
            with self.tiff(file) as tif:
                self._layouts[file.start] = _layout(tif, file.size)
        return self._layouts[file.start]


_ARCHIVES: dict[tuple[int, str], tuple[IO, _Archive]] = {}   # by io and url; the io is held so its id stays its own


def _archive(io: IO, url: str) -> _Archive:
    if (id(io), url) not in _ARCHIVES:
        _ARCHIVES[id(io), url] = io, _Archive(io, url)
    return _ARCHIVES[id(io), url][1]


class _Stack:
    """Page `page` of each of `files`, one z plane per member in the order given."""

    def __init__(self, archive: _Archive, files: list[_File], page: int, dtype: str | None):
        self._archive, self._files, self._page = archive, files, page
        self._pages = [archive.layout(f).pages[page] for f in files]
        first = self._pages[0]
        assert first.axes is not None
        self._page_axes, self._page_shape, self._stored = first.axes, first.shape, np.dtype(first.stored)
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if dtype is not None else self._stored.newbyteorder("=")
        n = len(files)
        self.axes = ("z" if n > 1 else "") + self._page_axes
        self.shape = ((n,) if n > 1 else ()) + self._page_shape
        self.voxel_size_nm = archive.layout(files[0]).voxel
        self.access = "plane"       # a member is a z plane, read from the saved inflate state before it
        self._last: tuple[int, np.ndarray] | None = None    # the last page that had to be decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self._page_axes)
        n = len(self._files)
        if "z" not in self.axes:
            return self._plane(0, inner)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(n)[z], inner)          # IndexError when out of range, like numpy
        planes = [self._plane(k, inner) for k in range(n)[z]]
        if not planes:
            return np.empty((0,) + np.empty(self._page_shape, self.dtype)[inner].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        """Region `inner` (one index per axis of the page) of member k's page."""
        offset = self._pages[k].offset
        if offset is None:
            return self._present(self._decoded(k)[inner], k)
        # stored as it is: only the part along the page's first axis (the rows, for yx) that the region spans
        first, rest, size = inner[0], inner[1:], self._page_shape[0]
        if isinstance(first, slice):
            steps = range(size)[first]
        else:
            at = range(size)[first]         # IndexError when out of range, like numpy
            steps = range(at, at + 1)
        if not steps:
            return np.empty(self._page_shape, self.dtype)[inner]
        lo, hi = min(steps[0], steps[-1]), max(steps[0], steps[-1]) + 1
        one = int(np.prod(self._page_shape[1:])) * self._stored.itemsize
        file = self._files[k]
        self._archive.gz.seek(file.start + offset + lo * one)
        data = self._archive.gz.read((hi - lo) * one)
        if len(data) != (hi - lo) * one:
            raise ValueError(f"{self._archive.url} ends inside member {file.name!r}: the archive is cut short")
        slab = np.frombuffer(data, self._stored).reshape((hi - lo,) + self._page_shape[1:])
        if not isinstance(first, slice):
            return self._present(slab[(0,) + rest], k)
        picked = slab if steps.step == 1 else slab[np.arange(steps.start, steps.stop, steps.step) - lo]
        return self._present(picked[(slice(None),) + rest], k)

    def _decoded(self, k: int) -> np.ndarray:
        """Member k's page decoded whole (a compressed page has no place for a row); the last one is kept."""
        if self._last is None or self._last[0] != k:
            with self._archive.tiff(self._files[k]) as tif:
                a = tif.pages[self._page].asarray(maxworkers=1)     # rows in stored order: no Orientation applied
            self._last = (k, a.reshape(self._page_shape))
        return self._last[1]

    def _present(self, a: np.ndarray, k: int) -> np.ndarray:
        """What was read as the array's dtype, in memory of its own: the stored values in native byte order, or,
        with params.dtype, converted and compared with what was stored. A value that differs raises."""
        if not self._convert:
            return np.array(a, dtype=self.dtype)
        if np.can_cast(a.dtype, self.dtype):        # e.g. uint8 as uint16: every value fits
            return a.astype(self.dtype)
        with np.errstate(invalid="ignore", over="ignore"):      # a NaN or a number outside the dtype fails the
            b = np.asarray(a.astype(self.dtype))                # comparison, whatever the cast made of it
        same = np.asarray(b == a)
        if not same.all():
            bad = np.asarray(a)[~same]
            raise ValueError(
                f"{self._archive.url} member {self._files[k].name!r} page {self._page}: params.dtype "
                f"{self.dtype.name} would change {bad.size} of the {same.size} {a.dtype.name} values read (the "
                f"first is {bad.flat[0].item()!r}): it converts whole numbers the dtype holds, and never rounds. "
                f"Leave params.dtype out (the array then has the stored dtype, {self._stored.name}) or name one "
                f"of {DTYPES} that holds them")
        return b


def _params(src: Source) -> tuple[str | None, int | None, int | None, str | None]:
    members, page = src.params.get("members"), src.params.get("page")
    count, dtype = src.params.get("count"), src.params.get("dtype")
    if members is not None and not (isinstance(members, str) and members):
        raise ValueError(f"params.members must be a member name or a glob over member names, got {members!r}")
    if page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 0):
        raise ValueError(f"params.page must be a page number counted from 0, got {page!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {DTYPES}, got {dtype!r}")
    if count is None and members is not None and not any(ch in members for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it
    return members, page, count, dtype


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls")
    members, page, count, dtype = _params(src)
    archive = _archive(io, src.urls[0])
    asked = f"params.members {members!r}" if members is not None else "the default, every .tif or .tiff member,"
    found: dict[str, _File] = {}
    for file in archive.walk():
        if fnmatchcase(file.name, members) if members is not None else file.name.lower().endswith(TIFF):
            if file.name in found:
                raise ValueError(f"{archive.url} holds the member {file.name!r} twice; which one is the plane is "
                                 "not said")
            found[file.name] = file
            layout = archive.layout(file)       # now, while the stream stands at the member
            if page is None and len(layout.pages) > 1:      # said at the first such member, not at the archive's end
                raise ValueError(f"params.page is missing: one page of each member is read, and "
                                 f"{layout.offers(file.name)}")
            if len(layout.pages) <= (page or 0):
                raise ValueError(f"params.page {page} is not a page of every member {asked} matches in "
                                 f"{archive.url}: {layout.offers(file.name)}")
            if len(found) == count:
                break
    if not found:
        raise ValueError(f"no member of {archive.url} matches {asked}; {archive.offers()}")
    if count is not None and len(found) < count:
        raise ValueError(f"{archive.url}: only {len(found)} members match {asked} and params.count says {count}; "
                         f"{archive.offers()}")
    files = [found[name] for name in sorted(found, key=_natural)]
    layouts = [archive.layout(f) for f in files]
    page = page or 0
    kinds: dict[str, list[str]] = {}
    for f, lay in zip(files, layouts):
        kinds.setdefault(lay.pages[page].kind(), []).append(f.name)
    if len(kinds) > 1:
        raise ValueError(f"page {page} of the {len(files)} members {asked} matches in {archive.url} is not one "
                         "array, it is " + "; ".join(f"{kind}: {_folders(names)}" for kind, names in kinds.items())
                         + ". Narrow params.members to members whose page has one shape, dtype and meaning")
    chosen = layouts[0].pages[page]
    if chosen.axes is None:
        raise ValueError(f"page {page} is not read: {layouts[0].offers(files[0].name)}")
    return _Stack(archive, files, page, dtype)
