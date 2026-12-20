"""The labels of a time series kept as one binary grey PNG per object per frame (`masks/<video>/<frame>_<k>.png`:
object k of frame `<frame>`), as ONE array with a t axis: `tyx`, uint16 instance ids, the masks of a frame merged
into one plane.

The files are the members of a zip that a glob names (`<zip url>::masks/<video>/*.png`), member urls or plain
urls: the masks of one series. `params.key` reads the frame number and the object number from each name; left
out, a file is named `<frame>_<k>.<ext>`.

The frames are those of the raw this label pairs with, whose urls are `params.pair_urls` (needed): frame i is
the file with the i-th lowest frame number, compared as a number (0, 1, 2, ..., 10, never the text order 0, 1,
10, 100), and `params.pair_key` reads that number from a raw file's name; left out, a raw file is named
`<frame>.<ext>`. A mask whose frame the raw lacks raises. A raw frame without any mask file is a plane of zeros,
and only when `params.empty_frames` names it: otherwise open raises with the frames that have none.

In a frame, a pixel is `k + params.id_offset` (1 unless set: the object numbers start at 0, and 0 is the
background) where mask k is not 0, and 0 where no mask is. `params.overlap` says which id a pixel under several
masks gets (the highest k, the lowest k, or 0).

`open_array` reads the directories of the urls and of `pair_urls`, and one mask (for its header; nothing is
decoded). `read` fetches the masks of the one frame it is asked for, each a zip member taken whole with
`io.fetch` (they are deflated, and the harness checks their CRC).
"""
from __future__ import annotations

import re
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
DTYPE = np.dtype(np.uint16)                     # of every array: ids, not the masks' stored values
OVERLAP = ("highest", "lowest", "background")   # the id of a pixel under several masks
KEY = r"(?:^|/)(?P<t>[0-9]+)_(?P<k>[0-9]+)\.[^./]+$"    # a mask: <frame>_<k>.<ext>
PAIR_KEY = r"(?:^|/)(?P<t>[0-9]+)\.[^./]+$"             # a raw frame: <frame>.<ext>
LISTED = 8                                      # names or forms an error writes out before it counts the rest
RANGES = 64                                     # runs of frame numbers an error writes out

Grid = dict[int, dict[int, str]]                # frame number -> object number -> the mask's url


def _name(url: str) -> str:
    """What a key is searched in: a zip member's name with its folders, a plain file's url."""
    return url.rpartition("::")[2]


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _some(items: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(i) for i in items[:limit]) + (f", ... ({len(items)} in all)" if len(items) > limit else "")


def _runs(numbers: list[int]) -> str:
    """Numbers for an error, every one of them: runs written first-last (`3-17, 40, 52-60`)."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs[:RANGES])
    return shown + (f", ... ({len(runs)} runs in all)" if len(runs) > RANGES else "") or "none"


def _forms(names: list[str]) -> str:
    """How files are named, for an error: each run of digits written N, with the number of files of each form
    and one of them, the commonest forms first."""
    forms: dict[str, list[str]] = {}
    for n in names:
        forms.setdefault(re.sub(r"\d+", "N", n), []).append(n)
    order = sorted(forms, key=lambda f: (-len(forms[f]), f))
    shown = [f"{f!r} ({len(forms[f])} files, e.g. {min(forms[f], key=lambda n: (len(n), n))!r})"
             for f in order[:LISTED]]
    return "; ".join(shown) + (f"; and {len(order) - LISTED} more forms" if len(order) > LISTED else "")


def _files(urls: list[str], io: IO, param: str) -> list[str]:
    """The files the urls stand for (globs expanded, macOS sidecars a glob matches left out), each once."""
    out: dict[str, None] = {}
    for url in urls:
        if not isinstance(url, str) or not url:
            raise ValueError(f"{param} must be a list of urls, got {url!r} in it")
        try:
            found = io.expand(url)
        except ValueError as e:         # a glob that matches nothing: say what there is to match
            container, sep, _ = url.rpartition("::")
            if not sep:
                raise
            names = [n for n in io.list(container) if not n.endswith("/") and not _sidecar(n)]
            raise ValueError(f"{param}: {e}. {container} holds {len(names)} files, named (N is a number) "
                             f"{_forms(names)}") from e
        kept = [u for u in found if not (found != [url] and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"{param}: {url} matches only macOS sidecar files (__MACOSX/, ._name), which are "
                             "not images")
        out.update(dict.fromkeys(kept))
    if not out:
        raise ValueError(f"{param} names no file")
    return list(out)


def _expression(params: dict, param: str, default: str, groups: tuple[str, ...], files: list[str]) -> re.Pattern:
    """The regular expression of that param (or its default), compiled, with its named groups checked."""
    value = params.get(param, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise ValueError(f"params.{param} must be a regular expression (a string), got {value!r}")
    try:
        rx = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{param} {value!r} is not a regular expression: {e}") from e
    if sorted(rx.groupindex) != sorted(groups):
        raise ValueError(f"params.{param} {value!r} has the named groups {sorted(rx.groupindex)}; it takes "
                         f"{' and '.join(f'(?P<{g}>...)' for g in groups)}, each around a decimal number, as "
                         f"the default {default!r} has. The {len(files)} files it is to read are named (N is a "
                         f"number) {_forms([_name(f) for f in files])}")
    return rx


def _numbers(rx: re.Pattern, param: str, default: str, files: list[str], what: str) -> list[tuple[str, dict[str, int]]]:
    """(file, the numbers the expression's groups read from its name), for every file; a file it reads none
    from, or something that is not a decimal number, raises with how the files are named."""
    out: list[tuple[str, dict[str, int]]] = []
    unread: list[str] = []
    for f in files:
        m = rx.search(_name(f))
        found = m.groupdict() if m else {}
        if not found or not all(v is not None and re.fullmatch(r"[0-9]+", v) for v in found.values()):
            unread.append(f)
        else:
            out.append((f, {g: int(v) for g, v in found.items()}))
    if unread:
        said = "the default: " if rx.pattern == default else ""
        raise ValueError(f"params.{param} ({said}{rx.pattern!r}) reads no {what} (decimal) from {len(unread)} of "
                         f"the {len(files)} files it is to read: {_some([_name(f) for f in unread])}. Narrow the "
                         f"urls to the files of one series, or set params.{param} to an expression that fits "
                         f"their names. They are named (N is a number) {_forms([_name(f) for f in files])}")
    return out


def _grid(files: list[str], rx: re.Pattern) -> Grid:
    """Each mask under its frame number and object number."""
    grid: Grid = {}
    for f, found in _numbers(rx, "key", KEY, files, "frame number and object number"):
        masks = grid.setdefault(found["t"], {})
        if found["k"] in masks:
            raise ValueError(f"{_name(f)} and {_name(masks[found['k']])} are both object {found['k']} of frame "
                             f"{found['t']}: the urls name the masks of ONE series (one video folder), and the "
                             "numbers are compared as numbers ('07' is 7). The chosen files are named (N is a "
                             f"number) {_forms([_name(x) for x in files])}")
        masks[found["k"]] = f
    return grid


def _raw_frames(params: dict, io: IO, grid: Grid) -> list[int]:
    """The frame numbers of the paired raw, ascending: the frames of this array."""
    ks = sorted({k for masks in grid.values() for k in masks})
    have = (f"The masks are of {len(grid)} frames, numbered {_runs(list(grid))}, with the object numbers "
            f"{_runs(ks)}")
    pair_urls = params.get("pair_urls")
    if pair_urls is None:
        raise ValueError("params.pair_urls is needed: the urls of the raw this label pairs with, as the binding "
                         "writes them (e.g. ['<zip url>::<folder>/images/<video>/*.png']). The frames of this "
                         "array are the raw's, in the order of their frame numbers, and a raw frame may have no "
                         f"mask file, so the masks alone do not say which frames there are. {have}")
    if isinstance(pair_urls, str):
        pair_urls = [pair_urls]
    if not isinstance(pair_urls, list) or not pair_urls:
        raise ValueError(f"params.pair_urls must be a list of urls, got {pair_urls!r}")
    theirs = _files(pair_urls, io, "params.pair_urls")
    rx = _expression(params, "pair_key", PAIR_KEY, ("t",), theirs)
    seen: dict[int, str] = {}
    for f, found in _numbers(rx, "pair_key", PAIR_KEY, theirs, "frame number"):
        if found["t"] in seen:
            raise ValueError(f"params.pair_urls: {_name(f)} and {_name(seen[found['t']])} are both frame "
                             f"{found['t']}: the urls name the frames of ONE series (one video folder), a file "
                             "per frame, and the numbers are compared as numbers ('07' is 7). The files are "
                             f"named (N is a number) {_forms([_name(x) for x in theirs])}")
        seen[found["t"]] = f
    stray = sorted(set(grid) - set(seen))
    if stray:
        raise ValueError(f"{len(stray)} of the {len(grid)} frames that have masks are not frames of "
                         f"params.pair_urls: {_runs(stray)}. The raw's {len(seen)} frames are numbered "
                         f"{_runs(list(seen))}. {have}. Are both of the same series (video folder)?")
    return sorted(seen)


def _empty(params: dict, frames: list[int], grid: Grid) -> None:
    """Raise unless `empty_frames` names exactly the raw frames that have no mask file."""
    said = params.get("empty_frames")
    said = [] if said is None else said
    if not isinstance(said, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in said):
        raise ValueError(f"params.empty_frames must be a list of frame numbers (whole numbers), got {said!r}")
    empty = [n for n in frames if n not in grid]
    if sorted(set(said)) == empty:
        return
    if not empty:
        raise ValueError(f"every one of the {len(frames)} frames of params.pair_urls has a mask file, but "
                         f"params.empty_frames says {_runs(said)}: leave it out")
    raise ValueError(f"{len(empty)} of the {len(frames)} frames of params.pair_urls have no mask file: frame "
                     f"numbers {_runs(empty)}; params.empty_frames says {_runs(said)}. A frame without a mask "
                     "file is read as a plane of zeros (no object) only when params.empty_frames lists it, so "
                     "that urls which miss masks are not read as frames without objects: set "
                     f"params.empty_frames to {empty!r} if those frames are to be read so")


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
    """The frames of merged masks, axes tyx. `frames[t]` is the frame's number and its masks as (id, url),
    ascending in id; a frame without masks has none."""
    voxel_size_nm = None        # the masks carry none
    access = "plane"            # a frame is all its masks, each a file taken whole, whatever the box asked for
    dtype = DTYPE
    axes = "tyx"

    def __init__(self, io: IO, frames: list[tuple[int, list[tuple[int, str]]]], overlap: str):
        self._io, self._frames, self._overlap = io, frames, overlap
        self.frames = [number for number, _ in frames]                          # the frame numbers, in t order
        self.empty_frames = [number for number, masks in frames if not masks]   # those read as zeros
        first = next(masks for _, masks in frames if masks)[0][1]
        with open(io.fetch(first), "rb") as fh:     # the header of one mask: the height and width of every frame
            self._plane_shape = _header(fh.read(32), first)
        self._first = first
        self._last: tuple[int, np.ndarray] | None = None    # the frame read last: several crops of one frame
        self.shape = (len(frames),) + self._plane_shape

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names the axes {unknown}; this array has {self.axes!r}")
        count = len(self._frames)
        t = region.get("t", 0 if count == 1 else None)
        if isinstance(t, bool) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a read is of one frame: region['t'] must be an index 0..{count - 1}, got {t!r}")
        t = range(count)[int(t)]                    # IndexError when out of range, as numpy
        if self._last is None or self._last[0] != t:
            self._last = (t, self._plane(t))
        return np.array(self._last[1][region.get("y", slice(None)), region.get("x", slice(None))])

    def _mask(self, url: str) -> np.ndarray:
        """One object's mask as a boolean (Y, X): True where the stored grey value is not 0."""
        data = self._io.fetch(url).read_bytes()
        shape = _header(data, url)
        if shape != self._plane_shape:
            raise ValueError(f"{url}: {shape} (y, x) differs from {self._plane_shape} of {self._first}; all "
                             "masks of one array must have one size")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except Exception as e:      # imagecodecs raises one error type per codec
            raise ValueError(f"{url}: the PNG does not decode: {type(e).__name__}: {e}") from e
        if a.shape != shape:        # a tRNS chunk decodes with an alpha sample
            raise ValueError(f"{url}: decoded to shape {a.shape}, not {shape}; a mask is a grey PNG without "
                             "transparency")
        return a != 0

    def _plane(self, t: int) -> np.ndarray:
        masks = self._frames[t][1]
        if self._overlap == "lowest":       # painted in descending id, so the lowest is on top
            masks = masks[::-1]
        out = np.zeros(self._plane_shape, DTYPE)
        covered = np.zeros(self._plane_shape, bool)
        shared = np.zeros(self._plane_shape, bool)
        for ident, url in masks:
            mask = self._mask(url)
            out[mask] = ident
            if self._overlap == "background":
                shared |= covered & mask
                covered |= mask
        if self._overlap == "background":
            out[shared] = 0
        return out


def open_array(src: Source, io: IO) -> Array:
    params = src.params or {}
    overlap = params.get("overlap", OVERLAP[0])
    if overlap not in OVERLAP:
        raise ValueError(f"params.overlap {overlap!r}: the id of a pixel under several masks is one of "
                         "'highest' (the highest object number; the default), 'lowest' (the lowest), "
                         "'background' (0: no object)")
    offset = params.get("id_offset", 1)
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError(f"params.id_offset must be a whole number (the id of object number k is k + id_offset; "
                         f"1 unless set), got {offset!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    files = _files(list(src.urls), io, "urls")
    grid = _grid(files, _expression(params, "key", KEY, ("t", "k"), files))
    ks = sorted({k for masks in grid.values() for k in masks})
    if ks[0] + offset < 1 or ks[-1] + offset > np.iinfo(DTYPE).max:
        raise ValueError(f"the object numbers in the file names are {_runs(ks)}, and params.id_offset is "
                         f"{offset}: the ids k + id_offset would be {ks[0] + offset} to {ks[-1] + offset}, and "
                         f"an id is from 1 to {np.iinfo(DTYPE).max} (0 is the background, and the ids are "
                         f"{DTYPE}). An id_offset from {1 - ks[0]} to {np.iinfo(DTYPE).max - ks[-1]} fits")
    frames = _raw_frames(params, io, grid)
    _empty(params, frames, grid)
    return _Masks(io, [(n, sorted((k + offset, url) for k, url in grid.get(n, {}).items())) for n in frames],
                  overlap)
