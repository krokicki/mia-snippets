"""Images kept one per HDF5 file in zips, and the particle outlines one nested JSON file holds for all of them:
either the images (`read: image`) or the outlines filled as instance ids (`read: instance`), one z plane per image.

Each HDF5 file holds one 2-D dataset named after the file (`2103076.h5` holds the dataset `2103076.h5`). The JSON
is `laboratory_N > microscope_N (type) > data > image_N`, an image entry being `name` (the HDF5 file's name),
`width`, `height`, `pixel_size` and `particles`: `total` and `particle_N`, each with an `annotation` of `x` and `y`
lists in pixels. The outlines are contours traced on pixel masks: `x` is the column and `y` the row of a pixel of
the outline, so a particle is every pixel inside its contour or on it. The JSON's `width` is the number of rows
of the HDF5 dataset and `height` its number of columns.

Both forms take the same urls, the JSON and the zips, and the same params, so that the planes of an image array
and of its label are chosen and ordered by the same code: the HDF5 members of the zips, each found in the JSON by
its name. An array has one shape, one voxel size and one dtype, so its images have one size and one `pixel_size`
(`params.pixel_size` chooses among several) and its files hold one dtype (`params.skip` leaves files out).
`open_array` reads the JSON and the zips' directories, and for an image array the header of the first HDF5 file;
a label never reads an HDF5 file.
"""
import json
import math
from pathlib import Path
from typing import BinaryIO, Callable
from zipfile import ZipFile

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READS = ("image", "instance")
SHOWN = 30          # names an error lists before it cuts the list


def _listed(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _base(name: str) -> str:
    return name[name.rfind("/") + 1:]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# -- the JSON

def _images(doc: object, url: str) -> dict[str, dict]:
    """Image name -> its entry, with the name of its laboratory as `lab` and its microscope's type as `type`."""
    out: dict[str, dict] = {}
    labs = [v for k, v in doc.items() if k.startswith("laboratory_")] if isinstance(doc, dict) else []
    for lab in labs:
        scopes = [v for k, v in lab.items() if k.startswith("microscope_")] if isinstance(lab, dict) else []
        for scope in scopes:
            data = scope.get("data") if isinstance(scope, dict) else None
            for key, e in (data.items() if isinstance(data, dict) else []):
                if not key.startswith("image_"):
                    continue
                size = e.get("pixel_size") if isinstance(e, dict) else None
                if not (isinstance(e, dict) and isinstance(e.get("name"), str) and _whole(e.get("width"))
                        and _whole(e.get("height")) and isinstance(e.get("particles"), dict)
                        and isinstance(size, (int, float)) and not isinstance(size, bool)
                        and math.isfinite(size) and size > 0):
                    raise ValueError(f"{url}: {key} of a microscope is not an image entry with 'name', 'width', "
                                     "'height' (pixels), 'pixel_size' (a positive number) and 'particles'")
                if e["name"] in out:
                    raise ValueError(f"{url}: two image entries are named {e['name']!r}")
                out[e["name"]] = {**e, "lab": str(lab.get("name")), "type": str(scope.get("type"))}
    if not out:
        raise ValueError(f"{url}: no image entry found; this snippet reads a JSON of laboratory_N > microscope_N > "
                         "data > image_N entries (name, width, height, pixel_size, particles)")
    return out


def _offered(images: dict[str, dict]) -> str:
    """What the JSON has entries for, for an error: its images per laboratory and microscope type."""
    groups: dict[str, list[str]] = {}
    for name, e in images.items():
        groups.setdefault(f"{e['lab']} {e['type']}", []).append(name)
    return "; ".join(f"{g}: {len(n)} images ({', '.join(sorted(n)[:2])}, ...)" for g, n in sorted(groups.items()))


def _contours(entry: dict, where: str) -> list[np.ndarray]:
    """The outlines of one image entry as (n, 2) whole-number arrays of x, y, in the order of the particles'
    numbers: outline k is `particle_k`."""
    particles = entry["particles"]
    keys = [k for k in particles if k != "total"]
    if sorted(keys) != sorted(f"particle_{k}" for k in range(len(keys))) or particles.get("total", len(keys)) != len(keys):
        raise ValueError(f"{where}: its particles are not particle_0 to particle_{len(keys) - 1} with 'total' "
                         f"{len(keys)} (total {particles.get('total')!r}, keys {_listed(keys)}); the ids are the "
                         "particles' numbers, so they must be known")
    if len(keys) > 65535:
        raise ValueError(f"{where}: {len(keys)} particles exceed uint16 ids")
    out: list[np.ndarray] = []
    for k in range(len(keys)):
        a = particles[f"particle_{k}"]
        a = a.get("annotation") if isinstance(a, dict) else None
        if not isinstance(a, dict) or a.get("unit") != "pixel":
            raise ValueError(f"{where} particle_{k}: no 'annotation' with unit 'pixel' "
                             f"(unit {a.get('unit') if isinstance(a, dict) else None!r})")
        try:
            xy = np.asarray([a["x"], a["y"]], dtype=np.float64).T
        except (KeyError, TypeError, ValueError):
            xy = np.empty(0)
        if xy.ndim != 2 or len(xy) < 3 or not np.isfinite(xy).all():
            raise ValueError(f"{where} particle_{k}: 'x' and 'y' are not two lists of the same 3 or more numbers")
        if (xy != np.round(xy)).any() or np.abs(xy).max() > 2 ** 30:
            raise ValueError(f"{where} particle_{k}: a vertex is not a whole pixel index; this snippet fills "
                             "contours traced on pixels (x a column, y a row), not outlines between pixels")
        out.append(xy.astype(np.int64))
    return out


# -- filling

def _inside(x: np.ndarray, y: np.ndarray, ny: int, nx: int) -> tuple[int, int, np.ndarray]:
    """(row, column, mask) of the pixels of an (ny, nx) grid that the closed contour holds: pixel (row i, column
    j) when the point x = j, y = i lies inside the contour (a nonzero winding number) or on it. The part outside
    the grid is cut off."""
    r0, r1 = (int(np.clip(v, 0, ny)) for v in (y.min(), y.max() + 1))
    c0, c1 = (int(np.clip(v, 0, nx)) for v in (x.min(), x.max() + 1))
    if r1 <= r0 or c1 <= c0:
        return r0, c0, np.zeros((0, 0), bool)
    xa, ya, xb, yb = x, y, np.roll(x, -1), np.roll(y, -1)       # edge k runs from vertex k to vertex k + 1
    rows = np.arange(r0, r1)[:, None]
    down = (ya <= rows) & (yb > rows)                           # the edge crosses the row towards larger y
    r, e = np.nonzero(down | ((yb <= rows) & (ya > rows)))      # the edges that cross each row (never horizontal)
    xc = xa[e] + (r + r0 - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])           # where they cross it
    first = np.clip(np.ceil(xc), c0, c1).astype(np.int64) - c0  # the first column at or right of the crossing
    turns = np.zeros((r1 - r0, c1 - c0 + 1), np.int32)
    np.add.at(turns, (r, first), np.where(down[r, e], 1, -1))
    mask = np.cumsum(turns[:, :-1], axis=1) != 0                # the winding number about each pixel's point
    dx, dy = xb - xa, yb - ya                                   # the contour itself: the whole points of each edge
    steps = np.maximum(np.gcd(np.abs(dx), np.abs(dy)), 1)
    k = np.arange(int(steps.sum())) - np.repeat(np.cumsum(steps) - steps, steps)
    px = np.repeat(xa, steps) + k * np.repeat(dx // steps, steps)
    py = np.repeat(ya, steps) + k * np.repeat(dy // steps, steps)
    keep = (px >= c0) & (px < c1) & (py >= r0) & (py < r1)
    mask[py[keep] - r0, px[keep] - c0] = True
    return r0, c0, mask


def _label(contours: list[np.ndarray], size: tuple[int, int]) -> np.ndarray:
    """One image's particles as ids: particle_k's pixels hold k + 1, the rest 0. Largest first, so the smaller of
    two particles that share pixels is on top (the lower number of two of one size)."""
    plane = np.zeros(size, np.uint16)
    masks = [_inside(c[:, 0], c[:, 1], *size) for c in contours]
    for i in sorted(range(len(masks)), key=lambda i: -int(masks[i][2].sum())):
        r0, c0, mask = masks[i]
        plane[r0:r0 + mask.shape[0], c0:c0 + mask.shape[1]][mask] = i + 1
    return plane


# -- the HDF5 files

class _File:
    """One HDF5 file and its one image: the 2-D dataset of numbers named after the file."""

    def __init__(self, io: IO, url: str) -> None:
        self.url = url
        self._fh: BinaryIO | None = None
        self._f: h5py.File | None = None
        try:
            try:
                self._fh = io.open(url)
                self._f, self.staged = self._hdf5(self._fh), False
            except NeedsFetch:      # a deflated member: staged whole
                self._f, self.staged = self._hdf5(io.fetch(url)), True
            self.ds: h5py.Dataset = self._dataset(self._f)
        except Exception:
            self.close()
            raise
        self.size: tuple[int, int] = (int(self.ds.shape[0]), int(self.ds.shape[1]))
        self.dtype: np.dtype = np.dtype(self.ds.dtype).newbyteorder("=")    # big-endian values come out native

    def _hdf5(self, file: BinaryIO | Path) -> h5py.File:
        try:
            return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
        except OSError as e:
            raise OSError(f"{self.url} is not an HDF5 file that h5py can open: {e}") from e

    def _dataset(self, f: h5py.File) -> h5py.Dataset:
        key = _base(_split(self.url)[1] or self.url)
        ds = f.get(key)
        try:
            fits = isinstance(ds, h5py.Dataset) and ds.dtype.kind in "biuf" and ds.ndim == 2 and 0 not in ds.shape
        except (TypeError, ValueError):     # a type h5py has no numpy dtype for
            fits = False
        if not fits:
            rows: list[str] = []
            f.visititems(lambda name, obj: rows.append(
                f"{name} ({obj.dtype} {list(obj.shape)})" if isinstance(obj, h5py.Dataset) else f"{name}/"))
            raise ValueError(f"{self.url}: no 2-D dataset of numbers named {key!r}, as the file itself is named; "
                             f"the file holds: {_listed(rows) or 'nothing'}")
        return ds

    def read(self, y: int | slice, x: int | slice) -> np.ndarray:
        """The dataset at [y, x] as numpy would index it: the rows and columns the selection spans are read,
        and stepped through or turned round here (h5py takes a slice with a positive step only)."""
        span: list[slice] = []
        pick: list[int | slice] = []
        for sel, n in zip((y, x), self.size):
            if not isinstance(sel, slice):
                i = range(n)[sel]                   # IndexError when out of range, like numpy
                span.append(slice(i, i + 1))
                pick.append(0)
                continue
            r = range(n)[sel]
            span.append(slice(min(r), max(r) + 1) if len(r) else slice(0, 0))
            pick.append(slice(None, None, r.step))
        block = np.asarray(self.ds[tuple(span)])
        return np.array(block[tuple(pick)], dtype=self.dtype, order="C")

    def close(self) -> None:
        for handle in (self._f, self._fh):
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass


# -- the arrays

class _Planes:
    """One image per z plane; `plane(k, y, x)` reads plane k at [y, x]."""

    def __init__(self, n: int, size: tuple[int, int], dtype: np.dtype, access: str, pixel_size: float,
                 plane: Callable[[int, int | slice, int | slice], np.ndarray]) -> None:
        self._n, self._size, self._read = n, size, plane
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (n, *size)
        self.dtype: np.dtype = dtype
        self.access: str = access
        # nm per pixel: the JSON's pixel_size, the factor between its outlines in pixels and its measurements in
        # nm. z counts images, which have no distance between them
        self.voxel_size_nm: dict[str, float] | None = {"y": float(pixel_size), "x": float(pixel_size)}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x, z = (region.get(axis, slice(None)) for axis in "yxz")
        if not isinstance(z, slice):
            return self._read(range(self._n)[z], y, x)          # IndexError when out of range, like numpy
        planes = [self._read(k, y, x) for k in range(self._n)[z]]
        if planes:
            return np.stack(planes)
        return np.empty((0, *np.broadcast_to(np.zeros((), bool), self._size)[y, x].shape), self.dtype)   # no plane


class _Images:
    """The HDF5 file of each plane. The last file opened is kept open, so the reads of one plane open it once."""

    def __init__(self, io: IO, urls: list[str], size: tuple[int, int], json_url: str) -> None:
        self._io, self._urls, self._size, self._json = io, urls, size, json_url
        self.first = _File(io, urls[0])
        self._last: tuple[int, _File] = (0, self.first)
        self._check(self.first)

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        try:
            self._last[1].close()
        except Exception:
            pass

    def _check(self, f: _File) -> None:
        """A file is the size the JSON lists for it (which every image of the array has) and of the first's dtype."""
        problem = None
        if f.size != self._size:
            problem = (f"the image is {f.size[0]} x {f.size[1]} (rows x columns), but {self._json} lists it with "
                       f"width {self._size[0]} and height {self._size[1]}, which this snippet reads as its rows "
                       "and columns: the outlines are not in this image's pixels")
        elif f.dtype != self.first.dtype:
            problem = (f"the image is {f.dtype}, but the first image of the array, {self._urls[0]}, is "
                       f"{self.first.dtype}; an array has one dtype, so bind files that differ as arrays of their "
                       "own")
        if problem:
            f.close()
            raise ValueError(f"{f.url}: {problem}")

    def plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        if self._last[0] != k:
            f = _File(self._io, self._urls[k])
            self._check(f)
            self._last[1].close()
            self._last = (k, f)
        return self._last[1].read(y, x)


class _Labels:
    """The filled outlines of each plane; the last plane filled is kept, so the crops of one image share it."""

    def __init__(self, contours: list[list[np.ndarray]], size: tuple[int, int]) -> None:
        self._contours, self._size = contours, size
        self._last: tuple[int, np.ndarray] | None = None

    def plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, _label(self._contours[k], self._size))
        return np.array(self._last[1][y, x], order="C")


def _members(url: str, io: IO) -> list[str]:
    """The HDF5 members a url stands for, as member urls sorted by name: every `.h5` member of a zip named whole,
    the matches of a `<zip>::<glob>`, or the one member named."""
    container, member = _split(url)
    names = sorted(n for n in io.list(container) if not n.endswith("/"))
    if member is None:
        found = [n for n in names if n.lower().endswith(".h5")]
        if not found:
            raise ValueError(f"{url} holds no .h5 member; its members: {_listed(names) or 'none'}")
        return [f"{container}::{n}" for n in found]
    try:
        found = io.expand(url)
    except ValueError as e:
        raise ValueError(f"{e}; its members: {_listed(names) or 'none'}") from e
    if found == [url] and member not in names:
        raise ValueError(f"no member {member!r} in {container}; its members: {_listed(names) or 'none'}")
    return found


def _lengths(urls: list[str], io: IO) -> list[int]:
    """The length in bytes of each member url's file, from its zip's directory."""
    sizes: dict[str, dict[str, int]] = {}
    out: list[int] = []
    for url in urls:
        container, member = _split(url)
        if container not in sizes:
            try:
                zf = ZipFile(io.open(container))
            except NeedsFetch:
                zf = ZipFile(io.fetch(container))
            sizes[container] = {i.filename: i.file_size for i in zf.infolist()}
        out.append(sizes[container][member])
    return out


def _one_dtype(urls: list[str], size: tuple[int, int], io: IO) -> None:
    """Refuse at open an array whose files cannot all hold one dtype: the deposit's files are a 2048-byte header
    and the image stored plain, so a file's length over its pixels is the bytes a pixel takes. Files of one size
    that differ in it differ in dtype (a read checks the dtype itself, but only of the planes it is asked for)."""
    groups: dict[int, list[str]] = {}
    for url, length in zip(urls, _lengths(urls, io)):
        groups.setdefault(length // (size[0] * size[1]), []).append(_base(_split(url)[1] or url))
    if len(groups) > 1:
        rows = "; ".join(f"{per} byte(s) a pixel: {len(names)} file(s) ({_listed(names[:6])}"
                         f"{', ...' if len(names) > 6 else ''})" for per, names in sorted(groups.items()))
        raise ValueError(f"the {len(urls)} files of the array are {size[0]} x {size[1]} pixels each but do not "
                         f"hold one dtype, and an array has one: {rows}. Leave the files that differ out with "
                         "params.skip (their names) and bind them as an array of their own, by their member urls")


def open_array(src: Source, io: IO) -> Array:
    read, wanted, skip = src.params.get("read"), src.params.get("pixel_size"), src.params.get("skip")
    if read not in READS:
        raise ValueError(f"params.read must be 'image' (the HDF5 images, a raw) or 'instance' (the particles' "
                         f"outlines filled as ids, a label), got {read!r}")
    if wanted is not None and (isinstance(wanted, bool) or not isinstance(wanted, (int, float))):
        raise ValueError(f"params.pixel_size must be a number, one of the JSON's pixel_size values, got {wanted!r}")
    if skip is not None and not (isinstance(skip, list) and skip and all(isinstance(n, str) and n for n in skip)
                                 and len(set(skip)) == len(skip)):
        raise ValueError(f"params.skip must be a list of distinct file names such as ['2103076.h5'], got {skip!r}")
    jsons = [u for u in src.urls if u.lower().endswith(".json")]
    zips = [u for u in src.urls if u not in jsons]
    if len(jsons) != 1 or not zips:
        raise ValueError(f"the urls name {len(jsons)} .json file(s) and {len(zips)} other(s); both forms take the "
                         "url of the JSON that lists the images (a zip member: '<zip>::annotations.json') and the "
                         "zips that hold the HDF5 images, each whole ('<zip>'), by glob ('<zip>::*.h5') or by "
                         "member ('<zip>::<name>.h5')")
    try:
        images = _images(json.loads(io.fetch(jsons[0]).read_bytes()), jsons[0])
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{jsons[0]} is not JSON: {e}") from None

    urls = [m for url in zips for m in _members(url, io)]
    names = [_base(_split(u)[1] or u) for u in urls]
    if len(set(names)) != len(names):
        twice = sorted({n for n in names if names.count(n) > 1})
        raise ValueError(f"the urls name {len(twice)} file name(s) more than once: {_listed(twice)}; the JSON "
                         "names an image by its file name, so each can be bound once")
    if skip:
        absent = [n for n in skip if n not in names]
        if absent:
            raise ValueError(f"params.skip names {len(absent)} file(s) the urls do not: {_listed(absent)}; the "
                             f"urls name {len(names)} files: {_listed(sorted(names))}")
        urls, names = ([v for v, n in zip(seq, names) if n not in skip] for seq in (urls, names))
        if not urls:
            raise ValueError("params.skip leaves out every file the urls name")
    missing = [u for u, n in zip(urls, names) if n not in images]
    if missing:
        raise ValueError(f"{jsons[0]} has no image entry for {len(missing)} of the {len(urls)} files the urls "
                         f"name: {_listed(missing)}; it has entries for: {_offered(images)}")
    bound = [images[n] for n in names]

    def offers(entries: list[dict]) -> str:
        counts: dict[tuple[float, int, int], int] = {}
        for e in entries:
            key = (e["pixel_size"], e["width"], e["height"])
            counts[key] = counts.get(key, 0) + 1
        return ", ".join(f"{p!r} ({c} images of {w} x {h})" for (p, w, h), c in sorted(counts.items()))

    if wanted is not None:
        keep = [i for i, e in enumerate(bound) if math.isclose(e["pixel_size"], wanted, rel_tol=1e-6)]
        if not keep:
            raise ValueError(f"params.pixel_size {wanted!r} is the pixel_size of none of the {len(bound)} images "
                             f"the urls name; their pixel sizes (images of rows x columns): {offers(bound)}")
        urls, names, bound = ([seq[i] for i in keep] for seq in (urls, names, bound))
    if len({e["pixel_size"] for e in bound}) > 1:
        raise ValueError(f"the {len(bound)} images the urls name have several pixel sizes, and an array has one "
                         f"voxel size: give params.pixel_size, one of (images of rows x columns): {offers(bound)}")
    sizes = [(e["width"], e["height"]) for e in bound]      # the JSON's width is the image's number of rows
    if len(set(sizes)) > 1:
        raise ValueError(f"the {len(bound)} images of the array have several sizes, and an array has one shape: "
                         f"bind the zips of each size as an array of their own (pixel size, images of rows x "
                         f"columns): {offers(bound)}")
    size, pixel_size = sizes[0], bound[0]["pixel_size"]

    if read == "instance":
        contours = [_contours(e, f"{jsons[0]} image {e['name']!r}") for e in bound]
        return _Planes(len(urls), size, np.dtype(np.uint16), "plane", pixel_size, _Labels(contours, size).plane)
    _one_dtype(urls, size, io)
    files = _Images(io, urls, size, jsons[0])
    # a staged file (a deflated member) costs the file, which is the plane, whatever is read of it; so does a
    # dataset stored in one piece. A chunked dataset read by range costs the chunks the region covers
    access = "plane" if files.first.staged or files.first.ds.chunks is None else "chunk"
    return _Planes(len(urls), size, files.first.dtype, access, pixel_size, files.plane)
