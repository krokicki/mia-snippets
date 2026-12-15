"""The instance id map of one Cellpose `_seg.npy` file (a zip member or a plain url), as a `yx` or `zyx` label
array.

A `_seg.npy` is what `np.save` writes for a Python dict: a `.npy` file of dtype object and shape (), whose body
is a pickle of the dict (`masks`, `outlines`, `flows`, `ismanual`, `filename`, ...). `masks` is the id map: 0 is
background, n is the n-th cell.

The pickle is never unpickled. `_walk` reads its opcodes from the file and keeps what they say as inert values:
a name the pickle would import is a `_Named`, a call it would make is a `_Made`, and the bytes of an array stay
in the file as an offset and a length (`_Bytes`). Nothing is imported, called or constructed. The entry asked
for (`params.key`, `masks` unless set) must then be what numpy pickles a plain array as: its dtype, shape and
order are read from that description, and its values from the file's bytes at the offset the walk found.

`open_array` walks the pickle (a deflated zip member is staged whole with `io.fetch` first: it cannot be read
in part); `read` reads the rows of the region it is asked for.
"""
import struct
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of .npy header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
PIECE = 1 << 16             # bytes read at once while walking the opcodes
MAX_TEXT = 1 << 12          # bytes of the longest string kept; a longer one is passed over
MAX_LONG = 64               # bytes of the longest integer read
SHOWN = 30                  # entries listed in an error before it is cut
RECONSTRUCT = {("numpy.core.multiarray", "_reconstruct"), ("numpy._core.multiarray", "_reconstruct")}
SCALAR = {("numpy.core.multiarray", "scalar"), ("numpy._core.multiarray", "scalar")}

# opcode -> (name, bytes of its fixed argument): the opcodes of a binary pickle (protocols 2 to 5) that are read.
# A string or bytes opcode's argument is the length of what follows it.
_OPS = {0x80: ("PROTO", 1), 0x95: ("FRAME", 8), 0x2E: ("STOP", 0), 0x28: ("MARK", 0), 0x30: ("POP", 0),
        0x4E: ("NONE", 0), 0x88: ("NEWTRUE", 0), 0x89: ("NEWFALSE", 0),
        0x4A: ("BININT", 4), 0x4B: ("BININT1", 1), 0x4D: ("BININT2", 2), 0x8A: ("LONG1", 1), 0x47: ("BINFLOAT", 8),
        0x58: ("BINUNICODE", 4), 0x8C: ("SHORT_BINUNICODE", 1), 0x8D: ("BINUNICODE8", 8),
        0x42: ("BINBYTES", 4), 0x43: ("SHORT_BINBYTES", 1), 0x8E: ("BINBYTES8", 8),
        0x7D: ("EMPTY_DICT", 0), 0x5D: ("EMPTY_LIST", 0), 0x29: ("EMPTY_TUPLE", 0),
        0x74: ("TUPLE", 0), 0x85: ("TUPLE1", 0), 0x86: ("TUPLE2", 0), 0x87: ("TUPLE3", 0),
        0x61: ("APPEND", 0), 0x65: ("APPENDS", 0), 0x73: ("SETITEM", 0), 0x75: ("SETITEMS", 0),
        0x71: ("BINPUT", 1), 0x72: ("LONG_BINPUT", 4), 0x94: ("MEMOIZE", 0),
        0x68: ("BINGET", 1), 0x6A: ("LONG_BINGET", 4),
        0x63: ("GLOBAL", 0), 0x93: ("STACK_GLOBAL", 0), 0x52: ("REDUCE", 0), 0x62: ("BUILD", 0),
        0x81: ("NEWOBJ", 0), 0x92: ("NEWOBJ_EX", 0)}
_MARK = object()            # the pickle machine's mark: never a value


class _Bytes:
    """A bytes value of the pickle, left in the file: where it starts and how long it is."""

    def __init__(self, offset: int, length: int):
        self.offset, self.length = offset, length


class _Text:
    """A string of the pickle longer than MAX_TEXT, passed over."""

    def __init__(self, length: int):
        self.length = length


class _Named:
    """A name the pickle would import (GLOBAL, STACK_GLOBAL). It stays a pair of strings."""

    def __init__(self, module: str, name: str):
        self.module, self.name = module, name

    @property
    def pair(self) -> tuple[str, str]:
        return self.module, self.name


class _Made:
    """An object the pickle would make by a call (REDUCE, NEWOBJ) and fill by BUILD: what would be called, with
    what, and the state. Nothing is called."""

    def __init__(self, made: object, args: tuple):
        self.made, self.args, self.state = made, args, None


class _Stream:
    """One file's bytes read forwards a piece at a time; `skip` passes over bytes without reading them."""

    def __init__(self, fh: BinaryIO, url: str):
        self._fh, self.url = fh, url
        self.size = fh.seek(0, 2)
        self.pos = 0
        self._start, self._held = 0, b""

    def fail(self, why: str, at: int | None = None) -> ValueError:
        return ValueError(f"{self.url}: not a pickle this snippet reads, at byte {self.pos if at is None else at}: "
                          f"{why}")

    def take(self, count: int, at: int | None = None) -> bytes:
        lo = self.pos - self._start
        if lo < 0 or lo + count > len(self._held):
            if self.pos + count > self.size:
                raise self.fail(f"the file ends inside a value ({self.size} bytes)", at)
            self._fh.seek(self.pos)
            self._start, self._held, lo = self.pos, self._fh.read(max(count, PIECE)), 0
            if len(self._held) < count:
                raise self.fail(f"the file ends inside a value ({self.size} bytes)", at)
        self.pos += count
        return self._held[lo:lo + count]

    def skip(self, count: int, at: int | None = None) -> None:
        if self.pos + count > self.size:
            raise self.fail(f"a value of {count} bytes starts here and the file ends before it does "
                            f"({self.size} bytes)", at)
        self.pos += count

    def line(self, at: int) -> str:
        """A line of text ended by a newline (the two arguments of GLOBAL)."""
        text = b""
        while (ch := self.take(1, at)) != b"\n":
            text += ch
            if len(text) > 256:
                raise self.fail("a name of more than 256 bytes", at)
        try:
            return text.decode("utf-8")
        except UnicodeDecodeError:
            raise self.fail("a name is not UTF-8", at) from None


def _walk(s: _Stream) -> object:
    """The value of the binary pickle that starts at `s.pos` and ends the file, as inert values: None, bools,
    ints, floats, strings, lists, tuples and dicts as themselves; bytes as `_Bytes` (not read); what the pickle
    would import as `_Named` and what it would call as `_Made`. An opcode outside _OPS raises."""
    stack: list[object] = []
    memo: dict[int, object] = {}

    def pop(at: int) -> object:
        if not stack or stack[-1] is _MARK:
            raise s.fail("an opcode takes a value the stack does not hold", at)
        return stack.pop()

    def top(at: int) -> object:
        if not stack or stack[-1] is _MARK:
            raise s.fail("an opcode needs a value on the stack", at)
        return stack[-1]

    def to_mark(at: int) -> list[object]:
        for i in range(len(stack) - 1, -1, -1):
            if stack[i] is _MARK:
                items = stack[i + 1:]
                del stack[i:]
                return items
        raise s.fail("an opcode takes the values above a mark, and there is no mark", at)

    def extend(target: object, items: list[object], at: int) -> None:
        if type(target) is list:
            target.extend(items)
        elif not isinstance(target, _Made):         # an object of a class would take them; nothing is kept of it
            raise s.fail("items are appended to something that is not a list", at)

    def update(target: object, items: list[object], at: int) -> None:
        if len(items) % 2:
            raise s.fail("a dict gets a key without a value", at)
        if type(target) is dict:
            try:
                target.update(zip(items[::2], items[1::2]))
            except TypeError:
                raise s.fail("a dict key is a list or a dict", at) from None
        elif not isinstance(target, _Made):
            raise s.fail("items are set on something that is not a dict", at)

    if s.take(1) != b"\x80":
        raise s.fail("it does not start with the PROTO opcode of a binary pickle (protocol 2 or later)", s.pos - 1)
    s.pos -= 1
    while True:
        at = s.pos
        code = s.take(1)[0]
        if code not in _OPS:
            raise s.fail(f"opcode 0x{code:02x} ({chr(code)!r}) is not read; the opcodes read are those numpy and "
                         f"Python 3 write for dicts, lists, tuples, strings, numbers and arrays "
                         f"({', '.join(n for n, _ in _OPS.values())})", at)
        name, size = _OPS[code]
        arg = s.take(size, at)
        if name == "PROTO":
            if not 2 <= arg[0] <= 5:
                raise s.fail(f"pickle protocol {arg[0]}; protocols 2 to 5 are read", at)
        elif name == "FRAME":
            pass                                    # a length hint of protocol 4: the opcodes follow as they are
        elif name == "STOP":
            value = pop(at)
            if stack or s.pos != s.size:
                raise s.fail(f"the pickle ends with {len(stack)} more values on its stack and "
                             f"{s.size - s.pos} bytes after its STOP", at)
            return value
        elif name == "MARK":
            stack.append(_MARK)
        elif name == "POP":
            pop(at)
        elif name == "NONE":
            stack.append(None)
        elif name in ("NEWTRUE", "NEWFALSE"):
            stack.append(name == "NEWTRUE")
        elif name == "BININT":
            stack.append(int.from_bytes(arg, "little", signed=True))
        elif name in ("BININT1", "BININT2"):
            stack.append(int.from_bytes(arg, "little"))
        elif name == "LONG1":
            if arg[0] > MAX_LONG:
                raise s.fail(f"an integer of {arg[0]} bytes", at)
            stack.append(int.from_bytes(s.take(arg[0], at), "little", signed=True))
        elif name == "BINFLOAT":
            stack.append(struct.unpack(">d", arg)[0])
        elif name in ("BINUNICODE", "SHORT_BINUNICODE", "BINUNICODE8"):
            length = int.from_bytes(arg, "little")
            if length > MAX_TEXT:
                s.skip(length, at)
                stack.append(_Text(length))
            else:
                try:
                    stack.append(s.take(length, at).decode("utf-8", "surrogatepass"))
                except UnicodeDecodeError:
                    raise s.fail("a string is not UTF-8", at) from None
        elif name in ("BINBYTES", "SHORT_BINBYTES", "BINBYTES8"):
            length = int.from_bytes(arg, "little")
            stack.append(_Bytes(s.pos, length))
            s.skip(length, at)
        elif name == "EMPTY_DICT":
            stack.append({})
        elif name == "EMPTY_LIST":
            stack.append([])
        elif name == "EMPTY_TUPLE":
            stack.append(())
        elif name == "TUPLE":
            stack.append(tuple(to_mark(at)))
        elif name in ("TUPLE1", "TUPLE2", "TUPLE3"):
            items = [pop(at) for _ in range(int(name[-1]))]
            stack.append(tuple(reversed(items)))
        elif name == "APPEND":
            value = pop(at)
            extend(top(at), [value], at)
        elif name == "APPENDS":
            items = to_mark(at)
            extend(top(at), items, at)
        elif name == "SETITEM":
            value = pop(at)
            key = pop(at)
            update(top(at), [key, value], at)
        elif name == "SETITEMS":
            items = to_mark(at)
            update(top(at), items, at)
        elif name in ("BINPUT", "LONG_BINPUT"):
            memo[int.from_bytes(arg, "little")] = top(at)
        elif name == "MEMOIZE":
            memo[len(memo)] = top(at)
        elif name in ("BINGET", "LONG_BINGET"):
            index = int.from_bytes(arg, "little")
            if index not in memo:
                raise s.fail(f"memo entry {index} is read before it is written", at)
            stack.append(memo[index])
        elif name == "GLOBAL":
            module = s.line(at)
            stack.append(_Named(module, s.line(at)))
        elif name == "STACK_GLOBAL":
            attribute = pop(at)
            module = pop(at)
            if type(module) is not str or type(attribute) is not str:
                raise s.fail("a name to import is not a pair of strings", at)
            stack.append(_Named(module, attribute))
        elif name in ("REDUCE", "NEWOBJ", "NEWOBJ_EX"):
            if name == "NEWOBJ_EX":
                pop(at)                             # keyword arguments: nothing is kept of them
            args = pop(at)
            if type(args) is not tuple:
                raise s.fail("the arguments of a call are not a tuple", at)
            stack.append(_Made(pop(at), args))
        else:                                       # BUILD
            state = pop(at)
            target = top(at)
            if not isinstance(target, _Made):
                raise s.fail("a state is set on something the pickle did not make by a call", at)
            target.state = state


class _Stored:
    """An array as numpy pickles one: `descr` is its dtype as the pickle spells it ('<u4'), `dtype` that dtype when
    it is a plain bool, integer or float one (else None), `data` what the pickle holds for its values (`_Bytes`
    for every dtype but object, a list for object)."""

    def __init__(self, descr: str, dtype: np.dtype | None, shape: tuple[int, ...], fortran: bool, data: object):
        self.descr, self.dtype, self.shape, self.fortran, self.data = descr, dtype, shape, fortran, data


def _dtype(value: object) -> tuple[str, np.dtype | None] | None:
    """(spelling, dtype or None) of a pickled `numpy.dtype`: `numpy.dtype(<code>, False, True)` with the state
    (3, byte order, subarray, names, fields, element size, alignment, flags[, metadata]). None: not one."""
    if not (isinstance(value, _Made) and isinstance(value.made, _Named) and value.made.pair == ("numpy", "dtype")
            and value.args and type(value.args[0]) is str and type(value.state) is tuple and len(value.state) >= 8
            and type(value.state[1]) is str):
        return None
    code, order = value.args[0], value.state[1]
    descr = f"{order}{code}"[:20]
    plain = all(v is None for v in value.state[2:5]) and order in ("<", ">", "|")
    if not (plain and len(code) == 2 and code[0] in "biuf" and code[1] in "1248"):
        return descr, None
    try:
        return descr, np.dtype(order + code)
    except TypeError:
        return descr, None


def _array(value: object) -> _Stored | None:
    """`value` as an array, when it is what `numpy.ndarray.__reduce__` gives for a plain ndarray:
    `_reconstruct(numpy.ndarray, (0,), b'b')` with the state (1, shape, dtype, fortran order, values). None: not
    one (a subclass, another object, another state)."""
    if not (isinstance(value, _Made) and isinstance(value.made, _Named) and value.made.pair in RECONSTRUCT
            and value.args and isinstance(value.args[0], _Named) and value.args[0].pair == ("numpy", "ndarray")
            and type(value.state) is tuple and len(value.state) == 5):
        return None
    version, shape, dtype, fortran, data = value.state
    spelled = _dtype(dtype)
    if not (version == 1 and type(shape) is tuple and all(type(n) is int and n >= 0 for n in shape)
            and type(fortran) is bool and spelled is not None):
        return None
    return _Stored(spelled[0], spelled[1], shape, fortran, data)


def _what(value: object) -> str:
    """What a dict entry holds, for an error message. Short: a file's own text is untrusted."""
    stored = _array(value)
    if stored is not None:
        return f"{stored.dtype.name if stored.dtype is not None else 'dtype ' + stored.descr} {stored.shape}"
    if isinstance(value, _Made):
        if isinstance(value.made, _Named) and value.made.pair in SCALAR:
            return "a numpy scalar"
        if isinstance(value.made, _Named):
            return f"a {value.made.module[:40]}.{value.made.name[:40]} object"
        return "an object"
    if isinstance(value, (list, tuple, dict)):
        return f"{type(value).__name__} of {len(value)}"
    if isinstance(value, (str, _Text)):
        return "str"
    if isinstance(value, _Bytes):
        return "bytes"
    if isinstance(value, _Named):
        return f"the name {value.module[:40]}.{value.name[:40]}"
    return repr(value)[:40]                         # None, a bool, an int, a float


def _fits(stored: _Stored | None) -> bool:
    """Whether an entry can be a label array: a 2-D or 3-D bool or integer array with values."""
    return (stored is not None and stored.dtype is not None and stored.dtype.kind in "biu"
            and len(stored.shape) in (2, 3) and 0 not in stored.shape)


def _offers(entries: dict) -> str:
    """The dict's entries for an error: every key with what it holds, and the keys that can be read."""
    shown = [f"{str(k)[:60]!r} ({_what(v)})" for k, v in list(entries.items())[:SHOWN]]
    more = f", ... ({len(entries)} in all)" if len(entries) > SHOWN else ""
    fit = [f"{k[:60]!r}" for k, v in entries.items() if type(k) is str and _fits(_array(v))]
    return (f"the file's dict holds {', '.join(shown) or 'nothing'}{more}; the entries that can be read as labels "
            f"(2-D or 3-D bool or integer arrays) are {', '.join(fit[:SHOWN]) or 'none'}")


def _entries(fh: BinaryIO, url: str) -> dict:
    """The dict a `_seg.npy` file holds, its values inert (`_walk`). Anything but a .npy of dtype object and
    shape () whose one object is a dict raises, saying what the file is."""
    head = fh.read(8)
    if head[:6] != NPY:
        what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
        raise ValueError(f"{url} is not a .npy file: it starts {head!r}{what}")
    version = (head[6], head[7])
    if version not in HEADERS:
        raise ValueError(f"{url}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, 2.0 and 3.0")
    field = fh.read(2 if version == (1, 0) else 4)
    length = int.from_bytes(field, "little")
    if length > MAX_HEADER:
        raise ValueError(f"{url}: its .npy header says it is {length} bytes long; more than {MAX_HEADER} is not "
                         "read")
    text = fh.read(length)
    try:
        shape, _, dtype = HEADERS[version](BytesIO(field + text))
    except Exception as e:              # a damaged header, a dtype description numpy does not take
        raise ValueError(f"{url}: its .npy header does not parse: {type(e).__name__}: {e}") from None
    shape = tuple(int(n) for n in shape)
    if np.dtype(dtype) != np.dtype(object):
        raise ValueError(f"{url}: a .npy array of {np.dtype(dtype)} {shape}, not the pickled dict of a Cellpose "
                         "_seg.npy (dtype object, shape ()). This snippet reads only that; an array of numbers is "
                         "read by a snippet for plain .npy files (image-npy-zip-member, "
                         "npy-planes-zip-glob-krokicki-179)")
    if shape != ():
        raise ValueError(f"{url}: an object array of shape {shape}; a Cellpose _seg.npy is one dict, saved as an "
                         "object array of shape ()")
    stream = _Stream(fh, url)
    stream.pos = 8 + len(field) + length
    root = _array(_walk(stream))
    if root is None or root.descr not in ("|O8", "|O4") or root.shape != ():
        raise ValueError(f"{url}: the pickle in this .npy is not the object array of shape () its header names")
    if type(root.data) is not list or len(root.data) != 1 or type(root.data[0]) is not dict:
        held = _what(root.data[0]) if type(root.data) is list and len(root.data) == 1 else _what(root.data)
        raise ValueError(f"{url}: the object this .npy holds is {held}, not a dict; a Cellpose _seg.npy is a dict "
                         "with the entry 'masks'")
    return root.data[0]


class _Masks:
    """One array entry of a `_seg.npy` dict. Its values are the file's bytes from `_offset` on, in C order unless
    `_fortran`; the rows a region covers are read, a Fortran-ordered array whole."""
    voxel_size_nm = None        # a _seg.npy states no pixel size

    def __init__(self, io: IO, url: str, key: str):
        self._io, self._url = io, url
        self._path: Path | None = None
        try:
            with io.open(url) as fh:
                entries = _entries(fh, url)
        except NeedsFetch:              # a deflated zip member, a server without Range: the file whole
            self._path = io.fetch(url)
            with self._path.open("rb") as fh:
                entries = _entries(fh, url)
        if key not in entries:
            raise ValueError(f"{url}: no entry {key!r} (params.key) in this file; {_offers(entries)}")
        stored = _array(entries[key])
        if not _fits(stored):
            raise ValueError(f"{url}: the entry {key!r} (params.key) is {_what(entries[key])}, not a 2-D or 3-D "
                             f"bool or integer array; {_offers(entries)}")
        count = int(np.prod(stored.shape, dtype=object))
        if not isinstance(stored.data, _Bytes) or stored.data.length != count * stored.dtype.itemsize:
            held = f"{stored.data.length} bytes" if isinstance(stored.data, _Bytes) else _what(stored.data)
            text = (" (a protocol 2 pickle written by Python 3 holds an array's bytes as text, which is not read)"
                    if isinstance(stored.data, _Made) else "")
            raise ValueError(f"{url}: the entry {key!r} is {stored.dtype.name} {stored.shape}, which is "
                             f"{count * stored.dtype.itemsize} bytes, but the pickle holds {held} for its "
                             f"values{text}")
        self._stored, self._offset, self._fortran = stored.dtype, stored.data.offset, stored.fortran
        self._whole: np.ndarray | None = None       # a Fortran-ordered array, once read
        self.shape = stored.shape
        self.axes = "zyx"[-len(self.shape):]
        self.dtype = stored.dtype.newbyteorder("=")     # values unchanged; a big-endian array is byte-swapped
        # read by range, a C-ordered array costs the rows asked for; a staged file (a deflated member) or a
        # Fortran-ordered array costs the file
        self.access = "file" if self._path is not None or self._fortran else "chunk"

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self._url)

    def _values(self, fh: BinaryIO, first: int, count: int) -> np.ndarray:
        """`count` values from the `first` one on, in the file's order and byte order."""
        size = self._stored.itemsize
        fh.seek(self._offset + first * size)
        data = fh.read(count * size)
        if len(data) != count * size:
            raise ValueError(f"{self._url}: the file ends inside the values of the array")
        return np.frombuffer(data, self._stored)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"{self._url}: a region over {unknown}, but the array's axes are {self.axes!r}")
        index = tuple(region.get(a, slice(None)) for a in self.axes)
        if self._fortran:
            if self._whole is None:
                with self._open() as fh:
                    count = int(np.prod(self.shape, dtype=object))
                    self._whole = self._values(fh, 0, count).reshape(self.shape, order="F")
            return np.array(self._whole[index], dtype=self.dtype)
        height, width = self.shape[-2:]
        y, x = index[-2:]
        with self._open() as fh:
            if len(self.shape) == 2:
                return self._rows(fh, 0, y, x)
            planes = range(self.shape[0])
            if not isinstance(index[0], slice):
                return self._rows(fh, planes[index[0]], y, x)       # IndexError when out of range, like numpy
            read = [self._rows(fh, k, y, x) for k in planes[index[0]]]
        if not read:            # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), (height, width))[y, x].shape), self.dtype)
        return np.stack(read)

    def _rows(self, fh: BinaryIO, plane: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane `plane` at [y, x]: the rows from the first to the last the region covers are read."""
        height, width = self.shape[-2:]
        if not isinstance(y, slice):
            row = range(height)[y]                  # IndexError when out of range, like numpy
            return np.array(self._values(fh, (plane * height + row) * width, width)[x], dtype=self.dtype)
        rows = range(height)[y]
        if not len(rows):
            return np.empty((0, width), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._values(fh, (plane * height + lo) * width, (hi - lo) * width).reshape(hi - lo, width)
        return np.array(block[rows[0] - lo::rows.step][:len(rows), x], dtype=self.dtype)


def open_array(src: Source, io: IO) -> Array:
    key = src.params.get("key", "masks")
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.key must be the name of an entry of the file's dict, such as 'masks', got {key!r}")
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one _seg.npy file per array, got {len(src.urls)} urls; bind each "
                         "file as its own entry")
    return _Masks(io, src.urls[0], key)
