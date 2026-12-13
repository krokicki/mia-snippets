"""Single-page RGB TIFF files that are a grey image with sparse class annotations painted over it in colour,
chosen by a zip member glob (or a directory glob, or named one by one) and stacked along z in name order, read
as class ids (`zyx` uint8, `yx` for one file).

A pixel whose three samples are equal is the grey image showing through: unlabelled, id 0, whatever its value
(black and white included). Every other pixel is paint, and its id is the place `classes` gives its exact
colour, the first entry being id 1. A painted colour that `classes` does not list raises, and the error counts
the colours of the plane, which is what the classes are chosen from.

A stored member or a plain url is read by range; a deflated member, or a file on a server without Range, is
staged whole (NeedsFetch -> io.fetch).
"""
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 6                   # names quoted per group in an error
FOLDERS = 8                 # folders quoted in an error
COLOURS = 12                # colours of one plane quoted in an error, the most frequent first
CENSUS = 5                  # planes, spread through the stack, whose colours an error at open counts
Region = dict[str, int | slice]
Colour = tuple[int, int, int]
T = TypeVar("T")

EXAMPLE = "[[255, 0, 0], [0, 0, 255]] reads pure red as id 1 and pure blue as id 2"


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


def _stem(url: str) -> str:
    """A file's name without its folders and its extension: what a painted image and its raw image share."""
    name = _name(url)
    return name[:name.rfind(".")] if name.rfind(".") > 0 else name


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


def _files(urls: list[str], io: IO, param: str) -> list[str]:
    """The file urls that `urls` stand for: a glob as its matches in name order without macOS sidecars, any other
    url as itself, in the order given. A glob that matches nothing, or a zip member that is not there, raises
    with what the container holds."""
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
    twice = sorted({u for u in out if out.count(u) > 1})
    if twice:
        raise ValueError(f"{param} name the same file more than once: {twice[:SHOWN]}")
    return out


def _colour(value: object) -> Colour | None:
    """[r, g, b] as a colour; None when the value is not three integers 0..255."""
    if isinstance(value, (list, tuple)) and len(value) == 3 and \
            all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in value):
        return int(value[0]), int(value[1]), int(value[2])
    return None


def _classes(params: dict) -> list[list[Colour]] | None:
    """params.classes as the colours of class 1, 2, ...; None when it is not set."""
    value = params.get("classes")
    if value is None:
        return None
    wrong = ValueError(f"params.classes must be a list whose k-th entry is the painted colour [r, g, b] of class "
                       f"id k (the first is id 1), each sample an integer 0..255, or a list of such colours that "
                       f"are one class: {EXAMPLE}; got {value!r}")
    if not (isinstance(value, list) and value):
        raise wrong
    classes: list[list[Colour]] = []
    for entry in value:
        one = _colour(entry)
        several = [_colour(c) for c in entry] if one is None and isinstance(entry, list) and entry else []
        if one is None and (not several or None in several):
            raise wrong
        classes.append([one] if one is not None else [c for c in several if c is not None])
    if len(classes) > 255:
        raise ValueError(f"params.classes has {len(classes)} entries; the ids are uint8, so 255 classes at most")
    colours = [c for entry in classes for c in entry]
    grey = sorted({c for c in colours if c[0] == c[1] == c[2]})
    if grey:
        raise ValueError(f"params.classes lists {', '.join(map(str, grey))}, which is grey (r = g = b): a grey "
                         "pixel is the image under the paint and is always read as unlabelled, id 0. Paint in a "
                         "grey colour cannot be told from the image by this snippet")
    twice = sorted({c for c in colours if colours.count(c) > 1})
    if twice:
        raise ValueError(f"params.classes lists {', '.join(map(str, twice))} more than once; a colour is one class")
    return classes


class _Layout(NamedTuple):
    height: int
    width: int
    planar: bool                # the samples are stored as separate planes (syx), not per pixel (yxs)

    def __str__(self) -> str:
        return f"uint8 RGB ({self.height}, {self.width}, 3)"


def _layout(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, _Layout]:
    """The one page of a single-image RGB TIFF and its layout; anything else raises, saying what the file is."""
    if len(tif.pages) != 1 or len(tif.series) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages in {len(tif.series)} series; this snippet reads "
                         "files of one page, one painted image per file")
    page = tif.pages[0]
    told = f"a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, " \
           f"photometric {page.photometric.name}"
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF ({told}): its stored values are indices "
                         "into a colour map, which this snippet does not read")
    if page.axes == "YX":
        raise ValueError(f"{where} is a grey image ({told}): it has no colours, so no paint to read. This snippet "
                         "reads the RGB copies that have the annotations painted on them")
    if page.axes not in ("YXS", "SYX") or page.dtype != np.uint8 or page.samplesperpixel != 3 \
            or page.photometric != tifffile.PHOTOMETRIC.RGB:
        raise ValueError(f"{where} is {told}, {page.samplesperpixel} samples per pixel; this snippet reads RGB "
                         "pages of 3 uint8 samples only")
    planar = page.axes == "SYX"
    height, width = page.shape[1:] if planar else page.shape[:2]
    return page, _Layout(int(height), int(width), planar)


def _census(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Of a yxs page: which pixels are paint (their samples differ), the paint colours as 0xRRGGBB in ascending
    order, how many pixels each has, and for each paint pixel the index of its colour."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    paint = (r != g) | (g != b)
    codes = (r[paint].astype(np.uint32) << 16) | (g[paint].astype(np.uint32) << 8) | b[paint]
    colours, index, counts = np.unique(codes, return_inverse=True, return_counts=True)
    return paint, colours, counts, index.reshape(-1)


def _rgb(code: int) -> Colour:
    return code >> 16, (code >> 8) & 255, code & 255


def _told(colours: np.ndarray, counts: np.ndarray, total: int) -> str:
    """The colours of a plane as text, the most frequent first."""
    order = np.argsort(-counts, kind="stable")
    parts = [f"{_rgb(int(colours[i]))} in {int(counts[i])} pixels" for i in order[:COLOURS]]
    if len(order) > COLOURS:
        parts.append(f"{len(order) - COLOURS} more colours in {int(counts[order[COLOURS:]].sum())} pixels (so many "
                     "colours are a blend, an antialiased edge or a colour photograph, not paint in a few colours)")
    grey = total - int(counts.sum())
    return ", ".join(parts + [f"grey (r = g = b, unlabelled) in {grey} pixels"]) + f", of {total} pixels"


class _Painted:
    """The files as one array of class ids. A file is read and classified whole when a read first asks for its
    plane, and the plane classified last is kept: the crops of one plane are read one by one."""

    voxel_size_nm = None        # not read: see the README
    access = "plane"            # a file is one plane, read by range or staged whole
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, urls: list[str], classes: list[list[Colour]] | None):
        self._io, self._urls, self._classes = io, urls, classes
        self._last: tuple[int, np.ndarray] | None = None
        self._layout = self._use(0, lambda tif, where: _layout(tif, where)[1])     # the header; no pixels
        self._plane_shape = (self._layout.height, self._layout.width)
        self.axes = ("z" if len(urls) > 1 else "") + "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self._ids = {(r << 16) | (g << 8) | b: k
                     for k, entry in enumerate(classes or [], start=1) for r, g, b in entry}
        if classes is None:
            raise self._unclassed()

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
                raise ValueError(f"{where} is not a TIFF file ({e}); narrow the urls to the painted images") from None

        try:
            fh: BinaryIO = self._io.open(url)
            try:
                return attempt(fh)
            finally:
                fh.close()
        except NeedsFetch:      # a deflated member, or a server without Range: the whole file
            return attempt(self._io.fetch(url))

    def _pixels(self, k: int) -> np.ndarray:
        """File k decoded as yxs."""
        def decode(tif: tifffile.TiffFile, where: str) -> np.ndarray:
            page, layout = _layout(tif, where)
            if layout != self._layout:
                raise ValueError(f"{where} is {layout}, not {self._layout} as the first file "
                                 f"({self._where(0)}); the files of one array have one shape")
            a = page.asarray()
            return np.moveaxis(a, 0, -1) if layout.planar else a

        rgb = self._use(k, decode)
        if rgb.shape != self._plane_shape + (3,):
            raise ValueError(f"{self._where(k)} decodes to shape {rgb.shape}, {self._plane_shape + (3,)} expected")
        return rgb

    def _decoded(self, k: int) -> np.ndarray:
        """Plane k as class ids."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        rgb = self._pixels(k)
        paint, colours, counts, index = _census(rgb)
        lut = np.array([self._ids.get(int(c), 0) for c in colours], np.uint8)
        unlisted = np.array([int(c) not in self._ids for c in colours], bool)
        if unlisted.any():
            raise ValueError(
                f"{self._where(k)}: {int(counts[unlisted].sum())} pixels are painted in a colour that "
                f"params.classes {[[list(c) for c in entry] for entry in self._classes or []]} does not list: "
                f"{', '.join(str(_rgb(int(c))) for c in colours[unlisted][:COLOURS])}"
                f"{', ...' if int(unlisted.sum()) > COLOURS else ''}. This plane holds "
                f"{_told(colours, counts, paint.size)}. Give every painted colour of the files a class, the k-th "
                "entry being id k, or list several colours in one entry to read them as one class")
        ids = np.zeros(self._plane_shape, np.uint8)
        ids[paint] = lut[index]
        self._last = (k, ids)
        return ids

    def _unclassed(self) -> ValueError:
        """The error for a binding without params.classes: the colours of a few planes spread through the stack,
        which is what the classes are chosen from."""
        count = min(CENSUS, len(self._urls))
        seen = []
        for k in sorted({(2 * i + 1) * len(self._urls) // (2 * count) for i in range(count)}):
            paint, colours, counts, _ = _census(self._pixels(k))
            seen.append(f"plane {k} ({_name(self._urls[k])!r}): {_told(colours, counts, paint.size)}")
        return ValueError(f"params.classes is needed: the painted colour [r, g, b] of class id 1, 2, ... in turn, "
                          f"e.g. {EXAMPLE}. A grey pixel (r = g = b) is the image under the paint and is id 0. "
                          f"{len(seen)} of the {len(self._urls)} planes hold: " + "; ".join(seen))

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


def open_array(src: Source, io: IO) -> Array:
    classes, pair_urls = _classes(src.params), src.params.get("pair_urls")
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls
                                      and all(isinstance(u, str) and u for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be the list of urls of the array this one pairs with, as its "
                         f"binding lists them, got {pair_urls!r}")
    if not src.urls:
        raise ValueError("no url: give the painted images, e.g. <zip url>::annotated/*.tif")
    urls = _files(list(src.urls), io, "the urls")
    if pair_urls is not None:
        # the files of the array this one is bound to pair with, resolved as this array's are; none is opened
        here, there = [_stem(u) for u in urls], [_stem(u) for u in _files(pair_urls, io, "params.pair_urls")]
        if here != there:
            only_here, only_there = [s for s in here if s not in set(there)], [s for s in there if s not in set(here)]
            at = next((i for i, (a, b) in enumerate(zip(here, there)) if a != b), min(len(here), len(there)))
            raise ValueError(f"the {len(here)} files of this array and the {len(there)} of params.pair_urls do not "
                             f"pair plane for plane by file name (without folders and extension): {len(only_here)} "
                             f"only here {only_here[:SHOWN]}, {len(only_there)} only there {only_there[:SHOWN]}; "
                             f"the first plane that differs is {at} ({here[at:at + 1]} here, {there[at:at + 1]} "
                             "there)")
    return _Painted(io, urls, classes)
