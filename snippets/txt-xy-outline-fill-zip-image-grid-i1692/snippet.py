"""The outline that a text file holds for each image of one zip, filled on that image's grid: a label of one
plane per image (`zyx`, uint8: 1 inside the outline and on it, 0 elsewhere).

An outline file is headerless text, one point per line as two whole numbers `x y` separated by spaces or tabs: x
the column and y the row of a pixel of the image, the rows counted from the top of the picture. The points are
joined in file order and the last to the first. The files say neither what the numbers count from nor whether a
file is one outline, so both are checked on the files and refused where they cannot be told (README):

- what the numbers count from: 0 when some coordinate of the set is 0, 1 when some coordinate equals the image's
  width or height, and `params.origin` where the files show neither;
- one outline: a file whose successive points (and its last and first) are all neighbouring pixels is one traced,
  closed outline: there is no place in it where a second could begin. A file whose points are corners, further
  apart, is one polygon. A traced file with breaks in it is refused. Either kind must go round its inside once:
  a pixel that the outline goes round twice, or the other way, is refused.

An image and its outline file belong together by the whole number their file names begin with. The planes are in
the order of the image member names sorted as strings, and the grid is the first image's height and width, read
from its PNG or BMP header; no pixel of an image is decoded.
"""
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "txt-xy-outline-fill-zip-image-grid-i1692"
PNG = b"\x89PNG\r\n\x1a\n"
BMP = b"BM"
HEADER = 54             # the bytes that state either format's size: a PNG's IHDR ends at 33, a BMP's header at 54
SHOWN = 40              # folders listed in an error before it is cut
FEW = 5                 # lines, breaks or files named in an error before it is cut
LINE = re.compile(r"[ \t]*(\d+)[ \t]+(\d+)[ \t]*")
NUMBER = re.compile(r"\d+")


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders, with the number and the extensions of the files directly in each."""
    count: dict[str, Counter] = {}
    for n in names:
        folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
        leaf = n.rpartition("/")[2]
        count.setdefault(folder, Counter())["." + leaf.rpartition(".")[2] if "." in leaf else "no extension"] += 1
    shown = [f"{folder} ({', '.join(f'{k} {ext}' for ext, k in sorted(exts.items()))})"
             for folder, exts in sorted(count.items())]
    return "; ".join(shown[:SHOWN]) + (f"; ... ({len(shown)} folders)" if len(shown) > SHOWN else "")


def _some(items: list[str]) -> str:
    return ", ".join(items[:FEW]) + (f", ... ({len(items)} in all)" if len(items) > FEW else "")


# ---- the grid

def _size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) of a PNG or a BMP from its first HEADER bytes. Only the size is read: any PNG and any BMP
    with a BITMAPINFOHEADER or later has it in the same place, whatever its pixels are."""
    if head[:8] == PNG:
        if len(head) < 24 or head[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without an IHDR chunk in its first {len(head)} bytes")
        width, height = struct.unpack_from(">II", head, 16)
    elif head[:2] == BMP:
        if len(head) < 26 or struct.unpack_from("<I", head, 14)[0] < 40:
            raise ValueError(f"{name}: a BMP whose header is not a BITMAPINFOHEADER or later (its first "
                             f"{len(head)} bytes: {head[:18]!r}); {NAME} reads the size from that header only")
        width, height = struct.unpack_from("<ii", head, 18)
        height = abs(height)        # a positive height says the bottom row is stored first, not another size
    else:
        raise ValueError(f"{name} is neither a PNG nor a BMP (starts {head[:8]!r}); {NAME} takes the grid of an "
                         "outline from the header of a PNG or BMP image")
    if width <= 0 or height <= 0:
        raise ValueError(f"{name}: its header gives {width}x{height} (width x height)")
    return height, width


# ---- one outline file

def _points(data: bytes, name: str) -> np.ndarray:
    """The points of an outline file as (N, 2) int64, x then y, as written. N = 0 for a file without a line."""
    text = data.decode("latin-1")
    if text.startswith("\xef\xbb\xbf"):         # a UTF-8 byte order mark
        text = text[3:]
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    out = np.empty((len(lines), 2), np.int64)
    for k, line in enumerate(lines):
        m = LINE.fullmatch(line)
        if m is None:
            raise ValueError(
                f"{name}: line {k + 1} is {line[:80]!r}, not two whole numbers 'x y' separated by spaces or tabs. "
                f"{NAME} reads headerless outline files of one point per line only: a header, an empty line "
                "between points (which may part two outlines), other separators, further columns, signs and "
                "fractional coordinates are not read")
        out[k] = int(m.group(1)), int(m.group(2))
    return out


def _kind(p: np.ndarray, lines: np.ndarray, name: str) -> str:
    """'traced' for a closed chain of neighbouring pixels, 'drawn' for the corners of a polygon. Raises for a
    chain with breaks, which is not one outline, and for fewer than three corners.

    `p` are the corners of the closed path, `lines` the line each stands on in the file."""
    if len(p) <= 1:
        return "traced"                         # no point, or one pixel
    step = np.abs(np.roll(p, -1, axis=0) - p).max(axis=1)       # to the next point; the last entry closes the path
    far = np.flatnonzero(step > 1)
    if not far.size:
        return "traced"
    if 2 * far.size <= len(p):                  # at least half of the steps go to a neighbouring pixel
        shown = []
        for i in far[:FEW].tolist():
            j = (i + 1) % len(p)
            shown.append(f"line {lines[i]} ({p[i, 0]} {p[i, 1]}) to line {lines[j]} ({p[j, 0]} {p[j, 1]})"
                         + (", the last point to the first" if j == 0 else ""))
        raise ValueError(
            f"{name}: {len(p) - far.size} of the {len(p)} steps between successive points go to a neighbouring "
            f"pixel and {far.size} do not: {', '.join(shown)}"
            + (f", ... ({far.size} in all)" if far.size > FEW else "")
            + ". "
            "A pixel-by-pixel outline with breaks is several outlines in one file, or one that is not closed, or "
            f"one with its straight runs left out; the file does not say which, and {NAME} fills a file only when "
            "every step goes to a neighbouring pixel (one traced, closed outline) or when fewer than half do (the "
            "corners of one polygon)")
    if len(p) < 3:
        raise ValueError(f"{name}: {len(p)} points further apart than neighbouring pixels are not an outline; a "
                         "polygon has at least three corners")
    return "drawn"


def _wind(p: np.ndarray, ya: int, yb: int, xa: int, xb: int) -> tuple[np.ndarray, np.ndarray]:
    """For the pixels of rows [ya, yb) and columns [xa, xb): how often the closed path through `p` (pixel indices,
    x then y) goes round each pixel's centre, as (rows, columns) int32, and whether the centre lies on the path.

    Exact, in whole numbers: an edge counts for the rows from its upper end up to, not including, its lower end,
    +1 when it runs down and -1 when it runs up, on the pixels to the left of where it crosses the row."""
    rows, cols = yb - ya, xb - xa
    on = np.zeros((rows, cols), bool)
    acc = np.zeros((rows, cols + 1), np.int32)
    if not len(p) or rows <= 0 or cols <= 0:
        return acc[:, :cols], on
    x0, y0 = p[:, 0], p[:, 1]
    dx, dy = np.roll(x0, -1) - x0, np.roll(y0, -1) - y0
    # the pixel centres on the path: the whole-number points of every edge but its far end, which the next begins
    g = np.maximum(np.gcd(np.abs(dx), np.abs(dy)), 1)
    e = np.repeat(np.arange(len(p)), g)
    k = np.arange(len(e)) - np.repeat(np.cumsum(g) - g, g)
    px, py = x0[e] + k * (dx[e] // g[e]), y0[e] + k * (dy[e] // g[e])
    inside = (py >= ya) & (py < yb) & (px >= xa) & (px < xb)
    on[py[inside] - ya, px[inside] - xa] = True
    # the crossings of every edge with the rows of the window
    top, bottom = np.maximum(np.minimum(y0, y0 + dy), ya), np.minimum(np.maximum(y0, y0 + dy), yb)
    n = np.maximum(bottom - top, 0)             # 0 for a level edge and for one outside the rows
    e = np.repeat(np.arange(len(p)), n)
    y = np.arange(len(e)) - np.repeat(np.cumsum(n) - n, n) + top[e]
    # the edge crosses row y at x0 + (y - y0) * dx / dy; the pixels left of it are those before the next whole number
    cross = x0[e] - (-((y - y0[e]) * dx[e]) // dy[e])
    np.add.at(acc, (y - ya, np.clip(cross - xa, 0, cols)), np.sign(dy[e]).astype(np.int32))
    np.cumsum(acc, axis=1, out=acc)
    return acc[:, -1:] - acc[:, :cols], on


class _Outline:
    """The outline of one image: its corners as pixel indices, checked at open to go round its inside once."""

    def __init__(self, data: bytes, name: str):
        self.name = name
        p = _points(data, name)                 # as written: what they count from is settled over the whole set
        keep = np.ones(len(p), bool)
        if len(p) > 1:      # a point written twice in a row (the last is before the first) adds nothing to a path
            keep = np.any(p != np.roll(p, 1, axis=0), axis=1)
            keep[0] |= not keep.any()           # every point the same one
        self.p, self.lines = p[keep], np.flatnonzero(keep) + 1
        self.kind = _kind(self.p, self.lines, name)

    def place(self, origin: int) -> None:
        """Counts the points from 0 and checks that the outline has one inside."""
        self.p = self.p - origin
        if not len(self.p):
            return
        (xa, ya), (xb, yb) = self.p.min(axis=0).tolist(), (self.p.max(axis=0) + 1).tolist()
        wind, on = _wind(self.p, ya, yb, xa, xb)
        found = np.unique(wind[~on]).tolist()
        if not set(found) <= {0, 1} and not set(found) <= {0, -1}:
            y, x = np.argwhere(~on & ~np.isin(wind, (0, 1) if 1 in found else (0, -1)))[0].tolist()
            raise ValueError(
                f"{self.name}: its {len(self.p)} points, joined in file order and the last to the first, do not go "
                f"round their inside once: the path goes round the pixel x={x + xa + origin} y={y + ya + origin} "
                f"{wind[y, x]} times (over all pixels: {', '.join(map(str, found))}). A path that crosses itself "
                "or lies over itself is not one outline (it may be several joined, or one whose points are out of "
                f"order), and which pixels are inside it is not defined; {NAME} does not fill it")

    def fill(self, ya: int, yb: int, xa: int, xb: int) -> np.ndarray:
        wind, on = _wind(self.p, ya, yb, xa, xb)
        return ((wind != 0) | on).astype(np.uint8)


# ---- the array

class _Planes:
    """One image per z plane: 1 on the pixels whose centre is inside the image's outline or on it, 0 elsewhere."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # an outline is a deflated zip member, read whole for any region of its plane
    voxel_size_nm = None        # the text files hold pixels, and no image file here states a pixel size (README)

    def __init__(self, z: ZipFile, url: str, images: list[str], outlines: list[_Outline], size: tuple[int, int]):
        self._z, self._url, self._images, self._outlines, self._size = z, url, images, outlines, size
        self.shape = (len(images), *size)
        self._checked = {0}     # the planes whose image is known to have the grid's size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        h, w = self._size
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        ys, xs = np.arange(h)[y], np.arange(w)[x]       # IndexError when out of range, like numpy
        yi, xi = np.atleast_1d(ys), np.atleast_1d(xs)
        planes = range(len(self._images))[z]            # an index, not a slice, drops its axis
        if not yi.size or not xi.size or (isinstance(z, slice) and not planes):
            return np.zeros(((len(planes),) if isinstance(z, slice) else ()) + ys.shape + xs.shape, self.dtype)
        ya, yb, xa, xb = int(yi.min()), int(yi.max()) + 1, int(xi.min()), int(xi.max()) + 1

        def plane(k: int) -> np.ndarray:
            self._same_size(k)
            box = self._outlines[k].fill(ya, yb, xa, xb)[np.ix_(yi - ya, xi - xa)]
            return box.reshape(ys.shape + xs.shape)

        return np.stack([plane(k) for k in planes]) if isinstance(z, slice) else plane(planes)

    def _same_size(self, k: int) -> None:
        """An outline is drawn on the grid of its own image: the image of plane k must have the first one's size."""
        if k in self._checked:
            return
        member = self._images[k]
        with self._z.open(member) as fh:
            size = _size(fh.read(HEADER), f"{self._url}::{member}")
        if size != self._size:
            raise ValueError(f"{self._url}::{member} is {size[0]}x{size[1]} (height x width), but the array's first "
                             f"image {self._images[0]} is {self._size[0]}x{self._size[1]}; the images of one array "
                             "must agree (nothing is padded or resampled), so params.images must choose images of "
                             "one size")
        self._checked.add(k)


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _choose(names: list[str], url: str, params: dict, key: str, example: str) -> list[str]:
    """The members that params[key] matches, sorted as strings."""
    pattern = params.get(key)
    if pattern is None:
        raise ValueError(f"params.{key} is required: the member name pattern of the "
                         f"{'images' if key == 'images' else 'outline text files'}, such as {example!r}; {url} has "
                         f"{_folders(names)}")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{key} must be a member name pattern such as {example!r}, got {pattern!r}")
    chosen = sorted(n for n in names if fnmatchcase(n, pattern))
    if not chosen:
        raise ValueError(f"no member of {url} matches params.{key} {pattern!r}; the zip has {_folders(names)}")
    return chosen


def _numbers(members: list[str], what: str, key: str) -> dict[int, str]:
    """Each member under the whole number its file name begins with, which joins an image to its outline."""
    out: dict[int, str] = {}
    for member in members:
        m = NUMBER.match(member.rpartition("/")[2])
        if m is None:
            raise ValueError(f"the file name of the {what} {member} does not begin with a number; {NAME} joins an "
                             "image and its outline file by the whole number both file names begin with "
                             f"(10_image.bmp and 10_outline.txt), so params.{key} must choose files named so")
        other = out.setdefault(int(m.group()), member)
        if other != member:
            raise ValueError(f"two {what}s begin with the number {int(m.group())}: {other} and {member}; "
                             f"params.{key} must choose the {what}s of one folder, one per number")
    return out


def _origin(outlines: list[_Outline], size: tuple[int, int], given: int | None, pattern: str) -> int:
    """What the coordinates count from, 0 or 1: as the files show it, or as params.origin says where they do not."""
    (h, w), filled = size, [o for o in outlines if len(o.p)]
    if not filled:
        return 0 if given is None else given
    lo = np.array([o.p.min(axis=0) for o in filled])
    hi = np.array([o.p.max(axis=0) for o in filled])
    (x0, y0), (x1, y1) = lo.min(axis=0).tolist(), hi.max(axis=0).tolist()
    zero = [o.name.rpartition("::")[2] for o, a in zip(filled, lo) if a.min() == 0]
    full = [o.name.rpartition("::")[2] for o, b in zip(filled, hi) if b[0] == w or b[1] == h]
    past = [o.name.rpartition("::")[2] for o, b in zip(filled, hi) if b[0] > w or b[1] > h]
    seen = (f"The {len(filled)} outline files of params.outlines {pattern!r} have x from {x0} to {x1} and y from "
            f"{y0} to {y1}, and their images are {h}x{w} pixels (height x width): pixel indices counted from 0 "
            f"have x from 0 to {w - 1} and y from 0 to {h - 1}, counted from 1 x from 1 to {w} and y from 1 to {h}")
    if past or (zero and full) or (given == 0 and full) or (given == 1 and zero):
        why = (f"{len(past)} files have a point outside the image however it is counted ({_some(past)})" if past
               else f"{len(zero)} files have a coordinate 0 ({_some(zero)}) and {len(full)} have one equal to the "
                    f"image's width or height ({_some(full)}), which no one way of counting holds" if zero and full
               else f"params.origin is 0 and {len(full)} files have a coordinate equal to the image's width or "
                    f"height ({_some(full)})" if full
               else f"params.origin is 1 and {len(zero)} files have a coordinate 0 ({_some(zero)})")
        swap = (" With x and y exchanged every point would lie in the image: the files may be 'row column', which "
                f"{NAME} does not read." if x1 <= h and y1 <= w and (x1 > w or y1 > h) else "")
        raise ValueError(f"the points are not pixels of these images: {why}. {seen}. The outlines may belong to "
                         f"images of another size or scale, or hold something other than pixel indices.{swap}")
    if given is not None:
        return given
    if zero:
        return 0
    if full:
        return 1
    raise ValueError(
        "params.origin is needed: the files do not show whether their coordinates count the first pixel as 0 or as "
        f"1. {seen}; no file has a coordinate 0, which only counting from 0 gives, nor one equal to the width or "
        "height, which only counting from 1 gives. Set origin to 0 or 1 with the reason in the binding: what "
        "another outline set of the same images shows (open it without origin), or what the record's documents "
        "say. The two differ by one pixel in x and y")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images and params.outlines")
    url = src.urls[0]
    if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
        raise ValueError(f"{url}: the url names the zip and nothing inside it; the patterns for the files inside "
                         "it go in params.images and params.outlines")
    given = params.get("origin")
    if given is not None and (isinstance(given, bool) or given not in (0, 1)):
        raise ValueError(f"params.origin is what the coordinates count the first pixel as, 0 or 1, got {given!r}")
    z = _open_zip(url, io)
    try:
        names = [n for n in z.namelist() if not n.endswith("/")]
        images = _choose(names, url, params, "images", "SD_Dataset/Images_SD_Dataset/*.bmp")
        texts = _choose(names, url, params, "outlines", "SD_Dataset/Labels_RingDamageArea/*.txt")
        by_image, by_text = _numbers(images, "image", "images"), _numbers(texts, "outline file", "outlines")
        bare = [m for k, m in by_image.items() if k not in by_text]
        spare = [m for k, m in by_text.items() if k not in by_image]
        if bare or spare:
            raise ValueError(
                f"params.images {params['images']!r} matches {len(images)} images and params.outlines "
                f"{params['outlines']!r} {len(texts)} outline files, joined by the number their file names begin "
                "with: " + " and ".join(
                    ([f"{len(bare)} images have no outline file ({_some(bare)})"] if bare else [])
                    + ([f"{len(spare)} outline files have no image ({_some(spare)})"] if spare else []))
                + f". {NAME} reads sets in which every image has one outline file, so that its planes are the "
                "images' and none is left empty for want of a file")
        with z.open(images[0]) as fh:
            size = _size(fh.read(HEADER), f"{url}::{images[0]}")
        outlines = []
        for k, member in by_image.items():          # in the order of the image member names
            text = by_text[k]
            outlines.append(_Outline(z.read(text), f"{url}::{text}"))       # zipfile checks the member's CRC
        origin = _origin(outlines, size, given, params["outlines"])
        for outline in outlines:
            outline.place(origin)
        return _Planes(z, url, images, outlines, size)
    except BaseException:
        z.close()
        raise
