"""The class of each JPEG that a glob picks from the members of a zip, as a label on a canvas: one member per z
plane (`zyx`, uint8), the plane holding the id that `params.classes` gives the folder the member lies in on the
pixels the picture occupies in the centre of its plane, and 0 on the rest.

It is the label of the planes that `jpeg-zip-colour-canvas-glob-i726` reads from the same zip: pictures of
differing height and width, each unchanged in the centre of a plane of `params.canvas` (height, width), at row
(height - h) // 2 and column (width - w) // 2. Given that array's urls and its `glob`, `canvas`, `count`,
`skip_larger`, `skip_fitting` and `staged`, this snippet chooses the same members in the same order (the matches
of each zip sorted by name as strings, zip after zip in binding order) and puts each id where that array puts
the picture.

A member's class is the folder it lies in, the last folder of its path (`lung_n` for `set/lung_n/lung_n_7.jpg`).
`params.classes` maps folder names to ids from 1 to 255; 0 is the canvas around a picture.

`open_array` reads each zip's directory and the frame header (SOF) of every member the glob chooses, which
states its height and width. `read` reads nothing: no picture is decoded, at open or after.
"""
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LISTED = 40                 # folders an error lists
JPEG_NAMES = (".jpg", ".jpeg", ".jpe", ".jfif")

Size = tuple[int, int]      # (height, width)


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    staged zip, one in the raw cache) is read as it is and holds nothing."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""
        try:
            f.fileno()
            self._on_disk = True
        except OSError:         # io's range file has no descriptor
            self._on_disk = False

    def hold(self, start: int, end: int) -> None:
        if not self._on_disk:
            self._f.seek(start)
            self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class Picture(NamedTuple):
    """One z plane: a member of a zip, the height and width its frame header states, and its folder."""
    url: str                # of the zip
    member: str
    h: int
    w: int

    @property
    def name(self) -> str:
        return f"{self.url}::{self.member}"

    @property
    def folder(self) -> str:
        """The folder the member lies in, the last one of its path; '' for a member at the zip's root."""
        return self.member.rpartition("/")[0].rpartition("/")[2]


def _open_zip(url: str, io: IO, staged: bool) -> tuple[_Held, ZipFile]:
    """The zip at `url` and the file it is read through: staged whole when the binding asks for it, else by range
    when it can be (a plain URL, a stored member of an outer zip; `io` reads a zip that is in the raw cache in
    place) and staged whole when it cannot (a deflated member of an outer zip, a server without Range)."""
    try:                        # a server that ignores Range says so at the first read, of the zip's directory
        held = _Held(open(io.fetch(url), "rb") if staged else io.open(url))
        return held, ZipFile(held)              # zipfile needs seek, tell and read of its file, no more
    except NeedsFetch:
        held = _Held(open(io.fetch(url), "rb"))
        return held, ZipFile(held)


def _folders(names: list[str], path: bool) -> str:
    """The folders that `names` lie in, each with the number of files of each ending and a first file, a JPEG
    where there is one. `path`: the whole path of a folder, as a glob is anchored at it; otherwise its last
    part, which is the class."""
    held: dict[str, tuple[Counter, list[str]]] = {}
    for n in sorted(names):
        folder, _, base = n.rpartition("/")
        key = folder + "/" * bool(folder) if path else folder.rpartition("/")[2]
        ends, first = held.setdefault(key, (Counter(), [n]))
        end = "." + base.rpartition(".")[2].lower() if "." in base.strip(".") else "(no ending)"
        ends[end] += 1
        if end in JPEG_NAMES and not first[0].lower().endswith(JPEG_NAMES):
            first[0] = n
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(held.items(), key=lambda kv: (kv[0].startswith("__MACOSX"), kv[0]))
    shown = [f"{folder or '(the root of the zip)'!r} ({', '.join(f'{c} {e}' for e, c in ends.most_common(6))}"
             f"; e.g. {first[0]})" for folder, (ends, first) in order[:LISTED]]
    return "; ".join(shown) + (f"; ... ({len(held)} folders)" if len(held) > LISTED else "")


def _frame(head: bytes, name: str) -> Size | None:
    """(height, width) from a JPEG's frame header (SOFn), walking the segments before it; None when `head`, the
    start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG: " + (f"it starts {head[:4]!r}" if head else "it is empty")
                         + "; leave it out with a narrower params.glob (anchor the pattern at the folder, "
                         "'set/*/*.jpg': a bare '*.jpg' also matches macOS sidecars such as "
                         "'__MACOSX/set/a/._b.jpg')")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(url: str, held: _Held, z: ZipFile, infos: list[ZipInfo]) -> list[Picture]:
    """Each member with the (height, width) of its frame header, from the first HEAD bytes of its data (the whole
    member where the frame header lies later, behind an EXIF block or a colour profile). Read by range, members
    that lie close together in the zip are read in one piece: a request for a long run is cheaper than one per
    member, and these are the runs jpeg-zip-colour-canvas-glob-i726 reads for the same members, which `io` holds
    once for both."""
    def span(info: ZipInfo) -> tuple[int, int]:
        """The bytes of the zip that hold `info`'s local header and the first HEAD bytes of its data."""
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + HEAD

    sizes: dict[str, Size] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start, end = span(order[k])
        j = k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, span(order[j])[1]), j + 1
        held.hold(start, end)
        for info in order[k:j]:
            name = f"{url}::{info.filename}"
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                size = _frame(member.read(HEAD), name)
            if size is None and info.file_size > HEAD:
                size = _frame(z.read(info), name)
            if size is None:
                raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header (SOF)")
            sizes[info.filename] = size
        k = j
    held.drop()
    return [Picture(url, i.filename, *sizes[i.filename]) for i in infos]


def _sizes(pictures: list[Picture]) -> str:
    """What the pictures offer a canvas: the range of their heights and widths, the sizes most of them have, the
    tallest and the widest, and the smallest canvas that holds them all."""
    tall, wide = max(pictures, key=lambda p: p.h), max(pictures, key=lambda p: p.w)
    common = Counter((p.h, p.w) for p in pictures).most_common(6)
    return (f"the {len(pictures)} pictures are {min(p.h for p in pictures)} to {tall.h} pixels high and "
            f"{min(p.w for p in pictures)} to {wide.w} wide (height x width; the most frequent sizes are "
            f"{', '.join(f'{h}x{w} ({n})' for (h, w), n in common)}); the tallest is {tall.member} "
            f"({tall.h}x{tall.w}), the widest {wide.member} ({wide.h}x{wide.w}). The smallest canvas that holds "
            f"them all is canvas: [{tall.h}, {wide.w}]")


class _Classes:
    """One member per z plane: the id of its folder on the pixels the picture occupies in the centre of the
    canvas, 0 around them. Every size was read at open, so a read builds its region from numbers alone."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # as the raw planes it pairs with; a read fetches nothing
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, pictures: list[Picture], ids: list[int], canvas: Size):
        self._pictures, self._ids, self._canvas = pictures, ids, canvas
        self.shape = (len(pictures), *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z], y, x)    # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self._canvas)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: picture k's class id where the region meets the picture, 0 elsewhere."""
        (H, W), picture = self._canvas, self._pictures[k]
        top, left = (H - picture.h) // 2, (W - picture.w) // 2
        rows, cols = np.arange(H)[y], np.arange(W)[x]          # the rows and columns asked for, by numpy's rules
        on_y, on_x = (rows >= top) & (rows < top + picture.h), (cols >= left) & (cols < left + picture.w)
        return (np.multiply.outer(on_y, on_x) * self.dtype.type(self._ids[k])).astype(self.dtype)


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _classes(value: object) -> dict[str, int] | None:
    """params.classes as folder name -> id, or None when it is no such mapping. YAML reads a folder named 0 or
    12 as a number: it is taken as the name '0' or '12'."""
    def whole(v: object) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    if not (isinstance(value, dict) and value and all(
            (isinstance(k, str) or whole(k)) and whole(v) and 1 <= v <= 255 for k, v in value.items())):
        return None
    classes = {str(k): v for k, v in value.items()}
    return classes if len(classes) == len(value) else None      # a folder named twice, as a number and as text


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, count = p.get("glob"), p.get("canvas"), p.get("count")
    skip_larger, skip_fitting, staged = p.get("skip_larger", False), p.get("skip_fitting"), p.get("staged", False)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/*/*.jpg', got {glob!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for key, value in (("skip_larger", skip_larger), ("staged", staged)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    # the members first, from the directories alone: a glob or a mapping that does not fit costs no header
    zips: list[tuple[str, _Held, ZipFile, list[ZipInfo]]] = []
    for url in urls:
        held, z = _open_zip(url, io, staged)
        members = [n for n in z.namelist() if not n.endswith("/")]
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the pictures, such as "
                             f"'set/*/*.jpg'; the {len(members)} members of {url} lie in the folders "
                             f"{_folders(members, True)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; its {len(members)} members lie "
                             f"in the folders {_folders(members, True)}")
        zips.append((url, held, z, [infos[n] for n in sorted(infos)]))
    matched = [i.filename for _, _, _, infos in zips for i in infos]
    offered = (f"the {len(matched)} members that params.glob {glob!r} matches lie in the folders "
               f"{_folders(matched, False)}")
    classes = _classes(p.get("classes"))
    if classes is None:
        raise ValueError("params.classes must map folder names to class ids from 1 to 255 (0 is the canvas "
                         "around a picture), each folder once, such as {benign: 1, malignant: 2}, got "
                         f"{p.get('classes')!r}; {offered}")
    missing = sorted({n.rpartition("/")[0].rpartition("/")[2] for n in matched} - set(classes))
    if missing:
        raise ValueError(f"params.classes gives no id to {missing}: {offered}, and params.classes names "
                         f"{sorted(classes)}. The folder a member lies in (the last of its path) is its class: "
                         "give each of these folders an id from 1 to 255, or narrow params.glob to the folders "
                         "that are classes")

    found: list[Picture] = []
    for url, held, z, infos in zips:
        found += _frames(url, held, z, infos)

    # the choice of jpeg-zip-colour-canvas-glob-i726, so that plane k here is plane k there
    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left = (f"; of the {len(found)} pictures the glob matches, {len(found) - len(rest)} fit "
                f"params.skip_fitting {fitting} and are left out")
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane, the canvas of the raw this "
                         f"label pairs with; {_sizes(rest)}{left}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give the canvas of the raw this label pairs with, and skip_larger: true "
                         "where the raw has it")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} pictures (of {len(found)} the glob matches)")
    return _Classes(chosen, [classes[i.folder] for i in chosen], (H, W))
