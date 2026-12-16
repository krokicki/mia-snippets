"""PNG images of differing height and width in a zip and the Cellpose `_seg.npy` beside each, one image per z
plane on a canvas: the images (`zyx`, or `zcyx` for RGB files), or with `params.masks` the `masks` of their
`_seg.npy` files (instance ids, 0 background) on the same planes.

A plane is an image that `params.images` chooses and that has a `<image name without extension>_seg.npy` beside
it, as Cellpose names the file it saves for an image. An image without one is not annotated and is left out of
both arrays, so raw and label have the same planes in the same order (sorted by member name).

An array has one shape, so every plane is a canvas: `params.canvas`, or the largest height and the largest width
among the planes' images. A file's pixels sit unchanged in the centre of its plane, at row (height - h) // 2 and
column (width - w) // 2, and the rest of the plane is 0. Nothing is cropped or resampled.

A `_seg.npy` is what `np.save` writes for a dict: a `.npy` file whose dtype is object, and after the header a
pickle stream of the dict. Loading it means `allow_pickle`, which runs whatever the stream names. Nothing is
unpickled here. The stream is walked opcode by opcode (`_walk`) into inert stand-ins: a global is a pair of names
that is never imported, a call is a record of what would have been called and is never made, and a bytes value is
its position and length, skipped. In that picture a numpy array is the call `numpy.core.multiarray._reconstruct`
(`numpy._core` since numpy 2) and the state that follows it: shape, dtype, order and the bytes of its values. The
walk stops as soon as the array under `masks` is complete, so the `flows` that follow it in a file the Cellpose
GUI saved (most of the file) are neither fetched nor inflated; the masks' bytes are then read by position.

`open_array` reads each zip's directory and the PNG header (IHDR) of every plane's image, and with `masks` walks
the first plane's `_seg.npy`, which gives the dtype. `read` decodes the files of the planes it is asked for, and
none for a region that lies on the fill.
"""
import re
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from io import BufferedReader, BytesIO, RawIOBase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

KEY = "masks"               # the key of a _seg.npy's dict that is read: Cellpose's instance ids
SEG = "_seg.npy"            # what Cellpose appends to an image's name without extension
SHOWN = 30                  # folders, names or keys listed in an error before it is cut

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8) and its IHDR chunk up to the interlace byte
INFLATE = 4096              # compressed bytes of a deflated member read to inflate its first HEAD bytes
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # headers closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
COLOURS = {0: 1, 2: 3}      # the samples of the types this snippet reads

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of .npy header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
BLOCK = 1 << 16             # bytes inflated at once while a stream is walked
MAX_LINE = 256              # bytes of a module or attribute name in a GLOBAL opcode
PROTOCOLS = (3, 4)          # what np.save writes under Python 3 (2 under Python 2, never 5)
RECONSTRUCT = (("numpy.core.multiarray", "_reconstruct"), ("numpy._core.multiarray", "_reconstruct"))
DTYPE = ("numpy", "dtype")
NUMERIC = re.compile(r"[biuf][0-9]{1,2}")       # a dtype's description as pickled: kind and bytes, e.g. u2
# opcodes that are known and not walked: what they are, for the error
REFUSED = {0x50: "PERSID", 0x51: "BINPERSID", 0x82: "EXT1", 0x83: "EXT2", 0x84: "EXT4", 0x69: "INST", 0x6f: "OBJ",
           0x97: "NEXT_BUFFER", 0x98: "READONLY_BUFFER", 0x46: "FLOAT", 0x49: "INT", 0x4c: "LONG", 0x53: "STRING",
           0x54: "BINSTRING", 0x55: "SHORT_BINSTRING", 0x56: "UNICODE", 0x64: "DICT", 0x6c: "LIST", 0x67: "GET",
           0x70: "PUT"}


# ---- the zip and its PNG headers

@dataclass(frozen=True)
class _Pair:
    """One plane: an image and the _seg.npy beside it, with what the image's PNG header says."""
    zip: ZipFile
    url: str                    # of the zip
    image: str                  # member names
    seg: str
    height: int
    width: int
    depth: int                  # bits per sample
    kind: int                   # IHDR colour type


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read through: by range when it can be (in the 1 MiB blocks `io`
    keeps), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        try:
            f = io.open(url)
            if isinstance(f, RawIOBase):    # zipfile reads a member in many small pieces; one buffer serves a run
                f = BufferedReader(f, 1 << 20)
            return ZipFile(f), f
        except NeedsFetch:      # from io.open, or from the first read (the directory) of a server without Range
            f = open(io.fetch(url), "rb")
            return ZipFile(f), f
    except BadZipFile:
        raise ValueError(f"{url} is not a zip. A url names the zip that holds the images and their _seg.npy "
                         "files; the pattern of the images inside it goes in params.images, e.g. "
                         "'train/*.png'") from None


def _hidden(name: str) -> bool:
    """A member that macOS's Archive Utility adds (`__MACOSX/<folder>/._<name>`, `.DS_Store`): not a data file."""
    parts = name.split("/")
    return "__MACOSX" in parts[:-1] or parts[-1].startswith("._") or parts[-1] == ".DS_Store"


def _folders(names: list[str]) -> str:
    """What a zip offers params.images: its folders with the files directly in each, and how many of them are
    PNGs and how many _seg.npy files."""
    count: dict[str, list[int]] = {}
    for n in names:
        folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
        c = count.setdefault(folder, [0, 0, 0])
        c[0] += 1
        c[1] += n.lower().endswith(".png")
        c[2] += n.endswith(SEG)
    shown = [f"{folder} ({c[0]} files: {c[1]} .png, {c[2]} {SEG})" for folder, c in sorted(count.items())]
    return ", ".join(shown[:SHOWN]) + (f", ... ({len(shown)} folders)" if len(shown) > SHOWN else "") or "no file"


def _seg_name(image: str) -> str:
    """The name Cellpose saves an image's segmentation under: the image's name without its extension, `_seg.npy`
    appended (`a/b/103071_inverted.png` -> `a/b/103071_inverted_seg.npy`)."""
    folder, slash, base = image.rpartition("/")
    stem, dot, _ = base.rpartition(".")
    return f"{folder}{slash}{stem if dot and stem else base}{SEG}"


def _head(at: Callable[[int, int], bytes], info: ZipInfo, name: str) -> bytes:
    """The first HEAD bytes of a member's data, inflated if need be; `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == ZIP_STORED:
        return at(data, min(HEAD, info.compress_size))
    if info.compress_type == ZIP_DEFLATED:
        try:
            return zlib.decompressobj(-15).decompress(at(data, min(INFLATE, info.compress_size)), HEAD)
        except zlib.error as e:
            raise ValueError(f"{name}: the zip member does not inflate: {e}") from None
    raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")


def _heads(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The first HEAD bytes of each member's data. Members that lie close together in the zip are read in one piece
    (io reads in 1 MiB blocks whatever is asked, and a request for a long run is cheaper than one per member)."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + (HEAD if i.compress_type == ZIP_STORED else INFLATE)
            for i in infos}
    heads: dict[int, bytes] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            heads[id(info)] = _head(at, info, f"{url}::{info.filename}")
        k = j
    return [heads[id(i)] for i in infos]


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the start of a PNG that this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (it starts {head[:8]!r}); params.images chooses the images, so "
                         "narrow it to the PNGs, e.g. '<folder>/*.png'")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in COLOURS or depth not in (8, 16) or not (height and width):
        raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG of {height}x{width}; "
                         "this snippet reads 8 and 16 bit grey and RGB PNGs (a palette file's pixels are indices "
                         "into a colour table, an alpha sample is not an intensity, and the decoder rescales 1, 2 "
                         "and 4 bit values)")
    return height, width, depth, kind


def _offers(pairs: list[_Pair]) -> str:
    """What the planes' images are, for an error: their heights and widths, the smallest canvas that holds them
    all, and how many there are of each bit depth and colour type."""
    hs, ws = [p.height for p in pairs], [p.width for p in pairs]
    first: dict[tuple[int, int], str] = {}
    count: dict[tuple[int, int], int] = {}
    for p in pairs:
        first.setdefault((p.depth, p.kind), p.image)
        count[p.depth, p.kind] = count.get((p.depth, p.kind), 0) + 1
    types = [f"{n} {depth} bit {KINDS[kind]} (the first is {first[depth, kind]})"
             for (depth, kind), n in sorted(count.items())]
    return (f"the {len(pairs)} images are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide (the "
            f"smallest canvas that holds them all is [{max(hs)}, {max(ws)}], height then width); by PNG type they "
            f"are {', '.join(types)}")


# ---- a _seg.npy, walked without unpickling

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
    """A bytes value of a stream: where it is in the file. Not kept while walking."""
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


Built = Callable[[list[object], list[list[object]]], object]      # (stack, marks) -> what the walk stops with


class _Stream:
    """A zip member's data read front to back, as zipfile inflates it; a skip inflates and drops."""

    def __init__(self, fh: BinaryIO, name: str, size: int):
        self._fh, self._name, self.size = fh, name, size
        self.pos = 0
        self._buf, self._lo = b"", 0        # inflated and not yet taken: _buf[_lo:]

    def _ends(self, n: int) -> ValueError:
        return ValueError(f"{self._name}: the file ends at byte {self.size}, inside the {n} bytes that a value at "
                          f"byte {self.pos} claims; it is cut short or not a pickle stream")

    def _inflate(self, n: int) -> bytes:
        try:
            return self._fh.read(n)
        except (BadZipFile, zlib.error) as e:
            raise ValueError(f"{self._name}: the zip member does not inflate: {e}") from None

    def read(self, n: int) -> bytes:
        if n < 0 or self.pos + n > self.size:
            raise self._ends(n)
        if len(self._buf) - self._lo < n:
            self._buf, self._lo = self._buf[self._lo:], 0
            while len(self._buf) < n:
                data = self._inflate(max(n - len(self._buf), BLOCK))
                if not data:
                    raise self._ends(n)
                self._buf += data
        self._lo += n
        self.pos += n
        return self._buf[self._lo - n:self._lo]

    def skip(self, n: int) -> None:
        if n < 0 or self.pos + n > self.size:
            raise self._ends(n)
        left = n - min(n, len(self._buf) - self._lo)
        self._lo += n - left
        while left:
            data = self._inflate(min(left, 1 << 20))
            if not data:
                raise self._ends(n)
            left -= len(data)
        self.pos += n

    def line(self) -> str:
        """Text up to a newline (the two names of a GLOBAL opcode)."""
        out = bytearray()
        while (ch := self.read(1)) != b"\n":
            out += ch
            if len(out) > MAX_LINE:
                raise ValueError(f"{self._name}: a name of more than {MAX_LINE} bytes in the pickle stream at "
                                 f"byte {self.pos - len(out)}")
        return out.decode("utf-8", "replace")


def _walk(r: _Stream, name: str, built: Built) -> tuple[object, bool]:
    """The value the pickle stream at `r` describes, as plain values and the stand-ins above, and True. This is
    the pickle machine (stack, marks, memo) with every opcode that would import, call or set state replaced by
    one that records it, and every bytes value skipped. After each BUILD, which is how an array ends,
    `built(stack, marks)` sees the machine; when it returns something, the walk stops there and gives that and
    False."""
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
        raise ValueError(f"{name}: after the .npy header come the bytes {head!r}, not the start of a pickle "
                         "stream of protocol 3 or 4, which np.save writes under Python 3 (protocol 2, of Python "
                         "2, and protocol 5 keep an array's bytes in other ways and are not read)")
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
                attr = stack.pop()
                module = stack.pop()
                if not (isinstance(module, str) and isinstance(attr, str)):
                    raise TypeError("a global whose names are not strings")
                stack.append(_Global(module, attr))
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
                if (hit := built(stack, marks)) is not None:
                    return hit, False
            else:
                what = f" ({REFUSED[op]})" if op in REFUSED else ""
                raise ValueError(f"{name}: pickle opcode {op:#04x}{what} at byte {at} is not read here: this "
                                 "snippet walks what np.save writes for a dict of arrays, lists, strings and "
                                 "numbers, by pickle protocol 3 or 4")
        except (IndexError, KeyError, TypeError, UnicodeDecodeError) as e:
            raise ValueError(f"{name}: the pickle stream is damaged at byte {at} (opcode {op:#04x}): "
                             f"{type(e).__name__}: {e}") from None
    if len(stack) != 1 or marks:
        raise ValueError(f"{name}: the pickle stream ends at byte {r.pos} with {len(stack)} values, not one")
    return stack[0], True


@dataclass(frozen=True)
class _Stored:
    """A numpy array as a stream holds it: the arguments of its dtype and the state of its `_reconstruct`."""
    descr: str                  # the dtype's kind and bytes, e.g. 'u2', 'O8'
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


@dataclass(frozen=True)
class _Layout:
    """Where the values of a file's masks are in its (inflated) data."""
    offset: int
    shape: tuple[int, int]
    stored: np.dtype
    fortran: bool


def _layout(v: object) -> _Layout | str:
    """Where the values of `v` lie when it is a 2-D integer array of the stream, else why it is not one."""
    a = _stored(v)
    if a is None or not a.numeric or len(a.shape) != 2 or 0 in a.shape:
        return f"holds {_what(v)}, not a 2-D (y, x) integer array"
    try:
        stored = np.dtype(a.descr)
    except TypeError:
        return f"has the dtype {_cut(a.descr)!r}, which numpy does not know"
    if stored.kind not in "iu":
        return f"holds {a.what}, not a 2-D (y, x) integer array of instance ids"
    if a.order in "<>":
        stored = stored.newbyteorder(a.order)
    height, width = a.shape
    if not isinstance(a.data, _Blob) or a.data.length != height * width * stored.itemsize:
        return (f"says {a.what} but its values are {_what(a.data)}, not the {height * width * stored.itemsize} "
                "bytes of that array")
    return _Layout(a.data.offset, (height, width), stored, a.fortran)


def _header(r: _Stream, name: str) -> None:
    """Read the .npy header at the start of `r`, leaving `r` at the pickle stream of an object array."""
    if r.size < 10:
        raise ValueError(f"{name} is not a .npy file: it is {r.size} bytes long")
    head = r.read(8)
    if head[:6] != NPY:
        raise ValueError(f"{name} is not a .npy file: it starts {head!r}")
    version = (head[6], head[7])
    if version not in HEADERS:
        raise ValueError(f"{name}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, 2.0 and "
                         "3.0")
    size = r.read(2 if version == (1, 0) else 4)
    length = int.from_bytes(size, "little")
    if length > MAX_HEADER:
        raise ValueError(f"{name}: its .npy header says it is {length} bytes long; more than {MAX_HEADER} is not "
                         "read")
    try:
        shape, _, stored = HEADERS[version](BytesIO(size + r.read(length)))
    except Exception as e:      # a damaged header, a dtype description numpy does not take
        raise ValueError(f"{name}: its .npy header does not parse: {type(e).__name__}: {e}") from None
    if stored != np.dtype(object):
        raise ValueError(f"{name}: a plain .npy array ({stored} {tuple(shape)}), not a pickled dict as Cellpose's "
                         f"{SEG} is; this snippet reads the {KEY!r} of such a dict")


def _in_dict(stack: list[object], marks: list[list[object]]) -> bool:
    """Whether the walk stands among the items of the dict that `np.save(name, {...})` wrote, a value just
    completed: under the first MARK the call that rebuilds the outer (0-d, object) array, under the second its
    state so far (version, shape, dtype, order, the list of its values, still empty, and the dict, still empty),
    and above it the dict's keys and values, of which pickle sets none before the last (SETITEMS)."""
    if len(marks) != 2 or not stack or len(stack) % 2:
        return False
    outer, state = marks
    return (len(outer) == 1 and _named(outer[0], RECONSTRUCT) and outer[0].state is None and len(state) == 6
            and isinstance(state[4], list) and not state[4] and isinstance(state[5], _Dict) and not state[5].items)


def _find(z: ZipFile, member: str, name: str) -> _Layout:
    """Walk the _seg.npy `member` up to the 2-D integer array under KEY of the dict it holds, and say where that
    array's values lie. A file whose array is not found on the way is walked to its end, and the error says what
    its dict holds."""
    def built(stack: list[object], marks: list[list[object]]) -> object:
        if not _in_dict(stack, marks) or stack[-2] != KEY:
            return None
        at = _layout(stack[-1])
        return at if isinstance(at, _Layout) else None      # anything else: walk on, for the error at the end

    info = z.getinfo(member)
    with z.open(info) as fh:
        r = _Stream(fh, name, info.file_size)
        _header(r, name)
        value, whole = _walk(r, name, built)
    if not whole:
        return value
    outer = _stored(value)
    if outer is None or not outer.descr.startswith("O") or not isinstance(outer.data, list):
        raise ValueError(f"{name}: its pickle stream does not hold the object array that the .npy header promises")
    if len(outer.data) != 1 or not isinstance(outer.data[0], _Dict):
        held = ", ".join(_what(v) for v in outer.data[:5]) + (", ..." if len(outer.data) > 5 else "")
        raise ValueError(f"{name}: an object array of {len(outer.data)} value(s) ({held or 'none'}); a Cellpose "
                         f"{SEG} holds one dict")
    entries = {k: v for k, v in outer.data[0].items if isinstance(k, str)}     # a key set twice keeps the last
    keys = list(entries)
    holds = ", ".join(f"{_cut(k)!r} ({_what(entries[k])})" for k in keys[:SHOWN]) or "no key"
    holds += f", ... ({len(keys) - SHOWN} more)" if len(keys) > SHOWN else ""
    if KEY not in entries:
        raise ValueError(f"{name}: no key {KEY!r} in the dict of this file, so it is not a Cellpose {SEG} with "
                         f"instance ids; it holds: {holds}")
    at = _layout(entries[KEY])
    if not isinstance(at, _Layout):
        raise ValueError(f"{name}: key {KEY!r} {at}; the file holds: {holds}. This snippet reads the (y, x) "
                         f"instance ids a 2-D Cellpose run saves under {KEY!r}")
    return at


# ---- the arrays

class _Canvas:
    """One file per z plane, each in the centre of a canvas of 0. A file is decoded when a region that meets it
    is read; the last one decoded is kept, so the patches and c planes of one file cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the file costs decoding it
    voxel_size_nm = None        # neither file states a pixel size (a PNG's pHYs is a print size)

    def __init__(self, planes: list[_Pair], canvas: tuple[int, int], nc: int, dtype: np.dtype):
        self._planes, self._canvas, self._nc = planes, canvas, nc
        self.axes = "zcyx" if nc > 1 else "zyx"
        self.shape = (len(planes), *((nc,) if nc > 1 else ()), *canvas)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], idx)    # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region `idx` (([c,] y, x)) of plane k: file k's pixels where the region meets them, 0 elsewhere."""
        (H, W), h, w = self._canvas, self._planes[k].height, self._planes[k].width
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[idx[-2]], np.arange(W)[idx[-1]]       # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.zeros((self._nc, len(rows), len(cols)), self.dtype)
        if on_y.any() and on_x.any():
            if self._last is None or self._last[0] != k:
                self._last = (k, self._decode(k))
            out[:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)[None, :]] = \
                self._last[1][:, (rows[on_y] - top)[:, None], (cols[on_x] - left)[None, :]]
        out = out[:, 0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]
        return out[idx[0]] if self._nc > 1 else out[0]

    def _decode(self, k: int) -> np.ndarray:
        """File k of this array as (C, h, w) of the array's dtype, h and w being its image's."""
        raise NotImplementedError


class _Images(_Canvas):
    """The images: grey files as zyx, RGB files as zcyx."""

    def __init__(self, planes: list[_Pair], canvas: tuple[int, int]):
        dtype = np.dtype("uint8" if planes[0].depth == 8 else "uint16")
        super().__init__(planes, canvas, COLOURS[planes[0].kind], dtype)

    def _decode(self, k: int) -> np.ndarray:
        p = self._planes[k]
        name = f"{p.url}::{p.image}"
        try:
            data = p.zip.read(p.image)      # zipfile inflates the member and checks its CRC
            a = np.asarray(imagecodecs.png_decode(data))
        except (BadZipFile, zlib.error) as e:
            raise ValueError(f"{name}: the zip member does not inflate: {e}") from None
        except imagecodecs.PngError as e:
            raise ValueError(f"{name}: the PNG does not decode: {e}") from None
        # a file that names a transparent colour (tRNS) decodes with an alpha sample its header does not announce
        if a.shape != (p.height, p.width, *((self._nc,) if self._nc > 1 else ())) or a.dtype != self.dtype:
            raise ValueError(f"{name}: a {p.depth} bit {KINDS[p.kind]} PNG of {p.height}x{p.width} decoded to "
                             f"{a.dtype} {a.shape}, which is not what its header says (a transparent colour, "
                             "tRNS, adds an alpha sample; such a file is not read)")
        return np.ascontiguousarray(np.moveaxis(a.reshape(p.height, p.width, self._nc), 2, 0))


class _Masks(_Canvas):
    """The `masks` of each image's _seg.npy, as zyx on the images' planes."""

    def __init__(self, planes: list[_Pair], canvas: tuple[int, int]):
        self._found = {0: self._layout(planes[0])}      # the first file is walked at open: it gives the dtype
        super().__init__(planes, canvas, 1, self._found[0].stored.newbyteorder("="))

    @staticmethod
    def _layout(p: _Pair) -> _Layout:
        name = f"{p.url}::{p.seg}"
        at = _find(p.zip, p.seg, name)
        if at.shape != (p.height, p.width):
            raise ValueError(f"{name}: its {KEY!r} are {at.shape[0]}x{at.shape[1]} (height x width), but its image "
                             f"{p.image} is {p.height}x{p.width}; they are not on one grid, and nothing is "
                             "resampled")
        return at

    def _decode(self, k: int) -> np.ndarray:
        p = self._planes[k]
        name = f"{p.url}::{p.seg}"
        at = self._found.get(k) or self._layout(p)
        self._found[k] = at
        count = at.shape[0] * at.shape[1] * at.stored.itemsize
        info = p.zip.getinfo(p.seg)
        with p.zip.open(info) as fh:        # inflated up to the end of the masks, no further
            r = _Stream(fh, name, info.file_size)
            r.skip(at.offset)
            a = np.frombuffer(r.read(count), at.stored).reshape(at.shape, order="F" if at.fortran else "C")
        if a.dtype != self.dtype:           # a file that keeps its ids in another integer type than the first's
            lo, hi, fits = int(a.min()), int(a.max()), np.iinfo(self.dtype)
            if lo < fits.min or hi > fits.max:
                raise ValueError(f"{name}: its {KEY!r} are {at.stored} with values {lo}..{hi}, which the array's "
                                 f"dtype {self.dtype} (that of the first plane's file, "
                                 f"{self._planes[0].seg}) does not hold; the values are never changed, so this "
                                 "file cannot be a plane of this array. Narrow params.images to leave its image "
                                 "out (in the raw's params too)")
        return np.ascontiguousarray(a, self.dtype)[None]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images, masks, canvas, count = p.get("images"), p.get("masks", False), p.get("canvas"), p.get("count")
    if images is not None and (not isinstance(images, str) or not images):
        raise ValueError(f"params.images must be a member name pattern such as 'train/*.png', got {images!r}")
    if not isinstance(masks, bool):
        raise ValueError(f"params.masks must be true (the array is the {KEY!r} of the images' {SEG} files) or "
                         f"absent (the array is the images), got {masks!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    pairs: list[_Pair] = []
    chosen, alone = 0, []       # the images params.images chooses, and those of them without a _seg.npy
    for url in urls:
        z, f = _open_zip(url, io)
        names = [n for n in z.namelist() if not n.endswith("/") and not _hidden(n)]
        if images is None:
            raise ValueError("params.images is required: the member name pattern of the images, such as "
                             f"'train/*.png' (their {SEG} files are found by name); {url} has {_folders(names)}")
        match = sorted(n for n in names if fnmatchcase(n, images))
        if not match:
            raise ValueError(f"no member of {url} matches params.images {images!r}; the zip has "
                             f"{_folders(names)}")
        segs = [n for n in match if n.endswith(SEG)]
        if segs:
            raise ValueError(f"params.images {images!r} matches {len(segs)} {SEG} files of {url}, e.g. {segs[0]}. "
                             f"It chooses the images, and each image's {SEG} is found by its name: narrow it to "
                             "the PNGs, e.g. '<folder>/*.png'")
        have = set(names)
        both = [n for n in match if _seg_name(n) in have]
        chosen += len(match)
        alone += [f"{url}::{n}" for n in match if _seg_name(n) not in have]
        heads = _heads(f, [z.getinfo(n) for n in both], url)
        pairs += [_Pair(z, url, n, _seg_name(n), *_ihdr(head, f"{url}::{n}")) for n, head in zip(both, heads)]

    without = (f"; {len(alone)} of them have no {SEG} beside them and are left out: "
               f"{', '.join(alone[:SHOWN])}{', ...' if len(alone) > SHOWN else ''}") if alone else ""
    if not pairs:
        raise ValueError(f"params.images {images!r} chooses {chosen} files, and none has a {SEG} beside it (for "
                         f"{alone[0]} that would be {_seg_name(alone[0].rpartition('::')[2])}). A plane is an "
                         "image with the file Cellpose saves under the image's name without extension, "
                         f"'{SEG}' appended")
    if count is not None and count != len(pairs):
        raise ValueError(f"params.count is {count}, but the array has {len(pairs)} planes: params.images "
                         f"{images!r} chooses {chosen} files{without}. The first plane is {pairs[0].image}, the "
                         f"last {pairs[-1].image}")
    if len({(q.depth, COLOURS[q.kind]) for q in pairs}) > 1:
        raise ValueError(f"the images that params.images {images!r} chooses are not of one bit depth and colour "
                         f"type, and an array has one dtype and one number of channels: {_offers(pairs)}. Each "
                         "kind is an array of its own: narrow params.images")
    smallest = [max(q.height for q in pairs), max(q.width for q in pairs)]
    H, W = canvas or smallest
    if H < smallest[0] or W < smallest[1]:
        larger = [q for q in pairs if q.height > H or q.width > W]
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].url}::{larger[0].image} ({larger[0].height}x{larger[0].width}); "
                         f"{_offers(pairs)}. Nothing is cropped: give a canvas that holds them, or none (the "
                         "smallest is then used)")
    return _Masks(pairs, (H, W)) if masks else _Images(pairs, (H, W))
