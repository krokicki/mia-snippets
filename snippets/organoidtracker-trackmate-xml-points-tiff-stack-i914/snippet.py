"""A label only: the spots of one time point of a TrackMate XML that OrganoidTracker exported (`<TrackMate>` holding
`<Model spatialunits="pixel">` with `<AllSpots>`, one `<SpotsInFrame frame="n">` per time point, and
`<Settings><ImageData .../>`), marked on the grid of that time point's TIFF stack as `zyx` instance ids.

`urls` are three files, in any order, told apart by their first bytes:

    the TrackMate XML of one position           <pos>.xml
    the OrganoidTracker file of that position   <pos>.aut   (JSON: positions, image_resolution, image_offsets)
    the TIFF stack of one time point            <pos>t<NNN>c<C>.tif   (one page per z plane)

The time point is the stack's: the spots painted are those of `<SpotsInFrame frame="NNN">`. A spot marks one voxel:

    column  x = POSITION_X - the time point's image offset x
    row     y = POSITION_Y - offset y
    plane   z = POSITION_Z - offset z, the 0-based page of the stack

each rounded to the nearest whole number (a voxel's centre is at its index). The image offsets are the reason the
`.aut` is read: OrganoidTracker keeps a stack's shift against the positions per time point (`image_offsets`), and
its TrackMate export writes the positions without it. The voxel holds the spot's ID + 1 (the IDs count from 0, the
background); TRACK_ID is not painted (OrganoidTracker writes every edge of a position into one track). With
`radius` and `radius_z` a spot marks a disc or an ellipsoid around its voxel. Of the stack only the header is used;
`read` paints the region it is asked for and keeps nothing.
"""
import json
import math
import re
import xml.etree.ElementTree as ElementTree
from typing import Any

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}   # tifffile letter -> zyx, as tiff-zip-member-background-i679
STACK = re.compile(r"(?P<pos>.+)t(?P<t>[0-9]+)c(?P<c>[0-9]+)\.tiff?", re.IGNORECASE)    # nd478xy09t001c1.tif
NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
WHOLE = re.compile(r"[0-9]+")
POSITION = ("POSITION_X", "POSITION_Y", "POSITION_Z")
RADIUS_MAX = 512
SHOWN = 20                              # entries listed in an error at most
BLOCK = 1 << 20
READS = ("this snippet reads a TrackMate XML exported by OrganoidTracker (<TrackMate> holding <Model "
         "spatialunits=\"pixel\"> with <AllSpots>, one <SpotsInFrame frame=\"n\"> of <Spot ID FRAME POSITION_X "
         "POSITION_Y POSITION_Z .../> per time point, and <Settings><ImageData width height nslices .../>), the "
         "OrganoidTracker .aut of the same position and the TIFF stack of one time point (<pos>t<NNN>c<C>.tif)")
Index = int | slice
Spot = tuple[int, float, float, float]          # ID, POSITION_X, POSITION_Y, POSITION_Z


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _open(io: IO, url: str) -> Any:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _number(text: str | None) -> float | None:
    return float(text) if text is not None and NUMBER.fullmatch(text.strip()) else None


def _runs(numbers: list[int]) -> str:
    """Sorted whole numbers as runs: 1-193, 195."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs[:SHOWN])
    return shown + (", ..." if len(runs) > SHOWN else "") or "none"


class _Document:
    """What one TrackMate XML says, gathered as the parser passes: the spots of one frame, the number of spots of
    every frame, the highest spot ID, the Model's units and the ImageData element. Nothing else is kept."""

    def __init__(self, url: str, frame: int) -> None:
        self.url, self.frame = url, frame
        self.path: list[str] = []
        self.children: dict[str, int] = {}          # the root's elements, for the error of another document
        self.model: dict[str, str] | None = None
        self.image: dict[str, str] | None = None
        self.counts: dict[int, int] = {}            # frame -> its spots
        self.spots: list[Spot] = []                 # of self.frame, in document order
        self.max_id = -1
        self._frame: int | None = None

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        # called where the declaration starts, before any entity it declares is read
        raise ValueError(f"{self.url}: the document declares a DOCTYPE, which a TrackMate file does not; it is not "
                         "parsed")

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
        elif self.path == ["TrackMate", "Model", "AllSpots", "SpotsInFrame"]:
            text = attrib.get("frame", "")
            if not WHOLE.fullmatch(text) or int(text) in self.counts:
                raise ValueError(f"{self.url}: a <SpotsInFrame> has frame {text[:40]!r}, which is not a whole number "
                                 f"or is the frame of an earlier <SpotsInFrame>; {READS}")
            self._frame = int(text)
            self.counts[self._frame] = 0
        elif self.path == ["TrackMate", "Model", "AllSpots", "SpotsInFrame", "Spot"] and self._frame is not None:
            self.counts[self._frame] += 1
            ident = attrib.get("ID", "")
            if not WHOLE.fullmatch(ident):
                raise ValueError(f"{self.url}: a <Spot> of frame {self._frame} has ID {ident[:40]!r}; a spot's ID is "
                                 "a whole number from 0, which this snippet paints as ID + 1")
            self.max_id = max(self.max_id, int(ident))
            if self._frame != self.frame:
                return
            xyz = [v for v in (_number(attrib.get(key)) for key in POSITION) if v is not None]
            if attrib.get("FRAME", "").strip() != str(self.frame) or len(xyz) != 3:
                raise ValueError(f"{self.url}: <Spot ID=\"{ident}\"> in <SpotsInFrame frame=\"{self.frame}\"> has "
                                 f"FRAME {attrib.get('FRAME')!r} and POSITION_X, _Y, _Z "
                                 f"{[str(attrib.get(key))[:40] for key in POSITION]}; a spot has its frame's number "
                                 "and three plain numbers")
            self.spots.append((int(ident), xyz[0], xyz[1], xyz[2]))

    def end(self, tag: str) -> None:
        if self.path == ["TrackMate", "Model", "AllSpots", "SpotsInFrame"]:
            self._frame = None
        self.path.pop()

    def data(self, text: str) -> None:
        pass

    def close(self) -> None:
        pass


def _document(io: IO, url: str, frame: int) -> _Document:
    """The TrackMate XML, parsed as a stream; its Model and ImageData checked to be what this snippet reads."""
    doc = _Document(url, frame)
    parser = ElementTree.XMLParser(target=doc)
    try:
        with _open(io, url) as fh:
            for block in iter(lambda: fh.read(BLOCK), b""):
                parser.feed(block)
        parser.close()
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}); {READS}") from None
    found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(doc.children.items())[:SHOWN]) or "no elements"
    if doc.model is None or doc.image is None or not doc.counts:
        raise ValueError(f"{url}: the root <TrackMate> holds {found}, with"
                         f"{'' if doc.image else 'out'} a <Settings><ImageData> and {len(doc.counts)} "
                         f"<SpotsInFrame> in <Model><AllSpots>; {READS}")
    units = doc.model.get("spatialunits")
    if units != "pixel":
        raise ValueError(f"{url}: <Model spatialunits={units!r}>. This snippet reads documents whose spatialunits "
                         "is \"pixel\", as OrganoidTracker exports them: POSITION_X, _Y and _Z then count pixels and "
                         "planes of the stack. With another unit (TrackMate's own files are in calibrated units, "
                         f"with frames from 0) the positions are not pixels; <ImageData> says {doc.image}. No such "
                         "file was seen, so it is not guessed")
    return doc


def _grid(io: IO, url: str) -> tuple[int, int, int]:
    """(planes, rows, columns) of a TIFF stack, from its header: tifffile's first series without its axes of
    length 1, which must be a z axis (Z, or the I and Q of pages that say nothing more), Y and X."""
    with _open(io, url) as fh, tifffile.TiffFile(fh) as tif:
        series = tif.series[0]
        kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        if "".join(AXIS.get(a, "?") for a, _ in kept) != "zyx":
            raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.pages)} pages; "
                             "the stack must be planes of one grey channel, one page per z plane (zyx, as "
                             "tiff-zip-member-background-i679 reads it for the raw): the spots are 3D")
        return kept[0][1], kept[1][1], kept[2][1]


def _tracker(io: IO, url: str) -> dict[str, Any]:
    """The OrganoidTracker file: a JSON object with positions, image_resolution and image_offsets."""
    try:
        with _open(io, url) as fh:
            aut = json.load(fh)
    except ValueError as e:
        raise ValueError(f"{url}: does not parse as JSON ({str(e)[:120]}); {READS}") from None
    keys = sorted(aut)[:SHOWN] if isinstance(aut, dict) else type(aut).__name__
    if (not isinstance(aut, dict) or not isinstance(aut.get("positions"), dict)
            or not isinstance(aut.get("image_resolution"), dict) or not isinstance(aut.get("image_offsets"), list)):
        raise ValueError(f"{url}: an OrganoidTracker .aut is a JSON object with \"positions\" (an object of lists "
                         "by time point), \"image_resolution\" (x_um, y_um, z_um) and \"image_offsets\" (a list, "
                         f"empty when no stack is shifted); this file holds {keys}; {READS}")
    return aut


def _offset(aut: dict[str, Any], url: str, frame: int) -> tuple[float, float, float]:
    """The image offset (x, y, z) of a time point: what OrganoidTracker subtracts from a position to get the pixel
    of that time point's stack. A time point the list does not name has none."""
    found: list[tuple[float, float, float]] = []
    for entry in aut["image_offsets"]:
        ok = isinstance(entry, dict) and all(isinstance(entry.get(k), (int, float)) and not isinstance(entry[k], bool)
                                             and math.isfinite(entry[k]) for k in ("x", "y", "z", "_time_point_number"))
        if not ok:
            raise ValueError(f"{url}: an entry of image_offsets is {str(entry)[:120]!r}; an entry has the numbers "
                             "x, y, z and _time_point_number")
        if entry["_time_point_number"] == frame:
            found.append((float(entry["x"]), float(entry["y"]), float(entry["z"])))
    if len(set(found)) > 1:
        raise ValueError(f"{url}: image_offsets names time point {frame} {len(found)} times, with different offsets "
                         f"{sorted(set(found))[:SHOWN]}")
    return found[0] if found else (0.0, 0.0, 0.0)


def _same_spots(doc: _Document, aut: dict[str, Any], url: str) -> None:
    """The .aut is of the document's position: at the time point it holds the positions the document's frame
    holds, number for number (the export writes them as they are)."""
    rows = aut["positions"].get(str(doc.frame), [])
    try:
        theirs = sorted((float(x), float(y), float(z)) for x, y, z in rows)
    except (TypeError, ValueError):
        raise ValueError(f"{url}: positions[\"{doc.frame}\"] is not a list of [x, y, z] numbers") from None
    ours = sorted((x, y, z) for _, x, y, z in doc.spots)
    if ours != theirs:
        raise ValueError(f"{_name(doc.url)} holds {len(ours)} spots in frame {doc.frame} and {_name(url)} "
                         f"{len(theirs)} positions at time point {doc.frame}, "
                         f"{len(set(ours) & set(theirs))} of them the same: the two are not exports of one "
                         "tracking. Bind the .aut the TrackMate XML was exported from (the same position, the same "
                         "version); the image offsets are taken from it")


def _voxel_size(doc: _Document, aut: dict[str, Any], url: str) -> dict[str, float]:
    """nm per axis from the .aut's image_resolution (which names its unit, um), checked against the ImageData of
    the document, whose pixelwidth, pixelheight and voxeldepth have none."""
    resolution, image = aut["image_resolution"], doc.image or {}
    size: dict[str, float] = {}
    for axis, key, attr in (("z", "z_um", "voxeldepth"), ("y", "y_um", "pixelheight"), ("x", "x_um", "pixelwidth")):
        um, stated = resolution.get(key), _number(image.get(attr))
        if isinstance(um, bool) or not isinstance(um, (int, float)) or not math.isfinite(um) or um <= 0:
            raise ValueError(f"{url}: image_resolution is {str(resolution)[:200]}; it has no positive {key}")
        if stated is None or not math.isclose(stated, um, rel_tol=1e-6):
            raise ValueError(f"{_name(doc.url)}: <ImageData {attr}={image.get(attr)!r}> and {_name(url)}: "
                             f"image_resolution {key} {um!r} are not the same size: the two files are not of one "
                             "position. Bind the .aut the TrackMate XML was exported from")
        size[axis] = float(um) * 1000.0
    return size


class _Points:
    """zyx instance ids: each spot's id at its voxel, or in a disc or ellipsoid around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the files are read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], ids: np.ndarray, z: np.ndarray, y: np.ndarray, x: np.ndarray,
                 radius: int, radius_z: int, dtype: np.dtype, voxel_size_nm: dict[str, float]) -> None:
        self.shape: tuple[int, ...] = shape
        order = np.argsort(ids, kind="stable")              # ascending ids: of two equally near, the lower is kept
        self._ids, self._z, self._y, self._x = ids[order], z[order], y[order], x[order]
        self._r, self._s = radius, radius_z
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self.n_points = len(ids)

    def _paint(self, out: np.ndarray, z0: int, y0: int, x0: int) -> None:
        """Paint the box `out` (zeros), which stands at plane z0, row y0 and column x0. A spot's mark is the voxels
        with (dy^2 + dx^2) / r^2 + dz^2 / s^2 <= 1 around its voxel (r = 0: only its row and column; s = 0: only
        its plane). A voxel in reach of several spots takes the nearest by that measure and the lower id of two
        equally near: each voxel is decided alone, so a region reads as the same voxels of the whole array."""
        r, s = self._r, self._s
        z1, y1, x1 = z0 + out.shape[0], y0 + out.shape[1], x0 + out.shape[2]
        near = np.flatnonzero((self._z >= z0 - s) & (self._z < z1 + s) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size:
            return
        if r == 0 and s == 0:
            for i in near[::-1].tolist():                   # descending ids: the lowest is written last
                out[self._z[i] - z0, self._y[i] - y0, self._x[i] - x0] = self._ids[i]
            return
        wy, wz = max(s, 1) ** 2, max(r, 1) ** 2             # d = (dy^2 + dx^2) * wy + dz^2 * wz <= wy * wz
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)
        for i in near.tolist():
            zc, yc, xc = int(self._z[i]), int(self._y[i]), int(self._x[i])
            za, zb = max(zc - s, z0), min(zc + s + 1, z1)
            ya, yb = max(yc - r, y0), min(yc + r + 1, y1)
            xa, xb = max(xc - r, x0), min(xc + r + 1, x1)
            if za >= zb or ya >= yb or xa >= xb:
                continue
            zz, yy, xx = np.ogrid[za - zc:zb - zc, ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * yy + xx * xx) * wy + zz * zz * wz
            box = (slice(za - z0, zb - z0), slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))
            take = (d <= wy * wz) & (d < best[box])
            best[box][take] = d[take]
            out[box][take] = self._ids[i]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        if not (len(planes) and len(rows) and len(cols)):
            return np.zeros(shape, self.dtype)
        lows = [min(p[0], p[-1]) for p in (planes, rows, cols)]
        highs = [max(p[0], p[-1]) + 1 for p in (planes, rows, cols)]
        box = np.zeros(tuple(b - a for a, b in zip(lows, highs)), self.dtype)   # the region's box, then its picks
        self._paint(box, lows[0], lows[1], lows[2])
        if all(p.step == 1 for p in (planes, rows, cols)):
            return box.reshape(shape)
        picked = box[np.ix_(np.asarray(planes) - lows[0], np.asarray(rows) - lows[1], np.asarray(cols) - lows[2])]
        return picked.reshape(shape)


def _radius(params: dict, key: str) -> int:
    value = params.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= RADIUS_MAX:
        raise ValueError(f"params.{key} must be a whole number from 0 to {RADIUS_MAX}, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    radius, radius_z = _radius(src.params, "radius"), _radius(src.params, "radius_z")
    kinds: dict[str, list[str]] = {"stack": [], "document": [], "tracker": [], "other": []}
    starts: list[str] = []
    for url in src.urls:
        for file in io.expand(url):             # a glob url as its files; any other url as itself
            with _open(io, file) as fh:
                head = fh.read(64)
            text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
            kind = ("stack" if head[:4] in TIFF else "document" if text[:1] == b"<" else
                    "tracker" if text[:1] == b"{" else "other")
            kinds[kind].append(file)
            starts.append(f"{file} starts {head[:16]!r}")
    if [len(kinds[k]) for k in ("stack", "document", "tracker", "other")] != [1, 1, 1, 0]:
        raise ValueError(f"the urls are {len(kinds['stack'])} TIFF file(s), {len(kinds['document'])} XML file(s), "
                         f"{len(kinds['tracker'])} JSON file(s) and {len(kinds['other'])} other(s); {READS}: bind "
                         "exactly the three, one label per time point. The .aut is at 'Tracking Data/"
                         "OrganoidTracker format/<pos>.aut' where the XML is at 'Tracking Data/TrackMate format/"
                         "<pos>.xml'. " + "; ".join(starts[:SHOWN]))
    stack, table, tracker = kinds["stack"][0], kinds["document"][0], kinds["tracker"][0]

    named = STACK.fullmatch(_name(stack))
    if named is None:
        raise ValueError(f"the stack {_name(stack)} is not named <pos>t<NNN>c<C>.tif: the time point whose spots "
                         "are marked is the NNN of the stack's name (frame n of the document is the stack tNNN = "
                         "n), so a stack named otherwise is not read")
    position, frame = named.group("pos"), int(named.group("t"))
    for file in (table, tracker):
        if _name(file).rsplit(".", 1)[0] != position:
            raise ValueError(f"{_name(file)} and the stack {_name(stack)} are not of one position: a position's "
                             f"files are named after it, so this stack goes with {position}.xml and "
                             f"{position}.aut. Spots of another position would be marked on the wrong image")

    doc = _document(io, table, frame)
    with_spots = [f for f, n in doc.counts.items() if n]
    if frame not in doc.counts:
        raise ValueError(f"{_name(table)} has no <SpotsInFrame frame=\"{frame}\">, the time point of "
                         f"{_name(stack)}: its frames are {_runs(list(doc.counts))}, with spots in "
                         f"{_runs(with_spots)}. Bind a stack of one of those time points")
    if not doc.spots:
        raise ValueError(f"{_name(table)}: frame {frame}, the time point of {_name(stack)}, holds no spot: nothing "
                         f"was tracked there. The frames with spots are {_runs(with_spots)}; bind a stack of one "
                         "of those time points")
    ids = np.array([s[0] for s in doc.spots], np.int64)
    if len(set(ids.tolist())) != len(ids):
        raise ValueError(f"{_name(table)}: frame {frame} holds {len(ids)} spots with {len(set(ids.tolist()))} "
                         "different IDs; an ID names one spot")

    aut = _tracker(io, tracker)
    _same_spots(doc, aut, tracker)
    voxel_size = _voxel_size(doc, aut, tracker)
    ox, oy, oz = _offset(aut, tracker, frame)

    nz, ny, nx = _grid(io, stack)
    image = doc.image or {}
    stated = [image.get(key) for key in ("nslices", "height", "width")]
    if stated != [str(nz), str(ny), str(nx)]:
        raise ValueError(f"{_name(table)}: <ImageData nslices, height, width> is {stated} and the stack "
                         f"{_name(stack)} has {nz} planes of {ny} rows and {nx} columns: the document is not of "
                         "this stack's grid")
    x = np.array([math.floor(s[1] - ox + 0.5) for s in doc.spots], np.int64)
    y = np.array([math.floor(s[2] - oy + 0.5) for s in doc.spots], np.int64)
    z = np.array([math.floor(s[3] - oz + 0.5) for s in doc.spots], np.int64)
    outside = np.flatnonzero(~((z >= 0) & (z < nz) & (y >= 0) & (y < ny) & (x >= 0) & (x < nx)))
    if outside.size:
        ident, px, py, pz = doc.spots[int(outside[0])]
        raise ValueError(f"{outside.size} of the {len(ids)} spots of frame {frame} in {_name(table)} lie outside "
                         f"the stack's {nz} planes of {ny} rows and {nx} columns ({_name(stack)}), the first <Spot "
                         f"ID=\"{ident}\"> at POSITION_X {px:g}, POSITION_Y {py:g}, POSITION_Z {pz:g}, with the "
                         f"image offset x {ox:g}, y {oy:g}, z {oz:g} that {_name(tracker)} gives this time point "
                         "subtracted. POSITION_X less the offset is a column from 0 to "
                         f"{nx - 1}, _Y a row from 0 to {ny - 1} and _Z a plane from 0 to {nz - 1}, each rounded to "
                         "the nearest; the spots are not on this stack's grid")
    dtype = np.dtype("uint16" if doc.max_id + 1 <= 65535 else "uint32")
    return _Points((nz, ny, nx), ids + 1, z, y, x, radius, radius_z, dtype, voxel_size)
