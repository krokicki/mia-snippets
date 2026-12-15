"""A set of single-frame Nikon ND2 files (NIS-Elements, "Ver3.0" chunk container) with one or more components
each, chosen by a glob over an HTTP directory index (or a zip), one file per z plane and the components as c:
zcyx. Also the single-page YX TIFF masks that label them, stacked the same way: zyx. `params.pair` names the
other side's glob; a file is then kept only when the other side holds a file of the same stem, and both arrays
are ordered by stem, so plane k of the masks is the mask of plane k of the images.

The `nd2` package is not on the harness allowlist, so the container is parsed here. An ND2 file is a run of
chunks, each a 16-byte header (magic 0x0ABECEDA, name length, data length, little-endian), a NUL-padded name
ending in "!" and the data. The file's last 40 bytes point at a chunk map (name -> offset). Read from it:

- `ImageAttributesLV!`: width, height, row stride, components, bit depth, frame count, compression;
- `ImageCalibrationLV|0!`: the pixel size (um), when the file states a valid one;
- `ImageDataSeq|0!`: an 8-byte time stamp, then the rows of the frame, components interleaved (y, x, c).

The two `LV` chunks are in Nikon's "lite variant" encoding, decoded by `_lite_variant`. `open_array` lists the
folders and reads the first file's metadata; every other file is opened when a plane of it is read, and `read`
asks for the rows of the region as one byte range.
"""
import math
import struct
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nd2-tiff-mask-pairs-glob-i513"
MAGIC = 0x0ABECEDA
FILE_SIGNATURE = b"ND2 FILE SIGNATURE CHUNK NAME01!"    # name of the first chunk; its data is the version
MAP_SIGNATURE = b"ND2 CHUNK MAP SIGNATURE 0000001!"     # the file's last 40 bytes: this, then the map's offset
MAP_NAME = b"ND2 FILEMAP SIGNATURE NAME 0001!"          # name of the chunk map's chunk
ATTRIBUTES, CALIBRATION, FRAME = b"ImageAttributesLV!", b"ImageCalibrationLV|0!", b"ImageDataSeq|0!"
STAMP = 8                   # the float64 (ms) before a frame's pixels
MAX_META = 16 << 20         # the largest attributes or calibration chunk decoded (they are a few hundred bytes)
MAX_DEPTH = 16              # nesting of a lite variant
SCALARS = {2: "<i", 3: "<I", 4: "<q", 5: "<Q", 6: "<d", 7: "<Q"}    # lite variant type -> struct format
COMPRESSION = {0: "lossless (zlib)", 1: "lossy"}                    # eCompression; 2 is none
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")               # classic and BigTIFF, either byte order
WILDCARDS = "*?["
T = TypeVar("T")


# -- urls: globs, and the files of two globs that share a stem

def _split(url: str) -> tuple[str, str | None]:
    """(container, member or glob) of `<container>::<member>`, or (url, None): the `::` of the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _cut(name: str) -> str:
    return repr(name if len(name) <= 80 else name[:77] + "...")


def _offers(names: list[str]) -> str:
    """What a folder or zip holds, for an error: its subfolders, and its files by folder and extension."""
    folders = [n for n in names if n.endswith("/")]
    kinds: dict[str, list[str]] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            ext = base[base.rfind("."):] if "." in base else ""
            kinds.setdefault(f"{folder}/*{ext}" if folder else f"*{ext}", []).append(n)
    parts = [f"{len(v)} x {_cut(k)} (e.g. {_cut(v[0])})" for k, v in sorted(kinds.items())[:12]]
    if len(kinds) > 12:
        parts.append(f"... and {len(kinds) - 12} more kinds")
    if folders:
        parts.append("subfolders " + ", ".join(_cut(f) for f in folders[:12]) + (", ..." if len(folders) > 12 else ""))
    return "; ".join(parts) or "nothing"


def _expand(io: IO, url: str, what: str) -> list[str]:
    """The files `url` stands for, sorted by name (io.expand); a glob that matches nothing names what is there."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, pattern = _split(url)
        if pattern is None:
            raise
        raise ValueError(f"{what}: {e}. {container} holds: {_offers(io.list(container))}") from None


def _stems(io: IO, url: str, what: str) -> tuple[dict[str, str], str]:
    """({stem: file url}, ending) of a glob url: the ending is the pattern's text after its last wildcard, a
    file's stem its name (without folders) before that ending."""
    container, pattern = _split(url)
    if pattern is None or not any(ch in pattern for ch in WILDCARDS):
        raise ValueError(f"{what} {url!r} is not a glob url. With params.pair both the array's url and "
                         "params.pair are `<dir url>/::<glob>` (an HTTP directory index) or `<zip url>::<glob>`, "
                         "e.g. 'https://host/run/::*.nd2' and 'https://host/run/masks/::*_mask.tiff'")
    ending = pattern[max(pattern.rfind(ch) for ch in "*?]") + 1:]
    stems: dict[str, str] = {}
    for u in _expand(io, url, what):
        name = u[len(container) + (0 if container.endswith("/") else 2):]
        stem = name[:len(name) - len(ending)].rpartition("/")[2]
        if stem in stems:
            raise ValueError(f"{what}: {_cut(stems[stem])} and {_cut(u)} have the same stem {_cut(stem)}; "
                             "narrow the glob to one folder")
        stems[stem] = u
    return stems, ending


# -- ND2

def _at(fh: BinaryIO, url: str, offset: int, n: int) -> bytes:
    fh.seek(offset)
    buf = fh.read(n)
    if len(buf) != n:
        raise ValueError(f"{url}: file ends inside bytes {offset}..{offset + n}")
    return buf


def _lite_variant(data: bytes, pos: int, end: int, depth: int = 0) -> dict[str, object]:
    """Decode the entries in data[pos:end]: each a type byte, a name length in UTF-16 units, the name, the value.
    A level (type 11) nests; byte arrays are skipped. Raises ValueError on anything that does not fit."""
    out: dict[str, object] = {}
    try:
        while pos < end:
            start = pos
            kind, n = data[pos], data[pos + 1]
            pos += 2
            name = data[pos:pos + 2 * n].decode("utf-16-le").rstrip("\0")
            pos += 2 * n
            if kind == 1:
                value: object = data[pos] != 0
                pos += 1
            elif kind in SCALARS:
                value = struct.unpack_from(SCALARS[kind], data, pos)[0]
                pos += struct.calcsize(SCALARS[kind])
            elif kind == 8:                 # NUL-terminated UTF-16 string
                stop = pos
                while data[stop:stop + 2] not in (b"\0\0", b""):
                    stop += 2
                value = data[pos:stop].decode("utf-16-le")
                pos = stop + 2
            elif kind == 9:                 # byte array: skipped
                value = None
                pos += 8 + struct.unpack_from("<Q", data, pos)[0]
            elif kind == 11:                # level: item count, length from the entry's start, entries, offsets
                count, length = struct.unpack_from("<IQ", data, pos)
                if depth >= MAX_DEPTH or not pos + 12 <= start + length <= end:
                    raise ValueError(f"bad level {name!r}")
                value = _lite_variant(data, pos + 12, start + length, depth + 1)
                pos = start + length + 8 * count
            else:
                raise ValueError(f"unknown entry type {kind} for {name!r}")
            if pos > end:
                raise ValueError(f"entry {name!r} runs past its level")
            out[name] = value
    except (IndexError, struct.error, UnicodeDecodeError) as e:
        raise ValueError(f"truncated or malformed lite variant: {e}") from None
    return out


class _Nd2:
    """What one ND2 file says about its one frame; holds no file handle."""
    kind = "ND2"
    by_rows = True

    def __init__(self, fh: BinaryIO, url: str):
        self._url = url
        self._size = fh.seek(0, 2)
        if self._size < 16 + len(FILE_SIGNATURE) + 40:
            raise ValueError(f"{url}: {self._size} bytes, too short for an ND2 file")
        if struct.unpack("<I", _at(fh, url, 0, 4))[0] != MAGIC or _at(fh, url, 16, 32) != FILE_SIGNATURE:
            raise ValueError(f"{url}: neither a TIFF nor an ND2 file (no chunk magic and file signature at the "
                             "start); the older JPEG2000-based ND2 is not read")
        version = self._chunk(fh, 0, FILE_SIGNATURE, 64)[:6]
        if version != b"Ver3.0":
            raise ValueError(f"{url}: ND2 container version {version!r}, only 'Ver3.0' is read")
        chunks = self._chunk_map(fh)

        attrs = self._variant(fh, chunks, ATTRIBUTES).get("SLxImageAttributes")
        if not isinstance(attrs, dict):
            raise ValueError(f"{url}: {ATTRIBUTES.decode()} has no SLxImageAttributes")
        try:
            nx, ny, comp = (self._count(attrs, k) for k in ("uiWidth", "uiHeight", "uiComp"))
            bits, frames = self._count(attrs, "uiBpcInMemory"), self._count(attrs, "uiSequenceCount")
        except KeyError as e:
            raise ValueError(f"{url}: SLxImageAttributes has no {e.args[0]}") from None
        if frames != 1:
            raise ValueError(f"{url}: the file holds {frames} frames (uiSequenceCount); this snippet stacks files "
                             "of one frame each and does not interpret a file's T, Z or XY loops (nd2-http reads "
                             "one frame of such a file with params.frame)")
        compression = attrs.get("eCompression", 2)
        if compression != 2:
            raise ValueError(f"{url}: eCompression {compression!r} "
                             f"({COMPRESSION.get(compression, 'unknown')}); only uncompressed frames are read")
        if bits not in (8, 16) or attrs.get("ePixelType", 1) != 1:
            raise ValueError(f"{url}: uiBpcInMemory {bits}, ePixelType {attrs.get('ePixelType')!r}; "
                             "only unsigned 8- and 16-bit pixels are read")
        self.dtype = np.dtype(np.uint8 if bits == 8 else np.uint16)
        self._stored = self.dtype.newbyteorder("<")
        self._packed = nx * comp * self._stored.itemsize
        stride = attrs.get("uiWidthBytes", self._packed)    # bytes from one row to the next; may pad the row
        if isinstance(stride, bool) or not isinstance(stride, int) or stride < self._packed:
            raise ValueError(f"{url}: uiWidthBytes {stride!r} is less than a row of {self._packed} bytes")
        self._stride = stride
        self.shape: tuple[int, ...] = (comp, ny, nx)

        if FRAME not in chunks:
            raise ValueError(f"{url}: the chunk map has no {FRAME.decode()}")
        start, length = self._header(fh, chunks[FRAME], FRAME)
        if length < STAMP + ny * stride:
            raise ValueError(f"{url}: {FRAME.decode()} holds {length} bytes, less than a time stamp and "
                             f"{ny} rows of {stride} bytes")
        self._data = start + STAMP

        self.voxel_size_nm: dict[str, float] | None = None
        if CALIBRATION in chunks:
            cal = self._variant(fh, chunks, CALIBRATION).get("SLxCalibration")
            um = cal.get("dCalibration") if isinstance(cal, dict) else None
            # dAspect other than 1 is not interpreted (which axis it scales is not documented): no voxel size
            if (isinstance(cal, dict) and cal.get("bValid") is True and isinstance(um, float)
                    and math.isfinite(um) and um > 0 and cal.get("dAspect", 1.0) == 1.0):
                self.voxel_size_nm = {"y": um * 1000.0, "x": um * 1000.0}

    @staticmethod
    def _count(attrs: dict, key: str) -> int:
        value = attrs[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 1 << 31:
            raise ValueError(f"SLxImageAttributes.{key} is {value!r}")
        return value

    def _header(self, fh: BinaryIO, offset: int, name: bytes) -> tuple[int, int]:
        """(data offset, data length) of the chunk whose header is at `offset`, which must be named `name`."""
        if not 0 <= offset <= self._size - 16:
            raise ValueError(f"{self._url}: chunk {name.decode()} at {offset} is outside the file")
        magic, name_len, length = struct.unpack("<IIQ", _at(fh, self._url, offset, 16))
        start = offset + 16 + name_len
        if magic != MAGIC or name_len < len(name) or start + length > self._size:
            raise ValueError(f"{self._url}: no valid chunk header for {name.decode()} at {offset}")
        if _at(fh, self._url, offset + 16, len(name)) != name:
            raise ValueError(f"{self._url}: the chunk at {offset} is not {name.decode()}")
        return start, length

    def _chunk(self, fh: BinaryIO, offset: int, name: bytes, limit: int) -> bytes:
        start, length = self._header(fh, offset, name)
        if length > limit:
            raise ValueError(f"{self._url}: chunk {name.decode()} is {length} bytes, more than {limit}")
        return _at(fh, self._url, start, length)

    def _chunk_map(self, fh: BinaryIO) -> dict[bytes, int]:
        """Chunk name -> offset of its header, from the map the file's last 40 bytes point at."""
        tail = _at(fh, self._url, self._size - 40, 40)
        if tail[:32] != MAP_SIGNATURE:
            raise ValueError(f"{self._url}: no chunk map signature at the end of the file (truncated?)")
        data = self._chunk(fh, struct.unpack("<Q", tail[32:])[0], MAP_NAME, self._size)
        chunks: dict[bytes, int] = {}
        pos = 0
        while True:     # entries: a name ending in "!", then offset and size as uint64; the signature ends them
            stop = data.find(b"!", pos)
            if stop < 0 or stop + 17 > len(data) or data[pos:stop + 1] == MAP_SIGNATURE:
                return chunks
            chunks[data[pos:stop + 1]] = struct.unpack_from("<Q", data, stop + 1)[0]
            pos = stop + 17

    def _variant(self, fh: BinaryIO, chunks: dict[bytes, int], name: bytes) -> dict[str, object]:
        if name not in chunks:
            raise ValueError(f"{self._url}: the chunk map has no {name.decode()}")
        data = self._chunk(fh, chunks[name], name, MAX_META)
        try:
            return _lite_variant(data, 0, len(data))
        except ValueError as e:
            raise ValueError(f"{self._url}: {name.decode()}: {e}") from None

    def rows(self, fh: BinaryIO, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of every component at full width, (c, rows, x): one byte range."""
        comp, _, nx = self.shape
        buf = _at(fh, self._url, self._data + lo * self._stride, (hi - lo) * self._stride)
        block = np.frombuffer(buf, np.uint8).reshape(hi - lo, self._stride)[:, :self._packed]   # drop row padding
        return np.ascontiguousarray(block).view(self._stored).reshape(hi - lo, nx, comp).transpose(2, 0, 1)


# -- TIFF masks

class _Tiff:
    """What one TIFF says about its one YX page; holds no file handle."""
    kind = "TIFF"
    voxel_size_nm: dict[str, float] | None = None   # a mask is on the grid of the image it labels

    def __init__(self, fh: BinaryIO, url: str):
        self._url = url
        fh.seek(0)                                  # tifffile reads a handle from where it stands
        with tifffile.TiffFile(fh) as tif:
            series, page = tif.series[0], tif.pages[0]
            if len(tif.series) != 1 or series.axes != "YX":
                raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.series)} "
                                 "series; this snippet reads single-page YX TIFFs (one mask per image)")
            self.shape: tuple[int, ...] = (int(series.shape[0]), int(series.shape[1]))
            self.dtype = np.dtype(series.dtype).newbyteorder("=")
            if self.dtype.kind not in "biuf":
                raise ValueError(f"{url}: TIFF samples of type {self.dtype}; this snippet reads numbers")
            self._stored = self.dtype.newbyteorder(tif.byteorder)
            # uncompressed samples stored in one run, row after row: rows can be asked for as a byte range
            plain = (bool(page.is_contiguous) and int(page.compression) == 1 and int(page.predictor) == 1
                     and int(page.fillorder) == 1 and not page.is_tiled
                     and sum(page.databytecounts) == self.shape[0] * self.shape[1] * self.dtype.itemsize)
            self._data = int(page.dataoffsets[0]) if plain else None
        self.by_rows = self._data is not None

    def rows(self, fh: BinaryIO, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) at full width, (rows, x): one byte range of an uncompressed page whose strips follow
        each other; any other page (compressed, tiled, strips apart) is decoded whole by tifffile."""
        nx = self.shape[1]
        if self._data is None:
            fh.seek(0)
            with tifffile.TiffFile(fh) as tif:
                return np.asarray(tif.pages[0].asarray()).reshape(self.shape)[lo:hi]
        row = nx * self._stored.itemsize
        return np.frombuffer(_at(fh, self._url, self._data + lo * row, (hi - lo) * row), self._stored).reshape(-1, nx)


# -- the stack

def _says(f: _Nd2 | _Tiff) -> str:
    size = "no pixel size" if f.voxel_size_nm is None else f"{f.voxel_size_nm['y']:g} nm per pixel"
    return f"{f.kind} {f.dtype} {'x'.join(map(str, f.shape))}" + ("" if f.kind == "TIFF" else f", {size}")


def _same_size(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(math.isclose(a[k], b[k], rel_tol=1e-6) for k in "yx")


class _Stack:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._files: dict[int, _Nd2 | _Tiff] = {}       # per file, parsed when first read
        self._staged: set[int] = set()                  # files that could not be read by range
        first = self._with(0, lambda fh: self._file(0, fh))
        self.axes = "zcyx" if isinstance(first, _Nd2) else "zyx"
        self.shape: tuple[int, ...] = (len(urls), *first.shape)
        self.dtype = first.dtype
        self.voxel_size_nm = first.voxel_size_nm        # y and x; z is a file index, not a length
        # Several files: one file per plane and each costs requests of its own (HEAD, metadata, rows), so the
        # plane is the read unit. One file: its rows by range, or the whole file where ranges will not do.
        self.access = "plane" if len(urls) > 1 else "chunk" if first.by_rows and not self._staged else "file"

    def _with(self, k: int, use: Callable[[BinaryIO], T]) -> T:
        """`use` on file k, opened by range; a file that cannot be (a deflated zip member, a server without
        Range or Content-Length: NeedsFetch at open or at the first read) is staged whole."""
        if k not in self._staged:
            try:
                with self._io.open(self._urls[k]) as fh:
                    return use(fh)
            except NeedsFetch:
                self._staged.add(k)
        with open(self._io.fetch(self._urls[k]), "rb") as fh:
            return use(fh)

    def _file(self, k: int, fh: BinaryIO) -> _Nd2 | _Tiff:
        """File k's layout, checked against the first file's."""
        if k not in self._files:
            url = self._urls[k]
            fh.seek(0)
            f = _Tiff(fh, url) if fh.read(4) in TIFF_MAGIC else _Nd2(fh, url)
            if k > 0:
                first = self._files[0]
                if (f.kind != first.kind or f.shape != first.shape or f.dtype != first.dtype
                        or not _same_size(f.voxel_size_nm, first.voxel_size_nm)):
                    raise ValueError(f"{url}: {_says(f)}, but the first file ({self._urls[0]}) is {_says(first)}. "
                                     "The files of one array must agree: bind those of another size or pixel "
                                     "size as an array of their own, each with a glob that matches only its files")
            self._files[k] = f
        return self._files[k]

    def _plane(self, k: int, index: tuple[int | slice, ...]) -> np.ndarray:
        y, x = index[-2:]
        ny = self.shape[-2]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty(self.shape[1:], self.dtype)[index]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._with(k, lambda fh: self._file(k, fh).rows(fh, lo, hi))    # (c, rows, x) or (rows, x)
        out = block[index[:-2]]
        if not isinstance(y, slice):
            out = out[..., 0, :]
        elif rows.step != 1:
            out = out[..., np.asarray(rows) - lo, :]
        return np.array(out[..., x], dtype=self.dtype, order="C")   # a copy: it does not hold the file's bytes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], index)     # IndexError when out of range, like numpy
        planes = [self._plane(k, index) for k in range(len(self._urls))[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *index)]


def open_array(src: Source, io: IO) -> Array:
    pair = src.params.get("pair")
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    if pair is None:
        urls = [u for url in src.urls for u in _expand(io, url, "the array's url")]
        if len(set(urls)) != len(urls):
            raise ValueError("the urls (after glob expansion) name the same file twice")
        return _Stack(io, urls)
    if not isinstance(pair, str) or len(src.urls) != 1:
        raise ValueError(f"params.pair is one glob url (a string), and the array then has exactly one url, a glob "
                         f"url too; got params.pair {pair!r} and {len(src.urls)} urls")
    mine, ending = _stems(io, src.urls[0], "the array's url")
    theirs, other = _stems(io, pair, "params.pair")
    both = sorted(mine.keys() & theirs.keys())
    if not both:
        raise ValueError(
            f"no file of {src.urls[0]} has a partner in params.pair {pair}. A file pairs with the one whose name "
            f"is the same before the text that follows its glob's last wildcard ({ending!r} here, {other!r} "
            f"there); the {len(mine)} names here begin {', '.join(_cut(s) for s in sorted(mine)[:3])} and the "
            f"{len(theirs)} there {', '.join(_cut(s) for s in sorted(theirs)[:3])}")
    return _Stack(io, [mine[s] for s in both])
