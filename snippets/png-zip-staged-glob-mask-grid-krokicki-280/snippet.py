"""Grey PNG members of a zip that is staged whole and read from the local file, chosen by glob, one image per z
plane (zyx); and, with `params.grid`, 1-bit masks of whatever size, each brought onto one pixel grid.

A deposit that publishes its images scaled down to one size (256 x 256) and the masks of the same frames on each
microscope's acquisition grid (3040, 2400 and 1992 pixels square) has no image on the masks' grids, and the masks
have no common shape. With `grid: [256, 256]` every mask is the same field of view sampled finer: a grid pixel is
1 where the mask covers at least half of the rectangle of mask pixels it stands for. Without `grid` the files are
stacked as they are stored and must share one size.

`open_array` stages each zip with `io.fetch(<zip url>)` and reads the 33-byte PNG header of every member the glob
matches; `read` inflates and decodes the planes it is asked for. A 1-, 2- or 4-bit PNG gives its stored values
(0/1 for a 1-bit mask), not the 0..255 the decoder stretches them to.
"""
import re
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "png-zip-staged-glob-mask-grid-krokicki-280"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                     # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
DEPTHS = (1, 2, 4, 8, 16)       # the bit depths of a greyscale PNG (colour type 0)
COLOURS = {2: "RGB", 3: "palette", 4: "grey + alpha", 6: "RGBA"}
OFFERED = 40                    # name patterns (or sizes) an error lists before it only counts the rest
NUMBER = re.compile(r"(?<![A-Za-z0-9])\d+(?![A-Za-z0-9])")     # a run of digits that is a whole word: 01 in tile_01_02

File = tuple[ZipFile, str, str]             # (the staged zip, its url, a member name)
Layout = tuple[int, int, int]               # (height, width, bit depth) of a grey PNG


def _grouped(names: list[str], pattern: Callable[[str], str]) -> list[str]:
    """One line per pattern of the names: the pattern, its number of files and its first name."""
    count: Counter[str] = Counter()
    first: dict[str, str] = {}
    for n in sorted(names):
        p = pattern(n)
        count[p] += 1
        first.setdefault(p, n)
    return [f"  {p}  ({count[p]}; first: {first[p]})" if count[p] > 1 or p != first[p] else f"  {p}"
            for p in sorted(count)]


def _folder(name: str) -> str:
    """A member name as the glob that takes its folder's files of the same extension: images/*.png."""
    folder, _, base = name.rpartition("/")
    stem, dot, extension = base.rpartition(".")
    return (folder + "/" if folder else "") + ("*." + extension if dot and stem else base)


def _offers(names: list[str]) -> str:
    """What a zip holds, short enough for an error: its file names with every whole-word number replaced by #,
    each pattern with its number of files and its first name. Names that numbers do not group (a plate and a well
    in each: P0002, F01) are listed by folder and extension instead, as globs."""
    lines = _grouped(names, lambda n: NUMBER.sub("#", n))
    if len(lines) <= OFFERED:
        return "\n".join([f"{len(names)} files, by name with numbers as #:"] + lines)
    lines = _grouped(names, _folder)
    more = [f"  ... and {len(lines) - OFFERED} more folders"] if len(lines) > OFFERED else []
    return "\n".join([f"{len(names)} files, by folder and extension:"] + lines[:OFFERED] + more)


def _layout(z: ZipFile, url: str, member: str) -> Layout:
    """(height, width, bit depth) from the member's IHDR chunk; only the start of the member is inflated."""
    with z.open(member) as fh:
        head = fh.read(HEADER)
    name = f"{url}::{member}"
    if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG file (starts {head[:8]!r}); narrow params.glob to the PNGs")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour != 0:
        raise ValueError(f"{name} is not a greyscale PNG (colour type {colour}: {COLOURS.get(colour, 'unknown')}); "
                         "this snippet reads greyscale PNGs, one sample per pixel, only")
    if depth not in DEPTHS or not width or not height:
        raise ValueError(f"{name}: bit depth {depth}, {width}x{height} is not a valid greyscale PNG header")
    return height, width, depth


def _sizes(files: list[File], layouts: list[Layout]) -> str:
    """The sizes and bit depths the matched files come in, for an error, most files first."""
    groups: dict[Layout, list[str]] = {}
    for (_, _, member), layout in zip(files, layouts):
        groups.setdefault(layout, []).append(member)
    lines = [f"  {h} x {w} (height x width), {d}-bit: " + (f"{len(m)} files; first: {m[0]}; last: {m[-1]}"
                                                           if len(m) > 1 else f"1 file: {m[0]}")
             for (h, w, d), m in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))]
    more = [f"  ... and {len(lines) - OFFERED} more sizes"] if len(lines) > OFFERED else []
    return "\n".join(lines[:OFFERED] + more)


def _fits(layout: Layout, grid: tuple[int, int]) -> bool:
    """Whether a file can be reduced onto the grid: not smaller than it, and of its aspect ratio (the width the
    grid's ratio gives the file's height is the file's, to less than a pixel)."""
    height, width, _ = layout
    return height >= grid[0] and width >= grid[1] and abs(width * grid[0] - height * grid[1]) < max(grid)


def _cover(m: np.ndarray, n: int) -> np.ndarray:
    """m (rows, columns) summed along its rows into n equal parts: part i is the integral of m over rows
    [i * rows / n, (i + 1) * rows / n), a row that straddles two parts shared between them by length. In units of
    1/n of a row, so that every number is an integer; needs rows >= n."""
    rows = m.shape[0]
    q, r = np.divmod(np.arange(n + 1, dtype=np.int64) * rows, n)       # part i starts in row q[i], r[i]/n into it
    part = n * np.add.reduceat(m, q[:-1], axis=0, dtype=np.int64)      # the rows q[i] .. q[i+1]-1, whole
    part -= r[:-1, None] * m[q[:-1]]                                    # less the start of row q[i], the part before
    part += r[1:, None] * m[np.minimum(q[1:], rows - 1)]                # plus the start of row q[i+1] (r is 0 at the end)
    return part


def _on_grid(mask: np.ndarray, grid: tuple[int, int]) -> np.ndarray:
    """A 0/1 mask (Y, X) on a grid of grid[0] x grid[1] pixels over the same field of view: 1 where the mask covers
    at least half of the grid pixel's rectangle. Exact (integer areas); a mask of the grid's size comes back equal."""
    area = _cover(_cover(mask, grid[0]).T, grid[1]).T       # covered area per grid pixel, in 1/(grid[0]*grid[1]) px
    return (2 * area >= mask.shape[0] * mask.shape[1]).astype(np.uint8)


class _Stack:
    """Grey PNGs, one per z plane, read from staged zips: of one height, width and bit depth as stored, or 1-bit
    masks of any size reduced onto `grid`."""

    axes = "zyx"                # z is there for one file too: a stack of separate images, not depth
    voxel_size_nm = None        # a pHYs chunk is a print density more often than a pixel size
    access = "plane"            # one file per plane: any y/x region costs inflating and decoding that whole image

    def __init__(self, files: list[File], layouts: list[Layout], grid: tuple[int, int] | None):
        self._files, self._layouts, self._grid = files, layouts, grid
        depth = layouts[0][2]
        self._plane_shape = grid if grid is not None else layouts[0][:2]
        self._top = (1 << depth) - 1 if depth < 8 else None     # largest stored value of a 1/2/4-bit file
        self.shape = (len(files), *self._plane_shape)
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane returned: its crops share one decode

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[y, x].copy()     # IndexError like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self._plane_shape, self.dtype)[y, x]               # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        """The image of file k, (Y, X): as stored, or on the grid."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        z, url, member = self._files[k]
        stored = self._layouts[k][:2]
        a = np.asarray(imagecodecs.png_decode(z.read(member)))      # zipfile inflates and checks the member's CRC
        if a.shape != stored or a.dtype != self.dtype:
            raise ValueError(f"{url}::{member}: decoded as {a.dtype} {a.shape}, its header says {self.dtype} "
                             f"{stored}; a tRNS chunk (transparency the decoder turns into an alpha "
                             "sample) does that, and this snippet does not read such a file")
        if self._top is not None and int(a.max()) > self._top:
            # libpng stretches 1/2/4-bit grey to 0..255 (stored * 255 / top); undo it, exactly or not at all
            scale = 255 // self._top
            if np.any(a % scale):
                raise ValueError(f"{url}::{member}: decoded values are not multiples of {scale}, so the stored "
                                 f"0..{self._top} values cannot be recovered")
            a = a // scale
        if self._grid is not None and stored != self._grid:
            a = _on_grid(a, self._grid)
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    glob, grid = src.params.get("glob"), src.params.get("grid")
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob must be a pattern over the zip's member names such as "
                         f"'images_labeled_masks/*.png', got {glob!r}")
    if grid is not None and not (isinstance(grid, list) and len(grid) == 2
                                 and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in grid)):
        raise ValueError("params.grid must be [height, width] in pixels, the y and x of the raw array the masks "
                         f"pair with, got {grid!r}")
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one zip url")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    for url in src.urls:
        if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
            raise ValueError(f"{url}: a url names the zip itself, which is staged whole (no '::'); the pattern "
                             "for the PNG members inside it goes in params.glob")
    files: list[File] = []
    for url in src.urls:
        z = ZipFile(io.fetch(url))          # the whole zip, staged once per job and cached
        names = [n for n in z.namelist() if not n.endswith("/")]
        matched = sorted(n for n in names if fnmatchcase(n, glob))
        if not matched:
            raise ValueError(f"params.glob {glob!r} matches no member of {url}. The zip holds {_offers(names)}")
        files += [(z, url, n) for n in matched]
    layouts = [_layout(z, url, member) for z, url, member in files]
    matches = f"the {len(files)} files that params.glob {glob!r} matches"
    if grid is None:
        if len({(height, width) for height, width, _ in layouts}) > 1:
            raise ValueError(f"{matches} differ in height and width, and an array has one shape. If they are 1-bit "
                             "masks that each cover the whole field of view of an image of another size, set "
                             "params.grid to that image's [height, width] (the y and x of the raw array they pair "
                             f"with) and each is brought onto it; otherwise narrow the glob to one size:\n"
                             f"{_sizes(files, layouts)}")
        if len({depth for _, _, depth in layouts}) > 1:
            raise ValueError(f"{matches} differ in bit depth; narrow the glob to the files of one kind:\n"
                             f"{_sizes(files, layouts)}")
        return _Stack(files, layouts, None)
    on = (grid[0], grid[1])
    if any(depth != 1 for _, _, depth in layouts):
        raise ValueError(f"params.grid is for 1-bit masks, and {matches} are not all 1-bit. A grid pixel takes the "
                         "value 0 or 1 that covers most of it; the intensities of an image would have to be "
                         "averaged, which this snippet does not do. Leave params.grid out for images, or narrow "
                         f"the glob to the masks:\n{_sizes(files, layouts)}")
    if not all(_fits(layout, on) for layout in layouts):
        raise ValueError(f"params.grid {grid} does not fit {matches}: a file is reduced onto the grid, so it must be "
                         "at least as high and as wide as the grid and have its aspect ratio (height : width = "
                         f"{grid[0]} : {grid[1]}). They are:\n{_sizes(files, layouts)}")
    return _Stack(files, layouts, on)
