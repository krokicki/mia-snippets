"""BABY tiled PNGs of one trap as a time series: one grey PNG per time point, members of a zip chosen by glob (or
plain urls), whose tiles are unpacked with the JSON in the file's `Description` text chunk.

A BABY tiled PNG (the training data of the BABY yeast segmentation software) holds several images of one size
side by side, and says how in a tEXt chunk with the keyword `Description`:
`{"tilesize": [81, 81], "ntiles": 5, "layout": [1, 5], "pixel_size": 0.263, "tp": 107, ...}`. `layout` is
[rows, columns] of the tile grid, tile k lies in row k // columns and column k % columns, and the file is
rows x columns tiles large. What the tiles are, the file says too:

- no `cellLabels` key (`images/`): the tiles are the Z-sections of one bright-field stack. The array is `tzyx`
  with the stored values, z counting tiles.
- a `cellLabels` key (`labels/`, channel `segoutlines`): each tile is the outline of one cell, 0 where it is not,
  and `cellLabels` gives the cells' ids in tile order (a list; a bare number for one cell; null with one blank
  tile for a frame without cells). The tiles are merged into one plane of instance ids per frame: a cell is its
  outline and everything the outline encloses, its id is its `cellLabels` entry, and a pixel under several cells
  gets the smallest of them (`overlap`). The array is `tzyx` uint16 on the grid of the image series named by
  `images`, the same plane at every z: the outlines are drawn once per frame, not per section.

t counts files in the order of the number after `_tp` in their names; every file must be of one trap (one name
before `_tp`). Tile size and tile count are read from each file, never from params. One file is one deflate
stream, so a read costs its frame (`access` is `frame`).
"""
import json
import re
import struct
import zlib
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-zip-baby-tiled-frames-i1271"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEAD = 1 << 16                                  # bytes of a file read for its header before the rest is asked for
FRAME = re.compile(r"^(?P<trap>.+)_tp(?P<tp>\d+)\.png$", re.IGNORECASE)     # a file's base name
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
IDS = np.dtype(np.uint16)                       # of every array of cells: ids, not the tiles' stored values
OVERLAP = ("smallest", "largest", "background")  # the id of a pixel under several cells
OUTPUTS = ("cnnpred",)                          # `channel` of files whose tiles are a network's output maps
SHOWN = 200                                     # names listed in an error


class _File(NamedTuple):
    """One frame's file, from its name."""
    url: str
    trap: str       # the base name before _tp: <experiment>_posNNN_trapNNN
    tp: int         # the number after _tp


class _Tiles(NamedTuple):
    """What a file's IHDR and Description state."""
    depth: int
    rows: int
    cols: int
    ntiles: int
    tile: tuple[int, int]               # (height, width) of one tile in pixels
    cells: tuple[int, ...] | None       # the ids of an outline file's tiles (() for a frame without cells)
    pixel_um: float | None
    channel: object
    tp: object                          # the Description's time point, where it states one


def _name(url: str) -> str:
    """The base name of a file url or of a zip member url."""
    return url.rsplit("::", 1)[-1].rstrip("/").rsplit("/", 1)[-1]


def _listed(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _files(io: IO, urls: list[str], what: str) -> list[_File]:
    """The files `urls` stand for as the frames of one trap, in the order of their _tp numbers."""
    found: list[str] = []
    for url in urls:
        found += io.expand(url)
    if not found:
        raise ValueError(f"{what}: the urls {list(urls)} stand for no file")
    files, unnamed = [], []
    for url in dict.fromkeys(found):
        m = FRAME.match(_name(url))
        if m:
            files.append(_File(url, m["trap"], int(m["tp"])))
        else:
            unnamed.append(_name(url))
    if unnamed:
        raise ValueError(f"{what}: {len(unnamed)} of the {len(found)} files have no time point in their name "
                         f"(<trap>_tp<number>.png): {_listed(unnamed)}. {NAME} orders the frames by that number; "
                         "write the glob so that it matches only one trap's frames")
    traps: dict[str, list[int]] = {}
    for f in files:
        traps.setdefault(f.url[:len(f.url) - len(_name(f.url))] + f.trap, []).append(f.tp)
    if len(traps) > 1:
        offers = [f"{key.rsplit('::', 1)[-1]} ({len(tps)} frames, tp {min(tps)}..{max(tps)})"
                  for key, tps in traps.items()]
        raise ValueError(f"{what}: the urls stand for the frames of {len(traps)} traps, and one array is one trap's "
                         f"series. Choose one with a glob such as '<zip url>::<folder>/<trap>_tp*.png'. The traps: "
                         f"{_listed(offers)}")
    files.sort(key=lambda f: f.tp)
    for a, b in zip(files, files[1:]):
        if a.tp == b.tp:
            raise ValueError(f"{what}: {a.url} and {b.url} are both time point {a.tp}; a frame is one file")
    return files


def _read(io: IO, url: str, limit: int | None) -> bytes:
    """The file's first `limit` bytes, or all of it; a member that cannot be read by range is staged whole."""
    try:
        with io.open(url) as fh:
            parts, got = [], 0
            while limit is None or got < limit:
                more = fh.read((1 << 20) if limit is None else limit - got)
                if not more:
                    break
                parts.append(more)
                got += len(more)
            return b"".join(parts)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return fh.read() if limit is None else fh.read(limit)


def _whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _description(data: bytes, url: str, whole: bool) -> tuple[tuple[int, int, int], dict] | None:
    """((width, height, bit depth), the Description JSON) of a grey PNG from its bytes. None when `data` is only the
    start of the file and ends before the Description was found; ValueError for a file this snippet does not read."""
    if data[:8] != SIGNATURE:
        raise ValueError(f"{url}: not a PNG: the file starts with {data[:8]!r}")
    if len(data) < 33:
        raise ValueError(f"{url}: a PNG of {len(data)} bytes, cut inside its IHDR chunk")
    length, kind = struct.unpack(">I4s", data[8:16])
    if kind != b"IHDR" or length != 13:
        raise ValueError(f"{url}: not a PNG this snippet reads: its first chunk is {kind!r}, not IHDR")
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    if colour != 0:
        raise ValueError(f"{url}: a {COLOURS.get(colour, f'colour type {colour}')} PNG of bit depth {depth}, "
                         f"{width}x{height}; a BABY tiled PNG is grey (colour type 0)")
    pos, keywords, text = 33, [], None
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        if kind == b"tEXt":
            if end > len(data):
                break
            body = data[pos + 8:end - 4]
            if zlib.crc32(kind + body) != struct.unpack(">I", data[end - 4:end])[0]:
                raise ValueError(f"{url}: damaged PNG: the tEXt chunk at offset {pos} does not have the CRC it states")
            keyword, _, value = body.partition(b"\0")
            keywords.append(keyword.decode("latin-1"))
            if keyword == b"Description":
                text = value.decode("latin-1")
                break
        elif kind in (b"zTXt", b"iTXt") and end <= len(data):
            keywords.append(f"{data[pos + 8:end - 4].partition(bytes(1))[0].decode('latin-1')} ({kind.decode()})")
        elif kind == b"IEND":
            pos = len(data)
            break
        pos = end
    if text is None:
        if not whole:
            return None
        has = f"its text chunks are {keywords}" if keywords else "it has no text chunk"
        raise ValueError(f"{url}: no tEXt chunk with the keyword Description, which says how a BABY tiled PNG is "
                         f"laid out ({has}); {NAME} reads only such files, {width}x{height} here")
    try:
        info = json.loads(text)
    except ValueError as e:
        raise ValueError(f"{url}: the Description text is not JSON ({e}): {text[:200]!r}") from None
    if not isinstance(info, dict):
        raise ValueError(f"{url}: the Description JSON is not an object: {text[:200]!r}")
    return (width, height, depth), info


def _tiles(io: IO, url: str, data: bytes | None = None) -> _Tiles:
    """The tile grid and the meaning of the tiles of one file, from `data` (the whole file) or its first bytes."""
    found = _description(data, url, True) if data is not None else _description(_read(io, url, HEAD), url, False)
    if found is None:
        found = _description(_read(io, url, None), url, True)
    assert found is not None
    (width, height, depth), info = found
    keys = f"the Description's keys are {sorted(info)}"
    layout, ntiles, tilesize = info.get("layout"), info.get("ntiles"), info.get("tilesize")
    for key, value in (("layout", layout), ("tilesize", tilesize)):
        if not (isinstance(value, list) and len(value) == 2 and all(_whole_number(v) and v > 0 for v in value)):
            raise ValueError(f"{url}: the Description's {key} is {value!r}, not two positive whole numbers; {keys}")
    rows, cols = layout
    if not _whole_number(ntiles) or not (rows - 1) * cols < ntiles <= rows * cols:
        raise ValueError(f"{url}: the Description's ntiles is {ntiles!r}, which does not fill a layout of {rows} "
                         f"rows by {cols} columns up to its last row; {keys}")
    tile = (height // rows, width // cols)
    if height % rows or width % cols or sorted(tile) != sorted(tilesize):
        raise ValueError(f"{url}: the file is {height}x{width} (height x width), which is not layout {layout} "
                         f"(rows, columns) of tiles of tilesize {tilesize}")
    cells: tuple[int, ...] | None = None
    if "cellLabels" in info:
        stated = info["cellLabels"]
        ids = [] if stated is None else stated if isinstance(stated, list) else [stated]
        if not all(_whole_number(i) and 0 < i <= np.iinfo(IDS).max for i in ids) or len(set(ids)) != len(ids):
            raise ValueError(f"{url}: the Description's cellLabels is {stated!r}; the ids of a frame's cells are "
                             f"distinct whole numbers from 1 to {np.iinfo(IDS).max}")
        if len(ids) != ntiles and not (not ids and ntiles == 1):
            raise ValueError(f"{url}: cellLabels names {len(ids)} cells ({stated!r}) and the file holds {ntiles} "
                             "tiles; a tile is one cell's outline (one blank tile where a frame has no cell)")
        cells = tuple(ids)
    elif info.get("channel") in OUTPUTS:
        raise ValueError(f"{url}: the Description's channel is {info['channel']!r}: the tiles are the output maps "
                         f"of a network, not Z-sections and not cell outlines. {NAME} reads the images (no "
                         "cellLabels key; their tiles become z) and the outline files (a cellLabels key)")
    elif depth not in (8, 16):
        raise ValueError(f"{url}: a grey PNG of bit depth {depth} whose tiles are Z-sections; {NAME} presents the "
                         "stored values, which a decoder rescales below 8 bits")
    pixel = info.get("pixel_size")
    pixel = float(pixel) if isinstance(pixel, (int, float)) and not isinstance(pixel, bool) and pixel > 0 else None
    return _Tiles(depth, rows, cols, ntiles, tile, cells, pixel, info.get("channel"), info.get("tp"))


def _checked(f: _File, tiles: _Tiles) -> _Tiles:
    """`tiles`, of a file whose Description names the time point its name does (or none)."""
    if _whole_number(tiles.tp) and tiles.tp != f.tp:
        raise ValueError(f"{f.url}: the name says time point {f.tp} and the Description says tp {tiles.tp}; the "
                         "frames are ordered by the name's number, which this file contradicts")
    return tiles


def _fill(outline: np.ndarray) -> np.ndarray:
    """The outline and every pixel it encloses: what the background cannot reach from the tile's border in steps
    along rows and columns (a line that only touches diagonally closes a region, as in scipy's binary_fill_holes).
    An outline that is not closed encloses nothing and stays as drawn."""
    ys, xs = np.flatnonzero(outline.any(axis=1)), np.flatnonzero(outline.any(axis=0))
    if not ys.size:
        return outline.copy()
    # everything outside the outline's bounding box is background that reaches the border: flood the box alone
    y0, y1, x0, x1 = max(ys[0] - 1, 0), ys[-1] + 2, max(xs[0] - 1, 0), xs[-1] + 2
    free = ~outline[y0:y1, x0:x1]
    reach = np.zeros_like(free)
    reach[0], reach[-1], reach[:, 0], reach[:, -1] = free[0], free[-1], free[:, 0], free[:, -1]
    while True:
        grow = reach.copy()
        grow[1:] |= reach[:-1]
        grow[:-1] |= reach[1:]
        grow[:, 1:] |= reach[:, :-1]
        grow[:, :-1] |= reach[:, 1:]
        grow &= free
        if np.array_equal(grow, reach):
            break
        reach = grow
    filled = outline.copy()
    filled[y0:y1, x0:x1] = ~reach
    return filled


class _Series:
    """The frames of one trap. `sections` is the z extent: the tiles of an image file, or for outlines the
    sections of the image series they pair with."""

    def __init__(self, io: IO, files: list[_File], first: _Tiles, sections: int, overlap: str):
        self._io, self._files, self._first, self._overlap = io, files, first, overlap
        self._last: tuple[int, np.ndarray] | None = None    # the frame decoded last: a crop is several reads of it
        self.axes = "tzyx"
        self.shape: tuple[int, ...] = (len(files), sections, *first.tile)
        self.dtype = IDS if first.cells is not None else np.dtype("uint8" if first.depth == 8 else "uint16")
        # pixel_size is in micrometres; the files state no spacing of the sections
        self.voxel_size_nm = {"y": first.pixel_um * 1000, "x": first.pixel_um * 1000} if first.pixel_um else None
        self.access = "frame"       # a file is one deflate stream that holds every tile of its time point

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names the axes {unknown}; this array has {self.axes!r}")
        t = region.get("t", 0 if self.shape[0] == 1 else None)
        if isinstance(t, (bool, slice)) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a read is of one frame: region['t'] must be an index, got {t!r}")
        frame = self._frame(range(self.shape[0])[t])        # IndexError when out of range, like numpy
        box = frame[region.get("z", slice(None)), region.get("y", slice(None)), region.get("x", slice(None))]
        return np.array(box)        # its own array: a view would keep the frame alive, or be read-only

    def _frame(self, t: int) -> np.ndarray:
        """Frame t as (z, y, x): the Z-sections of an image file, or a file's cells on every section."""
        if self._last is not None and self._last[0] == t:
            return self._last[1]
        f, first = self._files[t], self._first
        data = _read(self._io, f.url, None)
        tiles = _checked(f, _tiles(self._io, f.url, data))
        same = tiles.tile == first.tile and (tiles.cells is None) == (first.cells is None) and (
            first.cells is not None or (tiles.ntiles, tiles.depth) == (first.ntiles, first.depth))
        if not same:
            def said(x: _Tiles) -> str:
                kind = "cell outlines" if x.cells is not None else f"{x.depth}-bit Z-sections"
                return f"{x.ntiles} tiles of {x.tile[0]}x{x.tile[1]} ({kind})"
            raise ValueError(f"{f.url}: {said(tiles)}, but the series' first file {self._files[0].url} holds "
                             f"{said(first)}; the frames of one array share one grid")
        a = np.asarray(imagecodecs.png_decode(data))
        grid = (tiles.rows * tiles.tile[0], tiles.cols * tiles.tile[1])
        if a.shape != grid:         # a tRNS chunk decodes with an alpha sample
            raise ValueError(f"{f.url}: decoded to shape {a.shape}, not {grid} as its IHDR says of a grey image")
        h, w = tiles.tile
        cut = [a[r * h:(r + 1) * h, c * w:(c + 1) * w] for r, c in (divmod(k, tiles.cols) for k in range(tiles.ntiles))]
        if tiles.cells is None:
            if a.dtype != self.dtype:
                raise ValueError(f"{f.url}: decoded to {a.dtype}, not {self.dtype}")
            frame = np.stack(cut)
        else:
            frame = np.broadcast_to(self._cells(f.url, tiles.cells, [tile != 0 for tile in cut]), self.shape[1:])
        self._last = (t, frame)
        return frame

    def _cells(self, url: str, ids: tuple[int, ...], outlines: list[np.ndarray]) -> np.ndarray:
        """One plane of ids from a frame's outline tiles: each cell filled, then painted by the overlap rule."""
        plane = np.zeros(self._first.tile, IDS)
        if not ids:
            if outlines[0].any():
                raise ValueError(f"{url}: the Description names no cell (cellLabels null or empty), but its tile "
                                 f"has {int(outlines[0].sum())} pixels that are not 0: an outline without an id")
            return plane
        cells = [_fill(outline) for outline in outlines]
        if self._overlap == "background":
            for cell_id, cell in zip(ids, cells):
                plane[cell] = cell_id
            plane[np.sum(cells, axis=0, dtype=np.uint16) > 1] = 0
            return plane
        areas = [int(cell.sum()) for cell in cells]
        # painted last is on top: the smallest cell (or the largest), and of two cells of one size the earlier tile
        sign = -1 if self._overlap == "smallest" else 1
        order = sorted(range(len(cells)), key=lambda k: (sign * areas[k], -k))
        for k in order:
            plane[cells[k]] = ids[k]
        return plane


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    files = _files(io, list(src.urls), "urls")
    first = _checked(files[0], _tiles(io, files[0].url))
    images, overlap = params.get("images"), params.get("overlap")
    if first.cells is None:
        given = [key for key in ("images", "overlap") if params.get(key) is not None]
        if given:
            raise ValueError(f"params {given} are for outline files (a cellLabels key in the Description), but "
                             f"{files[0].url} has none: its {first.ntiles} tiles are read as Z-sections "
                             f"(channel {first.channel!r}); leave the params out")
        return _Series(io, files, first, first.ntiles, OVERLAP[0])
    if overlap is not None and overlap not in OVERLAP:
        raise ValueError(f"params.overlap is {overlap!r}; it is one of {list(OVERLAP)}: the id of a pixel under "
                         "several cells is that of the smallest cell (the default), of the largest, or 0")
    if not (isinstance(images, list) and images and all(isinstance(u, str) for u in images)):
        raise ValueError(f"{files[0].url} holds cell outlines (channel {first.channel!r}, {len(files)} frames, tp "
                         f"{files[0].tp}..{files[-1].tp}), which are drawn once per frame; params.images must be "
                         "the urls of the image series they were drawn on (the raw's urls, as its binding lists "
                         f"them), which says how many Z-sections the frames have. Got {images!r}")
    paired = _files(io, images, "params.images")
    mine, theirs = [(f.trap, f.tp) for f in files], [(f.trap, f.tp) for f in paired]
    if mine != theirs:
        only = [f"{trap}_tp{tp}" for trap, tp in sorted(set(mine) - set(theirs))]
        other = [f"{trap}_tp{tp}" for trap, tp in sorted(set(theirs) - set(mine))]
        raise ValueError(f"the outlines' {len(mine)} frames and the {len(theirs)} of params.images are not the "
                         f"same trap and time points. Only among the outlines: {_listed(only) or 'none'}; only "
                         f"among the images: {_listed(other) or 'none'}")
    image = _checked(paired[0], _tiles(io, paired[0].url))
    if image.cells is not None or image.tile != first.tile:
        what = "cell outlines" if image.cells is not None else "Z-sections"
        raise ValueError(f"params.images: {paired[0].url} holds {image.ntiles} tiles of {image.tile[0]}x"
                         f"{image.tile[1]} ({what}), and the outlines' tiles are {first.tile[0]}x{first.tile[1]}; "
                         "the images are files without a cellLabels key whose tiles are of the outlines' size")
    return _Series(io, files, first, image.ntiles, overlap or OVERLAP[0])
