"""ImageJ TIFF files of a zip, each with its own one-image COCO JSON beside it (`a/x-001.tif` and
`a/x-001.json`), as one array: one file per z plane, the channels of a file as the c axis (`zcyx`), or, with
`categories`, the polygons of those categories as instance ids on the same planes (`zyx`).

Only the TIFFs that have a JSON of the same name are read, in name order, the same for both forms. The files of
such a set differ in height and width, in their number of channels, and some are z stacks or time series, so the
first IFD of every TIFF and every JSON is read at open: the files of an array are then chosen by `size` and
`channels`, or laid on a `canvas`, and an error states what the files are, with the number of files of each kind.
"""
import json
import re
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 1 << 20              # bytes of a TIFF inflated at open: ImageJ writes the first IFD and its description first
SHOWN = 12                  # kinds of file, or names, quoted in an error
UNITS = {"micron": 1e3, "um": 1e3, "µm": 1e3, "nm": 1.0, "mm": 1e6}    # ImageJ's `unit`, in nm
Region = dict[str, int | slice]


class _File(NamedTuple):
    """One TIFF and what its first IFD and its JSON state."""
    zip: "_Zip"
    tif: str
    json: str
    height: int
    width: int
    channels: int
    slices: int             # z planes per channel
    frames: int             # time points
    dtype: str
    nm: tuple[float, float] | None      # (y, x) pixel size in nm, when the file states one in a unit known here
    doc: dict

    @property
    def name(self) -> str:
        return f"{self.zip.url}::{self.tif}"


class _Zip:
    """The members of one zip: of a zip staged whole (a plain zip url), or each through `io` on its own (a
    `<zip>::<glob>` url)."""

    def __init__(self, io: IO, url: str, whole: bool):
        self.url, self._io, self._zip = url, io, None
        if whole:
            try:
                self._zip = ZipFile(io.fetch(url))
            except BadZipFile as e:
                raise ValueError(f"{url} is not a zip ({e}): a url names the zip that holds the TIFF and JSON "
                                 "files, as <zip url> or <zip url>::<glob>") from None
        names = self._zip.namelist() if self._zip else io.list(url)
        self.names = sorted(n for n in names if not n.endswith("/"))

    def read(self, name: str, limit: int = -1) -> bytes:
        """The member's bytes, or its first `limit`."""
        if self._zip:
            with self._zip.open(name) as f:     # zipfile checks the CRC of a member read to its end
                return f.read(limit)
        try:
            f = self._io.open(f"{self.url}::{name}")
        except NeedsFetch:                      # a deflated member comes whole
            f = open(self._io.fetch(f"{self.url}::{name}"), "rb")
        with f:
            return f.read(limit)


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member pattern or None); the "::" is looked for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _stem(name: str) -> tuple[str, str]:
    stem, _, ext = name.rpartition(".")
    return stem, ext.lower()


def _unpadded(name: str) -> str:
    """The name with its runs of digits written without leading zeros."""
    return re.sub(r"0+(?=\d)", "", name)


def _pairs(z: _Zip, patterns: list[str]) -> list[tuple[str, str]]:
    """(TIFF, JSON) member names of the zip that share everything but the extension, sorted; with patterns, those
    of which the TIFF or the JSON matches one."""
    sidecar = [n for n in z.names if n.startswith("__MACOSX/") or n.rsplit("/", 1)[-1].startswith("._")]
    tifs: dict[str, str] = {}
    for n in sorted(set(z.names) - set(sidecar)):
        stem, ext = _stem(n)
        if ext in ("tif", "tiff"):
            if stem in tifs:
                raise ValueError(f"{z.url} holds both {tifs[stem]!r} and {n!r}: which of them {stem}.json describes "
                                 "is not said")
            tifs[stem] = n
    jsons = {_stem(n)[0]: n for n in z.names if _stem(n)[1] == "json" and n not in sidecar}
    both = sorted(set(tifs) & set(jsons))
    chosen = [s for s in both if not patterns or any(fnmatchcase(n, p) for p in patterns for n in (tifs[s], jsons[s]))]
    if not chosen:
        folders: dict[str, int] = {}
        for s in both:
            folders[s[:s.rfind("/") + 1]] = folders.get(s[:s.rfind("/") + 1], 0) + 1
        offer = "; ".join(f"{n} in {k or '(top level)'!r}" for k, n in sorted(folders.items())[:SHOWN])
        raise ValueError(
            f"no TIFF with a COCO .json of the same name in {z.url}" + (f" matches {patterns}" if patterns else "")
            + f": the zip holds {len(tifs)} .tif files and {len(jsons)} .json files, {len(both)} TIFFs with a JSON"
            + (f" ({offer})" if offer else ""))
    return [(tifs[s], jsons[s]) for s in chosen]


def _header(data: bytes) -> tuple[int, int, int, int, int, str, tuple[float, float] | None]:
    """(height, width, channels, slices, frames, dtype, pixel size) from the first IFD of an ImageJ TIFF, whose
    description states how its pages divide into channels, z planes and time points. ValueError says what else
    the bytes are (also when they are too few to tell)."""
    try:
        tif = tifffile.TiffFile(BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"not a TIFF ({e})") from None
    with tif:
        page = tif.pages.first
        said = dict(line.split("=", 1) for line in (page.description or "").splitlines() if "=" in line)
        if "ImageJ" not in said:
            raise ValueError("not an ImageJ TIFF (no ImageJ description in its first IFD): the number of channels, "
                             "z planes and time points of a file is taken from that description")
        if page.samplesperpixel != 1:
            raise ValueError(f"an ImageJ TIFF with {page.samplesperpixel} samples per pixel (an RGB picture); only "
                             "grey pages are read, the channels being pages")
        try:
            images, c, z, t = (int(said.get(k, 1)) for k in ("images", "channels", "slices", "frames"))
        except ValueError:
            raise ValueError(f"an ImageJ TIFF whose description does not give whole numbers: {said}") from None
        if c * z * t != images and c == z == t == 1:
            z = images                          # ImageJ reads a stack that names no axis as z planes
        if c * z * t != images or min(c, z, t) < 1:
            raise ValueError(f"an ImageJ TIFF stating images={images}, channels={c}, slices={z}, frames={t}")
        nm = None
        x, y = page.tags.get("XResolution"), page.tags.get("YResolution")
        if said.get("unit") in UNITS and x is not None and y is not None:
            (xn, xd), (yn, yd) = x.value, y.value   # pixels per unit, as a fraction
            if xn and yn:
                nm = (UNITS[said["unit"]] * yd / yn, UNITS[said["unit"]] * xd / xn)
        return page.imagelength, page.imagewidth, c, z, t, str(np.dtype(page.dtype)), nm


def _file(z: _Zip, tif: str, name: str) -> _File:
    """The TIFF's header, read from its first bytes (or from the whole file where those do not hold it), and its
    JSON, checked against it: one `images` entry that names this TIFF and states its height and width."""
    try:
        try:
            header = _header(z.read(tif, HEAD))
        except Exception:                       # the head may end before the first IFD or its description
            header = _header(z.read(tif))
    except ValueError as e:
        raise ValueError(f"{z.url}::{tif} is {e}") from None
    where = f"{z.url}::{name}"
    try:
        doc = json.loads(z.read(name))
    except ValueError as e:
        raise ValueError(f"{where} is not JSON ({e})") from None
    images = doc.get("images") if isinstance(doc, dict) else None
    if not (isinstance(images, list) and len(images) == 1 and isinstance(images[0], dict)):
        raise ValueError(f"{where} is not the COCO file of one image: `images` is "
                         f"{f'a list of {len(images)} entries' if isinstance(images, list) else type(images).__name__}"
                         "; this snippet reads one COCO file per TIFF, with one `images` entry")
    stated = (str(images[0].get("file_name")).rsplit("/", 1)[-1], images[0].get("height"), images[0].get("width"))
    if stated[1:] == (None, None) and not doc.get("annotations"):
        stated = (stated[0], header[0], header[1])      # a JSON without annotations may state no size: nothing is drawn
    # a JSON may number its image without the zeros of the file's name (x-1.tif for x-001.tif)
    if (_unpadded(stated[0]), *stated[1:]) != (_unpadded(tif.rsplit("/", 1)[-1]), header[0], header[1]):
        raise ValueError(f"{where} describes file_name {stated[0]!r} of height {stated[1]} and width {stated[2]}, "
                         f"but the TIFF beside it is {tif.rsplit('/', 1)[-1]!r} of height {header[0]} and width "
                         f"{header[1]}: its polygons are not on this image's grid")
    return _File(z, tif, name, *header, doc)


def _files(urls: tuple[str, ...], glob: str | None, io: IO) -> list[_File]:
    """Every TIFF with a JSON that the urls name: the zips in the order the urls first name them, the files of a
    zip by name."""
    asked: dict[tuple[str, bool], list[str]] = {}
    for url in urls:
        zip_url, pattern = _split(url)
        if pattern is not None and glob is not None:
            raise ValueError(f"params.glob is the pattern for a plain zip url; {url!r} carries its own behind '::'")
        asked.setdefault((zip_url, pattern is None), []).extend([p for p in (pattern, glob) if p is not None])
    if len({zip_url for zip_url, _ in asked}) < len(asked):
        raise ValueError("a zip is named both as <zip url> and as <zip url>::<glob>; name it one way")
    files: list[_File] = []
    for (zip_url, whole), patterns in asked.items():
        z = _Zip(io, zip_url, whole)
        files += [_file(z, tif, name) for tif, name in _pairs(z, patterns)]
    return files


def _kinds(files: list[_File]) -> str:
    """The files by height, width, channels, planes and dtype, with the number of files of each kind."""
    kinds: dict[tuple, list[str]] = {}
    for f in files:
        kinds.setdefault((f.height, f.width, f.channels, f.slices, f.frames, f.dtype), []).append(f.tif)
    by_channels: dict[int, int] = {}
    for f in files:
        by_channels[f.channels] = by_channels.get(f.channels, 0) + 1
    count = ", ".join(f"{n} with {c}" for c, n in sorted(by_channels.items())) + " channels: "
    parts = [f"{len(names)} of {h}x{w} with {c} channel{'s' * (c != 1)}" + f", {z} z planes" * (z > 1)
             + f", {t} time points" * (t > 1) + f", {dtype} (first {names[0]})"
             for (h, w, c, z, t, dtype), names in sorted(kinds.items())]
    return count * (len(by_channels) > 1) + "; ".join(parts[:SHOWN]) + \
        (f"; and {len(parts) - SHOWN} more kinds" if len(parts) > SHOWN else "")


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _choose(files: list[_File], params: dict) -> tuple[list[_File], tuple[int, int]]:
    """The files of the array and the (height, width) of its planes."""
    size, canvas, channels, stacks = (params.get(k) for k in ("size", "canvas", "channels", "stacks"))
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width] in pixels, got {value!r}")
    if size is not None and canvas is not None:
        raise ValueError("params.size chooses the files of one height and width and params.canvas lays files of "
                         "several on one plane; give one of them")
    if channels is not None and not (isinstance(channels, int) and not isinstance(channels, bool) and channels > 0):
        raise ValueError(f"params.channels must be a number of channels, got {channels!r}")
    if stacks not in (None, "skip"):
        raise ValueError(f"params.stacks must be 'skip', got {stacks!r}")
    every = f"the {len(files)} TIFFs with a JSON are (height x width): {_kinds(files)}"
    deep = [f for f in files if f.slices * f.frames > 1]
    if deep and stacks is None:
        raise ValueError(f"{len(deep)} of the {len(files)} TIFFs with a JSON hold several z planes or time points, "
                         f"and a COCO polygon names neither, so which page it was drawn on is not said: "
                         f"{_kinds(deep)}. `stacks: skip` leaves them out of the array; {every}")
    kept = [f for f in files if f.slices * f.frames == 1]
    for key, value, of in (("size", size, lambda f: [f.height, f.width]), ("channels", channels, lambda f: f.channels)):
        if value is not None:
            kept = [f for f in kept if of(f) == value]
            if not kept:
                raise ValueError(f"no file has {key} {value}; {every}")
    if len({f.channels for f in kept}) > 1 or len({f.dtype for f in kept}) > 1:
        raise ValueError("the files of one array need one number of channels and one dtype; give `channels` (and "
                         f"`size`) for the files of one kind. {every}")
    hold = [max(f.height for f in kept), max(f.width for f in kept)]
    if canvas is not None:
        larger = [f for f in kept if f.height > canvas[0] or f.width > canvas[1]]
        if larger:
            raise ValueError(f"{len(larger)} files are larger than canvas {canvas}, e.g. {larger[0].tif} "
                             f"({larger[0].height}x{larger[0].width}); the smallest canvas that holds the "
                             f"{len(kept)} files chosen is canvas: {hold}. {every}")
        return kept, (canvas[0], canvas[1])
    if len({(f.height, f.width) for f in kept}) > 1:
        raise ValueError("the files differ in height and width: give `size: [height, width]` for the files of one "
                         "size, or `canvas: [height, width]` to lay each file on the centre of a plane of that "
                         f"size with 0 around it (the smallest that holds the {len(kept)} files chosen is canvas: "
                         f"{hold}). {every}")
    return kept, (hold[0], hold[1])


class _Planes:
    """One file per z plane on planes of `grid`: a file's pixels in the centre, 0 around them."""
    access = "plane"

    def __init__(self, files: list[_File], grid: tuple[int, int]):
        self._files, self._grid = files, grid
        self._last: tuple[int, np.ndarray] | None = None
        sizes = {f.nm for f in files}
        self.voxel_size_nm = None if len(sizes) > 1 or None in sizes else dict(zip("yx", map(float, files[0].nm)))

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        picks = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, *cs, ys, xs = (np.atleast_1d(v) for v in picks)        # cs: the channels of a raw, nothing for labels
        out = np.zeros([len(v) for v in (zs, *cs, ys, xs)], self.dtype)
        for i, k in enumerate(zs.tolist()):
            f = self._files[k]
            top, left = (self._grid[0] - f.height) // 2, (self._grid[1] - f.width) // 2
            on_y, on_x = (ys >= top) & (ys < top + f.height), (xs >= left) & (xs < left + f.width)
            if out[i].size and on_y.any() and on_x.any():           # a region on the fill reads no file
                if self._last is None or self._last[0] != k:
                    self._last = (k, self._plane(f))
                out[i][..., np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = \
                    self._last[1][np.ix_(*cs, ys[on_y] - top, xs[on_x] - left)]
        return out[tuple(0 if np.ndim(v) == 0 else slice(None) for v in picks)]


class _Raw(_Planes):
    axes = "zcyx"

    def __init__(self, files: list[_File], grid: tuple[int, int]):
        super().__init__(files, grid)
        self.shape = (len(files), files[0].channels, *grid)
        self.dtype = np.dtype(files[0].dtype)

    def _plane(self, f: _File) -> np.ndarray:
        """The file's pages as stored, (channels, height, width)."""
        with tifffile.TiffFile(BytesIO(f.zip.read(f.tif))) as tif:
            a = np.asarray(tif.series[0].asarray())
        if a.size != f.channels * f.height * f.width or a.dtype != self.dtype:
            raise ValueError(f"{f.name}: read as {a.shape} {a.dtype}, but its first IFD stated {f.channels} pages of "
                             f"{f.height}x{f.width} {f.dtype} at open")
        return a.reshape(f.channels, f.height, f.width).astype(self.dtype.newbyteorder("="), copy=False)


def _categories(f: _File) -> dict[str, int]:
    where = f"{f.zip.url}::{f.json}"
    try:
        return {str(c["name"]): c["id"] for c in f.doc["categories"]}
    except (KeyError, TypeError):
        raise ValueError(f"{where}: `categories` is not a list of entries with `id` and `name`") from None


def _rings(f: _File, wanted: set[int] | None) -> list[tuple[int, list[np.ndarray]]]:
    """(1-based number among the file's annotations, rings as (points, 2) x and y) of each annotation whose
    category is wanted (any, when None); the JSON's annotations are checked as they are read."""
    where = f"{f.zip.url}::{f.json}"
    annotations = f.doc.get("annotations", [])
    if not isinstance(annotations, list) or len(annotations) > 65535:
        raise ValueError(f"{where}: `annotations` must be a list of at most 65535 entries (the ids are uint16)")
    known, image, found = set(_categories(f).values()), f.doc["images"][0].get("id"), []
    for number, a in enumerate(annotations, 1):
        if not isinstance(a, dict) or a.get("category_id") not in known or a.get("image_id") != image:
            raise ValueError(f"{where}: annotation {number} must name the file's image (id {image!r}) and one of its "
                             f"categories {sorted(known)}, got {str(a)[:200]}")
        if wanted is not None and a["category_id"] not in wanted:
            continue
        rings = a.get("segmentation")
        if a.get("iscrowd") or not isinstance(rings, list) or not rings:
            raise ValueError(f"{where}: annotation {number} is not a list of polygon rings (iscrowd "
                             f"{a.get('iscrowd')!r}, segmentation of type {type(rings).__name__}); run-length "
                             "masks are not read")
        try:
            points = [np.asarray(r, np.float64).reshape(-1, 2) for r in rings]
        except (TypeError, ValueError):
            points = []
        if not points or any(len(p) < 3 or not np.isfinite(p).all() for p in points):
            raise ValueError(f"{where}: annotation {number} has a ring that is not x, y pairs of at least 3 points")
        found.append((number, points))
    return found


def _inside(rings: list[np.ndarray], shape: tuple[int, int]) -> tuple[slice, slice, np.ndarray]:
    """The pixels of a (height, width) grid whose centre (column + 0.5, row + 0.5) lies inside one of the rings,
    each closed and filled by the even-odd rule: the rows and columns of the rings' bounding box, and the mask
    there."""
    every = np.concatenate(rings)
    x0, y0 = (int(v) for v in np.clip(np.floor(every.min(0)), 0, shape[::-1]))
    x1, y1 = (int(v) for v in np.clip(np.ceil(every.max(0)), (x0, y0), shape[::-1]))
    mask = np.zeros((y1 - y0, x1 - x0), bool)
    for ring in rings:
        xa, ya = ring[:, 0], ring[:, 1]
        xb, yb = np.roll(xa, -1), np.roll(ya, -1)
        # an edge crosses the centre line of the rows whose centre lies in [min(ya, yb), max(ya, yb))
        first = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
        after = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
        edge = np.repeat(np.arange(len(ring)), after - first)
        ends = np.cumsum(after - first)
        row = np.arange(len(edge)) - np.repeat(ends - (after - first), after - first) + first[edge]
        cross = xa[edge] + (xb[edge] - xa[edge]) * (row + 0.5 - ya[edge]) / (yb[edge] - ya[edge])
        column = np.clip(np.ceil(cross - 0.5), x0, x1).astype(np.int64)    # the first pixel centre right of it
        flips = np.zeros((y1 - y0, x1 - x0 + 1), np.int64)
        np.add.at(flips, (row - y0, column - x0), 1)
        mask |= np.cumsum(flips, axis=1)[:, :-1] % 2 == 1                  # inside after an odd number of crossings
    return slice(y0, y1), slice(x0, x1), mask


class _Labels(_Planes):
    """The polygons of the chosen categories as instance ids: a pixel holds the 1-based number, among its file's
    annotations, of the annotation its centre lies in, 0 outside all. Where annotations overlap, the one covering
    fewer pixels is on top, of equals the later in the file."""
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, files: list[_File], grid: tuple[int, int], names: list[str]):
        super().__init__(files, grid)
        self.shape = (len(files), *grid)
        self._names = names
        counts: dict[str, int] = {}
        for f in files:
            ids = _categories(f)
            if missing := [n for n in names if n not in ids]:
                raise ValueError(f"params.categories names {missing}, which {f.zip.url}::{f.json} does not have; "
                                 f"its categories are {sorted(ids)}")
            names_of = {i: n for n, i in ids.items()}
            for a in f.doc.get("annotations", []) if isinstance(f.doc.get("annotations", []), list) else []:
                if isinstance(a, dict) and a.get("category_id") in names_of:
                    counts[names_of[a["category_id"]]] = counts.get(names_of[a["category_id"]], 0) + 1
            _rings(f, {ids[n] for n in names})          # a JSON that cannot be drawn fails at open
        if not any(counts.get(n) for n in names):
            raise ValueError(f"none of the {len(files)} files has an annotation of categories {names}; their "
                             f"annotations by category: {dict(sorted(counts.items()))}")

    def _plane(self, f: _File) -> np.ndarray:
        ids = _categories(f)
        painted = [(number, _inside(rings, (f.height, f.width)))
                   for number, rings in _rings(f, {ids[n] for n in self._names})]
        out = np.zeros((f.height, f.width), np.uint16)
        for number, (rows, columns, mask) in sorted(painted, key=lambda p: -int(p[1][2].sum())):   # stable
            out[rows, columns][mask] = number
        return out


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    glob, names = params.get("glob"), params.get("categories")
    if glob is not None and not (isinstance(glob, str) and glob):
        raise ValueError(f"params.glob must be a pattern over the zip's member names, got {glob!r}")
    if names is not None and not (isinstance(names, list) and names and all(isinstance(n, str) for n in names)):
        raise ValueError(f"params.categories must be a list of COCO category names, got {names!r}")
    if not src.urls:
        raise ValueError("no urls: give the zip that holds the TIFF and JSON files")
    files, grid = _choose(_files(src.urls, glob, io), params)
    return _Raw(files, grid) if names is None else _Labels(files, grid, names)
