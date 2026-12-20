"""A series of single-page TIFF files, one per slice, chosen by a zip member glob (or a directory glob, or named
one by one) and stacked along z in the order of the number in each file's name (`zyx`, `yx` for one file). The
files are of one of three kinds, and `decode` says which:

- `grey`: a page of one sample, read as it is stored (the image);
- `classes`: an 8-bit RGB viewing overlay in which a pure class colour is blended at half strength with a grey
  copy of the image, `floor((grey + colour) / 2)` per sample, read as uint8 class ids;
- `instances`: an 8-bit RGB viewing overlay in which each object is blended at half strength with one colour
  of a small palette, read as uint32 ids of the connected regions of one colour in each plane.

`box` presents a box of every plane, which is how an image is put on the grid of overlays that are a crop of
it. A stored member or a plain url is read by range; a deflated member is staged (NeedsFetch -> io.fetch), which
costs that one member.
"""
import re
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 6                   # names quoted per group in an error
FOLDERS = 8                 # folders quoted in an error
TOLD = 10                   # colours of one plane quoted in an error, the most frequent first
CENSUS = 3                  # planes, spread through the stack, whose colours an error at open counts
RAISED = (127, 128)         # what half of 255 adds to a sample: 127 over an even grey, 128 over an odd one
RIM = 1                     # pixels past the inscribed circle of a class overlay that may still be labelled
PALETTE = 4096              # more sample differences than this on a plane are not objects in palette colours
PLANE_IDS = 1 << 16         # instance ids of plane k are k * PLANE_IDS + 1, 2, ...
DECODES = ("grey", "classes", "instances")
Region = dict[str, int | slice]
Colour = tuple[int, int, int]
T = TypeVar("T")

EXAMPLE = "[[0, 0, 255], [255, 0, 0], [255, 255, 0]] reads blue as id 1, red as id 2 and yellow as id 3"


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob) of `<container>::<member or glob>`, (url, None) of a plain url; the "::"
    is looked for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """A file's name without its folders."""
    container, member = _split(url)
    return (container if member is None else member).rstrip("/").rsplit("/", 1)[-1]


def _number(url: str) -> int | None:
    """The last run of digits in a file's name without its extension: the slice number."""
    name = _name(url)
    runs = re.findall(r"\d+", name[:name.rfind(".")] if name.rfind(".") > 0 else name)
    return int(runs[-1]) if runs else None


def _sidecar(member: str) -> bool:
    """A macOS AppleDouble member (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return member.startswith("__MACOSX/") or member.rsplit("/", 1)[-1].startswith("._")


def _offer(names: list[str]) -> str:
    """What a zip or a directory holds, for an error: per folder the number of files and the first of them."""
    files = [n for n in names if not n.endswith("/") and not _sidecar(n)]
    folders: dict[str, list[str]] = {}
    for n in sorted(files):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(repr(n[len(k):]) for n in v[:SHOWN])
             + (", ..." if len(v) > SHOWN else "") for k, v in sorted(folders.items())[:FOLDERS]]
    return f"it holds {len(files)} files: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _files(urls: list[str], io: IO, param: str) -> list[tuple[int, str]]:
    """The files that `urls` stand for as (slice number, url), in the order of their numbers: a glob as its
    matches without macOS sidecars, any other url as itself. A glob that matches nothing, a member that is not
    there, a name without a number and a number that two names have raise, saying what is there."""
    out: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is None:
            out.append(url)
            continue
        try:
            found = io.expand(url)
        except ValueError:      # the glob matches nothing
            raise ValueError(f"{param}: no file of {container} matches {member!r}; "
                             f"{_offer(io.list(container))}") from None
        if found == [url]:      # no glob: a member by its full name
            if not container.endswith("/") and member not in io.list(container):
                raise ValueError(f"{param}: {container} has no member {member!r}; {_offer(io.list(container))}")
        else:
            found = [u for u in found if not _sidecar(_split(u)[1] or "")]
            if not found:
                raise ValueError(f"{param}: {member!r} matches only macOS sidecar files (__MACOSX/, ._name) of "
                                 f"{container}; {_offer(io.list(container))}")
        out += found
    if len(out) == 1:
        return [(_number(out[0]) or 0, out[0])]
    numbered = [(_number(u), u) for u in out]
    without = [_name(u) for n, u in numbered if n is None]
    if without:
        raise ValueError(f"{param}: {len(without)} of the {len(out)} files have no number in their name "
                         f"({without[:SHOWN]}); the planes are ordered by the last number in each name, so narrow "
                         "the urls to the numbered slices")
    files = sorted((n, u) for n, u in numbered if n is not None)
    twice = [(a[0], _name(a[1]), _name(b[1])) for a, b in zip(files, files[1:]) if a[0] == b[0]]
    if twice:
        raise ValueError(f"{param}: {len(twice)} slice numbers are the last number of two file names, e.g. "
                         f"{twice[:SHOWN]}; the planes are ordered by that number, so narrow the urls to one series")
    return files


def _runs(numbers: list[int]) -> str:
    """Slice numbers as text: their count and range."""
    return f"{len(numbers)} numbers {numbers[0]}..{numbers[-1]}" if numbers else "none"


def _classes(value: object) -> list[Colour]:
    """params.classes as the pure colour of class 1, 2, ..."""
    wrong = ValueError(f"params.classes must be a list whose k-th entry is the pure colour [r, g, b] of class id k "
                       f"(the first is id 1), each sample 0 or 255 and not all three equal: {EXAMPLE}; got {value!r}")
    if not (isinstance(value, list) and value):
        raise wrong
    colours: list[Colour] = []
    for c in value:
        if not (isinstance(c, (list, tuple)) and len(c) == 3 and all(v in (0, 255) and not isinstance(v, bool)
                                                                     for v in c)) or len(set(c)) == 1:
            raise wrong
        colours.append((int(c[0]), int(c[1]), int(c[2])))
    if len(set(colours)) != len(colours):
        raise ValueError(f"params.classes lists a colour more than once: {value!r}; a colour is one class")
    return colours


def _box(value: object) -> tuple[int, int, int, int]:
    if not (isinstance(value, (list, tuple)) and len(value) == 4
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
            and value[0] >= 0 and value[1] >= 0 and value[2] > 0 and value[3] > 0):
        raise ValueError(f"params.box must be [y0, x0, height, width], the first row and column of every plane to "
                         f"present and how many of each, e.g. [220, 238, 2084, 2084]; got {value!r}")
    return int(value[0]), int(value[1]), int(value[2]), int(value[3])


class _Layout(NamedTuple):
    height: int
    width: int
    samples: int                # 1 for a grey page, 3 for RGB
    dtype: str
    planar: bool                # RGB samples stored as separate planes (syx), not per pixel (yxs)

    def __str__(self) -> str:
        return (f"{self.dtype} grey ({self.height}, {self.width})" if self.samples == 1 else
                f"{self.dtype} RGB ({self.height}, {self.width}, 3)")


def _layout(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, _Layout]:
    """The one page of a single-image TIFF and its layout; anything else raises, saying what the file is."""
    if len(tif.pages) != 1 or len(tif.series) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages in {len(tif.series)} series; this snippet reads "
                         "files of one page, one slice per file")
    page = tif.pages[0]
    told = f"a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, " \
           f"photometric {page.photometric.name}"
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF ({told}), which this snippet does not read")
    if page.axes == "YX" and page.dtype.kind in "ui":
        return page, _Layout(int(page.shape[0]), int(page.shape[1]), 1, page.dtype.name, False)
    if page.axes in ("YXS", "SYX") and page.dtype == np.uint8 and page.samplesperpixel == 3 \
            and page.photometric == tifffile.PHOTOMETRIC.RGB:
        planar = page.axes == "SYX"
        height, width = page.shape[1:] if planar else page.shape[:2]
        return page, _Layout(int(height), int(width), 3, "uint8", planar)
    raise ValueError(f"{where} is {told}; this snippet reads integer grey pages and 8-bit RGB pages only")


def _components(kind: np.ndarray) -> tuple[np.ndarray, int]:
    """The 4-connected regions of equal nonzero `kind`, numbered from 1 in the order of their first pixel (rows,
    then columns), 0 where kind is 0; and how many there are. Runs along rows are joined where they touch a run
    of the same kind in the next row."""
    height, width = kind.shape
    starts = np.ones(kind.shape, bool)
    starts[:, 1:] = kind[:, 1:] != kind[:, :-1]
    run = (np.cumsum(starts.reshape(-1), dtype=np.int64) - 1).reshape(kind.shape)      # each pixel's run
    count = int(run[-1, -1]) + 1
    labelled = kind.reshape(-1)[np.flatnonzero(starts.reshape(-1))] != 0               # per run
    joined = (kind[1:] == kind[:-1]) & (kind[1:] != 0)
    links = np.unique(run[:-1][joined] * count + run[1:][joined])
    a, b = links // count, links % count
    parent = np.arange(count, dtype=np.int64)
    while True:
        pa, pb = parent[a], parent[b]
        differ = pa != pb
        if not differ.any():
            break
        a, b, pa, pb = a[differ], b[differ], pa[differ], pb[differ]
        low = np.minimum(pa, pb)
        np.minimum.at(parent, pa, low)          # a root takes the lowest root it is linked to
        np.minimum.at(parent, pb, low)
        while True:                             # every run points at its root again
            above = parent[parent]
            if (above == parent).all():
                break
            parent = above
    roots, index = np.unique(parent[labelled], return_inverse=True)
    ids = np.zeros(count, np.uint32)
    ids[labelled] = index.reshape(-1) + 1
    return ids[run], len(roots)


class _Series:
    """The files as one array. A file is read and decoded whole when a read first asks for its plane, and the
    plane decoded last is kept: the crops of one plane are read one by one."""

    voxel_size_nm = None        # the headers carry no calibration: see the README

    def __init__(self, io: IO, files: list[tuple[int, str]], decode: str | None, classes: list[Colour] | None,
                 box: tuple[int, int, int, int] | None):
        self._io, self._numbers, self._urls = io, [n for n, _ in files], [u for _, u in files]
        self._classes, self._box = classes, box
        self._last: tuple[int, np.ndarray] | None = None
        self._layout = self._use(0, lambda tif, where: _layout(tif, where)[1])     # the header; no pixels
        self.access = "plane"   # a file is one plane: read by range where it is stored, staged where deflated
        lay = self._layout
        fits = ("grey",) if lay.samples == 1 else ("classes", "instances")
        if decode is None and lay.samples == 1:
            decode = "grey"
        if decode not in fits:
            raise ValueError(
                f"params.decode is {decode!r}, and the files are {lay} (the first, {self._where(0)}): "
                + ("a grey page is the image and is read with decode 'grey' (or without decode)" if lay.samples == 1
                   else "an RGB page is an overlay and needs decode 'classes' (a pure class colour blended at half "
                        "strength with the grey image, read as class ids, with params.classes) or 'instances' "
                        "(objects blended with palette colours, read as ids of the connected regions of one colour)"))
        self._decode = decode
        if box is not None and (box[0] + box[2] > lay.height or box[1] + box[3] > lay.width):
            raise ValueError(f"params.box {list(box)} ([y0, x0, height, width]) does not lie in the planes, which "
                             f"are {lay.height} rows by {lay.width} columns ({self._where(0)})")
        self._origin = box[:2] if box else (0, 0)
        self._plane_shape = box[2:] if box else (lay.height, lay.width)
        self.dtype = np.dtype({"grey": lay.dtype, "classes": "uint8", "instances": "uint32"}[decode])
        self.axes = ("z" if len(files) > 1 else "") + "yx"
        self.shape = ((len(files),) if len(files) > 1 else ()) + tuple(self._plane_shape)
        if decode == "classes":
            # the labelled region is the circle inscribed in the page: 4 * (squared distance from its centre)
            y, x = np.ogrid[:lay.height, :lay.width]
            reach = min(lay.height, lay.width) + 2 * RIM
            self._outside = (2 * y - (lay.height - 1)) ** 2 + (2 * x - (lay.width - 1)) ** 2 > reach * reach
            if classes is None:
                raise self._unclassed()
            # what each sample is raised by over the lowest, as one number, -> class id; 255: no class blend
            self._lut = np.full(1 << 24, 255, np.uint8)
            self._lut[0] = 0                    # grey: nothing blended in
            for k, colour in enumerate(classes, start=1):
                for raised in RAISED:
                    self._lut[_key(*(raised if c else 0 for c in colour))] = k
        elif classes is not None:
            raise ValueError(f"params.classes is set and params.decode is {decode!r}: classes name the colours "
                             "of a class overlay, decode 'classes'")

    def _where(self, k: int) -> str:
        container, member = _split(self._urls[k])
        return container if member is None else f"{container} member {member!r}"

    def _use(self, k: int, use: Callable[[tifffile.TiffFile, str], T]) -> T:
        """`use` of file k opened as a TIFF: by range, or staged whole where ranges will not do."""
        url, where = self._urls[k], self._where(k)

        def attempt(source: object) -> T:
            try:
                with tifffile.TiffFile(source, name=_name(url)) as tif:
                    return use(tif, where)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{where} is not a TIFF file ({e}); narrow the urls to the slices") from None

        try:
            fh: BinaryIO = self._io.open(url)
            try:
                return attempt(fh)
            finally:
                fh.close()
        except NeedsFetch:      # a deflated member, or a server without Range: the whole file
            return attempt(self._io.fetch(url))

    def _pixels(self, k: int) -> np.ndarray:
        """File k decoded: yx for a grey page, yxs for RGB."""
        def decode(tif: tifffile.TiffFile, where: str) -> np.ndarray:
            page, layout = _layout(tif, where)
            if layout != self._layout:
                raise ValueError(f"{where} is {layout}, not {self._layout} as the first file "
                                 f"({self._where(0)}); the files of one array have one layout")
            a = page.asarray()
            return np.moveaxis(a, 0, -1) if layout.planar else a

        a = self._use(k, decode)
        want = (self._layout.height, self._layout.width) + ((3,) if self._layout.samples == 3 else ())
        if a.shape != want:
            raise ValueError(f"{self._where(k)} decodes to shape {a.shape}, {want} expected")
        return a

    def _raises(self, rgb: np.ndarray) -> np.ndarray:
        """Per pixel of a yxs page, what each sample is raised by over the lowest of the three, as one number."""
        d = rgb - rgb.min(-1, keepdims=True)
        return _key(d[..., 0].astype(np.uint32), d[..., 1].astype(np.uint32), d[..., 2].astype(np.uint32))

    def _class_ids(self, k: int) -> np.ndarray:
        """Plane k of a class overlay as class ids."""
        rgb = self._pixels(k)
        keys = self._raises(rgb)
        ids = self._lut[keys]
        masked = np.zeros(ids.shape, bool)
        for colour in self._classes or []:      # a class colour over grey 0: the image is masked there
            masked |= (rgb == np.array([c // 2 for c in colour], np.uint8)).all(-1)
        ids[masked | self._outside] = 0
        unfit = ids == 255
        if unfit.any():
            values, counts = np.unique(keys[unfit], return_counts=True)
            raise ValueError(
                f"{self._where(k)}: {int(unfit.sum())} pixels inside the labelled circle are not grey and not a "
                f"half-strength blend of a colour of params.classes {[list(c) for c in self._classes or []]}: "
                f"{_told(values, counts)}. Give every blended colour a class, the k-th entry being id k")
        return ids

    def _instance_ids(self, k: int) -> np.ndarray:
        """Plane k of an instance overlay as the ids of its connected regions of one palette colour."""
        rgb = self._pixels(k).astype(np.int32)
        dr, db = rgb[..., 0] - rgb[..., 1], rgb[..., 2] - rgb[..., 1]
        coloured = (dr != 0) | (db != 0)
        pairs, index = np.unique((dr[coloured] + 255) * 512 + (db[coloured] + 255), return_inverse=True)
        if len(pairs) > PALETTE:
            raise ValueError(f"{self._where(k)} has {len(pairs)} different pairs of sample differences (r - g, "
                             f"b - g) in its {int(coloured.sum())} pixels that are not grey: not objects blended "
                             "with the colours of a small palette, which is what decode 'instances' reads")
        # a palette colour gives one pair over an even grey and one over an odd grey, 1 apart at most: pairs that
        # near are one colour, and a colour is never three pairs
        dy, dx = pairs // 512, pairs % 512
        near = (np.abs(dy[:, None] - dy[None, :]) <= 1) & (np.abs(dx[:, None] - dx[None, :]) <= 1)
        colour = np.arange(len(pairs))
        for _ in range(len(pairs)):
            lowest = np.where(near, colour[None, :], len(pairs)).min(1)
            if (lowest == colour).all():
                break
            colour = lowest
        sizes = np.bincount(colour, minlength=len(pairs))
        if (sizes > 2).any():
            c = int(np.flatnonzero(sizes > 2)[0])
            raise ValueError(f"{self._where(k)}: the sample differences (r - g, b - g) "
                             f"{[(int(dy[i]) - 255, int(dx[i]) - 255) for i in np.flatnonzero(colour == c)]} lie "
                             "within 1 of each other in a chain of three or more, so two palette colours cannot be "
                             "told apart by their differences; decode 'instances' would join their objects")
        kind = np.zeros(coloured.shape, np.int32)
        kind[coloured] = colour[index.reshape(-1)] + 1
        ids, count = _components(kind)
        if count >= PLANE_IDS:
            raise ValueError(f"{self._where(k)} has {count} connected regions; the ids of a plane are "
                             f"{PLANE_IDS} at most")
        ids[ids != 0] += np.uint32(k * PLANE_IDS)
        return ids

    def _decoded(self, k: int) -> np.ndarray:
        """Plane k as it is presented: decoded, and cut to params.box."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        whole = {"grey": self._pixels, "classes": self._class_ids, "instances": self._instance_ids}[self._decode](k)
        (y0, x0), (height, width) = self._origin, self._plane_shape
        plane = whole[y0:y0 + height, x0:x0 + width]
        self._last = (k, plane)
        return plane

    def _unclassed(self) -> ValueError:
        """The error for a class overlay bound without params.classes: what the samples of a few planes spread
        through the stack are raised by, which is what the classes are chosen from."""
        count = min(CENSUS, len(self._urls))
        seen = []
        for k in sorted({(2 * i + 1) * len(self._urls) // (2 * count) for i in range(count)}):
            values, counts = np.unique(self._raises(self._pixels(k))[~self._outside], return_counts=True)
            seen.append(f"plane {k} ({_name(self._urls[k])!r}): {_told(values, counts)}")
        return ValueError(f"params.classes is needed: the pure colour [r, g, b] of class id 1, 2, ... in turn, e.g. "
                          f"{EXAMPLE}. Inside the circle inscribed in the page, {len(seen)} of the "
                          f"{len(self._urls)} planes hold: " + "; ".join(seen))

    def _plane(self, k: int, region: Region) -> np.ndarray:
        return self._decoded(k)[tuple(region.get(a, slice(None)) for a in "yx")].copy()

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel], region)     # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._urls))[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in "yx")
            return np.empty((0,) + np.broadcast_to(np.False_, self._plane_shape)[idx].shape, self.dtype)
        return np.stack(planes)


def _key(r: int | np.ndarray, g: int | np.ndarray, b: int | np.ndarray) -> int | np.ndarray:
    """Three sample differences 0..255 as one number."""
    return (r << 16) | (g << 8) | b


def _told(values: np.ndarray, counts: np.ndarray) -> str:
    """What the samples of some pixels are raised by over their lowest, as text, the most frequent first; a
    raise that is half of a pure colour is named as that colour."""
    order = np.argsort(-counts, kind="stable")
    parts = []
    for i in order[:TOLD]:
        d = (int(values[i]) >> 16, (int(values[i]) >> 8) & 255, int(values[i]) & 255)
        pure = len(set(d) - {0}) == 1 and next(iter(set(d) - {0})) in RAISED
        what = "grey (r = g = b), nothing blended in" if not any(d) else \
            f"(r, g, b) raised by {d} over the lowest sample" + (
                f", a half-strength blend of {[255 if v else 0 for v in d]}" if pure else ", no pure colour's blend")
        parts.append(f"{what}: {int(counts[i])} pixels")
    if len(order) > TOLD:
        parts.append(f"{len(order) - TOLD} more in {int(counts[order[TOLD:]].sum())} pixels")
    return "; ".join(parts)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    decode, pair_urls = params.get("decode"), params.get("pair_urls")
    if decode is not None and decode not in DECODES:
        raise ValueError(f"params.decode must be one of {list(DECODES)}, got {decode!r}")
    classes = _classes(params["classes"]) if params.get("classes") is not None else None
    box = _box(params["box"]) if params.get("box") is not None else None
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls
                                      and all(isinstance(u, str) and u for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be the list of urls of the array this one pairs with, as its "
                         f"binding lists them, got {pair_urls!r}")
    if not src.urls:
        raise ValueError("no url: give the slices, e.g. <zip url>::<folder>/*.tif")
    files = _files(list(src.urls), io, "the urls")
    if pair_urls is not None:
        # the slices of the array this one is bound to pair with, resolved as this array's are; none is opened
        here, there = [n for n, _ in files], [n for n, _ in _files(pair_urls, io, "params.pair_urls")]
        if here != there:
            only_here, only_there = sorted(set(here) - set(there)), sorted(set(there) - set(here))
            raise ValueError(f"the slice numbers of this array ({_runs(here)}) and of params.pair_urls "
                             f"({_runs(there)}) are not the same plane for plane: {len(only_here)} only here "
                             f"{only_here[:SHOWN]}, {len(only_there)} only there {only_there[:SHOWN]}")
    return _Series(io, files, decode, classes, box)
