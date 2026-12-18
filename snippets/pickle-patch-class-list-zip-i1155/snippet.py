"""One class per image patch, kept as a list in a Python pickle, as a label on the grid of the patches; pickle and
patches are members of one zip.

The one url is the pickle, `<zip url>::<member>.pickle`: a list of dicts, one per patch, each with the patch's
file under `image` (a path relative to the pickle's own folder) and its class under `label`, e.g.
`{'slide': 'slide_01', 'index': 0, 'image': 'glomeruli-patches/slide_01/slide_01-0-5005_15905_5517_16417.png',
'label': 'Moderate'}` in glomeruli/expert1.pickle of Zenodo 17456927. `params.images` is the glob over the same
zip's members that the paired raw is bound with; every match is one z plane, sorted by member name, and plane k is
filled with the id of the class the pickle gives that member. `params.classes` lists the file's class values in id
order (id = position from 1): the file gives names, the binding gives them numbers.

The pickle is never unpickled. `_unpickle` walks its opcodes and builds dicts, lists, tuples, strings, ints,
floats, None and bools only; any opcode that could name or call something raises. `open_array` reads the zip's
directory, the pickle and the header of the first patch (a PNG's IHDR, for height and width); `read` touches no
file and decodes no pixel.
"""
import struct
from fnmatch import fnmatchcase

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "pickle-patch-class-list-zip-i1155"
IMAGE, LABEL = "image", "label"     # the keys of an entry this snippet reads; any other key is passed over
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature and IHDR chunk
SHOWN = 12              # names listed in an error before it is cut
MAX_CLASSES = 65535     # ids are uint8, or uint16 from 256 classes

_MARK = object()    # the pickle machine's mark: never a value
# opcode -> (name, bytes of its fixed argument); the only ones read. BINUNICODE and SHORT_BINUNICODE carry a
# length, then that many bytes.
_OPS = {0x80: ("PROTO", 1), 0x95: ("FRAME", 8), 0x2E: ("STOP", 0), 0x28: ("MARK", 0),
        0x7D: ("EMPTY_DICT", 0), 0x5D: ("EMPTY_LIST", 0), 0x29: ("EMPTY_TUPLE", 0),
        0x4E: ("NONE", 0), 0x88: ("NEWTRUE", 0), 0x89: ("NEWFALSE", 0),
        0x4A: ("BININT", 4), 0x4B: ("BININT1", 1), 0x4D: ("BININT2", 2), 0x47: ("BINFLOAT", 8),
        0x58: ("BINUNICODE", 4), 0x8C: ("SHORT_BINUNICODE", 1),
        0x71: ("BINPUT", 1), 0x72: ("LONG_BINPUT", 4), 0x94: ("MEMOIZE", 0),
        0x68: ("BINGET", 1), 0x6A: ("LONG_BINGET", 4),
        0x74: ("TUPLE", 0), 0x85: ("TUPLE1", 0), 0x86: ("TUPLE2", 0), 0x87: ("TUPLE3", 0),
        0x61: ("APPEND", 0), 0x65: ("APPENDS", 0), 0x73: ("SETITEM", 0), 0x75: ("SETITEMS", 0)}
_CONSTANTS = {"NONE": None, "NEWTRUE": True, "NEWFALSE": False}


def _unpickle(data: bytes, url: str) -> object:
    """The value of a binary pickle (protocols 2 to 5) that holds only dicts, lists, tuples, strings, ints, floats,
    None and bools, built by walking its opcodes. Nothing is imported, called or constructed from a name: every
    opcode outside _OPS (GLOBAL, REDUCE, BUILD, INST, OBJ, NEWOBJ, STACK_GLOBAL, persistent ids, extensions,
    bytes, long ints, the text opcodes of protocol 0) raises."""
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

    def set_items(target: dict, items: list[object], at: int) -> None:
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
                       f"lists, tuples, strings, ints, floats, None and bools only "
                       f"({', '.join(n for n, _ in _OPS.values())}); a pickle of anything else (numpy arrays, a "
                       "pandas table, class instances, bytes) needs another snippet", at)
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
        elif name in _CONSTANTS:
            stack.append(_CONSTANTS[name])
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


def _show(value: object) -> str:
    """A value for an error message, cut short: what the file holds is untrusted text."""
    text = repr(value)
    return f"a {type(value).__name__} {text[:160]}{'...' if len(text) > 160 else ''}"


def _some(items: list[object]) -> str:
    """The first items of a list for an error message, each cut short: they may be the file's own text."""
    return (", ".join(repr(item)[:160] for item in items[:SHOWN])
            + (f", ... ({len(items)} in all)" if len(items) > SHOWN else ""))


def _is_class(value: object) -> bool:
    """A class value: a string or a whole number (never a bool, which Python counts as 1 or 0)."""
    return type(value) in (str, int)


def _entries(value: object, url: str) -> list[tuple[str, str | int]]:
    """The unpickled value as [(image path, class value), ...] in the file's order. Anything but a list of dicts
    that each hold a path under 'image' and a string or whole number under 'label' raises, naming the entry."""
    if type(value) is not list or not value:
        raise ValueError(f"{url}: the pickle holds {_show(value)}, not a list of dicts, one per image patch, each "
                         f"with the patch's file under {IMAGE!r} and its class under {LABEL!r}")
    out: list[tuple[str, str | int]] = []
    for i, entry in enumerate(value):
        if (type(entry) is not dict or type(entry.get(IMAGE)) is not str or not entry[IMAGE]
                or not _is_class(entry.get(LABEL))):
            keys = f" (its keys: {_some(list(entry))})" if type(entry) is dict else ""
            raise ValueError(f"{url}: entry {i} of {len(value)} is {_show(entry)}{keys}, not a dict with the patch's "
                             f"file as a string under {IMAGE!r} and its class as a string or a whole number under "
                             f"{LABEL!r}")
        out.append((entry[IMAGE], entry[LABEL]))
    return out


def _holds(entries: list[tuple[str, str | int]]) -> tuple[dict[str | int, int], str]:
    """The class values of the entries with the patches each has, in order of first appearance, and the same as
    an error names them."""
    found: dict[str | int, int] = {}
    for _, label in entries:
        found[label] = found.get(label, 0) + 1
    rows = [f"{repr(label)[:160]} (x{n})" for label, n in found.items()]
    more = f", ... ({len(rows)} in all)" if len(rows) > SHOWN else ""
    return found, f"{len(found)} distinct values, each with the patches that have it: {', '.join(rows[:SHOWN])}{more}"


def _folders(names: list[str]) -> str:
    """The folders of a list of member names with the files in each, as an error names them."""
    counts: dict[str, int] = {}
    for name in names:
        folder = name.rpartition("/")[0]
        counts[folder] = counts.get(folder, 0) + 1
    rows = [f"{repr(folder + '/')[:160]} ({n})" for folder, n in sorted(counts.items())]
    return ", ".join(rows[:SHOWN]) + (f", ... ({len(rows)} in all)" if len(rows) > SHOWN else "")


def _bytes(io: IO, url: str, limit: int = -1) -> bytes:
    """The file's first `limit` bytes, or all of it."""
    try:
        with io.open(url) as f:
            return f.read(limit)
    except NeedsFetch:          # a deflated member: stage it whole
        with io.fetch(url).open("rb") as f:
            return f.read(limit)


def _png_size(io: IO, url: str) -> tuple[int, int]:
    """(height, width) from a PNG's IHDR chunk; no pixel is decoded."""
    head = _bytes(io, url, HEAD)
    if head[:8] != PNG or len(head) < 24 or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file (starts {head[:16]!r}). {NAME} takes the patches' height and width "
                         "from the first patch's PNG header; patches in another format need another snippet")
    width, height = struct.unpack(">II", head[16:24])
    if not width or not height:
        raise ValueError(f"{url}: its PNG header gives a {width}x{height} image")
    return height, width


class _ClassPlanes:
    """The label: zyx, one plane per patch, every pixel of plane k the class id of patch k."""

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self._ids = ids                         # one unsigned integer per patch, in z order
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(ids.size), height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None     # neither the pickle nor a PNG header states one
        self.access: str = "chunk"              # a box costs nothing: the ids are held, no file is read

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picked = self._ids[region.get("z", slice(None))]        # IndexError for a plane that is not there
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self.shape[1:]):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                                   # IndexError, as numpy raises it
        if picked.ndim == 0:
            return np.full(sides, picked, dtype=self.dtype)
        column = picked.reshape((picked.size,) + (1,) * len(sides))
        return np.array(np.broadcast_to(column, (picked.size, *sides)), order="C")


def _class_ids(classes: object, entries: list[tuple[str, str | int]], url: str) -> dict[str | int, int]:
    """params.classes as {class value: id}, id = position from 1. Refused unless it is a list of distinct strings
    and whole numbers that names every class value of the file; the error lists what the file holds."""
    found, holds = _holds(entries)
    ok = (isinstance(classes, list) and bool(classes) and all(_is_class(c) for c in classes)
          and len({(type(c), c) for c in classes}) == len(classes))
    if not ok:
        raise ValueError(f"params.classes is needed: the class values that the entries of {url} hold under "
                         f"{LABEL!r}, each once, in semantic id order (id = position from 1; 0 stays 'no class'), "
                         f"got {classes!r}. The pickle holds {holds}. Name every one of them, as the file spells "
                         "it, in the order of the record's class list, and say in the binding's reasons which "
                         "value got which id")
    ids = {(type(c), c): i + 1 for i, c in enumerate(classes)}
    if unnamed := [label for label in found if (type(label), label) not in ids]:
        raise ValueError(f"params.classes {classes!r} does not name every class value of {url}: not named: "
                         f"{_some(unnamed)}. The pickle holds {holds}. A value is named "
                         "as the file spells it (a string is not the number it looks like), each once, in semantic "
                         "id order (id = position from 1)")
    if len(classes) > MAX_CLASSES:
        raise ValueError(f"params.classes names {len(classes)} classes, more than uint16 ids ({MAX_CLASSES})")
    return {label: ids[(type(label), label)] for label in found}


def open_array(src: Source, io: IO) -> Array:
    images, classes = src.params.get("images"), src.params.get("classes")
    if len(src.urls) != 1 or "::" not in src.urls[0] or any(ch in src.urls[0].rpartition("::")[2] for ch in "*?["):
        raise ValueError(f"{NAME} reads one file, the pickle, a member of the zip that also holds the patches: "
                         f"'<zip url>::<member>.pickle' (no glob), got {list(src.urls)}")
    url = src.urls[0]
    zip_url, _, member = url.rpartition("::")
    folder = member.rpartition("/")[0]
    entries = _entries(_unpickle(_bytes(io, url), url), url)

    # an entry's image is a path from the pickle's own folder: the member it names
    named: dict[str, str | int] = {}
    twice: list[str] = []
    for image, label in entries:
        name = f"{folder}/{image}" if folder else image
        if name in named:
            twice.append(name)
        named[name] = label
    if twice:
        raise ValueError(f"{url}: {len(twice)} of its {len(entries)} entries name an image another entry has "
                         f"named, so the patch has no one class: {_some(twice)}")
    members = sorted(n for n in io.list(zip_url) if not n.endswith("/"))
    if not isinstance(images, str) or not images:
        raise ValueError(f"params.images is needed: the glob over the member names of {zip_url} that the paired raw "
                         f"is bound with (every match one z plane, sorted by name), such as '<folder>/*.png', got "
                         f"{images!r}. The {len(named)} entries of the pickle name images in these folders of the "
                         f"zip (the pickle's folder {folder + '/' if folder else '(the top of the zip)'} before "
                         f"each 'image' path): {_folders(sorted(named))}")
    planes = [n for n in members if fnmatchcase(n, images)]     # sorted by name, as io.expand gives them
    if not planes:
        raise ValueError(f"params.images {images!r} matches no member of {zip_url}. The {len(named)} entries of "
                         f"the pickle name images in these folders of the zip: {_folders(sorted(named))}")
    matched = set(planes)
    no_member = sorted(set(named) - matched)
    no_entry = sorted(matched - set(named))
    if no_member or no_entry:
        raise ValueError(f"{url} and params.images {images!r} do not name the same patches: the pickle has "
                         f"{len(named)} entries and the glob matches {len(planes)} members; {len(no_member)} entries "
                         f"name no matched member{': ' + _some(no_member) if no_member else ''}; {len(no_entry)} "
                         f"matched members have no entry{': ' + _some(no_entry) if no_entry else ''}. An entry's "
                         f"member is the pickle's folder ({folder + '/' if folder else 'the top of the zip'}) and "
                         f"its {IMAGE!r} path. Every plane needs one class and every class one plane, so the glob "
                         "must stand for exactly the images the pickle names")

    ids = _class_ids(classes, entries, url)
    # by the classes named, not the ones this file has: arrays bound with one class list have one dtype
    dtype = np.uint8 if len(classes) <= np.iinfo(np.uint8).max else np.uint16
    height, width = _png_size(io, f"{zip_url}::{planes[0]}")
    return _ClassPlanes(np.array([ids[named[n]] for n in planes], dtype), height, width)
