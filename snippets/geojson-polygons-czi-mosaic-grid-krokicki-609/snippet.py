"""The Polygon features of one GeoJSON FeatureCollection filled onto the pixel grid of the tiled Zeiss CZI mosaic
they were drawn on, as yx instance ids (a feature's 1-based position in the file).

The urls are the GeoJSON and its CZI. Of the CZI only the file header, the subblock directory and the metadata XML
are read, never a pixel: they give the grid (the bounding box of the full-resolution tiles, as the mosaic reader
czi-jxr-mosaic-halo-xml stitches it), the tiles' origin and the pixel size. The GeoJSON is fetched whole on the
first read and parsed as a stream, feature after feature, so a file of several hundred MB never becomes one text or
one tree of objects; after that a read fills only the features whose boxes meet its region. Coordinates are [x, y]
in pixels of the stitched mosaic, an integer coordinate being a pixel corner; a pixel belongs to a feature when
its centre lies inside the feature's polygon (even-odd over its rings). See README.md."""
import json
import struct
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SEGMENT = 32                    # every ZISRAW segment starts with: 16-byte id, int64 allocated, int64 used
JSON_ENDINGS = (".geojson", ".json")
CHUNK = 8 << 20                 # bytes of the GeoJSON decoded at a time
BATCH = 1 << 22                 # pixels (summed bounding boxes) of the features filled in one numpy pass
OUTSIDE = 1.0                   # pixels a polygon may reach beyond the grid before the pairing is refused


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


def _ramp(first: np.ndarray, count: np.ndarray) -> np.ndarray:
    """first[0], first[0]+1, ... (count[0] values), first[1], ... : every run of integers, concatenated."""
    total = int(count.sum())
    return np.repeat(first - (np.cumsum(count) - count), count) + np.arange(total, dtype=np.int64)


class _Text:
    """A JSON text read from a file CHUNK bytes at a time: `buf` holds what is not yet consumed."""

    def __init__(self, path: Path, name: str):
        self._fh, self.name = open(path, "r", encoding="utf-8-sig", newline=""), name
        self._decoder, self.buf, self.pos, self._done, self._offset = json.JSONDecoder(), "", 0, False, 0

    def close(self) -> None:
        self._fh.close()

    def _more(self) -> bool:
        """Drop what was consumed and append the next chunk; False at the end of the file."""
        if self._done:
            return False
        more = self._fh.read(CHUNK)
        self._done = not more
        self._offset += self.pos
        self.buf, self.pos = self.buf[self.pos:] + more, 0
        return bool(more)

    def peek(self) -> str:
        """The next character that is not white space, '' at the end of the file."""
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in " \t\r\n":
                self.pos += 1
            if self.pos < len(self.buf) or not self._more():
                return self.buf[self.pos:self.pos + 1]

    def take(self, char: str) -> None:
        if self.peek() != char:
            raise ValueError(f"{self.name}: expected {char!r} at character {self._offset + self.pos}, found "
                             f"{self.buf[self.pos:self.pos + 20]!r}: not GeoJSON")
        self.pos += 1

    def value(self) -> object:
        """The JSON value that starts at the next character."""
        self.peek()
        while True:
            try:
                value, end = self._decoder.raw_decode(self.buf, self.pos)
            except json.JSONDecodeError as e:       # cut off by the end of the buffer, or not JSON
                if not self._more():
                    raise ValueError(f"{self.name}: not valid JSON at character {self._offset + e.pos}: "
                                     f"{e.msg}") from None
                continue
            # a number that ends where the buffer ends may go on in the next chunk: it is taken only when more
            # text follows it, or at the end of the file
            if end < len(self.buf) or self._done:
                self.pos = end
                return value
            self._more()


def _features(path: Path, name: str) -> Iterator[dict]:
    """The features of a GeoJSON file, decoded one at a time: the "features" of a top-level FeatureCollection, the
    elements of a top-level list, or a lone Feature."""
    text = _Text(path, name)

    def elements() -> Iterator[dict]:
        text.take("[")
        while text.peek() != "]":
            yield text.value()
            if text.peek() != "]":
                text.take(",")
        text.take("]")

    try:
        if text.peek() == "[":
            yield from elements()
            return
        text.take("{")
        top, found = {}, False
        while text.peek() != "}":
            key = text.value()
            if not isinstance(key, str):
                raise ValueError(f"{name}: an object key that is not a string: not GeoJSON")
            text.take(":")
            if key == "features" and text.peek() == "[":
                found = True
                yield from elements()
            else:
                top[key] = text.value()
            if text.peek() != "}":
                text.take(",")
        if not found:
            if top.get("type") != "Feature":
                raise ValueError(f"{name}: a GeoJSON {top.get('type')!r} object, not a FeatureCollection, a list "
                                 "of features or a Feature")
            yield top
    finally:
        text.close()


def _rings(geometry: object, where: str) -> list[np.ndarray]:
    """Every ring of a Polygon or MultiPolygon as an (n, 2) array of x, y."""
    kind = geometry.get("type") if isinstance(geometry, dict) else None
    if kind == "Polygon":
        polygons = [geometry.get("coordinates")]
    elif kind == "MultiPolygon":
        polygons = geometry.get("coordinates")
    else:
        raise ValueError(f"{where} has a {kind!r} geometry, which encloses no pixels; only Polygon and "
                         "MultiPolygon features are filled")
    rings = []
    for polygon in polygons or []:
        for ring in polygon or []:
            try:
                xy = np.asarray(ring, dtype=np.float64)
            except (TypeError, ValueError):
                xy = np.zeros(0)
            if xy.ndim != 2 or xy.shape[1] < 2 or len(xy) < 3 or not np.isfinite(xy[:, :2]).all():
                raise ValueError(f"{where} has a ring that is not 3 or more finite [x, y] positions")
            rings.append(xy[:, :2])
    return rings


class _Contours:
    """yx uint32: pixel = the 1-based position in the file of the feature whose polygon encloses the pixel's
    centre (the later feature where two overlap), 0 where none does."""

    def __init__(self, io: IO, url: str, shape: tuple[int, int], voxel_size_nm: dict[str, float] | None):
        self._io, self._url, self._loaded = io, url, False
        self.axes, self.shape, self.dtype = "yx", shape, np.dtype("uint32")
        self.voxel_size_nm = voxel_size_nm
        self.access = "chunk"           # after the GeoJSON is read once, a read costs what its region holds

    def _load(self) -> None:
        """Parse the file into the non-horizontal edges of its features, feature after feature."""
        name = self._url.split("?", 1)[0].rsplit("/", 1)[-1]
        ids, starts, boxes, edges, total, kinds = [], [], [], [], 0, Counter()
        for number, feature in enumerate(_features(self._io.fetch(self._url), name), 1):
            where = f"{name}: feature {number}"
            if not isinstance(feature, dict) or feature.get("type") != "Feature":
                raise ValueError(f"{where} is not a GeoJSON Feature")
            geometry = feature.get("geometry")
            kinds[geometry.get("type") if isinstance(geometry, dict) else None] += 1
            rings = _rings(geometry, where)
            if not rings:
                continue                # a polygon without a ring covers nothing; its number stays its own
            a = np.concatenate(rings)
            b = np.concatenate([np.roll(r, -1, axis=0) for r in rings])        # every ring closed onto itself
            slanted = a[:, 1] != b[:, 1]                                       # a horizontal edge crosses no row
            ids.append(number)
            starts.append(total)
            boxes.append((a[:, 1].min(), a[:, 1].max(), a[:, 0].min(), a[:, 0].max()))
            edges.append(np.concatenate([a[slanted], b[slanted]], axis=1))
            total += int(slanted.sum())
        if not ids:
            raise ValueError(f"{name} holds no polygon (its features' geometries: {dict(kinds)}): it states no "
                             "object, so leave it out of the binding")
        self._ids = np.array(ids, dtype=np.int64)
        self._starts = np.array(starts + [total], dtype=np.int64)
        self._boxes = np.array(boxes, dtype=np.float64).reshape(-1, 4)          # y min, y max, x min, x max
        self._edges = np.concatenate(edges)                                     # xa, ya, xb, yb
        lo, hi, (ny, nx) = self._boxes.min(axis=0), self._boxes.max(axis=0), self.shape
        if lo[0] < -OUTSIDE or lo[2] < -OUTSIDE or hi[1] > ny + OUTSIDE or hi[3] > nx + OUTSIDE:
            raise ValueError(f"{name}: its {len(ids)} polygons span x {lo[2]:g}..{hi[3]:g}, y {lo[0]:g}..{hi[1]:g}, "
                             f"outside the {nx} x {ny} pixels (x, y) of the CZI mosaic: not drawn in that mosaic's "
                             "pixel frame, or not on this slide")
        self._loaded = True

    def _fill(self, out: np.ndarray, feats: np.ndarray, y0: int, x0: int) -> None:
        """Fill the features `feats` (ascending) into `out`, whose corner is mosaic pixel (y0, x0)."""
        (ny, nx), count = out.shape, self._starts[feats + 1] - self._starts[feats]
        owner = np.repeat(np.arange(len(feats)), count)
        xa, ya, xb, yb = self._edges[_ramp(self._starts[feats], count)].T
        # an edge crosses the rows whose centre r + 0.5 lies in [min y, max y): each vertex counts once
        first = np.maximum(np.ceil(np.minimum(ya, yb) - 0.5).astype(np.int64), y0)
        rows = np.maximum(np.minimum(np.ceil(np.maximum(ya, yb) - 0.5).astype(np.int64), y0 + ny) - first, 0)
        edge, row = np.repeat(np.arange(len(first)), rows), _ramp(first, rows)
        cross = xa[edge] + (row + 0.5 - ya[edge]) * (xb[edge] - xa[edge]) / (yb[edge] - ya[edge])
        # the first column whose centre is at or right of the crossing, kept within the region
        col = np.clip(np.ceil(cross - 0.5), x0, x0 + nx).astype(np.int64)
        owner = owner[edge]
        order = np.lexsort((col, row, owner))
        a, b = order[0::2], order[1::2]             # per feature and row, crossings pair up into inside spans
        if len(order) % 2 or (row[a] != row[b]).any() or (owner[a] != owner[b]).any():
            raise ValueError("a polygon has an odd number of row crossings")       # closed rings never do
        length = col[b] - col[a]
        a, length = a[length > 0], length[length > 0]
        pixels = _ramp((row[a] - y0) * nx + col[a] - x0, length)
        # spans are in feature order and a repeated index keeps its last value: the later feature wins an overlap
        out.reshape(-1)[pixels] = np.repeat(self._ids[feats][owner[a]], length)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if not self._loaded:
            self._load()
        y0, y1, yi = _span(region.get("y", slice(None)), self.shape[0])
        x0, x1, xi = _span(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if out.size:
            ymin, ymax, xmin, xmax = self._boxes.T
            feats = np.flatnonzero((ymax > y0) & (ymin < y1) & (xmax > x0) & (xmin < x1))
            area = ((np.minimum(ymax[feats], y1) - np.maximum(ymin[feats], y0) + 1)
                    * (np.minimum(xmax[feats], x1) - np.maximum(xmin[feats], x0) + 1))
            cuts = np.flatnonzero(np.diff(np.cumsum(area) // BATCH)) + 1
            for batch in np.split(feats, cuts):
                if len(batch):
                    self._fill(out, batch, y0, x0)
        return np.array(out[yi][..., xi])


def _segment(fh: BinaryIO, pos: int, want: bytes, n: int) -> bytes:
    """The first `n` data bytes of the CZI segment at `pos`, whose id must be `want`."""
    fh.seek(pos)
    head = fh.read(SEGMENT + n)
    sid = head[:16].rstrip(b"\0")
    if sid != want or len(head) < SEGMENT + n:
        raise ValueError(f"CZI: expected segment {want.decode()} at byte {pos}, found {sid!r} "
                         f"({len(head)} of {SEGMENT + n} bytes)")
    return head[SEGMENT:]


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int], tuple[int, int], dict[str, float] | None]:
    """Of a CZI mosaic: the (y, x) shape of the bounding box of its full-resolution tiles, the (y, x) start of
    that box in the file's own pixel coordinates, and the pixel size in nm. No pixel is read."""
    magic = fh.read(4)
    if magic != b"ZISR":
        raise ValueError(f"{url} starts with {magic!r}: not a CZI (ZISRAW)")
    head = _segment(fh, 0, b"ZISRAWFILE", 80)
    major, _ = struct.unpack_from("<ii", head, 0)
    part, directory, metadata = struct.unpack_from("<iqq", head, 48)
    if major != 1 or part != 0 or directory <= 0:
        raise ValueError(f"CZI: file header has major version {major}, file part {part}, directory at "
                         f"{directory}; only a single-part version 1 file with a subblock directory is read")
    (count,) = struct.unpack_from("<i", _segment(fh, directory, b"ZISRAWDIRECTORY", 128), 0)
    fh.seek(directory + SEGMENT - 8)
    (used,) = struct.unpack("<q", fh.read(8))
    fh.seek(directory + SEGMENT + 128)
    buf = fh.read(used - 128)
    tiles, p = [], 0
    for _ in range(count):
        # DirectoryEntryDV: "DV", int32 pixel type, int64 file position, int32 file part, int32 compression,
        # 6 bytes, int32 dimension count, then per dimension char[4] name, int32 start, int32 size, float32,
        # int32 stored size
        if buf[p:p + 2] != b"DV":
            raise ValueError(f"CZI: subblock directory entry has schema {buf[p:p + 2]!r}, only 'DV' is read")
        (n,) = struct.unpack_from("<i", buf, p + 28)
        dims = {}
        for j in range(n):
            dim, start, size, _, stored = struct.unpack_from("<4siifi", buf, p + 32 + 20 * j)
            dims[dim.rstrip(b"\0").decode("ascii")] = (start, size, stored)
        if "X" not in dims or "Y" not in dims:
            raise ValueError("CZI: a subblock has no X or Y dimension")
        # a pyramid copy stores fewer pixels than the extent it covers; the grid is that of the full-resolution tiles
        if all(dims[a][2] == dims[a][1] for a in "XY"):
            tiles.append(dims)
        p += 32 + 20 * n
    if not tiles:
        raise ValueError(f"CZI: no full-resolution subblock among {count}")
    for dim in sorted({k for t in tiles for k in t} - set("XYCM")):
        starts = {t.get(dim, (0,))[0] for t in tiles}
        if len(starts) > 1:
            raise ValueError(f"CZI: the tiles span {len(starts)} positions of dimension {dim}; the grid of one "
                             "scene, one z plane and one time point (dimensions X, Y, C and M only) is read")
    y0, x0 = min(t["Y"][0] for t in tiles), min(t["X"][0] for t in tiles)
    shape = max(t["Y"][0] + t["Y"][1] for t in tiles) - y0, max(t["X"][0] + t["X"][1] for t in tiles) - x0
    voxel = {}
    if metadata > 0:
        # Metadata/Scaling/Items/Distance[@Id=X|Y]/Value, which CZI gives in metres
        (xml_size,) = struct.unpack_from("<i", _segment(fh, metadata, b"ZISRAWMETADATA", 256), 0)
        fh.seek(metadata + SEGMENT + 256)
        root = ElementTree.fromstring(fh.read(xml_size))
        for d in root.findall("./Metadata/Scaling/Items/Distance"):
            axis, value = (d.get("Id") or "").lower(), d.findtext("Value")
            if axis in ("y", "x") and value and float(value) > 0:
                voxel[axis] = float(value) * 1e9
    return shape, (y0, x0), voxel or None


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    jsons = [u for u in urls if u.split("?", 1)[0].split("#", 1)[0].lower().endswith(JSON_ENDINGS)]
    rest = [u for u in urls if u not in jsons]
    if len(jsons) != 1 or len(rest) != 1:
        raise ValueError("urls must be one GeoJSON (.geojson or .json) and the one CZI mosaic it was drawn on, got "
                         f"{len(jsons)} and {len(rest)}: {urls}")
    try:
        fh = io.open(rest[0])
    except NeedsFetch:          # a server without Range: stage the whole file
        fh = open(io.fetch(rest[0]), "rb")
    with fh:
        shape, (y0, x0), voxel_size_nm = _grid(fh, rest[0])
    if (y0, x0) != (0, 0):
        # the frame was checked against pixels only where the corner of the tiles and the file's own origin are
        # the same point (README): where they differ, which of the two the contours count from is not known
        raise ValueError(f"CZI: the tiles start at x {x0}, y {y0}, not at 0, 0; whether the contours count from "
                         "the tiles' corner or from the file's origin is not established for such a file")
    return _Contours(io, jsons[0], shape, voxel_size_nm)
