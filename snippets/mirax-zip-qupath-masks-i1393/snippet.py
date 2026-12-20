"""One 3DHistech MIRAX slide whose files are members of one zip (`<slide>.mrxs`, `<slide>/Slidedat.ini`,
`<slide>/Index.dat`, `<slide>/Data*.dat`), as cyx uint8 with c = red, green, blue; or, with QuPath mask PNGs beside
it in urls, one class of those masks as a binary yx uint8 label on the same grid.

The `.mrxs` member itself is only a thumbnail. The pixels are JPEG tiles inside the Data*.dat files, found through
Index.dat: a linked list of pages per zoom level, each entry (image number, offset, length, data file). This
snippet reads the slides whose tiles lie on a plain grid (no overlap, no position buffer, as in a slide written
out stitched): tile (column, row) of level 0 sits at (column x tile width, row x tile height) of the slide's full
frame, the frame OpenSlide and QuPath count in. A mask's file name gives its place in that frame:
`<slide>_<label>_(<downsample>,<x>,<y>,<w>,<h>)-mask.png`. See README.md."""
import math
import re
import struct
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ZOOM = "Slide zoom level"                  # the hierarchy of Slidedat.ini that holds the image pyramid
POSITIONED = ("VIMSLIDE_POSITION_BUFFER", "StitchingIntensityLayer")   # layers that place tiles off the grid
MASK = re.compile(r"^(?P<slide>[^_]+)_(?P<label>.+)_\((?P<ds>\d+(?:\.\d+)?),(?P<x>-?\d+),(?P<y>-?\d+),"
                  r"(?P<w>\d+),(?P<h>\d+)\)-mask\.png$", re.IGNORECASE)
TILE_CACHE = 256                           # decoded tiles kept (256 x 256 x 256 x 3 uint8 = 48 MiB)


def _whole(io: IO, url: str) -> bytes:
    """A small file's bytes: by range where the member is stored, staged whole where it is deflated."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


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


def _ini(text: str) -> dict[str, dict[str, str]]:
    """Slidedat.ini as {section: {key: value}}."""
    out: dict[str, dict[str, str]] = {}
    section = out.setdefault("", {})
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = out.setdefault(line[1:-1].strip(), {})
        elif "=" in line and not line.startswith(";"):
            key, value = line.split("=", 1)
            section[key.strip()] = value.strip()
    return out


class _Slide:
    """What Slidedat.ini says about one slide: its grid of level-0 tiles, its zoom levels and its data files."""

    def __init__(self, url: str, io: IO):
        member = url.partition("::")[2]
        if not member.lower().endswith(".mrxs"):
            raise ValueError(f"urls[0] must be the slide's .mrxs member of its zip (<zip url>::<slide>.mrxs), "
                             f"got {url!r}")
        self.io, self.base = io, url[:-len(".mrxs")]           # <zip url>::<folder/><slide>
        self.stem = member[:-len(".mrxs")].rsplit("/", 1)[-1]
        try:
            text = _whole(io, f"{self.base}/Slidedat.ini").decode("utf-8-sig", "replace")
        except (KeyError, FileNotFoundError) as e:
            raise ValueError(f"{url} has no {self.stem}/Slidedat.ini beside it in its zip: {e}") from e
        self.ini = ini = _ini(text)
        try:
            general, hier = ini["GENERAL"], ini["HIERARCHICAL"]
            self.slide_id = general["SLIDE_ID"]
            self.nx, self.ny = int(general["IMAGENUMBER_X"]), int(general["IMAGENUMBER_Y"])
            names = [hier[f"HIER_{i}_NAME"] for i in range(int(hier["HIER_COUNT"]))]
            if ZOOM not in names:
                raise ValueError(f"{self.base}/Slidedat.ini has no hierarchy {ZOOM!r}; it has {names}")
            zoom = names.index(ZOOM)
            self.first_record = sum(int(hier[f"HIER_{i}_COUNT"]) for i in range(zoom))
            self.sections = [ini[hier[f"HIER_{zoom}_VAL_{k}_SECTION"]] for k in range(int(hier[f"HIER_{zoom}_COUNT"]))]
            self.index_file = hier["INDEXFILE"]
            self.files = [ini["DATAFILE"][f"FILE_{i}"] for i in range(int(ini["DATAFILE"]["FILE_COUNT"]))]
            nonhier = [hier[f"NONHIER_{i}_NAME"] for i in range(int(hier.get("NONHIER_COUNT", 0)))]
            base = self.sections[0]
            self.tw, self.th = int(base["DIGITIZER_WIDTH"]), int(base["DIGITIZER_HEIGHT"])
            divisions = int(general.get("CameraImageDivisionsPerSide", 1))
        except KeyError as e:
            raise ValueError(f"{self.base}/Slidedat.ini lacks the key or section {e}") from e
        # The layouts this snippet does not place: tiles that overlap or carry their own stage positions.
        why = []
        if divisions != 1:
            why.append(f"CameraImageDivisionsPerSide = {divisions}")
        if float(base.get("OVERLAP_X", 0)) or float(base.get("OVERLAP_Y", 0)):
            why.append(f"level 0 OVERLAP_X = {base.get('OVERLAP_X')}, OVERLAP_Y = {base.get('OVERLAP_Y')}")
        if int(base.get("IMAGE_CONCAT_FACTOR", 0)):
            why.append(f"level 0 IMAGE_CONCAT_FACTOR = {base['IMAGE_CONCAT_FACTOR']}")
        if set(nonhier) & set(POSITIONED):
            why.append(f"a tile position layer ({', '.join(sorted(set(nonhier) & set(POSITIONED)))})")
        if why:
            raise ValueError(f"{url}: this snippet reads MIRAX slides whose tiles lie on a plain grid without "
                             f"overlap; this slide has {'; '.join(why)}, so its tiles are placed by camera position")
        self.width, self.height = self.nx * self.tw, self.ny * self.th       # the full frame at level 0
        # The zoom levels that are level 0 reduced by a whole 2^k on the same tile grid: level k holds one tile of
        # the same size for 2^k x 2^k level-0 tiles. The run ends at the first level that says otherwise, and at
        # the factor that no longer divides a tile, so a window of whole tiles starts on a voxel of every level.
        self.levels = [0]
        exponent = 0
        for k, section in enumerate(self.sections[1:], start=1):
            exponent += int(section.get("IMAGE_CONCAT_FACTOR", 0))
            if (exponent != k or int(section.get("DIGITIZER_WIDTH", 0)) != self.tw
                    or int(section.get("DIGITIZER_HEIGHT", 0)) != self.th or float(section.get("OVERLAP_X", 0))
                    or float(section.get("OVERLAP_Y", 0)) or self.tw % (1 << k) or self.th % (1 << k)):
                break
            self.levels.append(k)

    def window(self, region: object) -> tuple[int, int, int, int]:
        """(x, y, w, h) of what is presented, in level-0 pixels of the full frame: the whole frame, or the whole
        level-0 tiles that the box `region` = "x,y,w,h" touches."""
        if region is None:
            return 0, 0, self.width, self.height
        frame = f"the slide's frame is {self.width} x {self.height} level-0 pixels (x, y from its top left)"
        parts = region if isinstance(region, (list, tuple)) else str(region).strip("()[] ").split(",")
        try:
            x, y, w, h = (int(str(p).strip()) for p in parts)
        except ValueError:
            raise ValueError(f"region must be 'x,y,w,h' in whole level-0 pixels, got {region!r}; {frame}") from None
        x0, y0 = max(x // self.tw * self.tw, 0), max(y // self.th * self.th, 0)
        x1 = min(-(-(x + w) // self.tw) * self.tw, self.width)
        y1 = min(-(-(y + h) // self.th) * self.th, self.height)
        if w <= 0 or h <= 0 or x1 <= x0 or y1 <= y0:
            raise ValueError(f"region {region!r} holds nothing of the slide; {frame}")
        return x0, y0, x1 - x0, y1 - y0

    def level(self, level: object) -> int:
        if isinstance(level, bool) or not isinstance(level, int) or level not in self.levels:
            raise ValueError(f"level {level!r} is not a zoom level this slide stores on the grid of level 0; it "
                             f"offers level = {self.levels} (level k is level 0 reduced by 2^k)")
        return level

    def tiles(self, level: int) -> np.ndarray:
        """The stored tiles of a zoom level from Index.dat, as rows (image number, offset, length, data file)
        sorted by image number. Image number = row x IMAGENUMBER_X + column, in level-0 tiles."""
        index = _whole(self.io, f"{self.base}/{self.index_file}")
        where = f"{self.base}/{self.index_file}"
        head = 5 + len(self.slide_id)                       # the version ("01.02"), then the slide id
        if index[5:head].decode("latin-1") != self.slide_id:
            raise ValueError(f"{where} is not the index of slide {self.slide_id}: it starts {index[:head]!r}")
        try:
            root = struct.unpack_from("<i", index, head)[0]
            table = struct.unpack_from("<i", index, root + 4 * (self.first_record + level))[0]
            zero, page = struct.unpack_from("<ii", index, table)
            if zero != 0:
                raise ValueError(f"{where}: the page list of zoom level {level} starts with {zero}, not 0")
            rows, seen = [], set()
            while page:
                if page in seen:
                    raise ValueError(f"{where}: the pages of zoom level {level} loop at {page}")
                seen.add(page)
                n, following = struct.unpack_from("<ii", index, page)
                if n < 0 or page + 8 + 16 * n > len(index):
                    raise ValueError(f"{where}: a page of zoom level {level} at {page} claims {n} entries")
                rows.append(np.frombuffer(index, "<i4", 4 * n, page + 8).reshape(n, 4))
                page = following
        except struct.error as e:
            raise ValueError(f"{where}: a pointer of zoom level {level} leaves the file ({e})") from e
        tiles = np.concatenate(rows) if rows else np.zeros((0, 4), "<i4")
        return tiles[np.argsort(tiles[:, 0], kind="stable")]


class _Pixels:
    """One zoom level of the slide inside a window of whole level-0 tiles, as cyx uint8 RGB."""

    axes = "cyx"
    dtype = np.dtype("uint8")
    access = "chunk"

    def __init__(self, slide: _Slide, window: tuple[int, int, int, int], level: int):
        self._slide, self._f = slide, 1 << level
        section = slide.sections[level]
        self._decode = {"JPEG": imagecodecs.jpeg_decode, "PNG": imagecodecs.png_decode}.get(
            section.get("IMAGE_FORMAT", "").upper())
        if self._decode is None:
            raise ValueError(f"{slide.base}: zoom level {level} stores IMAGE_FORMAT = "
                             f"{section.get('IMAGE_FORMAT')!r}; this snippet decodes JPEG and PNG tiles")
        x, y, w, h = window
        self._x0, self._y0 = x // self._f, y // self._f       # the window's corner, in this level's pixels
        self.shape = (3, -(-h // self._f), -(-w // self._f))
        try:
            um = (float(section["MICROMETER_PER_PIXEL_Y"]), float(section["MICROMETER_PER_PIXEL_X"]))
            self.voxel_size_nm: dict[str, float] | None = {"y": um[0] * 1000.0, "x": um[1] * 1000.0}
        except (KeyError, ValueError):
            self.voxel_size_nm = None
        bgr = int(section.get("IMAGE_FILL_COLOR_BGR", 0xFFFFFF))      # where no tile was stored
        self._fill = np.array([bgr & 255, bgr >> 8 & 255, bgr >> 16 & 255], np.uint8)
        self._tiles = slide.tiles(level)
        self._files: dict[int, BinaryIO] = {}
        self._cache: dict[int, np.ndarray] = {}

    def __del__(self):          # the harness never closes arrays; the handles go with the array
        for fh in getattr(self, "_files", {}).values():
            fh.close()

    def _file(self, number: int) -> BinaryIO:
        """A data file: read by range where its zip member is stored, staged whole where it is deflated."""
        if number not in self._files:
            slide = self._slide
            if not 0 <= number < len(slide.files):
                raise ValueError(f"{slide.base}/{slide.index_file} names data file {number}; Slidedat.ini lists "
                                 f"{len(slide.files)}")
            url = f"{slide.base}/{slide.files[number]}"
            try:
                self._files[number] = slide.io.open(url)
            except NeedsFetch:
                self._files[number] = open(slide.io.fetch(url), "rb")
        return self._files[number]

    def _tile(self, row: int) -> np.ndarray:
        """The decoded pixels (tile height, tile width, 3) of the stored tile at `row` of the level's table."""
        number, offset, length, data_file = (int(v) for v in self._tiles[row])
        if number not in self._cache:
            fh = self._file(data_file)
            fh.seek(offset)
            tile = np.asarray(self._decode(fh.read(length)))
            if tile.ndim == 2:
                tile = np.repeat(tile[:, :, None], 3, axis=2)
            if tile.dtype != np.uint8 or tile.shape[2] < 3:
                raise ValueError(f"{self._slide.base}: tile {number} decodes to {tile.dtype} {tile.shape}, "
                                 f"not 8-bit RGB")
            while len(self._cache) >= TILE_CACHE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[number] = tile[:, :, :3]
        return self._cache[number]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        c_lo, c_hi, c_idx = _span(region.get("c", slice(None)), 3)
        y_lo, y_hi, y_idx = _span(region.get("y", slice(None)), self.shape[1])
        x_lo, x_hi, x_idx = _span(region.get("x", slice(None)), self.shape[2])
        out = np.empty((y_hi - y_lo, x_hi - x_lo, c_hi - c_lo), np.uint8)
        out[:] = self._fill[c_lo:c_hi]
        if out.size:
            slide, f = self._slide, self._f
            tw, th = slide.tw, slide.th
            top, left = self._y0 + y_lo, self._x0 + x_lo          # the box in the level's own frame
            bottom, right = self._y0 + y_hi, self._x0 + x_hi
            rows = np.arange(top // th, -(-bottom // th))        # tiles of this level under the box
            cols = np.arange(left // tw, -(-right // tw))
            rows, cols = rows[rows * f < slide.ny], cols[cols * f < slide.nx]
            wanted = (rows[:, None] * f * slide.nx + cols[None, :] * f).ravel()
            at = np.searchsorted(self._tiles[:, 0], wanted)
            for number, row in zip(wanted.tolist(), at.tolist()):
                if row >= len(self._tiles) or int(self._tiles[row, 0]) != number:
                    continue                                      # no tile stored here: the fill colour
                ty = number // slide.nx // f * th
                tx = number % slide.nx // f * tw
                tile = self._tile(row)
                y0, y1 = max(ty, top), min(ty + tile.shape[0], bottom)
                x0, x1 = max(tx, left), min(tx + tile.shape[1], right)
                if y1 > y0 and x1 > x0:
                    out[y0 - top:y1 - top, x0 - left:x1 - left] = tile[y0 - ty:y1 - ty, x0 - tx:x1 - tx, c_lo:c_hi]
        out = out.transpose(2, 0, 1)[c_idx]
        return np.ascontiguousarray(out[..., y_idx, :][..., x_idx])


class _Masks:
    """The masks of one label of one slide, each enlarged by its downsample and placed at the (x, y) its name
    gives, joined as one binary yx uint8 image (1 inside any of them) on the grid of `_Pixels`."""

    axes = "yx"
    dtype = np.dtype("uint8")
    access = "chunk"
    voxel_size_nm: dict[str, float] | None = None

    def __init__(self, io: IO, masks: list[tuple[str, float, int, int, int, int]],
                 window: tuple[int, int, int, int], level: int, voxel_size_nm: dict[str, float] | None):
        self._io, self._masks, self._f = io, masks, 1 << level
        self._x, self._y, w, h = window
        self.shape = (-(-h // self._f), -(-w // self._f))
        self.voxel_size_nm = voxel_size_nm
        self._decoded: dict[str, np.ndarray] = {}

    def _mask(self, url: str, ds: float, w: int, h: int) -> np.ndarray:
        if url not in self._decoded:
            mask = np.asarray(imagecodecs.png_decode(_whole(self._io, url)))
            if mask.ndim != 2:
                raise ValueError(f"{url} decodes to shape {mask.shape}; a mask is one grey channel")
            if abs(mask.shape[0] - h / ds) > 1 or abs(mask.shape[1] - w / ds) > 1:
                raise ValueError(f"{url} is {mask.shape[1]} x {mask.shape[0]} pixels, but its name says "
                                 f"{w} x {h} at downsample {ds:g} ({w / ds:g} x {h / ds:g})")
            self._decoded[url] = mask != 0
        return self._decoded[url]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y_lo, y_hi, y_idx = _span(region.get("y", slice(None)), self.shape[0])
        x_lo, x_hi, x_idx = _span(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y_hi - y_lo, x_hi - x_lo), bool)
        if out.size:
            # the level-0 frame position of each voxel's middle: voxel i of level k covers [i * 2^k, (i + 1) * 2^k)
            ys = self._y + (np.arange(y_lo, y_hi) + 0.5) * self._f
            xs = self._x + (np.arange(x_lo, x_hi) + 0.5) * self._f
            for url, ds, mx, my, mw, mh in self._masks:
                if ys[-1] < my or ys[0] >= my + mh + ds or xs[-1] < mx or xs[0] >= mx + mw + ds:
                    continue                                      # the box misses this mask: it is not fetched
                mask = self._mask(url, ds, mw, mh)
                r, c = np.floor((ys - my) / ds).astype(np.int64), np.floor((xs - mx) / ds).astype(np.int64)
                rows, cols = np.flatnonzero((r >= 0) & (r < mask.shape[0])), np.flatnonzero((c >= 0) & (c < mask.shape[1]))
                if rows.size and cols.size:
                    out[np.ix_(rows, cols)] |= mask[np.ix_(r[rows], c[cols])]
        return np.ascontiguousarray(out.astype(np.uint8)[y_idx][..., x_idx])


def _mask_files(src: Source, io: IO, slide: _Slide) -> dict[str, list[tuple[str, float, int, int, int, int]]]:
    """The mask files of this slide among urls[1:], by label: (url, downsample, x, y, w, h)."""
    found: dict[str, list[tuple[str, float, int, int, int, int]]] = {}
    files = [u for url in src.urls[1:] for u in io.expand(url)]
    for url in files:
        m = MASK.match(url.rsplit("::", 1)[-1].rsplit("/", 1)[-1])
        if m and m["slide"] == slide.stem:
            found.setdefault(m["label"], []).append(
                (url, float(m["ds"]), int(m["x"]), int(m["y"]), int(m["w"]), int(m["h"])))
    if not found:
        raise ValueError(f"none of the {len(files)} files of urls[1:] is a mask of slide {slide.stem!r}: a mask is "
                         f"named {slide.stem}_<label>_(<downsample>,<x>,<y>,<w>,<h>)-mask.png")
    return found


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    slide = _Slide(src.urls[0], io)
    window = slide.window(params.get("region"))
    level = slide.level(params.get("level", 0))
    label = params.get("label")
    array: _Pixels | _Masks
    if label is None and len(src.urls) == 1:
        array = _Pixels(slide, window, level)
    else:
        found = _mask_files(src, io, slide) if len(src.urls) > 1 else {}
        offers = "; ".join(f"{name} ({len(files)} file{'s' * (len(files) > 1)}: "
                           + ", ".join(f"{x},{y},{w},{h}" for _, _, x, y, w, h in files[:4])
                           + (", ..." if len(files) > 4 else "") + ")" for name, files in sorted(found.items()))
        if len(src.urls) == 1:
            raise ValueError(f"label {label!r} needs the mask PNGs after the slide in urls, e.g. "
                             f"<masks zip>::qupath_project/masks/{slide.stem}_*-mask.png")
        if label not in found:
            raise ValueError(f"label is {label!r}; slide {slide.stem} has masks of label = {offers} "
                             f"(each file's x,y,w,h box in level-0 pixels follows its count)")
        try:
            section = slide.sections[level]
            nm: dict[str, float] | None = {"y": float(section["MICROMETER_PER_PIXEL_Y"]) * 1000.0,
                                           "x": float(section["MICROMETER_PER_PIXEL_X"]) * 1000.0}
        except (KeyError, ValueError):
            nm = None
        array = _Masks(io, sorted(found[label]), window, level, nm)
    if level == 0:              # the coarser levels the slide stores on this grid (SPEC §2)
        array.scales = [{"factors": {"y": 1 << k, "x": 1 << k}, "params": {"level": k}} for k in slide.levels[1:]]
    return array
