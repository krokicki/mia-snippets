"""A label only: the tracings of a NeuronJ data file (.ndf, text) drawn as `yx` instance ids on the grid of the
single-page TIFF they were traced on.

`urls` are told apart by what they hold, in either order: exactly one TIFF (read for its height and width only:
no pixel of it) and exactly one NeuronJ data file. The .ndf does not state the size of its image, so the TIFF
gives the grid. The file is a list of lines:

    // NeuronJ Data File - DO NOT CHANGE
    1.4.2                                   the NeuronJ version that wrote it
    // Parameters                           numbers of NeuronJ's settings, not read
    // Type names and colors                11 names, each followed by a colour number
    // Cluster names                        11 names
    // Tracing N<k>                         then 4 lines: the id k, a type number, a cluster number, a text label
    // Segment <s> of Tracing N<k>          then the segment's vertices, one whole number a line: x, y, x, y, ...
    // End of NeuronJ Data File

A vertex (x, y) is the pixel in column x, row y of the image. Every vertex holds the id k of its tracing, and so
does every pixel on the straight line between two successive vertices of a segment (one pixel wide,
8-connected). Every other pixel is 0. `open_array` reads the TIFF's page directory and the .ndf, and refuses a
vertex outside the grid; `read` paints the region it is asked for.
"""
import re

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
FIRST = "// NeuronJ Data File"          # how the first line of every NeuronJ data file starts
LAST = "// End of NeuronJ Data File"
SECTIONS = ("// Parameters", "// Type names and colors", "// Cluster names")
NAMES = 11                              # NeuronJ has 11 types (Default, Axon, Dendrite, ...) and 11 clusters
TRACING = re.compile(r"// Tracing N(\d+)\s*")
SEGMENT = re.compile(r"// Segment (\d+) of Tracing N(\d+)\s*")
WHOLE = re.compile(r"\s*[+-]?\d+\s*")
TEXT_MAX = 64 << 20                     # the largest .ndf seen is under 1 MiB; a file over this is not one
MAX_ID = int(np.iinfo(np.uint16).max)
SHOWN = 12                              # entries listed in an error at most
Index = int | slice


def _read(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(rows, columns) of a single-page TIFF. Only its page directory is read."""
    try:
        tif = tifffile.TiffFile(io.open(url))
    except NeedsFetch:          # a server without Range: stage the whole file
        tif = tifffile.TiffFile(io.fetch(url))
    with tif:
        if len(tif.pages) != 1:
            s = tif.series[0]
            raise ValueError(f"{url}: {len(tif.pages)} pages (tifffile axes {s.axes!r} {tuple(s.shape)}); the grid "
                             "is taken from a TIFF of one page, the image the .ndf was traced on. A .ndf holds the "
                             "tracings of one 2D image")
        page = tif.pages[0]
        return int(page.imagelength), int(page.imagewidth)


def _whole(line: str, what: str, url: str, n: int) -> int:
    if not WHOLE.fullmatch(line):
        raise ValueError(f"{url} line {n}: {line[:60]!r} is not a whole number ({what})")
    return int(line)


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


class _Ndf:
    """What a NeuronJ data file states: its version, its type and cluster names and its tracings."""

    def __init__(self, text: str, url: str) -> None:
        self.url = url
        lines = text.splitlines()
        if not lines or not lines[0].startswith(FIRST):
            raise ValueError(f"{url}: not a NeuronJ data file, its first line is "
                             f"{(lines[0][:60] if lines else '')!r} and not `{FIRST} ...`")
        self.version = lines[1].strip() if len(lines) > 1 else ""
        at = 2                              # index of the line being read; line numbers in errors are at + 1
        blocks: list[list[str]] = []
        for title in SECTIONS:
            if at >= len(lines) or lines[at].rstrip() != title:
                raise ValueError(f"{url} line {at + 1}: expected `{title}`, got "
                                 f"{(lines[at][:60] if at < len(lines) else 'the end of the file')!r} (NeuronJ "
                                 f"version line: {self.version[:20]!r})")
            at += 1
            block = []
            while at < len(lines) and not lines[at].startswith("//"):
                block.append(lines[at])
                at += 1
            blocks.append(block)
        if len(blocks[1]) != 2 * NAMES or len(blocks[2]) != NAMES:
            raise ValueError(f"{url}: {len(blocks[1])} lines of type names and colours and {len(blocks[2])} of "
                             f"cluster names; a NeuronJ data file has {2 * NAMES} (a name and a colour number for "
                             f"each of {NAMES} types) and {NAMES}")
        self.types, self.clusters = [name.strip() for name in blocks[1][::2]], [name.strip() for name in blocks[2]]
        self.ids: list[int] = []                # the id of each tracing, in file order
        self.kinds: list[tuple[int, int]] = []  # its (type number, cluster number)
        self.segments: list[tuple[int, np.ndarray]] = []    # (index of its tracing, vertices (n, 2) as x, y)
        lines_of: dict[int, int] = {}
        while at < len(lines) and TRACING.fullmatch(lines[at]):
            if at + 4 >= len(lines):
                raise ValueError(f"{url} line {at + 1}: the file ends inside the header of {lines[at][3:]!r} (an "
                                 "id, a type number, a cluster number and a label line follow it)")
            number = _whole(lines[at + 1], "the id of a tracing", url, at + 2)
            kind = _whole(lines[at + 2], "the type number of a tracing", url, at + 3)
            cluster = _whole(lines[at + 3], "the cluster number of a tracing", url, at + 4)
            if lines[at + 4].startswith("//"):
                raise ValueError(f"{url} line {at + 5}: {lines[at + 4][:60]!r} where the label line of tracing "
                                 f"N{number} is expected (`// Tracing N<k>` is followed by an id, a type number, a "
                                 "cluster number and a label)")
            if number != int(TRACING.fullmatch(lines[at]).group(1)) or not 1 <= number <= MAX_ID:
                raise ValueError(f"{url} line {at + 1}: `{lines[at].strip()}` is followed by the id {number}; the "
                                 f"two must agree and lie in 1..{MAX_ID} (the label is uint16, 0 its background)")
            if number in lines_of:
                raise ValueError(f"{url} line {at + 1}: tracing N{number} is also on line {lines_of[number]}")
            if not (0 <= kind < NAMES and 0 <= cluster < NAMES):
                raise ValueError(f"{url} line {at + 1}: tracing N{number} has type {kind} and cluster {cluster}; "
                                 f"the file names types and clusters 0..{NAMES - 1}")
            lines_of[number] = at + 1
            self.ids.append(number)
            self.kinds.append((kind, cluster))
            at += 5                             # the header and its id, type, cluster and label lines
            while at < len(lines) and (m := SEGMENT.fullmatch(lines[at])):
                if int(m.group(2)) != number:
                    raise ValueError(f"{url} line {at + 1}: `{lines[at].strip()}` inside tracing N{number}")
                start = at = at + 1
                while at < len(lines) and not lines[at].startswith("//"):
                    at += 1
                values = [_whole(line, "a coordinate of a vertex", url, start + 1 + k)
                          for k, line in enumerate(lines[start:at])]
                if len(values) % 2:
                    raise ValueError(f"{url} line {start}: segment {m.group(1)} of tracing N{number} has "
                                     f"{len(values)} coordinate lines; vertices are an x line and a y line each")
                if values:
                    self.segments.append((len(self.ids) - 1, np.array(values, np.int64).reshape(-1, 2)))
        if at >= len(lines) or not lines[at].startswith(LAST):
            raise ValueError(f"{url} line {at + 1}: expected `// Tracing N<k>`, `// Segment <s> of Tracing N<k>` or "
                             f"`{LAST}`, got {(lines[at][:60] if at < len(lines) else 'the end of the file')!r}: "
                             "the file is cut short or is not laid out as NeuronJ writes it")
        if any(line.strip() for line in lines[at + 1:]):
            raise ValueError(f"{url} line {at + 2}: text after `{LAST}`")

    def offers(self) -> str:
        """What the file holds, for an error."""
        used: dict[str, int] = {}
        for kind, _ in self.kinds:
            used[self.types[kind]] = used.get(self.types[kind], 0) + 1
        vertices = sum(len(v) for _, v in self.segments)
        return (f"NeuronJ {self.version} data file with {len(self.ids)} tracings (ids "
                f"{_some([str(i) for i in self.ids])}; types {_some([f'{k}: {n}' for k, n in used.items()])}), "
                f"{len(self.segments)} segments and {vertices} vertices")


def _lines(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The pixels of the straight lines a[k] -> b[k] (x, y; whole numbers), both ends included, as (line index,
    pixels (m, 2)): one pixel at each step along the line's longer axis, the nearest to the line on the other
    axis (a pixel midway between two goes to the higher coordinate, so b -> a marks the same pixels)."""
    d = b - a
    steps = np.abs(d).max(axis=1)
    count = steps + 1
    line = np.repeat(np.arange(len(a)), count)
    t = (np.arange(line.size) - np.repeat(np.cumsum(count) - count, count))[:, None]
    n = np.maximum(steps, 1)[line][:, None]
    return line, a[line] + (2 * t * d[line] + n) // (2 * n)


class _Traces:
    """yx instance ids: each tracing's id on the pixels of its polylines; every other pixel 0."""
    axes: str = "yx"
    access: str = "plane"       # a plane costs no bytes (the tracings are read at open): the harness may search it
    voxel_size_nm: dict[str, float] | None = None   # NeuronJ writes pixel coordinates and no pixel size

    def __init__(self, shape: tuple[int, int], ids: np.ndarray, yx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint16")
        # one entry per marked pixel: where two tracings meet, the higher id keeps the pixel
        flat = yx[:, 0] * shape[1] + yx[:, 1]
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        last = np.ones(flat.size, bool)
        last[:-1] = flat[1:] != flat[:-1]
        self._ids = ids[last].astype(self.dtype)
        self._at = np.unravel_index(flat[last], shape)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept = [], [], []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
                sizes.append(picked.size)
            else:
                to[range(n)[sel]] = 0                   # an int out of range raises IndexError, like numpy
                sizes.append(1)
            kept.append(isinstance(sel, slice))
            place.append(to)
        out = np.zeros(sizes, self.dtype)
        y, x = (to[at] for to, at in zip(place, self._at))
        hit = (y >= 0) & (x >= 0)
        out[y[hit], x[hit]] = self._ids[hit]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def open_array(src: Source, io: IO) -> Array:
    tiffs: list[str] = []
    files: list[tuple[str, str]] = []
    starts: list[str] = []
    for url in src.urls:
        head = _read(io, url, 4)
        if head in TIFF_MAGIC:
            tiffs.append(url)
            starts.append(f"{url}: a TIFF")
            continue
        data = _read(io, url, TEXT_MAX + 1)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text or len(data) > TEXT_MAX:
            raise ValueError(f"{url} is neither a TIFF nor a text file of at most {TEXT_MAX >> 20} MiB (it starts "
                             f"{data[:16]!r}): the urls are one single-page TIFF and the NeuronJ data file (.ndf) "
                             "traced on it")
        files.append((url, text))
        starts.append(f"{url}: text starting {text[:36]!r}")
    if len(tiffs) != 1 or len(files) != 1:
        raise ValueError(f"the urls must be exactly one single-page TIFF (found {len(tiffs)}) and exactly one "
                         f"NeuronJ data file (found {len(files)} text files), in either order: a .ndf does not "
                         "state the size of the image it was traced on, so the image gives the label its grid, "
                         "and images differ in size, so each pair is an array of its own; got "
                         + ("; ".join(starts[:SHOWN]) or "no urls")
                         + (f"; ... ({len(starts)} urls)" if len(starts) > SHOWN else ""))
    ndf = _Ndf(files[0][1], files[0][0])
    ny, nx = _grid(io, tiffs[0])
    if not ndf.segments:
        raise ValueError(f"{ndf.url}: a {ndf.offers()}: nothing to draw; leave an image without tracings out of "
                         "the labels")
    vertices = np.concatenate([v for _, v in ndf.segments])
    (x0, y0), (x1, y1) = vertices.min(axis=0).tolist(), vertices.max(axis=0).tolist()
    if x0 < 0 or y0 < 0 or x1 >= nx or y1 >= ny:
        outside = int(((vertices < 0) | (vertices >= (nx, ny))).any(axis=1).sum())
        raise ValueError(f"{ndf.url}: {outside} of its {len(vertices)} vertices lie outside the {nx} x {ny} pixels "
                         f"(x, y) of {tiffs[0]}: its x runs {x0}..{x1} and its y {y0}..{y1}. The file is a "
                         f"{ndf.offers()}. The tracing is not of this image: NeuronJ saves <image>.ndf beside "
                         "<image>.tif, so pair the two files of the same name")
    # each vertex, and the line from it to the next vertex of its segment
    tracing = np.concatenate([np.full(len(v), k, np.int64) for k, v in ndf.segments])
    joined = np.concatenate([np.arange(len(v)) < len(v) - 1 for _, v in ndf.segments])
    start = np.flatnonzero(joined)
    line, pixels = _lines(vertices[start], vertices[start + 1])
    ids = np.array(ndf.ids, np.int64)
    return _Traces((ny, nx), np.concatenate([ids[tracing], ids[tracing[start][line]]]),
                   np.concatenate([vertices, pixels])[:, ::-1])             # x, y -> y, x
