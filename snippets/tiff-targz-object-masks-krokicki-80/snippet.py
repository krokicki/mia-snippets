"""TIFF members of a gzip-compressed tar archive, each either plain (`.tif`) or gzipped once more (`.tif.gz`):
one member as its own array (`member`), or every member a pattern selects, one full-frame mask per object, as one
array of instance ids (`objects`).

A tar.gz has no index: a member is reached by inflating the archive from its first byte. The compressed bytes come
through `io.open` (range requests, cached in blocks, counted against the job's cap). The inflated stream is never
held: it is produced a few MiB at a time, however far a block of the archive inflates (object masks are nearly
all zeros, and 8 MiB of them inflate to gigabytes), and the inflate state is saved at every member's start and
every 32 MiB behind it, so a member, and a plane of it, is read again from the nearest saved state and not from the
archive's start."""
import bisect
import fnmatch
import io as stdio
import tarfile
import zlib
from collections import OrderedDict
from typing import Any, Iterator

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READ = 8 << 20      # compressed bytes asked of the file below at a time: one range request of io
FEED = 1 << 14      # compressed bytes handed to zlib at a time: a saved state keeps what is left of them
PIECE = 4 << 20     # inflated bytes produced at a time, at most: what bounds the memory of a scan
SPAN = 32 << 20     # inflated bytes between two saved inflate states, each some 50 kB
BLOCK = 1 << 20     # bytes of a member a TIFF is read in, the last KEEP blocks of which are kept
KEEP = 8
DRAWN = 4           # label arrays that keep the ids they drew; a fifth read lets the oldest go
SHOWN = 6           # member names quoted per folder when a param does not fit the archive
FOLDERS = 12        # folders quoted
TIFF = (".tif", ".tiff", ".tif.gz", ".tiff.gz")
AXIS = {"Y": "y", "X": "x", "S": "c"}   # tifffile page axis letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "cm": 1e7}                               # ImageJ's escaped form

File = tuple[str, int, int]     # a regular file of the archive: name, offset of its data in the tar, size


class _Gunzip:
    """The inflated bytes of a gzip file (one stream or several, one after the other) as a seekable read-only
    file, over a seekable file `raw` of the compressed bytes. Nothing inflated is kept: a read behind the position
    starts again from the nearest inflate state saved before it (`zlib`'s `copy`), one per SPAN of inflated bytes
    and one wherever `mark` asked. Its length is known only once the stream was inflated to its end."""

    def __init__(self, raw: Any, what: str):
        self._raw, self._what = raw, what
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
        """Save the inflate state at `pos`, so that a later read from there inflates nothing before it."""
        self._goto(pos)
        k = bisect.bisect_left(self._offsets, pos)
        if self._out == pos and (k == len(self._offsets) or self._offsets[k] != pos):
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
        self._raw.seek(self._base)
        self._chunk, self._i = memoryview(self._raw.read(READ) or b""), 0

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


class _Part:
    """Bytes [start, start + size) of a seekable file that others read as well: one member of the tar."""

    def __init__(self, whole: _Gunzip, start: int, size: int):
        self._whole, self._start, self._length, self._pos = whole, start, size, 0

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._whole.seek(self._start + self._pos)
        data = self._whole.read(end - self._pos)
        self._pos += len(data)
        return data

class _Blocks(stdio.RawIOBase):
    """A member as a TIFF reader gets it: read in blocks of BLOCK bytes, the last KEEP of which are kept. The reader
    goes back and forth between a file's header, its directories and its pixels, and each step back in an inflated
    stream is an inflation from the saved state before it."""

    def __init__(self, file: _Part | _Gunzip):
        super().__init__()
        self._file, self._pos = file, 0
        self._kept: OrderedDict[int, bytes] = OrderedDict()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._file.seek(0, 2) if whence == 2 else 0)[whence]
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
                self._file.seek(k * BLOCK)
                self._kept[k] = self._file.read(BLOCK)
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


class _Archive:
    """The regular files of one tar.gz, in archive order, known as far as the archive was inflated: `walk` gives
    those already seen and inflates on only when it is asked for more. The arrays of one job share it."""

    def __init__(self, io: IO, url: str):
        try:
            raw = io.open(url)
        except NeedsFetch:      # a server without Range or Content-Length: the archive has to be staged whole
            raw = open(io.fetch(url), "rb")
        self.url = url
        self.gz = _Gunzip(raw, url)
        self._tar: tarfile.TarFile | None = None
        self._files: list[File] = []
        self._complete = False

    def walk(self) -> Iterator[File]:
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
                self._files.append((info.name, info.offset_data, info.size))

    def offers(self) -> str:
        """What the archive holds, for an error: its folders with the number of their files and the first and
        last TIFF names of each."""
        folders: dict[str, list[str]] = {}
        for name, _, _ in self.walk():
            folders.setdefault(name[:name.rfind("/") + 1], []).append(name)
        lines = []
        for folder, names in list(folders.items())[:FOLDERS]:
            tiffs = sorted(n for n in names if n.lower().endswith(TIFF))
            some = tiffs if len(tiffs) <= SHOWN else tiffs[:SHOWN - 2] + ["..."] + tiffs[-2:]
            lines.append(f"{folder or './'} ({len(names)} files, {len(tiffs)} of them TIFF): {some}")
        more = f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else ""
        return f"the archive's {len(self._files)} files by folder: " + "; ".join(lines) + more

    def tiff(self, file: File, whole: bool) -> tifffile.TiffFile:
        """A member opened as a TIFF, a `.gz` member through a second inflation: over the inflated stream, or,
        `whole`, from its bytes read once from end to end, which costs the least for a file that is read whole."""
        name, offset, size = file
        part: _Part | _Gunzip = _Part(self.gz, offset, size)
        if name.lower().endswith(".gz"):
            part = _Gunzip(part, f"member {name!r}")
        try:
            return tifffile.TiffFile(stdio.BytesIO(part.read()) if whole else _Blocks(part))
        except tifffile.TiffFileError as e:
            raise ValueError(f"member {name!r} is not a TIFF file: {e}") from None


_ARCHIVES: dict[tuple[int, str], tuple[IO, _Archive]] = {}   # by io and url; the io is held so its id stays its own


def _archive(io: IO, url: str) -> _Archive:
    if (id(io), url) not in _ARCHIVES:
        _ARCHIVES[id(io), url] = io, _Archive(io, url)
    return _ARCHIVES[id(io), url][1]


def _layout(tif: tifffile.TiffFile, name: str) -> tuple[str, tuple[int, ...], np.dtype, list[Any]]:
    """(axes, shape, dtype, pages) of one member: its pages, all of one shape and dtype, stacked along z when there
    are several. Size-1 axes other than y and x are dropped."""
    pages = list(tif.pages)
    if not pages:
        raise ValueError(f"member {name!r} is not a TIFF file: it has a TIFF header and no page")
    first, n = pages[0], len(pages)
    shapes = {(tuple(p.shape), np.dtype(p.dtype).str) for p in pages}
    if len(shapes) != 1:
        raise ValueError(f"member {name!r} has pages of several shapes or dtypes ({sorted(shapes)[:4]}); one shape "
                         "per file is read")
    imagej = tif.imagej_metadata if tif.is_imagej else None
    split = {k: imagej[k] for k in ("channels", "frames") if imagej and int(imagej.get(k) or 1) > 1}
    if split:
        raise ValueError(f"member {name!r} is an ImageJ hyperstack whose {n} pages are {split} besides z; "
                         "pages are read as z only")
    letters = ("I" if n > 1 else "") + first.axes
    shape = ((n,) if n > 1 else ()) + tuple(first.shape)
    keep = [i for i, (a, size) in enumerate(zip(letters, shape)) if size > 1 or a in "YX"]
    axes = "".join({"I": "z", **AXIS}.get(letters[i], "?") for i in keep)
    if "?" in axes or len(set(axes)) != len(axes):
        raise ValueError(f"member {name!r}: page axes {first.axes!r} {tuple(first.shape)} x {n} pages do not map "
                         "to czyx")
    return axes, tuple(shape[i] for i in keep), np.dtype(first.dtype).newbyteorder("="), pages


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """y and x from X/YResolution, in ImageJ's unit, or in centimetres where a file that is not ImageJ's says
    so (ResolutionUnit 3, as Bio-Formats writes a pixel size; inches, the tag's default, are a print
    resolution); z from ImageJ's spacing. None when the file says none of it."""
    out: dict[str, float] = {}
    page, imagej = tif.pages[0], tif.imagej_metadata if tif.is_imagej else None
    unit = page.tags["ResolutionUnit"].value if "ResolutionUnit" in page.tags else None
    scale = NM.get(str(imagej.get("unit"))) if imagej else 1e7 if unit == 3 else None
    if scale:
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = page.tags[tag].value if tag in page.tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        if "z" in axes and imagej and imagej.get("spacing"):
            out["z"] = float(imagej["spacing"]) * scale
    return out or None


def _plane(page: Any, shape: tuple[int, ...], dtype: np.dtype) -> np.ndarray:
    """One page's pixels in the rows' stored order: the Orientation tag is not applied."""
    return page.asarray(maxworkers=1).reshape(shape).astype(dtype, copy=False)


class _Member:
    """One TIFF member, read a page at a time."""

    def __init__(self, archive: _Archive, file: File):
        self._tif = archive.tiff(file, whole=False)
        self.axes, self.shape, self.dtype, self._pages = _layout(self._tif, file[0])
        self.voxel_size_nm = _voxel_size(self._tif, self.axes)
        self.access = "plane"   # a page is read from the saved inflate state before it, the others are not

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in self.axes)
        if self.axes[0] != "z":
            return _plane(self._pages[0], self.shape, self.dtype)[index].copy()
        z, rest = index[0], index[1:]
        pages = self._pages[z] if isinstance(z, slice) else [self._pages[z]]
        planes = [_plane(page, self.shape[1:], self.dtype)[rest] for page in pages]
        return np.stack(planes) if isinstance(z, slice) else planes[0].copy()


class _Objects:
    """The members that are one object's mask each, on one grid, as one array: 0 where no mask is set, and
    elsewhere the number of the mask that is, counted from 1 in the order of the members' names."""

    kept: list["_Objects"] = []     # the arrays that hold the ids they drew, the latest last

    def __init__(self, archive: _Archive, files: list[File]):
        self._archive, self._files = archive, files
        with archive.tiff(files[0], whole=True) as tif:
            self.axes, self.shape, _, _ = _layout(tif, files[0][0])
            self.voxel_size_nm = _voxel_size(tif, self.axes)
        if "c" in self.axes:
            raise ValueError(f"member {files[0][0]!r} is {self.axes} {self.shape}: a mask with samples per pixel "
                             "is not read as one object")
        self.dtype = np.dtype(np.uint16 if len(files) < 1 << 16 else np.uint32)
        self.access = "file"    # any read costs every mask whole
        self._data: np.ndarray | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self._data is None:      # drawn at the first read and kept, while it is among the last DRAWN read
            self._data = self._draw()
            _Objects.kept.append(self)
            for old in _Objects.kept[:-DRAWN]:
                old._data = None
            del _Objects.kept[:-DRAWN]
        return self._data[tuple(region.get(a, slice(None)) for a in self.axes)].copy()

    def _draw(self) -> np.ndarray:
        out = np.zeros(self.shape, self.dtype)
        planes = out if self.axes[0] == "z" else out[None]
        for number, file in enumerate(self._files, 1):
            with self._archive.tiff(file, whole=True) as tif:
                axes, shape, dtype, pages = _layout(tif, file[0])
                if (axes, shape) != (self.axes, self.shape):
                    raise ValueError(f"member {file[0]!r} is {axes} {shape}, but {self._files[0][0]!r} is "
                                     f"{self.axes} {self.shape}: the masks of one array must lie on one grid")
                for plane, page in zip(planes, pages):
                    mask = _plane(page, plane.shape, dtype)
                    if mask.any():
                        plane[mask != 0] = number
        return out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"tiff-targz-object-masks-krokicki-80 reads the members of one archive, got "
                         f"{len(src.urls)} urls")
    member, objects = src.params.get("member"), src.params.get("objects")
    for key, value in (("member", member), ("objects", objects)):
        if value is not None and not (isinstance(value, str) and value):
            raise ValueError(f"params.{key} must be a member's name in the archive or a pattern for it, got "
                             f"{value!r}")
    if member is not None and objects is not None:
        raise ValueError("params.member (one member, as it is) and params.objects (every member that matches, as "
                         "instance ids) exclude each other")
    archive = _archive(io, src.urls[0])
    if objects is not None:
        files = sorted(f for f in archive.walk() if fnmatch.fnmatchcase(f[0], objects))
        if not files:
            raise ValueError(f"{archive.url} has no member matching params.objects {objects!r}; "
                             f"{archive.offers()}")
        return _Objects(archive, files)
    for file in archive.walk():
        if fnmatch.fnmatchcase(file[0], member) if member is not None else file[0].lower().endswith(TIFF):
            return _Member(archive, file)
    what = f"member matching params.member {member!r}" if member is not None else "TIFF member (.tif, .tif.gz)"
    raise ValueError(f"{archive.url} has no {what}; {archive.offers()}")
