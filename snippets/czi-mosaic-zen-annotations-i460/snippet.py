"""One tiled Zeiss CZI (ZISRAW) mosaic at a plain URL, stitched as cyx by placing each full-resolution tile at the
pixel position the file gives it; or, with `params.classes`, the outlines that ZEN keeps in the same file's
metadata XML (the graphics layers: Bezier and MultiPolygon elements) filled onto that mosaic's grid as yx uint8
class ids chosen by stroke colour.

No CZI library is on the harness allowlist, so the container is parsed here: file header -> subblock directory ->
metadata XML, and for the raw form the tiles a read touches, each by one byte range. See README.md."""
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
TILE_CACHE = 16                 # decoded tiles kept (16 x 1024 x 1024 uint16 = 32 MiB)
# the graphics elements that are filled. Each has one closed outline (Geometry/Points); a MultiPolygon also has
# its holes, one ChildPolygon each with its own Geometry/Points
OUTLINES = ("Bezier", "MultiPolygon")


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
    """The full-resolution tiles of one CZI on one canvas: geometry, dtype, channels and the metadata XML, all
    read at open; tiles are read by `read`."""

    def __init__(self, fh: BinaryIO, ranged: bool):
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
            starts = sorted({e["dims"].get(name, (0,))[0] for e in full})
            if len(starts) > 1:
                raise ValueError(f"CZI: the tiles span {len(starts)} positions of dimension {name} "
                                 f"({starts[0]} to {starts[-1]}); this snippet reads one scene, one z plane and one "
                                 "time point (dimensions X, Y, C and M only)")
        kinds = {(e["pixel_type"], e["part"]) for e in full}
        if len(kinds) != 1 or full[0]["pixel_type"] not in PIXEL_TYPES or full[0]["part"] != 0:
            raise ValueError("CZI: tiles have pixel type / file part "
                             f"{sorted((PIXEL_NAMES.get(t, t), q) for t, q in kinds)}; only one of Gray8, Gray16 "
                             "and Gray32Float for all tiles, in this file, is read")
        self.compressions = sorted({COMPRESSIONS.get(e["compression"], e["compression"]) for e in full}, key=str)
        self.dtype = np.dtype(PIXEL_TYPES[full[0]["pixel_type"]])
        self._y0 = min(e["dims"]["Y"][0] for e in full)
        self._x0 = min(e["dims"]["X"][0] for e in full)
        ny = max(e["dims"]["Y"][0] + e["dims"]["Y"][1] for e in full) - self._y0
        nx = max(e["dims"]["X"][0] + e["dims"]["X"][1] for e in full) - self._x0
        self.c_index = sorted({e["dims"].get("C", (0,))[0] for e in full})         # the C positions the tiles have
        # per channel, tiles in ascending M: where two overlap, the higher M index is what is read
        self._tiles = [sorted((e for e in full if e["dims"].get("C", (0,))[0] == c),
                              key=lambda e: e["dims"].get("M", (0,))[0]) for c in self.c_index]
        self.axes, self.shape = "cyx", (len(self.c_index), ny, nx)
        self._cache: dict[int, np.ndarray] = {}
        self.xml = _xml(fh, metadata) if metadata > 0 else None
        self.voxel_size_nm = _scaling(self.xml)

    def __del__(self):          # the harness never closes arrays; the handle goes with the array
        self._fh.close()

    def select(self, names: list[str]) -> None:
        """Keep the channels named `names`, in that order. A name is a channel's Fluor or its Name in the XML."""
        offered = _channels(self.xml)
        if len(offered) != len(self.c_index):
            raise ValueError(f"CZI: the metadata XML lists {len(offered)} channels and the tiles have "
                             f"{len(self.c_index)}; channels cannot be chosen by name in this file")
        listing = "; ".join(f"c={i}: Name {n!r}, Fluor {f!r}" for i, (n, f) in enumerate(offered))
        picked = []
        for want in names:
            hits = [i for i, pair in enumerate(offered) if want in pair]
            if len(hits) != 1:
                raise ValueError(f"params.channels: {want!r} names {len(hits)} channels of this file. It offers "
                                 f"{listing}")
            picked.append(hits[0])
        if len(set(picked)) != len(picked):
            raise ValueError(f"params.channels {names} names a channel twice. The file offers {listing}")
        self._tiles = [self._tiles[i] for i in picked]
        self.shape = (len(picked), *self.shape[1:])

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


def _xml(fh: BinaryIO, pos: int) -> ElementTree.Element:
    """The metadata XML of the ZISRAWMETADATA segment at `pos`."""
    (xml_size,) = struct.unpack_from("<i", _segment(fh, pos, b"ZISRAWMETADATA", 256), 0)
    fh.seek(pos + SEGMENT + 256)
    return ElementTree.fromstring(fh.read(xml_size))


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


def _channels(root: ElementTree.Element | None) -> list[tuple[str | None, str | None]]:
    """(Name, Fluor) of each channel, in the order of the XML's channel list, which is the order of C."""
    found = root.findall("./Metadata/Information/Image/Dimensions/Channels/Channel") if root is not None else []
    return [(ch.get("Name"), ch.findtext("Fluor")) for ch in found]


def _inside(ring: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """The pixels of rows [y0, y1) and columns [x0, x1) whose centres lie inside the closed outline `ring`, an
    (n, 2) array of x, y, by the even-odd rule. Pixel (row, column) covers [column, column + 1) x [row, row + 1)."""
    xa, ya, xb, yb = ring[:, 0], ring[:, 1], np.roll(ring[:, 0], -1), np.roll(ring[:, 1], -1)
    up = ya > yb                                    # every edge from its lower y (a) to its higher y (b)
    xa, xb, ya, yb = np.where(up, xb, xa), np.where(up, xa, xb), np.where(up, yb, ya), np.where(up, ya, yb)
    # an edge crosses the centre line of row r when ya <= r + 0.5 < yb; only rows of the region are visited
    r0 = np.maximum(np.ceil(ya - 0.5).astype(np.int64), y0)
    n = np.maximum(np.minimum(np.ceil(yb - 0.5).astype(np.int64), y1) - r0, 0)
    edge = np.repeat(np.arange(len(n)), n)
    rows = r0[edge] + np.arange(len(edge)) - np.repeat(np.cumsum(n) - n, n)
    cross = xa[edge] + (xb[edge] - xa[edge]) * (rows + 0.5 - ya[edge]) / (yb[edge] - ya[edge])
    # a crossing at x flips every pixel of its row from the first centre at or right of x onwards
    cols = np.clip(np.ceil(cross - 0.5).astype(np.int64) - x0, 0, x1 - x0)
    flips = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)
    np.bitwise_xor.at(flips, (rows - y0, cols), 1)
    return np.bitwise_xor.accumulate(flips, axis=1)[:, :-1].astype(bool)


def _colour(text: str | None) -> str:
    return (text or "").strip().upper()


def _ring(points: ElementTree.Element | None) -> np.ndarray | None:
    """A Geometry/Points element, 'x,y x,y ...', as an (n, 2) array; None when it is not such a list."""
    try:
        xy = np.array([[float(v) for v in pair.split(",")] for pair in (points.text or "").split()], np.float64)
    except (AttributeError, ValueError):
        return None
    return xy if xy.ndim == 2 and xy.shape[1] == 2 and np.isfinite(xy).all() else None


def _outlines(root: ElementTree.Element | None, classes: dict) -> list[tuple[int, list[np.ndarray]]]:
    """(class id, rings) of every outline in the XML's graphics layers, in document order. The first ring is
    the outline; the others are the holes of a MultiPolygon."""
    ids = {}
    for colour, cid in classes.items():
        if not isinstance(colour, str) or isinstance(cid, bool) or not isinstance(cid, int) or not 1 <= cid <= 255:
            raise ValueError(f"params.classes maps a stroke colour (a string as the file writes it, '#AARRGGBB') "
                             f"to a class id from 1 to 255; got {colour!r}: {cid!r}")
        ids[_colour(colour)] = cid
    layers = root.findall("./Metadata/Layers/Layer") if root is not None else []
    found = [(layer.get("Name"), el) for layer in layers for el in layer.findall("./Elements/*")]
    counts: dict[tuple, int] = {}
    for name, el in found:
        key = (name, el.tag, _colour(el.findtext("./Attributes/Stroke")))
        counts[key] = counts.get(key, 0) + 1
    offers = "; ".join(f"{n} {tag} with stroke {colour or 'none'} in layer {name!r}"
                       for (name, tag, colour), n in sorted(counts.items(), key=str)) or "no graphics element"
    if not found:
        raise ValueError("CZI: the metadata XML holds no graphics element (Metadata/Layers/Layer/Elements), so "
                         "this file has no annotation to fill")
    other = sorted({tag for _, tag, _ in counts} - set(OUTLINES))
    if other:
        raise ValueError(f"CZI: graphics elements {other} are not read, only the closed outlines {list(OUTLINES)} "
                         f"are. The file holds: {offers}")
    missing = sorted({colour for _, _, colour in counts} - set(ids))
    if missing:
        raise ValueError(f"params.classes gives no class id for stroke colour(s) {missing}. The file holds: "
                         f"{offers}")
    out = []
    for name, el in found:
        outline = _ring(el.find("./Geometry/Points"))
        if outline is None or len(outline) < 3:
            raise ValueError(f"CZI: a {el.tag} (Id {el.get('Id')}) of layer {name!r} has no Geometry/Points list "
                             "of at least 3 'x,y' pairs")
        holes = [_ring(hole.find("./Geometry/Points")) for hole in el.iter("ChildPolygon")]
        if any(h is None for h in holes):
            raise ValueError(f"CZI: a ChildPolygon of the {el.tag} with Id {el.get('Id')} in layer {name!r} has "
                             "no Geometry/Points list of 'x,y' pairs")
        # a hole of fewer than 3 points encloses nothing (the files have such leftovers)
        out.append((ids[_colour(el.findtext("./Attributes/Stroke"))], [outline] + [h for h in holes if len(h) >= 3]))
    return out


class _Shapes:
    """The outlines of a CZI's graphics layers on its mosaic's grid: a pixel holds the class id of the last
    outline, in document order, that encloses its centre; 0 where none does."""

    def __init__(self, grid: _Czi, classes: dict):
        # each ring with the rows and columns its bounding box touches: (ring, top, bottom, left, right)
        self._shapes = [(cid, [(r, int(np.floor(r[:, 1].min())), int(np.ceil(r[:, 1].max())),
                                int(np.floor(r[:, 0].min())), int(np.ceil(r[:, 0].max()))) for r in rings])
                        for cid, rings in _outlines(grid.xml, classes)]
        self.axes, self.shape, self.dtype = "yx", grid.shape[1:], np.dtype("uint8")
        self.voxel_size_nm = grid.voxel_size_nm
        self.access = "chunk"           # the XML is held from open; a read fills the rows and columns it is asked

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for cid, ((outline, top, bottom, left, right), *holes) in self._shapes:     # document order: the later
            a0, a1, b0, b1 = max(y0, top), min(y1, bottom), max(x0, left), min(x1, right)   # outline is kept
            if a0 < a1 and b0 < b1:
                mask = _inside(outline, a0, a1, b0, b1)
                for hole, top, bottom, left, right in holes:        # a hole takes its pixels out of the outline
                    h0, h1, g0, g1 = max(a0, top), min(a1, bottom), max(b0, left), min(b1, right)
                    if h0 < h1 and g0 < g1:
                        mask[h0 - a0:h1 - a0, g0 - b0:g1 - b0] &= ~_inside(hole, h0, h1, g0, g1)
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][mask] = cid
        return np.array(out[yi][..., xi])


def _open(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(file, read by range?)"""
    try:
        return io.open(url), True
    except NeedsFetch:          # a server without Range: stage the whole file
        return open(io.fetch(url), "rb"), False


def open_array(src: Source, io: IO) -> Array:
    classes, channels = src.params.get("classes"), src.params.get("channels")
    if classes is not None and (not isinstance(classes, dict) or not classes):
        raise ValueError(f"params.classes must map stroke colours to class ids, got {classes!r}")
    if channels is not None and (not isinstance(channels, list) or not channels
                                 or not all(isinstance(c, str) for c in channels)):
        raise ValueError(f"params.channels must be a list of channel names, got {channels!r}")
    if classes is not None and channels is not None:
        raise ValueError("params.channels orders the channels of the raw form and params.classes makes the label "
                         "form, which has no channels; give one of them")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"urls must name exactly one CZI, got {len(urls)}")
    fh, ranged = _open(io, urls[0])
    magic = fh.read(4)
    if magic != b"ZISR":
        raise ValueError(f"{urls[0]} starts with {magic!r}: not a CZI (ZISRAW)")
    czi = _Czi(fh, ranged)
    if classes is not None:
        return _Shapes(czi, classes)        # only the header, the directory and the XML are read
    if czi.compressions != ["uncompressed"]:
        raise ValueError(f"CZI: tiles are stored as {czi.compressions}; only uncompressed tiles are read")
    if channels is not None:
        czi.select(channels)
    return czi
