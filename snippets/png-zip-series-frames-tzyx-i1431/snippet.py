"""Many 2D time series of one frame size, one grey PNG per frame, as ONE array `tzyx`: `t` the time point, `z` the
series (one specimen each), from zip members chosen by glob (or member urls, or plain urls).

Written for `gastruloids.zip` of Zenodo 19373112: 9,252 flat members `250224_green_array<1|2>_<sample>_<t>.png`,
128 x 128 grey 8 bit, 1,028 gastruloids with 9 time points each. A file's place comes from its name alone:

- the frame number is the last run of digits of the file name before its extension, compared as a number;
- the series is the rest of the name, written with `#` where that number stood
  (`250224_green_array1_002_#.png`). The series come along z in the order of their names, the numbers in them
  compared as numbers.

Every series must have every frame number, once, and the numbers must be a run without a gap: frame `i` is then
the same time point in every series. Anything else is refused with the series and the numbers they lack; no
frame is shifted to fill a gap.

`open_array` reads the container's listing and the PNG header of one file. `read` fetches and decodes the files
of the (t, z) planes it is asked for, each checked against that header.
"""
import re
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
LAST_NUMBER = re.compile(r"\d+(?=\D*$)")
SHOWN = 8                   # series, numbers or name patterns that an error writes out before it counts the rest


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _place(name: str) -> tuple[str, int] | None:
    """(series, frame number) of a file name with its folders: the last run of digits before the extension is the
    number, and the name with `#` in its place is the series. None for a name without such a number."""
    folder, slash, base = name.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    if not stem:                                    # no extension, or a name that starts with its only dot
        stem, dot, ext = base, "", ""
    m = LAST_NUMBER.search(stem)
    if m is None:
        return None
    return f"{folder}{slash}{stem[:m.start()]}#{stem[m.end():]}{dot}{ext}", int(m.group())


def _natural(text: str) -> list:
    """A sort key that compares the numbers in a name as numbers (`s2` before `s10`), the text between as text."""
    return [int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", text))]   # odd: the digits


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as runs: 0..8, 10, 12..14."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return _some([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _offers(names: list[str]) -> str:
    """What a container's files are, for an error: the series its PNG names form, grouped by the pattern the names
    share (every number written `#`), with how many series and frames each pattern has and one series of it."""
    groups: dict[str, dict[str, list[int]]] = {}
    other = 0
    for name in names:
        place = _place(name) if name.lower().endswith(".png") else None
        if place is None:
            other += not name.endswith("/")
            continue
        groups.setdefault(re.sub(r"\d+", "#", place[0]), {}).setdefault(place[0], []).append(place[1])
    shown = []
    for pattern, series in sorted(groups.items()):
        counts = sorted({len(numbers) for numbers in series.values()})
        frames = str(counts[0]) if len(counts) == 1 else f"{counts[0]} to {counts[-1]}"
        example = min(series, key=_natural)
        shown.append(f"'{pattern}': {len(series)} series of {frames} frames, e.g. '{example}' (frame numbers "
                     f"{_runs(sorted(series[example]))})")
    return (_some(shown) or "no PNG with a number in its name") + (f"; {other} other files" if other else "")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}. The zip holds (# is a number; the last one of a name is the frame number, the "
                         f"rest names the series): {_offers(io.list(container))}") from e


def _header(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the first HEAD bytes of a grey PNG; any other file raises with what it is."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 0 or depth not in (8, 16):
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "grey PNGs (colour type 0) of 8 or 16 bit, one sample per pixel as stored (a palette's "
                         "indices, colour samples and an alpha are not one grey value, and the decoder rescales "
                         "1, 2 and 4 bit values to 0..255)")
    return height, width, depth


class _Series:
    """One PNG per (t, z): frame t of series z. The last file decoded is kept, so the patches of one plane cost
    one decoding."""
    axes = "tzyx"
    access = "plane"            # one file per plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # nothing in a PNG is a pixel size (pHYs is a print resolution), and z is not depth

    def __init__(self, io: IO, urls: list[list[str]], series: list[str], numbers: list[int]):
        self._io, self._urls = io, urls                 # urls[z][t]
        self.series, self.numbers = series, numbers     # what z and t index: series names, frame numbers
        self._first = urls[0][0]
        height, width, depth = _header(self._bytes(self._first)[:HEAD], self._first)
        self.shape = (len(numbers), len(series), height, width)
        self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        self._last: tuple[str, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"region names {sorted(unknown)}, but the array's axes are {self.axes}")
        t, z = region.get("t", slice(None)), region.get("z", slice(None))
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        frames = range(self.shape[0])[t] if isinstance(t, slice) else [range(self.shape[0])[t]]
        rows = range(self.shape[1])[z] if isinstance(z, slice) else [range(self.shape[1])[z]]
        cut = np.empty((self.shape[2], self.shape[3]), self.dtype)[idx].shape      # the shape (y, x) leave
        out = np.empty((len(frames), len(rows), *cut), self.dtype)
        for i, frame in enumerate(frames):
            for j, row in enumerate(rows):
                out[i, j] = self._plane(self._urls[row][frame])[idx]
        # an index drops its axis, as numpy: t always arrives as one (SPEC 2), z as an index or a range
        return out[0 if not isinstance(t, slice) else slice(None), 0 if not isinstance(z, slice) else slice(None)]

    def _bytes(self, url: str) -> bytes:
        """The whole file, staged by `io.fetch`: a PNG cannot be decoded in part, and a small zip member is one
        request, checked against the zip's CRC and kept in the dataset cache."""
        with open(self._io.fetch(url), "rb") as fh:
            return fh.read()

    def _plane(self, url: str) -> np.ndarray:
        if self._last is None or self._last[0] != url:
            self._last = (url, self._decode(url))
        return self._last[1]

    def _decode(self, url: str) -> np.ndarray:
        """One file as its plane (Y, X), checked against the header that gave the array its shape and dtype."""
        data = self._bytes(url)
        height, width, depth = _header(data[:HEAD], url)
        if (height, width) != self.shape[2:] or depth != 8 * self.dtype.itemsize:
            raise ValueError(f"{url} is {height}x{width} (height x width), {depth} bit, but the array is "
                             f"{self.shape[2]}x{self.shape[3]}, {self.dtype}, as {self._first} is stored; the "
                             "frames of one array have one size and bit depth. A glob that leaves this file's "
                             "series out reads the others")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        if a.shape != (height, width) or a.dtype != self.dtype:
            # a grey PNG that names a transparent value (tRNS) decodes with an alpha sample
            raise ValueError(f"{url}: a {depth} bit grey PNG of {height}x{width} decoded to {a.dtype} {a.shape}, "
                             "which is not one grey sample per pixel as its header says")
        return a


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    frames: dict[str, dict[int, str]] = {}          # series -> frame number -> url
    for url in urls:
        name = _split(url)[1] or url
        place = _place(name)
        if place is None:
            raise ValueError(f"{name!r} has no number in its file name: a frame's time point is read from the last "
                             "number of its name before the extension, and without one the file has no place in "
                             "a series. A glob that leaves such files out reads the others")
        series, number = place
        if number in frames.setdefault(series, {}):
            other = _split(frames[series][number])[1] or frames[series][number]
            raise ValueError(f"{name!r} and {other!r} are both frame {number} of the series {series!r} (the same "
                             "number, written differently): the names do not give one file per time point")
        frames[series][number] = url
    numbers = sorted({n for of in frames.values() for n in of})
    absent = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
    lacking = [f"'{series}' lacks {_runs(sorted(set(numbers) - set(of)))}"
               for series, of in sorted(frames.items(), key=lambda item: _natural(item[0])) if len(of) < len(numbers)]
    if absent or lacking:
        why = [f"no series has frame {_runs(absent)}"] if absent else []
        why += [f"{len(lacking)} of the {len(frames)} series lack frames others have: {_some(lacking)}"] if lacking \
            else []
        raise ValueError(f"the {len(urls)} files do not form series of the same frames (frame numbers "
                         f"{_runs(numbers)}, the last number of each name): {'; '.join(why)}. Frame i of the "
                         "array is one time point in every series, so a series with a frame missing is not "
                         "presented with its later frames moved up; a glob that names only complete series "
                         "reads those")
    series = sorted(frames, key=_natural)
    return _Series(io, [[frames[s][n] for n in numbers] for s in series], series, numbers)
