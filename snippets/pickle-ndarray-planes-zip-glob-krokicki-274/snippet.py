"""2-D NumPy arrays saved one per file with Python's `pickle` (`pickle.dump(array, file)`), stacked as `zyx`, one
file per z plane, from zip members chosen by glob (or an HTTP directory glob, single members, plain urls).

Nothing is unpickled, and the `pickle` module is not used. A pickle is a program for a small stack machine, and
running one may import and call anything. The pickle of a plain array is a short fixed program around the
array's own bytes: it names `numpy.core.multiarray._reconstruct` (or `numpy._core.numeric._frombuffer`, protocol
5), `numpy.ndarray` and `numpy.dtype`, and gives the shape, the dtype string, the byte order, the memory order and
one bytes object holding the values. This snippet reads that program with its own reader, which knows only the
opcodes such a pickle is written with and builds nothing but ints, strings, tuples and records of the names
mentioned; it then compares the result with the layout above, part by part. Any other stream is refused: another
opcode, another name, an object array, a dict or list of arrays, bytes after the end. The values are taken from
the file at the offset the stream gives, as stored (a big-endian file in the native byte order).

`open_array` expands the urls and reads the first file's stream, nothing else. `read` reads the files of the
planes it is asked for and checks each against the first (shape and dtype); a file that differs raises at `read`
of its plane, naming the file and what it holds.
"""
from dataclasses import dataclass
from math import prod
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PROTOCOLS = (3, 4, 5)       # protocol 2 writes an array's bytes as latin-1 text through _codecs.encode: not read
MAX_OPS = 200               # the pickle of a plain array is 40 to 60 opcodes
MAX_TEXT = 64               # its longest string is 'numpy._core.multiarray'
RECONSTRUCT = ("numpy.core.multiarray", "numpy._core.multiarray")     # numpy 1.x, numpy 2.x
FROMBUFFER = ("numpy.core.numeric", "numpy._core.numeric")             # protocol 5, a contiguous array
DTYPES = ("b1", "i1", "i2", "i4", "i8", "u1", "u2", "u4", "u8", "f2", "f4", "f8")
SUFFIXES = (".pkl", ".pickle")


@dataclass(frozen=True)
class _Global:
    """A name the stream mentions (`module.name`). It is compared with the names expected, never imported."""
    module: str
    name: str


@dataclass(frozen=True)
class _Call:
    """What the stream asks to be called (REDUCE) and the state it then sets (BUILD). A record: nothing is run."""
    func: _Global
    args: tuple
    state: tuple | None = None


@dataclass(frozen=True)
class _Bytes:
    """A bytes object of the stream, left in the file: where it starts and how long it is (`value` when it is at
    most 8 bytes)."""
    offset: int
    length: int
    value: bytes | None


def _is(value: object, expected: object) -> bool:
    """Equal and of the same types all the way down (True is not 1, a tuple is not a list)."""
    if type(value) is not type(expected):
        return False
    if isinstance(expected, tuple):
        return len(value) == len(expected) and all(_is(v, e) for v, e in zip(value, expected))
    return value == expected


def _load(fh: BinaryIO) -> object:
    """The one value the pickle stream in `fh` builds, with every call and name as a record and every bytes object
    as its place in the file. Raises ValueError on an opcode that the pickle of a plain array is not written with."""
    size = fh.seek(0, 2)
    fh.seek(0)

    def take(n: int) -> bytes:
        data = fh.read(n)
        if len(data) != n:
            raise ValueError(f"the stream ends inside an opcode at byte {fh.tell()} (the file is {size} bytes)")
        return data

    def number(n: int, signed: bool = False) -> int:
        return int.from_bytes(take(n), "little", signed=signed)

    def text(n: int) -> str:
        if n > MAX_TEXT:
            raise ValueError(f"a string of {n} bytes; the names and dtype of a plain array are at most {MAX_TEXT}")
        return take(n).decode("utf-8")

    def line() -> str:
        data = b""
        while not data.endswith(b"\n"):
            if len(data) > MAX_TEXT:
                raise ValueError(f"a name of more than {MAX_TEXT} bytes")
            data += take(1)
        return data[:-1].decode("utf-8")

    def blob(n: int) -> _Bytes:
        offset = fh.tell()
        if offset + n > size:
            raise ValueError(f"a bytes object of {n} bytes at byte {offset}, but the file is {size} bytes: it is "
                             "cut short")
        if n <= 8:
            return _Bytes(offset, n, take(n))
        fh.seek(offset + n)             # the values stay in the file until `read` asks for them
        return _Bytes(offset, n, None)

    head = fh.read(2)
    if head[:1] != b"\x80" or len(head) < 2:
        raise ValueError(f"it starts {head!r}, not with a pickle protocol 3 to 5 header (0x80 and the version)")
    if head[1] not in PROTOCOLS:
        raise ValueError(f"pickle protocol {head[1]}; this snippet reads protocols 3, 4 and 5 (protocol 2 writes "
                         "an array's bytes as text)")
    stack: list[object] = []
    marks: list[int] = []
    memo: dict[int, object] = {}
    for _ in range(MAX_OPS):
        at = fh.tell()
        op = take(1)
        if op == b".":                                          # STOP
            break
        if op == b"\x95":                                       # FRAME: a length, which this reader does not need
            take(8)
        elif op == b"\x8c":                                     # SHORT_BINUNICODE
            stack.append(text(number(1)))
        elif op == b"X":                                        # BINUNICODE
            stack.append(text(number(4)))
        elif op == b"c":                                        # GLOBAL: 'module\nname\n'
            stack.append(_Global(line(), line()))
        elif op == b"\x93":                                     # STACK_GLOBAL
            name, module = stack.pop(), stack.pop()
            if not (isinstance(module, str) and isinstance(name, str)):
                raise ValueError(f"a name at byte {at} that is not made of two strings")
            stack.append(_Global(module, name))
        elif op == b"K":                                        # BININT1
            stack.append(number(1))
        elif op == b"M":                                        # BININT2
            stack.append(number(2))
        elif op == b"J":                                        # BININT
            stack.append(number(4, signed=True))
        elif op == b"N":
            stack.append(None)
        elif op == b"\x88":
            stack.append(True)
        elif op == b"\x89":
            stack.append(False)
        elif op == b"C":                                        # SHORT_BINBYTES
            stack.append(blob(number(1)))
        elif op == b"B":                                        # BINBYTES
            stack.append(blob(number(4)))
        elif op in (b"\x8e", b"\x96"):                          # BINBYTES8, BYTEARRAY8
            stack.append(blob(number(8)))
        elif op == b"(":                                        # MARK
            marks.append(len(stack))
        elif op == b")":                                        # EMPTY_TUPLE
            stack.append(())
        elif op in (b"\x85", b"\x86", b"\x87"):                 # TUPLE1, TUPLE2, TUPLE3
            n = op[0] - 0x84
            if len(stack) < n:
                raise IndexError
            items = tuple(stack[-n:])
            del stack[-n:]
            stack.append(items)
        elif op == b"t":                                        # TUPLE: everything above the last MARK
            start = marks.pop()
            items = tuple(stack[start:])
            del stack[start:]
            stack.append(items)
        elif op == b"R":                                        # REDUCE: recorded, not called
            args, func = stack.pop(), stack.pop()
            if not (isinstance(func, _Global) and isinstance(args, tuple)):
                raise ValueError(f"a call at byte {at} that is not of a name with a tuple of arguments")
            stack.append(_Call(func, args))
        elif op == b"b":                                        # BUILD: recorded, not applied
            state, made = stack.pop(), stack.pop()
            if not (isinstance(made, _Call) and made.state is None and isinstance(state, tuple)):
                raise ValueError(f"a state at byte {at} that is not one tuple set once on a call's result")
            stack.append(_Call(made.func, made.args, state))
        elif op == b"\x94":                                     # MEMOIZE
            memo[len(memo)] = stack[-1]
        elif op == b"q":                                        # BINPUT
            memo[number(1)] = stack[-1]
        elif op == b"r":                                        # LONG_BINPUT
            memo[number(4)] = stack[-1]
        elif op == b"h":                                        # BINGET
            stack.append(memo[number(1)])
        elif op == b"j":                                        # LONG_BINGET
            stack.append(memo[number(4)])
        else:
            raise ValueError(f"opcode {op!r} at byte {at}, which the pickle of a plain bool, integer or float "
                             "array is not written with (the stream holds an object array or another object: a "
                             "dict, a list, a class instance)")
    else:
        raise ValueError(f"more than {MAX_OPS} opcodes; the pickle of a plain array is about 50")
    if len(stack) != 1 or marks:
        raise ValueError(f"the stream ends with {len(stack)} values and {len(marks)} open marks, not with one value")
    if fh.read(1):
        raise ValueError(f"bytes follow the end of the stream at byte {fh.tell() - 1}")
    return stack[0]


def _dtype(made: object) -> np.dtype:
    """The dtype a `numpy.dtype('<code>', False, True)` call with a plain version 3 state stands for."""
    if not (isinstance(made, _Call) and made.func == _Global("numpy", "dtype") and len(made.args) == 3
            and isinstance(made.args[0], str) and _is(made.args[1:], (False, True))):
        raise ValueError("its dtype is not written as numpy.dtype(<string>, False, True)")
    code, state = made.args[0], made.state
    if code not in DTYPES:
        raise ValueError(f"dtype {code!r}; this snippet reads bool, integer and float arrays ({', '.join(DTYPES)})")
    if not (state is not None and len(state) == 8 and isinstance(state[1], str) and state[1] in ("<", ">", "|")
            and _is(state[:1] + state[2:], (3, None, None, None, -1, -1, 0))):
        raise ValueError(f"the state of its dtype {code!r} is {state!r}, not that of a plain dtype, (3, '<' or '>' "
                         "or '|', None, None, None, -1, -1, 0)")
    if (state[1] == "|") != (code[1:] == "1"):
        raise ValueError(f"byte order {state[1]!r} for dtype {code!r}")
    return np.dtype(state[1] + code)


def _array(top: object) -> tuple[tuple[int, ...], np.dtype, bool, _Bytes]:
    """(shape, stored dtype, Fortran order, where the values are) when `top` is the layout of a pickled array."""
    func = top.func if isinstance(top, _Call) else None
    if func is not None and func.name == "_reconstruct" and func.module in RECONSTRUCT:
        # _reconstruct(ndarray, (0,), b'b') and then the state (1, shape, dtype, is_fortran, values)
        args, state = top.args, top.state
        if not (len(args) == 3 and args[0] == _Global("numpy", "ndarray") and _is(args[1], (0,))
                and isinstance(args[2], _Bytes) and args[2].value == b"b"):
            raise ValueError("_reconstruct is not called as (numpy.ndarray, (0,), b'b'): a subclass of ndarray or "
                             "another object")
        if not (state is not None and len(state) == 5 and _is(state[0], 1) and isinstance(state[3], bool)):
            raise ValueError("the array's state is not (1, shape, dtype, order, values)")
        shape, dtype, fortran, values = state[1], _dtype(state[2]), state[3], state[4]
    elif func is not None and func.name == "_frombuffer" and func.module in FROMBUFFER:
        # _frombuffer(values, dtype, shape, 'C' or 'F'), no state
        args = top.args
        if not (len(args) == 4 and top.state is None and isinstance(args[3], str) and args[3] in ("C", "F")):
            raise ValueError("_frombuffer is not called as (values, dtype, shape, 'C' or 'F')")
        values, dtype, shape, fortran = args[0], _dtype(args[1]), args[2], args[3] == "F"
    else:
        what = f"a call of {func.module}.{func.name}" if func is not None else f"a {type(top).__name__}"
        raise ValueError(f"the stream builds {what}, not a NumPy array (numpy.core.multiarray._reconstruct or "
                         "numpy.core.numeric._frombuffer)")
    if not (isinstance(shape, tuple) and all(type(n) is int and n >= 0 for n in shape)):
        raise ValueError(f"the array's shape is {shape!r}, not a tuple of sizes")
    if not isinstance(values, _Bytes):
        raise ValueError("the array's values are not one bytes object (an object array, or buffers kept outside "
                         "the stream)")
    count = prod(shape)
    if values.length != count * dtype.itemsize:
        raise ValueError(f"the array is {dtype} {shape}, which is {count * dtype.itemsize} bytes, but its values "
                         f"are {values.length} bytes")
    return shape, dtype, fortran, values


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _offers(names: list[str]) -> str:
    """What a zip offers a glob, for an error: its pickle files by file name, with how many folders hold each."""
    counts: dict[str, int] = {}
    for n in names:
        if n.lower().endswith(SUFFIXES):
            folder, _, base = n.rpartition("/")
            pattern = ("*/" if folder else "") + base
            counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    more = f", ... ({len(shown) - 30} more)" if len(shown) > 30 else ""
    return ", ".join(shown[:30]) + more or f"no member named {' or '.join('*' + s for s in SUFFIXES)}"


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says which pickles the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip's pickle files, by file name with the number of members of that name: "
                         f"{_offers(io.list(container))}") from e


class _File:
    """One pickled 2-D array: its stream read (and checked) at once, its rows when asked. Read by range where
    `io.open` can (a stored zip member, a plain url), otherwise staged whole with `io.fetch` (a deflated member,
    a server without Range)."""

    def __init__(self, io: IO, url: str):
        self._io, self.url = io, url
        self._path: Path | None = None
        try:
            with self._open() as fh:
                self._stream(fh)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self._open() as fh:
                self._stream(fh)

    @property
    def staged(self) -> bool:
        return self._path is not None

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)

    def _stream(self, fh: BinaryIO) -> None:
        try:
            shape, self.stored, self.fortran, values = _array(_load(fh))
        except (ValueError, IndexError, KeyError) as e:     # IndexError, KeyError: a stack or memo entry not there
            why = str(e) if isinstance(e, ValueError) else "its opcodes use a value that was never put there"
            raise ValueError(f"{self.url} is not the pickle of a NumPy array that this snippet reads: {why}. "
                             "Nothing is unpickled, and any stream but a plain bool, integer or float array is "
                             "refused") from None
        self.shape, self._offset = shape, values.offset
        self.dtype = self.stored.newbyteorder("=")          # values unchanged; a big-endian file is byte-swapped
        self.holds = f"{self.stored.name} {self.shape}"
        if len(shape) != 2 or 0 in shape:
            raise ValueError(f"{self.url} holds a {self.holds} array; this snippet reads 2-D (y, x) arrays, one "
                             "file per z plane")

    def values(self, first: int, count: int) -> np.ndarray:
        """`count` values from the `first` one on, in the file's order and the native byte order."""
        size = self.stored.itemsize
        with self._open() as fh:
            fh.seek(self._offset + first * size)
            data = fh.read(count * size)
        if len(data) != count * size:
            raise ValueError(f"{self.url}: the file ends before its {self.holds} array is complete")
        return np.frombuffer(data, self.stored).astype(self.dtype, copy=False)


class _Planes:
    """One pickled array per z plane. The last file opened is kept, so the patches of one plane open it once."""
    axes = "zyx"
    voxel_size_nm = None        # a pickled array is its values and nothing else: no calibration

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        first = _File(io, urls[0])
        self._last: tuple[int, _File] = (0, first)
        self._whole: tuple[int, np.ndarray] | None = None       # the last Fortran-ordered plane, read whole
        self._plane = first.shape
        self.shape = (len(urls), *first.shape)
        self.dtype = first.dtype
        # a C-ordered file read by range costs the rows asked for; a staged file (a deflated member) or a
        # Fortran-ordered one costs the file, which is the plane
        self.access = "plane" if first.staged or first.fortran else "chunk"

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
        """File k, its stream checked against the first file's."""
        if self._last[0] == k:
            return self._last[1]
        f = _File(self._io, self._urls[k])
        if f.shape != self._plane or f.dtype != self.dtype:
            raise ValueError(f"{f.url} holds a {f.dtype.name} {f.shape} array (y, x), but the planes of this array "
                             f"are {self.dtype.name} {self._plane}, as its first file {self._urls[0]} is; an array "
                             "has one shape and dtype, so bind files that differ as another array, with urls or "
                             "globs that leave them out here")
        self._last = (k, f)
        return f

    def _read(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k at [y, x]: the rows the region covers of a C-ordered file, a Fortran-ordered file whole."""
        f = self._file(k)
        height, width = self._plane
        if f.fortran:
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


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls)
