"""The boxes that ONE JSON member of a zip gives for every picture of the zip, painted as a label on the planes
of the pictures (`zyx`, uint16, 0 where no box is). The JSON is one object keyed by picture file name, extension
included, each value holding the picture's boxes and the class of each:

    {"img17_55808x49152.png": {"boxes": [[360, 348, 388, 367], ...], "labels": [2, ...]}, ...}

The planes are those `jpeg-png-zip-sizes-glob-i565` gives the same url, `glob`, `size` and `staged`: the members
the glob matches, sorted by name as strings, and of them the pictures of exactly `size` [height, width] (all of
them where they share one size). This snippet reads no picture, only each one's header for its size; the raw is
bound to that snippet.

A box is four numbers in pixels of its own picture, the near corner first. Which of them are x and which y the
file does not say, so the binding does (`params.order`: 'xyxy' = [x0, y0, x1, y1], 'yxyx' = [y0, x0, y1, x1]) and
the snippet reports what the values allow. The far corner is exclusive: a box is the columns [x0, x1) and rows
[y0, y1), pixel (row y, column x) being the square [x, x + 1) x [y, y + 1), so a box may end at the picture's
width or height and no further. Nothing is clipped: a box that reaches past its picture, or covers no pixel,
makes open fail and is reported.

`params.ids` chooses what is painted: 'semantic' the box's `labels` value, 'instance' the box's 1-based number in
its picture's `boxes` list. `params.label` keeps the boxes of one `labels` value. Boxes overlap; they are painted
largest first, so the smaller of two is on top.

`open_array` reads the zip's directory, the header of every matched picture and the JSON, and checks every box
of the array's pictures. `read` touches no file.
"""
import json
import math
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# where x0, y0, x1, y1 stand among a box's four numbers
ORDERS = {"xyxy": (0, 1, 2, 3), "yxyx": (1, 0, 3, 2)}
WRITTEN = {"xyxy": "[x0, y0, x1, y1]", "yxyx": "[y0, x0, y1, x1]"}
ID_MODES = ("semantic", "instance")
SHOWN = 8                   # names, sizes, boxes or patterns listed in an error before it is cut
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
HEAD = 1 << 16              # bytes of a JPEG read first when only its header is wanted
EDGES = ("A box is the columns [x0, x1) and rows [y0, y1) of its picture, the far corner exclusive, so it may end "
         "at the picture's width or height (read as the last pixel of the box, such a corner would lie one pixel "
         "past the picture); a box that reaches further is not clipped but refused.")
FORM = ('this snippet reads one JSON object keyed by picture file name: {"<name>.png": {"boxes": [[four numbers], '
        '...], "labels": [a whole number from 1 to 65535 per box, ...]}, ...}')

Size = tuple[int, int]                              # (height, width)
Entry = tuple[list[int], list[list[float]]]         # one picture: the label of each box, its four numbers as stated


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _cut(items: list[str], sep: str = ", ") -> str:
    return sep.join(items[:SHOWN]) + (f"{sep}... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _jpeg_header(data: bytes) -> Size | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(z: ZipFile, member: str, name: str) -> Size:
    """(height, width) of a picture from its header: the first bytes of the member are inflated, not the member.
    A PNG or a JPEG by its first bytes, as the raw's snippet tells them apart."""
    with z.open(member) as f:
        data = f.read(32)           # a PNG's signature and IHDR
        if data[:8] == PNG:
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            return height, width
        if data[:3] != JPEG:
            raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r}); params.glob is the raw's "
                             "pattern and matches pictures only")
        data += f.read(HEAD)        # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_header(data)
            if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_header(data + f.read())
        except ValueError as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _open_zip(url: str, io: IO, staged: bool) -> ZipFile:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be and staged
    whole when it cannot (a deflated member of an outer zip, a server without Range)."""
    if staged:
        return ZipFile(io.fetch(url))
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _sizes_offered(members: list[str], sizes: list[Size]) -> str:
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for member, s in zip(members, sizes):
        first.setdefault(s, _base(member))
    order = sorted(count, key=lambda s: (-count[s], s))
    return (f"the {len(members)} pictures matched have these sizes [height, width]: "
            + _cut([f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s]})" for s in order], "; "))


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _once(pairs: list[tuple[str, object]]) -> dict:
    """A JSON object as a dict; a key that appears twice raises (json keeps the last and drops the others)."""
    d = dict(pairs)
    if len(d) != len(pairs):
        twice = [k for k, n in Counter(k for k, _ in pairs).items() if n > 1]
        raise ValueError(f"the key {twice[0]!r} appears {len(pairs) - len(d) + 1} times in one object")
    return d


def _entry(doc: dict, key: str, where: str) -> Entry:
    """The labels and the boxes the JSON gives the picture named `key`, as the file states them."""
    entry = doc[key]
    boxes, labels = (entry.get("boxes"), entry.get("labels")) if isinstance(entry, dict) else (None, None)
    if not isinstance(boxes, list) or not isinstance(labels, list):
        raise ValueError(f"{where}: the value of {key!r} is not an object with a `boxes` list and a `labels` "
                         f"list: {str(entry)[:160]}. {FORM}")
    if len(boxes) != len(labels):
        raise ValueError(f"{where}: {key!r} has {len(boxes)} boxes and {len(labels)} labels; a box's class is the "
                         "entry of `labels` at its place, so the two lists have one length")
    for n, (box, label) in enumerate(zip(boxes, labels), 1):
        if not (isinstance(box, list) and len(box) == 4 and all(_number(v) for v in box)):
            raise ValueError(f"{where}: box {n} of {key!r} is not four numbers: {str(box)[:120]}. {FORM}")
        if not (_number(label) and float(label).is_integer() and 1 <= label <= 65535):
            raise ValueError(f"{where}: label {n} of {key!r} is {str(label)[:60]!r}, not a whole number from 1 to "
                             f"65535 (0 is where no box is). {FORM}")
    return [int(label) for label in labels], boxes


def _pixels(box: list[float], order: str) -> tuple[int, int, int, int]:
    """Columns [x0, x1) and rows [y0, y1) of a box: the pixels whose centre lies within its corners. For whole
    numbers these are the numbers themselves."""
    x0, y0, x1, y1 = (box[i] for i in ORDERS[order])
    return math.ceil(x0 - 0.5), math.ceil(y0 - 0.5), math.ceil(x1 - 0.5), math.ceil(y1 - 0.5)


def _fault(box: list[float], size: Size, order: str) -> str | None:
    """Why a box, read in `order`, is not a box of a picture of `size`; None when it is one."""
    x0, y0, x1, y1 = (box[i] for i in ORDERS[order])
    if x0 < 0 or y0 < 0 or x1 > size[1] or y1 > size[0]:
        return f"reaches past its {size[0]}x{size[1]} (height x width) picture"
    px0, py0, px1, py1 = _pixels(box, order)
    return "covers no pixel (no pixel centre lies between its corners)" if px0 >= px1 or py0 >= py1 else None


def _allowed(names: list[str], entries: list[Entry], size: Size, order: str) -> tuple[str, list[str]]:
    """What the values allow of one reading: a sentence, and the boxes that are not boxes of their picture."""
    faults: list[str] = []
    pictures = 0
    for name, (_, boxes) in zip(names, entries):
        found = [f"{name} box {n} {box} {why}" for n, box in enumerate(boxes, 1)
                 if (why := _fault(box, size, order))]
        faults += found
        pictures += bool(found)
    total = sum(len(boxes) for _, boxes in entries)
    x1, y1 = ORDERS[order][2:]
    edge = sum(box[x1] == size[1] or box[y1] == size[0] for _, boxes in entries for box in boxes)
    if faults:
        return (f"read as '{order}' {WRITTEN[order]}, {len(faults)} of the {total} boxes, in {pictures} pictures, "
                "do not lie within their picture", faults)
    return (f"read as '{order}' {WRITTEN[order]}, all {total} boxes lie within their picture, {edge} of them "
            "ending at its width or height exactly", faults)


class _Boxes:
    """The boxes of each picture painted on its plane: uint16, 0 where no box is."""
    access = "plane"            # a plane is painted whole for any box of it; no file is read
    voxel_size_nm = None        # the JSON states none
    axes = "zyx"
    dtype = np.dtype(np.uint16)

    def __init__(self, entries: list[Entry], size: Size, order: str, mode: str, only: int | None):
        self._entries, self._order, self._mode, self._only = entries, order, mode, only
        self.shape = (len(entries), *size)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted: its patches share it

    def _build(self, k: int) -> np.ndarray:
        """Boxes painted largest first (by the area their corners give), so the smaller of two overlapping
        boxes is on top; file order breaks ties, the later box on top. semantic: the box's label; instance: its
        1-based number in the picture's `boxes`. With `label` only that class's boxes, with the same values."""
        plane = np.zeros(self.shape[1:], self.dtype)
        labels, boxes = self._entries[k]
        area = [(box[2] - box[0]) * (box[3] - box[1]) for box in boxes]     # the same in either order
        for i in sorted(range(len(boxes)), key=lambda i: -area[i]):         # stable: equal areas keep file order
            if self._only is None or labels[i] == self._only:
                x0, y0, x1, y1 = _pixels(boxes[i], self._order)
                plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else labels[i]
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _classes(entries: list[Entry]) -> str:
    count = Counter(label for labels, _ in entries for label in labels)
    return ", ".join(f"{label} ({n} boxes)" for label, n in sorted(count.items())) or "none (no box)"


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    glob, member, size = params.get("glob"), params.get("boxes"), params.get("size")
    order, mode, only = params.get("order"), params.get("ids"), params.get("label")
    staged = params.get("staged", False)
    if len(src.urls) != 1 or any(ch in src.urls[0].partition("::")[2] for ch in "*?["):
        raise ValueError(f"the binding gives one url, the zip that holds the pictures and the JSON (got "
                         f"{list(src.urls)}); the pattern for the pictures goes in params.glob and the JSON's "
                         "member name in params.boxes")
    if size is not None and not _pair(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    if only is not None and (not isinstance(only, int) or isinstance(only, bool) or not 1 <= only <= 65535):
        raise ValueError(f"params.label must be one value of the JSON's `labels`, a whole number from 1 to 65535, "
                         f"got {only!r}")
    url = src.urls[0]
    z = _open_zip(url, io, staged)
    names = [n for n in z.namelist() if not n.endswith("/")]

    # the planes, chosen as jpeg-png-zip-sizes-glob-i565 chooses them
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: the raw's fnmatch pattern over the zip's member names for the "
                         f"pictures, such as '<folder>/*.png'. {url} holds: {_offers(names)}")
    matched = sorted(n for n in names if fnmatchcase(n, glob))
    if not matched:
        raise ValueError(f"params.glob {glob!r} matches no member of {url}, which holds: {_offers(names)}")
    jsons = sorted(n for n in names if n.lower().endswith(".json"))
    if not isinstance(member, str) or member not in names:
        what = "is required" if member is None else f"{member!r} is no member of the zip"
        raise ValueError(f"params.boxes {what}: the member name of the JSON that holds the boxes of every picture. "
                         f"The .json members of {url}: {_cut(jsons) or 'none'}")
    if member in matched:
        raise ValueError(f"params.glob {glob!r} also matches params.boxes {member!r}; the glob chooses the "
                         f"pictures only, as the raw's does. {url} holds: {_offers(names)}")
    sizes = [_header(z, m, f"{url}::{m}") for m in matched]
    if size is None and len(set(sizes)) > 1:
        raise ValueError("the pictures differ in size and an array has one shape: "
                         f"{_sizes_offered(matched, sizes)}. Give params.size, the size of the raw this label "
                         "pairs with; one raw and its labels per size")
    chosen: Size = (size[0], size[1]) if size is not None else sizes[0]
    members = [m for m, s in zip(matched, sizes) if s == chosen]
    if not members:
        raise ValueError(f"no matched picture has params.size {size}: {_sizes_offered(matched, sizes)}")

    where = f"{url}::{member}"
    try:
        doc = json.loads(z.read(member), object_pairs_hook=_once)   # zipfile inflates it and checks its CRC
    except ValueError as e:     # JSONDecodeError, UnicodeDecodeError and a key given twice
        raise ValueError(f"{where}: not a JSON this snippet reads ({e}). {FORM}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{where}: a JSON {type(doc).__name__}, not an object. {FORM}")
    keys = [_base(m) for m in members]
    twice = [k for k, n in Counter(keys).items() if n > 1]
    if twice:
        raise ValueError(f"params.glob {glob!r} matches several pictures named {_cut(twice)}; the JSON names a "
                         f"picture by its file name, so one array holds one folder. {url} holds: {_offers(names)}")
    missing = [k for k in keys if k not in doc]
    if missing:
        raise ValueError(f"{where}: {len(missing)} of the array's {len(keys)} pictures are no key of the JSON "
                         f"({_cut(missing)}). A key is a picture's file name with its extension; the JSON has "
                         f"{len(doc)} keys ({_cut(sorted(map(str, doc)))})")
    entries = [_entry(doc, k, where) for k in keys]

    # the order of a box's four numbers: the binding states it, the values say what they allow
    said = {o: _allowed(keys, entries, chosen, o) for o in ORDERS}
    choices = (f"Of the boxes of the array's {len(keys)} pictures of [{chosen[0]}, {chosen[1]}]: "
               + "; ".join(said[o][0] for o in ORDERS) + ". " + EDGES)
    if not isinstance(order, str) or order not in ORDERS:
        both = "" if any(said[o][1] for o in ORDERS) else (
            " The values fit both readings (they always do where the pictures are square), so the "
            "order is the record's to say or the pixels' to show: the boxes lie on the "
            "objects in one reading and are mirrored across the diagonal in the other")
        raise ValueError(f"params.order is required: 'xyxy' where a box is [x0, y0, x1, y1] or 'yxyx' where it is "
                         f"[y0, x0, y1, x1], the near corner first (got {order!r}). {choices}{both}")
    if said[order][1]:
        raise ValueError(f"{where}: params.order is '{order}'. {choices} Not within their picture: "
                         f"{_cut(said[order][1], '; ')}. Such a box means another order, another picture "
                         "size or a file this snippet does not read")

    if not isinstance(mode, str) or mode not in ID_MODES:
        raise ValueError(f"params.ids is required: 'semantic' paints each box with its `labels` value, 'instance' "
                         f"with its 1-based number in its picture's `boxes` (got {mode!r}). The `labels` values of "
                         f"the array's pictures: {_classes(entries)}; the most boxes in one picture: "
                         f"{max(len(boxes) for _, boxes in entries)}")
    if only is not None and not any(only in labels for labels, _ in entries):
        raise ValueError(f"params.label {only} is the label of no box of the array's {len(keys)} pictures; their "
                         f"`labels` values: {_classes(entries)}")
    if mode == "instance" and max(len(boxes) for _, boxes in entries) > 65535:
        raise ValueError(f"{where}: a picture with more than 65535 boxes exceeds uint16 instance ids")
    return _Boxes(entries, chosen, order, mode, only)
