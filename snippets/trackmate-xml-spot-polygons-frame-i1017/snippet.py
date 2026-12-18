"""A label only: the spot outlines of one frame of a TrackMate XML (TrackMate 7: `<TrackMate>` holding `<Model>` with
`<AllSpots>`, one `<SpotsInFrame frame="t">` per frame, `<AllTracks>` and `<FilteredTracks>`, and
`<Settings><ImageData width height nslices nframes pixelwidth pixelheight .../>`), filled as a `yx` instance label
on the grid of the 2D time lapse the document was made on.

A spot of a mask detector (Cellpose, StarDist, a label image) carries its outline as the element's text: the
polygon's vertices `x0 y0 x1 y1 ...` relative to the spot's POSITION_X and POSITION_Y. In pixels a vertex is at

    x = (POSITION_X + xi) / pixelwidth        y = (POSITION_Y + yi) / pixelheight

where a whole number is the centre of a pixel (column x, row y), as TrackMate counts. A pixel belongs to a spot
when its centre lies inside the polygon (even-odd; a centre exactly on an edge belongs to the polygon on its right),
which is how TrackMate itself counts a spot's pixels. It holds the spot's ID + 1 (`ids: spot`) or the TRACK_ID + 1 of
the spot's track (`ids: track`); of two spots that cover one pixel the lower number stays.

`urls` are the XML and, optionally, the TIFF it was made on (the raw's url), told apart by their first bytes; of the
TIFF only the header is read, to check that the label has the raw's grid. `read` fills the region it is asked for.
"""
import math
import re
import xml.etree.ElementTree as ElementTree
from typing import Any

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
WHOLE = re.compile(r"[0-9]+")
NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3,
      "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6}
IDS = ("spot", "track")
SPOTS = ("visible", "tracked", "filtered")
SHOWN = 20                      # entries listed in an error at most
BLOCK = 1 << 20
CELLS = 1 << 22                 # rows x columns x edges tested at once while a polygon is filled
READS = ("this snippet reads a TrackMate XML of a 2D time lapse whose spots carry outlines (<TrackMate> holding "
         "<Model> with <AllSpots>, one <SpotsInFrame frame=\"t\"> of <Spot ID POSITION_X POSITION_Y ROI_N_POINTS "
         "...>x0 y0 x1 y1 ...</Spot> per frame, <AllTracks> and <FilteredTracks>, and <Settings><ImageData width "
         "height nslices nframes pixelwidth pixelheight .../>), and optionally the TIFF it was made on")
Index = int | slice


def _open(io: IO, url: str) -> Any:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _number(text: str | None) -> float | None:
    if text is None or not NUMBER.fullmatch(text.strip()):
        return None
    return float(text)


def _runs(numbers: list[int]) -> str:
    """Sorted whole numbers as runs: 0-95, 97."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs[:SHOWN])
    return shown + (", ..." if len(runs) > SHOWN else "") or "none"


class _Document:
    """What one TrackMate XML says, gathered as the parser passes: of every spot its frame and VISIBILITY, of the
    spots of one frame their position and outline as well, the spots of every track, the filtered tracks, the
    Model's units and the ImageData element. Nothing else is kept."""

    def __init__(self, url: str, frame: int) -> None:
        self.url, self.frame = url, frame
        self.path: list[str] = []
        self.children: dict[str, int] = {}              # the root's elements, for the error of another document
        self.model: dict[str, str] | None = None
        self.image: dict[str, str] | None = None
        self.frames: dict[int, list[int]] = {}          # frame -> the IDs of its spots
        self.visible: set[int] = set()                  # the IDs of the spots with VISIBILITY 1
        self.spots: list[dict[str, str]] = []           # of self.frame, in document order: attributes and "text"
        self.track_of: dict[int, int] = {}              # spot ID -> TRACK_ID, from the edges
        self.tracks: set[int] = set()                   # every <Track> of <AllTracks>
        self.filtered: set[int] = set()                 # the TRACK_IDs of <FilteredTracks>
        self._frame: int | None = None
        self._track: int | None = None
        self._text: list[str] | None = None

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
            if self._frame in self.frames:
                raise ValueError(f"{self.url}: two <SpotsInFrame> have the frame {self._frame}; {READS}")
            self.frames[self._frame] = []
        elif self.path[2:] == ["AllSpots", "SpotsInFrame", "Spot"] and self._frame is not None:
            ident = self._whole(attrib, "ID", tag)
            self.frames[self._frame].append(ident)
            if attrib.get("VISIBILITY", "1").strip() != "0":
                self.visible.add(ident)
            if self._frame == self.frame:
                self.spots.append(dict(attrib))
                self._text = []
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

    def end(self, tag: str) -> None:
        if self._text is not None and tag == "Spot":
            self.spots[-1]["text"] = "".join(self._text)
            self._text = None
        elif tag == "SpotsInFrame":
            self._frame = None
        elif tag == "Track":
            self._track = None
        self.path.pop()

    def data(self, text: str) -> None:
        if self._text is not None:
            self._text.append(text)

    def close(self) -> None:
        pass

    def chosen(self, spots: str, ids: list[int]) -> list[int]:
        """Those of the spot IDs that `spots` names."""
        if spots == "visible":
            return [i for i in ids if i in self.visible]
        if spots == "tracked":
            return [i for i in ids if i in self.track_of]
        return [i for i in ids if self.track_of.get(i) in self.filtered]


def _document(io: IO, url: str, frame: int) -> _Document:
    """The TrackMate XML, parsed as a stream."""
    doc = _Document(url, frame)
    parser = ElementTree.XMLParser(target=doc)
    try:
        with _open(io, url) as fh:
            for block in iter(lambda: fh.read(BLOCK), b""):
                parser.feed(block)
        parser.close()
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}); {READS}") from None
    if doc.model is None or doc.image is None or not doc.frames:
        found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(doc.children.items())[:SHOWN]) or "no elements"
        raise ValueError(f"{url}: the root <TrackMate> holds {found}, with{'' if doc.image else 'out'} a "
                         f"<Settings><ImageData> and {len(doc.frames)} <SpotsInFrame> in <Model><AllSpots>; {READS}")
    return doc


def _grid(doc: _Document) -> tuple[int, int, int, float, float]:
    """(frames, rows, columns, pixelwidth, pixelheight) from the document's ImageData."""
    image = doc.image or {}
    whole = {key: image.get(key, "").strip() for key in ("nframes", "height", "width", "nslices")}
    size = {key: _number(image.get(key)) for key in ("pixelwidth", "pixelheight")}
    if (not all(WHOLE.fullmatch(v) and int(v) > 0 for v in whole.values())
            or not all(v is not None and math.isfinite(v) and v > 0 for v in size.values())):
        raise ValueError(f"{doc.url}: <ImageData> is {str(image)[:300]}; it must give nframes, height, width and "
                         "nslices as whole numbers above 0 and pixelwidth and pixelheight as numbers above 0")
    if int(whole["nslices"]) != 1:
        raise ValueError(f"{doc.url}: <ImageData nslices=\"{whole['nslices']}\">: the document was made on a "
                         "z-stack, where a TrackMate spot is a sphere and has no outline. This snippet fills the "
                         "outlines of a 2D time lapse (nslices 1)")
    return int(whole["nframes"]), int(whole["height"]), int(whole["width"]), size["pixelwidth"], size["pixelheight"]


def _check_tiff(io: IO, url: str, doc: _Document, frames: int, rows: int, cols: int) -> None:
    """The TIFF is of the document's grid: its frames end in the document's rows and columns, and where the
    document has several frames one of its other axes has that many."""
    with _open(io, url) as fh, tifffile.TiffFile(fh) as tif:
        series = tif.series[0]
        axes, shape = series.axes, tuple(int(n) for n in series.shape)
    if axes[-2:] != "YX" or len(shape) < 2 or shape[-2:] != (rows, cols) or (frames > 1 and frames not in shape[:-2]):
        raise ValueError(f"{url}: tifffile axes {axes!r} {shape}, and {doc.url}: <ImageData> has nframes {frames}, "
                         f"height {rows}, width {cols}. The document is not of this file's grid: the TIFF must end "
                         f"in {rows} rows and {cols} columns"
                         + (f" and have an axis of {frames} time points" if frames > 1 else "")
                         + ". Bind the XML with the image it was made on (its <ImageData filename> is "
                         f"{str((doc.image or {}).get('filename'))[:80]!r})")


class _Outline:
    """One spot's polygon in pixels, with the number it is painted with and the pixels its box holds."""

    def __init__(self, number: int, x: np.ndarray, y: np.ndarray) -> None:
        self.number = number
        self.x1, self.y1 = x, y
        self.x2, self.y2 = np.roll(x, -1), np.roll(y, -1)       # the edge i runs from vertex i to vertex i + 1
        self.rows = (math.ceil(float(y.min())), math.floor(float(y.max())) + 1)     # the rows with a centre in reach
        self.cols = (math.ceil(float(x.min())), math.floor(float(x.max())) + 1)

    def fill(self, ya: int, yb: int, xa: int, xb: int) -> np.ndarray:
        """Which pixels of the rows ya..yb-1 and columns xa..xb-1 the polygon holds: those whose centre (column,
        row) has an odd number of edges crossing its row to its right. A centre exactly on an edge is not to the
        left of it, so it is in the polygon that lies to its right and not in the one to its left: of two polygons
        that share an edge exactly one has the pixel. This is how TrackMate counts a spot's pixels."""
        x1, y1, x2, y2 = self.x1, self.y1, self.x2, self.y2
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


class _Label:
    """yx instance ids: every pixel of a spot's outline holds the spot's number, every other pixel 0."""
    axes: str = "yx"
    access: str = "plane"       # a plane costs no bytes (the document is read at open): the harness may search it

    def __init__(self, shape: tuple[int, int], outlines: list[_Outline], dtype: np.dtype,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self._outlines = sorted(outlines, key=lambda o: -o.number)     # the lowest number is painted last and stays
        self.n_spots = len(outlines)

    def _paint(self, out: np.ndarray, y0: int, x0: int) -> None:
        """Paint the box `out` (zeros), which stands at row y0 and column x0. Each pixel is decided alone, so a
        region reads as the same pixels of the whole array."""
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        for o in self._outlines:
            ya, yb, xa, xb = max(o.rows[0], y0), min(o.rows[1], y1), max(o.cols[0], x0), min(o.cols[1], x1)
            if ya < yb and xa < xb:
                out[ya - y0:yb - y0, xa - x0:xb - x0][o.fill(ya, yb, xa, xb)] = o.number

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        if not (len(rows) and len(cols)):
            return np.zeros(shape, self.dtype)
        lows = [min(p[0], p[-1]) for p in (rows, cols)]
        highs = [max(p[0], p[-1]) + 1 for p in (rows, cols)]
        box = np.zeros((highs[0] - lows[0], highs[1] - lows[1]), self.dtype)    # the region's box, then its picks
        self._paint(box, lows[0], lows[1])
        if rows.step == 1 and cols.step == 1:
            return box.reshape(shape)
        return box[np.ix_(np.asarray(rows) - lows[0], np.asarray(cols) - lows[1])].reshape(shape)


def _choice(params: dict, key: str, choices: tuple[str, ...], meaning: str) -> str:
    value = params.get(key, choices[0])
    if value not in choices:
        raise ValueError(f"params.{key} is {value!r}; it is one of {', '.join(choices)} ({meaning}), "
                         f"{choices[0]} when left out")
    return value


def _outline(doc: _Document, spot: dict[str, str], number: int, pw: float, ph: float) -> _Outline:
    """The polygon of one spot of the frame, in pixels."""
    ident = spot.get("ID")
    x, y = _number(spot.get("POSITION_X")), _number(spot.get("POSITION_Y"))
    if spot.get("FRAME", str(doc.frame)).strip() != str(doc.frame) or x is None or y is None:
        raise ValueError(f"{doc.url}: <Spot ID=\"{ident}\"> in <SpotsInFrame frame=\"{doc.frame}\"> has FRAME "
                         f"{spot.get('FRAME')!r}, POSITION_X {str(spot.get('POSITION_X'))[:40]!r} and POSITION_Y "
                         f"{str(spot.get('POSITION_Y'))[:40]!r}; a spot has its frame's number and plain numbers")
    words = spot.get("text", "").split()
    stated = spot.get("ROI_N_POINTS", "").strip()
    if (len(words) < 6 or len(words) % 2 or not all(NUMBER.fullmatch(w) for w in words)
            or not WHOLE.fullmatch(stated) or int(stated) * 2 != len(words)):
        raise ValueError(f"{doc.url}: <Spot ID=\"{ident}\"> of frame {doc.frame} has ROI_N_POINTS "
                         f"{spot.get('ROI_N_POINTS')!r} and {len(words)} words of text ({' '.join(words)[:60]!r}); "
                         "an outline is ROI_N_POINTS pairs 'x y' of plain numbers, three at least. A spot without "
                         "an outline (a spot of a LoG or DoG detector: a centre and a RADIUS) is a point, which "
                         "this snippet does not draw")
    pairs = np.array([float(w) for w in words], np.float64).reshape(-1, 2)
    return _Outline(number, (x + pairs[:, 0]) / pw, (y + pairs[:, 1]) / ph)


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
    t = src.params.get("t")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t < 0):
        raise ValueError(f"params.t must be a whole number from 0, the frame of the raw this label pairs with; "
                         f"got {t!r}")

    kinds: dict[str, list[str]] = {"tiff": [], "xml": [], "other": []}
    starts: list[str] = []
    for url in src.urls:
        for file in io.expand(url):             # a glob url as its files; any other url as itself
            with _open(io, file) as fh:
                head = fh.read(64)
            text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
            kinds["tiff" if head[:4] in TIFF else "xml" if text[:1] == b"<" else "other"].append(file)
            starts.append(f"{file} starts {head[:16]!r}")
    if len(kinds["xml"]) != 1 or len(kinds["tiff"]) > 1 or kinds["other"]:
        raise ValueError(f"the urls are {len(kinds['xml'])} XML file(s), {len(kinds['tiff'])} TIFF file(s) and "
                         f"{len(kinds['other'])} other(s); {READS}: bind one TrackMate XML, and with it the raw's "
                         "TIFF or nothing. " + "; ".join(starts[:SHOWN]))
    url = kinds["xml"][0]

    doc = _document(io, url, 0 if t is None else t)
    frames, rows, cols, pw, ph = _grid(doc)
    if kinds["tiff"]:
        _check_tiff(io, kinds["tiff"][0], doc, frames, rows, cols)

    tracks = f"{len(doc.tracks)} tracks, {len(doc.filtered & doc.tracks)} of them in <FilteredTracks>"
    have = {kind: sorted(f for f, members in doc.frames.items() if doc.chosen(kind, members)) for kind in SPOTS}
    offer = "; ".join(f"spots '{kind}' are in the frames {_runs(have[kind])}" for kind in SPOTS)
    last = max(frames - 1, max(doc.frames))
    if t is None:
        if last > 0:
            raise ValueError(f"{url}: the document has {frames} frames (<ImageData nframes>; <SpotsInFrame> "
                             f"{_runs(list(doc.frames))}) and an array has no time axis: set params.t (0..{last}), "
                             f"the frame of the raw this label pairs with. It has {tracks}; {offer}")
        t = 0                                   # a document of one frame
    if t > last:
        raise ValueError(f"{url}: params.t {t} is not a frame of the document, which has the frames 0..{last} "
                         f"(<ImageData nframes=\"{frames}\">; <SpotsInFrame> {_runs(list(doc.frames))}). It has "
                         f"{tracks}; {offer}")
    members = doc.frames.get(t, [])
    chosen = set(doc.chosen(spots, members))
    if not chosen:
        counts = ", ".join(f"{len(doc.chosen(kind, members))} '{kind}'" for kind in SPOTS)
        raise ValueError(f"{url}: frame {t} holds no spot of params.spots '{spots}' (its {len(members)} spots: "
                         f"{counts}), so the label would be empty. The document has the frames 0..{last} and {tracks}; "
                         f"{offer}")

    if len(set(members)) != len(members):
        raise ValueError(f"{url}: frame {t} holds {len(members)} spots with {len(set(members))} different IDs; an "
                         "ID names one spot")
    outlines: list[_Outline] = []
    for spot in doc.spots:
        ident = int(spot["ID"])
        if ident in chosen:
            number = (ident if ids == "spot" else doc.track_of[ident]) + 1
            outlines.append(_outline(doc, spot, number, pw, ph))
    off = [o for o in outlines if o.rows[0] >= rows or o.rows[1] <= 0 or o.cols[0] >= cols or o.cols[1] <= 0]
    if off:
        o = off[0]
        raise ValueError(f"{url}: {len(off)} of the {len(outlines)} outlines of frame {t} lie wholly outside the "
                         f"{rows} rows and {cols} columns of <ImageData> (pixelwidth {pw:g}, pixelheight {ph:g}), "
                         f"the first, painted {o.number}, over the rows {o.rows[0]}..{o.rows[1] - 1} and the "
                         f"columns {o.cols[0]}..{o.cols[1] - 1}: the spots are not on this grid")

    numbers = doc.frames.values() if ids == "spot" else [doc.tracks or {0}]
    highest = max(max(n, default=0) for n in numbers) + 1       # over the document: one dtype for every frame
    unit = NM.get(str((doc.model or {}).get("spatialunits", "")).strip().lower())
    voxel_size = {"y": ph * unit, "x": pw * unit} if unit is not None else None
    return _Label((rows, cols), outlines, np.dtype("uint16" if highest <= 65535 else "uint32"), voxel_size)
