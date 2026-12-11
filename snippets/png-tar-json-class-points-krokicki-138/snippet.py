"""PNG images that are members of one plain, uncompressed tar, chosen by a glob over the member names and stacked
along z, one member per plane (`zcyx` with the samples as c, `zyx` for grey files); or, with `params.class`, the
points of one class from the JSON file written beside each of those PNGs, marked on its grid (`zyx`).

The JSON file of an image is the member of the same name with `.json` for the extension (LUAD-MIT-25K:
`patches/<split>_patches/<stem>.png` and `.json`). It is a list of points, or an object that holds the list as
`annotations`; the dataset has both:

    [{"coordinates": [145.14, 242.47], "classification": "mitosis"}, ...]
    {"slide_metadata": {...}, "annotations": [{"coordinates": [145.14, 242.47], "classification": "mitosis"}, ...]}

`coordinates` are (x, y) in pixels of the image, x to the right and y down from the top-left corner of the
top-left pixel. The label holds 0 where there is no point of the class and, at the pixel holding the k-th point of
the class in its file, k. Both forms take the same `members`, so plane k of both is the same file.

A tar has no index: the member headers are walked from the first byte to the end at open, by range reads through
`io.open`. Where the members are shorter than the reads, as here, that asks for the whole archive once (into io's
block cache, counted against the job's cap); a long member is skipped, not read. `open_array` decodes no pixel:
it reads the PNG header (IHDR) of every chosen member and, for a label, the JSON files beside them. `read`
decodes the PNGs of the planes it is asked for; a label plane is drawn from the points kept at open.
"""
import json
import math
import struct
import tarfile
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-tar-json-class-points-krokicki-138"
BLOCK = 1 << 20         # io caches range reads in blocks of this size: what the smallest read costs
AHEAD = 32 << 20        # the most asked of io at a time while members are short: four 8 MiB requests side by side
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 26               # a PNG's signature (8) and its IHDR chunk up to the colour type
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # PNG colour type -> samples per pixel (3, a palette, is refused)
SHOWN = 20              # names quoted in an error that lists what the tar offers
T = TypeVar("T")


class _Member(NamedTuple):
    offset: int         # of the member's data in the tar
    size: int


class _Ahead:
    """A seekable file read in windows that grow while the reads stay close together.

    io serves any read from 1 MiB blocks, one request for each run of blocks it has not got. Reading a tar's
    headers one by one would be a request per block when the members are short. So a read that starts in the
    window, or no further past its end than the window is long, doubles the next window (up to AHEAD); one that
    jumps further starts again with a single block, so that a long member is skipped and not read."""

    def __init__(self, raw: BinaryIO):
        self._raw, self._size, self._pos = raw, raw.seek(0, 2), 0
        self._at, self._buf = 0, b""

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = pos + (0, self._pos, self._size)[whence]
        return self._pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b""
        if not self._at <= self._pos or end > self._at + len(self._buf):
            near = self._buf and self._at <= self._pos <= self._at + 2 * len(self._buf)
            start = self._pos - self._pos % BLOCK
            ask = max(min(2 * len(self._buf), AHEAD) if near else BLOCK, end - start)
            self._raw.seek(start)
            self._at, self._buf = start, self._raw.read(ask + -ask % BLOCK)
            if end > self._at + len(self._buf):
                raise OSError(f"read {len(self._buf)} bytes at {start}, the file was to have {self._size}")
        data = self._buf[self._pos - self._at:end - self._at]
        self._pos = end
        return data

    def at(self, offset: int, n: int) -> bytes:
        self.seek(offset)
        return self.read(n)


Point = tuple[str, float, float]        # class, x, y


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _kind(name: str) -> str:
    """A member's name with * for the file's own: its folder and its extension."""
    folder, _, file = name.rpartition("/")
    return (folder + "/" if folder else "") + "*" + ("." + file.rpartition(".")[2] if "." in file else "")


def _index(tar_file: _Ahead, url: str) -> dict[str, _Member]:
    """Every regular member of the tar by name (a leading ./ aside), where its data lies. The whole tar is
    walked, header by header: a name written twice is the later entry, as tar extracts it."""
    try:
        with tarfile.open(fileobj=tar_file, mode="r:") as tar:
            return {m.name.removeprefix("./"): _Member(m.offset_data, m.size)
                    for m in tar if m.isreg() and not m.issparse()}
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar ({e}); a tar.gz, a tar.bz2 or a zip needs another "
                         "snippet") from None


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, np.dtype]:
    """(height, width, samples, dtype) from a PNG's first HEAD bytes."""
    if len(head) < HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: not a PNG file: header={head[:16]!r}; params.members is to match PNG images only")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour not in SAMPLES or depth not in (8, 16):
        raise ValueError(f"{name}: a palette or 1/2/4-bit PNG (bit depth {depth}, colour type {colour}); the "
                         "decoder would replace the stored indices by palette colours or rescale them, so this "
                         "snippet does not read it")
    return height, width, SAMPLES[colour], np.dtype("uint8" if depth == 8 else "uint16")


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _parse(data: bytes, name: str) -> list[Point]:
    """A JSON file's points in file order; a file of another layout raises, saying what it has instead."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{name}: not a JSON document: {e}") from None
    entries = doc.get("annotations") if isinstance(doc, dict) else doc
    if not isinstance(entries, list):
        has = f"an object with the keys {list(doc)[:SHOWN]}" if isinstance(doc, dict) else f"a {type(doc).__name__}"
        raise ValueError(f"{name}: the JSON is {has}, not a list of {{'coordinates': [x, y], 'classification': "
                         "<class name>}, nor an object that holds such a list as 'annotations'")
    points = []
    for n, e in enumerate(entries):
        xy, cls = (e.get("coordinates"), e.get("classification")) if isinstance(e, dict) else (None, None)
        if not (isinstance(xy, list) and len(xy) == 2 and all(map(_number, xy)) and isinstance(cls, str) and cls):
            has = f"an object with the keys {list(e)[:SHOWN]}: {str(e)[:120]}" if isinstance(e, dict) else str(e)[:120]
            raise ValueError(f"{name}: annotation {n} is {has}, not an object whose 'coordinates' are two "
                             "numbers [x, y] and whose 'classification' is a class name")
        points.append((cls, float(xy[0]), float(xy[1])))
    return points


def _pixels(v: list[float], n: int, axis: str, name: str) -> np.ndarray:
    """The pixel index of each coordinate along an axis of n pixels: pixel i covers [i, i + 1), and a point on the
    far edge (n) is in the last pixel. A coordinate outside 0..n raises: it is not in this image's frame."""
    a = np.asarray(v, np.float64)
    if a.size and (a.min() < 0 or a.max() > n):
        raise ValueError(f"{name}: a point's {axis} is {a.min() if a.min() < 0 else a.max()}, outside the image's "
                         f"0..{n}; the coordinates are to be pixels of the PNG beside the file")
    return np.minimum(np.floor(a).astype(np.int64), n - 1)


def _paint(shape: tuple[int, int], xs: np.ndarray, ys: np.ndarray, radius: int, dtype: np.dtype) -> np.ndarray:
    """A (Y, X) plane holding k at the pixel (ys[k - 1], xs[k - 1]) and 0 elsewhere; of two points in one pixel
    the later is kept. With a radius every pixel whose centre is within it of a point's pixel is marked too, a
    pixel in reach of several points taking the nearest (the later of two equally near)."""
    ny, nx = shape
    out = np.zeros(shape, dtype)
    ids = np.arange(1, len(xs) + 1, dtype=dtype)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


class _Planes:
    """One PNG member per z plane. Images: (Y, X) or (C, Y, X) per member. Labels: (Y, X), drawn from `marks`,
    the pixel columns and rows of each plane's points."""

    def __init__(self, io: IO, url: str, params: dict):
        self._io, self._url = io, url
        self._last: tuple[int, np.ndarray] | None = None    # the last member decoded: its c planes are read in turn
        pattern, count, cls, radius = (params.get(k) for k in ("members", "count", "class", "radius"))
        names, self._members, heads, docs = self._archive(lambda raw: self._choose(raw, pattern, cls is not None))
        if count is not None and len(names) != count:
            raise ValueError(f"{url}: {len(names)} members match params.members {pattern!r}, params.count says "
                             f"{count}")
        self._names = names
        kinds = Counter(_ihdr(heads[n], n) for n in names)
        if len(kinds) > 1:
            first = {k: next(n for n in names if _ihdr(heads[n], n) == k) for k in kinds}
            offers = "; ".join(f"{c} of {k[1]}x{k[0]} (width x height), {k[2]} sample(s), {k[3]}, e.g. {first[k]}"
                               for k, c in kinds.most_common())
            raise ValueError(f"{url}: the {len(names)} members that params.members {pattern!r} matches are not of "
                             f"one shape and dtype: {offers}. One array holds one; narrow params.members to the "
                             "members of one, and bind the others as further arrays")
        height, width, samples, dtype = next(iter(kinds))
        self._file_shape = (samples, height, width) if samples > 1 else (height, width)
        self.voxel_size_nm = None       # a PNG states none, and of the JSON files only some name one (target_mpp)
        self.access = "plane"           # a y/x region costs its whole member
        self._marks: list[tuple[np.ndarray, np.ndarray]] | None = None
        self._radius = radius or 0
        if cls is None:
            self.axes, self.dtype = "z" + ("c" if samples > 1 else "") + "yx", dtype
            self.shape = (len(names),) + self._file_shape
            return
        self._file_shape = (height, width)
        self._marks = self._class_points(docs, cls)
        most = max(len(xs) for xs, _ in self._marks)
        self.axes, self.dtype = "zyx", np.dtype("uint16" if most <= 65535 else "uint32")
        self.shape = (len(names), height, width)

    def _archive(self, work: Callable[[BinaryIO], T]) -> T:
        """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range or
        Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
        try:
            with self._io.open(self._url) as raw:
                return work(raw)
        except NeedsFetch:
            with open(self._io.fetch(self._url), "rb") as raw:
                return work(raw)

    def _choose(self, raw: BinaryIO, pattern: str, label: bool
                ) -> tuple[list[str], dict[str, _Member], dict[str, bytes], dict[str, list[Point]]]:
        """(the members `pattern` matches, sorted by name; where each lies; its first HEAD bytes; for a label, the
        points of the JSON file beside it, which raises when one is missing or of another layout)."""
        url, tar_file = self._url, _Ahead(raw)
        index = _index(tar_file, url)
        names = sorted(n for n in index if fnmatchcase(n, pattern))
        if not names:
            kinds = Counter(_kind(n) for n in index)
            raise ValueError(f"no member of {url} matches params.members {pattern!r} (a glob over the full member "
                             f"names, case-sensitive); the tar's {len(index)} files are: "
                             + _quote([f"{c} x {k}" for k, c in kinds.most_common()]))
        beside = {n: n.rpartition(".")[0] + ".json" for n in names} if label else {}
        missing = [n for n in names if label and (beside[n] == n or beside[n] not in index)]
        if missing:
            raise ValueError(f"{url}: {len(missing)} of the {len(names)} members that params.members {pattern!r} "
                             "matches have no JSON file beside them (the same name with .json for the extension): "
                             f"{_quote(missing)}. A label plane is the points of that file; an image without one "
                             "is not an image without points")
        heads: dict[str, bytes] = {}
        docs: dict[str, list[Point]] = {}
        wanted = [(index[n].offset, n, False) for n in names] + [(index[j].offset, n, True) for n, j in beside.items()]
        for offset, name, sidecar in sorted(wanted):        # in archive order, so the windows are read once
            if sidecar:
                docs[name] = _parse(tar_file.at(offset, index[beside[name]].size), f"{url} member {beside[name]}")
            else:
                heads[name] = tar_file.at(offset, min(HEAD, index[name].size))
        return names, {n: index[n] for n in names}, heads, docs

    def _class_points(self, docs: dict[str, list[Point]], cls: str) -> list[tuple[np.ndarray, np.ndarray]]:
        """(pixel columns, pixel rows) of the points of class `cls`, per plane. A class no file has raises, and
        lists the classes the files have."""
        height, width = self._file_shape
        found = Counter(c for d in docs.values() for c, _, _ in d)
        if cls not in found:
            files = Counter(c for d in docs.values() for c in {c for c, _, _ in d})
            offers = ", ".join(f"{c!r} ({n} points in {files[c]} files)" for c, n in sorted(found.items()))
            raise ValueError(f"{self._url}: params.class {cls!r} is not a classification of the {len(docs)} JSON "
                             f"files beside the members chosen; they have: {offers or 'no annotations at all'}")
        marks = []
        for name in self._names:
            mine = [(x, y) for c, x, y in docs[name] if c == cls]
            what = f"{self._url} member {name.rpartition('.')[0]}.json"
            marks.append((_pixels([x for x, _ in mine], width, "x", what),
                          _pixels([y for _, y in mine], height, "y", what)))
        return marks

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._names))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._names))[z])[inner]   # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (C, Y, X): the decoded member, or its points drawn."""
        if self._marks is not None:
            return _paint(self._file_shape, *self._marks[k], self._radius, self.dtype)
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name, member = self._names[k], self._members[self._names[k]]

        def load(raw: BinaryIO) -> bytes:
            raw.seek(member.offset)
            return raw.read(member.size)

        data = self._archive(load)
        if len(data) != member.size:
            raise ValueError(f"{name}: the archive ends {member.size - len(data)} bytes before the member does")
        a = np.asarray(imagecodecs.png_decode(data))
        a = np.ascontiguousarray(np.moveaxis(a, 2, 0)) if a.ndim == 3 else a
        if a.shape != self._file_shape or a.dtype != self.dtype:
            raise ValueError(f"{name}: decoded to {a.dtype} {a.shape}, its header said {self.dtype} "
                             f"{self._file_shape}")
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"{NAME} takes one url, the tar's own, with the members as params.members; got "
                         f"{list(src.urls)}")
    pattern, count, cls, radius = (src.params.get(k) for k in ("members", "count", "class", "radius"))
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.members must be a glob over the full names of the tar's PNG members (fnmatch "
                         f"syntax, * also crosses /), or one member's name, got {pattern!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if cls is not None and (not isinstance(cls, str) or not cls):
        raise ValueError("params.class must be one class name as the JSON files spell it in 'classification', got "
                         f"{cls!r}")
    if radius is not None and (cls is None or isinstance(radius, bool) or not isinstance(radius, int) or radius < 0):
        raise ValueError("params.radius is a whole number of pixels >= 0 and belongs to the label form (with "
                         f"params.class), got {radius!r}")
    return _Planes(io, src.urls[0], dict(src.params))
