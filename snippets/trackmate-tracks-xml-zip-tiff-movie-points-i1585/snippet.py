"""TrackMate's simple track export (<Tracks> of <particle> of <detection t x y z/>), a plain file or a zip member,
as ONE tyx array of instance points on the grid of the movie it was made on: an ImageJ TIFF stack whose pages are
the frames, a plain file or a zip member, of which only the header is read (a deflated member is inflated in
place from its first byte, as far as the header reaches). See README.md."""
from __future__ import annotations

import io as stdio
import math
import struct
import threading
import xml.etree.ElementTree as ET
import zipfile
import zlib
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "trackmate-tracks-xml-zip-tiff-movie-points-i1585"
MIB = 1 << 20
MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")     # TIFF and BigTIFF, either byte order
READ = 1 << 16          # packed bytes of a deflated member given to the inflater at a time
HEAD_MAX = 16 * MIB     # inflated bytes of a deflated movie that are kept to read its header (the tested: 15 kB)
XML_MAX = 512 * MIB     # bytes of a track document that are parsed (the dataset's: 6 to 40 MB)
SHOWN = 40              # names quoted in an error that lists what a zip holds
PIXEL_UNITS = ("pixel", "pixels", "px")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as `io` splits: "::" in the path, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _span(numbers: np.ndarray) -> str:
    return f"{numbers.min():g}..{numbers.max():g}"


class _Head(stdio.RawIOBase):
    """The start of a deflated zip member as a seekable file. The member's stream, bytes [offset, offset + packed)
    of the zip, is inflated forwards from its first byte as far as a read reaches, and what was inflated is kept:
    a header is read without the rest of the member. A read beyond HEAD_MAX is refused."""

    def __init__(self, base: BinaryIO, offset: int, packed: int, size: int, name: str):
        self._base, self._offset, self._packed, self._size, self._name = base, offset, packed, size, name
        self._inflater, self._fed, self._data, self._pos = zlib.decompressobj(-15), 0, bytearray(), 0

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
        if end > max(self._pos, HEAD_MAX):
            raise ValueError(f"{self._name}: its header asks for byte {end - 1} of the file, beyond the first "
                             f"{HEAD_MAX // MIB} MiB that {NAME} inflates of a deflated movie (it reads a header "
                             "that stands at the start of the file, as ImageJ writes it)")
        while len(self._data) < end:
            data = self._inflater.unconsumed_tail
            if not data:
                self._base.seek(self._offset + self._fed)
                data = b"" if self._inflater.eof else self._base.read(min(READ, self._packed - self._fed))
                if not data:
                    raise OSError(f"{self._name}: its deflate stream ends after {len(self._data)} inflated bytes, "
                                  f"its directory entry says {self._size}")
                self._fed += len(data)
            try:
                self._data += self._inflater.decompress(data, MIB)
            except zlib.error as e:
                raise OSError(f"{self._name}: not a deflate stream at inflated byte {len(self._data)} ({e})") from None
        piece = bytes(self._data[self._pos:end])
        self._pos += len(piece)
        return piece

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


def _deflated(base: BinaryIO, zip_url: str, member: str) -> BinaryIO:
    """The start of a deflated member of the zip `base`, found through the zip's own directory."""
    if isinstance(base, stdio.RawIOBase):       # range reads: one buffer of a block serves zipfile's small reads
        base = stdio.BufferedReader(base, MIB)
    with zipfile.ZipFile(base) as z:            # closing it leaves a file that was passed in open
        info = z.getinfo(member)                # `io` has found the member: the name is in the directory
    where = f"{zip_url}::{member}"
    if info.flag_bits & 1 or info.compress_type != zipfile.ZIP_DEFLATED:
        raise ValueError(f"{where} is encrypted or packed by method {info.compress_type}; {NAME} reads stored and "
                         "deflated members")
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{where}: no local file header at byte {info.header_offset} of the zip")
    name_len, extra_len = struct.unpack("<2H", head[26:30])
    return _Head(base, info.header_offset + 30 + name_len + extra_len, info.compress_size, info.file_size, where)


def _start(url: str, io: IO) -> BinaryIO:
    """The file at `url` as a seekable file whose start costs its start: range reads of a plain file or a stored
    member, a deflated member inflated in place from its first byte, and only on a server that takes no Range the
    file staged whole."""
    zip_url, member = _split(url)
    try:
        try:
            fh = io.open(url)
        except NeedsFetch:
            if member is None:
                return open(io.fetch(url), "rb")
            try:
                base = io.open(zip_url)
            except NeedsFetch:
                return open(io.fetch(url), "rb")
            return _deflated(base, zip_url, member)
    except KeyError:
        if member is None:
            raise
        names = [repr(n) for n in io.list(zip_url) if not n.endswith("/")]
        raise ValueError(f"{zip_url} has no member {member!r}; it holds: {', '.join(names[:SHOWN])}"
                         + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")) from None
    return stdio.BufferedReader(fh, 1 << 16) if isinstance(fh, stdio.RawIOBase) else fh


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None, str]:
    """(frames, rows, columns), the pixel size in nm where the file states one, and what the header says, from the
    first IFD of an ImageJ stack and its description. No other IFD and no pixel is read."""
    size = fh.seek(0, 2)
    fh.seek(0)
    try:
        tif = tifffile.TiffFile(fh)
        first = tif.pages.first
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF file ({e})") from None
    if first.dtype is None or len(first.shape) != 2:
        raise ValueError(f"{url}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} samples "
                         f"a pixel); {NAME} takes the grid of a movie of single-channel pages")
    ny, nx = (int(v) for v in first.shape)
    has = f"pages of {ny} x {nx} {first.dtype.name}"
    meta = (tif.imagej_metadata or {}) if tif.is_imagej else {}
    if not meta:
        raise ValueError(f"{url} is a TIFF that does not carry ImageJ's description ({has}; its description "
                         f"starts {str(first.description)[:60]!r}). {NAME} counts the frames of an ImageJ stack "
                         "from its first IFD and description (images=N), without reading the file through; the "
                         "tracks of another kind of movie are another snippet's")
    counts = {k: int(meta.get(k, 1)) for k in ("frames", "slices", "channels")}
    images = int(meta.get("images", 1))
    if not any(k in meta for k in counts):
        counts["slices"] = images               # a stack without a hyperstack line: its images are slices
    said = "ImageJ " + " ".join(f"{k}={meta[k]}" for k in ("images", "frames", "slices", "channels") if k in meta)
    along = [k for k in ("frames", "slices") if counts[k] > 1]
    if counts["channels"] != 1 or len(along) != 1 or counts[along[0]] != images:
        raise ValueError(f"{url}: {said}, {has}. {NAME} takes a movie of one channel whose pages are its frames: "
                         "one page axis of more than one page (frames=N, or slices=N where the movie was saved "
                         "as a stack), with images=N. A single image, a hyperstack of several channels or of "
                         "slices and frames is not such a movie")
    nbytes = ny * nx * first.dtype.itemsize
    if first.compression == 1 and first.dataoffsets and first.dataoffsets[0] + images * nbytes > size:
        raise ValueError(f"{url} is cut short: {said}, {has} from byte {first.dataoffsets[0]} end at "
                         f"{first.dataoffsets[0] + images * nbytes}, and the file has {size} bytes")
    voxel: dict[str, float] = {}
    if meta.get("unit") in NM:                  # ImageJ's unit with X/YResolution; without a unit, no pixel size
        for axis, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = first.tags[tag].value if tag in first.tags else (0, 0)
            if num and den:
                voxel[axis] = den / num * NM[meta["unit"]]
    return (images, ny, nx), voxel or None, said


def _indices(region: dict, axis: str, extent: int) -> np.ndarray:
    """The indices a region asks for along an axis: a 0-d array for an index, 1-d for a slice (all when absent)."""
    return np.arange(extent)[region.get(axis, slice(None))]


def _places(indices: np.ndarray, extent: int) -> np.ndarray:
    """For each index along an axis, its place among the indices a region asks for, or -1."""
    at = np.full(extent, -1, np.int64)
    at[indices.ravel()] = np.arange(indices.size)
    return at


class _Points:
    """The detections of a track export as points on the movie's grid: frame t holds, at the pixel nearest each
    detection of that t, the 1-based number of the detection's <particle>. The document has no index of its
    frames: it is fetched and parsed whole at the first read, and held."""

    axes: str = "tyx"
    access: str = "plane"       # the document is held once read, so a plane costs no bytes: the harness may search it

    def __init__(self, io: IO, url: str, movie: str, said: str, shape: tuple[int, int, int],
                 voxel: dict[str, float] | None, origin: tuple[int, int] | None):
        self._io, self._url, self._movie, self._said, self._origin = io, url, movie, said, origin
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm: dict[str, float] | None = voxel
        self._lock = threading.Lock()
        self._points: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None

    def _parse(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]:
        """(particle number, t, x, y, z) of every detection in the document's order, and what its root says."""
        name, path = _name(self._url), self._io.fetch(self._url)
        if path.stat().st_size > XML_MAX:
            raise ValueError(f"{name!r} has {path.stat().st_size} bytes: more than {NAME} parses as one document")
        number, t, x, y, z = [], [], [], [], []
        depth, k, inside, said = 0, 0, False, ""
        try:
            with open(path, "rb") as fh:
                for event, el in ET.iterparse(fh, events=("start", "end")):
                    if event == "start":
                        depth += 1
                        if depth == 1:
                            said = ", ".join(f"{key}={el.get(key)!r}" for key in (
                                "nTracks", "spaceUnits", "frameInterval", "timeUnits", "from") if el.get(key) is not None)
                            if el.tag != "Tracks":
                                raise ValueError(
                                    f"{name!r}: the root element is <{el.tag}>; {NAME} takes TrackMate's track "
                                    "export (Export tracks to XML file): <Tracks spaceUnits timeUnits ...> holding "
                                    "one <particle> per track of <detection t x y z/>. A full TrackMate document "
                                    "(<TrackMate><Model>) is another snippet's")
                            if (el.get("spaceUnits") or "").strip().lower() not in PIXEL_UNITS:
                                raise ValueError(
                                    f"{name!r} gives its positions in spaceUnits {el.get('spaceUnits')!r} ({said}), "
                                    f"and {NAME} takes positions that count pixels (spaceUnits "
                                    f"{', '.join(PIXEL_UNITS)}): the document does not say which pixel size its "
                                    f"positions were divided by, and the movie {self._movie!r} states "
                                    f"{self.voxel_size_nm} nm")
                        elif depth == 2 and el.tag == "particle":
                            k, inside = k + 1, True
                        continue
                    depth -= 1
                    if depth == 2 and inside and el.tag == "detection":
                        try:
                            values = [float(el.get(key, "nan")) for key in ("t", "x", "y")] + [float(el.get("z", "0"))]
                        except ValueError:
                            values = [math.nan]
                        if not all(math.isfinite(v) for v in values):
                            raise ValueError(f"{name!r}: a detection of particle {k} has the attributes "
                                             f"{dict(el.attrib)}; {NAME} takes <detection t x y z/> with numbers")
                        number.append(k), t.append(values[0]), x.append(values[1]), y.append(values[2])
                        z.append(values[3])
                    elif depth == 1:
                        inside = False
                        el.clear()              # a particle that was read: its detections are let go
        except ET.ParseError as e:
            raise ValueError(f"{name!r} is not well-formed XML ({e}); {NAME} takes TrackMate's track export, "
                             "<Tracks> of <particle> of <detection t x y z/>") from None
        if not number:
            raise ValueError(f"{name!r}: its {k} <particle> elements hold no <detection> ({said}): a document "
                             "without tracks is no label")
        return np.array(number), np.array(t), np.array(x), np.array(y), np.array(z), said

    def _load(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(first detection of each frame, rows, columns, particle numbers), sorted by frame, one a pixel."""
        name, movie, (frames, height, width) = _name(self._url), self._movie, self.shape
        number, t, x, y, z, said = self._parse()

        def where(i: int) -> str:
            return f"particle {number[i]}: t {t[i]:g}, x {x[i]:g}, y {y[i]:g}, z {z[i]:g}"

        bad = (t != np.floor(t)) | (t < 0)
        if bad.any():
            raise ValueError(f"{name!r}: {int(bad.sum())} detections have a t that is not a whole number from 0 "
                             f"({where(int(np.flatnonzero(bad)[0]))}; {said}); {NAME} takes t as the frame, as "
                             "TrackMate's track export writes it")
        if np.any(z != 0):
            raise ValueError(f"{name!r}: {int((z != 0).sum())} detections have z other than 0 "
                             f"({where(int(np.flatnonzero(z != 0)[0]))}): tracks in a volume, and the movie "
                             f"{movie!r} is a series of planes")
        if t.max() >= frames:
            raise ValueError(
                f"{name!r} has detections at t {_span(t)} and the movie {movie!r} has pages 0..{frames - 1} "
                f"({self._said}; {where(int(np.argmax(t)))}); {NAME} takes t as the page of the movie, counted "
                "from 0; this document is of another movie")
        # a pixel's centre is at its index: the nearest pixel is the position rounded, a half up
        oy, ox = self._origin or (0, 0)
        row, col = np.floor(y + 0.5).astype(np.int64) + oy, np.floor(x + 0.5).astype(np.int64) + ox
        spans = (f"{len(t)} detections of {int(number.max())} particles, x (the column) {_span(x)} and y (the "
                 f"row) {_span(y)}")
        placed = f" moved by params.origin {[oy, ox]}" if self._origin else ""
        outside = (row < 0) | (row >= height) | (col < 0) | (col >= width)
        if outside.any():
            raise ValueError(
                f"{name!r}: {int(outside.sum())} detections{placed} lie outside the movie's frame of {height} "
                f"rows by {width} columns ({spans}; {where(int(np.flatnonzero(outside)[0]))}); this document "
                f"is not of the movie {movie!r}, or not at this place in it")
        if self._origin is None:
            # The document does not say which image it was made on. Tracks made on a crop of the movie count
            # from the crop's corner: they reach the frame's left and top edge and stop far short of the other.
            left, right, top, bottom = col.min(), width - 1 - col.max(), row.min(), height - 1 - row.max()
            if (right > width / 4 and left < right / 4) or (bottom > height / 4 and top < bottom / 4):
                raise ValueError(
                    f"{name!r}: {spans}, and the movie {movie!r} has {width} columns by {height} rows: the "
                    f"detections come within {int(left)} columns of its left edge and {int(top)} rows of its top "
                    f"and leave {int(right)} columns on the right and {int(bottom)} rows at the bottom empty, as "
                    "tracks made on a crop of the movie do, which count from the crop's corner. The document "
                    "does not say which image it was made on. Set params.origin to [row, column], the pixel of "
                    "the movie at which the document's x=0, y=0 lies, from what the dataset says of the region "
                    "that was tracked; [0, 0] says that the positions are pixels of the whole movie")
        frame = t.astype(np.int64)
        # a pixel holds one number: where several particles are nearest one pixel of one frame, the one that
        # comes first in the document keeps it
        order = np.lexsort((number, col, row, frame))
        frame, row, col, number = frame[order], row[order], col[order], number[order]
        first = np.ones(len(frame), bool)
        first[1:] = (frame[1:] != frame[:-1]) | (row[1:] != row[:-1]) | (col[1:] != col[:-1])
        frame, row, col, number = frame[first], row[first], col[first], number[first]
        return np.searchsorted(frame, np.arange(frames + 1)), row, col, number.astype(np.uint32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        with self._lock:
            if self._points is None:
                self._points = self._load()
        starts, row, col, number = self._points
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))
        yat, xat = _places(ys, self.shape[1]), _places(xs, self.shape[2])

        def plane(t: int) -> np.ndarray:
            out = np.zeros((ys.size, xs.size), self.dtype)
            of = slice(starts[t], starts[t + 1])
            i, j = yat[row[of]], xat[col[of]]
            keep = (i >= 0) & (j >= 0)
            out[i[keep], j[keep]] = number[of][keep]
            return out.reshape(ys.shape + xs.shape)

        if ts.ndim == 0:
            return plane(int(ts))
        return np.stack([plane(int(t)) for t in ts]) if ts.size else np.zeros((0, *ys.shape, *xs.shape), self.dtype)


def _origin(params: dict) -> tuple[int, int] | None:
    origin = params.get("origin")
    if origin is None:
        return None
    if (not isinstance(origin, (list, tuple)) or len(origin) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in origin)):
        raise ValueError(f"params.origin {origin!r} is not [row, column], two whole numbers: the pixel of the movie "
                         "at which the document's position x=0, y=0 lies ([0, 0]: the positions are pixels of the "
                         "whole movie)")
    return int(origin[0]), int(origin[1])


def _stem(name: str, document: bool) -> str | None:
    """What a file's name says of the movie it belongs to: a movie's name without the extension, a track
    document's up to its first '_Tracks' (None where it has none)."""
    if not document:
        return name.rsplit(".", 1)[0]
    return name[:name.index("_Tracks")] if "_Tracks" in name else None


def open_array(src: Source, io: IO) -> Array:
    origin = _origin(src.params)
    opened: list[tuple[str, BinaryIO, bool]] = []      # url, file, whether it starts as a TIFF does
    began: list[str] = []
    try:
        for url in src.urls:
            fh = _start(url, io)
            opened.append((url, fh, False))
            fh.seek(0)
            start = fh.read(4)
            opened[-1] = (url, fh, start in MAGIC)
            began.append(f"{_name(url)}: {start!r}")
        movies = [(url, fh) for url, fh, tiff in opened if tiff]
        documents = [(url, fh) for url, fh, tiff in opened if not tiff]
        if len(movies) != 1 or len(documents) != 1:
            raise ValueError(
                f"{NAME} reads a label: its urls are one track document (.xml) and the one movie (.tif) it was made "
                f"on, in either order, and {len(movies)} of the {len(src.urls)} urls start as a TIFF does "
                f"({'; '.join(began[:8])}{'; ...' if len(began) > 8 else ''}). The movie itself is the raw, which "
                "another snippet reads")
        (url, _), (movie_url, fh) = documents[0], movies[0]
        name, movie = _name(url), _name(movie_url)
        if _stem(name, True) not in (None, _stem(movie, False)):
            raise ValueError(
                f"the track document {name!r} is named for the movie {_stem(name, True)!r} and the movie {movie!r} "
                f"for {_stem(movie, False)!r}: a label's urls are <stem>_Tracks....xml and the <stem>.tif of the "
                "same stem, the movie the tracks were made on")
        shape, voxel, said = _grid(fh, movie_url)
        return _Points(io, url, movie, said, shape, voxel, origin)
    finally:
        for _, fh, _ in opened:
            fh.close()
