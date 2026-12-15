"""One Dragonfly (Object Research Systems) `.ORSObject` file that holds one volume ROI, as a zyx uint8 {0,1} mask.

The format is not published. This is the layout of the nine ROI files of figshare 24033777 (Dragonfly 2022.2),
found by reading them and checked against the raw volume they annotate (README). All integers little-endian:

    0        4   b"ORSD"
    4        8   u64  offset of the XML document that ends the file
    12       8   u64  P, the length of the property block
    20       P   properties: UTF-16BE strings, NUL-terminated, key then value (not used here)
    20 + P   8   u64  byte length of the 32-bit runs, then the runs: (u32 first, u32 last) each
    ...      8   u64  byte length of the 64-bit runs, then the runs: (u64 first, u64 last) each; this block is
                      absent when the 32-bit one ends at the XML document
    XML          <XVision_Objects><CxvVolume_ROI> ... </CxvVolume_ROI></XVision_Objects>

A run is a stretch of voxels inside the ROI, first and last included, as linear indices i + ni * (j + nj * k)
over the ROI's grid: i along the box's direction0, j along direction1, k along direction2. The runs are sorted
and do not touch, the 32-bit block holding those below 2**32 and the 64-bit block the rest. So the rows j0..j1 of
one plane k are one stretch of each block, found by bisection and read as one range: nothing else is fetched.
"""
import struct
import xml.etree.ElementTree as ET
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MAGIC = b"ORSD"
ROI = "CxvVolume_ROI"
XML_MAX = 1 << 22            # the documents seen are under 5 kB
FRAMES = ("box", "stored")   # values of the `frame` param
ALIGNED = 0.996              # cos 5 degrees: how far a box direction may lean from a world axis in frame `box`
SCAN = 4096                  # runs: a bisection range this short is read at once

Block = tuple[int, int, int]   # byte offset of a block's first run, number of runs, bytes per index (4 or 8)


def _number(node: ET.Element | None, name: str, what: str) -> float:
    value = None if node is None else node.get(name)
    if value is None:
        raise ValueError(f"the ROI's XML has no {what} {name}")
    return float(value)


class _Roi:
    axes, access = "zyx", "plane"
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, fh: BinaryIO, frame: str, title: str | None) -> None:
        self._fh = fh
        self._probed: dict[int, int] = {}
        size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(20)
        if len(head) < 20 or head[:4] != MAGIC:
            raise ValueError(f"not an ORSObject file: it starts with {head[:4]!r}, not {MAGIC!r}")
        xml_at, props = struct.unpack("<QQ", head[4:])
        if not 20 + props + 8 <= xml_at < size or size - xml_at > XML_MAX:
            raise ValueError(f"bad ORSObject header: XML at {xml_at}, property block of {props} bytes, file of "
                             f"{size} bytes")
        fh.seek(xml_at)
        self._describe(fh.read(size - xml_at), 20 + props, frame, title)
        self._blocks: list[Block] = []
        at = 20 + props
        for width in (4, 8):                     # the 32-bit runs, then the 64-bit runs if the file goes on
            if at == xml_at:
                break
            fh.seek(at)
            (length,) = struct.unpack("<Q", fh.read(8))
            if length % (2 * width) or at + 8 + length > xml_at:
                raise ValueError(f"bad block of {8 * width}-bit runs at byte {at}: {length} bytes, XML at {xml_at}")
            self._blocks.append((at + 8, length // (2 * width), width))
            at += 8 + length
        if at != xml_at:
            raise ValueError(f"the run blocks end at byte {at}, not at the XML document ({xml_at})")
        voxels = int(np.prod(self._n))
        for block in self._blocks[::-1]:         # the last run of all must lie on the grid the XML gives
            if block[1]:
                last = int(self._runs(block, block[1] - 1, block[1])[0, 1])
                if last >= voxels:
                    raise ValueError(f"the last run ends at voxel {last}, outside the grid {self.grid} of "
                                     f"{voxels} voxels")
                break

    def _describe(self, xml: bytes, record: int, frame: str, title: str | None) -> None:
        """The XML document: one ROI, its title, grid and box. Sets the grid, the frame, shape and voxel size."""
        root = ET.fromstring(xml)
        objects = [e.tag for e in root]
        if objects != [ROI]:
            raise ValueError(f"the file holds {objects or 'no object'}; this snippet reads a file of one {ROI} "
                             f"(a binary region of interest), not image data or a multi-ROI")
        roi = root[0]
        self.title: str = (roi.findtext("title") or "").strip()
        box = roi.find("orientationBox")
        spacing = [_number(box, f"direction{d}Spacing", "orientationBox") for d in range(3)]
        extent = [_number(box, f"direction{d}Size", "orientationBox") for d in range(3)]
        if min(spacing) <= 0:
            raise ValueError(f"orientationBox spacing {spacing} is not positive")
        counts = [e / s for e, s in zip(extent, spacing)]
        self._n: list[int] = [round(c) for c in counts]         # ni, nj, nk
        if any(n < 1 or abs(c - n) > 1e-3 for c, n in zip(counts, self._n)):
            raise ValueError(f"orientationBox size / spacing = {counts} is not a whole number of voxels")
        self.grid: str = "{} x {} x {} voxels along direction0, direction1, direction2".format(*self._n)
        if (roi.findtext("TSize") or "1").strip() != "1":
            raise ValueError(f"ROI {self.title!r} has TSize {roi.findtext('TSize')}: a time series is not read")
        if (stated := roi.findtext("RecordOffset")) is not None and int(stated) != record:
            raise ValueError(f"the XML puts the ROI's record at byte {stated}, the header at byte {record}")
        if title is not None and title != self.title:
            raise ValueError(f"title {title!r} is not this file's: it holds one ROI titled {self.title!r} "
                             f"({self.grid})")
        dirs = [[_number(box.find(f"direction{d}"), a, f"direction{d}") for a in "xyz"] for d in range(3)]
        # out axis -> (the stored direction it runs along, whether it runs against it)
        self._src: dict[str, tuple[int, bool]] = {"x": (0, False), "y": (1, False), "z": (2, False)}
        if frame == "box":
            # The box says where the stored grid lies in Dragonfly's world: direction d points along the world
            # axis its largest component names, backwards if that is negative. The mask is returned in the
            # world's axes, as the image the ROI was drawn on is; a lean of a few voxels across the volume and
            # the box's origin are left out (README: the grid is the image's, voxel for voxel).
            lead = [int(np.argmax(np.abs(v))) for v in dirs]
            if sorted(lead) != [0, 1, 2] or lead[2] != 2 or any(abs(v[a]) < ALIGNED for v, a in zip(dirs, lead)):
                raise ValueError(
                    f"frame 'box' needs direction0 and direction1 within 5 degrees of the world's x and y axes "
                    f"and direction2 of z; the box of ROI {self.title!r} has {dirs}. frame: stored reads the "
                    f"grid as stored instead (x = direction0, y = direction1, z = direction2: zyx "
                    f"{self._n[::-1]})")
            self._src = {"xyz"[a]: (d, v[a] < 0) for d, (v, a) in enumerate(zip(dirs, lead))}
        self.shape: tuple[int, ...] = tuple(self._n[self._src[a][0]] for a in "zyx")
        self.voxel_size_nm: dict[str, float] | None = {a: spacing[self._src[a][0]] * 1e9 for a in "zyx"}  # metres

    def _runs(self, block: Block, a: int, b: int) -> np.ndarray:
        """Runs a..b of a block as rows (first, last): one range."""
        at, _, width = block
        self._fh.seek(at + 2 * width * a)
        raw = self._fh.read(2 * width * (b - a))
        if len(raw) != 2 * width * (b - a):
            raise ValueError(f"file ends inside the runs at byte {at + 2 * width * a}")
        return np.frombuffer(raw, f"<u{width}").astype(np.int64).reshape(-1, 2)

    def _first(self, block: Block, field: int, value: int) -> int:
        """Index of the block's first run whose first (field 0) or last (field 1) voxel is >= value."""
        at, n, width = block
        lo, hi = 0, n
        while hi - lo > SCAN:
            mid = (lo + hi) // 2
            where = at + (2 * mid + field) * width
            if where not in self._probed:
                self._fh.seek(where)
                self._probed[where] = int.from_bytes(self._fh.read(width), "little")
            lo, hi = (mid + 1, hi) if self._probed[where] < value else (lo, mid)
        if hi > lo:
            lo += int(np.searchsorted(self._runs(block, lo, hi)[:, field], value))
        return lo

    def _rows(self, k: int, j0: int, j1: int) -> np.ndarray:
        """Rows j0..j1 of stored plane k as a bool array [j, i]."""
        ni, nj, _ = self._n
        lo, hi = (k * nj + j0) * ni, (k * nj + j1) * ni
        edges = np.zeros(hi - lo + 1, np.int32)
        for block in self._blocks:
            a, b = self._first(block, 1, lo), self._first(block, 0, hi)
            if b > a:
                runs = self._runs(block, a, b)
                if np.any(runs[:, 1] < runs[:, 0]) or np.any(runs[1:, 0] <= runs[:-1, 1]):
                    raise ValueError(f"runs {a}..{b} of the {8 * block[2]}-bit block are not sorted, separate "
                                     f"stretches: not the layout this snippet reads")
                np.add.at(edges, np.clip(runs[:, 0], lo, hi) - lo, 1)
                np.add.at(edges, np.clip(runs[:, 1] + 1, lo, hi) - lo, -1)
        return (np.cumsum(edges[:-1], dtype=np.int32) > 0).reshape(j1 - j0, ni)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        want = {a: region.get(a, slice(None)) for a in "zyx"}
        at: dict[int, np.ndarray] = {}           # stored direction -> its indices, in the order asked for
        for a in "zyx":
            d, backwards = self._src[a]
            index = np.atleast_1d(np.arange(self._n[d])[want[a]])
            at[d] = self._n[d] - 1 - index if backwards else index
        i, j, k = at[0], at[1], at[2]
        out = np.zeros((len(k), len(j), len(i)), np.uint8)
        if out.size:
            j0, j1 = int(j.min()), int(j.max()) + 1
            for n, plane in enumerate(k):
                out[n] = self._rows(int(plane), j0, j1)[j - j0][:, i]
        if self._src["y"][0] == 0:               # y runs along direction0: stored [k, j, i] is [z, x, y]
            out = out.transpose(0, 2, 1)
        return out[tuple(0 if isinstance(want[a], int) else slice(None) for a in "zyx")]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"dragonfly-ors-roi-i448 reads one .ORSObject file, got {len(src.urls)} urls")
    frame: str = src.params.get("frame", "box")
    if frame not in FRAMES:
        raise ValueError(f"frame must be one of {FRAMES}, got {frame!r}")
    title: str | None = src.params.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError(f"title must be a string, got {title!r}")
    return _Roi(io.open(src.urls[0]), frame, title)
