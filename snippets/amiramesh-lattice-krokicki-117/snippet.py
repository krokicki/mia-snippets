"""One lattice of an Amira Mesh file (.am) from a zip member or a plain URL, presented as zyx.

An Amira Mesh file is a text header followed by numbered binary data sections:

    # AmiraMesh BINARY-LITTLE-ENDIAN 2.1
    define Lattice 181 192 327                  <- nx ny nz, x running fastest in the data
    Parameters { ... BoundingBox x0 x1 y0 y1 z0 z1, CoordType "uniform" }
    Lattice { byte Data } @1                    <- type, name and section of the lattice's values
    # Data section follows
    @1
    <nx * ny * nz values>

The header is read by scanning for the first line that is a section marker (`@1`); nothing about its length is
assumed. The lattice is presented as zyx (czyx for a vector lattice such as `float[3]`), plane z being the
z-th block of ny rows of nx values, in file order: no axis is reversed. A raw section is read by rows: a region
costs the bytes from its first row to its last row of each plane it touches. A section stored with HxZip or
HxByteRLE cannot be entered midway and is decoded whole on the first read.
"""
import re
import zlib
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "amiramesh-lattice-krokicki-117"
HEAD_BLOCK = 1 << 16        # the header is read in blocks of this size until a section marker is met
HEAD_MAX = 1 << 26          # a file with no marker in its first 64 MiB is not read further
TYPES = {"byte": "u1", "short": "i2", "ushort": "u2", "int": "i4", "float": "f4", "double": "f8"}
ENCODINGS = ("HxZip", "HxByteRLE")
UNITS_NM = {"nm": 1.0, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9, "angstrom": 0.1}
UNIT_NAMES = {"µm": "um", "μm": "um", "micron": "um", "microns": "um", "micrometer": "um", "å": "angstrom",
              "nanometer": "nm", "millimeter": "mm", "centimeter": "cm", "meter": "m"}
TIFF_UNITS_NM = {"inch": 25.4e6, "centimeter": 1e7}     # MIB's ResolutionUnit: XResolution pixels per this length
UNIT_FIT = 0.01             # how closely MIB's own pixel size must agree with a unit of the bounding box

FIRST_LINE = re.compile(rb"\s*#\s*(AmiraMesh|Avizo)\b[^\r\n]*?\b(BINARY-LITTLE-ENDIAN|BINARY|ASCII)\b")
MARKER = re.compile(rb"^@(\d+)[ \t]*\r?\n", re.M)
NEXT_MARKER = re.compile(rb"\s*@(\d+)[ \t]*\r?\n")
DEFINE = re.compile(r"^[ \t]*define[ \t]+(\w+)((?:[ \t]+\d+)+)[ \t]*$", re.M)
DECLARATION = re.compile(r"^[ \t]*(\w+)[ \t]*\{[ \t]*(\w+)[ \t]*(?:\[(\d+)\])?[ \t]+(\w+)[ \t]*\}[ \t]*=?[ \t]*@(\d+)"
                         r"[ \t]*(?:\([ \t]*(\w+)[ \t]*,[ \t]*(\d+)[ \t]*\))?[ \t]*$", re.M)
TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{},])|([^\s{},"]+)')


class _Section:
    """One data declaration of the header: `Lattice { byte Data } @1(HxByteRLE,1234)`."""

    def __init__(self, location: str, kind: str, components: int, name: str, number: int, encoding: str | None,
                 length: int | None) -> None:
        self.location, self.kind, self.components, self.name, self.number = location, kind, components, name, number
        self.encoding, self.length = encoding, length

    def __str__(self) -> str:
        vector = f"[{self.components}]" if self.components > 1 else ""
        stored = f" ({self.encoding}, {self.length} bytes)" if self.encoding else ""
        return f"{self.location} {{ {self.kind}{vector} {self.name} }} @{self.number}{stored}"


class _Lattice:
    def __init__(self, fh: BinaryIO, staged: bool, data: str | None, unit: str | None) -> None:
        self._fh = fh
        size = fh.seek(0, 2)
        head, first, start = _header(fh, size)
        m = FIRST_LINE.match(head)
        if m is None:
            raise ValueError(f"not an Amira Mesh file: it starts with {head[:40]!r}, not '# AmiraMesh ...'")
        text = head.decode("latin-1").replace("\r", "")
        defines = {d.group(1): [int(n) for n in d.group(2).split()] for d in DEFINE.finditer(text)}
        sections = [_Section(d.group(1), d.group(2), int(d.group(3) or 1), d.group(4), int(d.group(5)), d.group(6),
                             int(d.group(7)) if d.group(7) else None) for d in DECLARATION.finditer(text)]
        lattices = [s for s in sections if s.location == "Lattice"]
        offers = (f"the file declares: {'; '.join(str(s) for s in sections) or 'no data'} (it defines "
                  f"{', '.join(f'{k} {v}' for k, v in defines.items()) or 'nothing'})")
        if not lattices or "Lattice" not in defines:
            raise ValueError(f"no lattice in this Amira Mesh file, so no image to read; {offers}")
        if data is None and len(lattices) > 1:
            raise ValueError("the file holds more than one lattice: set params.data to the name of the one to "
                             f"read, one of {[s.name for s in lattices]}; {offers}")
        chosen = [s for s in lattices if data is None or s.name == data]
        if len(chosen) != 1:
            raise ValueError(f"params.data {data!r} is not the name of one lattice of the file, which has "
                             f"{[s.name for s in lattices]}; {offers}")
        sec = chosen[0]
        if m.group(2) == b"ASCII":
            raise ValueError("an ASCII Amira Mesh file: its values are written as text, which this snippet does not "
                             f"read (BINARY and BINARY-LITTLE-ENDIAN only); {offers}")
        if sec.kind not in TYPES:
            raise ValueError(f"lattice {sec.name!r} is of type {sec.kind!r}; this snippet reads {sorted(TYPES)}; "
                             f"{offers}")
        if sec.encoding is not None and sec.encoding not in ENCODINGS:
            raise ValueError(f"lattice {sec.name!r} is stored with {sec.encoding!r}; this snippet reads raw "
                             f"sections and {list(ENCODINGS)}; {offers}")
        dims = defines["Lattice"]
        if len(dims) not in (2, 3) or min(dims) < 1:
            raise ValueError(f"'define Lattice {' '.join(map(str, dims))}' is not a 2D or 3D lattice; {offers}")

        order = "<" if m.group(2) == b"BINARY-LITTLE-ENDIAN" else ">"
        self._stored = np.dtype(order + TYPES[sec.kind])
        self._spatial: str = "zyx"[-len(dims):]
        self._sizes: dict[str, int] = dict(zip(self._spatial, reversed(dims)))
        self._components = sec.components
        self._sec = sec
        self._offset = _locate(fh, size, sections, defines, sec, first, start, order, offers)
        self._nbytes = int(np.prod(dims)) * sec.components * self._stored.itemsize
        held = sec.length if sec.encoding else self._nbytes
        if self._offset + held > size:
            raise ValueError(f"the file is cut short: {sec} needs {held} bytes from offset {self._offset}, and the "
                             f"file has {size}")
        self._decoded: np.ndarray | None = None

        self.axes: str = ("c" if sec.components > 1 else "") + self._spatial
        self.shape: tuple[int, ...] = tuple(([sec.components] if sec.components > 1 else [])
                                            + [self._sizes[a] for a in self._spatial])
        self.dtype: np.dtype = self._stored.newbyteorder("=")
        self.access: str = "file" if staged or sec.encoding else "chunk"
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(_parameters(text), self._sizes, unit)

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._fh.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks: dict[str, range] = {}
        kept: list[str] = []
        sizes = {"c": self._components, **self._sizes}
        for a in "c" + self._spatial:
            sel = region.get(a, slice(None)) if a in self.axes else 0
            if isinstance(sel, slice):
                picks[a] = range(sizes[a])[sel]
                kept.append(a)
            else:
                i = range(sizes[a])[sel]        # IndexError when out of range, like numpy
                picks[a] = range(i, i + 1)
        zs, ys, xs, cs = picks.get("z", range(1)), picks["y"], picks["x"], picks["c"]
        out = np.empty((len(zs), len(ys), len(xs), len(cs)), self.dtype)
        if out.size:
            if self._sec.encoding:
                out[...] = self._whole()[np.ix_(zs, ys, xs, cs)]
            else:
                self._rows(out, zs, ys, xs, cs)
        # stored order is z, y, x, component; hand on c first, without the axes an int selected
        out = out.transpose(3, 0, 1, 2)
        index = tuple(slice(None) if a in kept else 0 for a in ("c", "z", "y", "x"))
        return np.ascontiguousarray(out[index])

    def _rows(self, out: np.ndarray, zs: range, ys: range, xs: range, cs: range) -> None:
        """A raw section: of each plane, the bytes from the first row asked for to the last."""
        nx, ny, comp = self._sizes["x"], self._sizes["y"], self._components
        y0, y1 = min(ys), max(ys) + 1
        row = nx * comp * self._stored.itemsize
        for k, z in enumerate(zs):
            self._fh.seek(self._offset + (z * ny + y0) * row)
            raw = _read(self._fh, (y1 - y0) * row)
            block = np.frombuffer(raw, self._stored).reshape(y1 - y0, nx, comp)
            out[k] = block[np.ix_([y - y0 for y in ys], xs, cs)]

    def _whole(self) -> np.ndarray:
        """An encoded section, decoded once and kept: neither encoding can be entered midway."""
        if self._decoded is None:
            self._fh.seek(self._offset)
            packed = _read(self._fh, self._sec.length)
            if self._sec.encoding == "HxZip":
                raw = zlib.decompress(packed)
                if len(raw) != self._nbytes:
                    raise ValueError(f"{self._sec} inflates to {len(raw)} bytes, the lattice needs {self._nbytes}")
                values = np.frombuffer(raw, self._stored)
            else:
                values = _unrle(packed, self._nbytes, str(self._sec)).view(self._stored)
            self._decoded = values.reshape(*[self._sizes.get(a, 1) for a in "zyx"], self._components)
        return self._decoded


def _read(fh: BinaryIO, n: int) -> bytes:
    """Exactly n bytes from the file's position."""
    parts: list[bytes] = []
    left = n
    while left:
        piece = fh.read(left)
        if not piece:
            raise ValueError(f"the file ends {left} bytes before the end of a read of {n}")
        parts.append(piece)
        left -= len(piece)
    return parts[0] if len(parts) == 1 else b"".join(parts)


def _header(fh: BinaryIO, size: int) -> tuple[bytes, int, int]:
    """(the header, the number of the first data section, the offset of that section's first byte). The header
    ends at the first line that holds a section marker and nothing else."""
    head = b""
    fh.seek(0)
    while True:
        searched = max(0, len(head) - 32)       # a marker may straddle two blocks
        head += fh.read(min(HEAD_BLOCK, size - len(head)))
        m = MARKER.search(head, searched)
        if m is not None:
            return head[:m.start()], int(m.group(1)), m.end()
        if len(head) >= min(size, HEAD_MAX):
            what = "the whole file" if len(head) >= size else f"the first {len(head)} bytes"
            raise ValueError(f"no data section marker (a line '@1') in {what}: not an Amira Mesh file with data, "
                             f"it starts with {head[:40]!r}")


def _locate(fh: BinaryIO, size: int, sections: list[_Section], defines: dict[str, list[int]], want: _Section,
            first: int, start: int, order: str, offers: str) -> int:
    """The offset of section `want`. Sections follow one another, each after its marker line, so the ones before
    it are stepped over by their declared size; the binary data is never searched for a marker."""
    by_number = {s.number: s for s in sections}
    number, pos = first, start
    for _ in range(len(sections) + 1):
        if number == want.number:
            return pos
        sec = by_number.get(number)
        if sec is None:
            break
        if sec.encoding:
            pos += sec.length
        elif sec.kind in TYPES and sec.location in defines:
            pos += int(np.prod(defines[sec.location])) * sec.components * np.dtype(order + TYPES[sec.kind]).itemsize
        else:
            raise ValueError(f"cannot step over {sec} to reach {want}: its size is not known to this snippet; "
                             f"{offers}")
        fh.seek(pos)
        m = NEXT_MARKER.match(fh.read(min(64, max(0, size - pos))))
        if m is None:
            break
        number, pos = int(m.group(1)), pos + m.end()
    raise ValueError(f"data section @{want.number} of {want} was not found after the header; {offers}")


def _unrle(packed: bytes, n: int, what: str) -> np.ndarray:
    """HxByteRLE: a count byte, then either one value repeated count times, or (count's top bit set) count & 127
    values as they are."""
    out = np.empty(n, np.uint8)
    src = np.frombuffer(packed, np.uint8)
    i = o = 0
    end = len(packed)
    while o < n and i < end:
        count = packed[i]
        i += 1
        if count & 0x80:
            count &= 0x7F
            if i + count > end or o + count > n:
                break
            out[o:o + count] = src[i:i + count]
            i += count
        else:
            if i >= end or o + count > n:
                break
            out[o:o + count] = packed[i]
            i += 1
        o += count
    if o != n:
        raise ValueError(f"{what} does not decode as HxByteRLE to the lattice's {n} bytes (stopped at {o}, byte {i} "
                         f"of {end})")
    return out


def _parameters(text: str) -> dict:
    """The header's `Parameters { ... }` block as nested dicts; a value is the list of its words. {} when the
    file has none or its braces do not balance."""
    m = re.search(r"^[ \t]*Parameters[ \t]*\{", text, re.M)
    if m is None:
        return {}
    tokens = [(t.group(1), True) if t.group(1) is not None else (t.group(2) or t.group(3), False)
              for t in TOKEN.finditer(text, m.end())]
    pos = 0

    def block() -> dict | None:
        nonlocal pos
        out: dict = {}
        while pos < len(tokens):
            word, quoted = tokens[pos]
            pos += 1
            if quoted or word in ("{", ","):
                continue                        # a stray value or separator: nothing to name it by
            if word == "}":
                return out
            if pos < len(tokens) and tokens[pos] == ("{", False):
                pos += 1
                inner = block()
                if inner is None:
                    return None
                out[word] = inner
                continue
            values: list[str] = []
            while pos < len(tokens) and (tokens[pos][1] or tokens[pos][0] not in ("{", "}", ",")):
                values.append(tokens[pos][0])
                pos += 1
            out[word] = values
        return None                             # ran out before the closing brace

    return block() or {}


def _unit(name: object) -> str | None:
    key = str(name).strip()
    key = UNIT_NAMES.get(key.lower(), key if key in UNITS_NM else key.lower())
    return key if key in UNITS_NM else None


def _voxel_size(par: dict, sizes: dict[str, int], unit: str | None) -> dict[str, float] | None:
    """nm per axis from the uniform lattice's BoundingBox (x0 x1 y0 y1 z0 z1, the positions of the first and
    last voxel centres, so the spacing is the extent over n - 1), in the first unit that is known:

    - params.unit, the binding's;
    - `Units { Coordinates "<unit>" }` in the Parameters, as Amira writes when its unit management is on;
    - for a file written by Microscopy Image Browser (an `im_browser` block): the unit in which the bounding
      box's x spacing equals MIB's own pixel size, `XResolution` pixels per `ResolutionUnit`.

    None when there is no bounding box, the coordinates are not uniform, or no unit is known."""
    if unit is not None and _unit(unit) is None:
        raise ValueError(f"params.unit {unit!r} is not a unit this snippet knows: one of {sorted(UNITS_NM)}")
    box = par.get("BoundingBox")
    coord = par.get("CoordType")
    if not isinstance(box, list) or (isinstance(coord, list) and coord and coord[0] != "uniform"):
        return None
    try:
        b = [float(v) for v in box]
    except ValueError:
        return None
    axes = "xyz"[:len(sizes)]
    if len(b) < 2 * len(axes):
        return None
    spacing: dict[str, float] = {}
    for i, a in enumerate(axes):
        extent = b[2 * i + 1] - b[2 * i]
        spacing[a] = extent / (sizes[a] - 1) if sizes[a] > 1 else extent
    if not all(np.isfinite(v) and v > 0 for v in spacing.values()):
        return None
    chosen = _unit(unit) if unit is not None else None
    if chosen is None:
        units = par.get("Units")
        stated = units.get("Coordinates") if isinstance(units, dict) else None
        if isinstance(stated, list) and stated:
            chosen = _unit(stated[0])
            if chosen is None:
                return None                     # the file names a unit this snippet does not know
    if chosen is None:
        mib = par.get("im_browser")
        try:
            per = TIFF_UNITS_NM[str(mib["ResolutionUnit"][0]).lower()]
            pixel_nm = per / float(mib["XResolution"][0])
        except (TypeError, KeyError, IndexError, ValueError, ZeroDivisionError):
            return None
        fits = [u for u, nm in UNITS_NM.items() if abs(spacing["x"] * nm / pixel_nm - 1) < UNIT_FIT]
        if len(fits) != 1:
            return None
        chosen = fits[0]
    return {a: spacing[a] * UNITS_NM[chosen] for a in "zyx" if a in spacing}


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one Amira Mesh file, got {len(src.urls)} urls")
    try:
        fh: BinaryIO = io.open(src.urls[0])
        staged = False
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        path: Path = io.fetch(src.urls[0])
        fh, staged = open(path, "rb"), True
    return _Lattice(fh, staged, src.params.get("data"), src.params.get("unit"))
