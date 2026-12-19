"""The class of each JPEG of a set of loose files, as a label: the class is the name of the folder a file lies
in, and the files are the ones `jpeg-tiles-canvas-glob-krokicki-58` reads as a raw, in its order and on its
canvas.

The urls are those of the raw: a glob over an HTTP directory index `<dir url>/::<pattern>`, a zip member glob
`<zip url>::<pattern>`, a plain file or a zip member. Each is expanded with `io.expand` (a glob's files sorted
by name) and they are concatenated in binding order, so file k is plane k here as it is there. The JPEGs differ
in height and width, so every plane is `params.canvas` (height, width), the raw's canvas.

The array is `zyx` uint8. Plane k holds the id that `params.classes` gives the folder of file k over the
image's own height x width, at the place where the raw puts the image (centred: row (H - h) // 2, column
(W - w) // 2), and 0 beyond. The height and width come from the JPEG's frame header (SOFn); nothing is decoded.

`open_array` lists the files and reads the header of the first one. `read` reads the header of the file of
each plane it is asked for. Only without `canvas` is the header of every file read, several files at once, on
the way to an error that states the canvas to give.
"""
import re
from collections import Counter
from io import BytesIO
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are
# other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
STEP = 1 << 16      # bytes read at a time while looking for the frame header: it lies in the first few hundred
#                     bytes unless an EXIF block, a thumbnail or a colour profile precedes it
LISTED = 40         # folders an error lists


def _frame_size(fh: BinaryIO, url: str) -> tuple[int, int]:
    """(height, width) from the JPEG's frame header (SOFn), walking the segments before it. Only the bytes up to
    that header are read; nothing is decoded."""
    buf = fh.read(STEP)
    if buf[:2] != SOI:
        raise ValueError(f"{url} is not a JPEG (" + (f"starts {buf[:4]!r}" if buf else "it is empty") + ")")
    pos = 2
    while True:
        while len(buf) < pos + 9:       # a marker, its length and the 5 bytes of a frame header that give the size
            more = fh.read(max(STEP, pos + 9 - len(buf)))
            if not more:
                raise ValueError(f"{url}: the JPEG ends after {len(buf)} bytes, before a frame header (SOF)")
            buf += more
        if buf[pos] != 0xFF:
            raise ValueError(f"{url}: no JPEG marker at byte {pos} (found {buf[pos:pos + 2]!r})")
        marker = buf[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2)
            h, w = int.from_bytes(buf[pos + 5:pos + 7], "big"), int.from_bytes(buf[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{url}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{url}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(buf[pos + 2:pos + 4], "big")


def _member(url: str) -> str | None:
    """The zip member a url names (`<zip url>::<member>`), or None for a plain file. The `::` is looked for in
    the path, as the harness does, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return None if i < 0 else url[i + 2:]


def _folder(url: str) -> str:
    """The name of the folder a file lies in: the last folder of a zip member's path, as the zip writes it, or
    the last folder of a plain url's path, its percent-escapes decoded. '' for a file in no folder."""
    member = _member(url)
    if member is not None:
        return member.rpartition("/")[0].rpartition("/")[2]
    path = re.split(r"[?#]", url.partition("://")[2], maxsplit=1)[0]        # host/folders/file
    parts = path.split("/")
    if len(parts) < 3:
        return ""
    raw = re.sub(rb"%([0-9A-Fa-f]{2})", lambda m: bytes.fromhex(m.group(1).decode()), parts[-2].encode())
    return raw.decode("utf-8", "replace")


def _offer(folders: list[str]) -> str:
    """The folders of the array's files, in file order, with the number of files in each."""
    counts = Counter(folders)
    names = list(counts)
    return ("the array's files lie in " + ("the folder " if len(names) == 1 else f"{len(names)} folders: ")
            + ", ".join(f"{n!r} ({counts[n]} files)" for n in names[:LISTED])
            + (", ..." if len(names) > LISTED else ""))


class _Label:
    """One file per z plane: the class id of the file's folder over the image's height x width, centred on a
    canvas of zeros. The header of a file is read when its plane is first read, and its size is kept."""
    access = "plane"            # one file per z plane: any region of it costs that file's header
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size
    dtype = np.dtype(np.uint8)
    axes = "zyx"

    def __init__(self, io: IO, urls: list[str], ids: list[int], canvas: tuple[int, int]):
        self._io, self._urls, self._ids, self._canvas = io, urls, ids, canvas
        self.shape = (len(urls), *canvas)
        self._sizes: dict[int, tuple[int, int]] = {}    # plane -> (height, width) of its image

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            k = range(len(self._urls))[z]                # IndexError when out of range, like numpy
            self.measure([k])
            return self._plane(k)[idx]
        ks = list(range(len(self._urls))[z])
        if not ks:              # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        self.measure(ks)
        return np.stack([self._plane(k)[idx] for k in ks])

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: the class id where the raw's reader puts image k, 0 around it."""
        (h, w), (H, W) = self._sizes[k], self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._urls[k]} (plane {k}): the image is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. The label takes the canvas of the raw "
                             "it pairs with. Bound without params.canvas, the open reads the frame header of "
                             "every file and its error states the smallest canvas that holds them all")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = self._ids[k]
        return plane

    def measure(self, ks: list[int]) -> None:
        """Read the frame headers of the planes `ks` that were not read before: several files at once where the
        harness has `read_many` and the files are plain urls, else one after the other."""
        todo = [k for k in dict.fromkeys(ks) if k not in self._sizes]
        many = getattr(self._io, "read_many", None)
        plain = [k for k in todo if _member(self._urls[k]) is None]
        if many is not None and len(plain) > 1:
            try:        # the first bytes of each file; a file under 1 MiB is one block, which a raw's read reuses
                heads = many([(self._urls[k], 0, STEP) for k in plain])
            except NeedsFetch:      # a file without a length, or a server without Range: one at a time, below
                heads = []
            for k, head in zip(plain, heads):
                url = self._urls[k]
                if head is None:
                    raise ValueError(f"{url} (plane {k}) is in the listing and its host says it is not there")
                try:
                    self._sizes[k] = _frame_size(BytesIO(head), url)
                except ValueError:
                    if len(head) < STEP:    # the whole file was read
                        raise
                    # the frame header may lie beyond the first bytes: read on, below
        for k in todo:
            if k not in self._sizes:
                self._sizes[k] = self._one(self._urls[k])

    def _one(self, url: str) -> tuple[int, int]:
        try:
            with self._io.open(url) as fh:
                return _frame_size(fh, url)
        except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
            with open(self._io.fetch(url), "rb") as fh:
                return _frame_size(fh, url)

    def measured(self) -> str:
        """What the canvas has to hold, from the frame header of every file of the array. Only on the way to an
        error, so that the error names the canvas to give."""
        n = len(self._urls)
        self.measure(list(range(n)))
        hs, ws = [self._sizes[k][0] for k in range(n)], [self._sizes[k][1] for k in range(n)]
        kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
        return (f"Measured from the JPEG frame header of each of the array's {n} files: heights {min(hs)} to "
                f"{hs[kh]} (the tallest is {self._urls[kh]}, {hs[kh]}x{ws[kh]}), widths {min(ws)} to {ws[kw]} "
                f"(the widest is {self._urls[kw]}, {hs[kw]}x{ws[kw]}), height x width. The smallest canvas that "
                f"holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    canvas, classes = src.params.get("canvas"), src.params.get("classes")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "it is the canvas of the raw this label pairs with. Leave it out to have the error "
                         "name the largest height and width among the files")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and _whole(v) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map folder names (strings; quote a name that YAML reads as a "
                         "number) to class ids from 1 to 255, such as {'0-0.3': 1, '0.3-0.6': 2}, got "
                         f"{classes!r}")
    urls = [u for url in src.urls for u in io.expand(url)]      # a glob's files sorted by name, urls in binding order
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    folders = [_folder(u) for u in urls]
    if classes is None:
        raise ValueError("params.classes is missing: a mapping of folder names to class ids from 1 to 255. The "
                         f"class of a file is the name of the folder it lies in, and {_offer(folders)}")
    unnamed = [f for f in dict.fromkeys(folders) if f not in classes]
    if unnamed:
        raise ValueError(f"params.classes names {sorted(classes)} and not "
                         + ", ".join(repr(f) for f in unnamed[:LISTED]) + (", ..." if len(unnamed) > LISTED else "")
                         + f": {_offer(folders)}. The class of a file is the name of the folder it lies in ('' "
                         "is a file in no folder); give every folder an id in params.classes, or leave its "
                         "files out of the urls")
    array = _Label(io, urls, [classes[f] for f in folders], (canvas[0], canvas[1]) if canvas is not None else (1, 1))
    if canvas is None:
        raise ValueError("params.canvas is missing: [height, width] of every plane, the canvas of the raw this "
                         f"label pairs with. {array.measured()}")
    array.measure([0])
    array._plane(0)             # the first file is a JPEG and fits the canvas; a larger one raises here
    return array
