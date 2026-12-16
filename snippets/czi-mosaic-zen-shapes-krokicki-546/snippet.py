"""A tiled Zeiss CZI (ZISRAW) mosaic at a plain URL, stitched as cyx by placing each full-resolution tile at the
pixel position the file gives it; or, with `stroke_ids`, the closed shapes that ZEN stored in the file's own
metadata XML (Metadata/Layers/Layer/Elements: Bezier, Polygon, MultiPolygon), filled onto that mosaic's pixel
grid as yx ids chosen by each shape's stroke colour.

No CZI library is on the harness allowlist, so the format is parsed here: file header -> subblock directory ->
metadata XML, and for the image the tiles a read touches, each fetched by byte range. See README.md."""
import struct
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SEGMENT = 32                    # every ZISRAW segment starts with: 16-byte id, int64 allocated, int64 used
PIXEL_TYPES = {0: "u1", 1: "<u2", 2: "<f4"}                     # Gray8, Gray16, Gray32Float
PIXEL_NAMES = {0: "Gray8", 1: "Gray16", 2: "Gray32Float", 3: "Bgr24", 4: "Bgr48", 8: "Bgr96Float", 9: "Bgra32",
               10: "Gray64ComplexFloat", 11: "Bgr192ComplexFloat", 12: "Gray32", 13: "Gray64"}
COMPRESSIONS = {0: "uncompressed", 1: "JPEG", 2: "LZW", 4: "JPEG XR", 5: "zstd0", 6: "zstd1"}
TILE_CACHE = 16                 # decoded tiles kept (16 x 2048 x 2048 uint16 = 128 MiB)
OUTLINES = ("Bezier", "Polygon", "MultiPolygon")                # the elements that enclose pixels by a Points list
FILL_CELLS = 1 << 22            # pixels of one shape filled at a time (rows x columns of a band)


def _segment(fh: BinaryIO, pos: int, want: bytes, n: int) -> bytes:
    """The first `n` data bytes of the segment at `pos`, whose id must be `want`."""
    fh.seek(pos)
    head = fh.read(SEGMENT + n)
    sid = head[:16].rstrip(b"\0")
    if sid != want or len(head) < SEGMENT + n:
        raise ValueError(f"CZI: expected segment {want.decode()} at byte {pos}, found {sid!r} "
                         f"({len(head)} of {SEGMENT + n} bytes)")
    return head[SEGMENT:]


def _entry(buf: bytes, p: int) -> tuple[dict, int]:
    """One DirectoryEntryDV at buf[p:]: (entry, its length in bytes)."""
    if buf[p:p + 2] != b"DV":
        raise ValueError(f"CZI: subblock directory entry has schema {buf[p:p + 2]!r}, only 'DV' is read")
    pixel_type, position, part, compression = struct.unpack_from("<iqii", buf, p + 2)
    (count,) = struct.unpack_from("<i", buf, p + 28)
    dims = {}
    for j in range(count):          # DimensionEntryDV1: char[4] name, int32 start, size, float32, int32 stored
        name, start, size, _, stored = struct.unpack_from("<4siifi", buf, p + 32 + 20 * j)
        dims[name.rstrip(b"\0").decode("ascii")] = (start, size, stored)
    return {"pixel_type": pixel_type, "position": position, "part": part, "compression": compression,
            "dims": dims}, 32 + 20 * count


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


class _Czi:
    """The full-resolution tiles of one CZI scene on one canvas: geometry, dtype, scaling and the metadata XML,
    read at open. With `pixels` false only the geometry is wanted, and tiles of any pixel type are accepted."""

    def __init__(self, fh: BinaryIO, ranged: bool, pixels: bool, channels: list | None):
        self._fh = fh
        self.access = "chunk" if ranged else "file"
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
        entries, p = [], 0
        for _ in range(count):
            e, n = _entry(buf, p)
            entries.append(e)
            p += n
        if any("X" not in e["dims"] or "Y" not in e["dims"] for e in entries):
            raise ValueError("CZI: a subblock has no X or Y dimension")
        # a pyramid copy stores fewer pixels than the extent it covers; only full-resolution tiles are read
        full = [e for e in entries if all(e["dims"][a][2] == e["dims"][a][1] for a in "XY")]
        if not full:
            raise ValueError(f"CZI: no full-resolution subblock among {count}")
        for name in sorted({k for e in full for k in e["dims"]} - set("XYCM")):
            starts = {e["dims"].get(name, (0,))[0] for e in full}
            if len(starts) > 1:
                raise ValueError(f"CZI: the tiles span {len(starts)} positions of dimension {name}; this snippet "
                                 "reads one scene, one z plane and one time point (dimensions X, Y, C and M only)")
        self._y0 = min(e["dims"]["Y"][0] for e in full)
        self._x0 = min(e["dims"]["X"][0] for e in full)
        ny = max(e["dims"]["Y"][0] + e["dims"]["Y"][1] for e in full) - self._y0
        nx = max(e["dims"]["X"][0] + e["dims"]["X"][1] for e in full) - self._x0
        self.root = None
        if metadata > 0:
            (xml_size,) = struct.unpack_from("<i", _segment(fh, metadata, b"ZISRAWMETADATA", 256), 0)
            fh.seek(metadata + SEGMENT + 256)
            self.root = ElementTree.fromstring(fh.read(xml_size))
        self.voxel_size_nm = _scaling(self.root)
        indices = sorted({e["dims"].get("C", (0,))[0] for e in full})
        if pixels:
            kinds = {(e["pixel_type"], e["part"]) for e in full}
            if len(kinds) != 1 or full[0]["pixel_type"] not in PIXEL_TYPES or full[0]["part"] != 0:
                raise ValueError("CZI: tiles have pixel type / file part "
                                 f"{sorted((PIXEL_NAMES.get(t, t), q) for t, q in kinds)}; only one of Gray8, "
                                 "Gray16 and Gray32Float for all tiles, in this file, is read")
            bad = sorted({COMPRESSIONS.get(e["compression"], e["compression"]) for e in full
                          if e["compression"] != 0}, key=str)
            if bad:
                raise ValueError(f"CZI: tiles are compressed with {bad}; only uncompressed tiles are read")
            self.dtype = np.dtype(PIXEL_TYPES[full[0]["pixel_type"]])
            if channels is not None:
                indices = _order(self.root, indices, channels)
        # per channel, tiles in ascending M: where two overlap, the higher M index is what is read
        self._tiles = [sorted((e for e in full if e["dims"].get("C", (0,))[0] == c),
                              key=lambda e: e["dims"].get("M", (0,))[0]) for c in indices]
        self.axes, self.shape = "cyx", (len(indices), ny, nx)
        self._cache: dict[int, np.ndarray] = {}

    def __del__(self):          # the harness never closes arrays; the handle goes with the array
        self._fh.close()

    def _tile(self, e: dict) -> np.ndarray:
        """The pixels of one subblock, (Y size, X size)."""
        if e["position"] in self._cache:
            self._cache[e["position"]] = self._cache.pop(e["position"])         # most recently used last
            return self._cache[e["position"]]
        # SubBlock segment: int32 metadata size, int32 attachment size, int64 data size, its own copy of the
        # directory entry, filled to 256 bytes; then metadata, then the pixel data
        sub = _segment(self._fh, e["position"], b"ZISRAWSUBBLOCK", 256)
        meta_size, _, data_size = struct.unpack_from("<iiq", sub, 0)
        own, n = _entry(sub, 16)
        if (own["pixel_type"], own["compression"], own["dims"]) != (e["pixel_type"], e["compression"], e["dims"]):
            raise ValueError("CZI: a subblock's own directory entry differs from the file directory's")
        shape = (e["dims"]["Y"][1], e["dims"]["X"][1])
        if data_size != shape[0] * shape[1] * self.dtype.itemsize:
            raise ValueError(f"CZI: subblock at byte {e['position']} holds {data_size} bytes, not "
                             f"{shape[0]}x{shape[1]} {self.dtype.name} pixels")
        self._fh.seek(e["position"] + SEGMENT + max(256, 16 + n) + meta_size)
        data = self._fh.read(data_size)
        if len(data) != data_size:
            raise ValueError(f"CZI: subblock at byte {e['position']} read back short ({len(data)} of {data_size})")
        tile = np.frombuffer(data, self.dtype).reshape(shape)
        self._cache[e["position"]] = tile
        while len(self._cache) > TILE_CACHE:
            self._cache.pop(next(iter(self._cache)))
        return tile

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nc, ny, nx = self.shape
        c0, c1, ci = _span(region.get("c", slice(None)), nc)
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((c1 - c0, y1 - y0, x1 - x0), self.dtype)     # a pixel no tile covers stays 0
        chans = np.atleast_1d(ci) + c0 if out.size else []
        for c in sorted({int(v) for v in chans}):
            for e in self._tiles[c]:
                ty, tx = e["dims"]["Y"][0] - self._y0, e["dims"]["X"][0] - self._x0
                a0, a1 = max(y0, ty), min(y1, ty + e["dims"]["Y"][1])
                b0, b1 = max(x0, tx), min(x1, tx + e["dims"]["X"][1])
                if a0 < a1 and b0 < b1:
                    out[c - c0, a0 - y0:a1 - y0, b0 - x0:b1 - x0] = self._tile(e)[a0 - ty:a1 - ty, b0 - tx:b1 - tx]
        return np.array(out[ci][..., yi, :][..., xi])


def _scaling(root: ElementTree.Element | None) -> dict[str, float] | None:
    """Metadata/Scaling/Items/Distance[@Id=X|Y]/Value, which CZI gives in metres; None when it is not there."""
    out = {}
    for d in root.findall("./Metadata/Scaling/Items/Distance") if root is not None else []:
        axis, value = (d.get("Id") or "").lower(), d.findtext("Value")
        if axis in ("y", "x") and value:
            metres = float(value)
            if metres > 0:
                out[axis] = metres * 1e9
    return out or None


def _order(root: ElementTree.Element | None, indices: list[int], want: list) -> list[int]:
    """The C indices of the tiles in the order of `want`, a list of channel names: the Fluor or the Name of the
    Channel elements of Metadata/Information/Image/Dimensions/Channels, which are in C order."""
    found = root.findall("./Metadata/Information/Image/Dimensions/Channels/Channel") if root is not None else []
    names = [(c.findtext("Fluor"), c.get("Name")) for c in found]
    offers = ", ".join(f"{i}: Fluor {f!r}, Name {n!r}" for i, (f, n) in enumerate(names)) or "none"
    if len(names) != len(indices) or indices != list(range(len(indices))):
        raise ValueError(f"params.channels: the tiles have C indices {indices} and the XML names {len(names)} "
                         f"channels ({offers}), so names cannot be matched to tiles; leave the param out to read "
                         "the channels in C order")
    if not isinstance(want, list) or not want or len(set(map(str, want))) != len(want):
        raise ValueError(f"params.channels must be a list of different channel names, got {want!r}; "
                         f"the file's channels are {offers}")
    order = []
    for w in want:
        hits = [i for i, (fluor, name) in enumerate(names) if w == fluor] or \
               [i for i, (fluor, name) in enumerate(names) if w == name]
        if len(hits) != 1:
            raise ValueError(f"params.channels: {w!r} names {len(hits)} channels of the file, which are {offers}")
        order.append(hits[0])
    return order


def _points(text: str | None) -> np.ndarray | None:
    """A Geometry/Points string, 'x,y x,y ...', as an (n, 2) array; None for fewer than 3 points (no interior)."""
    p = np.array([[float(v) for v in pair.split(",")] for pair in (text or "").split()], "f8")
    if p.size and (p.ndim != 2 or p.shape[1] != 2 or not np.isfinite(p).all()):
        raise ValueError(f"CZI: a shape's Points are not finite 'x,y' pairs: {(text or '')[:80]!r}")
    return p if len(p) >= 3 else None


def _fill(rings: list[np.ndarray], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """The pixels of rows [y0, y1) and columns [x0, x1) whose centres lie inside the closed outlines `rings` by
    the even-odd rule (a ring inside another is a hole). A pixel is inside when an odd number of edges cross its
    row to the left of its centre (r + 0.5, c + 0.5); an integer coordinate is a pixel corner."""
    h, w = y1 - y0, x1 - x0
    rows, cols = [], []
    for ring in rings:
        xa, ya = ring[:, 0], ring[:, 1]
        xb, yb = np.roll(xa, -1), np.roll(ya, -1)
        # an edge crosses the rows whose centre is in [min y, max y): r from ceil(min - 0.5) to ceil(max - 0.5)
        r0 = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
        r1 = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
        n = r1 - r0
        e = np.repeat(np.arange(len(n)), n)
        r = r0[e] + np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
        x = xa[e] + (xb[e] - xa[e]) * (r + 0.5 - ya[e]) / (yb[e] - ya[e])
        rows.append(r - y0)
        # the crossing switches the pixels from the first whose centre is at or right of it; one left of the
        # box switches all of its row, one right of it none (column w, which is cut off)
        cols.append(np.clip(np.ceil(x - 0.5), x0, x1).astype(np.int64) - x0)
    flat = np.concatenate(rows) * (w + 1) + np.concatenate(cols)
    switches = np.bincount(flat, minlength=h * (w + 1)).reshape(h, w + 1)[:, :w]
    return (np.cumsum(switches, axis=1, dtype=np.uint8) & 1).astype(bool)


class _Shapes:
    """The closed shapes of a CZI's graphics layers on its mosaic's grid: a pixel whose centre a shape encloses
    holds the id the binding gives that shape's stroke colour; 0 where no shape is. Later shapes are drawn over
    earlier ones."""

    def __init__(self, grid: _Czi, stroke_ids: dict, skip: list):
        self.axes, self.shape, self.dtype = "yx", grid.shape[1:], np.dtype("uint16")
        self.voxel_size_nm = grid.voxel_size_nm
        self.access = "chunk"           # a read fills the shapes that meet the region, on the region only
        elements = grid.root.findall("./Metadata/Layers/Layer/Elements/*") if grid.root is not None else []
        kinds: dict[str, int] = {}
        strokes: dict[str, dict[str, int]] = {}
        for el in elements:
            kinds[el.tag] = kinds.get(el.tag, 0) + 1
            if el.tag in OUTLINES:
                per = strokes.setdefault(_stroke(el), {})
                per[el.tag] = per.get(el.tag, 0) + 1
        offers = "; ".join(f"{s!r}: " + ", ".join(f"{n} {k}" for k, n in sorted(per.items()))
                           for s, per in sorted(strokes.items())) or "none"
        if not isinstance(skip, list) or any(not isinstance(k, str) or k in OUTLINES for k in skip):
            raise ValueError(f"params.skip_elements must be a list of element names other than "
                             f"{', '.join(OUTLINES)}, got {skip!r}; the file's elements are {kinds or 'none'}")
        other = {k: n for k, n in sorted(kinds.items()) if k not in OUTLINES and k not in skip}
        if other:
            raise ValueError(f"CZI: the graphics layers hold elements this snippet does not draw: {other} (it "
                             f"fills {', '.join(OUTLINES)}). params.skip_elements: {sorted(other)} leaves them "
                             "out of the label")
        ids = _ids(stroke_ids, offers)
        missing = sorted(s for s in strokes if s not in ids)
        if missing or not strokes:
            raise ValueError(f"params.stroke_ids gives no id for the stroke colours {missing}; the file's closed "
                             f"shapes have the stroke colours {offers}" if strokes else
                             f"CZI: the metadata XML holds no closed shape to fill (elements: {kinds or 'none'})")
        self._shapes: list[tuple[int, tuple[int, int, int, int], list[np.ndarray]]] = []
        for el in elements:
            if el.tag not in OUTLINES:
                continue
            # the outline, then for a MultiPolygon its ChildPolygon rings: holes, by the even-odd rule
            rings = [p for g in [el.find("Geometry"), *(c.find("Geometry") for c in el.findall("ChildPolygon"))]
                     if g is not None and (p := _points(g.findtext("Points"))) is not None]
            if rings:
                every = np.concatenate(rings)
                box = (int(np.floor(every[:, 1].min())), int(np.ceil(every[:, 1].max())),
                       int(np.floor(every[:, 0].min())), int(np.ceil(every[:, 0].max())))
                self._shapes.append((ids[_stroke(el)], box, rings))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for value, (top, bottom, left, right), rings in self._shapes:      # in file order: the later one is kept
            a0, a1, b0, b1 = max(y0, top), min(y1, bottom), max(x0, left), min(x1, right)
            if a0 < a1 and b0 < b1:
                band = max(1, FILL_CELLS // (b1 - b0))
                for a in range(a0, a1, band):
                    rows = slice(a - y0, min(a + band, a1) - y0)
                    out[rows, b0 - x0:b1 - x0][_fill(rings, a, min(a + band, a1), b0, b1)] = value
        return np.array(out[yi][..., xi])


def _stroke(el: ElementTree.Element) -> str:
    """A shape's stroke colour as the file writes it (#AARRGGBB), in upper case; DEFAULT when it has none."""
    return (el.findtext("Attributes/Stroke") or "DEFAULT").strip().upper()


def _ids(stroke_ids: dict, offers: str) -> dict[str, int]:
    """params.stroke_ids as {stroke colour in upper case: id}."""
    good = isinstance(stroke_ids, dict) and all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 65535
        for k, v in stroke_ids.items())
    if not good:
        raise ValueError("params.stroke_ids must map stroke colours to ids from 1 to 65535, e.g. "
                         f"{{'#FFFF6600': 3}}, got {stroke_ids!r}; the file's closed shapes have the stroke "
                         f"colours {offers}")
    return {k.strip().upper(): v for k, v in stroke_ids.items()}


def _open(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(file, read by range?)"""
    try:
        return io.open(url), True
    except NeedsFetch:          # a server without Range: stage the whole file
        return open(io.fetch(url), "rb"), False


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"urls must name exactly one CZI, got {len(urls)}: the shapes of the label form are in "
                         "the annotated CZI itself")
    label = "stroke_ids" in src.params
    for name in ("channels",) if label else ("skip_elements",):
        if name in src.params:
            raise ValueError(f"params.{name} is for the {'image' if label else 'label'} form, which is the one "
                             f"{'without' if label else 'with'} params.stroke_ids")
    fh, ranged = _open(io, urls[0])
    magic = fh.read(4)
    if magic != b"ZISR":
        raise ValueError(f"{urls[0]} starts with {magic!r}: not a CZI (ZISRAW)")
    czi = _Czi(fh, ranged, not label, src.params.get("channels"))
    return _Shapes(czi, src.params["stroke_ids"], src.params.get("skip_elements", [])) if label else czi
