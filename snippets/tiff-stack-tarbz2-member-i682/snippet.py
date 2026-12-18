"""One multi-page TIFF stack that is a member of a bzip2-compressed tar archive (`.tar.bz2`), its pages stacked
along z in the file's page order (`zyx`; `yx` for a file of one page). Every page is one grey plane of one shape
and dtype, as ImageJ saves a stack; the values are the stored samples.

A tar.bz2 has no index of members, and its bytes cannot be asked for by member, so the archive is staged whole
with `io.fetch`. bzip2 is a row of blocks that inflate independently, so `open_array` inflates every block once,
to list the tar and to read the member's TIFF directories, and keeps where each block starts; `read` then
inflates only the blocks that hold the rows it is asked for. An uncompressed page is read by the bytes of those
rows, a compressed one by the strips they lie in.
"""
import bz2
import io as stdio
import re
import tarfile
from bisect import bisect_right
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BLOCK = 0x314159265359      # the 48 bits that start a bzip2 block, at any bit of the file
END = 0x177245385090        # the 48 bits that end a bzip2 stream; the stream's CRC follows
PIECE = 4 << 20             # bytes of the archive searched for those bits at a time
TRIES = 4                   # how many following marks are tried as a block's end (a mark may be chance bits)
KEPT = 4                    # inflated blocks kept in memory
SHOWN = 12                  # member names, or kinds of page, quoted in an error
PALETTE_MODES = ("index",)
# a length unit as ImageJ writes it -> nanometres (micro sign, Greek mu, ImageJ's escaped form)
NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6, "cm": 1e7}
Region = dict[str, int | slice]


def _marks(path: Path) -> list[tuple[int, bool]]:
    """(bit offset, starts a block) of every block start and stream end in the file, in file order. bzip2 packs
    bits, so a mark begins at any bit of a byte: the file is searched once per bit shift."""
    wanted = ((BLOCK.to_bytes(6, "big"), True), (END.to_bytes(6, "big"), False))
    found: set[tuple[int, bool]] = set()
    with open(path, "rb") as fh:
        base, tail = 0, b""
        while piece := fh.read(PIECE):
            buf = tail + piece
            a = np.frombuffer(buf, np.uint8)
            for shift in range(8):
                shifted = buf if shift == 0 else ((a[:-1] << shift) | (a[1:] >> (8 - shift))).tobytes()
                for magic, block in wanted:
                    at = shifted.find(magic)
                    while at >= 0:
                        found.add(((base + at) * 8 + shift, block))
                        at = shifted.find(magic, at + 1)
            tail = buf[-6:]     # a mark that starts in the last bytes is found with the next piece
            base += len(buf) - len(tail)
    return sorted(found)


class _Inflated:
    """The inflated bytes of one bzip2 file, read at any offset. The blocks are inflated in file order, each
    once, to learn where its bytes lie in the inflated file; after that a read inflates the blocks it touches."""

    def __init__(self, path: Path, address: str):
        self.address = address
        self._fh = open(path, "rb")
        head = self._fh.read(4)
        if len(head) < 4 or head[:3] != b"BZh" or head[3:] not in b"123456789":
            raise ValueError(f"{address}: not a bzip2 file (its first bytes are {head!r}); this snippet reads a "
                             ".tar.bz2 archive")
        self._marks = _marks(path)
        self._next = 0                              # index in _marks of the next block to add
        self._bits: list[tuple[int, int]] = []      # per block: its first bit and the bit after its last
        self._starts: list[int] = []                # per block: the offset of its first inflated byte
        self._size = 0                              # inflated bytes of the blocks added so far
        self._kept: dict[int, bytes] = {}           # the blocks inflated last

    def _inflate(self, first: int, end: int) -> bytes:
        """The block in bits [first, end) of the file, inflated: its bits are moved to a byte boundary and made
        a bzip2 stream of one block, whose stream CRC is the block's own. bz2 checks that CRC."""
        bits = end - first
        if bits < 80:
            raise ValueError("too short for a block")
        lo, hi = first // 8, (end + 7) // 8
        self._fh.seek(lo)
        n = (int.from_bytes(self._fh.read(hi - lo), "big") >> (hi * 8 - end)) & ((1 << bits) - 1)
        crc = (n >> (bits - 80)) & 0xFFFFFFFF       # the 32 bits behind the block's 48-bit mark
        n = (((n << 48) | END) << 32) | crc
        bits += 80
        return bz2.decompress(b"BZh9" + (n << (-bits % 8)).to_bytes((bits + 7) // 8, "big"))

    def _grow(self) -> bool:
        """Add the next block to the index; False when the file has no further block."""
        marks = self._marks
        while self._next < len(marks) and not marks[self._next][1]:
            self._next += 1         # a stream's end; a further stream's first block may follow
        if self._next >= len(marks):
            return False
        first = marks[self._next][0]
        for k in range(self._next + 1, min(self._next + 1 + TRIES, len(marks))):
            try:
                data = self._inflate(first, marks[k][0])
            except (OSError, ValueError, EOFError):
                continue            # this mark is chance bits inside the block's data, not its end
            self._next = k
            if data:
                self._bits.append((first, marks[k][0]))
                self._starts.append(self._size)
                self._size += len(data)
                self._keep(len(self._bits) - 1, data)
            return True
        raise ValueError(f"{self.address}: the bzip2 block at bit {first} does not inflate (a damaged file, or "
                         "one cut short)")

    def _keep(self, i: int, data: bytes) -> None:
        self._kept[i] = data
        while len(self._kept) > KEPT:
            del self._kept[next(iter(self._kept))]

    def _block(self, i: int) -> bytes:
        data = self._kept.get(i)
        if data is None:
            data = self._inflate(*self._bits[i])
            self._keep(i, data)
        return data

    def size(self) -> int:
        while self._grow():
            pass
        return self._size

    def read_at(self, offset: int, n: int) -> bytes:
        """Up to n inflated bytes from offset; fewer only at the end of the file."""
        out: list[bytes] = []
        while n > 0:
            while offset >= self._size and self._grow():
                pass
            if offset >= self._size:
                break
            i = bisect_right(self._starts, offset) - 1
            piece = self._block(i)[offset - self._starts[i]:offset - self._starts[i] + n]
            out.append(piece)
            offset += len(piece)
            n -= len(piece)
        return b"".join(out)


class _Window(stdio.RawIOBase):
    """Bytes [offset, offset + size) of an inflated file as a seekable binary file: the tar itself (size None:
    to its end) for tarfile, or one member for tifffile."""

    def __init__(self, src: _Inflated, offset: int = 0, size: int | None = None):
        super().__init__()
        self._src, self._offset, self._length, self._pos = src, offset, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def _end(self) -> int:
        if self._length is None:
            self._length = self._src.size() - self._offset
        return self._length

    def seek(self, pos: int, whence: int = 0) -> int:
        base = 0 if whence == 0 else self._pos if whence == 1 else self._end()
        self._pos = max(0, base + pos)
        return self._pos

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile hands in arrays of wider items
        n = len(view) if self._length is None else max(0, min(len(view), self._length - self._pos))
        data = self._src.read_at(self._offset + self._pos, n)
        view[:len(data)] = data
        self._pos += len(data)
        return len(data)


def _ramp(colormap: np.ndarray) -> bool:
    """Whether a TIFF colour map is a linear grey ramp from black: entry i is the grey i times a constant, the
    same in red, green and blue. The index of such a palette is the pixel's grey value."""
    c = np.asarray(colormap).astype(np.int64)
    top = c.shape[1] - 1
    return bool(top > 0 and c[0, top] > 0 and (c == c[0]).all() and
                (c[0] * top == np.arange(top + 1) * c[0, top]).all())


class _Kind(NamedTuple):
    """What the pages of one stack agree in."""
    axes: str
    shape: tuple[int, ...]
    dtype: str
    bits: int
    photometric: str

    def __str__(self) -> str:
        return f"axes {self.axes} shape {self.shape} {self.dtype} ({self.bits} bits, {self.photometric})"


def _kind(page: tifffile.TiffPage) -> _Kind:
    return _Kind(page.axes, tuple(page.shape), str(page.dtype), page.bitspersample,
                 tifffile.PHOTOMETRIC(page.photometric).name)


def _runs(numbers: list[int]) -> str:
    """Page numbers as ranges: 0-29, 31."""
    out: list[str] = []
    for n in numbers:
        if out and n == last + 1:
            out[-1] = f"{first}-{n}"
        else:
            first = n
            out.append(str(n))
        last = n
    return ", ".join(out[:SHOWN]) + (", ..." if len(out) > SHOWN else "")


class _Stack:
    """The pages of one TIFF member as planes along z, opened over the inflated tar without reading pixel data."""

    def __init__(self, src: _Inflated, name: str, offset: int, size: int, palette: str | None):
        self.where = where = f"{src.address} member {name!r}"
        self._src, self._offset, self._size = src, offset, size
        try:
            tif = tifffile.TiffFile(_Window(src, offset, size), name=name.rsplit("/", 1)[-1])
        except tifffile.TiffFileError as e:
            raise ValueError(f"{where} is not a TIFF file ({e}); choose another with params.member") from None
        pages = [p for p in tif.pages]      # every directory of the file, in file order
        if not pages:
            raise ValueError(f"{where} holds no page")
        kinds: dict[_Kind, list[int]] = {}
        for i, p in enumerate(pages):
            if p.dtype is None:
                raise ValueError(f"{where}: page {i} ({p.bitspersample} bits per sample, sample format "
                                 f"{p.sampleformat}) has no numpy dtype and is not read by this snippet")
            kinds.setdefault(_kind(p), []).append(i)
        if len(kinds) > 1:
            seen = "; ".join(f"pages {_runs(v)}: {k}" for k, v in list(kinds.items())[:SHOWN])
            raise ValueError(f"{where}: its {len(pages)} pages are not one stack, they differ in shape or type "
                             f"({seen}). This snippet reads a file whose pages are the planes of one stack")
        first = pages[0]
        kind = _kind(first)
        if first.axes != "YX":
            raise ValueError(f"{where}: its pages are {kind}; this snippet reads grey pages (axes YX), one "
                             "z plane each, not pages with samples per pixel or a depth")
        meta = (tif.imagej_metadata or {}) if tif.is_imagej else {}
        count, virtual = len(pages), False
        if tif.is_ome:
            raise ValueError(f"{where} is an OME-TIFF: its OME-XML says which plane each page is, and this "
                             "snippet does not read it (it takes the pages in file order as z)")
        if meta:
            said = {k: meta[k] for k in ("images", "channels", "slices", "frames") if k in meta}
            if int(meta.get("channels", 1)) > 1 or int(meta.get("frames", 1)) > 1:
                raise ValueError(f"{where} is an ImageJ hyperstack ({said}): its pages are channels or time "
                                 "points as well as slices, and this snippet reads pages that are z planes only")
            images = int(meta.get("images", 1))
            if count == 1 and images > 1:
                # ImageJ writes one directory for a stack over 4 GB: the planes follow each other from the
                # first strip's offset, uncompressed
                count, virtual = images, True
            elif images != count:
                raise ValueError(f"{where}: its ImageJ description says {said} but the file has {count} pages")
        if first.photometric == tifffile.PHOTOMETRIC.PALETTE and palette != "index":
            for i, p in enumerate(pages):
                if p.colormap is None or not _ramp(p.colormap):
                    cmap = None if p.colormap is None else np.asarray(p.colormap)[:, :4].T.tolist()
                    raise ValueError(f"{where}: page {i} is a palette page whose colour map is not a linear grey "
                                     f"ramp (its first entries as [r, g, b]: {cmap}), so its stored indices are "
                                     "not grey values. Set params.palette: index to read the indices (an "
                                     "indexed mask)")
        self._rows, self._width = first.shape
        self.dtype = np.dtype(first.dtype).newbyteorder("=")
        self._stored = self.dtype.newbyteorder(tif.byteorder)       # the samples as the file's bytes hold them
        self._rowbytes = self._width * self.dtype.itemsize
        self._pages, self._virtual = pages, virtual
        # plain: the page's strips hold its rows as they are, so a row is a byte range of the file
        self._plain = [self._is_plain(p, counted=not virtual) for p in pages]
        if virtual:
            end = first.dataoffsets[0] + count * self._rows * self._rowbytes if self._plain[0] else None
            if end is None or end > size:
                raise ValueError(f"{where}: its ImageJ description says {count} images in one directory, which "
                                 "is read only when they lie uncompressed behind each other in the file; "
                                 f"this file is {size} bytes and its page is {kind}, compression "
                                 f"{tifffile.COMPRESSION(first.compression).name}")
        self.axes = "zyx" if count > 1 else "yx"
        self.shape = ((count,) if count > 1 else ()) + (self._rows, self._width)
        self.voxel_size_nm = _voxel_size(first, meta, self.axes)
        self.access = "plane"       # a page is one plane; a region of it costs the bzip2 blocks of its rows

    def _is_plain(self, page: tifffile.TiffPage, counted: bool) -> bool:
        """Whether the page's strips hold its rows as they are. `counted`: the strips' byte counts must cover
        their rows (not asked of the one directory of an ImageJ stack over 4 GB, whose count is of one plane)."""
        per = self._per(page)
        return bool(page.compression == 1 and page.predictor == 1 and page.fillorder == 1 and not page.is_tiled
                    and page.samplesperpixel == 1 and page.bitspersample == self.dtype.itemsize * 8
                    and len(page.dataoffsets) == -(-self._rows // per)
                    and (not counted or all(n >= min(per, self._rows - i * per) * self._rowbytes
                                            for i, n in enumerate(page.databytecounts))))

    def _per(self, page: tifffile.TiffPage) -> int:
        """Rows per strip; a page without the tag is one strip."""
        return min(page.rowsperstrip, self._rows) if page.rowsperstrip > 0 else self._rows

    def _bytes(self, offset: int, n: int, what: str) -> bytes:
        data = self._src.read_at(self._offset + offset, n) if offset + n <= self._size else b""
        if len(data) != n:
            raise ValueError(f"{self.where}: {what} ends behind the member's last byte (truncated?)")
        return data

    def rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane k as (rows, X). A plain page gives the bytes of those rows; a compressed
        stripped page decodes the strips they lie in and no others; a tiled page is decoded whole."""
        if hi <= lo:
            return np.empty((0, self._width), self.dtype)
        page = self._pages[0 if self._virtual else k]
        shift = k * self._rows * self._rowbytes if self._virtual else 0
        per = self._per(page)
        parts = []
        if self._plain[0 if self._virtual else k]:
            if self._virtual:       # the planes are one run of bytes, whatever the one directory's strips say
                per, offsets = self._rows, [page.dataoffsets[0]]
            else:
                offsets = list(page.dataoffsets)
            for i in range(lo // per, -(-hi // per)):
                a, b = max(lo, i * per), min(hi, (i + 1) * per)
                data = self._bytes(offsets[i] + shift + (a - i * per) * self._rowbytes, (b - a) * self._rowbytes,
                                   f"plane {k} rows {a}..{b}")
                parts.append(np.frombuffer(data, self._stored).reshape(b - a, self._width))
            out = np.concatenate(parts) if len(parts) > 1 else parts[0]
        elif page.is_tiled or len(page.dataoffsets) != -(-self._rows // per):
            out = np.asarray(page.asarray()).reshape(self._rows, self._width)[lo:hi]
        else:
            for i in range(lo // per, -(-hi // per)):
                data = self._bytes(page.dataoffsets[i], page.databytecounts[i], f"plane {k} strip {i}")
                strip = page.decode(data, i)[0]
                if strip is None:
                    raise ValueError(f"{self.where}: plane {k} strip {i} holds no data")
                n = min(per, self._rows - i * per)
                parts.append(np.asarray(strip).reshape(-1, self._width)[:n])
                if len(parts[-1]) != n:
                    raise ValueError(f"{self.where}: plane {k} strip {i} decodes to {len(parts[-1])} rows, "
                                     f"{n} expected")
            out = np.concatenate(parts)[lo - lo // per * per:][:hi - lo]
        if out.shape != (hi - lo, self._width):
            raise ValueError(f"{self.where}: plane {k} rows {lo}..{hi} decode to shape {out.shape}, "
                             f"{(hi - lo, self._width)} expected")
        return out.astype(self.dtype, copy=False)

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        count = self.shape[0]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(count)[sel], region)       # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(count)[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in "yx")
            return np.empty((0,) + np.empty(self.shape[1:], bool)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        """The region of plane k, as yx."""
        ysel = region.get("y", slice(None))
        if isinstance(ysel, slice):
            r = range(self._rows)[ysel]
            lo, hi = (min(r[0], r[-1]), max(r[0], r[-1]) + 1) if len(r) else (0, 0)
            rel: int | slice = slice(r.start - lo, r.stop - lo if r.stop >= lo else None, r.step)
        else:
            lo = range(self._rows)[ysel]
            hi, rel = lo + 1, 0
        return self.rows(k, lo, hi)[rel, region.get("x", slice(None))].copy()


def _voxel_size(page: tifffile.TiffPage, meta: dict, axes: str) -> dict[str, float] | None:
    """What the first page states: y and x from X/YResolution in ImageJ's `unit`, or in centimetres
    (ResolutionUnit 3) for a file without ImageJ's; z from ImageJ's `spacing` in that unit. Pixels per inch are
    a print resolution and no voxel size. None when the file states none."""
    unit = meta.get("unit")
    scale = NM.get(unit) if isinstance(unit, str) else None
    if scale is None and not meta and "ResolutionUnit" in page.tags and int(page.tags["ResolutionUnit"].value) == 3:
        scale = NM["cm"]
    if scale is None:
        return None
    out: dict[str, float] = {}
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        value = page.tags[tag].value if tag in page.tags else None
        if isinstance(value, tuple) and len(value) == 2 and value[0] > 0 and value[1] > 0:
            out[a] = value[1] / value[0] * scale
    spacing = meta.get("spacing")
    if "z" in axes and isinstance(spacing, (int, float)) and spacing > 0:
        out["z"] = float(spacing) * scale
    return out or None


def _is_tiff(name: str) -> bool:
    base = name.rsplit("/", 1)[-1]
    return base.lower().endswith((".tif", ".tiff")) and not base.startswith("._")   # ._x: macOS AppleDouble


def _offer(sizes: dict[str, int]) -> str:
    """What an archive holds, for an error: its regular members with their sizes."""
    names = sorted(sizes)
    return f"{len(names)} regular members: " + ", ".join(f"{n!r} ({sizes[n]} bytes)" for n in names[:SHOWN]) + \
        (f", and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def open_array(src: Source, io: IO) -> Array:
    member, palette = src.params.get("member"), src.params.get("palette")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be a member's name in the tar, or a glob for it, got {member!r}")
    if palette is not None and palette not in PALETTE_MODES:
        raise ValueError(f"params.palette must be one of {PALETTE_MODES}, got {palette!r}")
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one member of one tar.bz2 archive, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url:
        raise ValueError(f"{url}: give the archive's plain url; its member is chosen by params.member, not by ::")
    inflated = _Inflated(io.fetch(url), url)
    found: dict[str, tuple[int, int]] = {}      # regular member -> (offset of its data in the tar, its size)
    try:
        with tarfile.open(fileobj=_Window(inflated), mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                if info.name in found:
                    raise ValueError(f"{url}: the tar holds {info.name!r} twice")
                found[info.name] = (info.offset_data, info.size)
    except tarfile.TarError as e:
        raise ValueError(f"{url}: the bzip2 file does not hold a tar archive ({e})") from None
    sizes = {n: s for n, (_, s) in found.items()}
    chosen = [n for n in found if (n == member or fnmatchcase(n, member) if member is not None else _is_tiff(n))]
    if member in found:
        chosen = [member]       # a full name is that member, also where its characters read as a glob
    if len(chosen) != 1:
        what = "members ending in .tif or .tiff" if member is None else f"members matching params.member {member!r}"
        raise ValueError(f"{url} has {len(chosen)} {what}, and this snippet reads one; set params.member to one "
                         f"member's name. The archive holds {_offer(sizes)}")
    return _Stack(inflated, chosen[0], *found[chosen[0]], palette)
