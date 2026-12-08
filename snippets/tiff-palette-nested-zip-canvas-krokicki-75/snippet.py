"""Single-page 8-bit grey TIFF files of differing height and width, members of one zip that may itself be a member
of another zip (`<outer zip url>::<inner zip member>`), one file per z plane. A palette TIFF (photometric 3) is
read only when its colormap is the grey ramp, entry i being grey level i, so the stored indices are the grey values.

The one url names the zip and `params.members` is an fnmatch pattern over its member names; the sorted names are
the z planes. A zip that cannot be read by range (a deflated inner zip) is staged whole with `io.fetch`.

An array has one shape, so every plane is a canvas: a file's pixels sit unchanged at the top left of its plane,
pixel (y, x) of the file at (y, x) of the plane, and the rest of the plane is 0. Nothing is cropped or resampled.
The snippet measures the files itself: `open_array` reads every matched member's TIFF header (no pixel is
decoded), so the canvas defaults to the largest height and width, and the files can be divided by size into
arrays with tight canvases: `canvas` with `oversize: skip` leaves out the files that do not fit it and
`larger_than` those that fit a smaller one.
"""
from fnmatch import fnmatchcase
from io import BufferedReader, BytesIO, RawIOBase
from weakref import WeakKeyDictionary
from zipfile import BadZipFile, ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 40          # folders or names listed in an error before it is cut
PALETTE, MINISBLACK = 3, 1      # TIFF PhotometricInterpretation

Files = list[tuple[str, tuple[int, int]]]       # (member name, (height, width)), in name order
# what one job's `io` has measured, by (url, params.members): the arrays of a binding that divide one zip by
# size share one pass over its headers
_MEASURED: WeakKeyDictionary = WeakKeyDictionary()


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What a zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: dict[str, int] = {}
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        pattern = f"{folder}{slash}*" + (f".{ext}" if ext else "")
        count[pattern] = count.get(pattern, 0) + 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())]) or "no files"


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, a plain url or `<outer zip url>::<inner zip member>`: read by range when it can be (in
    the 1 MiB blocks `io` keeps), else staged whole (a deflated inner zip, a server without Range)."""
    outer, _, inner = url.partition("::")
    if "::" in inner or any(ch in inner for ch in GLOB_CHARS):
        raise ValueError(f"the url names one zip, plain or as '<outer zip url>::<inner zip member>', and the files "
                         f"in it are chosen by params.members, not in the url; got {url}")
    try:
        try:
            fh = io.open(url)
        except NeedsFetch:
            return ZipFile(io.fetch(url))
        # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
        return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)
    except KeyError:
        if not inner:
            raise
        files = [n for n in io.list(outer) if not n.endswith("/")]
        raise ValueError(f"{outer} has no member {inner!r}; it holds: {_cut(files)}") from None
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the TIFF files") from None


def _grey_ramp(colormap: np.ndarray | None) -> bool:
    """Whether a palette shows index i as grey level i: 256 entries whose red, green and blue all have i as their
    high byte (the entries are 16-bit; i * 257 and i * 256 are both written)."""
    return (colormap is not None and colormap.shape == (3, 256) and colormap.dtype.kind == "u"
            and bool(((colormap >> 8) == np.arange(256)).all()))


def _page(data: bytes, name: str) -> tifffile.TiffPage:
    """The one page of the TIFF in `data`, checked to be what this snippet returns unchanged: grey samples, or
    palette indices whose colormap is the grey ramp. The page is read from its header; no pixel is decoded."""
    try:
        tif = tifffile.TiffFile(BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name}: not a TIFF file ({e}); params.members must match TIFF files only") from None
    page = tif.pages[0]
    if len(tif.pages) != 1 or len(page.shape) != 2:
        raise ValueError(f"{name}: {len(tif.pages)} pages, the first of shape {tuple(page.shape)}; this snippet "
                         "reads single-page files with one sample per pixel only")
    photometric = int(page.photometric)
    if photometric == PALETTE:
        if not _grey_ramp(page.colormap):
            cm = page.colormap
            shown = "none" if cm is None else (f"{cm.shape[1]} entries, the first (r, g, b) "
                                               f"{[tuple(int(v) for v in cm[:, i]) for i in range(min(3, cm.shape[1]))]}")
            raise ValueError(f"{name}: a palette TIFF whose colormap is not the grey ramp (entry i = grey level "
                             f"i) of 256 entries; colormap: {shown}. Its indices are not grey values, and this "
                             "snippet applies no colormap")
    elif photometric != MINISBLACK:
        raise ValueError(f"{name}: photometric {page.photometric.name}; this snippet reads grey (MINISBLACK) files "
                         "and palette files with a grey ramp")
    return page


def _spread(sizes: list[tuple[int, int]]) -> str:
    """The heights and widths of some files, for an error: smallest, quartiles, largest."""
    def one(values: list[int]) -> str:
        v, n = sorted(values), len(values)
        return f"{v[0]} to {v[-1]} (quartiles {v[n // 4]}, {v[n // 2]}, {v[(3 * n) // 4]})"
    return f"heights {one([h for h, _ in sizes])}, widths {one([w for _, w in sizes])}"


def _fits(hw: tuple[int, int], box: tuple[int, int]) -> bool:
    return hw[0] <= box[0] and hw[1] <= box[1]


def _measure(z: ZipFile, url: str, pattern: object, io: IO) -> tuple[Files, np.dtype]:
    """The members `pattern` matches with the height and width their TIFF headers give, and their one dtype.
    Every matched member is read (inflated, its CRC checked) and checked by `_page`; no pixel is decoded."""
    try:
        memo = _MEASURED.setdefault(io, {})
    except TypeError:           # an `io` that takes no weak reference: measured anew for each array
        memo = {}
    names = [n for n in z.namelist() if not n.endswith("/")]
    if not isinstance(pattern, str):        # left out, or not a pattern: the error says what the zip holds
        matched = []
    elif (url, pattern) in memo:
        return memo[url, pattern]
    else:
        matched = sorted(n for n in names if fnmatchcase(n, pattern))
    if not matched:
        raise ValueError(f"params.members {pattern!r} must be an fnmatch pattern over the zip's member names that "
                         f"matches the TIFF files of the array ('*' also crosses '/'). {url} holds: {_offers(names)}")
    files: Files = []
    dtypes: dict[str, str] = {}             # dtype -> the first file that has it
    for name in matched:
        page = _page(z.read(name), f"{url}::{name}")
        files.append((name, (int(page.shape[0]), int(page.shape[1]))))
        dtypes.setdefault(np.dtype(page.dtype).name, name)
    if len(dtypes) != 1:
        raise ValueError(f"{url}: the files params.members matches differ in dtype ({dtypes}: each with the first "
                         "file that has it); an array has one dtype, so choose the files of one with params.members")
    memo[url, pattern] = files, np.dtype(next(iter(dtypes)))
    return memo[url, pattern]


def _select(files: Files, url: str, canvas: tuple[int, int] | None, larger_than: tuple[int, int] | None,
            skip_oversize: bool, count: int | None) -> tuple[Files, tuple[int, int]]:
    """The array's files in name order, and its canvas."""
    measured = f"the {len(files)} files params.members matches have {_spread([hw for _, hw in files])}"
    kept = [f for f in files if larger_than is None or not _fits(f[1], larger_than)]
    if canvas is not None:
        over = [f for f in kept if not _fits(f[1], canvas)]
        if over and not skip_oversize:
            name, (h, w) = max(over, key=lambda f: f[1][0] * f[1][1])
            raise ValueError(f"{url}: {len(over)} of {len(kept)} files are larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]} (height x width), e.g. {name} with {h}x{w}; nothing is "
                             "cropped, so give a canvas that holds the largest file (or none: the snippet takes "
                             "the largest height and width), or oversize: skip to leave such files to another "
                             f"array. {measured[0].upper()}{measured[1:]}")
        kept = [f for f in kept if _fits(f[1], canvas)]
    if not kept:
        raise ValueError(f"{url}: no file is left by params.canvas, larger_than and oversize; {measured}")
    if count is not None and len(kept) != count:
        raise ValueError(f"{url}: {len(kept)} files are selected, not params.count {count}: the zip changed, or "
                         f"the binding is wrong; {measured}")
    if canvas is None:
        canvas = (max(h for _, (h, _) in kept), max(w for _, (_, w) in kept))
    return kept, canvas


class _Planes:
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the resolution fields of such cut-outs describe print size (96 dpi), not the optics

    def __init__(self, z: ZipFile, url: str, files: Files, canvas: tuple[int, int], dtype: np.dtype):
        self._zip, self._url, self._files, self._canvas, self.dtype = z, url, files, canvas, dtype
        self.shape = (len(files), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._files))[sel])[idx]   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._canvas, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k at the top left of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name, measured = self._files[k]
        where = f"{self._url}::{name}"
        page = _page(self._zip.read(name), where)       # zipfile inflates the member and checks its CRC
        a = np.asarray(page.asarray())      # a palette file's indices: its colormap was checked to be the grey ramp
        if a.shape != measured or a.dtype != self.dtype:
            raise ValueError(f"{where}: decoded as {a.shape} {a.dtype}, not the {measured} {self.dtype} its header "
                             "gave at open")
        plane = np.zeros(self._canvas, self.dtype)
        plane[:a.shape[0], :a.shape[1]] = a
        self._last = (k, plane)
        return plane


def _box(value: object, what: str) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2 and all(
        isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)
    if not ok:
        raise ValueError(f"params.{what} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1:
        raise ValueError(f"this snippet takes one url, the zip that holds the TIFF files; got {list(src.urls)}")
    url = src.urls[0]
    canvas = _box(p["canvas"], "canvas") if p.get("canvas") is not None else None
    larger_than = _box(p["larger_than"], "larger_than") if p.get("larger_than") is not None else None
    if p.get("oversize") not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' when given, got {p['oversize']!r}")
    if p.get("oversize") is not None and canvas is None:
        raise ValueError("params.oversize: skip leaves out the files that do not fit params.canvas, so it needs one")
    if canvas is not None and larger_than is not None and _fits(canvas, larger_than):
        raise ValueError(f"params.canvas {list(canvas)} fits in params.larger_than {list(larger_than)}, so no file "
                         "can be both larger than the one and within the other")
    count = p.get("count")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    z = _open_zip(url, io)
    files, dtype = _measure(z, url, p.get("members"), io)
    kept, canvas = _select(files, url, canvas, larger_than, p.get("oversize") == "skip", count)
    return _Planes(z, url, kept, canvas, dtype)
