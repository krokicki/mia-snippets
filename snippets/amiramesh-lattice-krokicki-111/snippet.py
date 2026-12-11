"""One uniform lattice of an Amira / Avizo AmiraMesh file (.am: an image volume or a label field), from a zip
member or a plain URL, as zyx.

The file is a text header followed by one binary data stream:

    # Avizo BINARY-LITTLE-ENDIAN 2.1            (or "# AmiraMesh BINARY-LITTLE-ENDIAN 2.1", "# AmiraMesh 3D BINARY 2.0")
    define Lattice 1792 1792 480                 nx ny nz; x runs fastest in the stream, then y, then z
    Parameters { Materials { Exterior { ... } Extracellular_coccoliths { Id 7, ... } ... }, BoundingBox ..., ... }
    Lattice { byte Labels } @1(HxByteRLE,26657171)
    @1
    <26657171 bytes>

The stream is raw (nz * ny * nx values of the declared type) or, for bytes, HxByteRLE: runs of a count byte n and
its payload, n < 128 repeating the next byte n times and n >= 128 copying the next n - 128 bytes. An RLE stream has
no index, so the snippet makes one as it reads: the stream is scanned once, as far as the plane asked for, and the
stream offset where each plane begins is kept. A read then decodes the runs of its own planes only.

A label field's value is the position of its material in the header's Materials list, from 0 (the first, usually
Exterior). It is not the material's `Id` parameter, which Amira keeps for its own bookkeeping. `materials` selects
materials by name and renumbers them.
"""
import re
from bisect import bisect_left
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEADER_BLOCK = 1 << 20          # the header is read in blocks of this size until the data section's "@1" line
HEADER_MAX = 64 << 20
SCAN_BLOCK = 4 << 20            # an RLE stream is indexed in blocks of this size
RUN_MAX = 128                   # the longest run: a count byte and 127 literal bytes
LISTED = 300                    # materials named in an error

TYPES = {"byte": "u1", "short": "i2", "ushort": "u2", "int": "i4", "int32": "i4", "float": "f4", "double": "f8"}
UNIT_NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0,
           "\u00b5m": 1e3, "\u03bcm": 1e3, "um": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
           "micrometers": 1e3,
           "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6, "cm": 1e7, "m": 1e9,
           "\u00c5": 0.1, "\u212b": 0.1, "angstrom": 0.1, "angstroms": 0.1}

_MARKER = re.compile(rb"\n@(\d+)[ \t]*\r?\n")
_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[{},]|\n|#[^\n]*|[^\s{},"#]+')
_STREAM = re.compile(r"=?@(\d+)(?:\((\w+),(\d+)\))?")

Block = list[tuple[str, object]]    # a `{ ... }` of the header: (name, value) in file order, a value being the
                                    # words after the name or a nested Block


class _Lattice:
    def __init__(self, f: BinaryIO, fetched: bool, materials: object) -> None:
        self._f = f
        text, self._data = _header(f)
        define, params, streams = _statements(text)
        big = _byte_order(text)
        lattice = [s for s in streams if s["on"] == "Lattice"]
        if "Lattice" not in define or len(lattice) != 1 or len(streams) != 1:
            raise ValueError("this snippet reads an AmiraMesh file with one data stream on a uniform Lattice (an "
                             f"image volume or a label field); the file defines {_defined(define)} and declares "
                             f"{_declared(streams)}")
        stream = lattice[0]
        dims = define["Lattice"]
        if len(dims) not in (2, 3) or min(dims) < 1:
            raise ValueError(f"the file's Lattice has dimensions {dims}; this snippet reads 2 (nx ny) or 3 (nx ny nz)")
        if stream["type"] not in TYPES:
            raise ValueError(f"the Lattice stores {stream['type']} {stream['name']}; this snippet reads one value per "
                             f"voxel of type {', '.join(TYPES)}")
        self._stored = np.dtype(("<", ">")[big] + TYPES[stream["type"]])
        self.dtype: np.dtype = np.dtype(self._stored.newbyteorder("="))
        self._nx, self._ny = dims[0], dims[1]
        self._nz = dims[2] if len(dims) == 3 else 1
        self.axes: str = "zyx" if len(dims) == 3 else "yx"
        self.shape: tuple[int, ...] = (self._nz, self._ny, self._nx)[3 - len(dims):]
        self._rle = stream["encoding"] is not None
        if self._rle and (stream["encoding"] != "HxByteRLE" or self._stored.itemsize != 1):
            raise ValueError(f"the Lattice's stream is {stream['type']} data encoded as {stream['encoding']}; this "
                             "snippet reads raw streams and bytes encoded as HxByteRLE")
        self._size: int = stream["size"] or 0                     # of an encoded stream, in bytes
        # an RLE stream is read from its start to the plane asked for, so the file is its cheapest unit
        self.access: str = "file" if fetched or self._rle else "plane"
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(params, dims)
        self.materials: list[str] = [name for name, _ in _block(params, "Materials")]
        self._ids: list[str] = [_word(_block(body, "Id")) if isinstance(body, list) else ""
                                for _, body in _block(params, "Materials")]
        self._lut: np.ndarray | None = self._table(materials) if materials is not None else None
        # the index of an RLE stream: for each plane found so far, the stream offset of the run that holds the
        # plane's first voxel and how many of that run's voxels belong to the plane before
        self._starts: list[tuple[int, int]] = [(0, 0)]
        self._scanned: tuple[int, int] = (0, 0)                   # stream offset scanned to, voxels before it
        self._last: tuple[int, np.ndarray] | None = None          # the last plane decoded

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise KeyError(f"region names {sorted(unknown)}; the array's axes are {self.axes!r}")
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        zsel = region.get("z", slice(None)) if "z" in self.axes else 0
        if not isinstance(zsel, slice):
            return self._rows(range(self._nz)[zsel], ysel, xsel)
        planes = [self._rows(z, ysel, xsel) for z in range(self._nz)[zsel]]
        if planes:
            return np.stack(planes)
        return np.empty((0, *np.empty((self._ny, self._nx), bool)[ysel, xsel].shape), self.dtype)

    def _rows(self, z: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane z at (ysel, xsel), in the array's dtype and a buffer of its own."""
        if self._rle:
            block = self._plane(z)[ysel, xsel]
        else:
            first, count, within = _span(ysel, self._ny)
            n = count * self._nx * self._stored.itemsize
            self._f.seek(self._data + (z * self._ny + first) * self._nx * self._stored.itemsize)
            raw = self._f.read(n)
            if len(raw) != n:
                raise ValueError(f"the file ends inside plane {z} of its Lattice: {len(raw)} of the {n} bytes of rows "
                                 f"{first}..{first + count - 1} are there")
            block = np.frombuffer(raw, self._stored).reshape(count, self._nx)[within, xsel]
        block = np.array(block, dtype=self.dtype, order="C")
        return block if self._lut is None else self._renamed(block)

    def _renamed(self, block: np.ndarray) -> np.ndarray:
        if block.size and int(block.max()) >= len(self._lut):
            raise ValueError(f"the region holds the value {int(block.max())}, and the file lists {len(self._lut)} "
                             f"materials (values 0..{len(self._lut) - 1}): {self._offers()}")
        return self._lut[block]

    def _table(self, wanted: object) -> np.ndarray:
        """params.materials as a lookup table from stored value to returned id: the 1-based position of the entry
        that names the value's material, 0 for a material no entry names."""
        entries = [e if isinstance(e, (list, tuple)) else [e] for e in wanted] if isinstance(wanted, (list, tuple)) \
            else None
        if not entries or any(not e or not all(isinstance(n, str) for n in e) for e in entries):
            raise ValueError(f"params.materials {wanted!r} is not a list of material names (an entry may be a list "
                             f"of names that share one id); {self._offers()}")
        if self.dtype.kind not in "iu":
            raise ValueError(f"params.materials is for a label field; the Lattice stores {self.dtype} values")
        if not self.materials:
            raise ValueError("params.materials is set, and the file's header has no Materials")
        if len(set(self.materials)) != len(self.materials):
            raise ValueError(f"the file names a material twice, so a name does not say which value is meant; "
                             f"{self._offers()}")
        if len(entries) > np.iinfo(self.dtype).max:
            raise ValueError(f"params.materials has {len(entries)} entries, more ids than {self.dtype} holds")
        lut = np.zeros(len(self.materials), self.dtype)
        named: set[str] = set()
        for i, entry in enumerate(entries, 1):
            for name in entry:
                if name not in self.materials or name in named:
                    raise ValueError(f"params.materials names {name!r}, which is "
                                     f"{'named twice' if name in named else 'not a material of the file'}; "
                                     f"{self._offers()}")
                named.add(name)
                lut[self.materials.index(name)] = i
        return lut

    def _offers(self) -> str:
        """The file's materials by the value the Lattice stores for each."""
        shown = [f"{v} {name}" + (f" (Id {i})" if i else "")
                 for v, (name, i) in enumerate(zip(self.materials, self._ids))][:LISTED]
        more = f", ... ({len(self.materials) - LISTED} more)" if len(self.materials) > LISTED else ""
        return ("the file's materials, by the value stored for each (its position in the header's Materials; Id "
                f"is not the stored value): {', '.join(shown)}{more}")

    # ---- HxByteRLE -------------------------------------------------------------------------------------------

    def _stream(self, offset: int, n: int) -> np.ndarray:
        n = max(0, min(n, self._size - offset))
        self._f.seek(self._data + offset)
        raw = self._f.read(n)
        if len(raw) != n:
            raise ValueError(f"the file ends inside its HxByteRLE stream: the header declares {self._size} bytes "
                             f"and {offset + len(raw)} are there")
        return np.frombuffer(raw, np.uint8)

    def _index(self, plane: int) -> None:
        """Scan the stream forward until the start of `plane` is known."""
        per_plane = self._ny * self._nx
        offset, before = self._scanned
        while len(self._starts) <= plane:
            buf = self._stream(offset, SCAN_BLOCK)
            at, counts, _, used = _runs(buf)
            if not used:
                raise ValueError(f"the HxByteRLE stream ends after {before} voxels ({before // per_plane} planes "
                                 f"of {self._ny} x {self._nx}); the Lattice has {self._nz} planes")
            ends = before + np.cumsum(counts)
            while len(self._starts) * per_plane < int(ends[-1]):       # every plane that begins in this block
                first = len(self._starts) * per_plane                  # the plane's first voxel
                run = int(np.searchsorted(ends, first, side="right"))  # the first run that ends after it
                self._starts.append((offset + int(at[run]), first - (int(ends[run]) - int(counts[run]))))
            offset, before = offset + used, int(ends[-1])
            self._scanned = (offset, before)

    def _plane(self, z: int) -> np.ndarray:
        """Plane z of an RLE stream, decoded from the runs that hold it and no others."""
        if self._last is not None and self._last[0] == z:
            return self._last[1]
        per_plane = self._ny * self._nx
        if z + 1 < self._nz:
            self._index(z + 1)
            end = self._starts[z + 1][0] + RUN_MAX      # the next plane's first run may begin in this plane
        else:
            self._index(z)
            end = self._size
        start, skip = self._starts[z]
        buf = self._stream(start, end - start)
        at, counts, literal, _ = _runs(buf)
        values = _decode(buf, at, counts, literal)[skip:skip + per_plane]
        if values.size != per_plane:
            raise ValueError(f"the HxByteRLE stream ends inside plane {z}: {values.size} of its {per_plane} voxels "
                             "are there")
        plane = values.reshape(self._ny, self._nx)
        self._last = (z, plane)
        return plane


def _runs(buf: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """The complete runs of an HxByteRLE buffer that begins at a run: the position of each run's count byte, the
    voxels it decodes to, whether it is a literal run, and the bytes the runs take together.

    Repeat runs are two bytes each, so between two literal runs the count bytes sit at every second position;
    the only step taken one at a time is from one literal run to the next."""
    size = len(buf)
    high = np.flatnonzero(buf >= 128)
    literals = (high[high % 2 == 0].tolist(), high[high % 2 == 1].tolist())   # by the parity of their position
    is_count = np.zeros(size, bool)
    p = 0
    while p < size:
        same = literals[p & 1]
        k = bisect_left(same, p)
        q = same[k] if k < len(same) else size - (size - p) % 2     # the next literal run, or the last whole pair
        is_count[p:q:2] = True
        p = q
        if q >= size or q + 1 + (int(buf[q]) & 127) > size:
            break
        is_count[q] = True
        p = q + 1 + (int(buf[q]) & 127)
    at = np.flatnonzero(is_count)
    head = buf[at]
    return at, (head & 127).astype(np.int64), head >= 128, p


def _decode(buf: np.ndarray, at: np.ndarray, counts: np.ndarray, literal: np.ndarray) -> np.ndarray:
    """The voxels of the runs `_runs` found."""
    if not at.size:
        return np.empty(0, np.uint8)
    out = np.repeat(buf[np.minimum(at + 1, len(buf) - 1)], counts)     # right for the repeat runs
    if literal.any():
        n, source, target = counts[literal], at[literal] + 1, (np.cumsum(counts) - counts)[literal]
        step = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        out[np.repeat(target, n) + step] = buf[np.repeat(source, n) + step]
    return out


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """One axis selection as the rows to read (the first and how many) and the selection within them."""
    if not isinstance(sel, slice):
        return range(n)[sel], 1, 0      # IndexError when out of range, like numpy
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    low, top = min(r[0], r[-1]), max(r[0], r[-1])
    return low, top - low + 1, slice(r[0] - low, top - low + 1 if r.step > 0 else None, r.step)


# ---- header ------------------------------------------------------------------------------------------------------

def _header(f: BinaryIO) -> tuple[str, int]:
    """The header's text and the file offset of the first data stream (the byte after its "@1" line)."""
    head = b""
    while True:
        f.seek(len(head))
        block = f.read(HEADER_BLOCK)
        searched = max(0, len(head) - 16)
        head += block
        if not head.startswith((b"# AmiraMesh", b"# Avizo")):
            raise ValueError(f"not an AmiraMesh file: it starts with {head[:24]!r}, and an AmiraMesh file with "
                             "'# AmiraMesh' or '# Avizo'")
        found = _MARKER.search(head, searched)
        if found:
            raw = head[:found.start()]
            try:
                return raw.decode("utf-8"), found.end()
            except UnicodeDecodeError:
                return raw.decode("latin-1"), found.end()
        if not block or len(head) > HEADER_MAX:
            raise ValueError(f"no data section ('@1' on a line of its own) in the first {len(head)} bytes of the "
                             f"file; its first line is {head.splitlines()[0][:80] if head else b''!r}. This snippet "
                             "reads binary AmiraMesh files")


def _byte_order(text: str) -> bool:
    """Whether the file is big-endian, from its first line. Anything but a binary AmiraMesh is refused."""
    first = text.split("\n", 1)[0].strip()
    words = first.split()
    if "BINARY-LITTLE-ENDIAN" in words:
        return False
    if "BINARY" in words:
        return True
    raise ValueError(f"the file's first line is {first[:80]!r}; this snippet reads binary AmiraMesh files "
                     "('# AmiraMesh BINARY-LITTLE-ENDIAN 2.1', '# Avizo BINARY-LITTLE-ENDIAN 2.1', '# AmiraMesh 3D "
                     "BINARY 2.0'), not ASCII ones or other Amira formats")


def _statements(text: str) -> tuple[dict[str, list[int]], Block, list[dict]]:
    """The header's `define`s (name -> sizes), its Parameters and its data declarations
    (`Lattice { byte Labels } @1(HxByteRLE,26657171)`), each as on / type / name / stream / encoding / size."""
    tokens = [t for t in _TOKEN.findall(text) if not t.startswith("#")]
    define: dict[str, list[int]] = {}
    params: Block = []
    streams: list[dict] = []
    i = 0

    def line() -> list[str]:
        nonlocal i
        words = []
        while i < len(tokens) and tokens[i] != "\n":
            words.append(tokens[i])
            i += 1
        return words

    while i < len(tokens):
        word = tokens[i]
        i += 1
        if word == "\n":
            continue
        if word == "define":
            words = line()
            if len(words) >= 2 and all(w.isdigit() for w in words[1:]):
                define[words[0]] = [int(w) for w in words[1:]]
        elif word in ("Parameters", "Attributes") and i < len(tokens) and tokens[i] == "{":
            block, i = _parse_block(tokens, i + 1)
            if word == "Parameters":
                params = block
        elif i < len(tokens) and tokens[i] == "{":
            words = line()
            close = words.index("}") if "}" in words else len(words)
            inner, spec = words[1:close], _STREAM.fullmatch("".join(words[close + 1:]))
            if len(inner) == 2 and spec:
                streams.append({"on": word, "type": inner[0], "name": inner[1], "stream": int(spec.group(1)),
                                "encoding": spec.group(2), "size": int(spec.group(3)) if spec.group(3) else None})
            else:
                streams.append({"on": word, "type": " ".join(inner), "name": "", "stream": None, "encoding": None,
                                "size": None})
        else:
            line()
    return define, params, streams


def _parse_block(tokens: list[str], i: int) -> tuple[Block, int]:
    """The entries of a `{ ... }` whose opening brace is before tokens[i], and the index after its closing
    brace. An entry is a name and the words up to the next comma, line end or closing brace, or a nested block."""
    block: Block = []
    while i < len(tokens):
        name = tokens[i]
        i += 1
        if name == "}":
            return block, i
        if name in (",", "\n"):
            continue
        if i < len(tokens) and tokens[i] == "{":
            inner, i = _parse_block(tokens, i + 1)
            block.append((_unquoted(name), inner))
            continue
        words: list[str] = []
        while i < len(tokens) and tokens[i] not in (",", "\n", "}"):
            words.append(_unquoted(tokens[i]))
            i += 1
        block.append((_unquoted(name), words))
    return block, i


def _unquoted(token: str) -> str:
    return re.sub(r"\\(.)", r"\1", token[1:-1]) if len(token) >= 2 and token[0] == token[-1] == '"' else token


def _block(block: object, name: str) -> list:
    """The value of the first entry called `name`: a nested block or a list of words; empty when there is none."""
    if isinstance(block, list):
        for key, value in block:
            if key == name and isinstance(value, list):
                return value
    return []


def _word(words: list) -> str:
    return words[0] if len(words) == 1 and isinstance(words[0], str) else ""


def _voxel_size(params: Block, dims: list[int]) -> dict[str, float] | None:
    """nm per axis from BoundingBox (the centres of the first and last voxel on x, y and z) and Units.Coordinates.
    None unless the file gives both, and for a spacing of 1 on every axis: that is the box Amira and Avizo give a
    stack loaded without a voxel size (0..nx-1, 0..ny-1, 0..nz-1), not a measurement."""
    unit = UNIT_NM.get(_word(_block(_block(params, "Units"), "Coordinates")).strip())
    coord = _word(_block(params, "CoordType"))
    try:
        box = [float(w) for w in _block(params, "BoundingBox")]
    except (TypeError, ValueError):
        return None
    if unit is None or coord not in ("", "uniform") or len(box) != 2 * len(dims) or min(dims) < 2:
        return None
    spacing = [(box[2 * k + 1] - box[2 * k]) / (n - 1) for k, n in enumerate(dims)]
    if not all(np.isfinite(s) and s > 0 for s in spacing) or all(s == 1 for s in spacing):
        return None
    return {axis: s * unit for axis, s in zip("xyz", spacing)}


def _defined(define: dict[str, list[int]]) -> str:
    return ", ".join(f"{name} {' '.join(map(str, sizes))}" for name, sizes in define.items()) or "nothing"


def _declared(streams: list[dict]) -> str:
    return ", ".join(f"{s['on']} {{ {s['type']} {s['name']} }}" + (f" ({s['encoding']})" if s["encoding"] else "")
                     for s in streams) or "no data"


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one AmiraMesh file per array, got {len(src.urls)} urls")
    url = src.urls[0]
    try:
        f, fetched = io.open(url), False
    except NeedsFetch:              # a deflated zip member, or a server without Range
        f, fetched = io.fetch(url).open("rb"), True
    try:
        return _Lattice(f, fetched, src.params.get("materials"))
    except BaseException:
        f.close()
        raise
