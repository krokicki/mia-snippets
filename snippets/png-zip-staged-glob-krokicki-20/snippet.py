"""Grey PNG members of a zip that is staged whole with `io.fetch(<zip url>)` and read from the local file, chosen
by glob, one image per z plane (zyx).

The other zip snippets reach a member through `io.open` / `io.fetch` / `io.expand` on the zip, which need its
directory by range. A server that ignores Range and answers 200 with the whole body (www.health-atlas.de) fails
all of them with NeedsFetch; only `io.fetch` of the zip itself works there.

`open_array` stages each zip and reads the 33-byte PNG header of every member the glob matches; `read` inflates
and decodes the planes it is asked for. A 1-, 2- or 4-bit PNG gives its stored values (0/1 for a 1-bit mask), not
the 0..255 the decoder stretches them to.
"""
import re
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                     # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
DEPTHS = (1, 2, 4, 8, 16)       # the bit depths of a greyscale PNG (colour type 0)
COLOURS = {2: "RGB", 3: "palette", 4: "grey + alpha", 6: "RGBA"}
OFFERED = 40                    # name patterns (or sizes) an error lists before it only counts the rest
NUMBER = re.compile(r"(?<![A-Za-z0-9])\d+(?![A-Za-z0-9])")     # a run of digits that is a whole word: 01 in tile_01_02

File = tuple[ZipFile, str, str]             # (the staged zip, its url, a member name)
Layout = tuple[int, int, int]               # (height, width, bit depth) of a grey PNG


def _offers(names: list[str]) -> str:
    """What a zip holds, short enough for an error: its file names with every whole-word number replaced by #
    (CD14 and Pax5 keep theirs), each pattern with its number of files and its first name."""
    count: Counter[str] = Counter()
    first: dict[str, str] = {}
    for n in sorted(names):
        pattern = NUMBER.sub("#", n)
        count[pattern] += 1
        first.setdefault(pattern, n)
    lines = [f"  {p}  ({count[p]}; first: {first[p]})" if count[p] > 1 or p != first[p] else f"  {p}"
             for p in sorted(count)]
    more = [f"  ... and {len(lines) - OFFERED} more patterns"] if len(lines) > OFFERED else []
    return "\n".join([f"{len(names)} files, by name with numbers as #:"] + lines[:OFFERED] + more)


def _layout(z: ZipFile, url: str, member: str) -> Layout:
    """(height, width, bit depth) from the member's IHDR chunk; only the start of the member is inflated."""
    with z.open(member) as fh:
        head = fh.read(HEADER)
    name = f"{url}::{member}"
    if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG file (starts {head[:8]!r})")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour != 0:
        raise ValueError(f"{name} is not a greyscale PNG (colour type {colour}: {COLOURS.get(colour, 'unknown')}); "
                         "this snippet reads greyscale PNGs, one sample per pixel, only")
    if depth not in DEPTHS or not width or not height:
        raise ValueError(f"{name}: bit depth {depth}, {width}x{height} is not a valid greyscale PNG header")
    return height, width, depth


def _sizes(files: list[File], layouts: list[Layout]) -> str:
    """The sizes the matched files come in, for an error: each as params.size takes it, with its files."""
    groups: dict[tuple[int, int], list[str]] = {}
    for (_, _, member), (height, width, _) in zip(files, layouts):
        groups.setdefault((height, width), []).append(member)
    lines = [f"  size: [{h}, {w}]  " + (f"({len(m)} files; first: {m[0]}; last: {m[-1]})" if len(m) > 1
                                        else f"(1 file: {m[0]})")
             for (h, w), m in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))]
    more = [f"  ... and {len(lines) - OFFERED} more sizes"] if len(lines) > OFFERED else []
    return "\n".join(lines[:OFFERED] + more)


class _Stack:
    """Grey PNGs of one height, width and bit depth, one per z plane, read from staged zips."""

    axes = "zyx"                # z is there for one file too: a stack of separate images, not depth
    voxel_size_nm = None        # a pHYs chunk is a print density more often than a pixel size
    access = "plane"            # one file per plane: any y/x region costs inflating and decoding that whole image

    def __init__(self, files: list[File], layout: Layout):
        self._files = files
        height, width, depth = layout
        self._plane_shape = (height, width)
        self._top = (1 << depth) - 1 if depth < 8 else None     # largest stored value of a 1/2/4-bit file
        self.shape = (len(files), height, width)
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self._last: tuple[int, np.ndarray] | None = None        # the last decoded plane: its crops share one decode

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
        """The decoded image of file k, (Y, X), as its header promised."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        z, url, member = self._files[k]
        a = np.asarray(imagecodecs.png_decode(z.read(member)))      # zipfile inflates and checks the member's CRC
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            raise ValueError(f"{url}::{member}: decoded as {a.dtype} {a.shape}, its header says {self.dtype} "
                             f"{self._plane_shape}; a tRNS chunk (transparency the decoder turns into an alpha "
                             "sample) does that, and this snippet does not read such a file")
        if self._top is not None and int(a.max()) > self._top:
            # libpng stretches 1/2/4-bit grey to 0..255 (stored * 255 / top); undo it, exactly or not at all
            scale = 255 // self._top
            if np.any(a % scale):
                raise ValueError(f"{url}::{member}: decoded values are not multiples of {scale}, so the stored "
                                 f"0..{self._top} values cannot be recovered")
            a = a // scale
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    glob, size = src.params.get("glob"), src.params.get("size")
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob must be a pattern over the zip's member names such as "
                         f"'images/*_channel_DAPI_*.png', got {glob!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width] in pixels, got {size!r}")
    if not src.urls:
        raise ValueError("png-zip-staged-glob-krokicki-20 needs at least one zip url")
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
    if size is not None:
        keep = [k for k, (height, width, _) in enumerate(layouts) if [height, width] == size]
        if not keep:
            raise ValueError(f"params.size {size} is the size of none of the {len(files)} files that params.glob "
                             f"{glob!r} matches. They are:\n{_sizes(files, layouts)}")
        files, layouts = [files[k] for k in keep], [layouts[k] for k in keep]
    elif len({(height, width) for height, width, _ in layouts}) > 1:
        raise ValueError(f"the {len(files)} files that params.glob {glob!r} matches differ in height and width, "
                         "and an array has one shape. Bind one array per size with params.size (and the same "
                         f"for the labels paired with it), or narrow the glob:\n{_sizes(files, layouts)}")
    depths = Counter(depth for _, _, depth in layouts)
    if len(depths) > 1:
        raise ValueError(f"the {len(files)} files that params.glob {glob!r} matches differ in bit depth "
                         f"({', '.join(f'{n} of {d}-bit' for d, n in sorted(depths.items()))}); narrow the glob "
                         "to the files of one kind")
    return _Stack(files, layouts[0])
