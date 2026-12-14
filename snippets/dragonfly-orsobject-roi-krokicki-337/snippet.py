"""One region of interest of a Dragonfly (ORS) .ORSObject file as a zyx uint8 {0, 1} mask, read by range.

The file, as the nine ROI files of figshare 24033777 have it (Dragonfly 2022.2):

    0    b"ORSD"
    4    uint64 LE   offset of the XML document that ends the file
    12   records, each a uint64 LE byte length and that many bytes; the XML says where each begins
    ...  XML: <XVision_Objects> holding one <CxvVolume_ROI> with <orientationBox> (spacing and size in metres per
         box direction, and each direction as a unit vector in Dragonfly's world), <RecordOffset> and, in a file
         whose grid has more than 2**32 voxels, <RecordOffsetLL>

A ROI is a set of voxels, stored as runs: the record at RecordOffset is uint32 LE pairs (first, last), both
inclusive, of the linear voxel index i + n0 * (j + n1 * k) along box directions 0, 1, 2, sorted. The record at
RecordOffsetLL is the same in uint64, for the planes whose indices do not fit 32 bits. Nothing is compressed, so
the runs of a few rows of one plane are a byte range found by bisection, and a read fetches no more than that.
"""
import re
import struct
import threading
import xml.etree.ElementTree as ET
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1
NAME = "dragonfly-orsobject-roi-krokicki-337"
MAGIC = b"ORSD"
ROI = "CxvVolume_ROI"        # the one object class read here: a binary region of interest
XML_MAX = 16 << 20           # the trailing XML of a ROI is a few kB; a longer one is not parsed
BRACKET = 4096               # runs: a bisection ends by reading this many pairs at once
WORLD = "xyz"
NEAR = 0.9                   # a box direction is taken for the axis its unit vector has this much of (within 26°)


class _Runs:
    """One run record: `count` sorted (first, last) pairs of `dtype`, from byte `offset` of the file."""

    def __init__(self, fh: BinaryIO, lock: threading.Lock, offset: int, count: int, dtype: str) -> None:
        self._fh, self._lock, self._offset, self.count = fh, lock, offset, count
        self._dtype = np.dtype(dtype)
        self._probes: dict[int, int] = {}     # pair number -> its first index, as bisections read them
        self._found: dict[int, int] = {}      # a linear index -> the first pair that starts at or after it
        self._span: tuple[int, int] | None = None

    def pairs(self, a: int, b: int) -> np.ndarray:
        """Pairs a..b-1 as int64, shape (b - a, 2)."""
        if b <= a:
            return np.empty((0, 2), np.int64)
        width = 2 * self._dtype.itemsize
        with self._lock:
            self._fh.seek(self._offset + a * width)
            data = self._fh.read((b - a) * width)
        if len(data) != (b - a) * width:
            raise ValueError(f"run record cut short: {len(data)} of {(b - a) * width} bytes at pair {a}")
        return np.frombuffer(data, self._dtype).reshape(-1, 2).astype(np.int64)

    def span(self) -> tuple[int, int]:
        """The first and the last linear index the record holds; it has at least one pair."""
        if self._span is None:
            self._span = int(self.pairs(0, 1)[0, 0]), int(self.pairs(self.count - 1, self.count)[0, 1])
        return self._span

    def _first(self, n: int) -> int:
        if n not in self._probes:
            self._probes[n] = int(self.pairs(n, n + 1)[0, 0])
        return self._probes[n]

    def _find(self, index: int) -> int:
        """The number of the first pair whose first index is >= `index` (count when there is none)."""
        if index not in self._found:
            lo, hi = 0, self.count
            while hi - lo > BRACKET:
                mid = (lo + hi) // 2
                if self._first(mid) < index:
                    lo = mid + 1
                else:
                    hi = mid
            self._found[index] = lo + int(np.searchsorted(self.pairs(lo, hi)[:, 0], index))
        return self._found[index]

    def within(self, first: int, last: int) -> tuple[np.ndarray, np.ndarray]:
        """(firsts, lasts) of the runs that touch the linear indices first..last-1, cut to them."""
        if not self.count or last <= self.span()[0] or first > self.span()[1]:
            return np.empty(0, np.int64), np.empty(0, np.int64)     # none of its runs: nothing to look up
        a, b = self._find(first), self._find(last)
        p = self.pairs(max(a - 1, 0), b)       # the pair before may be a run that reaches in from below
        if np.any(p[:, 1] < p[:, 0]) or np.any(p[1:, 0] <= p[:-1, 1]):
            raise ValueError("run record is not sorted (first, last) pairs; this is not the ROI layout "
                             f"{NAME} reads")
        p = p[p[:, 1] >= first]
        return np.maximum(p[:, 0], first), np.minimum(p[:, 1], last - 1)


class _Roi:
    axes, access = "zyx", "plane"
    dtype: np.dtype = np.dtype(np.uint8)

    def __init__(self, fh: BinaryIO, orientation: str | None) -> None:
        size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(12)
        if head[:4] != MAGIC or len(head) < 12:
            raise ValueError(f"not an ORSObject file: it starts with {head[:4]!r}, not {MAGIC!r}")
        (xml_at,) = struct.unpack_from("<Q", head, 4)
        if not 12 <= xml_at < size or size - xml_at > XML_MAX:
            raise ValueError(f"bad ORSObject header: XML offset {xml_at} in a file of {size} bytes")
        fh.seek(xml_at)
        root = ET.fromstring(fh.read(size - xml_at))
        held = [f"{e.tag} {e.findtext('title', '')!r}" for e in root]
        rois = [e for e in root if e.tag == ROI]
        if len(rois) != 1:
            raise ValueError(f"{NAME} reads a file that holds one {ROI} (a binary region of interest); this "
                             f"file holds: {', '.join(held) or 'no object'}")
        roi = rois[0]
        box = roi.find("orientationBox")
        if box is None or any(box.find(f"direction{d}") is None for d in range(3)):
            raise ValueError(f"{held[0]} has no orientationBox with three directions, which gives its grid")
        if (t := int(roi.findtext("TSize", "1"))) != 1:
            raise ValueError(f"{held[0]} has {t} time steps; {NAME} reads a ROI of one")
        spacing = [float(box.get(f"direction{d}Spacing", "0")) for d in range(3)]      # metres
        extent = [float(box.get(f"direction{d}Size", "0")) for d in range(3)]
        if min(spacing) <= 0:
            raise ValueError(f"{held[0]}: orientationBox spacing {spacing} is not positive")
        counts = [e / s for e, s in zip(extent, spacing)]
        n = [round(c) for c in counts]
        if min(n) < 1 or any(abs(c - k) > 0.01 for c, k in zip(counts, n)):
            raise ValueError(f"{held[0]}: orientationBox size / spacing = {counts} is not a whole number of voxels")
        vectors = [[float(box.find(f"direction{d}").get(a, "0")) for a in WORLD] for d in range(3)]
        said = "".join("+-"[v[k] < 0] + WORLD[k] for v in vectors for k in [int(np.argmax(np.abs(v)))]
                       if abs(v[k]) >= NEAR * float(np.linalg.norm(v)))
        offers = (f"the file's box has {n[0]} x {n[1]} x {n[2]} voxels along its directions 0, 1, 2, which point "
                  f"along {vectors[0]}, {vectors[1]}, {vectors[2]} (x, y, z)"
                  + (f", that is orientation {said}" if sorted(said[1::2]) == list(WORLD) else ""))
        chosen = said if orientation is None else orientation
        if not re.fullmatch(r"([+-][xyz]){3}", chosen) or sorted(chosen[1::2]) != list(WORLD):
            what = ("its directions are not near three different axes, so set params.orientation"
                    if orientation is None else f"orientation {orientation!r} is not that")
            raise ValueError("orientation is three signed axes, one per box direction 0, 1, 2, each of x, y, z "
                             f"once: '+x+y+z' is the grid as stored, '-y+x+z' is direction 0 down the rows; "
                             f"{what}; {offers}")
        # per output axis: the box direction that runs along it, and whether it runs backwards
        self._along = {chosen[2 * d + 1]: (d, chosen[2 * d] == "-") for d in range(3)}
        self._n = n
        self.shape: tuple[int, ...] = tuple(n[self._along[a][0]] for a in "zyx")
        self.voxel_size_nm: dict[str, float] | None = {
            a: round(spacing[self._along[a][0]] * 1e9, 6) for a in "zyx"}      # metres in the file
        lock = threading.Lock()                # one file position, and reads may come from several threads
        self._records: list[_Runs] = []
        total = n[0] * n[1] * n[2]
        for tag, dtype in (("RecordOffset", "<u4"), ("RecordOffsetLL", "<u8")):
            if (text := roi.findtext(tag)) is None:
                continue
            at, width = int(text), 2 * np.dtype(dtype).itemsize
            fh.seek(at)
            length = fh.read(8)
            (nbytes,) = struct.unpack("<Q", length) if 12 <= at <= xml_at - 8 and len(length) == 8 else (-1,)
            if nbytes < 0 or at + 8 + nbytes > xml_at or nbytes % width:
                raise ValueError(f"{held[0]}: {tag} {at} is not a run record of {width}-byte pairs before the "
                                 f"XML at {xml_at} (length {nbytes})")
            runs = _Runs(fh, lock, at + 8, nbytes // width, dtype)
            # the last index stored must lie on the grid the box gives, or the shape reported here is wrong
            if runs.count and (last := runs.span()[1]) >= total:
                raise ValueError(f"{held[0]}: {tag} holds voxel index {last}, outside the {total} voxels of "
                                 f"the orientationBox grid {n}; the file's layout is not the one {NAME} reads")
            self._records.append(runs)
        if not self._records:
            raise ValueError(f"{held[0]} names no RecordOffset or RecordOffsetLL: no voxel runs to read")

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels lo[d]..hi[d]-1 along each box direction d, as a mask indexed [k, j, i] (direction 2, 1, 0)."""
        n0, n1, _ = self._n
        rows = hi[1] - lo[1]
        out = np.zeros((hi[2] - lo[2], rows, hi[0] - lo[0]), np.uint8)
        for k in range(lo[2], hi[2]) if out.size else ():
            first = (k * n1 + lo[1]) * n0                       # linear index of the first voxel of the rows
            edges = np.zeros(rows * n0 + 1, np.int32)           # +1 where a run begins, -1 after it ends
            for runs in self._records:
                begin, end = runs.within(first, first + rows * n0)
                np.add.at(edges, begin - first, 1)
                np.add.at(edges, end + 1 - first, -1)
            if edges.any():
                out[k - lo[2]] = np.cumsum(edges[:-1]).reshape(rows, n0)[:, lo[0]:hi[0]] != 0
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        lo, hi = [0, 0, 0], [0, 0, 0]
        picks: list[int | np.ndarray | slice] = []
        flips: list[int] = []
        for at, (axis, size) in enumerate(zip("zyx", self.shape)):
            sel = region.get(axis, slice(None))
            span = range(size)[sel] if isinstance(sel, slice) else range(range(size)[sel], range(size)[sel] + 1)
            a, b = (min(span[0], span[-1]), max(span[0], span[-1]) + 1) if span else (0, 0)
            d, backwards = self._along[axis]
            lo[d], hi[d] = (self._n[d] - b, self._n[d] - a) if backwards else (a, b)
            flips += [at] if backwards else []
            picks.append(0 if not isinstance(sel, slice) else slice(None) if span == range(a, b)
                         else np.asarray(span, np.intp) - a)
        box = self._box(lo, hi)                                  # [k, j, i]: direction d is axis 2 - d
        out = np.flip(box.transpose([2 - self._along[a][0] for a in "zyx"]), flips)
        for at in (2, 1, 0):                                     # one axis at a time; an int drops its axis
            out = out[(slice(None),) * at + (picks[at],)]
        return np.ascontiguousarray(out)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one .ORSObject file, got {len(src.urls)} urls")
    orientation: str | None = src.params.get("orientation")
    return _Roi(io.open(src.urls[0]), orientation)
