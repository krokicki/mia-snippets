"""The masks of a time-lapse, one small rendered PNG per frame, as ONE binary label with a t axis on the pixel grid
of the photographs they were drawn for: `tyx` uint8, 1 where the mask is white.

Each mask file is its photograph shrunk by ONE factor, the one that makes the photograph's width the mask's (a
1532 x 2048 photograph by 310 / 2048 is 231.9 x 310), and cut to whole rows: the 231 x 310 picture keeps the
photograph's bottom edge and lacks its top 6 rows. It is drawn in black and white with anti-aliased edges and saved
as RGBA (R = G = B, alpha 255). A frame is read in three steps, in this order:

1. the frames are ordered by the last run of digits of their file names, compared as a number, and
   `params.pair_urls` (the photographs) must have the same numbers: label frame i is then the mask of raw frame i;
2. the mask's grey sample is thresholded at half scale: 1 from 128, 0 below;
3. the thresholded mask is put on the photograph's grid by nearest neighbour: grid pixel (y, x) is the mask pixel
   under its centre, column floor((x + 0.5) * w / W) and, counted from the bottom edge, row
   floor((H - 1 - y + 0.5) * w / W), for a mask of h x w and a photograph of H x W. The photograph's rows above
   the mask's first row (6 of 1532) take that row.

`open_array` reads the zip's directory, the header of the first photograph (its height and width are the grid)
and the first mask's file (for its header; nothing is decoded). `read` fetches and decodes the one mask file of
the frame it is asked for and takes from it only the pixels under the box.
"""
from __future__ import annotations

import re
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33               # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}    # IHDR colour types
NUMBER = re.compile(r"\d+(?=\D*$)")     # the last run of digits
HALF = 128                              # half scale of 8 bit: a sample from here on is white
SHOWN = 8                               # names, numbers or patterns an error writes out before it counts the rest


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a file is called: a zip member's name with its folders, a plain file's url."""
    return _split(url)[1] or url


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What a zip holds, for an error: its names grouped by the pattern they share, every number written `#`,
    the patterns of the most files first."""
    groups: dict[str, list[str]] = {}
    for name in names:
        if not name.endswith("/"):
            groups.setdefault(re.sub(r"\d+", "#", name), []).append(name)
    most = sorted(groups.items(), key=lambda group: (-len(group[1]), group[0]))
    return _some([f"{pattern!r} x{len(of)} (e.g. {min(of)!r})" if len(of) > 1 else repr(of[0])
                  for pattern, of in most]) or "no file"


def _holds(url: str, io: IO) -> str:
    """What the zip of a member url holds, as the end of an error; nothing for a plain url."""
    container, member = _split(url)
    if member is None or container.endswith("/"):
        return ""
    return f". The zip holds (# is a number): {_offers(io.list(container))}"


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """The files the urls stand for (`io.expand`), each once; a zip glob that matches nothing says what the zip
    holds."""
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:
            held = _holds(url, io)
            if not held:
                raise
            raise ValueError(f"{what}: {e}{held}") from e
    if len(set(out)) != len(out):
        raise ValueError(f"{what}: the urls (after glob expansion) name the same file twice")
    return out


def _ordered(urls: list[str], what: str) -> list[tuple[int, str]]:
    """(number, url) of every file in the order of the numbers: the order the frames were taken in. The number is
    the last run of digits of the file name before its extension; the names must give every file one, differ in
    nothing else and give no number twice."""
    patterns: dict[str, list[tuple[int, str]]] = {}
    without: list[str] = []
    for url in urls:
        folder, slash, base = _name(url).rpartition("/")
        stem, dot, ext = base.rpartition(".")
        if not stem:                                    # no extension, or a name that starts with its only dot
            stem, dot, ext = base, "", ""
        found = NUMBER.search(stem)
        if found is None:
            without.append(repr(_name(url)))
        else:
            pattern = f"{folder}{slash}{stem[:found.start()]}#{stem[found.end():]}{dot}{ext}"
            patterns.setdefault(pattern, []).append((int(found[0]), url))
    if without:
        raise ValueError(f"{what}: {len(without)} of the {len(urls)} files have no digit in their file name, and "
                         f"so no place in the order of the frames: {_some(without)}. A frame's number is the last "
                         "run of digits of its file name; a glob that leaves such files out reads the others")
    if len(patterns) > 1:
        seen = _some([f"{pattern!r} x{len(of)}" for pattern, of in sorted(patterns.items())])
        raise ValueError(f"{what}: the {len(urls)} files are named in {len(patterns)} ways apart from their last "
                         f"number ({seen}; # is that number): the frames of one series are named alike. A glob "
                         "for one of them (one well's folder) reads that series")
    frames = sorted(next(iter(patterns.values())), key=lambda frame: frame[0])
    twice = [f"{a[0]} ({_name(a[1])!r} and {_name(b[1])!r})" for a, b in zip(frames, frames[1:]) if a[0] == b[0]]
    if twice:
        raise ValueError(f"{what}: {len(twice)} pairs of files have one number ({_some(twice)}): the names do not "
                         "give one file per time point")
    return frames


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bits per sample, colour type) from a PNG's first 33 bytes."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, bits, kind = struct.unpack(">IIBB", head[16:26])
    if not height or not width:
        raise ValueError(f"{name}: a PNG of {height}x{width} (height x width)")
    return height, width, bits, kind


def _mask_header(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) of a mask file, which must be an 8 bit grey or RGB PNG, with or without alpha."""
    height, width, bits, kind = _ihdr(data[:PNG_HEAD], name)
    if kind not in (0, 2, 4, 6) or bits != 8:
        raise ValueError(f"{name}: a {bits} bit {PNG_KINDS.get(kind, f'colour type {kind}')} PNG of "
                         f"{height}x{width}; this snippet reads masks drawn in black and white and saved as 8 bit "
                         "grey or RGB PNGs, with or without an alpha. A palette's indices are not grey values, "
                         "and half scale of another depth is not 128")
    return height, width


def _shrunk(mask: tuple[int, int], grid: tuple[int, int]) -> bool:
    """Whether a mask of (height, width) is the grid's picture shrunk by the factor of its width and cut to whole
    rows: its height is the whole rows that H * w / W holds (231 of 231.9), or exactly that."""
    (h, w), (gh, gw) = mask, grid
    return h * gw <= gh * w < (h + 1) * gw


def _not_shrunk(name: str, mask: tuple[int, int], grid: tuple[int, int], photo: str) -> ValueError:
    (h, w), (gh, gw) = mask, grid
    return ValueError(f"{name} is {h}x{w} (height x width) and the photograph {photo} is {gh}x{gw}: shrunk to "
                      f"the mask's width the photograph is {gh * w / gw:.2f} rows high, which a mask of "
                      f"{gh * w // gw} rows is cut from, not one of {h}. This snippet places a mask that is its "
                      "photograph shrunk by one factor (width to width) and cut to whole rows at the top, as the "
                      "masks of Zenodo 8131123 are; a mask of other proportions is a crop, a padded copy or a "
                      "picture drawn another way, and where it lies on the photograph is not known here")


class _Masks:
    """One mask file per frame, axes tyx on the photographs' grid. The last frame decoded is kept (thresholded,
    on the mask's own grid), so the boxes of one frame cost one decoding."""
    axes = "tyx"
    dtype = np.dtype("uint8")
    access = "plane"            # a file per frame, and a PNG does not decode in part: a box costs its frame's file
    voxel_size_nm = None        # neither the masks nor the photographs state a pixel size

    def __init__(self, io: IO, frames: list[tuple[int, str]], pair: list[tuple[int, str]]):
        self._io = io
        self._urls = [url for _, url in frames]
        self.names = [_name(url) for url in self._urls]             # the mask files, in t order
        self.numbers = [number for number, _ in frames]             # their numbers, in t order
        self.pair_names = [_name(url) for _, url in pair]           # the photographs, in t order
        self.grid = _photo_size(io, pair[0][1])                     # (height, width) of the first photograph
        self.mask_shape = _mask_header(self._bytes(self._urls[0]), self.names[0])
        if not _shrunk(self.mask_shape, self.grid):
            raise _not_shrunk(self.names[0], self.mask_shape, self.grid, self.pair_names[0])
        self.shape = (len(frames),) + self.grid
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        frames = self.shape[0]
        t = region.get("t", 0 if frames == 1 else None)
        if isinstance(t, bool) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a read is of one frame: region['t'] must be an index 0..{frames - 1}, got {t!r}")
        t = range(frames)[int(t)]                       # IndexError when out of range, as numpy
        if self._last is None or self._last[0] != t:
            self._last = (t, self._decode(t))
        mask = self._last[1]
        (gh, gw), (h, w) = self.grid, mask.shape
        # the grid's rows and columns asked for, as numpy takes an index or a slice
        ys, xs = (np.arange(size)[region.get(axis, slice(None))] for axis, size in (("y", gh), ("x", gw)))
        # the mask pixel under the centre of grid pixel (y, x), in whole numbers: one factor, w / gw, along both
        # axes. Columns from the left edge, floor((x + 0.5) * w / gw); rows from the bottom edge, which the mask
        # shares with the photograph, floor((gh - 1 - y + 0.5) * w / gw) rows up from the mask's last. The grid's
        # rows above the mask's first (the part of a row that the cut to whole rows took) read that first row.
        cols = ((2 * np.atleast_1d(xs) + 1) * w) // (2 * gw)
        rows = np.maximum(h - 1 - ((2 * (gh - 1 - np.atleast_1d(ys)) + 1) * w) // (2 * gw), 0)
        out = mask[np.ix_(rows, cols)]
        return np.array(out[(0 if np.ndim(ys) == 0 else slice(None)), (0 if np.ndim(xs) == 0 else slice(None))])

    def _bytes(self, url: str) -> bytes:
        """The whole file, staged by `io.fetch`: a PNG does not decode in part, and a zip member comes in one
        request, stored or deflated, checked against the zip's CRC and kept in the dataset cache."""
        with open(self._io.fetch(url), "rb") as fh:
            return fh.read()

    def _decode(self, t: int) -> np.ndarray:
        """Frame t's mask on its own grid, thresholded: (height, width) uint8, 1 where the file is white."""
        name = self.names[t]
        data = self._bytes(self._urls[t])
        shape = _mask_header(data, name)
        if not _shrunk(shape, self.grid):
            raise _not_shrunk(name, shape, self.grid, f"of the array ({self.pair_names[0]})")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except Exception as e:      # imagecodecs raises one error type per codec
            raise ValueError(f"{name}: the PNG does not decode: {type(e).__name__}: {e}") from e
        if a.ndim == 2:
            a = a[..., None]
        if a.dtype != np.uint8 or a.shape[:2] != shape or a.ndim != 3 or a.shape[2] not in (1, 2, 3, 4):
            raise ValueError(f"{name}: decoded to {a.dtype} {a.shape}, which is not the 8 bit picture of "
                             f"{shape[0]}x{shape[1]} its header says")
        if a.shape[2] in (2, 4):                        # an alpha sample, from the colour type or a tRNS chunk
            alpha = a[..., -1]
            if int(alpha.min()) != 255:
                raise ValueError(f"{name}: a mask with an alpha that is not opaque throughout (minimum "
                                 f"{int(alpha.min())}, {int((alpha != 255).sum())} of {alpha.size} pixels): its "
                                 "grey samples alone are not the mask")
            a = a[..., :-1]
        if a.shape[2] == 3:
            coloured = (a[..., 0] != a[..., 1]) | (a[..., 1] != a[..., 2])
            if coloured.any():
                y, x = (int(i) for i in np.argwhere(coloured)[0])
                raise ValueError(f"{name}: {int(coloured.sum())} of {coloured.size} pixels are coloured (R, G, B "
                                 f"{a[y, x].tolist()} at row {y}, column {x}): this is not a mask drawn in black "
                                 "and white (R = G = B), e.g. an overlay on the photograph, and a threshold of "
                                 "its grey value would not be a label")
        return (a[..., 0] >= HALF).astype(np.uint8)


def _photo_size(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of a photograph, from its PNG header: by range where the file allows it, else from the
    whole file (a deflated zip member), which is then in the cache its own reader takes it from."""
    try:
        with io.open(url) as fh:
            head = fh.read(PNG_HEAD)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            head = fh.read(PNG_HEAD)
    height, width, _, _ = _ihdr(head, f"params.pair_urls: {_name(url)}")
    return height, width


def _urls(value: object, what: str) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not isinstance(urls, list) or not urls or not all(isinstance(url, str) and url for url in urls):
        raise ValueError(f"{what} must be a url or a list of urls, got {value!r}")
    return urls


def open_array(src: Source, io: IO) -> Array:
    params = src.params or {}
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = _expand(list(src.urls), io, "urls")
    frames = _ordered(urls, "urls")
    count = params.get("count")
    if count is not None:
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"params.count must be the number of frames, a whole number from 1, got {count!r}")
        if count != len(frames):
            raise ValueError(f"params.count is {count}, but the urls name {len(frames)} frames (numbers "
                             f"{_some([str(number) for number, _ in frames])})")
    if params.get("pair_urls") is None:
        raise ValueError(f"params.pair_urls must name the photographs these {len(frames)} masks were drawn for "
                         f"(e.g. {_name(frames[0][1])!r} is number {frames[0][0]}), as the raw's binding writes "
                         "its urls: the label is presented on their pixel grid, frame by frame, and their file "
                         f"names must end in the same numbers{_holds(src.urls[0], io)}")
    pair = _ordered(_expand(_urls(params["pair_urls"], "params.pair_urls"), io, "params.pair_urls"),
                    "params.pair_urls")
    mine, theirs = [number for number, _ in frames], [number for number, _ in pair]
    if mine != theirs:
        here = [str(number) for number in mine if number not in set(theirs)]
        there = [str(number) for number in theirs if number not in set(mine)]
        raise ValueError(f"the {len(mine)} masks of the urls (numbers {_some([str(n) for n in mine])}) and the "
                         f"{len(theirs)} photographs of params.pair_urls (numbers "
                         f"{_some([str(n) for n in theirs])}) are not the same time points: {len(here)} only in "
                         f"the urls ({_some(here) or 'none'}), {len(there)} only in pair_urls "
                         f"({_some(there) or 'none'}). Frame i of both must be one time point, so neither is "
                         "presented with frames left out; globs that name the frames both have read those")
    return _Masks(io, frames, pair)
