"""Marks drawn in colour on a copy of a picture, read as a label: JPEG overlays chosen by glob from the members
of a zip, each beside the JPEG it was drawn on, one overlay per z plane.

An overlay is the picture again with some pixels painted in a few pure colours (solid blue and red discs on
the nuclei of a stained smear, for example). Both files are lossy colour JPEGs, so a painted pixel does not
hold the mark's colour exactly and the picture under it is itself coloured: neither an exact colour match nor
"the samples differ" finds the marks. This snippet reads the overlay and its picture and asks of each pixel
how far its colour has moved from the picture's colour towards a mark's colour:

    a = (overlay - picture) . (mark - picture) / |mark - picture|^2

which is 0 where the overlay still shows the picture and 1 where it shows the pure mark colour. A pixel is a
mark of the colour with the largest `a` when that `a` is at least `params.alpha` and the pixel differs from the
picture by at least `params.min_diff` in some sample. Pixels that differ that much without being a mark or
lying beside one are counted, and more than `params.max_unmarked` of them raise with their colours: a mark
colour the binding does not name, or an overlay that is not this picture.

`open_array` reads each zip's directory and the first overlay's JPEG header; `read` decodes the planes it needs.
"""
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NEAR = 3            # pixels: a differing pixel this close to a mark is the mark's blurred edge, not a finding
SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}       # the JPEG markers that start a frame header


def _frame(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(Y, X, samples, bits) from a JPEG's frame header. Nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xFF:                      # a fill byte before a marker
            i += 1
            continue
        if marker in SOF and i + 10 <= len(data):
            return (int.from_bytes(data[i + 5:i + 7], "big"), int.from_bytes(data[i + 7:i + 9], "big"),
                    data[i + 9], data[i + 4])
        if marker == 0xDA:                      # the scan starts: no frame header came before it
            break
        i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    raise ValueError(f"{name}: no JPEG frame header found")


def _near(mask: np.ndarray, r: int) -> np.ndarray:
    """`mask` grown by r pixels (a square)."""
    out = mask
    for _ in range(r):
        p = np.pad(out, 1)
        rows = p[:-2] | p[1:-1] | p[2:]
        out = rows[:, :-2] | rows[:, 1:-1] | rows[:, 2:]
    return out


class _Marks:
    """One overlay per z plane, each read with its picture as the (Y, X) ids of the marks drawn on it."""

    def __init__(self, files: list[tuple[ZipFile, str, str, str]], colors: list[list[int]], ids: list[int],
                 alpha: float, min_diff: int, max_unmarked: int):
        self._files = files                     # (open zip, its url, overlay member, picture member) per z plane
        self._colors = np.array(colors, np.float32)
        self._ids = np.array([0] + ids, np.uint8)
        self._alpha, self._min_diff, self._max_unmarked = alpha, min_diff, max_unmarked
        self._last: tuple[int, np.ndarray] | None = None        # the last plane made: a crop reads it twice
        ny, nx, samples, bits = _frame(files[0][0].read(files[0][2]), self._name(0, 2))
        if samples != 3 or bits != 8:
            raise ValueError(f"{self._name(0, 2)}: a JPEG of {samples} sample(s) at {bits} bits; marks are told "
                             "from the picture by colour, so this snippet reads 8-bit three-sample JPEGs only")
        self._plane_shape = (ny, nx)
        self.axes = "zyx" if len(files) > 1 else "yx"           # as jpeg-zip-glob does for the pictures
        self.shape = ((len(files),) if len(files) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, not a pixel size
        self.access = "plane"           # one file pair per plane: any y/x region costs decoding both images

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _name(self, k: int, which: int) -> str:
        return f"{self._files[k][1]}::{self._files[k][which]}"

    def _rgb(self, k: int, which: int) -> np.ndarray:
        """The overlay (which = 2) or the picture (3) of plane k as float32 (Y, X, 3)."""
        data = self._files[k][0].read(self._files[k][which])    # zipfile inflates the member and checks its CRC
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{self._name(k, which)} is not a JPEG (starts {data[:4]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != self._plane_shape + (3,) or a.dtype != np.uint8:
            raise ValueError(f"{self._name(k, which)}: decoded as {a.dtype} {a.shape}, not uint8 "
                             f"{self._plane_shape + (3,)} as the first overlay's header gives it; an overlay "
                             "and the picture it was drawn on must be colour JPEGs of one size, and all files "
                             "of one array must agree")
        return a.astype(np.float32)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) uint8: the id of the mark colour drawn on each pixel, 0 where there is none."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        over, pic = self._rgb(k, 2), self._rgb(k, 3)
        moved = over - pic
        differs = np.abs(moved).max(axis=2) >= self._min_diff
        best = np.zeros(self._plane_shape, np.float32)          # the largest a of a pixel, and whose it is
        which = np.zeros(self._plane_shape, np.intp)
        for n, color in enumerate(self._colors, 1):
            way = color - pic
            length = (way * way).sum(axis=2)
            a = (moved * way).sum(axis=2) / np.maximum(length, 1)   # 0 where the picture has the mark's colour
            take = a > best
            best[take], which[take] = a[take], n
        which[(best < self._alpha) | ~differs] = 0
        unmarked = differs & ~_near(which > 0, NEAR)
        if (count := int(unmarked.sum())) > self._max_unmarked:
            ys, xs = np.nonzero(unmarked)
            seen = Counter(map(tuple, (np.rint(over[unmarked] / 127.5) * 127.5 + 0.5).astype(int).tolist()))
            raise ValueError(
                f"{self._name(k, 2)}: {count} pixels differ from {self._files[k][3]!r} by {self._min_diff} or "
                f"more in a sample and are neither a mark of params.colors {self._colors.astype(int).tolist()} "
                f"nor within {NEAR} pixels of one (y {ys.min()}..{ys.max()}, x {xs.min()}..{xs.max()}; "
                f"params.max_unmarked is {self._max_unmarked}). Their colours in the overlay, each sample "
                "rounded to 0, 128 or 255, with pixel counts: "
                + ", ".join(f"{list(c)}: {n}" for c, n in seen.most_common(6))
                + ". Either the overlay has marks of a colour params.colors does not name (add it), or it is "
                "not this picture with marks drawn on it (params.image names another file)")
        self._last = (k, self._ids[which])
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _offers(names: list[str]) -> str:
    """What a zip holds, for an error: its most common file names and a few whole member names."""
    files = [n for n in names if not n.endswith("/")]
    common = Counter(n.rpartition("/")[2] for n in files).most_common(16)
    return (f"its {len(files)} members are named " + ", ".join(f"{b!r} ({c})" for b, c in common)
            + (", ..." if len(common) == 16 else "") + f"; the first are {sorted(files)[:3]}")


def _params(p: dict) -> tuple[str, str, list[list[int]], list[int], float, int, int]:
    """The binding's params, checked; an error says what each must be."""
    glob, image, colors = p.get("glob"), p.get("image"), p.get("colors")
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob must be a pattern over the zip's member names that matches the overlays, "
                         f"such as 'data/*/GroundTruth.jpg', got {glob!r}")
    if not isinstance(image, str) or not image or "/" in image:
        raise ValueError("params.image must be the file name (no folder) of the picture each overlay was drawn "
                         f"on, found in the overlay's own folder, such as 'Original.jpg', got {image!r}")

    def color(c: object) -> bool:
        return (isinstance(c, list) and len(c) == 3
                and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in c))
    if not isinstance(colors, list) or not colors or not all(color(c) for c in colors) \
            or len({tuple(c) for c in colors}) != len(colors):
        raise ValueError("params.colors must list the colours the marks were drawn in, each as [r, g, b] of "
                         f"0..255 and no colour twice, such as [[0, 0, 255], [255, 0, 0]], got {colors!r}. A "
                         "read with a colour missing fails and names the colours of the marks it did not "
                         "explain")
    ids = p.get("ids", list(range(1, len(colors) + 1)))
    if not isinstance(ids, list) or len(ids) != len(colors) \
            or not all(isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 255 for v in ids):
        raise ValueError(f"params.ids must give one label value of 1..255 for each of the {len(colors)} "
                         f"params.colors, in their order ([1, 1] for one binary mask of two colours), got {ids!r}")
    alpha, min_diff, max_unmarked = p.get("alpha", 0.5), p.get("min_diff", 40), p.get("max_unmarked", 100)
    if isinstance(alpha, bool) or not isinstance(alpha, (int, float)) or not 0 < alpha <= 1:
        raise ValueError(f"params.alpha must be a number above 0 and at most 1, got {alpha!r}")
    if isinstance(min_diff, bool) or not isinstance(min_diff, int) or not 1 <= min_diff <= 255:
        raise ValueError(f"params.min_diff must be a whole number of 1..255, got {min_diff!r}")
    if isinstance(max_unmarked, bool) or not isinstance(max_unmarked, int) or max_unmarked < 0:
        raise ValueError(f"params.max_unmarked must be a whole number of 0 or more, got {max_unmarked!r}")
    return glob, image, colors, ids, float(alpha), min_diff, max_unmarked


def open_array(src: Source, io: IO) -> Array:
    glob, image, colors, ids, alpha, min_diff, max_unmarked = _params(src.params)
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the overlays (at most one '::'); the "
                             "pattern for the overlays inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[ZipFile, str, str, str]] = []
    for url in urls:
        z = _open_zip(url, io)
        names = z.namelist()
        listed = set(names)
        overlays = [n for n in names if not n.endswith("/") and fnmatchcase(n, glob)]
        if not overlays:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offers(names)}")
        pairs = [(n[:len(n) - len(n.rpartition('/')[2])] + image, n) for n in overlays]   # (picture, overlay)
        if same := [n for pic, n in pairs if pic == n]:
            raise ValueError(f"params.glob {glob!r} matches the picture itself, {same[0]!r} in {url}; it must "
                             f"match the overlays, and params.image ({image!r}) names the picture beside each")
        if missing := [n for pic, n in pairs if pic not in listed]:
            folder = missing[0][:len(missing[0]) - len(missing[0].rpartition("/")[2])]
            beside = sorted(m[len(folder):] for m in names if m.startswith(folder) and "/" not in m[len(folder):]
                            and m != folder)
            raise ValueError(f"{len(missing)} of the {len(overlays)} overlays that params.glob {glob!r} matches "
                             f"in {url} have no picture {image!r} (params.image) in their folder, e.g. "
                             f"{missing[0]!r}, whose folder holds {beside[:40]}")
        if len({pic for pic, _ in pairs}) != len(pairs):
            twice = Counter(pic for pic, _ in pairs).most_common(1)[0][0]
            raise ValueError(f"params.glob {glob!r} matches more than one overlay of a picture in {url}: "
                             f"{sorted(n for pic, n in pairs if pic == twice)} are all beside {twice!r}; one "
                             "array has one overlay per picture")
        # ordered by the picture's name, as a glob over the pictures sorts them: plane k is the overlay of
        # picture k of the raw array bound with that glob
        files += [(z, url, n, pic) for pic, n in sorted(pairs)]
    return _Marks(files, colors, ids, alpha, min_diff, max_unmarked)
