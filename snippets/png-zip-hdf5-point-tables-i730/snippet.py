"""PNG images chosen by glob from the members of a zip, one image per z plane, or the points that one small HDF5
file per image holds for it, marked on the image's grid.

Each url names one zip; `params.glob` picks the images inside it, sorted by member name. Without `params.points`
the array is the images (an RGB PNG's samples are the c axis). With `params.points`, the member name of each
image's table with `{stem}` for the image's file name without its extension
(`BCData/annotations/train/positive/{stem}.h5`), the array is a label on the same planes: plane k is 0 with 1 at
the pixel of every row of image k's table, or in a disc of `params.radius` pixels around it.

A table is one HDF5 dataset (`params.key`) of numbers, shape (N, 2), one point per row in pixels counted from 0;
`params.order` says which column is x (`xy` or `yx`), because nothing in such a file does. A dataset without
elements, whatever its shape, is an image without points.

`open_array` reads each zip's directory and the header of the first image (and, for a label, the header of the
first table); nothing is decoded. `read` decodes the images, or reads the tables, of the planes it needs.
"""
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from zipfile import ZipFile

import h5py
import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEM = "{stem}"             # in params.points: the image's file name without its folder and extension
ORDERS = ("xy", "yx")       # params.order: what the table's two columns are
MAX_RADIUS = 64
PNG = b"\x89PNG\r\n\x1a\n"
SAMPLES = {0: 1, 2: 3}      # the IHDR colour types read: grey and RGB (3 is a palette, 4 and 6 carry alpha)
LISTED = 20                 # names or kinds listed in an error

File = tuple[ZipFile, str, str]             # open zip, its url, member name
Frame = tuple[int, int, int, int]           # height, width, samples, bit depth


def _url(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _base(member: str) -> str:
    return member.rpartition("/")[2]


def _frame(head: bytes, name: str) -> Frame:
    """(height, width, samples, bits) from the IHDR chunk that follows a PNG's signature."""
    if head[:8] != PNG or head[12:16] != b"IHDR" or len(head) < 26:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r}); params.glob must match the images only")
    nx, ny = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour not in SAMPLES or bits not in (8, 16) or ny == 0 or nx == 0:
        raise ValueError(f"{name}: a PNG of {ny} x {nx} (height x width) with colour type {colour} at {bits} bits; "
                         "this snippet reads 8 and 16 bit grey (type 0) and RGB (type 2) PNGs, not palettes "
                         "(3) or images with alpha (4, 6)")
    return ny, nx, SAMPLES[colour], bits


def _header(f: File) -> Frame:
    with f[0].open(f[2]) as fh:
        return _frame(fh.read(26), _url(f))


def _datasets(f: h5py.File) -> str:
    """What a binding can name as `key`: every dataset of numbers in the file, with its dtype and shape."""
    rows: list[str] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        if isinstance(obj, h5py.Dataset):
            try:
                if obj.dtype.kind in "iuf":
                    rows.append(f"{name} ({obj.dtype} {list(obj.shape)})")
            except (TypeError, ValueError):     # a type h5py has no numpy dtype for
                pass

    f.visititems(visit)
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"its datasets of numbers (dtype, shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _table(data: bytes, key: str | None, name: str) -> np.ndarray:
    """The rows of one table as an (N, 2) array of its two columns, in file order; (0, 2) for a dataset without
    elements."""
    try:
        f = h5py.File(BytesIO(data), "r")
    except OSError as e:
        raise ValueError(f"{name} is not an HDF5 file that h5py can open (starts {data[:8]!r}): {e}") from None
    with f:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key is needed with params.points: the HDF5 path of the (N, 2) dataset that "
                             f"holds an image's points, the same in every table, got {key!r}. In {name}: "
                             f"{_datasets(f)}")
        ds = f.get(key)
        if not isinstance(ds, h5py.Dataset):
            what = "is a group, not a dataset" if isinstance(ds, h5py.Group) else "is not in the file"
            raise KeyError(f"{name}: params.key {key!r} {what}; {_datasets(f)}")
        try:
            numbers = ds.dtype.kind in "iuf"
        except (TypeError, ValueError):
            numbers = False
        if not numbers:
            raise ValueError(f"{name}: dataset {key!r} is not an array of numbers; {_datasets(f)}")
        if ds.size == 0:            # an image without points: written as shape (0,) as well as (0, 2)
            return np.empty((0, 2), np.int64)
        if ds.ndim != 2 or ds.shape[1] != 2:
            raise ValueError(f"{name}: dataset {key!r} is {ds.dtype} {list(ds.shape)}, not a points table of "
                             f"shape (N, 2), one row per point; {_datasets(f)}")
        return np.asarray(ds[...])


class _Planes:
    """One image per z plane, axes z[c]yx. Subclasses give `_plane(k)`: plane k as (Y, X) or (C, Y, X)."""

    def __init__(self, files: list[File], frame: Frame, nc: int, dtype: np.dtype):
        self._files, self._frame = files, frame             # the first image's height, width, samples and bits
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its regions are read in turn
        self.axes: str = "zcyx" if nc > 1 else "zyx"        # z is the image, also when there is only one
        self.shape: tuple[int, ...] = (len(files),) + ((nc,) if nc > 1 else ()) + frame[:2]
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = None  # a PNG's pHYs is a print size; the tables state none
        self.access: str = "plane"      # one file per plane: any y/x region costs that whole image or table

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cached(range(len(self._files))[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._cached(k)[inner] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros(self.shape[1:], self.dtype)[inner]             # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _cached(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._plane(k))
        return self._last[1]

    def _plane(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _check(self, k: int, frame: Frame) -> None:
        """Image k must have the first image's height, width, samples and bit depth: an array has one shape."""
        if frame != self._frame:
            first, f = self._files[0], self._files[k]
            raise ValueError(f"{_url(f)} (plane {k}) is [height, width] {list(frame[:2])} with {frame[2]} "
                             f"sample(s) of {frame[3]} bits, where the array's first image, {_base(first[2])!r}, "
                             f"is {list(self._frame[:2])} with {self._frame[2]} of {self._frame[3]}. An array has "
                             "one shape and dtype: narrow params.glob (the same in the raw and in its labels) to "
                             "the images of one kind and bind the others as arrays of their own")


class _Images(_Planes):
    def __init__(self, files: list[File], frame: Frame):
        super().__init__(files, frame, frame[2], np.dtype("uint8" if frame[3] == 8 else "uint16"))

    def _plane(self, k: int) -> np.ndarray:
        """The decoded image of file k, which must have the first image's frame."""
        f = self._files[k]
        data = f[0].read(f[2])                              # zipfile inflates the member and checks its CRC
        frame = _frame(data[:26], _url(f))
        self._check(k, frame)
        a = np.asarray(imagecodecs.png_decode(data))
        shape = frame[:2] if frame[2] == 1 else frame[:3]
        if a.shape != shape or a.dtype != self.dtype:       # e.g. a transparent colour (tRNS) decoded as alpha
            raise ValueError(f"{_url(f)}: decoded as {a.dtype} {a.shape}, not the {self.dtype} {shape} of its "
                             "header (a PNG with a transparent colour is not read)")
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if a.ndim == 3 else a


class _Points(_Planes):
    def __init__(self, files: list[File], tables: list[str], frame: Frame, key: str | None, order: str,
                 radius: int):
        super().__init__(files, frame, 1, np.dtype("uint8"))
        self._tables, self._key, self._order = tables, key, order       # member name of each image's table
        d = np.arange(-radius, radius + 1) ** 2
        self._radius, self._disc = radius, (d[:, None] + d[None, :]) <= radius * radius
        self._rows(0)               # the first table: a missing or wrong key is refused when the array is opened

    def _rows(self, k: int) -> np.ndarray:
        """(N, 2) pixel indexes (row, column) of the points of image k's table, checked to lie in the image."""
        ny, nx = self.shape[-2:]
        z, url, image = self._files[k]
        name = f"{url}::{self._tables[k]}"
        table = _table(z.read(self._tables[k]), self._key, name)
        if table.dtype.kind == "f":
            if not np.isfinite(table).all():
                raise ValueError(f"{name}: dataset {self._key!r} holds values that are not finite numbers")
            table = np.floor(table)         # pixel (i, j) covers y in [i, i + 1) and x in [j, j + 1)
        yx = table[:, ::-1] if self._order == "xy" else table
        outside = (yx < 0).any(axis=1) | (yx[:, 0] >= ny) | (yx[:, 1] >= nx)
        if outside.any():
            row = int(np.flatnonzero(outside)[0])
            raise ValueError(f"{name}: {int(outside.sum())} of its {len(table)} points lie outside the {ny} x {nx} "
                             f"(height x width) image {_base(image)}, the first at row {row}: "
                             f"{table[row].tolist()} read as {'x, y' if self._order == 'xy' else 'y, x'} "
                             f"(params.order {self._order!r}); the table is not in this image's pixels counted "
                             "from 0, or its columns are the other way round")
        return yx.astype(np.int64)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: 1 at the pixel of every point of image k's table and at every pixel within `radius` of it,
        0 elsewhere ("no point here")."""
        ny, nx = self.shape[-2:]
        if k:                                               # the plane is on the grid of its own image
            self._check(k, _header(self._files[k]))
        r = self._radius
        out = np.zeros((ny, nx), np.uint8)
        for y, x in self._rows(k).tolist():
            y0, y1, x0, x1 = max(y - r, 0), min(y + r + 1, ny), max(x - r, 0), min(x + r + 1, nx)
            out[y0:y1, x0:x1][self._disc[y0 - y + r:y1 - y + r, x0 - x + r:x1 - x + r]] = 1
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _offers(members: list[str]) -> str:
    """What a zip holds, as file counts by folder and extension."""
    kinds = Counter(f"{n.rpartition('/')[0]}/*{'.' + _base(n).rpartition('.')[2] if '.' in _base(n) else ''}"
                    for n in members)
    shown = [f"{count} {kind!r}" for kind, count in sorted(kinds.items())[:LISTED]]
    return (", ".join(shown) or "no file") + (f", ... ({len(kinds)} kinds)" if len(kinds) > LISTED else "")


def _some(names: list[str], limit: int = 5) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (", ..." if len(names) > limit else "")


def _whole(value: object, low: int, high: int | None = None) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low and (high is None or value <= high)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, points, key, order = p.get("glob"), p.get("points"), p.get("key"), p.get("order")
    radius, count = p.get("radius"), p.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'BCData/images/train/*.png', got "
                         f"{glob!r}")
    if points is not None and (not isinstance(points, str) or STEM not in points or points.startswith("/")):
        raise ValueError(f"params.points must be the member name of an image's table, with {STEM} for the image's "
                         f"file name without its extension, such as 'BCData/annotations/train/positive/{STEM}.h5'; "
                         f"got {points!r}")
    if points is None and (key is not None or order is not None or radius is not None):
        raise ValueError("params.key, params.order and params.radius apply to the point label only: set "
                         "params.points, or drop them to read the images")
    if points is not None and order not in ORDERS:
        raise ValueError(f"params.order is needed with params.points and must be one of {list(ORDERS)}, got "
                         f"{order!r}: 'xy' when a table's first column is x (the pixel column) and its second y "
                         "(the pixel row), 'yx' when the first is y. An (N, 2) table does not say which; the "
                         "dataset's own loader or the images do (the snippet's README says how)")
    if radius is not None and not _whole(radius, 0, MAX_RADIUS):
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls must name at least one zip, each once")

    files: list[File] = []
    listing: dict[str, list[str]] = {}              # zip url -> its member names
    for url in src.urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        if glob is None:
            raise ValueError("params.glob is needed: a member name pattern that matches the images, such as "
                             f"'BCData/images/train/*.png'. {url} holds {_offers(members)}")
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip holds {_offers(members)}")
        files += [(z, url, n) for n in names]
        listing[url] = members
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but the urls and params.glob {glob!r} choose {len(files)} "
                         "images")

    frame = _header(files[0])                       # height, width, samples, bits; nothing is decoded
    if points is None:
        return _Images(files, frame)

    tables = []
    for _, _, image in files:
        base = _base(image)
        tables.append(points.replace(STEM, base.rpartition(".")[0] or base))
    held = {url: set(members) for url, members in listing.items()}
    missing = [k for k, t in enumerate(tables) if t not in held[files[k][1]]]
    if missing:
        url = files[missing[0]][1]
        raise ValueError(f"{len(missing)} of the {len(files)} images have no table named by params.points "
                         f"{points!r}: {_some([tables[k] for k in missing])} (for {_some([files[k][2] for k in missing])}"
                         f"). {url} holds {_offers(listing[url])}. Every image of a point label needs its table: "
                         "correct params.points, or narrow params.glob (in the raw as well) to the images that "
                         "have one")
    return _Points(files, tables, frame, key, order, radius or 0)
