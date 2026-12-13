"""Boxes that exist only in file names: a zip of TIFFs named `<stem>[y1, y2, x1, x2].tif`, each a copy of an
image with one box drawn on it, read as a label stack with the box filled, one file per z plane.

The four numbers are the box's first and last row and its first and last column on the file's own grid, 0-based
and both included (fixed against the drawn frame in the pixels, see the README). `open_array` lists the zip,
parses every name and reads one TIFF header for the grid; `read` paints from the numbers and fetches nothing.
With `params.images` the planes are paired with the images by stem and take their order.
"""
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOXED = re.compile(r"(.+)\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]")     # <stem>[y1, y2, x1, x2]
SHOWN = 8       # names listed in an error


def _listed(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob), or (url, None) for a plain url."""
    path = url.find("/", url.find("://") + 3)       # "::" in the path, not in an IPv6 host
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The file's name without its folders and its extension."""
    name = (_split(url)[1] or url).rpartition("/")[2]
    stem, dot, _ = name.rpartition(".")
    return stem if dot else name


def _stem_key(url: str) -> tuple[str, str]:
    """The url without its extension, then the extension: the order `tiff-jpeg-voc-zip-glob` gives its files."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _box_key(url: str) -> tuple[str, str]:
    """The url up to the box in its name, then the name: box files sort as the images they are copies of do."""
    head, sep, name = url.rpartition("/")
    m = BOXED.fullmatch(_name(url))
    return (head + sep + (m.group(1) if m else _name(url)), name)


def _files(io: IO, urls: list[str], what: str, key: Callable[[str], tuple[str, str]]) -> list[str]:
    """Every file the urls stand for: each glob's matches sorted by `key`, the urls in binding order. A member url
    that names a member exactly is that member, whatever glob characters its name holds (`[`, `]`)."""
    out = []
    for url in urls:
        container, member = _split(url)
        if member is not None and not container.endswith("/") and member in io.list(container):
            out.append(url)
        else:
            out += sorted(io.expand(url), key=key)
    if not out:
        raise ValueError(f"{what} match no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _urls(value: object, what: str) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{what} must be a url or a list of urls, got {value!r}")
    return list(urls)


def _boxes(files: list[str]) -> dict[str, tuple[str, tuple[int, int, int, int]]]:
    """stem -> (url, (y1, y2, x1, x2)) for files named `<stem>[y1, y2, x1, x2].<ext>`."""
    out: dict[str, tuple[str, tuple[int, int, int, int]]] = {}
    plain = []
    for url in files:
        m = BOXED.fullmatch(_name(url))
        if m is None:
            plain.append(url)
            continue
        stem, box = m.group(1), tuple(int(v) for v in m.groups()[1:])
        if stem in out:
            raise ValueError(f"two files carry a box for the stem {stem!r}: {out[stem][0]} and {url}; this snippet "
                             "paints one box per plane")
        out[stem] = (url, box)
    if plain:
        raise ValueError("no box in the name of " + _listed(plain) + ": this snippet reads files named "
                         "'<stem>[y1, y2, x1, x2].<ext>' (four whole numbers in square brackets before the "
                         "extension); narrow the glob to those")
    return out


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(rows, columns) of the TIFF's first page, from its header."""
    try:
        src: BinaryIO | Path = io.open(url)
    except NeedsFetch:          # a deflated member cannot be read by range: its header costs the whole file
        src = io.fetch(url)
    try:
        with tifffile.TiffFile(src) as tif:
            page = tif.pages[0]
            return int(page.imagelength), int(page.imagewidth)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF ({e}); the grid of the boxes is read from this file's header") from None


class _NameBoxes:
    """One box per plane, filled with 1 on a background of 0. Nothing is read after open."""

    def __init__(self, boxes: list[tuple[int, int, int, int]], grid: tuple[int, int]):
        self._boxes = np.array(boxes, dtype=np.int64).reshape(-1, 4)
        many = len(boxes) > 1
        self.axes = "zyx" if many else "yx"
        self.shape = ((len(boxes),) if many else ()) + grid
        self.dtype = np.dtype("uint8")
        self.voxel_size_nm = None       # a file name states no pixel size
        self.access = "plane"           # a whole plane costs no bytes, so the harness may search it for the box

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        z = region.get("z", slice(None)) if "z" in self.axes else 0
        picked = (np.arange(len(self._boxes))[z], np.arange(ny)[region.get("y", slice(None))],
                  np.arange(nx)[region.get("x", slice(None))])      # IndexError when out of range, like numpy
        k, rows, cols = (np.atleast_1d(p) for p in picked)
        y1, y2, x1, x2 = (self._boxes[k, i][:, None] for i in range(4))
        in_y, in_x = (rows >= y1) & (rows <= y2), (cols >= x1) & (cols <= x2)
        out = (in_y[:, :, None] & in_x[:, None, :]).astype(self.dtype)
        return out[tuple(0 if np.ndim(p) == 0 else slice(None) for p in picked)]


def open_array(src: Source, io: IO) -> Array:
    boxes = _boxes(_files(io, list(src.urls), "the urls", _box_key))
    order = list(boxes)         # by stem; replaced by the images' order when they are named
    images = src.params.get("images")
    if images is not None:
        stems = [_name(u) for u in _files(io, _urls(images, "params.images"), "params.images", _stem_key)]
        twice = sorted(s for s, n in Counter(stems).items() if n > 1)
        if twice:
            raise ValueError(f"params.images holds more than one file with the stem {_listed(twice)}; a box is "
                             "paired with its image by stem, so each stem may occur once")
        unboxed, imageless = sorted(set(stems) - set(boxes)), sorted(set(boxes) - set(stems))
        if unboxed or imageless:
            raise ValueError(f"the stems of the box files and of params.images differ: {len(boxes)} box files, "
                             f"{len(stems)} images"
                             + (f"; images without a box file: {_listed(unboxed)}" if unboxed else "")
                             + (f"; box files without an image: {_listed(imageless)}" if imageless else ""))
        order = stems
    ny, nx = _grid(io, boxes[order[0]][0])
    for stem in order:
        url, (y1, y2, x1, x2) = boxes[stem]
        if not (y1 <= y2 < ny and x1 <= x2 < nx):
            raise ValueError(f"{url}: read as rows {y1}..{y2} and columns {x1}..{x2}, the box [y1, y2, x1, x2] "
                             f"does not lie on the {ny} x {nx} (y, x) grid of {boxes[order[0]][0]}; this snippet "
                             "reads the four numbers in that order only")
    return _NameBoxes([boxes[stem][1] for stem in order], (ny, nx))
