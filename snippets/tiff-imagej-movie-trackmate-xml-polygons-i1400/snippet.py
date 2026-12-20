"""A single-channel ImageJ TIFF movie as one tyx array, read by range, and the TrackMate XML made on it (spots
with outlines: a Cellpose, StarDist or label-image detector) as tyx instance labels on the same grid: frame t of
the label is `<SpotsInFrame frame="t">`, which is page t of the movie. See README.md."""
from __future__ import annotations

import math
import re
import struct
import threading
import xml.etree.ElementTree as ElementTree
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BLOCK = 1 << 20          # io caches range reads in blocks of this size: the header is read in the same pieces
HEADER_BLOCKS = 16       # blocks the IFDs and page labels of a stack may lie in (an ImageJ stack's lie in two or three)
LABELS_MAX = 8 << 20     # bytes of ImageJ metadata (the page labels) that are read
MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
# a page label as ImageJ's Bio-Formats importer writes it: "c:1/2 z:3/10 t:5/181 - movie.nd2 (series 24)"
PAGE_LABEL = re.compile(r"\s*(?:c:(\d+)/(\d+)\s+)?(?:z:(\d+)/(\d+)\s+)?t:(\d+)/(\d+)(?!\d)")
UNIT_NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3,
           "\u00b5m": 1e3, "\u03bcm": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6, "cm": 1e7,
           "inch": 2.54e7}
# TIFF field types: (struct letter, bytes); a rational is two longs
TYPES = {1: ("B", 1), 2: ("B", 1), 3: ("H", 2), 4: ("I", 4), 5: ("I", 4), 6: ("b", 1), 7: ("B", 1), 8: ("h", 2),
         9: ("i", 4), 10: ("i", 4), 13: ("I", 4), 16: ("Q", 8), 17: ("q", 8), 18: ("Q", 8)}
SAMPLES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4",
           (3, 64): "f8"}
WHOLE = re.compile(r"[0-9]+")
IDS = ("spot", "track")
SPOTS = ("visible", "tracked", "filtered")
NO_OUTLINE = ("disc", "skip")
SHOWN = 12               # entries listed in an error at most
CELLS = 1 << 22          # rows x columns x edges tested at once while a polygon is filled
READS = ("this snippet reads a TrackMate XML of a 2D time lapse whose spots carry outlines (<TrackMate> holding "
         "<Model> with <AllSpots>, one <SpotsInFrame frame=\"t\"> of <Spot ID POSITION_X POSITION_Y ROI_N_POINTS "
         "...>x0 y0 x1 y1 ...</Spot> per frame, <AllTracks> and <FilteredTracks>, and <Settings><ImageData width "
         "height nslices nframes pixelwidth pixelheight .../>)")

_PARSED: dict[str, "_Document"] = {}        # url -> its document: a document is parsed once per process
_PARSING = threading.Lock()


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _runs(numbers: list[int]) -> str:
    """Whole numbers as runs: 0-95, 97."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    texts = [str(a) if a == b else f"{a}-{b}" for a, b in runs]
    return (", ".join(texts[:SHOWN]) + (f", ... ({len(texts)} runs)" if len(texts) > SHOWN else "")) or "none"


def _indices(region: dict, axis: str, extent: int) -> np.ndarray:
    """The indices a region asks for along an axis: a 0-d array for an index, 1-d for a slice (all when absent).
    An index outside the axis raises."""
    return np.arange(extent)[region.get(axis, slice(None))]


# ---------------------------------------------------------------------------------------------------- the movie

class _Header:
    """A file's bytes by offset for the walk through its IFDs: each 1 MiB block is read once and held. A walk
    that needs more than HEADER_BLOCKS of them is of a file whose IFDs lie throughout it, which is refused."""

    def __init__(self, fh: BinaryIO, size: int, name: str):
        self.fh, self.size, self.name = fh, size, name
        self.blocks: dict[int, bytes] = {}

    def at(self, start: int, count: int) -> bytes:
        if start < 0 or count < 0 or start + count > self.size:
            raise ValueError(f"{self.name!r} is cut short or not a TIFF: its header points at bytes {start}.."
                             f"{start + count} of a file of {self.size}")
        parts = []
        for i in range(start // BLOCK, (start + max(count, 1) - 1) // BLOCK + 1):
            if i not in self.blocks:
                if len(self.blocks) >= HEADER_BLOCKS:
                    raise ValueError(
                        f"{self.name!r}: its IFDs lie throughout the file (more than {HEADER_BLOCKS} MiB of it "
                        "would be read to find the pages). This reader reads by range a stack whose IFDs lie "
                        "together, as ImageJ writes them")
                self.fh.seek(i * BLOCK)
                want = min(BLOCK, self.size - i * BLOCK)
                got = self.fh.read(want)
                if len(got) != want:
                    raise OSError(f"{self.name!r}: read {len(got)} of {want} bytes at {i * BLOCK}")
                self.blocks[i] = got
            parts.append(self.blocks[i])
        skip = start - (start // BLOCK) * BLOCK
        return b"".join(parts)[skip:skip + count]


class _Tiff:
    """The pages of a TIFF or BigTIFF: uncompressed, of one sample, one size and one sample type, each page one
    run of bytes."""

    def __init__(self, fh: BinaryIO, name: str):
        self.name = name
        size = fh.seek(0, 2)
        self.data = _Header(fh, size, name)
        if size < 16:
            raise ValueError(f"{name!r} is not a TIFF: it has {size} bytes")
        magic = self.data.at(0, 16)
        if magic[:4] not in MAGIC:
            raise ValueError(f"{name!r} is not a TIFF: it starts with {magic[:4]!r}")
        self.order = "<" if magic[:2] == b"II" else ">"
        self.big = struct.unpack(self.order + "H", magic[2:4])[0] == 43
        first = struct.unpack(self.order + ("Q" if self.big else "I"), magic[8:16] if self.big else magic[4:8])[0]

        tags, following = self._ifd(first)
        self.tags = tags
        self.page = self._layout(tags, 0)
        self.description = bytes(self._values(tags[270])).split(b"\0")[0].decode("latin-1") if 270 in tags else ""
        self.shape: tuple[int, int] = self.page["shape"]
        self.dtype = np.dtype(self.page["dtype"]).newbyteorder(self.order)
        self.frame_bytes = self.shape[0] * self.shape[1] * self.dtype.itemsize
        self.starts: list[int] = [self.page["start"]]       # where each page's pixels begin
        seen = {first}
        while following:
            if following in seen:
                raise ValueError(f"{name!r}: the IFD at {following} is linked twice")
            seen.add(following)
            tags, following = self._ifd(following)
            page = self._layout(tags, len(self.starts))
            if (page["shape"], page["dtype"]) != (self.page["shape"], self.page["dtype"]):
                raise ValueError(
                    f"{name!r}: page {len(self.starts)} is {page['shape']} {page['dtype']} and page 0 "
                    f"{self.page['shape']} {self.page['dtype']}: the pages of a movie are of one size and type")
            self.starts.append(page["start"])
        self.one_ifd = False
        images = self.count("images")
        if len(self.starts) == 1 and images > 1:
            # a stack that does not fit a TIFF's 4 GB: ImageJ writes one IFD and the images one after another
            self.one_ifd = True
            self.starts = [self.starts[0] + i * self.frame_bytes for i in range(images)]
        if max(self.starts) + self.frame_bytes > size:
            raise ValueError(f"{name!r} is cut short: a page ends at byte {max(self.starts) + self.frame_bytes} "
                             f"of {size}")

    def _ifd(self, offset: int) -> tuple[dict[int, tuple[int, int, bytes]], int]:
        """The entries of the IFD at `offset` as {tag: (type, count, value field)}, and the next IFD's offset."""
        o = self.order
        count_size, entry, field, link = (8, 20, 8, "Q") if self.big else (2, 12, 4, "I")
        n = struct.unpack(o + ("Q" if self.big else "H"), self.data.at(offset, count_size))[0]
        if n > 4096:
            raise ValueError(f"{self.name!r}: an IFD of {n} entries at {offset}: not a TIFF this reader takes")
        body = self.data.at(offset + count_size, n * entry + field)
        tags = {}
        for i in range(n):
            tag, kind = struct.unpack(o + "HH", body[i * entry:i * entry + 4])
            count = struct.unpack(o + link, body[i * entry + 4:i * entry + 4 + field])[0]
            tags[tag] = (kind, count, body[i * entry + 4 + field:(i + 1) * entry])
        return tags, struct.unpack(o + link, body[n * entry:])[0]

    def _values(self, entry: tuple[int, int, bytes], most: int = 1 << 22) -> tuple[int, ...]:
        """An entry's values as whole numbers (a rational as numerator, denominator; text as its bytes)."""
        kind, count, field = entry
        if kind not in TYPES:
            raise ValueError(f"{self.name!r}: a TIFF field of type {kind}")
        letter, width = TYPES[kind]
        n = count * (2 if kind in (5, 10) else 1)
        if n * width > most:
            raise ValueError(f"{self.name!r}: a TIFF field of {n * width} bytes")
        if n * width <= len(field):
            raw = field[:n * width]
        else:
            raw = self.data.at(struct.unpack(self.order + ("Q" if self.big else "I"), field)[0], n * width)
        return struct.unpack(f"{self.order}{n}{letter}", raw)

    def _one(self, tags: dict[int, tuple[int, int, bytes]], tag: int, default: int) -> int:
        return self._values(tags[tag])[0] if tag in tags else default

    def _layout(self, tags: dict[int, tuple[int, int, bytes]], index: int) -> dict:
        """What one page is: shape, sample type and where its pixels begin. Its strips must follow one another,
        so that the page is one run of bytes and a row is found by its number."""
        where = f"{self.name!r} page {index}"
        if 256 not in tags or 257 not in tags or 273 not in tags:
            raise ValueError(f"{where}: no ImageWidth, ImageLength or StripOffsets (a tiled page?): this reader "
                             "takes pages stored in strips")
        width, height = self._one(tags, 256, 0), self._one(tags, 257, 0)
        compression, samples = self._one(tags, 259, 1), self._one(tags, 277, 1)
        bits, kind = self._one(tags, 258, 1), self._one(tags, 339, 1)
        if compression != 1:
            raise ValueError(f"{where}: TIFF compression {compression}: this reader takes uncompressed pages (1), "
                             "of which it reads the rows a box touches")
        if samples != 1:
            raise ValueError(f"{where} has {samples} samples per pixel: this reader takes pages of one sample")
        if (kind, bits) not in SAMPLES:
            raise ValueError(f"{where}: samples of {bits} bits and SampleFormat {kind}: this reader takes "
                             "8, 16 and 32 bit integers and 32 and 64 bit floats")
        if self._one(tags, 266, 1) != 1:
            raise ValueError(f"{where}: FillOrder {self._one(tags, 266, 1)}")
        if width < 1 or height < 1:
            raise ValueError(f"{where}: {width} columns by {height} rows")
        size = width * height * (bits // 8)
        rows = min(self._one(tags, 278, height), height)
        offsets = self._values(tags[273])
        counts = self._values(tags[279]) if 279 in tags else ((size,) if len(offsets) == 1 else ())
        if rows < 1 or len(offsets) != -(-height // rows) or len(counts) != len(offsets):
            raise ValueError(f"{where}: {len(offsets)} strip offsets and {len(counts)} byte counts for "
                             f"{height} rows in strips of {rows}")
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)) or sum(counts) != size:
            raise ValueError(f"{where}: its {len(offsets)} strips hold {sum(counts)} bytes for {size} of pixels, "
                             "or do not lie one after another")
        return {"shape": (height, width), "dtype": SAMPLES[(kind, bits)], "start": offsets[0]}

    def imagej(self) -> dict[str, str]:
        """The first page's ImageJ description as {key: value}; empty for a TIFF that ImageJ did not write."""
        if not self.description.startswith("ImageJ="):
            return {}
        return dict(line.split("=", 1) for line in self.description.splitlines() if "=" in line)

    def count(self, key: str) -> int:
        """An ImageJ count (images, channels, slices, frames); 1 where the header gives none."""
        try:
            return max(int(self.imagej().get(key, "1")), 1)
        except ValueError:
            return 1

    def labels(self) -> list[str]:
        """The page labels ImageJ keeps in its metadata tags (50838, 50839); [] where there are none."""
        try:
            counts = self._values(self.tags[50838])
            blob = bytes(self._values(self.tags[50839], LABELS_MAX))
            head = blob[:counts[0]]
            if struct.unpack(self.order + "I", head[:4])[0] != 0x494A494A:      # "IJIJ"
                return []
            labels, at, k = [], counts[0], 1
            for j in range((len(head) - 4) // 8):
                kind, n = struct.unpack(self.order + "II", head[4 + 8 * j:12 + 8 * j])
                for _ in range(n):
                    if kind == 0x6C61626C:                                       # "labl"
                        labels.append(blob[at:at + counts[k]].decode("utf-16-be" if self.order == ">"
                                                                     else "utf-16-le"))
                    at, k = at + counts[k], k + 1
            return labels
        except (KeyError, IndexError, ValueError, struct.error):   # optional metadata: none that can be read
            return []

    def pixel_nm(self) -> dict[str, float] | None:
        """The pixel size as ImageJ reads it: 1 / X- and YResolution in the description's unit. None where the
        file states no unit of length, and where it states exactly one pixel per unit: ImageJ's pixel width of
        an image that was never calibrated."""
        unit = UNIT_NM.get(self.imagej().get("unit", "").strip().lower())
        if unit is None or 282 not in self.tags or 283 not in self.tags:
            return None
        (xn, xd), (yn, yd) = self._values(self.tags[282])[:2], self._values(self.tags[283])[:2]
        if not (xn and xd and yn and yd) or (xn == xd and yn == yd):
            return None
        return {"y": yd / yn * unit, "x": xd / xn * unit}


def _check_frames(tiff: _Tiff, are_frames: bool) -> None:
    """The pages of the stack are the frames of one time-lapse, in the order they were taken: the file must say
    so (ImageJ frames=N, or page labels that number the times, t:k/N), or the binding (`pages_are_frames`)."""
    name, meta, labels, n = tiff.name, tiff.imagej(), tiff.labels(), len(tiff.starts)
    images, channels, slices, frames = (tiff.count(k) for k in ("images", "channels", "slices", "frames"))
    says = ", ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames", "spacing", "finterval")
                     if k in meta) or "no ImageJ header"
    if meta and images != n:
        raise ValueError(f"{name!r}: ImageJ header {says}, and the file has {n} pages")
    if channels > 1 or (slices > 1 and frames > 1):
        raise ValueError(f"{name!r} is an ImageJ hyperstack ({says}): its {n} pages are not the frames of one "
                         "channel and plane, and this reader takes a movie with one page per frame")
    told = f"page labels {labels[:2]!r} ... {labels[-1]!r}" if len(labels) > 2 else f"page labels {labels!r}"
    found = [PAGE_LABEL.match(text) for text in labels]
    numbered = False
    if n > 1 and len(labels) == n and all(found):
        if any(int(m.group(g) or 1) > 1 for m in found for g in (2, 4)):
            raise ValueError(f"{name!r}: its page labels number channels or z planes ({told}): the pages are not "
                             "the frames of one channel and plane, and this reader takes a movie with one page "
                             "per frame")
        times = [int(m.group(5)) for m in found]
        wrong = next((i for i in range(n - 1) if times[i] >= times[i + 1]), None)
        if wrong is not None:
            raise ValueError(f"{name!r}: pages {wrong} and {wrong + 1} are labelled {labels[wrong]!r} and "
                             f"{labels[wrong + 1]!r}: the pages are not in the order they were taken, and this "
                             "reader takes the order of the frames from the page order")
        numbered = True
    if n > 1 and frames != n and not numbered and not are_frames:
        raise ValueError(
            f"{name!r} has {n} pages and does not say that they are frames ({says}; {told}). Set "
            "params.pages_are_frames: true where the record says that the stack is a time-lapse (its pages are "
            "then the frames, in page order), with the reason in the binding; a stack of z planes is not this "
            "reader's")


class _Movie:
    """The movie: frame t is page t. A read costs the rows of that page that the box touches."""

    axes: str = "tyx"

    def __init__(self, fh: BinaryIO, tiff: _Tiff, whole: bool):
        self.fh, self.name, self.starts = fh, tiff.name, tiff.starts
        self.access: str = "file" if whole else "chunk"     # whole: a deflated zip member, which has no ranges
        self.stored = tiff.dtype
        self.dtype: np.dtype = tiff.dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (len(tiff.starts), *tiff.shape)
        self.voxel_size_nm: dict[str, float] | None = tiff.pixel_nm()

    def _frame(self, t: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        width = self.shape[2]
        if ys.size == 0 or xs.size == 0:
            return np.zeros((*ys.shape, *xs.shape), self.dtype)
        low, high = int(ys.min()), int(ys.max()) + 1
        row = width * self.stored.itemsize
        self.fh.seek(self.starts[t] + low * row)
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


# ------------------------------------------------------------------------------------------------- the document

class _Document:
    """What one TrackMate XML says, gathered as the parser passes: of every spot its frame, ID, VISIBILITY and
    outline (the vertices in micron, as POSITION + offset), the spots of every track, the filtered tracks, the
    Model's units and the ImageData element. Nothing else is kept."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.path: list[str] = []
        self.children: dict[str, int] = {}              # the root's elements, for the error of another document
        self.model: dict[str, str] | None = None
        self.image: dict[str, str] | None = None
        self.seen: set[int] = set()                     # the frames that have a <SpotsInFrame>
        self.ident: list[int] = []                      # per spot, in document order
        self.frame: list[int] = []
        self.visible: list[bool] = []
        self.count: list[int] = []                      # its vertices; 0 for a spot without a usable outline
        self.centre: list[tuple[float, float]] = []     # POSITION_X, POSITION_Y in the document's unit
        self.radius: dict[int, float] = {}              # spot index -> RADIUS, of the spots without an outline
        self.fault: dict[int, str] = {}                 # spot index -> what is wrong with it
        self.parts: list[np.ndarray] = []               # the outlines, each (n, 2): x, y in the document's unit
        self.track_of: dict[int, int] = {}              # spot ID -> TRACK_ID, from the edges
        self.tracks: set[int] = set()                   # every <Track> of <AllTracks>
        self.filtered: set[int] = set()                 # the TRACK_IDs of <FilteredTracks>
        self._frame: int | None = None
        self._track: int | None = None
        self._spot: dict[str, str] | None = None
        self._text: list[str] = []
        self.vertices = np.zeros((0, 2), np.float64)    # set by close()
        self.first = np.zeros(1, np.int64)              # spot i has the vertices first[i]..first[i + 1]

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        # called where the declaration starts, before any entity it declares is read
        raise ValueError(f"{self.url}: the document declares a DOCTYPE, which a TrackMate file does not; it is not "
                         "parsed")

    def _whole(self, attrib: dict[str, str], key: str, tag: str) -> int:
        text = attrib.get(key, "").strip()
        if not WHOLE.fullmatch(text):
            raise ValueError(f"{self.url}: a <{tag}> has {key} {text[:40]!r}, which is not a whole number; {READS}")
        return int(text)

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self.path.append(tag)
        depth = len(self.path)
        if depth == 1 and tag != "TrackMate":
            raise ValueError(f"{self.url}: the root element is <{tag}>; {READS}")
        if depth == 2:
            self.children[tag] = self.children.get(tag, 0) + 1
            if tag == "Model":
                self.model = dict(attrib)
        elif self.path == ["TrackMate", "Settings", "ImageData"]:
            self.image = dict(attrib)
        elif self.path[:2] != ["TrackMate", "Model"]:
            return
        elif self.path[2:] == ["AllSpots", "SpotsInFrame"]:
            self._frame = self._whole(attrib, "frame", tag)
            if self._frame in self.seen:
                raise ValueError(f"{self.url}: two <SpotsInFrame> have the frame {self._frame}; {READS}")
            self.seen.add(self._frame)
        elif self.path[2:] == ["AllSpots", "SpotsInFrame", "Spot"] and self._frame is not None:
            self.ident.append(self._whole(attrib, "ID", tag))
            self.frame.append(self._frame)
            self.visible.append(attrib.get("VISIBILITY", "1").strip() != "0")
            self._spot, self._text = attrib, []
        elif self.path[2:] == ["AllTracks", "Track"]:
            self._track = self._whole(attrib, "TRACK_ID", tag)
            if self._track in self.tracks:
                raise ValueError(f"{self.url}: two <Track> have the TRACK_ID {self._track}; {READS}")
            self.tracks.add(self._track)
        elif self.path[2:] == ["AllTracks", "Track", "Edge"] and self._track is not None:
            for key in ("SPOT_SOURCE_ID", "SPOT_TARGET_ID"):
                ident = self._whole(attrib, key, tag)
                if self.track_of.setdefault(ident, self._track) != self._track:
                    raise ValueError(f"{self.url}: the spot {ident} is on an edge of track {self.track_of[ident]} "
                                     f"and of track {self._track}; a spot is of one track")
        elif self.path[2:] == ["FilteredTracks", "TrackID"]:
            self.filtered.add(self._whole(attrib, "TRACK_ID", tag))

    def _outline(self, spot: dict[str, str], words: list[str]) -> np.ndarray | str | float:
        """The spot's vertices as (n, 2) x, y in the document's unit; of a spot without an outline its RADIUS;
        or what is wrong with the spot."""
        frame = self.frame[-1]
        try:
            x, y = float(spot.get("POSITION_X", "")), float(spot.get("POSITION_Y", ""))
            stated = spot.get("FRAME")
            if not (math.isfinite(x) and math.isfinite(y)) or (stated is not None and float(stated) != frame):
                raise ValueError
        except ValueError:
            self.centre.append((math.nan, math.nan))
            return (f"FRAME {spot.get('FRAME')!r} in <SpotsInFrame frame=\"{frame}\">, POSITION_X "
                    f"{str(spot.get('POSITION_X'))[:40]!r}, POSITION_Y {str(spot.get('POSITION_Y'))[:40]!r}: a spot "
                    "has its frame's number and plain numbers")
        self.centre.append((x, y))
        if "ROI_N_POINTS" not in spot and not words:
            # a spot of a LoG or DoG detector, or one added by hand: a centre and a RADIUS
            try:
                radius = float(spot.get("RADIUS", ""))
            except ValueError:
                radius = math.nan
            if not (math.isfinite(radius) and radius > 0):
                return (f"no outline (no ROI_N_POINTS, no text) and RADIUS {str(spot.get('RADIUS'))[:40]!r}: a "
                        "spot without an outline is a centre and a RADIUS above 0")
            return radius
        points = spot.get("ROI_N_POINTS", "").strip()
        try:
            pairs = np.array(words, np.float64)
        except ValueError:
            pairs = np.zeros(0)
        if (len(words) < 6 or len(words) % 2 or pairs.size != len(words) or not np.isfinite(pairs).all()
                or not WHOLE.fullmatch(points) or int(points) * 2 != len(words)):
            return (f"ROI_N_POINTS {spot.get('ROI_N_POINTS')!r} and {len(words)} words of text "
                    f"({' '.join(words)[:60]!r}): an outline is ROI_N_POINTS pairs 'x y' of plain numbers, three "
                    "at least")
        return pairs.reshape(-1, 2) + (x, y)

    def end(self, tag: str) -> None:
        if self._spot is not None and tag == "Spot":
            outline = self._outline(self._spot, "".join(self._text).split())
            if isinstance(outline, str):
                self.fault[len(self.ident) - 1] = outline
                self.count.append(0)
            elif isinstance(outline, float):
                self.radius[len(self.ident) - 1] = outline
                self.count.append(0)
            else:
                self.parts.append(outline)
                self.count.append(len(outline))
            self._spot = None
        elif tag == "SpotsInFrame":
            self._frame = None
        elif tag == "Track":
            self._track = None
        self.path.pop()

    def data(self, text: str) -> None:
        if self._spot is not None:
            self._text.append(text)

    def close(self) -> None:
        self.vertices = np.concatenate(self.parts) if self.parts else np.zeros((0, 2), np.float64)
        self.first = np.concatenate([[0], np.cumsum(np.array(self.count, np.int64))])
        self.parts = []

    def chosen(self, spots: str) -> list[int]:
        """The indices of the spots that `spots` names."""
        if spots == "visible":
            return [i for i, seen in enumerate(self.visible) if seen]
        if spots == "tracked":
            return [i for i, ident in enumerate(self.ident) if ident in self.track_of]
        return [i for i, ident in enumerate(self.ident) if self.track_of.get(ident) in self.filtered]

    def offers(self) -> str:
        """What the document holds, for the error of a param that does not fit it."""
        frames = {kind: _runs(list({self.frame[i] for i in self.chosen(kind)})) for kind in SPOTS}
        return (f"{len(self.ident)} spots in the frames {_runs(list(set(self.frame)))} and {len(self.tracks)} "
                f"tracks, {len(self.filtered & self.tracks)} of them in <FilteredTracks>; "
                + "; ".join(f"spots '{kind}' ({len(self.chosen(kind))}, {sum(i in self.radius for i in self.chosen(kind))} "
                            f"of them without an outline) are in the frames {frames[kind]}" for kind in SPOTS))

    def grid(self) -> tuple[int, int, int, float, float]:
        """(frames, rows, columns, pixelwidth, pixelheight) from the document's ImageData."""
        image = self.image or {}
        whole = {key: image.get(key, "").strip() for key in ("nframes", "height", "width", "nslices")}
        size: dict[str, float] = {}
        for key in ("pixelwidth", "pixelheight"):
            try:
                size[key] = float(image.get(key, ""))
            except ValueError:
                size[key] = math.nan
        if (not all(WHOLE.fullmatch(v) and int(v) > 0 for v in whole.values())
                or not all(math.isfinite(v) and v > 0 for v in size.values())):
            raise ValueError(f"{self.url}: <ImageData> is {str(image)[:300]}; it must give nframes, height, width "
                             "and nslices as whole numbers above 0 and pixelwidth and pixelheight as numbers above 0")
        if int(whole["nslices"]) != 1:
            raise ValueError(f"{self.url}: <ImageData nslices=\"{whole['nslices']}\">: the document was made on a "
                             "z-stack, where a TrackMate spot is a sphere and has no outline. This snippet fills "
                             "the outlines of a 2D time lapse (nslices 1)")
        return (int(whole["nframes"]), int(whole["height"]), int(whole["width"]), size["pixelwidth"],
                size["pixelheight"])

    def pixel_nm(self) -> dict[str, float] | None:
        unit = UNIT_NM.get(str((self.model or {}).get("spatialunits", "")).strip().lower())
        _, _, _, pw, ph = self.grid()
        return {"y": ph * unit, "x": pw * unit} if unit is not None else None


def _document(io: IO, url: str) -> _Document:
    """The TrackMate XML at `url`, fetched whole and parsed as a stream, once per process."""
    with _PARSING:
        if url in _PARSED:
            return _PARSED[url]
        doc = _Document(url)
        parser = ElementTree.XMLParser(target=doc)
        start = b""
        try:
            with open(io.fetch(url), "rb") as fh:
                for block in iter(lambda: fh.read(BLOCK), b""):
                    start = start or block[:16]
                    parser.feed(block)
            parser.close()
        except ElementTree.ParseError as e:
            raise ValueError(f"{url}: does not parse as XML ({e}; it starts {start!r}); {READS}") from None
        if doc.model is None or doc.image is None or not doc.ident:
            found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(doc.children.items())[:SHOWN]) or "no elements"
            raise ValueError(f"{url}: the root <TrackMate> holds {found}, with{'' if doc.image else 'out'} a "
                             f"<Settings><ImageData> and {len(doc.ident)} <Spot> in <Model><AllSpots>; {READS}")
        if len(set(doc.ident)) != len(doc.ident):
            seen: set[int] = set()
            twice = next(i for i in doc.ident if i in seen or seen.add(i))
            raise ValueError(f"{url}: its {len(doc.ident)} spots have {len(set(doc.ident))} different IDs (ID "
                             f"{twice} is used twice); an ID names one spot")
        doc.grid()
        _PARSED[url] = doc
        return doc


def _fill(x1: np.ndarray, y1: np.ndarray, ya: int, yb: int, xa: int, xb: int) -> np.ndarray:
    """Which pixels of the rows ya..yb-1 and columns xa..xb-1 the polygon with the vertices (x1, y1), in pixels,
    holds: those whose centre (column, row) has an odd number of edges crossing its row to its right. A centre
    exactly on an edge is not to the left of it, so it is in the polygon that lies to its right and not in the
    one to its left: of two polygons that share an edge exactly one has the pixel. This is how TrackMate counts
    a spot's pixels."""
    x2, y2 = np.roll(x1, -1), np.roll(y1, -1)               # the edge i runs from vertex i to vertex i + 1
    dy = y2 - y1
    slope = np.divide(x2 - x1, dy, out=np.zeros_like(dy), where=dy != 0)
    out = np.zeros((yb - ya, xb - xa), bool)
    xs = np.arange(xa, xb, dtype=np.float64)[None, :, None]
    step = max(1, CELLS // max(1, (xb - xa) * len(x1)))
    for a in range(ya, yb, step):
        ys = np.arange(a, min(a + step, yb), dtype=np.float64)[:, None, None]
        crossed = (y1 <= ys) != (y2 <= ys)                  # the edge passes the row's line of centres
        at = x1 + (ys - y1) * slope                         # where it does
        out[a - ya:a - ya + ys.shape[0]] = np.count_nonzero(crossed & (xs < at), axis=2) % 2 == 1
    return out


class _Painted:
    """A document's chosen spots, ready to paint: per frame its spots, the highest number first, so that of two
    spots that cover one pixel the lower number is painted last and stays."""

    def __init__(self, doc: _Document, ids: str, spots: str, no_outline: str | None, shape: tuple[int, int, int]):
        url = doc.url
        frames, rows, cols, pw, ph = doc.grid()
        if (frames, rows, cols) != shape:
            raise ValueError(
                f"{url}: <ImageData> has nframes {frames}, height {rows}, width {cols} (filename "
                f"{str((doc.image or {}).get('filename'))[:80]!r}), and the movie bound with it has {shape[0]} "
                f"frames of {shape[1]} rows by {shape[2]} columns: the document is not of this movie's grid. Bind "
                "the XML with the movie it was made on")
        beyond = sorted({f for f in doc.frame if f >= frames})
        if beyond:
            raise ValueError(f"{url}: <SpotsInFrame> of the frames {_runs(beyond)}, and <ImageData nframes=\""
                             f"{frames}\">: a frame is 0..{frames - 1}")
        chosen = doc.chosen(spots)
        if not chosen:
            raise ValueError(f"{url}: no spot of params.spots '{spots}', so the label would be empty. The document "
                             f"has {doc.offers()}")
        bare = [i for i in chosen if i in doc.radius]
        if bare and no_outline is None:
            radii = sorted({doc.radius[i] for i in bare})
            raise ValueError(
                f"{url}: {len(bare)} of the {len(chosen)} spots of params.spots '{spots}' have no outline (no "
                f"ROI_N_POINTS, no text): a centre and a RADIUS, as a spot added by hand or found by a LoG or DoG "
                f"detector has. They are in the frames {_runs(list({doc.frame[i] for i in bare}))}, "
                f"{sum(doc.ident[i] in doc.track_of for i in bare)} of them on a track, their RADIUS "
                f"{radii[0]:g}..{radii[-1]:g} {str((doc.model or {}).get('spatialunits'))[:20]} (pixelwidth {pw:g}; "
                f"the first, <Spot ID=\"{doc.ident[bare[0]]}\"> of frame {doc.frame[bare[0]]}). Set "
                "params.no_outline: 'disc' paints each as the disc of its RADIUS about its centre, as TrackMate "
                "draws it; 'skip' leaves them out, so the label holds the outlined spots only. The document has "
                f"{doc.offers()}")
        if no_outline == "skip":
            chosen = [i for i in chosen if i not in doc.radius]
            if not chosen:
                raise ValueError(f"{url}: every spot of params.spots '{spots}' is without an outline, so with "
                                 f"params.no_outline 'skip' the label would be empty. The document has {doc.offers()}")
        faulty = [i for i in chosen if i in doc.fault]
        if faulty:
            i = faulty[0]
            raise ValueError(f"{url}: {len(faulty)} of the {len(chosen)} spots of params.spots '{spots}' cannot be "
                             f"painted, the first <Spot ID=\"{doc.ident[i]}\"> of frame {doc.frame[i]}: "
                             f"{doc.fault[i]}. The document has {doc.offers()}")
        if ids == "spot":
            number = {i: doc.ident[i] + 1 for i in chosen}
        else:
            number = {i: doc.track_of[doc.ident[i]] + 1 for i in chosen}    # spots is tracked or filtered here
        if max(number.values()) > np.iinfo(np.uint32).max:
            raise ValueError(f"{url}: the number {max(number.values())} does not fit the label's uint32")
        self.x, self.y, self.first = doc.vertices[:, 0] / pw, doc.vertices[:, 1] / ph, doc.first
        self.disc: dict[int, tuple[float, float, float, float]] = {}    # spot -> centre and half axes, in pixels
        self.box: dict[int, tuple[int, int, int, int]] = {}     # spot -> the rows and columns with a centre in reach
        for i in chosen:
            if i in doc.radius:
                cx, cy, rx, ry = doc.centre[i][0] / pw, doc.centre[i][1] / ph, doc.radius[i] / pw, doc.radius[i] / ph
                self.disc[i] = (cx, cy, rx, ry)
                self.box[i] = (math.ceil(cy - ry), math.floor(cy + ry) + 1, math.ceil(cx - rx), math.floor(cx + rx) + 1)
                continue
            x, y = self.x[self.first[i]:self.first[i + 1]], self.y[self.first[i]:self.first[i + 1]]
            self.box[i] = (math.ceil(float(y.min())), math.floor(float(y.max())) + 1,
                           math.ceil(float(x.min())), math.floor(float(x.max())) + 1)
        off = [i for i, (ya, yb, xa, xb) in self.box.items() if ya >= rows or yb <= 0 or xa >= cols or xb <= 0]
        if off:
            ya, yb, xa, xb = self.box[off[0]]
            raise ValueError(f"{url}: {len(off)} of the {len(chosen)} outlines lie wholly outside the {rows} rows "
                             f"and {cols} columns of <ImageData> (pixelwidth {pw:g}, pixelheight {ph:g}), the first, "
                             f"<Spot ID=\"{doc.ident[off[0]]}\"> of frame {doc.frame[off[0]]}, over the rows "
                             f"{ya}..{yb - 1} and the columns {xa}..{xb - 1}: the spots are not on this grid")
        self.number = number
        self.of_frame: dict[int, list[int]] = {}
        for i in sorted(chosen, key=lambda i: -number[i]):
            self.of_frame.setdefault(doc.frame[i], []).append(i)

    def paint(self, t: int, out: np.ndarray, y0: int, x0: int) -> None:
        """Paint the box `out` (zeros) of frame t, which stands at row y0 and column x0. Each pixel is decided
        alone, so a region reads as the same pixels of the whole frame. A frame without spots stays background."""
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        for i in self.of_frame.get(t, ()):
            ya, yb, xa, xb = self.box[i]
            ya, yb, xa, xb = max(ya, y0), min(yb, y1), max(xa, x0), min(xb, x1)
            if ya >= yb or xa >= xb:
                continue
            if i in self.disc:      # the pixels whose centre is no farther than RADIUS from the spot's centre
                cx, cy, rx, ry = self.disc[i]
                inside = (((np.arange(ya, yb, dtype=np.float64)[:, None] - cy) / ry) ** 2
                          + ((np.arange(xa, xb, dtype=np.float64)[None, :] - cx) / rx) ** 2) <= 1.0
            else:
                a, b = self.first[i], self.first[i + 1]
                inside = _fill(self.x[a:b], self.y[a:b], ya, yb, xa, xb)
            out[ya - y0:yb - y0, xa - x0:xb - x0][inside] = self.number[i]


class _Label:
    """tyx instance ids: in frame t every pixel of a spot's outline holds the spot's number, every other pixel 0.

    With the movie in the urls the grid is the movie's and the document is fetched and parsed at the first read;
    without it the document is parsed at open and the grid is its ImageData."""

    axes: str = "tyx"
    access: str = "plane"       # the document is held once parsed, so a plane costs no bytes: the harness may search it

    def __init__(self, io: IO, url: str, ids: str, spots: str, no_outline: str | None, movie: _Movie | None):
        self.io, self.url, self.ids, self.spots, self.no_outline = io, url, ids, spots, no_outline
        self.dtype: np.dtype = np.dtype("uint32")
        self.painted: _Painted | None = None
        if movie is not None:
            self.shape: tuple[int, ...] = movie.shape
            self.voxel_size_nm: dict[str, float] | None = movie.voxel_size_nm
        else:
            doc = _document(io, url)
            frames, rows, cols, _, _ = doc.grid()
            self.shape = (frames, rows, cols)
            self.voxel_size_nm = doc.pixel_nm()
            self.painted = _Painted(doc, ids, spots, no_outline, (frames, rows, cols))

    def _plane(self, painted: _Painted, t: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        if ys.size == 0 or xs.size == 0:
            return np.zeros((*ys.shape, *xs.shape), self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())
        box = np.zeros((int(ys.max()) + 1 - y0, int(xs.max()) + 1 - x0), self.dtype)   # the region's box, then
        painted.paint(t, box, y0, x0)                                                    # its picks
        return box[ys - y0][..., xs - x0]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self.painted is None:
            frames, rows, cols = self.shape
            self.painted = _Painted(_document(self.io, self.url), self.ids, self.spots, self.no_outline,
                                    (frames, rows, cols))
        painted = self.painted
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))
        if ts.ndim == 0:
            return self._plane(painted, int(ts), ys, xs)
        return np.stack([self._plane(painted, int(t), ys, xs) for t in ts]) if ts.size else \
            np.zeros((0, *ys.shape, *xs.shape), self.dtype)


# ------------------------------------------------------------------------------------------------------ opening

def _choice(params: dict, key: str, choices: tuple[str, ...], meaning: str) -> str:
    value = params.get(key, choices[0])
    if value not in choices:
        raise ValueError(f"params.{key} is {value!r}; it is one of {', '.join(choices)} ({meaning}), "
                         f"{choices[0]} when left out")
    return value


def _begin(io: IO, url: str) -> tuple[BinaryIO, bool, bytes]:
    """The file, seekable, whether it had to be staged whole, and its first bytes."""
    try:
        fh, whole = io.open(url), False
    except NeedsFetch:          # a deflated zip member, which cannot be read in part
        fh, whole = open(io.fetch(url), "rb"), True
    fh.seek(0)
    return fh, whole, fh.read(16)


def open_array(src: Source, io: IO) -> Array:
    ids = _choice(src.params, "ids", IDS, "spot: a pixel holds its spot's ID + 1, a number of its own for every "
                  "outline; track: the TRACK_ID + 1 of the spot's track, the same in every frame, which the "
                  "daughters of a division share")
    spots = _choice(src.params, "spots", SPOTS, "visible: every spot with VISIBILITY 1, tracked or not; tracked: "
                    "the spots of every track; filtered: the spots of the tracks in <FilteredTracks>")
    if ids == "track" and spots == "visible":
        raise ValueError("params.ids 'track' with params.spots 'visible' (the default): a spot outside the tracks "
                         "has no TRACK_ID. With ids 'track' set spots 'filtered' or 'tracked'; with spots "
                         "'visible' leave ids out")
    no_outline = src.params.get("no_outline")
    if no_outline is not None and no_outline not in NO_OUTLINE:
        raise ValueError(f"params.no_outline is {no_outline!r}; it is one of {', '.join(NO_OUTLINE)} (disc: a spot "
                         "without an outline is painted as the disc of its RADIUS about its centre; skip: it is "
                         "left out). Left out, a document that has such spots among those painted raises and "
                         "counts them")
    urls = [u for url in src.urls for u in io.expand(url)]
    takes = ("The raw is one TIFF movie alone; a label is one TrackMate XML, alone or with the movie it was made "
             "on (the raw's url), in any order")
    if not 1 <= len(urls) <= 2:
        raise ValueError(f"urls are {len(urls)} files ({', '.join(_name(u) for u in urls[:SHOWN])}). {takes}")

    # The files are told apart by their first bytes. Of two, the one named as a TIFF is looked at first: when it
    # is the movie the other is the document, which is then not touched before the first read.
    movie: tuple[str, BinaryIO, bool] | None = None
    others: list[str] = []
    began: list[str] = []
    for url in sorted(urls, key=lambda u: not _name(u).lower().endswith((".tif", ".tiff"))):
        if movie is not None:
            others.append(url)
            continue
        fh, whole, start = _begin(io, url)
        began.append(f"{_name(url)} starts {start!r}")
        if start[:4] in MAGIC:
            movie = (url, fh, whole)
        elif start.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
            others.append(url)
        else:
            raise ValueError(f"{'; '.join(began)}: neither a TIFF nor an XML document. {takes}")
    if len(others) > 1:
        raise ValueError(f"urls hold no TIFF ({'; '.join(began)}). {takes}")

    array: _Movie | None = None
    if movie is not None:
        url, fh, whole = movie
        tiff = _Tiff(fh, _name(url))
        _check_frames(tiff, bool(src.params.get("pages_are_frames")))
        array = _Movie(fh, tiff, whole)
    if not others:
        given = [key for key in ("ids", "spots", "no_outline") if key in src.params]
        if given:
            raise ValueError(f"params.{', params.'.join(given)} choose what a label paints, and these urls are the "
                             f"movie alone, which is a raw. {takes}")
        return array
    return _Label(io, others[0], ids, spots, no_outline, array)
