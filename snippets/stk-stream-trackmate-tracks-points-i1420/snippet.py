"""A MetaMorph STK stream (one IFD, its planes one after another) as one tyx array read by range, and the tracks
TrackMate exported for it (<Tracks><particle><detection t x y z/>) as tyx instance points on the same grid.
See README.md."""
from __future__ import annotations

import math
import struct
import xml.etree.ElementTree as ET
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = (b"II*\0", b"MM\0*")
UIC1, UIC2, UIC3 = 33628, 33629, 33630      # MetaMorph's private tags; UIC2 has one entry per plane of the stack
UIC_MAX = 64 << 20                          # bytes of one UIC tag that are read (the tested files: 176 kB)
XML_MAX = 64 << 20                          # bytes of a track document that are read (the tested files: 78 kB)
# TIFF field types: (struct letter, bytes); a rational is two longs
TYPES = {1: ("B", 1), 2: ("B", 1), 3: ("H", 2), 4: ("I", 4), 5: ("I", 4), 6: ("b", 1), 7: ("B", 1), 8: ("h", 2),
         9: ("i", 4), 10: ("i", 4)}
SAMPLES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4"}
UNIT_NM = {"nm": 1.0, "um": 1e3, "micron": 1e3, "microns": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "mm": 1e6}
PIXEL_UNITS = ("pixel", "pixels", "px")


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _span(numbers: np.ndarray) -> str:
    return f"{numbers.min():g}..{numbers.max():g}"


class _Stk:
    """The header of a MetaMorph STK: what a plane is, where the planes lie, and what the UIC tags say of them."""

    def __init__(self, fh: BinaryIO, name: str):
        self.fh, self.name = fh, name
        self.size = fh.seek(0, 2)
        if self.size < 8:
            raise ValueError(f"{name!r} is not a TIFF: it has {self.size} bytes")
        magic = self._at(0, 8)
        if magic[:4] not in MAGIC:
            raise ValueError(f"{name!r} is not a MetaMorph STK: it starts with {magic[:4]!r}, and an STK is a "
                             "classic TIFF (II*\\0)")
        self.order = "<" if magic[:2] == b"II" else ">"
        tags = self._ifd(struct.unpack(self.order + "I", magic[4:])[0])
        self.tags = tags
        if UIC2 not in tags:
            raise ValueError(
                f"{name!r} is a TIFF without MetaMorph's UIC2Tag ({UIC2}): its first IFD has the tags "
                f"{sorted(tags)}. This reader takes a MetaMorph STK, whose one IFD describes the first plane and "
                "whose UIC tags count the planes that follow it; another TIFF is another snippet's")
        self.planes = tags[UIC2][1]

        where = f"{name!r} (MetaMorph STK, {self.planes} planes)"
        if 256 not in tags or 257 not in tags or 273 not in tags:
            raise ValueError(f"{where}: no ImageWidth, ImageLength or StripOffsets: this reader takes planes "
                             "stored in strips")
        width, height = self._one(256, 0), self._one(257, 0)
        compression, samples, predictor = self._one(259, 1), self._one(277, 1), self._one(317, 1)
        bits, kind, photometric = self._one(258, 1), self._one(339, 1), self._one(262, 1)
        if compression != 1 or predictor != 1:
            raise ValueError(f"{where}: TIFF compression {compression}, predictor {predictor}: this reader takes "
                             "uncompressed planes (compression 1), of which it reads the rows a box touches")
        if samples != 1 or photometric != 1:
            raise ValueError(f"{where}: {samples} samples per pixel, photometric interpretation {photometric}: "
                             "this reader takes grey planes of one sample whose 0 is black (1)")
        if (kind, bits) not in SAMPLES:
            raise ValueError(f"{where}: samples of {bits} bits and SampleFormat {kind}: this reader takes "
                             "8, 16 and 32 bit integers and 32 bit floats")
        if self._one(266, 1) != 1:
            raise ValueError(f"{where}: FillOrder {self._one(266, 1)}")
        if width < 1 or height < 1 or self.planes < 1:
            raise ValueError(f"{where}: {width} columns by {height} rows")
        self.shape: tuple[int, int] = (height, width)
        self.dtype = np.dtype(SAMPLES[(kind, bits)]).newbyteorder(self.order)
        self.plane_bytes = width * height * self.dtype.itemsize

        # The strips of the IFD are those of plane 0 and must be one run of bytes. Plane p is the same run
        # p plane lengths on (MetaMorph: StripOffsets[i] + p * (the end of the last strip - StripOffsets[0])).
        rows = min(self._one(278, height), height)
        offsets = self._values(tags[273])
        counts = self._values(tags[279]) if 279 in tags else ((self.plane_bytes,) if len(offsets) == 1 else ())
        if rows < 1 or len(offsets) != -(-height // rows) or len(counts) != len(offsets):
            raise ValueError(f"{where}: {len(offsets)} strip offsets and {len(counts)} byte counts for "
                             f"{height} rows in strips of {rows} (an STK of several planes whose IFD lists the "
                             "strips of every plane is not read by this reader)")
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)) \
                or sum(counts) != self.plane_bytes:
            raise ValueError(f"{where}: the {len(offsets)} strips of its first plane hold {sum(counts)} bytes for "
                             f"{self.plane_bytes} of pixels, or do not lie one after another")
        self.start = offsets[0]
        if self.start + self.planes * self.plane_bytes > self.size:
            raise ValueError(
                f"{where} is cut short: {self.planes} planes of {self.plane_bytes} bytes from byte {self.start} "
                f"end at {self.start + self.planes * self.plane_bytes}, and the file has {self.size}")

    def _at(self, start: int, count: int) -> bytes:
        if start < 0 or count < 0 or start + count > self.size:
            raise ValueError(f"{self.name!r} is cut short or not a TIFF: its header points at bytes {start}.."
                             f"{start + count} of a file of {self.size}")
        self.fh.seek(start)
        got = self.fh.read(count)
        if len(got) != count:
            raise OSError(f"{self.name!r}: read {len(got)} of {count} bytes at {start}")
        return got

    def _ifd(self, offset: int) -> dict[int, tuple[int, int, bytes]]:
        """The entries of the IFD at `offset` as {tag: (type, count, value field)}."""
        n = struct.unpack(self.order + "H", self._at(offset, 2))[0]
        body = self._at(offset + 2, n * 12)
        tags = {}
        for i in range(n):
            tag, kind, count = struct.unpack(self.order + "HHI", body[i * 12:i * 12 + 8])
            tags[tag] = (kind, count, body[i * 12 + 8:(i + 1) * 12])
        return tags

    def _values(self, entry: tuple[int, int, bytes], each: int = 1) -> tuple[int, ...]:
        """An entry's values as whole numbers (a rational as numerator, denominator). `each` is the number of
        longs a UIC tag keeps per counted entry, which the TIFF type does not say."""
        kind, count, field = entry
        if kind not in TYPES:
            raise ValueError(f"{self.name!r}: a TIFF field of type {kind}")
        letter, width = TYPES[kind]
        n = count * each if each > 1 else count * (2 if kind in (5, 10) else 1)
        if each > 1:
            letter, width = "I", 4
        if n * width > UIC_MAX:
            raise ValueError(f"{self.name!r}: a TIFF field of {n * width} bytes")
        if n * width <= len(field):
            raw = field[:n * width]
        else:
            raw = self._at(struct.unpack(self.order + "I", field)[0], n * width)
        return struct.unpack(f"{self.order}{n}{letter}", raw)

    def _one(self, tag: int, default: int) -> int:
        return self._values(self.tags[tag])[0] if tag in self.tags else default

    def taken(self) -> np.ndarray:
        """Checks that the planes are the frames of one time series in the order they were taken, which the
        file must say: UIC2Tag gives every plane a z distance and the date and time it was created. Returns
        the time of each plane in milliseconds from the first."""
        where = f"{self.name!r} (MetaMorph STK, {self.planes} plane{'s' if self.planes > 1 else ''})"
        uic2 = np.array(self._values(self.tags[UIC2], each=6), dtype=np.int64).reshape(self.planes, 6)
        z = uic2[:, 0] / np.maximum(uic2[:, 1], 1)
        # a Julian day number and the milliseconds since its midnight
        created = (uic2[:, 2] - uic2[0, 2]) * 86_400_000 + (uic2[:, 3] - uic2[0, 3])
        says = (f"UIC2Tag: z distance {_span(z)}, planes created over {created.max() - created.min()} ms, "
                f"{int(np.unique(created).size)} different times")
        waves = 1
        if UIC3 in self.tags and self.tags[UIC3][1] == self.planes:
            uic3 = np.array(self._values(self.tags[UIC3], each=2), dtype=np.int64).reshape(self.planes, 2)
            waves = int(np.unique(uic3, axis=0).shape[0])
            says += f"; UIC3Tag: {waves} wavelength{'s' if waves > 1 else ''}"
        if np.any(z != 0) or waves > 1:
            raise ValueError(f"{where}: its planes have z distances or several wavelengths ({says}): a z stack "
                             "or a set of channels, not the frames of one time series, which this reader takes")
        back = np.flatnonzero(np.diff(created) < 0)
        if back.size:
            i = int(back[0])
            raise ValueError(f"{where}: plane {i + 1} was created {int(created[i] - created[i + 1])} ms before "
                             f"plane {i} ({says}): the planes are not in the order they were taken, and this "
                             "reader takes the order of the frames from the order of the planes")
        if self.planes < 2 or created[-1] <= created[0]:
            raise ValueError(f"{where}: the file does not say that its planes are frames ({says}): this reader "
                             "takes a stream whose planes were created one after another, with no z distance")
        return created

    def pixel_nm(self) -> dict[str, float] | None:
        """The pixel size MetaMorph calibrated the stack with: UIC1Tag's XCalibration and YCalibration in its
        CalibrationUnits, where SpatialCalibration is on. None where the file states none in a unit of length."""
        if UIC1 not in self.tags:
            return None
        pairs = self._values(self.tags[UIC1], each=2)
        first: dict[int, int] = {}
        for ident, value in zip(pairs[0::2], pairs[1::2]):
            first.setdefault(ident, value)
        if not first.get(3) or not {4, 5, 6} <= set(first):         # 3: SpatialCalibration, off or absent
            return None
        try:
            (xn, xd), (yn, yd) = (struct.unpack(self.order + "2I", self._at(first[i], 8)) for i in (4, 5))
            length = struct.unpack(self.order + "I", self._at(first[6], 4))[0]
            text = self._at(first[6] + 4, min(length, 64)).split(b"\0")[0].decode("latin-1").strip().lower()
        except ValueError:                                           # offsets outside the file: no calibration
            return None
        unit = UNIT_NM.get(text)
        if unit is None or not (xn and xd and yn and yd):
            return None
        return {"y": yn / yd * unit, "x": xn / xd * unit}


def _indices(region: dict, axis: str, extent: int) -> np.ndarray:
    """The indices a region asks for along an axis: a 0-d array for an index, 1-d for a slice (all when absent)."""
    return np.arange(extent)[region.get(axis, slice(None))]


class _Stream:
    """The stream: frame t is plane t of the file. A read costs the rows of that plane that the box touches."""

    axes: str = "tyx"
    access: str = "chunk"

    def __init__(self, fh: BinaryIO, stk: _Stk):
        self.fh, self.name, self.start, self.plane_bytes = fh, stk.name, stk.start, stk.plane_bytes
        self.created = stk.taken()
        self.stored = stk.dtype
        self.dtype: np.dtype = stk.dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (stk.planes, *stk.shape)
        self.voxel_size_nm: dict[str, float] | None = stk.pixel_nm()

    def _frame(self, t: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        width = self.shape[2]
        if ys.size == 0 or xs.size == 0:
            return np.zeros((*ys.shape, *xs.shape), self.dtype)
        low, high = int(ys.min()), int(ys.max()) + 1
        row = width * self.stored.itemsize
        self.fh.seek(self.start + t * self.plane_bytes + low * row)
        raw = self.fh.read((high - low) * row)
        if len(raw) != (high - low) * row:
            raise OSError(f"{self.name!r}: read {len(raw)} of {(high - low) * row} bytes of frame {t}")
        rows = np.frombuffer(raw, self.stored).reshape(-1, width)
        return rows[ys - low][..., xs].astype(self.dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))
        if ts.ndim == 0:
            return self._frame(int(ts), ys, xs)
        return np.stack([self._frame(int(t), ys, xs) for t in ts]) if ts.size else \
            np.zeros((0, *ys.shape, *xs.shape), self.dtype)


class _Points:
    """The detections of a TrackMate track export as points on the stream's grid: frame t holds, at the pixel
    nearest each detection of that t, the 1-based number of the detection's <particle>. The document is read
    whole at the first read: it has no index of its frames."""

    axes: str = "tyx"
    access: str = "plane"       # the document is held once read, so a plane costs no bytes: the harness may search it

    def __init__(self, fh: BinaryIO, name: str, stream: _Stream):
        self.fh, self.name, self.stream = fh, name, stream
        self.shape: tuple[int, ...] = stream.shape
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm: dict[str, float] | None = stream.voxel_size_nm
        self.points: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None

    def _load(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(first detection of each frame, rows, columns, particle numbers), sorted by frame."""
        name, (frames, height, width) = self.name, self.shape
        size = self.fh.seek(0, 2)
        if size > XML_MAX:
            raise ValueError(f"{name!r} has {size} bytes: more than this reader parses as one track document")
        self.fh.seek(0)
        try:
            root = ET.fromstring(self.fh.read(size))
        except ET.ParseError as e:
            raise ValueError(f"{name!r} is not well-formed XML ({e}): this reader takes TrackMate's track "
                             "export, <Tracks> of <particle> of <detection t x y z/>") from None
        said = ", ".join(f"{k}={root.get(k)!r}" for k in ("nTracks", "spaceUnits", "frameInterval", "timeUnits",
                                                          "from") if root.get(k) is not None)
        particles = [p for p in root if p.tag == "particle"]
        if root.tag != "Tracks":
            raise ValueError(
                f"{name!r}: the root element is <{root.tag}> with the children "
                f"{sorted({child.tag for child in root})[:12]}; this reader takes TrackMate's track export "
                "(Export tracks to XML file): <Tracks spaceUnits timeUnits ...> holding one <particle> per track "
                "of <detection t x y z/>. A full TrackMate document (<TrackMate><Model>) is another snippet's")
        units = (root.get("spaceUnits") or "").strip().lower()
        if units not in PIXEL_UNITS:
            raise ValueError(
                f"{name!r} gives its positions in spaceUnits {root.get('spaceUnits')!r} ({said}), and this reader "
                f"takes positions that count pixels (spaceUnits {', '.join(PIXEL_UNITS)}): the document does not "
                "say which pixel size its positions were divided by, and the stream "
                f"{self.stream.name!r} states {self.stream.voxel_size_nm} nm")

        number, t, x, y, z = [], [], [], [], []
        for k, particle in enumerate(particles, start=1):
            for d in particle:
                if d.tag != "detection":
                    continue
                try:
                    values = [float(d.get(key, "nan")) for key in ("t", "x", "y")]
                    depth = float(d.get("z", "0"))
                except ValueError:
                    values, depth = [math.nan], math.nan
                if not all(math.isfinite(v) for v in (*values, depth)):
                    raise ValueError(f"{name!r}: a detection of particle {k} has the attributes {dict(d.attrib)}: "
                                     "this reader takes <detection t x y z/> with numbers")
                number.append(k), t.append(values[0]), x.append(values[1]), y.append(values[2]), z.append(depth)
        if not number:
            raise ValueError(f"{name!r}: its {len(particles)} <particle> elements hold no <detection> ({said}): "
                             "a document without tracks is no label")
        number, t, x, y, z = (np.array(v) for v in (number, t, x, y, z))

        def where(i: int) -> str:
            return f"particle {number[i]}: t {t[i]:g}, x {x[i]:g}, y {y[i]:g}, z {z[i]:g}"

        bad = (t != np.floor(t)) | (t < 0)
        if bad.any():
            raise ValueError(f"{name!r}: {int(bad.sum())} detections have a t that is not a whole number from 0 "
                             f"({where(int(np.flatnonzero(bad)[0]))}; {said}): this reader takes t as the frame, "
                             "as TrackMate's track export writes it")
        if np.any(z != 0):
            raise ValueError(f"{name!r}: {int((z != 0).sum())} detections have z other than 0 "
                             f"({where(int(np.flatnonzero(z != 0)[0]))}): tracks in a volume, and the stream "
                             f"{self.stream.name!r} is a series of planes")
        if t.max() >= frames:
            raise ValueError(
                f"{name!r} has detections at t {_span(t)} and the stream {self.stream.name!r} has frames "
                f"0..{frames - 1} ({where(int(np.argmax(t)))}): this reader takes t as the plane of the stream, "
                "counted from 0; this document is of another stream")
        # a pixel's centre is at its index: the nearest pixel is the position rounded, a half up
        row, col = np.floor(y + 0.5).astype(np.int64), np.floor(x + 0.5).astype(np.int64)
        outside = (row < 0) | (row >= height) | (col < 0) | (col >= width)
        if outside.any():
            raise ValueError(
                f"{name!r}: {int(outside.sum())} detections lie outside the stream's frame of {height} rows by "
                f"{width} columns: x (the column) spans {_span(x)} and y (the row) {_span(y)} "
                f"({where(int(np.flatnonzero(outside)[0]))}); this document is not of the stream "
                f"{self.stream.name!r}")
        frame = t.astype(np.int64)
        order = np.argsort(frame, kind="stable")
        frame, row, col, number = frame[order], row[order], col[order], number[order]
        # a pixel holds one number: two particles on one pixel of one frame cannot both be marked
        place = np.stack([frame, row, col], axis=1)
        pairs = np.unique(np.concatenate([place, number[:, None]], axis=1), axis=0)
        same = np.all(pairs[:-1, :3] == pairs[1:, :3], axis=1)
        if same.any():
            i = int(np.flatnonzero(same)[0])
            raise ValueError(
                f"{name!r}: {int(same.sum())} times two particles are on one pixel of one frame (particles "
                f"{int(pairs[i, 3])} and {int(pairs[i + 1, 3])} at frame {int(pairs[i, 0])}, row "
                f"{int(pairs[i, 1])}, column {int(pairs[i, 2])}): a pixel holds one particle's number, so this "
                "document cannot be marked as one label")
        return np.searchsorted(frame, np.arange(frames + 1)), row, col, number.astype(np.uint32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self.points is None:
            self.points = self._load()
        starts, row, col, number = self.points
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))

        def plane(t: int) -> np.ndarray:
            full = np.zeros(self.shape[1:], self.dtype)
            rows = slice(starts[t], starts[t + 1])
            full[row[rows], col[rows]] = number[rows]
            return full[ys][..., xs]

        if ts.ndim == 0:
            return plane(int(ts))
        return np.stack([plane(int(t)) for t in ts]) if ts.size else np.zeros((0, *ys.shape, *xs.shape), self.dtype)


def _stem(name: str, document: bool) -> str | None:
    """What a file's name says of the acquisition it belongs to: an .stk's name without the extension, a track
    document's up to its last '_Tracks' (None where it has none)."""
    if not document:
        return name.rsplit(".", 1)[0]
    return name[:name.rindex("_Tracks")] if "_Tracks" in name else None


def open_array(src: Source, io: IO) -> Array:
    streams: list[tuple[str, BinaryIO]] = []
    documents: list[tuple[str, BinaryIO]] = []
    began: list[str] = []
    for url in src.urls:
        try:
            fh = io.open(url)
        except NeedsFetch:
            raise ValueError(f"{_name(url)!r} cannot be read by range (a deflated zip member?): this reader "
                             "reads a plain file, of which it takes the header and the rows a box touches") from None
        fh.seek(0)
        start = fh.read(4)
        began.append(f"{_name(url)}: {start!r}")
        (streams if start in MAGIC else documents).append((url, fh))
    if len(streams) != 1 or len(documents) > 1:
        raise ValueError(
            f"urls must hold exactly one MetaMorph .stk and at most one track .xml, and {len(streams)} of the "
            f"{len(src.urls)} start as a TIFF does ({'; '.join(began[:8])}{'; ...' if len(began) > 8 else ''}). "
            "The raw is the .stk alone; a label is the track document (<stem>_Tracks.Gauss.xml) and the .stk it "
            "was made on (<stem>.stk), one array per acquisition")
    url, fh = streams[0]
    stream = _Stream(fh, _Stk(fh, _name(url)))
    if not documents:
        return stream
    name = _name(documents[0][0])
    if _stem(name, True) not in (None, _stem(stream.name, False)):
        raise ValueError(
            f"the track document {name!r} is named for the acquisition {_stem(name, True)!r} and the stream "
            f"{stream.name!r} for {_stem(stream.name, False)!r}: a label's urls are <stem>_Tracks....xml and the "
            "<stem>.stk of the same stem, the stream the tracks were made on")
    return _Points(documents[0][1], name, stream)
