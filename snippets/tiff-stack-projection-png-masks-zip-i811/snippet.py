"""Grey TIFF z-stacks, each reduced to one plane by a projection over its pages, and the one grey PNG mask drawn
for each stack, chosen by glob from the members of a zip: one file per z plane of the array.

A dataset of this kind annotates a stack with a single 2D image (boxes on the stack's projection), so a stack of
25 pages and its mask of one plane share no grid until the stack is projected. The first file (in key order) says
what the array is, by its first bytes:

- TIFF: every file is a stack of grey pages, uint8 or uint16, one sample a pixel: an ImageJ stack of slices (axes
  ZYX) or a plain multi-page file (tifffile calls its pages I or Q), either byte order, compressed or not; a file
  of one page is a stack of depth 1. Plane k of the array is the projection of file k over its pages,
  `params.projection`: `mean` (float32, the sum of the pages divided by their number, not rounded) or `max` (the
  stack's dtype). The stacks need not have the same depth, and must have the same height and width;
- PNG: every file is one grey image of 8 or 16 bits, read as stored (uint8 or uint16): plane k is file k.

The array is zyx, (files, height, width) of the first file. z counts files, in the order of a key taken from each
file's name (`params.key`, digit runs compare as numbers: Image9 before Image10), so stacks and masks bound with
the same key pair plane for plane. `params.partner` names the other array's files, and open then fails unless
both have the same keys. A file whose height, width or sample type is not the first file's raises when it is read.

Every file is fetched whole with `io.fetch` (a deflated zip member cannot be read by range), once, and a stack's
pages are read from the staged file only under the rows and columns asked for where the TIFF stores them
uncompressed in one run (as ImageJ writes them).

voxel_size_nm: ImageJ stacks made from Prairie View acquisitions keep the microscope's OME-XML in their slice
labels, and its `PhysicalSizeX`/`PhysicalSizeY` (micrometres) are the pixel size a stack states, taken when the
element's `SizeX`/`SizeY` are the pages' width and height. The array reports for y and x what its first file
states, or None; a later file that states another size raises when it is read, and one that states none is read
(not every stack of a set keeps its labels). The TIFF resolution tags are not read: where these files have them
they are a writer's default of 72 an inch. z has no size: it counts files. A PNG states none.
"""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
PROJECTIONS = ("mean", "max")
GLOB_CHARS = "*?["
OFFER_MAX = 40              # folders or names listed in an error
STACK, MASK = "stack", "png"
PAGES = "ZIQ"               # the axis a stack is projected over: slices, or pages whose meaning the file leaves open
READS = ("this snippet reads grey TIFF stacks (one series of uint8 or uint16 pages, one sample a pixel, photometric "
         "MINISBLACK, axes ZYX, IYX or QYX, or YX for a single page) and grey PNGs of 8 or 16 bits (colour type 0)")
Key = tuple[str, ...]


class _Layout:
    """What one file is: a stack or a PNG, its height, width and sample type, a stack's depth, where its pages
    lie and in which byte order when they can be read in place, and the pixel size it states."""

    def __init__(self, kind: str, height: int, width: int, dtype: np.dtype, depth: int = 1,
                 offset: int | None = None, stored: np.dtype | None = None,
                 pixel_nm: tuple[float, float] | None = None):
        self.kind, self.height, self.width, self.dtype, self.depth = kind, height, width, dtype, depth
        self.offset, self.stored, self.pixel_nm = offset, stored, pixel_nm

    def says(self) -> str:
        what = f"a stack of {self.depth} pages" if self.kind == STACK else "a PNG"
        return f"{what}, {self.height}x{self.width} (height x width) {self.dtype.name}"


def _some(items: list, limit: int = OFFER_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _split(url: str) -> tuple[str, str | None]:
    """`<zip url>::<member or glob>` as its two parts; a url without a member as (url, None)."""
    start = max(url.find("/", url.find("://") + 3), 0)      # a '::' in an IPv6 host is not a separator
    at = url.find("::", start)
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _offer(names: list[str]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader writes a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    files = [n for n in names if not n.endswith("/")]
    for name in files:
        folder, _, base = name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    return f"it holds {len(files)} files: " + _some(lines, sep="; ")


def _expand(urls: list[str], io: IO, param: str) -> list[str]:
    """The member urls that the urls stand for; a url that names no member, a pattern or a name that the zip does
    not hold raise with what the zip holds."""
    out: list[str] = []
    for url in urls:
        container, member = _split(url)
        if not member:
            raise ValueError(f"{param}: {url} names no file inside the zip; write '<zip url>::<member or glob>', "
                             "e.g. '<zip url>::Data/* data/Image*.tif' (fnmatch syntax, `*` also crosses `/`)")
        names = io.list(container)
        if any(ch in member for ch in GLOB_CHARS):
            found = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, member))
        else:
            found = [member] if member in names else []
        if not found:
            raise ValueError(f"{param}: no member of {container} matches {member!r}; {_offer(names)}")
        out += [f"{container}::{n}" for n in found]
    if len(set(out)) != len(out):
        raise ValueError(f"{param}: the urls name the same file twice")
    return out


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (Image9 before Image10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _keyed(urls: list[str], rx: re.Pattern | None, param: str) -> dict[Key, str]:
    """The files by key; a name that the key does not fit and two files of one key raise."""
    by_key: dict[Key, str] = {}
    bases = [u.rpartition("::")[2].rpartition("/")[2] for u in urls]
    for url, base in zip(urls, bases):
        if rx is None:
            k: Key = (base.rpartition(".")[0] or base,)
        else:
            m = rx.fullmatch(base)
            if m is None:
                raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of {url}; it is "
                                 "matched against the whole base name of every file, extension included. "
                                 f"{param} names: {_some(bases, 12)}")
            k = tuple(g or "" for g in m.groups())
        if k in by_key:
            raise ValueError(f"{by_key[k]} and {url} have the same key {k}; "
                             + ("params.key must tell the files of one array apart" if rx is not None else
                                "without params.key the key is the base name without its extension"))
        by_key[k] = url
    return by_key


def _pixel_nm(tif: tifffile.TiffFile, height: int, width: int) -> tuple[float, float] | None:
    """(y, x) pixel size in nm from the OME-XML that Prairie View wrote and ImageJ kept in the stack's slice
    labels: the `Pixels` element's PhysicalSizeY and PhysicalSizeX, micrometres in OME unless a unit says
    otherwise, taken only when its SizeY and SizeX are the pages' (the pixels were not resampled since)."""
    labels = (tif.imagej_metadata or {}).get("Labels") if tif.is_imagej else None
    for label in labels if isinstance(labels, (list, tuple)) else []:
        m = re.search(r"<Pixels\b[^>]*>", label) if isinstance(label, str) else None
        if m is None:
            continue
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(0)))
        try:
            if (int(attrs["SizeY"]), int(attrs["SizeX"])) != (height, width):
                return None
            if any(attrs.get(f"PhysicalSize{a}Unit", "µm") not in ("µm", "um", "micron") for a in "YX"):
                return None
            y, x = float(attrs["PhysicalSizeY"]) * 1000, float(attrs["PhysicalSizeX"]) * 1000
        except (KeyError, ValueError):
            return None
        return (y, x) if y > 0 and x > 0 and np.isfinite([y, x]).all() else None
    return None


def _tiff_layout(tif: tifffile.TiffFile, name: str) -> _Layout:
    """A TIFF that is one stack of grey pages; any other TIFF raises and says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError(f"{name} starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    sizes = dict(zip(series.axes, series.shape))
    dtype, samples = np.dtype(series.dtype), int(page.samplesperpixel)
    stack = axes == "YX" or (len(axes) == 3 and axes[0] in PAGES and axes[1:] == "YX")
    if len(tif.series) == 1 and stack and dtype in (np.uint8, np.uint16) and samples == 1 and int(page.photometric) == 1:
        # a ColorMap beside MINISBLACK is ImageJ's display LUT: the samples are intensities, and it is not applied
        height, width = int(sizes["Y"]), int(sizes["X"])
        # uncompressed pages that follow one another: the samples of the whole stack are one run of the file
        offset = None if series.dataoffset is None else int(series.dataoffset)
        stored = dtype.newbyteorder(tif.byteorder) if dtype.itemsize > 1 else dtype
        depth = int(sizes[axes[0]]) if len(axes) == 3 else 1
        return _Layout(STACK, height, width, dtype, depth, offset, stored, _pixel_nm(tif, height, width))
    raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes "
                     f"{series.axes!r} {tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
                     f"{page.photometric!r}; {READS}")


def _png_layout(head: bytes, name: str) -> _Layout:
    """A PNG's IHDR: grey of 8 or 16 bits. Palette, colour, grey with alpha and 1/2/4-bit files raise."""
    if len(head) < 29 or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour == 0 and bits in (8, 16):
        return _Layout(MASK, height, width, np.dtype("uint8" if bits == 8 else "uint16"))
    raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample; "
                     f"{READS}")


def _open_tiff(path: Path, name: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(path)
    except Exception as e:      # tifffile.TiffFileError, struct.error: bytes that start like a TIFF and are none
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e


def _layout(path: Path, name: str) -> _Layout:
    """What the staged file is, from its header."""
    with open(path, "rb") as fh:
        head = fh.read(29)
    if head[:8] == PNG:
        return _png_layout(head, name)
    if head[:4] not in TIFF:
        raise ValueError(f"{name} is neither a TIFF nor a PNG: its first bytes are {head[:8]!r}; {READS}")
    with _open_tiff(path, name) as tif:
        return _tiff_layout(tif, name)


class _Planes:
    access = "plane"            # one file per z plane: any y/x region costs fetching that file whole

    def __init__(self, urls: list[str], io: IO, first: _Layout, projection: str | None):
        self._urls, self._io, self._first, self._projection = urls, io, first, projection
        self.axes = "zyx"       # z counts files, and is there for one file too
        self.shape = (len(urls), first.height, first.width)
        self.dtype = np.dtype("float32") if projection == "mean" else first.dtype
        self.voxel_size_nm = None if first.pixel_nm is None else {"y": first.pixel_nm[0], "x": first.pixel_nm[1]}
        self._last: tuple[int, np.ndarray] | None = None    # the last PNG decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (i.ravel() for i in index)
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        if rows.size and cols.size:
            # the box that holds the rows and columns asked for (they are one, as the region is slices)
            box = (slice(int(rows.min()), int(rows.max()) + 1), slice(int(cols.min()), int(cols.max()) + 1))
            inside = np.ix_(rows - box[0].start, cols - box[1].start)
            for i, k in enumerate(planes.tolist()):
                out[i] = self._plane(k, box)[inside]
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _plane(self, k: int, box: tuple[slice, slice]) -> np.ndarray:
        """File k under the box: a stack projected over its pages, a PNG as stored."""
        if self._last is not None and self._last[0] == k:
            return self._last[1][box]
        name = self._urls[k]
        path = self._io.fetch(name)
        found, first = _layout(path, name), self._first
        if (found.kind, found.height, found.width, found.dtype) != (first.kind, first.height, first.width, first.dtype):
            raise ValueError(f"{name} is {found.says()}, and the array's first file ({self._urls[0]}) is "
                             f"{first.says()}: the files of one array are of one kind, height, width and sample "
                             "type (stacks may differ in depth), so choose them apart with the urls' globs")
        if found.pixel_nm is not None and first.pixel_nm is not None and found.pixel_nm != first.pixel_nm:
            raise ValueError(f"{name} states a pixel size (y, x) of {found.pixel_nm} nm, and the array's first file "
                             f"({self._urls[0]}), whose size the array reports, {first.pixel_nm} nm: the planes of "
                             "one array share a grid, so bind files of another pixel size as another array")
        if found.kind == MASK:
            img = np.asarray(imagecodecs.png_decode(path.read_bytes()))
            # a file that names a transparent colour (tRNS) decodes with one sample more than its header says
            if img.shape != (found.height, found.width) or img.dtype != found.dtype:
                raise ValueError(f"{name}: {found.says()} decoded as {img.dtype} {img.shape}; a grey PNG with a "
                                 "transparent colour is not read")
            self._last = (k, img)
            return img[box]
        return self._project(_pages(path, name, found, box))

    def _project(self, pages: np.ndarray) -> np.ndarray:
        """(depth, rows, cols) of a stack as one plane."""
        if self._projection == "max":
            return pages.max(axis=0)
        # the exact sum of the pages (float64 holds it), divided by their number; float32 holds a mean of 16-bit
        # samples to better than 1/100 of a grey level
        return pages.mean(axis=0, dtype=np.float64).astype(np.float32)


def _pages(path: Path, name: str, layout: _Layout, box: tuple[slice, slice]) -> np.ndarray:
    """The stack's pages under the box, (depth, rows, cols): read in place where the file stores them uncompressed
    in one run, else every page decoded."""
    shape = (layout.depth, layout.height, layout.width)
    if layout.offset is not None and layout.stored is not None:
        if layout.offset + int(np.prod(shape)) * layout.stored.itemsize > path.stat().st_size:
            raise ValueError(f"{name}: the TIFF places {shape} {layout.dtype.name} samples at byte "
                             f"{layout.offset}, past the end of its {path.stat().st_size} bytes")
        stored = np.memmap(path, dtype=layout.stored, mode="r", offset=layout.offset, shape=shape)
        return np.array(stored[:, box[0], box[1]]).astype(layout.dtype, copy=False)     # in native byte order
    with _open_tiff(path, name) as tif:
        return np.asarray(tif.asarray(series=0)).reshape(shape)[:, box[0], box[1]]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    projection, key, partner = p.get("projection"), p.get("key"), p.get("partner")
    if not src.urls:
        raise ValueError("no urls: each url is '<zip url>::<member or glob>' and names the stacks, or the masks, "
                         "of one array")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if partner is not None and not (isinstance(partner, list) and partner
                                    and all(isinstance(u, str) and u for u in partner)):
        raise ValueError(f"params.partner must be a list of urls '<zip url>::<member or glob>', those of the array "
                         f"this one pairs with, got {partner!r}")
    by_key = _keyed(_expand(list(src.urls), io, "urls"), rx, "urls")
    order = sorted(by_key, key=_natural)
    urls = [by_key[k] for k in order]
    if partner is not None:
        theirs = _keyed(_expand(partner, io, "params.partner"), rx, "params.partner")
        lone = [by_key[k].rpartition("::")[2] for k in order if k not in theirs]
        bare = [theirs[k].rpartition("::")[2] for k in sorted(theirs, key=_natural) if k not in by_key]
        if lone or bare:
            raise ValueError(
                f"the urls name {len(urls)} files and params.partner {len(theirs)}, and their keys differ: "
                f"{len(lone)} of these files have no partner" + (f" ({_some(lone, 5)})" if lone else "")
                + f", {len(bare)} partners have none of these files" + (f" ({_some(bare, 5)})" if bare else "")
                + ". Both must name the same images, and params.key hold what a stack and its mask share "
                "(e.g. 'Image(\\d+)(?:-labels)?\\.\\w+')")
    # the first file whole (a deflated member has no other way to its header): it says what the array is
    first = _layout(io.fetch(urls[0]), urls[0])
    if first.kind == STACK and projection not in PROJECTIONS:
        raise ValueError(
            f"params.projection must be one of {list(PROJECTIONS)}, got {projection!r}: {urls[0]} is "
            f"{first.says()}, and each of the {len(urls)} files becomes one plane, its pages reduced along z - "
            "'mean' is their mean (float32), 'max' their maximum (the stack's dtype). Choose what the dataset's "
            "annotation was drawn on")
    if first.kind == MASK and projection is not None:
        raise ValueError(f"params.projection is for TIFF stacks, and {urls[0]} is {first.says()}, read as stored: "
                         "leave it out")
    return _Planes(urls, io, first, projection if first.kind == STACK else None)
