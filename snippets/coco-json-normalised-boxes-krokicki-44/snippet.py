"""The boxes that a COCO-style JSON holds for one of its images (`file_name`), as filled boxes on that image's
width x height grid, yx. The boxes are `bbox: [x_center, y_center, width, height]`, each normalised by the
image's width and height (0..1), as the U-2 OS time-lapse cell tracking dataset's annotations.json writes them.
A box is filled with its `cell_id` (instance) or its `category_id` (semantic).

The JSON may be far too long to parse whole (annotations.json is 966,899,095 bytes, 2,957,758 annotations of
51,150 images), so it is never held in memory and, when the file allows it, never read whole either:

1. The top-level object is walked through a moving window, an array one element at a time, up to the start of
   `annotations` (here 12 MB): `categories` and the one `images[]` entry are kept.
2. The image's entry states `num_annotations`. The annotations are looked for by bisection on `image_id`, as
   if `annotations[]` were sorted by it, and the run found is taken only if it has exactly that many elements:
   the file's own count is the check on the assumption.
3. Otherwise (no count, or another number found) `annotations[]` is read from its start to its end, one
   element at a time, and what the count says is then an error."""
import json
import math
import re
from typing import BinaryIO, Iterator

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
HEAD_STEP = 4 << 20      # bytes per read on the way to annotations[]
RUN_STEP = 1 << 20       # bytes per read of the stretch that bisection has narrowed down
SCAN_STEP = 32 << 20     # bytes per read when annotations[] is read from start to end
VALUE_MAX = 64 << 20     # the longest single value that is decoded in one piece (an element, a top-level scalar)
NEAR = 1 << 20           # bisection stops at a stretch of this many bytes (one block of the harness's cache)
PROBE = 1 << 16          # bytes looked at for an element's start at a bisection point
TRIES = 64               # '{' tried as an element's start in one probe
SNAP = 1e-6              # a box edge this close to a whole pixel is that pixel (float noise of centre +- half)
_WS = re.compile(r"[ \t\r\n]*")
_DECODER = json.JSONDecoder()


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


class _Boxes:
    """Filled boxes on a (ny, nx) grid, yx. A pixel holds the value of the smallest box that covers it (boxes are
    painted largest first, annotations[] order breaking ties: the later one is on top); 0 where none does."""

    def __init__(self, shape: tuple[int, int], boxes: np.ndarray, areas: np.ndarray, values: np.ndarray,
                 dtype: np.dtype):
        order = np.argsort(-areas, kind="stable")       # the areas of the boxes as stated, before clipping
        clipped = np.clip(boxes[order], 0, [shape[0], shape[1], shape[0], shape[1]])
        self._boxes, self._values = clipped, values[order]      # rows of y0, x0, y1, x1: [y0, y1) x [x0, x1)
        self.axes, self.shape, self.dtype = "yx", shape, dtype
        self.voxel_size_nm = None       # the JSON states no pixel size
        self.access = "chunk"           # a read paints the boxes that meet its region and costs no bytes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._boxes
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
            by0, bx0, by1, bx1 = (int(v) for v in b[k])
            out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = self._values[k]
        return np.array(out[yi][..., xi])


class _Json:
    """A JSON text read from byte `start` on through a moving window. The bytes are decoded as latin-1, one
    character per byte, so a position in the window is a byte offset of the file (a string that is shown or
    compared is put right by `_utf8`)."""

    def __init__(self, fh: BinaryIO, url: str, start: int, step: int):
        self._fh, self._url, self._step = fh, url, step
        self._buf, self._base, self._at, self._eof = "", start, 0, False
        fh.seek(start)

    @property
    def offset(self) -> int:
        """The byte offset of the file that the stream stands at."""
        return self._base + self._at

    def _more(self, count: int) -> bool:
        """Read `count` more bytes behind the window, dropping what is consumed; False at the file's end."""
        data = b"" if self._eof else self._fh.read(count)
        if not data:
            self._eof = True
            return False
        self._buf, self._base, self._at = self._buf[self._at:] + data.decode("latin-1"), self.offset, 0
        return True

    def peek(self) -> str:
        """The next character that is not whitespace, not consumed; '' at the file's end."""
        while True:
            self._at = _WS.match(self._buf, self._at).end()
            if self._at < len(self._buf):
                return self._buf[self._at]
            if not self._more(self._step):
                return ""

    def take(self, char: str, where: str) -> None:
        if (found := self.peek()) != char:
            raise ValueError(f"{self._url}: byte {self.offset}: expected {char!r} {where}, found "
                             f"{found or 'the end of the file'!r}")
        self._at += 1

    def value(self) -> object:
        """The value that starts here, decoded and consumed. The window grows until it holds the whole value."""
        self.peek()
        while True:
            error = None
            try:
                value, end = _DECODER.raw_decode(self._buf, self._at)
            except ValueError as e:     # the value is cut off by the window's end, or it is not JSON
                error = e
            else:
                # a number that ends with the window may go on in the file: whole only when something follows
                if end < len(self._buf) or self._eof:
                    self._at = end
                    return value
            held = len(self._buf) - self._at
            if held > VALUE_MAX:
                raise ValueError(f"{self._url}: byte {self.offset}: a JSON value longer than {VALUE_MAX} bytes, "
                                 "or no JSON at all; this snippet decodes one array element at a time")
            if not self._more(max(self._step, held)) and error is not None:
                raise ValueError(f"{self._url}: byte {self.offset}: the file ends inside a value, or the value is "
                                 f"not JSON ({error.__class__.__name__}: {str(error).split(':')[0]})")

    def items(self, opened: bool = False) -> Iterator[object]:
        """The elements of the array that starts here, one at a time; `opened` when the stream stands at an
        element instead of the array's '['."""
        if not opened:
            self.take("[", "to open an array")
            if self.peek() == "]":
                self._at += 1
                return
        while True:
            yield self.value()
            if self.peek() == "]":
                self._at += 1
                return
            self.take(",", "or ']' after an array's element")

    def keys(self) -> Iterator[str]:
        """The keys of the object that starts here, each yielded with the stream at its value, which the caller
        consumes before asking for the next key."""
        self.take("{", "to open the JSON object")
        if self.peek() == "}":
            self._at += 1
            return
        while True:
            key = self.value()
            if not isinstance(key, str):
                raise ValueError(f"{self._url}: byte {self.offset}: an object's key is not a string")
            self.take(":", "after an object's key")
            yield _utf8(key)
            if self.peek() == "}":
                self._at += 1
                return
            self.take(",", "or '}' after an object's value")

    def skip(self) -> None:
        """Consume the value that starts here: an array element by element, so it may be of any length."""
        if self.peek() == "[":
            for _ in self.items():
                pass
        else:
            self.value()


def _utf8(text: str) -> str:
    """A string of the latin-1 window as the UTF-8 it was written in."""
    if text.isascii():
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeError:        # it held \\u escapes, which the decoder has resolved already
        return text


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _name(entry: object) -> str | None:
    name = entry.get("file_name") if isinstance(entry, dict) else None
    return _utf8(name) if isinstance(name, str) else None


def _head(fh: BinaryIO, url: str, file_name: str) -> tuple[dict, list | None, int]:
    """(the images[] entry of `file_name`, categories[] or None, the byte offset of annotations[]'s '[').
    Reads on only until all three are known; an annotations[] that comes before them is passed element by
    element."""
    js = _Json(fh, url, 0, HEAD_STEP)
    if js.peek() != "{":
        raise ValueError(f"{url}: not a JSON object (it starts with {js.peek()!r})")
    matches, first, beside, total = [], [], [], None
    folder = file_name.rpartition("/")[0]
    categories, start = None, None
    for key in js.keys():
        if key == "images" and total is None and js.peek() == "[":
            total = 0
            for entry in js.items():
                total += 1
                name = _name(entry)
                if name == file_name:
                    matches.append(entry)
                elif name is not None:
                    if len(first) < 5:
                        first.append(name)
                    elif folder and len(beside) < 5 and name.rpartition("/")[0] == folder:
                        beside.append(name)
        elif key == "categories" and categories is None and js.peek() == "[":
            categories = list(js.items())
        elif key == "annotations" and start is None and js.peek() == "[":
            start = js.offset
            if total is not None and categories is not None:
                break
            js.skip()
        else:
            js.skip()
        if total is not None and categories is not None and start is not None:
            break
    if total is None or start is None:
        raise ValueError(f"{url}: not a COCO JSON: its top-level object has no "
                         f"{' and no '.join(k for k, v in (('images', total), ('annotations', start)) if v is None)}"
                         " list")
    if len(matches) != 1:
        offers = f"its {total} images[] start with file_name {first}"
        if beside:
            offers += f", and under {folder + '/'!r} it has {beside} among others"
        raise ValueError(f"{url}: {len(matches)} images[] entries have file_name {file_name!r}, need exactly one; "
                         f"{offers}")
    return matches[0], categories, start


def _probe(fh: BinaryIO, at: int, end: int) -> tuple[int, int] | None:
    """(byte offset, image_id) of the first annotations[] element that starts in [at, end) and lies within
    PROBE bytes of `at`; None when there is none."""
    fh.seek(at)
    text = fh.read(PROBE).decode("latin-1")
    i = -1
    for _ in range(TRIES):
        i = text.find("{", i + 1)
        if i < 0 or at + i >= end:
            return None
        try:
            value, stop = _DECODER.raw_decode(text, i)
        except ValueError:      # not an element's start (a '{' inside a string), or the element is cut off
            continue
        after = text[_WS.match(text, stop).end():][:1]
        if isinstance(value, dict) and _whole(value.get("image_id")) and after in (",", "]"):
            return at + i, value["image_id"]
    return None


def _bisected(fh: BinaryIO, url: str, size: int, start: int, image_id: int) -> list[dict]:
    """The annotations of `image_id`, found as if annotations[] (its '[' at byte `start`) were sorted by
    image_id: the run of them behind the last element with a smaller image_id. The caller checks the run's
    length against the file's count, since nothing here proves the order."""
    lo, hi, opened = start, size, False     # lo: the array's '[' or an element with a smaller image_id
    while hi - lo > NEAR:
        mid = (lo + hi) // 2
        found = _probe(fh, mid, hi)
        if found is None:
            hi = mid
        elif found[1] < image_id:
            lo, opened = found[0], True
        else:
            hi = found[0]
    run = []
    for a in _Json(fh, url, lo, RUN_STEP).items(opened):
        other = a.get("image_id") if isinstance(a, dict) else None
        if other == image_id and _whole(other):
            run.append(a)
        elif _whole(other) and other > image_id:
            break
    return run


def _annotations(fh: BinaryIO, url: str, size: int, start: int, image: dict, file_name: str) -> list[dict]:
    """The annotations[] elements of `image`, in the file's order."""
    image_id, count = image["id"], image.get("num_annotations")
    if _whole(count) and count >= 0:
        try:
            run = _bisected(fh, url, size, start, image_id)
        except ValueError:      # a probe sent the stream to a place that is no element: the scan below decides
            run = None
        if run is not None and len(run) == count:
            return run
    found = [a for a in _Json(fh, url, start, SCAN_STEP).items()
             if isinstance(a, dict) and _whole(a.get("image_id")) and a["image_id"] == image_id]
    if _whole(count) and len(found) != count:
        raise ValueError(f"{url}: the images[] entry of {file_name!r} states num_annotations {count}, but "
                         f"annotations[] has {len(found)} with its image_id {image_id}")
    return found


def _box(a: dict, shape: tuple[int, int], where: str) -> tuple[tuple[int, int, int, int], float]:
    """((y0, x0, y1, x1), area in pixels) of one normalised centre-form `bbox`: the pixels [y0, y1) x [x0, x1)
    it touches on the (height, width) grid, a fractional edge moved outwards. Not clipped to the grid."""
    bbox = a.get("bbox")
    if not isinstance(bbox, list) or len(bbox) != 4 or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
        raise ValueError(f"{where}: bbox is not a list of four numbers: {str(bbox)[:80]}")
    xc, yc, w, h = bbox
    if not (0 <= xc <= 1 and 0 <= yc <= 1 and 0 < w <= 1 and 0 < h <= 1):
        raise ValueError(f"{where}: bbox {bbox} is not [x_center, y_center, width, height] normalised by the "
                         "image's width and height: the centre must lie in 0..1 and the size in (0, 1]. This "
                         "snippet reads no pixel boxes (svs-coco-boxes-i308 reads those)")
    edges = []
    for centre, extent, n in ((yc, h, shape[0]), (xc, w, shape[1])):
        for edge in ((centre - extent / 2) * n, (centre + extent / 2) * n):
            edges.append(round(edge) if abs(edge - round(edge)) < SNAP else edge)
    y0, y1, x0, x1 = edges
    return (math.floor(y0), math.floor(x0), math.ceil(y1), math.ceil(x1)), (y1 - y0) * (x1 - x0)


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a server that states no size or ignores Range, a deflated zip member: staged whole
        return open(io.fetch(url), "rb")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"coco-json-normalised-boxes-krokicki-44 reads one JSON file, got {len(src.urls)} urls")
    url, file_name, mode = src.urls[0], src.params.get("file_name"), src.params.get("boxes")
    if not isinstance(file_name, str) or not file_name:
        raise ValueError("params.file_name is required: the images[].file_name of the image this label is for, as "
                         f"the JSON spells it (e.g. 001/images/049.tif), got {file_name!r}")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes is required: one of {BOX_MODES} (instance = each box filled with its "
                         f"cell_id, semantic = with its category_id), got {mode!r}")
    with _open(io, url) as fh:
        size = fh.seek(0, 2)
        image, categories, start = _head(fh, url, file_name)
        if not all(_whole(image.get(k)) and image[k] > 0 for k in ("height", "width")) or not _whole(
                image.get("id")):
            raise ValueError(f"{url}: the images[] entry of {file_name!r} has no whole-number id, height and "
                             f"width: {str(image)[:200]}")
        annotations = _annotations(fh, url, size, start, image, file_name)
    shape = (image["height"], image["width"])
    known = {c.get("id"): c.get("name") for c in categories or [] if isinstance(c, dict) and _whole(c.get("id"))}
    key = "cell_id" if mode == "instance" else "category_id"
    boxes, areas, values, seen = [], [], [], set()
    for a in annotations:
        where = f"{url}: annotation {a.get('id')} of {file_name!r}"
        box, area = _box(a, shape, where)
        value = a.get(key)
        if not _whole(value) or value < 1:
            raise ValueError(f"{where} has {key} {value!r}, not a whole number above 0; 0 is the background, so "
                             f"such a box has no {mode} value")
        if mode == "semantic" and value not in known:
            raise ValueError(f"{where} has category_id {value}, which categories[] does not list; it lists "
                             f"{known}")
        if mode == "instance" and value in seen:
            raise ValueError(f"{where} has cell_id {value}, which another annotation of the image has as well: "
                             "two boxes would be one instance")
        seen.add(value)
        boxes.append(box)
        areas.append(area)
        values.append(value)
    top = max(values, default=0)
    if mode == "instance":
        dtype = np.dtype("uint32")
    else:
        dtype = np.dtype("uint8" if top <= 255 else "uint16")
    if top > np.iinfo(dtype).max:
        raise ValueError(f"{url}: {key} {top} of {file_name!r} does not fit {dtype}")
    return _Boxes(shape, np.array(boxes, np.int64).reshape(-1, 4), np.array(areas, np.float64),
                  np.array(values, dtype), dtype)
