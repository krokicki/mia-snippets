"""One binary grey PNG per object, the image it belongs to and its object number both somewhere in the file's
name (`A01_03_ground_truth.png`: well A01, worm 3), from zip members chosen by glob or plain urls: the masks of
each image are merged into one plane of instance ids and the images are stacked along z.

`params.key` is a regular expression that reads both from a name: `(?P<z>...)` around the part that names the
image (the plane) and `(?P<k>...)` around the object number. A pixel is k where mask k is not 0, and 0 where no
mask is. Objects that overlap are what such files exist for, and one plane of ids cannot keep both of them:
`params.overlap` says which id a pixel under several masks gets (the highest k, the lowest k, or 0).

The planes are in the order of their keys, runs of digits compared as numbers. The images themselves are another
array, read by another snippet, and the key is all that links the two: `params.pair_urls` and `params.pair_key`
have `open_array` check that the paired array's files have the same plane keys.

`open_array` reads the urls' directory and the header of one mask. `read` fetches the masks of the planes it is
asked for, each a zip member taken whole with `io.fetch` (they are deflated, and the harness checks their CRC).
"""
import re
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
DTYPE = np.dtype(np.uint16)                     # of every array: ids, not the masks' stored values
OVERLAP = ("highest", "lowest", "background")   # the id of a pixel under several masks
LISTED = 8                                      # names, keys or forms an error lists

Grid = dict[str, dict[int, str]]                # plane key -> object number -> the mask's url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits as numbers (2 before 10), anything else as text, ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _name(url: str) -> str:
    """What `key` is searched in: a zip member's name with its folders, a plain file's url."""
    return url.rpartition("::")[2]


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _some(items: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(i) for i in items[:limit]) + (f", ... ({len(items)} in all)" if len(items) > limit else "")


def _forms(names: list[str]) -> str:
    """How files are named, for an error: each run of digits written N, with the number of files of each form
    and one of them, the commonest forms first."""
    forms: dict[str, list[str]] = {}
    for n in names:
        forms.setdefault(re.sub(r"\d+", "N", n), []).append(n)
    order = sorted(forms, key=lambda f: (-len(forms[f]), f))
    shown = [f"{f!r} ({len(forms[f])} files, e.g. {min(forms[f], key=_natural)!r})" for f in order[:LISTED]]
    return "; ".join(shown) + (f"; and {len(order) - LISTED} more forms" if len(order) > LISTED else "")


def _files(urls: list[str], io: IO, param: str) -> list[str]:
    """The files the urls stand for (globs expanded, macOS sidecars a glob matches left out), each once."""
    out: dict[str, None] = {}
    for url in urls:
        if not isinstance(url, str):
            raise ValueError(f"{param} must be a list of urls, got {url!r} in it")
        try:
            found = io.expand(url)
        except ValueError as e:         # a glob that matches nothing: say what there is to match
            container, sep, _ = url.rpartition("::")
            if not sep:
                raise
            names = [n for n in io.list(container) if not n.endswith("/") and not _sidecar(n)]
            raise ValueError(f"{param}: {e}. {container} holds {len(names)} files, named {_forms(names)}") from e
        kept = [u for u in found if not (found != [url] and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"{param}: {url} matches only macOS sidecar files (__MACOSX/, ._name), which are "
                             "not images")
        out.update(dict.fromkeys(kept))
    if not out:
        raise ValueError(f"{param} names no file")
    return list(out)


def _expression(params: dict, param: str, files: list[str], needed: str, allowed: tuple[str, ...] | None,
                example: str) -> re.Pattern:
    """The regular expression of that param, compiled, with its named groups checked."""
    names = [_name(f) for f in files]
    value = params.get(param)
    if value is None:
        raise ValueError(f"params.{param} is needed: a regular expression searched in each file's name, with "
                         f"named groups around the parts that tell the files apart, e.g. {example}. The "
                         f"{len(names)} chosen files are named {_forms(names)}")
    if not isinstance(value, str):
        raise ValueError(f"params.{param} must be a regular expression (a string), got {value!r}")
    try:
        rx = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{param} {value!r} is not a regular expression: {e}") from e
    groups = sorted(rx.groupindex)
    if needed not in groups or (allowed is not None and not set(groups) <= set(allowed)):
        takes = (f"(?P<{needed}>...)" if allowed is None else
                 " and ".join(f"(?P<{g}>...)" for g in allowed) + f", of which {needed} is needed")
        raise ValueError(f"params.{param} {value!r} has the named groups {groups}; it takes {takes}, e.g. "
                         f"{example}. The {len(names)} chosen files are named {_forms(names)}")
    return rx


def _unread(param: str, rx: re.Pattern, unread: list[str], files: list[str], what: str) -> ValueError:
    return ValueError(f"params.{param} {rx.pattern!r} reads no {what} from {len(unread)} of the {len(files)} "
                      f"chosen files: {_some([_name(f) for f in unread])}. Narrow the urls to the files it is "
                      f"written for, or change it. The chosen files are named {_forms([_name(f) for f in files])}")


def _grid(files: list[str], rx: re.Pattern) -> Grid:
    """Each mask under its plane key and object number, as `key` reads them from its name. Without a z group
    every mask is of one plane, whose key is ''."""
    stacked = "z" in rx.groupindex
    grid: Grid = {}
    unread: list[str] = []
    for f in files:
        m = rx.search(_name(f))
        if m is None or m["k"] is None or (stacked and m["z"] is None):
            unread.append(f)
            continue
        if not re.fullmatch(r"[0-9]+", m["k"]) or not 1 <= int(m["k"]) <= np.iinfo(DTYPE).max:
            raise ValueError(f"{f}: params.key reads the object number {m['k']!r}; it must be a decimal number "
                             f"from 1 to {np.iinfo(DTYPE).max} (0 is the background, and the ids are {DTYPE})")
        k, masks = int(m["k"]), grid.setdefault(m["z"] if stacked else "", {})
        if k in masks:
            raise ValueError(f"{f} and {masks[k]} are both object {k} of plane {m['z'] if stacked else ''!r}; "
                             "do the urls cover two folders, or does the z group leave out part of the "
                             "image's name?")
        masks[k] = f
    if unread:
        raise _unread("key", rx, unread, files, "plane and object number" if stacked else "object number")
    return grid


def _paired(params: dict, io: IO, grid: Grid, stacked: bool) -> None:
    """Raise unless the files of `pair_urls` have, by `pair_key`, the plane keys of `grid`. No file is opened."""
    pair_urls, pair_key = params.get("pair_urls"), params.get("pair_key")
    if pair_urls is None and pair_key is None:
        return
    if pair_urls is None or pair_key is None:
        raise ValueError("params.pair_urls and params.pair_key go together: the urls of the array this one "
                         "pairs with, and the regular expression whose z group reads its plane keys")
    if not stacked:
        raise ValueError("params.pair_urls compares plane keys, and params.key has no (?P<z>...) group")
    if not isinstance(pair_urls, list):
        raise ValueError(f"params.pair_urls must be a list of urls, got {pair_urls!r}")
    theirs = _files(pair_urls, io, "params.pair_urls")
    rx = _expression(params, "pair_key", theirs, "z", None, r"'_(?P<z>[A-H]\d\d)_w\d_'")
    found = [(f, rx.search(_name(f))) for f in theirs]
    unread = [f for f, m in found if m is None or m["z"] is None]
    if unread:
        raise _unread("pair_key", rx, unread, theirs, "plane")
    other = {m["z"] for _, m in found}
    here = sorted(set(grid) - other, key=_natural)
    there = sorted(other - set(grid), key=_natural)
    if here or there:
        raise ValueError(f"the plane keys of this array ({len(grid)}, by params.key) are not those of "
                         f"params.pair_urls ({len(other)}, by params.pair_key). Only here: "
                         f"{_some(here) or 'none'}. Only there: {_some(there) or 'none'}. Keys are compared as "
                         "text ('07' is not '7'). An image without a mask file has no plane here: narrow the "
                         "paired array's urls to the images that have masks")


def _header(data: bytes, url: str) -> tuple[int, int]:
    """(height, width) of a mask from its PNG header, which must say it is a grey image."""
    if data[:8] != PNG or len(data) < 26 or data[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG file (it starts {data[:8]!r}); a mask is a grey PNG")
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    if colour != 0:
        kinds = {2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
        raise ValueError(f"{url}: PNG colour type {colour} ({kinds.get(colour, 'unknown')}), {depth} bit; a "
                         "mask here is a grey PNG (colour type 0), the object where the value is not 0. A "
                         "colour, palette or alpha mask has no single value to compare with 0")
    return height, width


class _Masks:
    """The planes of merged masks. `planes[z]` is the plane's key and its masks as (k, url), ascending in k."""

    def __init__(self, io: IO, planes: list[tuple[str, list[tuple[int, str]]]], stacked: bool, overlap: str):
        self._io, self._planes, self._overlap = io, planes, overlap
        first = planes[0][1][0][1]
        with open(io.fetch(first), "rb") as fh:     # the header of one mask: the shape of every plane
            self._plane_shape = _header(fh.read(32), first)
        self._first = first
        self._last: tuple[int, np.ndarray] | None = None    # the plane read last: several crops of one plane
        self.axes = "zyx" if stacked else "yx"
        self.shape = ((len(planes),) if stacked else ()) + self._plane_shape
        self.dtype = DTYPE
        self.voxel_size_nm = None
        self.access = "plane"       # a plane is all the masks of its image, whatever the region asked for

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names the axes {unknown}; this array has {self.axes!r}")
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._planes))[sel])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(z)[idx] for z in range(len(self._planes))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, DTYPE)[idx].shape, DTYPE)
        return np.stack(planes)

    def _mask(self, url: str) -> np.ndarray:
        """One object's mask as a boolean (Y, X): True where the stored grey value is not 0."""
        data = self._io.fetch(url).read_bytes()
        shape = _header(data, url)
        if shape != self._plane_shape:
            raise ValueError(f"{url}: {shape} (y, x) differs from {self._plane_shape} of {self._first}; all "
                             "masks of one array must have one size")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.shape != shape:        # a tRNS chunk decodes with an alpha sample
            raise ValueError(f"{url}: decoded to shape {a.shape}, not {shape}; a mask is a grey PNG without "
                             "transparency")
        return a != 0

    def _plane(self, z: int) -> np.ndarray:
        if self._last is not None and self._last[0] == z:
            return self._last[1]
        masks = self._planes[z][1]
        if self._overlap == "lowest":       # painted in descending k, so the lowest k is on top
            masks = masks[::-1]
        out = np.zeros(self._plane_shape, DTYPE)
        covered = np.zeros(self._plane_shape, bool)
        shared = np.zeros(self._plane_shape, bool)
        for k, url in masks:
            mask = self._mask(url)
            out[mask] = k
            if self._overlap == "background":
                shared |= covered & mask
                covered |= mask
        if self._overlap == "background":
            out[shared] = 0
        self._last = (z, out)
        return out


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    overlap = params.get("overlap", OVERLAP[0])
    if overlap not in OVERLAP:
        raise ValueError(f"params.overlap {overlap!r}: the id of a pixel under several masks is one of "
                         f"'highest' (the highest object number; the default), 'lowest' (the lowest), "
                         "'background' (0: no object)")
    files = _files(list(src.urls), io, "urls")
    rx = _expression(params, "key", files, "k", ("z", "k"), r"'/(?P<z>[A-H]\d\d)_(?P<k>\d+)_ground_truth\.png$'")
    stacked = "z" in rx.groupindex
    grid = _grid(files, rx)
    _paired(params, io, grid, stacked)
    planes = [(z, sorted(grid[z].items())) for z in sorted(grid, key=_natural)]
    return _Masks(io, planes, stacked, overlap)
