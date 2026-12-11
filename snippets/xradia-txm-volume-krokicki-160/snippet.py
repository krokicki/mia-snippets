"""The image stack of one Zeiss / Xradia TXM file (.txm: the reconstructed volume of an X-ray microscope scan), at a
plain URL or in a stored zip member, as zyx.

A .txm is an OLE2 compound file (the container of old Office documents, signature D0 CF 11 E0 A1 B1 1A E1): a small
file system of storages (folders) and streams (files) inside one file. The snippet reads that container itself:

    header          sector size (512 B in version 3, 4096 B in version 4), where the directory starts, the first
                    109 entries of the DIFAT (the list of the sectors that hold the FAT) and the DIFAT's own chain
    FAT             one uint32 per sector: the sector that follows it in its stream, or end-of-chain
    directory       128-byte entries (name, storage or stream, first sector, size) linked as one tree per storage
    mini stream     streams shorter than 4096 B live in 64-byte mini sectors inside the root entry's stream, chained
                    by a mini FAT

and from the streams of a TXM takes

    ImageInfo/ImageWidth, ImageHeight     int32: x and y size of every image
    ImageInfo/ImagesTaken, NoOfImages     int32: how many images there are
    ImageInfo/DataType                    int32: 5 = uint16, 10 = float32 (little-endian)
    ImageInfo/PixelSize                   float32: micrometres per pixel
    ImageData<g>/Image<k>                 image k (from 1) as height * width values, rows top to bottom, x fastest;
                                          g = (k - 1) // 100 + 1, a hundred images per storage

Image k is plane z = k - 1. Nothing is flipped or reordered: a row of the stream is a row of y, in file order.
A .txrm, the same container with the scan's projections (ImageInfo/Angles differ from image to image), is refused:
its third axis is an angle.

Only what a read needs is read. Opening reads the header, the directory and the few small ImageInfo streams, with
the FAT sectors those chains pass through; a FAT sector is read when a chain first enters it, never the whole FAT.
A read of rows y0..y1 of plane z follows that image's chain and reads those rows' bytes of it. Where the server
gives no file size or no ranges (`io.open` raises NeedsFetch) the file is fetched whole, once, and read in place.
"""
import struct
from typing import BinaryIO, Iterator

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
MAXREGSECT = 0xFFFFFFFA         # the largest sector number; above it: DIFAT, FAT, end-of-chain and free markers
ENDOFCHAIN = 0xFFFFFFFE
NOSTREAM = 0xFFFFFFFF           # "no entry" in a directory entry's sibling and child links
HEADER = 512
ENTRY = 128                     # a directory entry
STORAGE, STREAM, ROOT = 1, 2, 5
PER_STORAGE = 100               # images in one ImageData<g> storage
DTYPES = {5: "<u2", 10: "<f4"}  # ImageInfo/DataType
UM_NM = 1000.0
ANGLE_SPREAD = 1e-3             # ImageInfo/Angles differ by more than this in a series of projections
LISTED = 60                     # names listed in an error

Runs = list[tuple[int, int]]    # a chain as runs of consecutive sectors: (first sector, how many)


class _Entry:
    """A directory entry: a storage (`children` by lower-case name) or a stream (`start`, `size`)."""

    def __init__(self, name: str, kind: int, start: int, size: int) -> None:
        self.name, self.kind, self.start, self.size = name, kind, start, size
        self.children: dict[str, _Entry] = {}
        self.runs: Runs | None = None       # of a stream, once its chain was followed


class _Ole:
    """An OLE2 compound file (MS-CFB), read through a seekable file by position."""

    def __init__(self, f: BinaryIO) -> None:
        self._f = f
        self._length: int = f.seek(0, 2)
        head = self._at(0, min(HEADER, self._length))
        if head[:8] != MAGIC:
            raise ValueError("not an OLE compound file, the container of a Zeiss / Xradia .txm, .txrm or .xrm: the "
                             f"file starts with {head[:8].hex(' ')} ({head[:40]!r}), not {MAGIC.hex(' ')}; it has "
                             f"{self._length} bytes")
        if len(head) < HEADER:
            raise ValueError(f"the file ends inside the compound file header: it has {self._length} bytes")
        major, order, shift, mini_shift = struct.unpack_from("<4H", head, 26)
        if order != 0xFFFE or (major, shift) not in ((3, 9), (4, 12)) or mini_shift != 6:
            raise ValueError(f"unknown compound file layout: version {major}, byte order mark {order:#06x}, sector "
                             f"shift {shift}, mini sector shift {mini_shift}; this snippet reads version 3 (512-byte "
                             "sectors) and version 4 (4096-byte sectors), little-endian, with 64-byte mini sectors")
        self._wide: bool = major == 4               # version 3 uses 32 bits of a stream's size
        self._size: int = 1 << shift                # of a sector
        self._mini: int = 1 << mini_shift           # of a mini sector
        self._sectors: int = max(0, -(-self._length // self._size) - 1)     # the header takes the place of one
        (dir_start, _, self._cutoff, self._minifat_start, _, self._difat_next, _) = struct.unpack_from("<7I", head, 48)
        self._fat_sectors: list[int] = self._listed(np.frombuffer(head, "<u4", 109, 76))
        self._difat_read = 0
        self._fat: dict[int, np.ndarray] = {}       # FAT sectors read so far, by their position in the FAT
        self._minifat: np.ndarray | None = None
        self.root: _Entry = self._directory(dir_start)

    def close(self) -> None:
        self._f.close()

    # -- bytes

    def _at(self, offset: int, n: int) -> bytes:
        self._f.seek(offset)
        data = self._f.read(n)
        if len(data) != n:
            raise ValueError(f"the file ends inside its compound file structure: {len(data)} of {n} bytes at offset "
                             f"{offset} are there, the file has {self._length}")
        return data

    def _sector(self, sector: int) -> bytes:
        if sector >= self._sectors:
            raise ValueError(f"the compound file names sector {sector}, and the file has {self._sectors} sectors of "
                             f"{self._size} bytes: it is cut short or damaged")
        return self._at((sector + 1) * self._size, min(self._size, self._length - (sector + 1) * self._size))

    @staticmethod
    def _listed(entries: np.ndarray) -> list[int]:
        return [int(s) for s in entries if s <= MAXREGSECT]

    # -- chains

    def _fat_sector(self, block: int) -> int:
        """The sector holding FAT entries block * n .. (block + 1) * n - 1, n = entries per sector: from the header's
        DIFAT, then from the DIFAT sectors, read as far as needed."""
        while block >= len(self._fat_sectors):
            if self._difat_next > MAXREGSECT or self._difat_read > self._sectors:
                raise ValueError(f"the compound file's DIFAT lists {len(self._fat_sectors)} FAT sectors, and a chain "
                                 f"needs FAT sector {block}: the file is cut short or damaged")
            data = np.frombuffer(self._sector(self._difat_next), "<u4")
            self._fat_sectors += self._listed(data[:-1])
            self._difat_next = int(data[-1]) if len(data) else ENDOFCHAIN
            self._difat_read += 1
        return self._fat_sectors[block]

    def _next(self, sector: int) -> int:
        per = self._size // 4
        block = sector // per
        if block not in self._fat:
            self._fat[block] = np.frombuffer(self._sector(self._fat_sector(block)), "<u4")
        fat = self._fat[block]
        return int(fat[sector % per]) if sector % per < len(fat) else ENDOFCHAIN

    def _chain(self, start: int, count: int | None, what: str) -> Runs:
        """The chain from sector `start` as runs: `count` sectors of it, or all of it."""
        runs: list[list[int]] = []
        done, sector = 0, start
        while count is None or done < count:
            if sector > MAXREGSECT:
                if count is None:
                    break
                raise ValueError(f"the chain of {what} ends after {done} of its {count} sectors: the file is damaged")
            if sector >= self._sectors:
                raise ValueError(f"the chain of {what} names sector {sector}, and the file has {self._sectors} "
                                 f"sectors of {self._size} bytes: it is cut short or damaged")
            if runs and runs[-1][0] + runs[-1][1] == sector:
                runs[-1][1] += 1
            else:
                runs.append([sector, 1])
            done += 1
            if done > self._sectors:
                raise ValueError(f"the chain of {what} runs in a circle: the file is damaged")
            if count is None or done < count:
                sector = self._next(sector)
        return [(first, n) for first, n in runs]

    @staticmethod
    def _spans(runs: Runs, unit: int, offset: int, n: int) -> Iterator[tuple[int, int]]:
        """Bytes [offset, offset + n) of a stream whose chain is `runs` of `unit`-byte sectors, as (position,
        length) pieces in the space the sectors are numbered in."""
        before = 0
        for first, count in runs:
            size = count * unit
            lo, hi = max(offset, before), min(offset + n, before + size)
            if lo < hi:
                yield first * unit + lo - before, hi - lo
            before += size
            if before >= offset + n:
                break

    def _read(self, runs: Runs, offset: int, n: int) -> bytes:
        return b"".join(self._at(pos + self._size, length) for pos, length in self._spans(runs, self._size, offset, n))

    def read(self, entry: _Entry, offset: int = 0, n: int | None = None) -> bytes:
        """Bytes [offset, offset + n) of a stream, or the stream from offset to its end."""
        n = entry.size - offset if n is None else n
        if offset < 0 or n < 0 or offset + n > entry.size:
            raise ValueError(f"stream {entry.name!r} has {entry.size} bytes; bytes {offset}..{offset + n - 1} were "
                             "asked for")
        if not n:
            return b""
        small = entry.size < self._cutoff and entry.kind != ROOT
        if entry.runs is None:
            if small:
                entry.runs = self._mini_chain(entry)
            else:
                entry.runs = self._chain(entry.start, -(-entry.size // self._size), f"stream {entry.name!r}")
        if not small:
            return self._read(entry.runs, offset, n)
        if self.root.runs is None:      # the mini stream: the root entry's
            self.root.runs = self._chain(self.root.start, -(-self.root.size // self._size), "the mini stream")
        return b"".join(self._read(self.root.runs, pos, length)
                        for pos, length in self._spans(entry.runs, self._mini, offset, n))

    def _mini_chain(self, entry: _Entry) -> Runs:
        if self._minifat is None:
            runs = self._chain(self._minifat_start, None, "the mini FAT")
            self._minifat = np.frombuffer(self._read(runs, 0, sum(n for _, n in runs) * self._size), "<u4")
        count = -(-entry.size // self._mini)
        limit = min(len(self._minifat), self.root.size // self._mini)
        runs: list[list[int]] = []
        sector = entry.start
        for done in range(count):
            if sector >= limit:
                raise ValueError(f"the mini chain of stream {entry.name!r} names mini sector {sector} after {done} of "
                                 f"its {count}, and the mini stream has {limit}: the file is damaged")
            if runs and runs[-1][0] + runs[-1][1] == sector:
                runs[-1][1] += 1
            else:
                runs.append([sector, 1])
            sector = int(self._minifat[sector])
        return [(first, n) for first, n in runs]

    # -- directory

    def _directory(self, start: int) -> _Entry:
        """The tree of storages and streams. Each storage's entries are a binary tree linked by left and right
        siblings; the storage names the tree's top as its child."""
        runs = self._chain(start, None, "the directory")
        data = self._read(runs, 0, sum(n for _, n in runs) * self._size)
        total = len(data) // ENTRY
        if not total or data[66] != ROOT:
            raise ValueError("the compound file's directory does not start with a root entry: the file is damaged")
        entries: list[_Entry | None] = []
        links: list[tuple[int, int, int]] = []
        for i in range(total):
            raw = data[i * ENTRY:(i + 1) * ENTRY]
            length, kind = struct.unpack_from("<HB", raw, 64)
            left, right, child = struct.unpack_from("<3I", raw, 68)
            first, size = struct.unpack_from("<IQ", raw, 116)
            name = raw[:max(0, min(length, 64) - 2)].decode("utf-16-le", "replace")
            links.append((left, right, child))
            entries.append(_Entry(name, kind, first, size if self._wide else size & 0xFFFFFFFF)
                           if kind in (STORAGE, STREAM, ROOT) else None)
        root = entries[0]
        seen = {0}
        todo: list[tuple[int, _Entry]] = [(links[0][2], root)]      # (an entry of a storage's tree, the storage)
        while todo:
            i, parent = todo.pop()
            if i == NOSTREAM:
                continue
            if i >= total or i in seen or entries[i] is None:
                raise ValueError(f"the compound file's directory links to entry {i} "
                                 f"{'twice' if i in seen else 'which is not a storage or a stream'} (it has {total} "
                                 "entries): the file is damaged")
            seen.add(i)
            entry = entries[i]
            parent.children[entry.name.lower()] = entry
            left, right, child = links[i]
            todo += [(left, parent), (right, parent)]
            if entry.kind == STORAGE:
                todo.append((child, entry))
        return root

    def find(self, path: str) -> _Entry | None:
        """The entry at a path like ImageInfo/ImageWidth; names compare without case, as the format says."""
        entry: _Entry | None = self.root
        for part in path.split("/"):
            entry = entry.children.get(part.lower()) if entry is not None else None
        return entry


def _names(storage: _Entry | None) -> str:
    """What a storage holds, for an error: its streams with their sizes, its storages with a trailing slash."""
    if storage is None or not storage.children:
        return "nothing"
    names = sorted((f"{e.name}/" if e.kind == STORAGE else f"{e.name} ({e.size} B)") for e in storage.children.values())
    more = f", ... ({len(names)} in all)" if len(names) > LISTED else ""
    return ", ".join(names[:LISTED]) + more


class _Txm:
    axes: str = "zyx"

    def __init__(self, f: BinaryIO, fetched: bool) -> None:
        self._ole = ole = _Ole(f)
        self._nx: int = self._number("ImageInfo/ImageWidth", "<i4")
        self._ny: int = self._number("ImageInfo/ImageHeight", "<i4")
        code: int = self._number("ImageInfo/DataType", "<i4")
        if self._nx < 1 or self._ny < 1:
            raise ValueError(f"ImageInfo says the images are {self._nx} wide and {self._ny} high")
        self._images: list[_Entry] = self._image_streams()
        sizes = sorted({e.size for e in self._images})
        if code not in DTYPES:
            raise ValueError(f"ImageInfo/DataType is {code}; this snippet reads {DTYPES} (5: uint16, 10: float32). "
                             f"The file's {len(self._images)} image streams have {sizes[:LISTED]} bytes for "
                             f"{self._nx} x {self._ny} pixels")
        self._stored = np.dtype(DTYPES[code])
        self.dtype: np.dtype = self._stored.newbyteorder("=")
        need = self._nx * self._ny * self._stored.itemsize
        short = [e for e in self._images if e.size < need]
        if short:
            raise ValueError(f"image stream {short[0].name} has {short[0].size} bytes, and {self._nx} x {self._ny} "
                             f"{self.dtype} pixels (ImageInfo's ImageWidth, ImageHeight and DataType {code}) take "
                             f"{need}; {len(short)} of the {len(self._images)} image streams are that short")
        self.shape: tuple[int, ...] = (len(self._images), self._ny, self._nx)
        self._not_projections()
        self.voxel_size_nm: dict[str, float] | None = self._voxel_size()
        # a fetched file is read in place; by range a plane's rows are one or a few requests
        self.access: str = "file" if fetched else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._ole.close()
        except Exception:
            pass

    def _number(self, path: str, dtype: str) -> int | float:
        entry = self._ole.find(path)
        size = np.dtype(dtype).itemsize
        if entry is None or entry.kind != STREAM or entry.size < size:
            storage = path.split("/")[0]
            raise ValueError(f"the compound file has no stream {path} of at least {size} bytes, which every Zeiss / "
                             f"Xradia TXM has. Its {storage} storage holds: {_names(self._ole.find(storage))}. The "
                             f"file holds: {_names(self._ole.root)}")
        return np.frombuffer(self._ole.read(entry, 0, size), dtype)[0].item()

    def _stated(self, path: str) -> int | None:
        entry = self._ole.find(path)
        return self._number(path, "<i4") if entry is not None and entry.kind == STREAM and entry.size >= 4 else None

    def _image_streams(self) -> list[_Entry]:
        """Image 1, 2, ... as the directory has them, each in the storage its number puts it in. The count is
        checked against ImageInfo's, where it states one."""
        images: list[_Entry] = []
        while True:
            k = len(images) + 1
            entry = self._ole.find(f"ImageData{(k - 1) // PER_STORAGE + 1}/Image{k}")
            if entry is None or entry.kind != STREAM:
                break
            images.append(entry)
        taken, planned = self._stated("ImageInfo/ImagesTaken"), self._stated("ImageInfo/NoOfImages")
        stated = taken if taken else planned
        if not images or (stated and stated != len(images)):
            raise ValueError(f"the file has the image streams ImageData1/Image1 .. Image{len(images)} "
                             f"({len(images)} without a gap), and ImageInfo states ImagesTaken {taken}, NoOfImages "
                             f"{planned}. The file holds: {_names(self._ole.root)}")
        return images

    def _not_projections(self) -> None:
        """A .txrm is the same container holding the scan's projections, one image per rotation angle: a stack
        whose third axis is an angle, not z. ImageInfo/Angles tells them apart: one float32 per image, all equal in
        a reconstructed volume."""
        entry = self._ole.find("ImageInfo/Angles")
        n = len(self._images)
        if entry is None or entry.kind != STREAM or entry.size < 4 * n or n < 2:
            return
        angles = np.frombuffer(self._ole.read(entry, 0, 4 * n), "<f4")
        if np.isfinite(angles).all() and float(angles.max() - angles.min()) > ANGLE_SPREAD:
            raise ValueError(f"the file's {n} images are projections taken at angles from {float(angles.min()):g} "
                             f"to {float(angles.max()):g} (ImageInfo/Angles), a tilt series as a .txrm holds it, "
                             "not the planes of a volume; this snippet reads a reconstructed volume (.txm), whose "
                             "images share one angle")

    def _voxel_size(self) -> dict[str, float] | None:
        """ImageInfo/PixelSize, micrometres. A .txm is a reconstructed volume with cubic voxels, so the one number
        stands for z as well."""
        entry = self._ole.find("ImageInfo/PixelSize")
        if entry is None or entry.kind != STREAM or entry.size < 4:
            return None
        um = float(self._number("ImageInfo/PixelSize", "<f4"))
        if not np.isfinite(um) or um <= 0:
            return None
        return {a: um * UM_NM for a in self.axes}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise KeyError(f"region names {sorted(unknown)}; the array's axes are {self.axes!r}")
        zsel, ysel, xsel = (region.get(a, slice(None)) for a in self.axes)
        if not isinstance(zsel, slice):
            return self._rows(range(self.shape[0])[zsel], ysel, xsel)
        planes = [self._rows(z, ysel, xsel) for z in range(self.shape[0])[zsel]]
        if planes:
            return np.stack(planes)
        return np.empty((0, *np.empty((self._ny, self._nx), bool)[ysel, xsel].shape), self.dtype)

    def _rows(self, z: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane z at (ysel, xsel): the bytes of the rows from the first to the last asked for are read."""
        if isinstance(ysel, slice):
            rows = range(self._ny)[ysel]
            if not len(rows):
                return np.empty((0, self._nx), self.dtype)[:, xsel]
            first, last = min(rows[0], rows[-1]), max(rows[0], rows[-1])
            within: int | slice = slice(rows[0] - first, rows[-1] - first + (1 if rows.step > 0 else -1), rows.step)
            if within.stop < 0:
                within = slice(within.start, None, within.step)
        else:
            first = last = range(self._ny)[ysel]
            within = 0
        row = self._nx * self._stored.itemsize
        raw = self._ole.read(self._images[z], first * row, (last - first + 1) * row)
        block = np.frombuffer(raw, self._stored).reshape(last - first + 1, self._nx)[within, xsel]
        return np.array(block, dtype=self.dtype, order="C")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one .txm file per array; the binding gives {len(src.urls)} urls")
    url = src.urls[0]
    try:
        return _Txm(io.open(url), fetched=False)
    except NeedsFetch:      # no file size or no ranges from the server, or a deflated zip member: the whole file
        return _Txm(open(io.fetch(url), "rb"), fetched=True)
