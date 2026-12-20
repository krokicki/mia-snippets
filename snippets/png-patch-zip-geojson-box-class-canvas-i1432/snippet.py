"""Patches cut from slides, PNG members of one zip named `<folder>/<class>/<folder>_<x>_<y>.png`, with the rectangle
each was cut along in a second zip of GeoJSON files, one `<folder>.geojson` per slide: one patch per z plane, as the
picture (`read: image`, zcyx uint8, c = R, G, B) or as its class (`read: class`, zyx uint8: the id `classes` gives
the patch's class folder on the pixels the patch occupies, 0 around them).

The patches differ in height and width and an array has one shape, so every plane is `params.canvas` (height,
width): a patch sits unchanged in the centre of its plane and the rest of the plane is fill. Nothing is cropped or
resampled.

`open_array` reads the directory of the patch zip and the GeoJSON zip whole, and no PNG: a patch's height and width
are the sides, rounded down, of its rectangle: the one whose smallest corner, rounded down, is the (x, y) of the
patch's name. So the
patches are divided into arrays with tight canvases by their size (`min_side`, `max_side`) at no cost, and a binding
without `canvas` is answered with the canvases to choose from. A read of the picture takes the member in one
`io.fetch` and raises when the PNG's own header gives another size than the rectangle; a read of the class touches
no file.
"""
import json
import math
import re
import struct
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
NAME = re.compile(r"(?:.*/)?([^/]+)/([^/]+)/([^/]+)_(\d+)_(\d+)\.png")    # folder, class, folder again, x, y
LADDER = 256                # the longer sides an error divides the patches at are this, doubled
LISTED = 8                  # names an error lists

Corner = tuple[int, int]    # x, y: the smallest corner of a rectangle, rounded down, as a patch's name writes it


class Box(NamedTuple):
    height: int
    width: int
    name: object            # properties.classification.name
    said: str               # the rectangle as its file writes it, for an error


class Picture(NamedTuple):
    member: str             # its name in the zip
    folder: str             # the slide
    cls: str                # the class folder
    corner: Corner

    @property
    def base(self) -> str:
        return self.member.rpartition("/")[2]


class Patch(NamedTuple):
    picture: Picture
    box: Box

    @property
    def side(self) -> int:
        return max(self.box.height, self.box.width)


def _files(n: int, what: str = "patch") -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}{'es' if what.endswith(('x', 'ch')) else 's'}"


def _some(names: list[str]) -> str:
    more = f" and {len(names) - LISTED} more" if len(names) > LISTED else ""
    return ", ".join(names[:LISTED]) + more


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _rectangle(feature: object) -> tuple[float, float, float, float] | str:
    """x0, y0, x1, y1 of a feature that is one axis-aligned rectangle, else what it is instead."""
    geometry = feature.get("geometry") if isinstance(feature, dict) else None
    if not isinstance(geometry, dict):
        return "no geometry"
    rings = geometry.get("coordinates")
    if geometry.get("type") != "Polygon" or not isinstance(rings, list) or len(rings) != 1 \
            or not isinstance(rings[0], list):
        n = len(rings) if isinstance(rings, list) else 0
        return f"a {str(geometry.get('type'))[:40]} of {n} part{'s'[:n != 1]}"
    ring = rings[0]
    points = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    if not all(isinstance(p, list) and len(p) >= 2 and _number(p[0]) and _number(p[1]) for p in points):
        return "a polygon whose points are not pairs of numbers"
    xs, ys = sorted({p[0] for p in points}), sorted({p[1] for p in points})
    if len(points) != 4 or len(xs) != 2 or len(ys) != 2 or len({(p[0], p[1]) for p in points}) != 4:
        return f"a polygon of {len(points)} points that is not a rectangle along the axes"
    return xs[0], ys[0], xs[1], ys[1]


def _boxes(path: Path, url: str) -> dict[str, tuple[str, dict[Corner, Box]]]:
    """The rectangles of every GeoJSON file of the zip: file name without folder and `.geojson` -> (member name,
    rectangles by smallest corner rounded down)."""
    found: dict[str, tuple[str, dict[Corner, Box]]] = {}
    try:
        archive = ZipFile(path)
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e})") from None
    with archive:
        for info in archive.infolist():
            member = info.filename
            if info.is_dir() or not member.lower().endswith(".geojson"):
                continue
            stem = member.rpartition("/")[2][:-len(".geojson")]
            if stem in found:
                raise ValueError(f"{url} holds two GeoJSON files named {stem}: {found[stem][0]} and {member}; which "
                                 "is the slide's cannot be told")
            try:
                doc = json.loads(archive.read(info))
            except ValueError as e:
                raise ValueError(f"{url}::{member} is not JSON ({e})") from None
            features = doc.get("features") if isinstance(doc, dict) else doc
            if not isinstance(features, list):
                raise ValueError(f"{url}::{member} is not a GeoJSON FeatureCollection or a list of features")
            boxes: dict[Corner, Box] = {}
            for k, feature in enumerate(features):
                r = _rectangle(feature)
                if isinstance(r, str):
                    raise ValueError(f"{url}::{member}: feature {k} is {r}; this snippet reads files in which every "
                                     "feature is the rectangle of one patch")
                x0, y0, x1, y1 = r
                corner = (math.floor(x0), math.floor(y0))
                said = f"({x0:g}, {y0:g}) to ({x1:g}, {y1:g})"
                if corner in boxes:
                    raise ValueError(f"{url}::{member}: features {boxes[corner].said} and {said} have the same "
                                     f"smallest corner {corner} once rounded down, so a patch named after it could "
                                     "be either")
                properties = feature.get("properties")
                classification = properties.get("classification") if isinstance(properties, dict) else None
                name = classification.get("name") if isinstance(classification, dict) else None
                # A patch starts at the smallest corner rounded down and is as many whole pixels high and wide as
                # the rectangle's sides rounded down: what the PNGs of the rectangles with a fractional corner hold
                height, width = math.floor(y1 - y0), math.floor(x1 - x0)
                if height < 1 or width < 1:
                    raise ValueError(f"{url}::{member}: feature {k}, {said}, is under one pixel high or wide")
                boxes[corner] = Box(height, width, name, said)
            found[stem] = (member, boxes)
    return found


class _Planes:
    access = "plane"            # one file per z plane: any y/x region costs that whole patch
    voxel_size_nm = None        # neither the PNGs' pHYs chunks nor the GeoJSON say one
    dtype = np.dtype("uint8")

    def __init__(self, patches: list[Patch], canvas: tuple[int, int]):
        self._patches, self._canvas = patches, canvas
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built (the c planes of a patch share it)

    def _place(self, k: int) -> tuple[slice, slice]:
        """The rows and columns of its plane that patch k occupies: its centre."""
        (h, w), (H, W) = self._patches[k].box[:2], self._canvas
        return slice((H - h) // 2, (H - h) // 2 + h), slice((W - w) // 2, (W - w) // 2 + w)

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._patches))[z])[idx]       # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._patches))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Planes):
    axes = "zcyx"

    def __init__(self, patches: list[Patch], canvas: tuple[int, int], io: IO, url: str, fill: int,
                 transparent: str | None):
        super().__init__(patches, canvas)
        self._io, self._url, self._fill, self._transparent = io, url, fill, transparent
        self.shape = (len(patches), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        """Patch k in the centre of a canvas of fill, (3, Y, X)."""
        patch = self._patches[k]
        name = f"{self._url}::{patch.picture.member}"
        data = self._io.fetch(name).read_bytes()        # header and data in one request; length and CRC checked
        plane = np.full((3, *self._canvas), self._fill, np.uint8)
        rows, columns = self._place(k)
        plane[:, rows, columns] = _pixels(data, name, patch.box, self._transparent)
        return plane


class _Classes(_Planes):
    axes = "zyx"

    def __init__(self, patches: list[Patch], canvas: tuple[int, int], ids: dict[str, int]):
        super().__init__(patches, canvas)
        self._ids = ids
        self.shape = (len(patches), *canvas)

    def _build(self, k: int) -> np.ndarray:
        """The class id of patch k on the pixels the patch occupies, 0 around them, (Y, X)."""
        plane = np.zeros(self._canvas, np.uint8)
        plane[self._place(k)] = self._ids[self._patches[k].picture.cls]
        return plane


def _colours(rgb: np.ndarray) -> str:
    """The colours of the pixels given, (n, 3), the most frequent first."""
    values, counts = np.unique(rgb, axis=0, return_counts=True)
    top = np.argsort(-counts, kind="stable")[:3]
    said = ", ".join(f"({', '.join(str(int(v)) for v in values[k])}) on {int(counts[k])}" for k in top)
    return said + (f" and {len(values) - len(top)} other colours" if len(values) > len(top) else "")


def _pixels(data: bytes, name: str, box: Box, transparent: str | None) -> np.ndarray:
    """The picture as (3, height, width) uint8, R, G, B as the file stores them, once its own header agrees with
    the rectangle the array's shape was taken from."""
    if len(data) < PNG_HEAD or data[:8] != PNG_MAGIC or data[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r})")
    w, h, bits, colour = struct.unpack(">IIBB", data[16:PNG_HEAD])
    if (h, w) != (box.height, box.width):
        raise ValueError(f"{name} is {h}x{w} (height x width) by its PNG header, but its rectangle {box.said} gives "
                         f"{box.height}x{box.width}, the size its plane was laid out for; not read. The snippet "
                         "takes a patch to be as high and as wide as its rectangle's sides rounded down, which "
                         "does not hold for this one")
    if colour not in (2, 6) or bits != 8:
        raise ValueError(f"{name} is a PNG of {COLOURS.get(colour, f'colour type {colour}')} of {bits} bits a "
                         "sample; this snippet reads RGB of 8 bits, with alpha or without (colour types 6 and 2)")
    img = np.asarray(imagecodecs.png_decode(data))
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[:2] != (h, w) or img.shape[2] not in (3, 4):
        raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the 8 bit colour picture of {h}x{w} "
                         "that its header says; not read")
    rgb = img[..., :3]
    if img.shape[2] == 4:       # alpha: the fourth sample, or what a tRNS chunk gives one RGB colour
        alpha = img[..., 3]
        clear = alpha == 0
        if transparent is None and not (alpha == 255).all():
            soft = int(((alpha > 0) & (alpha < 255)).sum())
            under = f"; under alpha 0 the file stores the colours {_colours(rgb[clear])}" if clear.any() else ""
            raise ValueError(
                f"{name} has transparent pixels: of {h}x{w} pixels {int(clear.sum())} have alpha 0 and {soft} an "
                f"alpha of 1 to 254{under}. params.transparent says what the array holds: 'zero' reads R, G, B as 0 "
                "where alpha is 0, 'keep' reads the colour the file stores there; a pixel of alpha 1 to 254 keeps "
                "its stored colour either way")
        if transparent == "zero" and clear.any():
            rgb = np.where(clear[..., None], np.uint8(0), rgb)
    return np.moveaxis(rgb, 2, 0)


def _spread(values: list[int]) -> str:
    v = sorted(values)
    at = [v[max(0, -(-len(v) * q // 100) - 1)] for q in (50, 90, 99)]
    return f"{v[0]} to {v[-1]} (half up to {at[0]}, 90% up to {at[1]}, 99% up to {at[2]})"


def _canvas(patches: list[Patch]) -> tuple[int, int]:
    return max(p.box.height for p in patches), max(p.box.width for p in patches)


def _fill_share(patches: list[Patch], canvas: tuple[int, int]) -> int:
    held = sum(p.box.height * p.box.width for p in patches)
    return round(100 * (1 - held / (canvas[0] * canvas[1] * len(patches))))


def _sizes(patches: list[Patch], chosen: str) -> str:
    """What a canvas is chosen from, the answer first: the canvas that holds every patch of the array and its share
    of fill, the spread of the heights and widths, and the same canvas for the patches of each class of longer side.
    All of it from the rectangles: no PNG is read."""
    canvas = _canvas(patches)
    tall = max(patches, key=lambda p: p.box.height)
    wide = max(patches, key=lambda p: p.box.width)
    edge, classes = LADDER, []
    while edge // 2 > min(p.side for p in patches):
        edge //= 2
    low = 0
    while low <= max(p.side for p in patches):
        inside = [p for p in patches if low <= p.side < edge]
        if inside:
            box = _canvas(inside)
            classes.append(f"{'min_side ' + str(low) + ', ' if low else ''}max_side {edge}: {_files(len(inside))}, "
                           f"canvas [{box[0]}, {box[1]}], {_fill_share(inside, box)}% fill")
        low, edge = edge, edge * 2
    return (f"canvas: [{canvas[0]}, {canvas[1]}] is the smallest that holds the {_files(len(patches))} {chosen}, "
            f"and {_fill_share(patches, canvas)}% of such an array would be fill; heights "
            f"{_spread([p.box.height for p in patches])}, widths {_spread([p.box.width for p in patches])}, taken "
            f"from the rectangles, no PNG read; the tallest is {tall.picture.member} "
            f"({tall.box.height}x{tall.box.width}), the widest {wide.picture.member} "
            f"({wide.box.height}x{wide.box.width}). An array whose planes are mostly fill gives crops without a "
            "patch; to divide the patches into arrays with tighter canvases, bind several with params.min_side and "
            "params.max_side, the longer side of a patch in pixels (min_side <= longer side < max_side; any edges "
            "may be chosen, and a binding with them and without canvas is answered with their canvas). By longer "
            "side: " + "; ".join(classes))


def _zips(src: Source, io: IO) -> tuple[str, list[str], str]:
    """The zip of the patches with its member names, and the zip of the GeoJSON files: told apart by what they hold."""
    pictures: list[tuple[str, list[str]]] = []
    outlines: list[str] = []
    for url in src.urls:
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names a zip; the pattern for the patches inside it goes in params.glob")
        names = [n for n in io.list(url) if not n.endswith("/")]
        if any(n.lower().endswith(".geojson") for n in names):
            outlines.append(url)
        else:
            pictures.append((url, names))
    if len(pictures) != 1 or len(outlines) != 1:
        raise ValueError(
            "the urls must name two zips, the one that holds the patches (PNG members named "
            "<folder>/<class>/<folder>_<x>_<y>.png) and the one that holds their rectangles (<folder>.geojson "
            f"members), in any order; of the {len(src.urls)} given, {len(outlines)} hold .geojson members "
            f"({', '.join(outlines) or 'none'}) and {len(pictures)} do not "
            f"({', '.join(url for url, _ in pictures) or 'none'})")
    return pictures[0][0], pictures[0][1], outlines[0]


def _match(pictures: list[Picture], found: dict[str, tuple[str, dict[Corner, Box]]], other: dict[str, str],
           want: tuple[int, int], urls: tuple[str, str]) -> list[Patch]:
    """Each picture with its rectangle, the pictures without one left out. Raises when the numbers of pictures
    without a rectangle and of rectangles without a picture are not `want`, or a class folder is not the
    rectangle's classification, and says what the two zips hold."""
    by_folder: dict[str, list[Picture]] = {}
    for picture in pictures:
        by_folder.setdefault(picture.folder, []).append(picture)
    for folder, stem in other.items():
        if folder not in by_folder or stem not in found:
            raise ValueError(
                f"params.geojson_for {{{folder!r}: {stem!r}}}: "
                + (f"{urls[0]} has no folder {folder!r} with patches" if folder not in by_folder
                   else f"{urls[1]} has no {stem}.geojson")
                + ". It maps a folder of patches to the GeoJSON file, named without folder and .geojson, that holds "
                "its rectangles, where the two names differ")
    taken: dict[str, str] = {}
    for folder in by_folder:
        stem = other.get(folder, folder)
        if stem in found:
            if stem in taken:
                raise ValueError(f"folders {taken[stem]!r} and {folder!r} would both take the rectangles of "
                                 f"{found[stem][0]} (params.geojson_for); a GeoJSON file is one slide's")
            taken[stem] = folder
    patches: list[Patch] = []
    bare: list[Picture] = []
    used: set[tuple[str, Corner]] = set()
    for picture in pictures:
        stem = other.get(picture.folder, picture.folder)
        box = found[stem][1].get(picture.corner) if stem in found else None
        if box is None:
            bare.append(picture)
        else:
            used.add((stem, picture.corner))
            patches.append(Patch(picture, box))
    unused = [f"{member} {box.said}" for stem, (member, boxes) in sorted(found.items())
              for corner, box in boxes.items() if (stem, corner) not in used]
    differ = [f"{p.picture.member} (rectangle: {str(p.box.name)[:40]!r})" for p in patches
              if p.box.name != p.picture.cls]
    total = sum(len(boxes) for _, boxes in found.values())
    state = (f"{urls[0]} holds {_files(len(pictures))} in {_files(len(by_folder), 'folder')} and {urls[1]} "
             f"{_files(total, 'rectangle')} in {_files(len(found), 'GeoJSON file')}, {len(taken)} of them named as "
             f"a folder of patches (or given by params.geojson_for): {_files(len(bare))} have no rectangle whose "
             f"smallest corner, rounded down, is the x and y of the patch's name, and {_files(len(unused), 'rectangle')} "
             "have no patch")
    if differ:
        raise ValueError(
            f"{len(differ)} of {_files(len(patches))} lie in a class folder that is not the "
            f"properties.classification.name of their rectangle: {_some(differ)}. Which of the two is the patch's "
            f"class the files do not say, and this snippet reads none of them. {state}")
    if (len(bare), len(unused)) != want:
        hints = []
        for folder in sorted({p.folder for p in bare if other.get(p.folder, p.folder) not in found}):
            corners = {p.corner for p in by_folder[folder]}
            for stem, (member, boxes) in sorted(found.items()):
                if stem not in taken and corners <= set(boxes):
                    hints.append(f"folder {folder!r} has no {folder}.geojson, and {member}, which no folder takes, "
                                 f"holds a rectangle at the corner of each of its {_files(len(corners))} (of "
                                 f"{_files(len(boxes), 'rectangle')}): params.geojson_for {{{folder!r}: {stem!r}}} "
                                 "reads them as that folder's")
        raise ValueError(
            f"{state}; the binding says {want[0]} and {want[1]} (params.patches_without_box and "
            "params.boxes_without_patch, 0 unless given). A patch without a rectangle has no known size and is in "
            "no array, and a rectangle without a patch is not read: set the two numbers to say so, or name the "
            "GeoJSON file of a folder that is named otherwise with params.geojson_for. "
            + (f"Patches without a rectangle: {_some([p.member for p in bare])}. " if bare else "")
            + (f"Rectangles without a patch: {_some(unused)}. " if unused else "")
            + " ".join(hints))
    return patches


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read, glob, canvas, low, high = (p.get(k) for k in ("read", "glob", "canvas", "min_side", "max_side"))
    count, transparent, fill, ids = p.get("count"), p.get("transparent"), p.get("fill"), p.get("classes")
    other = p.get("geojson_for", {})
    want = (p.get("patches_without_box", 0), p.get("boxes_without_patch", 0))
    if read not in ("image", "class"):
        raise ValueError(f"params.read must be 'image' (the patches, zcyx uint8 with R, G, B along c: a raw) or "
                         f"'class' (the class of each patch on the pixels it occupies, zyx uint8: a semantic "
                         f"label), got {read!r}")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a pattern over member names such as 'patches/*/*/*.png', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    for key, value in (("min_side", low), ("max_side", high)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number of pixels, got {value!r}")
    if low is not None and high is not None and low >= high:
        raise ValueError(f"params.min_side {low} must be under params.max_side {high}: a patch is in the array when "
                         "min_side <= the longer of its height and width < max_side")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    for key, value in zip(("patches_without_box", "boxes_without_patch"), want):
        if not _whole(value, 0):
            raise ValueError(f"params.{key} must be a whole number, got {value!r}")
    if not isinstance(other, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in other.items()):
        raise ValueError("params.geojson_for must map a folder of patches to the name of its GeoJSON file without "
                         f"folder and .geojson, e.g. {{'11B2235241P': '11B2235251P'}}, got {other!r}")
    if read == "image":
        if ids is not None:
            raise ValueError("params.classes belongs to the array bound with read 'class', not to the pictures")
        if transparent not in (None, "zero", "keep"):
            raise ValueError(f"params.transparent must be 'zero' (R, G, B read as 0 where alpha is 0) or 'keep' "
                             f"(the stored colour is read), got {transparent!r}")
        if fill is not None and (not _whole(fill, 0) or fill > 255):
            raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    elif transparent is not None or fill is not None:
        raise ValueError("params.transparent and params.fill belong to the array bound with read 'image'; around "
                         "a patch a class plane is 0")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls must name each zip once")
    url, names, outlines = _zips(src, io)

    pictures: list[Picture] = []
    for name in sorted(names):
        m = NAME.fullmatch(name)
        if m and m[1] == m[3]:
            pictures.append(Picture(name, m[1], m[2], (int(m[4]), int(m[5]))))
        elif fnmatchcase(name, glob or "*.png"):
            raise ValueError(f"{url}::{name}"
                             + (f", which params.glob {glob!r} matches," if glob else "")
                             + " is not named <folder>/<class>/<folder>_<x>_<y>.png, x and y the whole numbers of "
                             "the smallest corner of its rectangle; this snippet finds a patch's rectangle by "
                             "that name" + ("" if glob else ". params.glob chooses among the members"))
    if not pictures:
        raise ValueError(f"{url} holds no member named <folder>/<class>/<folder>_<x>_<y>.png among its "
                         f"{len(names)} (e.g. {names[0] if names else 'none'})")
    patches = _match(pictures, _boxes(io.fetch(outlines), outlines), other, want, (url, outlines))

    chosen = "with a rectangle"
    if glob is not None:
        patches = [patch for patch in patches if fnmatchcase(patch.picture.member, glob)]
        if not patches:
            folders = sorted({p.member.rsplit("/", 3)[0] + "/" for p in pictures})
            raise ValueError(f"params.glob {glob!r} matches no patch that has a rectangle (`*` also crosses `/`). "
                             f"{url} holds {_files(len(pictures))} in {_files(len({p.folder for p in pictures}), 'folder')}"
                             f" under {_some(folders)}, e.g. {pictures[0].member}")
        chosen += f" that params.glob {glob!r} matches"
    if low is not None or high is not None:
        sides = [patch.side for patch in patches]
        patches = [patch for patch in patches
                   if (low is None or patch.side >= low) and (high is None or patch.side < high)]
        within = (f"whose longer side is {low} pixels or more" if high is None
                  else f"whose longer side is {low or 0} to under {high} pixels")
        if not patches:
            raise ValueError(f"no patch {chosen} is one {within}: the longer sides of the {_files(len(sides))} "
                             f"are {_spread(sides)}")
        chosen += f" and {within}"
    if count is not None and count != len(patches):
        raise ValueError(f"params.count is {count}, but the array has {_files(len(patches))}: the ones {chosen}")
    if canvas is None:
        raise ValueError(f"params.canvas is missing ([height, width] of every plane). {_sizes(patches, chosen)}")
    large = [f"{patch.picture.member} ({patch.box.height}x{patch.box.width})" for patch in patches
             if patch.box.height > canvas[0] or patch.box.width > canvas[1]]
    if large:
        smallest = _canvas(patches)
        raise ValueError(f"{_files(len(large))} of the array's {len(patches)} do not fit params.canvas "
                         f"{canvas[0]}x{canvas[1]} (height x width): {_some(large)}. Nothing is cropped; the "
                         f"smallest canvas that holds them all is [{smallest[0]}, {smallest[1]}]")
    if read == "image":
        return _Images(patches, (canvas[0], canvas[1]), io, url, fill or 0, transparent)

    folders: dict[str, int] = {}
    for picture in pictures:    # every class folder of the zip, so that the arrays of one dataset share a mapping
        folders[picture.cls] = folders.get(picture.cls, 0) + 1
    offered = ", ".join(f"{name!r} ({_files(n)})" for name, n in sorted(folders.items()))
    if not isinstance(ids, dict) or not all(isinstance(k, str) and _whole(v, 1) and v <= 255 for k, v in ids.items()):
        raise ValueError(f"params.classes is needed, class folder -> class id, a whole number from 1 to 255 (0 is "
                         f"the fill around a patch), e.g. {{{', '.join(f'{name}: {k}' for k, name in enumerate(sorted(folders), 1))}}} "
                         f"(the ids are the binding's choice, by the record's class order), got {ids!r}. The class "
                         f"folders of {url}: {offered}")
    missing = sorted({patch.picture.cls for patch in patches} - set(ids))
    if missing:
        raise ValueError(f"params.classes gives no id to the class folder{'s'[:len(missing) != 1]} "
                         f"{', '.join(map(repr, missing))} of the array's patches. The class folders of {url}: "
                         f"{offered}")
    return _Classes(patches, (canvas[0], canvas[1]), {k: int(v) for k, v in ids.items()})
