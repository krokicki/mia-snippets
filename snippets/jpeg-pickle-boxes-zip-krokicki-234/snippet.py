"""Pixel boxes kept in a Python pickle, rasterised on the grids of the JPEG tiles they annotate; pickle and tiles
are members of one zip.

The one url is the pickle, `<zip url>::<member>.pkl`: a dict whose keys are image file names and whose values are
lists of `({'x1': .., 'x2': .., 'y1': .., 'y2': ..}, class label)` tuples, corners in pixels of that image.
`params.images` is a glob over the same zip's members naming the JPEG tiles; every tile is one z plane, sorted by
member name, and a dict key belongs to the tile whose file name it is. A tile without a key, or with an empty
list, is an all-background plane.

The pickle is never unpickled. `_unpickle` walks its opcodes and builds dicts, lists, tuples, strings, ints and
floats only; any opcode that could name or call something raises. `open_array` reads the zip's directory, the
pickle and the first tile's JPEG header; `read` reads the header of each tile it paints. No pixel is decoded.
"""
import math
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
CORNERS = ("x1", "x2", "y1", "y2")
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HEAD = 1 << 16      # bytes of a JPEG read for its header before the whole file is asked for
SNAP = 1e-6         # pixels: a box edge this close to a whole pixel is that pixel edge
SHOWN = 12          # names listed in an error before it is cut

Box = tuple[float, float, float, float, str]    # x1, x2, y1, y2 (pixels), class label
Rect = tuple[int, int, int, int, str]           # x0, y0, xe, ye (whole pixels, [x0, xe) x [y0, ye)), class label

_MARK = object()    # the pickle machine's mark: never a value
# opcode -> (name, bytes of its fixed argument); the only ones read. BINUNICODE and SHORT_BINUNICODE carry a
# length, then that many bytes.
_OPS = {0x80: ("PROTO", 1), 0x95: ("FRAME", 8), 0x2E: ("STOP", 0), 0x28: ("MARK", 0),
        0x7D: ("EMPTY_DICT", 0), 0x5D: ("EMPTY_LIST", 0), 0x29: ("EMPTY_TUPLE", 0),
        0x4A: ("BININT", 4), 0x4B: ("BININT1", 1), 0x4D: ("BININT2", 2), 0x47: ("BINFLOAT", 8),
        0x58: ("BINUNICODE", 4), 0x8C: ("SHORT_BINUNICODE", 1),
        0x71: ("BINPUT", 1), 0x72: ("LONG_BINPUT", 4), 0x94: ("MEMOIZE", 0),
        0x68: ("BINGET", 1), 0x6A: ("LONG_BINGET", 4),
        0x74: ("TUPLE", 0), 0x85: ("TUPLE1", 0), 0x86: ("TUPLE2", 0), 0x87: ("TUPLE3", 0),
        0x61: ("APPEND", 0), 0x65: ("APPENDS", 0), 0x73: ("SETITEM", 0), 0x75: ("SETITEMS", 0)}


def _unpickle(data: bytes, url: str) -> object:
    """The value of a binary pickle (protocols 2 to 5) that holds only dicts, lists, tuples, strings, ints and
    floats, built by walking its opcodes. Nothing is imported, called or constructed from a name: every opcode
    outside _OPS (GLOBAL, REDUCE, BUILD, INST, OBJ, NEWOBJ, STACK_GLOBAL, persistent ids, extensions, bytes, the
    text opcodes of protocol 0) raises."""
    stack: list[object] = []
    memo: dict[int, object] = {}
    pos = 0

    def fail(why: str, at: int) -> ValueError:
        return ValueError(f"{url}: not a pickle this snippet reads, at byte {at}: {why}")

    def take(count: int, at: int) -> bytes:
        nonlocal pos
        if pos + count > len(data):
            raise fail(f"the file ends inside an opcode ({len(data)} bytes)", at)
        pos += count
        return data[pos - count:pos]

    def pop(at: int) -> object:
        if not stack or stack[-1] is _MARK:
            raise fail("an opcode takes a value the stack does not hold", at)
        return stack.pop()

    def top(at: int, kind: type | None = None) -> object:
        if not stack or stack[-1] is _MARK or (kind is not None and type(stack[-1]) is not kind):
            raise fail(f"an opcode needs a {kind.__name__ if kind else 'value'} on the stack", at)
        return stack[-1]

    def to_mark(at: int) -> list[object]:
        for i in range(len(stack) - 1, -1, -1):
            if stack[i] is _MARK:
                items = stack[i + 1:]
                del stack[i:]
                return items
        raise fail("an opcode takes the values above a mark, and there is no mark", at)

    def set_items(target: object, items: list[object], at: int) -> None:
        if len(items) % 2:
            raise fail("a dict gets a key without a value", at)
        for key, value in zip(items[::2], items[1::2]):
            if type(key) not in (str, int, float):
                raise fail(f"a dict key is a {type(key).__name__}; str, int and float keys are read", at)
            target[key] = value

    if data[:1] != b"\x80":
        raise fail(f"it does not start with the PROTO opcode of a binary pickle (protocol 2 or later): "
                   f"header={data[:4]!r}", 0)
    while True:
        at = pos
        code = take(1, at)[0]
        if code not in _OPS:
            raise fail(f"opcode 0x{code:02x} ({chr(code)!r}) is not read. This snippet reads pickles of dicts, "
                       f"lists, tuples, strings, ints and floats only ({', '.join(n for n, _ in _OPS.values())}); "
                       "a pickle of anything else (numpy arrays, class instances, bytes, None) needs another snippet",
                       at)
        name, size = _OPS[code]
        arg = take(size, at)
        if name == "PROTO":
            if not 2 <= arg[0] <= 5:
                raise fail(f"pickle protocol {arg[0]}; protocols 2 to 5 are read", at)
        elif name == "FRAME":
            pass                                        # a length hint of protocol 4: the opcodes follow as they are
        elif name == "STOP":
            value = pop(at)
            if stack or pos != len(data):
                raise fail(f"the pickle ends with {len(stack)} more values on its stack and "
                           f"{len(data) - pos} bytes after its STOP", at)
            return value
        elif name == "MARK":
            stack.append(_MARK)
        elif name == "EMPTY_DICT":
            stack.append({})
        elif name == "EMPTY_LIST":
            stack.append([])
        elif name == "EMPTY_TUPLE":
            stack.append(())
        elif name == "BININT":
            stack.append(int.from_bytes(arg, "little", signed=True))
        elif name in ("BININT1", "BININT2"):
            stack.append(int.from_bytes(arg, "little"))
        elif name == "BINFLOAT":
            stack.append(struct.unpack(">d", arg)[0])
        elif name in ("BINUNICODE", "SHORT_BINUNICODE"):
            try:
                stack.append(take(int.from_bytes(arg, "little"), at).decode("utf-8"))
            except UnicodeDecodeError:
                raise fail("a string is not UTF-8", at) from None
        elif name in ("BINPUT", "LONG_BINPUT"):
            memo[int.from_bytes(arg, "little")] = top(at)
        elif name == "MEMOIZE":
            memo[len(memo)] = top(at)
        elif name in ("BINGET", "LONG_BINGET"):
            index = int.from_bytes(arg, "little")
            if index not in memo:
                raise fail(f"memo entry {index} is read before it is written", at)
            stack.append(memo[index])
        elif name == "TUPLE":
            stack.append(tuple(to_mark(at)))
        elif name in ("TUPLE1", "TUPLE2", "TUPLE3"):
            items = [pop(at) for _ in range(int(name[-1]))]
            stack.append(tuple(reversed(items)))
        elif name == "APPEND":
            value = pop(at)
            top(at, list).append(value)
        elif name == "APPENDS":
            items = to_mark(at)
            top(at, list).extend(items)
        elif name == "SETITEM":
            value = pop(at)
            key = pop(at)
            set_items(top(at, dict), [key, value], at)
        else:                                           # SETITEMS
            items = to_mark(at)
            set_items(top(at, dict), items, at)


def _annotations(value: object, url: str) -> dict[str, list[Box]]:
    """The unpickled value as {image file name: [(x1, x2, y1, y2, class label), ...]}, boxes in list order.
    Anything but a dict of lists of (corner dict, label) tuples raises, naming the entry."""
    if type(value) is not dict or not value:
        raise ValueError(f"{url}: the pickle holds {_show(value)}, not a dict of image file name -> list of "
                         "({'x1', 'x2', 'y1', 'y2'}, class label) boxes")
    out: dict[str, list[Box]] = {}
    for key, entries in value.items():
        if type(key) is not str or not key or type(entries) is not list:
            raise ValueError(f"{url}: entry {_show(key)} -> {_show(entries)} is not an image file name with a list "
                             "of boxes")
        boxes = []
        for i, entry in enumerate(entries):
            ok = (type(entry) is tuple and len(entry) == 2 and type(entry[0]) is dict
                  and sorted(entry[0], key=str) == list(CORNERS) and type(entry[1]) is str and bool(entry[1])
                  and all(type(v) in (int, float) and math.isfinite(v) for v in entry[0].values()))
            if not ok:
                raise ValueError(f"{url}: {key!r} box {i + 1} is {_show(entry)}, not ({{'x1': number, 'x2': number, "
                                 "'y1': number, 'y2': number}, class label string)")
            boxes.append((*(float(entry[0][c]) for c in CORNERS), entry[1]))
        out[key] = boxes
    return out


def _show(value: object) -> str:
    """A value for an error message, cut short: what the file holds is untrusted text."""
    text = repr(value)
    return f"a {type(value).__name__} {text[:120]}{'...' if len(text) > 120 else ''}"


def _some(names: list[str]) -> str:
    """The first names of a list for an error message, each cut short: they may be the file's own text."""
    return (", ".join(repr(n)[:120] for n in names[:SHOWN])
            + (f", ... ({len(names)} in all)" if len(names) > SHOWN else ""))


def _bytes(io: IO, url: str, limit: int = -1) -> bytes:
    """The file's first `limit` bytes, or all of it."""
    try:
        with io.open(url) as f:
            return f.read(limit)
    except NeedsFetch:          # a deflated member: stage it whole
        with io.fetch(url).open("rb") as f:
            return f.read(limit)


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _jpeg_header(data: bytes, url: str) -> tuple[tuple[int, int], int | None] | None:
    """((Y, X), Exif orientation or None) from the segments before the scan; nothing is decoded. None when `data`
    ends before the start-of-frame segment (a longer piece of the file is needed)."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file: header={data[:4]!r}")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if pos + 2 + length > len(data):
            return None
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and length >= 8:
            ny, nx = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if not ny or not nx:
                raise ValueError(f"{url}: its JPEG frame header gives a {nx}x{ny} image")
            return (ny, nx), orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    if pos + 4 > len(data):
        return None
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _image_header(io: IO, url: str) -> tuple[tuple[int, int], int | None]:
    """A JPEG's (Y, X) and Exif orientation: from the file's first HEAD bytes, and from all of it only when they
    do not reach the start of frame."""
    for limit in (HEAD, -1):
        found = _jpeg_header(_bytes(io, url, limit), url)
        if found is not None:
            return found
    raise ValueError(f"{url}: the file ends before a JPEG start-of-frame segment")


def _span(lo: float, hi: float) -> tuple[int, int]:
    """The whole pixels [a, b) that the stretch lo..hi touches: an edge within SNAP of a pixel edge is that edge,
    any other is moved outwards."""
    return (round(lo) if abs(lo - round(lo)) <= SNAP else math.floor(lo),
            round(hi) if abs(hi - round(hi)) <= SNAP else math.ceil(hi))


def _rects(boxes: dict[str, list[Box]], shape: tuple[int, int], clip: bool, url: str) -> dict[str, list[Rect]]:
    """Every box as the whole pixels [x0, xe) x [y0, ye) of a (Y, X) image it touches. A box that is empty raises,
    as does one with no pixel inside the image; one that reaches past the image's edge raises unless `clip` cuts
    it there."""
    ny, nx = shape
    out: dict[str, list[Rect]] = {}
    past = []
    for name, entries in boxes.items():
        if len(entries) > 65535:
            raise ValueError(f"{url}: {name!r} has {len(entries)} boxes, more than uint16 ids")
        out[name] = []
        for i, (x1, x2, y1, y2, label) in enumerate(entries):
            where = f"{name!r} box {i + 1} (x {x1}..{x2}, y {y1}..{y2})"
            (x0, xe), (y0, ye) = _span(x1, x2), _span(y1, y2)
            if not (x1 < x2 and y1 < y2):
                raise ValueError(f"{url}: {where} is empty: x1 < x2 and y1 < y2 are expected")
            if x0 < 0 or y0 < 0 or xe > nx or ye > ny:
                past.append(where)
                x0, y0, xe, ye = max(x0, 0), max(y0, 0), min(xe, nx), min(ye, ny)
                if x0 >= xe or y0 >= ye:
                    raise ValueError(f"{url}: {where} has no pixel inside the {nx}x{ny} image")
            out[name].append((x0, y0, xe, ye, label))
    if past and not clip:
        raise ValueError(f"{url}: {len(past)} boxes reach outside the {nx}x{ny} image (the first tile's size): "
                         f"{'; '.join(past[:SHOWN])}{' ...' if len(past) > SHOWN else ''}. When they are boxes "
                         "drawn past the edge of their tile, set params.clip: true to cut them at the edge")
    return out


def _paint(shape: tuple[int, int], rects: list[Rect], mode: str, classes: list[str],
           only: list[str] | None) -> np.ndarray:
    """Boxes filled largest first, so the smaller of two overlapping boxes is on top (list order breaks ties).
    instance: the box's 1-based position in its image's list (counting the boxes `only` leaves out, so ids agree
    between arrays); semantic: 1-based position of its label in `classes`. 0 is background."""
    todo = sorted((-(xe - x0) * (ye - y0), i, x0, y0, xe, ye, label)
                  for i, (x0, y0, xe, ye, label) in enumerate(rects) if only is None or label in only)
    out = np.zeros(shape, np.uint16)
    for _, i, x0, y0, xe, ye, label in todo:
        out[y0:ye, x0:xe] = i + 1 if mode == "instance" else classes.index(label) + 1
    return out


class _Planes:
    """One tile per z plane, axes zyx: the tile's boxes painted on the grid its JPEG header gives."""

    def __init__(self, io: IO, pickle_url: str, tiles: list[str], boxes: dict[str, list[Box]], mode: str,
                 classes: list[str], only: list[str] | None, clip: bool):
        self._io, self._tiles, self._mode, self._classes, self._only = io, tiles, mode, classes, only
        self._file_shape = _image_header(io, tiles[0])[0]
        self._rects = _rects(boxes, self._file_shape, clip, pickle_url)    # every tile must have this shape
        self.axes = "zyx"
        self.shape = (len(tiles),) + self._file_shape
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a plane is painted whole; it costs its tile's JPEG header
        self.voxel_size_nm = None       # neither the pickle nor a JPEG header states a pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._tiles))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._tiles))[z])[inner]     # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        tile = self._tiles[k]
        shape, orientation = _image_header(self._io, tile)
        if shape != self._file_shape:
            raise ValueError(f"{tile} is {shape}, not the first tile's {self._file_shape}; all tiles of one array "
                             "must agree")
        rects = self._rects.get(_file_name(tile), [])
        if rects and orientation not in (None, 1):
            raise ValueError(f"{tile} has Exif orientation {orientation}, so its stored pixels are turned against "
                             "the picture the boxes were drawn on; this snippet cannot tell which of the two the "
                             "box coordinates mean")
        return _paint(shape, rects, self._mode, self._classes, self._only)


def _file_name(url: str) -> str:
    return url.rpartition("::")[2].rpartition("/")[2]


def _names(value: object) -> bool:
    return (isinstance(value, list) and bool(value) and len(set(value)) == len(value)
            and all(isinstance(v, str) and v for v in value))


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, only, images, clip = (params.get(k) for k in ("boxes", "classes", "only", "images", "clip"))
    if len(src.urls) != 1 or "::" not in src.urls[0] or any(ch in src.urls[0].rpartition("::")[2] for ch in "*?["):
        raise ValueError("the one url is the pickle, a member of the zip that also holds the JPEG tiles: "
                         f"'<zip url>::<member>.pkl' (no glob), got {list(src.urls)}")
    url = src.urls[0]
    zip_url = url.rpartition("::")[0]
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}")
    if clip is not None and not isinstance(clip, bool):
        raise ValueError(f"params.clip must be true or false, got {clip!r}")
    if not isinstance(images, str) or not any(ch in images for ch in "*?["):
        folders: dict[str, int] = {}
        for member in io.list(zip_url):
            if member.lower().endswith((".jpg", ".jpeg")):
                folders[member.rpartition("/")[0]] = folders.get(member.rpartition("/")[0], 0) + 1
        raise ValueError(f"params.images must be a glob over the zip's member names that stands for the JPEG tiles "
                         f"the pickle's keys name, such as '<folder>/*.jpg', got {images!r}. Folders of the zip "
                         f"with JPEG members: {_some([f'{f}/ ({n})' for f, n in sorted(folders.items())])}")
    boxes = _annotations(_unpickle(_bytes(io, url), url), url)
    found: dict[str, int] = {}
    for entries in boxes.values():
        for box in entries:
            found[box[4]] = found.get(box[4], 0) + 1
    offered = (", ".join(f"{label!r:.120} ({n} boxes)" for label, n in sorted(found.items())[:SHOWN])
               + (f", ... ({len(found)} in all)" if len(found) > SHOWN else "")) or "none (no box at all)"
    if not _names(classes) or not set(found) <= set(classes):
        raise ValueError(f"params.classes must list every class label of the pickle's boxes, in semantic id order "
                         f"(id = position from 1), got {classes!r}. The pickle's class labels: {offered}")
    if only is not None and (not _names(only) or not set(only) <= set(classes)):
        raise ValueError(f"params.only must be a list of distinct labels out of params.classes {classes}, got "
                         f"{only!r}. The pickle's class labels: {offered}")
    tiles = io.expand(f"{zip_url}::{images}")           # sorted by member name; raises when nothing matches
    by_name: dict[str, str] = {}
    for tile in tiles:
        if by_name.setdefault(_file_name(tile), tile) != tile:
            raise ValueError(f"params.images {images!r} matches two members named {_file_name(tile)!r} "
                             f"({by_name[_file_name(tile)]} and {tile}); a pickle key is a file name, so the glob "
                             "must stand for one folder")
    if missing := sorted(set(boxes) - set(by_name)):
        raise ValueError(f"{url}: {len(missing)} of its {len(boxes)} keys name no file among the {len(tiles)} "
                         f"members params.images {images!r} matches: {_some(missing)}. The members are named "
                         f"{_some(sorted(by_name))}")
    return _Planes(io, url, tiles, boxes, mode, classes, only, bool(clip))
