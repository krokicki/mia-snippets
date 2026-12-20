"""Per-object masks kept in one HDF5 file per slide, presented on the planes of the PNG crops that were cut
around the objects: one label plane per crop, on a canvas (`zyx`, uint8, 1 on the object and 0 elsewhere).

Written for a set whose whole-slide images were not released (Pollen AI Atlas, Zenodo 20690944). One zip holds

    <root>/pollen_grain_crops/<origin>/<slide>/<slide>_<grain>_x<x1>_y<y1>_w<w>_h<h>.png   a crop per grain
    <root>/pollen_grain_crops/<origin>/<slide>/<slide>_manifest.csv                       a row per crop
    <root>/filtered_detections/<origin>/<slide>_filtered.h5                               results/mask, bbox, topleft

and the masks, boxes and crops all lie in whole-slide pixels:

- `results/mask[k]` is a window of M x M pixels (825 in the files read) whose first pixel is slide pixel
  `results/topleft[k]`, stored (x, y);
- `results/bbox[k]` is [x1, y1, x2, y2], the first and the last column and row that mask k is nonzero in;
- the crop of a grain is the window of `crop_w` x `crop_h` pixels at (`crop_x0`, `crop_y0`), the manifest's
  columns: the box with a margin of 5 pixels, cut off at the slide's edge. The `_x<x1>_y<y1>` of a crop's name
  is the box's corner, not the window's, so the window's place is read from the manifest and not from the name.

Plane k of the array is the crop that is k-th among the members `params.glob` matches, sorted by name as
strings: the planes of `jpeg-png-zip-sizes-glob-i565` with the same urls, glob and canvas, which reads the
crops themselves. On it, the mask of the crop's grain is cut to the crop's window and put where that snippet
puts the crop: rows `(H - h) // 2` to `+ h`, columns `(W - w) // 2` to `+ w` of a canvas of H x W.

Nothing about the pairing is assumed. For every plane that is read the snippet checks, and raises otherwise,
that the crop has one row in its slide's manifest whose box corner and size are those of the name, that row
`<grain>` of the HDF5 tables has the manifest row's box and top left corner (so the number in the name is the
mask's index), that the window holds the box, and that the mask it cut, placed by `topleft` as (x, y), is
nonzero in exactly the columns x1 to x2 and rows y1 to y2 of the box (which a `topleft` read as (y, x), or
another grain's mask, does not give).
"""
import csv
import io as stdio
import re
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

CROPS = "pollen_grain_crops"            # the folder of the crop folders: <CROPS>/<origin>/<slide>/
MASKS = "filtered_detections"           # beside it, the folder of the HDF5 files: <MASKS>/<origin>/<slide>_filtered.h5
CROP = re.compile(r"(?P<grain>\d+)_x(?P<x>\d+)_y(?P<y>\d+)_w(?P<w>\d+)_h(?P<h>\d+)\.png")   # after "<slide>_"
KEYS = ("results/mask", "results/bbox", "results/topleft")
COLUMNS = ("filename", "bbox_x1", "bbox_y1", "bbox_x2", "bbox_y2", "crop_x0", "crop_y0", "crop_w", "crop_h",
           "wsi_topleft_x", "wsi_topleft_y")
LISTED = 12         # folders, files or datasets an error lists
OPEN_SLIDES = 3     # slides whose manifest and HDF5 file are kept open

Slide = tuple[str, str, str, str]       # (zip url, crop folder, manifest member, HDF5 member)


class _Tables:
    """One slide's manifest rows by file name and its HDF5 file."""

    def __init__(self, slide: Slide, io: IO) -> None:
        url, folder, manifest, masks = slide
        self.manifest, self.masks = f"{url}::{manifest}", f"{url}::{masks}"
        text = io.fetch(self.manifest).read_text(encoding="utf-8-sig")
        table = csv.reader(stdio.StringIO(text, newline=""))
        header = [c.strip() for c in next(table, [])]
        if len(set(header)) != len(header) or not set(COLUMNS) <= set(header):
            raise ValueError(f"{self.manifest}: the manifest needs the columns {', '.join(COLUMNS)}, each once, "
                             f"and its header has: {', '.join(header) or '(none)'}")
        at = [header.index(c) for c in COLUMNS]
        self.rows: dict[str, tuple[int, ...] | None] = {}       # file name -> the ten numbers; None: two rows
        for line, row in enumerate(table, 2):
            if not row:
                continue
            try:
                name, numbers = row[at[0]], tuple(int(row[i]) for i in at[1:])
            except (IndexError, ValueError):
                raise ValueError(f"{self.manifest}, line {line}: not a file name and ten whole numbers in the "
                                 f"columns {', '.join(COLUMNS)}: {row[:len(header)]}") from None
            self.rows[name] = None if name in self.rows else numbers
        try:
            self.file = h5py.File(io.open(self.masks), "r")
        except NeedsFetch:                                      # a deflated member: the slide's file, whole
            self.file = h5py.File(io.fetch(self.masks), "r")
        try:
            sets = [self.file.get(k) for k in KEYS]
            if not all(isinstance(d, h5py.Dataset) for d in sets):
                raise ValueError(f"{self.masks}: no datasets {', '.join(KEYS)}; the file holds: {_offers(self.file)}")
            self.mask, bbox, topleft = sets
            n = self.mask.shape[0] if self.mask.ndim == 3 else -1
            if (self.mask.dtype.kind not in "bui" or bbox.dtype.kind not in "ui" or topleft.dtype.kind not in "ui"
                    or bbox.shape != (n, 4) or topleft.shape != (n, 2)):
                raise ValueError(f"{self.masks}: {KEYS[0]} must be N x M x M of an integer type with {KEYS[1]} "
                                 f"N x 4 and {KEYS[2]} N x 2 of whole numbers; the file holds: {_offers(self.file)}")
            self.bbox, self.topleft = np.asarray(bbox[()], np.int64), np.asarray(topleft[()], np.int64)
        except Exception:
            self.file.close()
            raise


def _offers(f: h5py.File) -> str:
    found: list[str] = []
    f.visititems(lambda name, node: found.append(f"{name} {node.shape} {node.dtype}")
                 if isinstance(node, h5py.Dataset) else None)
    more = f"; and {len(found) - LISTED} more" if len(found) > LISTED else ""
    return "; ".join(found[:LISTED]) + more if found else "no dataset"


class _Masks:
    access = "plane"            # a mask is read for its crop's window whatever the box, as a crop is decoded whole
    voxel_size_nm = None        # the files state none; the pixel size differs from slide to slide
    axes = "zyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, slides: list[Slide], names: list[str], crops: np.ndarray, canvas: tuple[int, int]):
        self._io = io
        self._slides = slides
        self._names = names         # plane -> member name
        self._crops = crops         # plane -> slide index, grain, x1, y1, w, h as the name states them
        self._canvas = canvas
        self.shape = (len(names), *canvas)
        self._open: OrderedDict[int, _Tables] = OrderedDict()
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._names))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[z]]
        if not planes:
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _tables(self, s: int) -> _Tables:
        if s in self._open:
            self._open.move_to_end(s)
        else:
            self._open[s] = _Tables(self._slides[s], self._io)
            if len(self._open) > OPEN_SLIDES:
                self._open.popitem(last=False)[1].file.close()
        return self._open[s]

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            s, grain, x, y, w, h = (int(v) for v in self._crops[k])
            t = self._tables(s)
            name = f"{self._slides[s][0]}::{self._names[k]}"
            row = t.rows.get(self._names[k].rpartition("/")[2], ())
            if not row:
                raise ValueError(f"{name}: {t.manifest} has {'two rows' if row is None else 'no row'} with this "
                                 f"file name (it has {len(t.rows)} file names), so the crop's window in the slide "
                                 "is not known")
            x1, y1, x2, y2, x0, y0, cw, ch, left, top = row
            if (x1, y1, cw, ch) != (x, y, w, h):
                raise ValueError(f"{name}: the name states box corner ({x}, {y}) and size {w}x{h} (width x height) "
                                 f"and its row of {t.manifest} states bbox_x1, bbox_y1 ({x1}, {y1}) and crop_w x "
                                 f"crop_h {cw}x{ch}")
            n, m_rows, m_cols = t.mask.shape
            if grain >= n:
                raise ValueError(f"{name}: grain {grain} of the name, and {t.masks} holds {n} masks (0 to {n - 1})")
            if t.bbox[grain].tolist() != [x1, y1, x2, y2] or t.topleft[grain].tolist() != [left, top]:
                raise ValueError(f"{name}: row {grain} of {t.masks} has bbox {t.bbox[grain].tolist()} and topleft "
                                 f"{t.topleft[grain].tolist()} where the crop's row of {t.manifest} has bbox "
                                 f"{[x1, y1, x2, y2]} and wsi_topleft {[left, top]}: the number in the crop's name "
                                 "is not the index of its mask here")
            if not (x0 <= x1 <= x2 < x0 + w and y0 <= y1 <= y2 < y0 + h):
                raise ValueError(f"{name}: the crop's window (crop_x0, crop_y0 ({x0}, {y0}), {w}x{h}) does not hold "
                                 f"its box {[x1, y1, x2, y2]}")
            # the crop's window [y0, y0 + h) x [x0, x0 + w) of the slide, within the mask's [top, top + M) x [left, ..)
            ra, rb = max(y0, top), min(y0 + h, top + m_rows)
            ca, cb = max(x0, left), min(x0 + w, left + m_cols)
            crop = np.zeros((h, w), self.dtype)
            if ra < rb and ca < cb:
                crop[ra - y0:rb - y0, ca - x0:cb - x0] = t.mask[grain, ra - top:rb - top, ca - left:cb - left] != 0
            rows, cols = np.flatnonzero(crop.any(axis=1)), np.flatnonzero(crop.any(axis=0))
            found = [x0 + int(cols[0]), y0 + int(rows[0]), x0 + int(cols[-1]), y0 + int(rows[-1])] if rows.size else []
            if found != [x1, y1, x2, y2]:
                raise ValueError(f"{name}: mask {grain} of {t.masks}, placed with topleft {[left, top]} as (x, y), is "
                                 f"nonzero in {found or 'no pixel'} ([x1, y1, x2, y2]) of the crop's window where "
                                 f"its bbox is {[x1, y1, x2, y2]}: the mask is not this crop's grain, or topleft "
                                 "is not (x, y) here")
            (H, W) = self._canvas
            plane = np.zeros((H, W), self.dtype)
            plane[(H - h) // 2:(H - h) // 2 + h, (W - w) // 2:(W - w) // 2 + w] = crop
            self._last = (k, plane)
        return self._last[1]


def _folders(url: str, names: list[str]) -> str:
    """What a zip offers a glob: its folders of crops with the number of crops in each."""
    found = Counter(n.rpartition("/")[0] for n in names if _crop(n) is not None)
    if not found:
        return (f"{url} holds no crop this snippet reads (<root>/{CROPS}/<origin>/<slide>/<slide>_<grain>_x<x1>_"
                f"y<y1>_w<w>_h<h>.png) among its {len(names)} members")
    order = sorted(found)
    return (f"{url} holds {sum(found.values())} crops in {len(found)} folders, each folder one slide: "
            + "; ".join(f"{d}/ ({found[d]})" for d in order[:LISTED])
            + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else ""))


def _crop(name: str) -> tuple[str, str, tuple[int, ...]] | None:
    """(folder, slide, (grain, x1, y1, w, h)) of a member that is a crop of a slide folder, else None."""
    folder, _, file = name.rpartition("/")
    parts = folder.split("/")
    if len(parts) < 3 or parts[-3] != CROPS or not file.startswith(parts[-1] + "_"):
        return None
    m = CROP.fullmatch(file[len(parts[-1]) + 1:])
    return (folder, parts[-1], tuple(int(m[g]) for g in ("grain", "x", "y", "w", "h"))) if m else None


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as '<folder>/*.png', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the zip that holds the crops and the HDF5 files, each zip once")
    slides: list[Slide] = []
    index: dict[tuple[str, str], int] = {}
    names: list[str] = []
    crops: list[tuple[int, ...]] = []
    for url in src.urls:
        if "::" in url[url.find("://") + 3:]:
            raise ValueError(f"{url}: a url names the zip (no '::'); the pattern for the crops inside it goes in "
                             "params.glob, the same pattern as the raw's")
        members = io.list(url)
        matched = sorted(n for n in members if not n.endswith("/") and fnmatchcase(n, glob or ""))
        if not matched:
            what = f"no member of {url} matches {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob the pattern of the raw's crops, such as '<folder>/*.png' "
                             f"for one slide. {_folders(url, members)}")
        have = set(members)
        for n in matched:
            crop = _crop(n)
            if crop is None:
                raise ValueError(f"params.glob {glob!r} matches {url}::{n}, which is not a crop (<root>/{CROPS}/"
                                 "<origin>/<slide>/<slide>_<grain>_x<x1>_y<y1>_w<w>_h<h>.png); every match is a "
                                 f"plane, so end the pattern '.png' and anchor it at the crops' folder. "
                                 f"{_folders(url, members)}")
            folder, slide, numbers = crop
            if (url, folder) not in index:
                root, origin = folder.split("/")[:-3], folder.split("/")[-2]
                manifest = f"{folder}/{slide}_manifest.csv"
                masks = "/".join([*root, MASKS, origin, f"{slide}_filtered.h5"])
                for member, what in ((manifest, "manifest"), (masks, "HDF5 file of masks")):
                    if member not in have:
                        near = sorted(m for m in members if m.endswith(member.rpartition(".")[2])
                                      and m.startswith(member.rpartition("/")[0] + "/"))
                        raise ValueError(f"{url} has no member {member}, the {what} of the crops in {folder}/; "
                                         f"beside where it is looked for there are: "
                                         f"{', '.join(near[:LISTED]) or 'no such files'}"
                                         + (f" and {len(near) - LISTED} more" if len(near) > LISTED else ""))
                index[url, folder] = len(slides)
                slides.append((url, folder, manifest, masks))
            names.append(n)
            crops.append((index[url, folder], *numbers))
    table = np.array(crops, np.int64)
    tallest, widest = int(table[:, 5].argmax()), int(table[:, 4].argmax())
    need = [int(table[tallest, 5]), int(table[widest, 4])]
    offered = (f"the {len(names)} crops matched state {len(np.unique(table[:, 4:6], axis=0))} different sizes in "
               f"their names; the largest height is {need[0]} ({names[tallest].rpartition('/')[2]}) and the "
               f"largest width {need[1]} ({names[widest].rpartition('/')[2]}), so the canvas that holds them all "
               f"is {need}, of which "
               f"{1 - float((table[:, 4] * table[:, 5]).sum()) / (len(names) * need[0] * need[1]):.0%} would be fill")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {offered}. Give the label the canvas the raw has")
    if canvas[0] < need[0] or canvas[1] < need[1]:
        raise ValueError(f"params.canvas {canvas} does not hold every crop: {offered}. Nothing is cropped; give "
                         "the raw and the label that canvas")
    return _Masks(io, slides, names, table, (canvas[0], canvas[1]))
