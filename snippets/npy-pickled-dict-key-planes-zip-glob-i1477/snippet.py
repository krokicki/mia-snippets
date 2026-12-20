"""One key of a set of `.npy` files that each hold a pickled dict of 2-D maps (HoVer-Net style label files:
`{'inst_map': ..., 'type_map': ...}`), one file per z plane (`zyx`), the files chosen by glob from the members
of a zip (or named one by one), in sorted member name order.

Such a file is what `np.save` writes for a dict: a `.npy` whose dtype is object, holding one value, and after
the header a pickle stream of that value. Loading it means `allow_pickle`, which runs whatever the stream names.
Nothing is unpickled here. The stream is walked opcode by opcode (`_walk`) into inert stand-ins: a global is a
pair of names that is never imported, a call is a record of what would have been called and is never made, and
a bytes value is its position and length in the file, not read. In that picture a numpy array is the call
`numpy.core.multiarray._reconstruct` (`numpy._core` since numpy 2) and the state that follows it: shape, dtype,
order and the bytes of its values. The array under `params.key` is then read from those bytes by position.

`open_array` expands the urls, checks the file stems against the pictures' where `params.pictures` names them
(from the zip's directory), and walks the first file, nothing else. `read` walks the files of the planes it is
asked for and checks each against the first (shape and dtype). A key that is missing, or that does not hold a
2-D bool, integer or float array, raises with the keys the file holds and what each is.
"""
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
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
BLOCK = 1 << 16             # bytes read at once while the stream is walked
MAX_LINE = 256              # bytes of a module or attribute name in a GLOBAL opcode
PROTOCOLS = (3, 4)          # what np.save writes under Python 3 (2 under Python 2, never 5)
RECONSTRUCT = (("numpy.core.multiarray", "_reconstruct"), ("numpy._core.multiarray", "_reconstruct"))
DTYPE = ("numpy", "dtype")
NUMERIC = re.compile(r"[biuf][0-9]{1,2}")       # a dtype's description as pickled: kind and bytes, e.g. i4
SHOWN = 40                  # keys listed in an error
NAMED = 6                   # file names listed in an error
# opcodes that are known and not walked: what they are, for the error
REFUSED = {0x50: "PERSID", 0x51: "BINPERSID", 0x82: "EXT1", 0x83: "EXT2", 0x84: "EXT4", 0x69: "INST", 0x6f: "OBJ",
           0x97: "NEXT_BUFFER", 0x98: "READONLY_BUFFER", 0x46: "FLOAT", 0x49: "INT", 0x4c: "LONG", 0x53: "STRING",
           0x54: "BINSTRING", 0x55: "SHORT_BINSTRING", 0x56: "UNICODE", 0x64: "DICT", 0x6c: "LIST", 0x67: "GET",
           0x70: "PUT"}


@dataclass(frozen=True)
class _Global:
    """A module attribute a stream names (`numpy.dtype`). Never imported."""
    module: str
    name: str


@dataclass(eq=False)
class _Call:
    """A call a stream asks for (REDUCE, NEWOBJ) and the state a later BUILD gives its result. Never made."""
    func: object
    args: object
    state: object = None


@dataclass(frozen=True)
class _Blob:
    """A bytes value of a stream: where it is in the file. Not read while walking."""
    offset: int
    length: int


@dataclass(eq=False)
class _Dict:
    """A dict of a stream as its (key, value) pairs in stream order, so that no key is hashed."""
    items: list[tuple[object, object]] = field(default_factory=list)


@dataclass(eq=False)
class _Set:
    """A set or frozenset of a stream, as its items."""
    items: list[object] = field(default_factory=list)


class _Reader:
    """A seekable file read front to back through a buffer; a skip reads nothing."""

    def __init__(self, fh: BinaryIO, url: str):
        self._fh, self._url = fh, url
        self.size = fh.seek(0, 2)
        self.pos = 0
        self._at, self._buf = 0, b""        # the buffer holds the file's bytes from _at on

    def _ends(self, n: int) -> ValueError:
        return ValueError(f"{self._url}: the file ends at byte {self.size}, inside the {n} bytes that a value at "
                          f"byte {self.pos} claims; it is cut short or not a pickle stream")

    def read(self, n: int) -> bytes:
        if n < 0 or self.pos + n > self.size:
            raise self._ends(n)
        lo = self.pos - self._at
        if lo < 0 or lo + n > len(self._buf):
            self._fh.seek(self.pos)
            self._buf, self._at, lo = self._fh.read(max(n, BLOCK)), self.pos, 0
            if len(self._buf) < n:
                raise self._ends(n)
        self.pos += n
        return self._buf[lo:lo + n]

    def skip(self, n: int) -> None:
        if n < 0 or self.pos + n > self.size:
            raise self._ends(n)
        self.pos += n

    def line(self) -> str:
        """Text up to a newline (the two names of a GLOBAL opcode)."""
        out = bytearray()
        while (ch := self.read(1)) != b"\n":
            out += ch
            if len(out) > MAX_LINE:
                raise ValueError(f"{self._url}: a name of more than {MAX_LINE} bytes in the pickle stream at byte "
                                 f"{self.pos - len(out)}")
        return out.decode("utf-8", "replace")


def _walk(r: _Reader, url: str) -> object:
    """The value the pickle stream at `r` describes, as plain values and the stand-ins above. This is the
    pickle machine (stack, marks, memo) with every opcode that would import, call or set state replaced by one
    that records it, and every bytes value left in the file."""
    stack: list[object] = []
    marks: list[list[object]] = []          # the stacks under each open MARK
    memo: dict[int, object] = {}

    def uint(n: int) -> int:
        return int.from_bytes(r.read(n), "little")

    def to_mark() -> list[object]:
        nonlocal stack
        items, stack = stack, marks.pop()
        return items

    def add(target: object, values: list[object]) -> None:
        """APPEND(S), SETITEM(S), ADDITEMS: onto a list, dict or set of the stream. Onto the result of a call
        (an OrderedDict, a deque) the values are dropped, as that object is not built."""
        if isinstance(target, list):
            target.extend(values)
        elif isinstance(target, _Set):
            target.items.extend(values)
        elif isinstance(target, _Dict):
            if len(values) % 2:
                raise IndexError("a key without a value")
            target.items.extend(zip(values[0::2], values[1::2]))
        elif not isinstance(target, _Call):
            raise TypeError(f"items added to a {type(target).__name__}")

    head = r.read(2)
    if head[0] != 0x80 or head[1] not in PROTOCOLS:
        raise ValueError(f"{url}: after the .npy header come the bytes {head!r}, not the start of a pickle stream "
                         "of protocol 3 or 4, which np.save writes under Python 3 (protocol 2, of Python 2, and "
                         "protocol 5 keep an array's bytes in other ways and are not read)")
    while True:
        at = r.pos
        op = r.read(1)[0]
        try:
            if op == 0x2e:                                  # STOP
                break
            elif op == 0x95:                                # FRAME: a length, no value
                r.read(8)
            elif op == 0x4e:                                # NONE
                stack.append(None)
            elif op in (0x88, 0x89):                        # NEWTRUE, NEWFALSE
                stack.append(op == 0x88)
            elif op in (0x4b, 0x4d):                        # BININT1, BININT2
                stack.append(uint(1 if op == 0x4b else 2))
            elif op == 0x4a:                                # BININT
                stack.append(int.from_bytes(r.read(4), "little", signed=True))
            elif op in (0x8a, 0x8b):                        # LONG1, LONG4
                n = uint(1) if op == 0x8a else int.from_bytes(r.read(4), "little", signed=True)
                stack.append(int.from_bytes(r.read(n), "little", signed=True))
            elif op == 0x47:                                # BINFLOAT
                stack.append(struct.unpack(">d", r.read(8))[0])
            elif op in (0x8c, 0x58, 0x8d):                  # SHORT_BINUNICODE, BINUNICODE, BINUNICODE8
                n = uint({0x8c: 1, 0x58: 4, 0x8d: 8}[op])
                stack.append(r.read(n).decode("utf-8", "surrogatepass"))
            elif op in (0x43, 0x42, 0x8e, 0x96):            # SHORT_BINBYTES, BINBYTES, BINBYTES8, BYTEARRAY8
                n = uint({0x43: 1, 0x42: 4, 0x8e: 8, 0x96: 8}[op])
                stack.append(_Blob(r.pos, n))
                r.skip(n)
            elif op == 0x29:                                # EMPTY_TUPLE
                stack.append(())
            elif op in (0x85, 0x86, 0x87):                  # TUPLE1, TUPLE2, TUPLE3
                n = op - 0x84
                if len(stack) < n:
                    raise IndexError("a tuple of more values than the stack holds")
                items = tuple(stack[-n:])
                del stack[-n:]
                stack.append(items)
            elif op == 0x74:                                # TUPLE
                items = tuple(to_mark())
                stack.append(items)
            elif op == 0x28:                                # MARK
                marks.append(stack)
                stack = []
            elif op == 0x30:                                # POP
                if stack:
                    stack.pop()
                else:
                    to_mark()
            elif op == 0x31:                                # POP_MARK
                to_mark()
            elif op == 0x32:                                # DUP
                stack.append(stack[-1])
            elif op == 0x5d:                                # EMPTY_LIST
                stack.append([])
            elif op == 0x7d:                                # EMPTY_DICT
                stack.append(_Dict())
            elif op == 0x8f:                                # EMPTY_SET
                stack.append(_Set())
            elif op == 0x91:                                # FROZENSET
                items = to_mark()
                stack.append(_Set(items))
            elif op == 0x61:                                # APPEND
                value = stack.pop()
                add(stack[-1], [value])
            elif op == 0x73:                                # SETITEM
                value = stack.pop()
                key = stack.pop()
                add(stack[-1], [key, value])
            elif op in (0x65, 0x75, 0x90):                  # APPENDS, SETITEMS, ADDITEMS
                items = to_mark()
                add(stack[-1], items)
            elif op in (0x71, 0x72):                        # BINPUT, LONG_BINPUT
                memo[uint(1 if op == 0x71 else 4)] = stack[-1]
            elif op == 0x94:                                # MEMOIZE
                memo[len(memo)] = stack[-1]
            elif op in (0x68, 0x6a):                        # BINGET, LONG_BINGET
                stack.append(memo[uint(1 if op == 0x68 else 4)])
            elif op == 0x63:                                # GLOBAL: two lines of text, recorded, not imported
                module = r.line()
                stack.append(_Global(module, r.line()))
            elif op == 0x93:                                # STACK_GLOBAL: the same from two strings
                name = stack.pop()
                module = stack.pop()
                if not (isinstance(module, str) and isinstance(name, str)):
                    raise TypeError("a global whose names are not strings")
                stack.append(_Global(module, name))
            elif op in (0x52, 0x81):                        # REDUCE, NEWOBJ: recorded, not called
                args = stack.pop()
                stack.append(_Call(stack.pop(), args))
            elif op == 0x92:                                # NEWOBJ_EX: recorded without its keyword arguments
                stack.pop()
                args = stack.pop()
                stack.append(_Call(stack.pop(), args))
            elif op == 0x62:                                # BUILD: the state is kept beside the call, not set
                state = stack.pop()
                if not isinstance(stack[-1], _Call):
                    raise TypeError(f"state for a {type(stack[-1]).__name__}")
                stack[-1].state = state
            else:
                what = f" ({REFUSED[op]})" if op in REFUSED else ""
                raise ValueError(f"{url}: pickle opcode {op:#04x}{what} at byte {at} is not read here: this "
                                 "snippet walks what np.save writes for a dict of arrays, lists, strings and "
                                 "numbers, by pickle protocol 3 or 4")
        except (IndexError, KeyError, TypeError, UnicodeDecodeError) as e:
            raise ValueError(f"{url}: the pickle stream is damaged at byte {at} (opcode {op:#04x}): "
                             f"{type(e).__name__}: {e}") from None
    if len(stack) != 1 or marks:
        raise ValueError(f"{url}: the pickle stream ends at byte {r.pos} with {len(stack)} values, not one")
    return stack[0]


@dataclass(frozen=True)
class _Stored:
    """A numpy array as a stream holds it: the arguments of its dtype and the state of its `_reconstruct`."""
    descr: str                  # the dtype's kind and bytes, e.g. 'i4', 'O8'
    order: str                  # its byte order: '<', '>', '|' or '='
    plain: bool                 # no subarray and no fields
    shape: tuple[int, ...]
    fortran: bool
    data: object                # a _Blob for an array of numbers, a list for one of objects

    @property
    def numeric(self) -> bool:
        return self.plain and NUMERIC.fullmatch(self.descr) is not None and self.order in "<>|="

    @property
    def what(self) -> str:
        try:
            name = str(np.dtype(self.descr)) if self.numeric else self.descr
        except TypeError:
            name = self.descr
        return f"{_cut(name)} array {'x'.join(str(n) for n in self.shape) or '0-d'}"


def _named(v: object, names: tuple[tuple[str, str], ...]) -> bool:
    return isinstance(v, _Call) and isinstance(v.func, _Global) and (v.func.module, v.func.name) in names


def _stored(v: object) -> _Stored | None:
    """`v` as a numpy array of the stream, or None when it is anything else."""
    if not (_named(v, RECONSTRUCT) and isinstance(v.state, tuple) and len(v.state) == 5):
        return None
    _, shape, dt, fortran, data = v.state
    if not (isinstance(shape, tuple) and all(type(n) is int and n >= 0 for n in shape)):
        return None
    if not (_named(dt, (DTYPE,)) and isinstance(dt.args, tuple) and dt.args and isinstance(dt.args[0], str)
            and isinstance(dt.state, tuple) and len(dt.state) >= 5 and isinstance(dt.state[1], str)):
        return None
    return _Stored(dt.args[0], dt.state[1], all(s is None for s in dt.state[2:5]), shape, bool(fortran), data)


def _cut(text: str, most: int = 60) -> str:
    """A string a file states, for an error: printable and not long."""
    text = "".join(ch if ch.isprintable() else "?" for ch in text)
    return text if len(text) <= most else text[:most] + "..."


def _what(v: object) -> str:
    """What a value of the dict is, in a few words."""
    a = _stored(v)
    if a is not None:
        return a.what
    if isinstance(v, (list, tuple)):
        return f"{type(v).__name__} of {len(v)}"
    if isinstance(v, (_Dict, _Set)):
        return f"{'dict' if isinstance(v, _Dict) else 'set'} of {len(v.items)}"
    if isinstance(v, _Blob):
        return f"bytes ({v.length})"
    if isinstance(v, _Call):
        f = v.func
        return f"a {_cut(f.module + '.' + f.name) if isinstance(f, _Global) else 'built'} object"
    if isinstance(v, _Global):
        return f"the global {_cut(v.module + '.' + v.name)}"
    return "None" if v is None else type(v).__name__


def _offers(entries: dict[str, object]) -> str:
    """The keys of the file's dict and what each holds, for an error; the keys a binding can name come first."""
    def fits(v: object) -> bool:
        a = _stored(v)
        return a is not None and a.numeric and len(a.shape) == 2
    keys = sorted(entries, key=lambda k: not fits(entries[k]))      # stable: file order within each group
    shown = [f"{_cut(k)!r} ({_what(entries[k])})" for k in keys[:SHOWN]]
    more = f", ... ({len(keys) - SHOWN} more)" if len(keys) > SHOWN else ""
    return ", ".join(shown) + more if shown else "no key"


def _header(r: _Reader, url: str) -> None:
    """Read the .npy header at the start of `r`, leaving `r` at the pickle stream of an object array."""
    if r.size < 10:
        raise ValueError(f"{url} is not a .npy file: it is {r.size} bytes long")
    head = r.read(8)
    if head[:6] != NPY:
        what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
        raise ValueError(f"{url} is not a .npy file: it starts {head!r}{what}")
    version = (head[6], head[7])
    if version not in HEADERS:
        raise ValueError(f"{url}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, 2.0 and "
                         "3.0")
    size = r.read(2 if version == (1, 0) else 4)
    length = int.from_bytes(size, "little")
    if length > MAX_HEADER:
        raise ValueError(f"{url}: its .npy header says it is {length} bytes long; more than {MAX_HEADER} is not "
                         "read")
    try:
        shape, _, stored = HEADERS[version](BytesIO(size + r.read(length)))
    except Exception as e:      # a damaged header, a dtype description numpy does not take
        raise ValueError(f"{url}: its .npy header does not parse: {type(e).__name__}: {e}") from None
    if stored != np.dtype(object):
        raise ValueError(f"{url}: a plain .npy array ({stored} {tuple(shape)}), not a pickled dict of maps; "
                         "npy-planes-zip-glob-krokicki-179 reads a set of plain 2-D .npy arrays as planes")


@dataclass(frozen=True)
class _Layout:
    """Where the values of the array asked for are in the file."""
    offset: int
    shape: tuple[int, int]
    stored: np.dtype
    fortran: bool


def _find(fh: BinaryIO, url: str, key: str | None) -> _Layout:
    """Walk the file and find the 2-D array under `key` of the dict it holds; without a key, say what it holds."""
    r = _Reader(fh, url)
    _header(r, url)
    outer = _stored(_walk(r, url))
    if outer is None or not outer.descr.startswith("O") or not isinstance(outer.data, list):
        raise ValueError(f"{url}: its pickle stream does not hold the object array that the .npy header promises")
    if len(outer.data) != 1 or not isinstance(outer.data[0], _Dict):
        held = ", ".join(_what(v) for v in outer.data[:5]) + (", ..." if len(outer.data) > 5 else "")
        raise ValueError(f"{url}: an object array of {len(outer.data)} value(s) ({held or 'none'}); this snippet "
                         "reads a file that holds one dict of maps")
    entries = {k: v for k, v in outer.data[0].items if isinstance(k, str)}     # a key set twice keeps the last
    choose = (f"it holds: {_offers(entries)}. params.key names the key to read, one that holds a 2-D bool, "
              "integer or float array")
    if key is None:
        raise ValueError(f"params.key is needed: the name of the key to read from the dict of every file. The "
                         f"first file is {url}; {choose}")
    if key not in entries:
        raise ValueError(f"{url}: no key {key!r} in the dict of this file; {choose}")
    a = _stored(entries[key])
    if a is None or not a.numeric or len(a.shape) != 2 or 0 in a.shape:
        raise ValueError(f"{url}: key {key!r} holds {_what(entries[key])}, not a 2-D (y, x) bool, integer or "
                         f"float array; {choose}")
    try:
        stored = np.dtype(a.descr)
    except TypeError:
        raise ValueError(f"{url}: key {key!r} has the dtype {_cut(a.descr)!r}, which numpy does not know") from None
    if a.order in "<>":
        stored = stored.newbyteorder(a.order)
    height, width = a.shape
    if not isinstance(a.data, _Blob) or a.data.length != height * width * stored.itemsize:
        raise ValueError(f"{url}: key {key!r} says {a.what} but its values are {_what(a.data)}, not the "
                         f"{height * width * stored.itemsize} bytes of that array")
    return _Layout(a.data.offset, (height, width), stored, a.fortran)


class _File:
    """One file of the set: read by range where `io.open` can (a stored member, a plain URL), otherwise staged
    whole with `io.fetch` (a deflated member, a server without Range). Walked when it is made."""

    def __init__(self, io: IO, url: str, key: str | None):
        self._io, self.url = io, url
        self._path: Path | None = None
        try:
            with self._open() as fh:
                self.layout = _find(fh, url, key)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self._open() as fh:
                self.layout = _find(fh, url, key)
        self.dtype = self.layout.stored.newbyteorder("=")   # values unchanged; a big-endian array is byte-swapped

    @property
    def staged(self) -> bool:
        return self._path is not None

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)

    def values(self, first: int, count: int) -> np.ndarray:
        """`count` values of the key's array from the `first` one on, in the file's order and the native byte
        order."""
        at, size = self.layout, self.layout.stored.itemsize
        with self._open() as fh:
            fh.seek(at.offset + first * size)
            data = fh.read(count * size)
        if len(data) != count * size:
            raise ValueError(f"{self.url}: the file ends before the {at.stored} {at.shape} array is complete")
        return np.frombuffer(data, at.stored).astype(self.dtype, copy=False)


class _Planes:
    """The array of one key of every file, one file per z plane. The last file walked is kept, so the patches of
    one plane walk it once."""
    axes = "zyx"
    voxel_size_nm = None        # such a file is a dict of arrays: it states no pixel size

    def __init__(self, io: IO, urls: list[str], key: str | None):
        self._io, self._urls, self._key = io, urls, key
        first = _File(io, urls[0], key)
        self._last: tuple[int, _File] = (0, first)
        self._whole: tuple[int, np.ndarray] | None = None       # the last Fortran-ordered plane, read whole
        self._plane = first.layout.shape
        self.shape = (len(urls), *self._plane)
        self.dtype = first.dtype
        # a C-ordered array read by range costs the rows asked for; a staged file (a deflated member) or a
        # Fortran-ordered array costs the file, which is the plane
        self.access = "plane" if first.staged or first.layout.fortran else "chunk"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._read(range(len(self._urls))[z], y, x)      # IndexError when out of range, like numpy
        planes = [self._read(k, y, x) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self._plane)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _file(self, k: int) -> _File:
        """File k, walked and checked against the first file."""
        if self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        f = _File(self._io, url, self._key)
        if f.layout.shape != self._plane or f.dtype != self.dtype:
            raise ValueError(f"{url}: key {self._key!r} holds {f.dtype} {f.layout.shape} (y, x), but the planes "
                             f"of the array are {self.dtype} {self._plane}, as in its first file {self._urls[0]}; "
                             "an array has one shape and dtype, so bind the files of each shape as their own "
                             "array, with urls that name them")
        self._last = (k, f)
        return f

    def _read(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k at [y, x]: the rows the region covers of a C-ordered array, a Fortran-ordered one whole."""
        f = self._file(k)
        height, width = self._plane
        if f.layout.fortran:
            if self._whole is None or self._whole[0] != k:
                self._whole = (k, f.values(0, height * width).reshape((height, width), order="F"))
            return np.array(self._whole[1][y, x])
        if not isinstance(y, slice):
            row = range(height)[y]                  # IndexError when out of range, like numpy
            return np.array(f.values(row * width, width)[x])
        rows = range(height)[y]
        if not len(rows):
            return np.empty((0, width), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = f.values(lo * width, (hi - lo) * width).reshape(hi - lo, width)
        return np.array(block[rows[0] - lo::rows.step][:len(rows), x])


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _stem(name: str) -> str:
    """A file's name without its folders and its last extension: what pairs a label file with its picture."""
    base = name.rpartition("/")[2]
    return base.rpartition(".")[0] if "." in base.lstrip(".") else base


def _folders(names: list[str]) -> str:
    """What a zip offers a glob, for an error: its files as `<folder>/*.<extension>` patterns with their counts."""
    counts: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
            counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown) - 30} more)" if len(shown) > 30 else "") or "no file"


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip holds: {_folders(io.list(container))}") from e


def _some(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:NAMED]) + (f", ... ({len(names) - NAMED} more)" if len(names) > NAMED
                                                        else "")


def _check_pictures(urls: list[str], pattern: str, io: IO) -> None:
    """Raise unless picture k and file k have the same file stem for every k. The pictures are the members of the
    urls' zips that match `pattern`, sorted by member name, zip after zip in the order the urls first name them:
    the planes of a raw array that reads those zips by that glob."""
    zips: list[str] = []
    files: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise ValueError(f"params.pictures is a pattern over the members of the zip that holds the files, but "
                             f"{url} is not a zip member; leave it out for files that are not in a zip")
        if container not in zips:
            zips.append(container)
        files.append(member)
    order = [_split(u)[0] for u in urls]
    if order != sorted(order, key=zips.index):
        raise ValueError("params.pictures: the urls go back to a zip after naming another, so their files are not "
                         "zip after zip as the pictures are; name each zip's files together")
    pictures: list[str] = []
    for container in zips:
        names = io.list(container)
        found = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, pattern))
        if not found:
            raise ValueError(f"params.pictures: no member of {container} matches {pattern!r}; the zip holds: "
                             f"{_folders(names)}")
        pictures += found
    have, want = [_stem(n) for n in files], [_stem(n) for n in pictures]
    if have == want:
        return
    where = f"{zips[0]}" + (f" and {len(zips) - 1} more" if len(zips) > 1 else "")
    extra, missing = Counter(have) - Counter(want), Counter(want) - Counter(have)
    if extra or missing:
        parts = []
        if extra:
            alone = [n for n in files if extra[_stem(n)]]
            parts.append(f"{len(alone)} of the {len(files)} files the urls name have no picture of their stem "
                         f"({_some(alone)})")
        if missing:
            alone = [n for n in pictures if missing[_stem(n)]]
            parts.append(f"{len(alone)} of the {len(pictures)} pictures have no file of their stem "
                         f"({_some(alone)})")
        raise ValueError(f"{where}: params.pictures {pattern!r}: {'; '.join(parts)}. Plane k of this array must be "
                         "the file of picture k: choose the urls and the pictures' pattern so that they give the "
                         "same file stems (the name without folders and last extension), and leave the same files "
                         "out of the raw array")
    k = next(i for i, (a, b) in enumerate(zip(have, want)) if a != b)
    raise ValueError(f"{where}: params.pictures {pattern!r}: the files and the pictures have the same "
                     f"{len(files)} file stems but sort differently by member name: plane {k} is the file "
                     f"{files[k]!r} but the picture {pictures[k]!r}")


def open_array(src: Source, io: IO) -> Array:
    key, pictures = src.params.get("key"), src.params.get("pictures")
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError(f"params.key must be the name of a key of the files' dict, such as 'inst_map', got {key!r}")
    if pictures is not None and (not isinstance(pictures, str) or not pictures):
        raise ValueError("params.pictures must be a member name pattern such as 'set/images/*.png', got "
                         f"{pictures!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if pictures is not None:
        _check_pictures(urls, pictures, io)
    return _Planes(io, urls, key)
