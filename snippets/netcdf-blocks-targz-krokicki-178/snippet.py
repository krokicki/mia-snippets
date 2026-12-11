"""One 3-D netCDF variable of a volume that ANU's Mango writes as z blocks, as `zyx`: a tar.gz of
`block00000000.nc`, `block00000001.nc`, ... (each holding the planes its `zdim_range` attribute names, out of
`zdim_total`), or one `.nc` file that holds the whole volume. The url is the tar.gz or the `.nc` itself, a plain
url or a zip member (`<zip>::<member>`); the first bytes say which it is, and whether a block is netCDF classic
(`CDF\\x01`, `\\x02`, `\\x05`: parsed here, the variable's rows read where they lie) or netCDF-4 (an HDF5 file,
read with h5py).

A tar.gz has no index. The gzip stream is inflated from its first byte, once, and only as far as a read has
reached: every 8 MiB of inflated bytes the inflater's state is kept (a copy of the zlib object, about 40 kB), so
any byte met before is reached again by inflating at most 8 MiB from the nearest state, not the archive from
its start. The tar is walked the same way, one member header at a time, and a block is looked for only when a
read asks for a plane no block found so far holds. Nothing inflated is written anywhere, and of it only the last
few 8 MiB pieces are held in memory.

The bytes come from `io.open` (a stored zip member or a plain url: range reads, as far as the stream is
inflated) or, for a deflated zip member, from `io.fetch` (the member staged whole)."""
import re
import struct
import tarfile
import zlib
from collections import OrderedDict
from typing import BinaryIO, Callable

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GZIP = b"\x1f\x8b"
HDF5 = b"\x89HDF\r\n\x1a\n"
SPAN = 8 << 20          # inflated bytes between two kept inflater states
HELD = 4                # inflated spans kept in memory (the last ones used)
FED = 1 << 14           # compressed bytes handed to the inflater at a time
FIRST_READ = 1 << 20    # compressed bytes asked of io at first: one cache block
MAX_READ = 32 << 20     # ... doubling to four 8 MiB range requests side by side while the stream is read on
LISTED = 40             # names listed in an error
# netCDF classic external types: nc_type -> numpy dtype as stored (big-endian); 2 is NC_CHAR (text)
NC_TYPES = {1: "i1", 2: "S1", 3: ">i2", 4: ">i4", 5: ">f4", 6: ">f8", 7: "u1", 8: ">u2", 9: ">u4", 10: ">i8",
            11: ">u8"}
NC_DIMENSION, NC_VARIABLE, NC_ATTRIBUTE = 10, 11, 12
# voxel_unit -> nm
UNITS = {"nm": 1.0, "nanometer": 1.0, "nanometre": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3,
         "microns": 1e3, "micrometer": 1e3, "micrometre": 1e3, "mm": 1e6, "millimeter": 1e6, "millimetre": 1e6,
         "cm": 1e7, "m": 1e9, "angstrom": 0.1, "a": 0.1}
# the C type a Mango data_description ends in, e.g. 'Raw reconstructed tomogram data <ushort>' -> its width
DESCRIBED_UNSIGNED = {"ushort": 2, "ubyte": 1, "uchar": 1, "uint": 4}


class _Ahead:
    """The compressed bytes from `at` on, read from `raw` in reads that double from FIRST_READ to MAX_READ while
    they follow one another: a look at the archive's start costs one block, a pass over it is several range
    requests at once. A read somewhere else starts small again (its bytes are in io's cache by then)."""

    def __init__(self, raw: BinaryIO) -> None:
        self._raw, self._buf, self._start, self._next = raw, b"", 0, FIRST_READ

    def read(self, at: int, n: int) -> bytes:
        if not self._start <= at < self._start + len(self._buf):
            if at != self._start + len(self._buf):
                self._next = FIRST_READ
            self._raw.seek(at)
            self._buf, self._start = self._raw.read(max(n, self._next)), at
            self._next = min(2 * self._next, MAX_READ)
        return self._buf[at - self._start:at - self._start + n]


class _Inflated:
    """The bytes a gzip stream inflates to, readable at any offset once the stream has been inflated that far.

    The inflated bytes are cut into spans of SPAN bytes. `_states[i]` is what it takes to inflate span i: the
    zlib object as it stood at the span's first byte (holding the input it had not used yet) and the offset in
    the file of the next compressed bytes. A span is inflated whole from its state; inflating the last known span
    gives the state of the one after it. Several gzip members one after another are one stream."""

    def __init__(self, raw: BinaryIO, where: str) -> None:
        self._ahead, self._where = _Ahead(raw), where
        self._states: list[tuple[object, bytes, int]] = [(zlib.decompressobj(31), b"", 0)]
        self._spans: OrderedDict[int, bytes] = OrderedDict()
        self.size: int | None = None        # the inflated length, known once the stream's end was reached

    def _span(self, i: int) -> bytes:
        """Inflated bytes [i * SPAN, (i + 1) * SPAN), shorter or empty at and behind the stream's end."""
        while i >= len(self._states) and self.size is None:
            self._inflate(len(self._states) - 1)
        if i >= len(self._states):
            return b""
        if i not in self._spans:
            self._inflate(i)
        self._spans.move_to_end(i)
        return self._spans[i]

    def _inflate(self, i: int) -> None:
        d, pending, at = self._states[i]
        d = d.copy()                        # the kept state stays as it is, to start from again
        parts: list[bytes] = []
        got = 0
        ended = False
        while got < SPAN:
            if d.eof:                       # a gzip member ended: another may follow
                pending = d.unused_data + pending
                if len(pending) < 2:
                    more, at = self._more(at)
                    pending += more
                if pending[:2] != GZIP:     # the end of the file, or padding behind the last member
                    ended = True
                    break
                d = zlib.decompressobj(31)
            if not pending:
                pending, at = self._more(at)
                if not pending:
                    raise ValueError(f"{self._where}: the gzip stream ends in the middle of its data, after "
                                     f"{i * SPAN + got} inflated bytes")
            try:
                out = d.decompress(pending, SPAN - got)
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream that can be inflated ({e}), after "
                                 f"{i * SPAN + got} inflated bytes") from None
            pending = d.unconsumed_tail     # input the limit on the output left unused; empty when d.eof
            parts.append(out)
            got += len(out)
        self._spans[i] = b"".join(parts)
        while len(self._spans) > HELD:
            self._spans.popitem(last=False)
        if i == len(self._states) - 1:
            if ended:
                self.size = i * SPAN + got
            else:
                self._states.append((d, pending, at))

    def _more(self, at: int) -> tuple[bytes, int]:
        data = self._ahead.read(at, FED)
        return data, at + len(data)

    def read(self, start: int, n: int) -> bytes:
        """Inflated bytes [start, start + n), fewer when the stream ends before."""
        parts: list[bytes] = []
        while n > 0:
            span = self._span(start // SPAN)
            piece = span[start % SPAN:start % SPAN + n]
            if not piece:
                break
            parts.append(piece)
            start, n = start + len(piece), n - len(piece)
        return b"".join(parts)


class _View:
    """Bytes [offset, offset + size) of an inflated stream as a seekable file with a position of its own, for
    tarfile (the whole stream, `size` None) and for h5py (one member)."""

    def __init__(self, stream: _Inflated, offset: int = 0, size: int | None = None) -> None:
        self._stream, self._offset, self._size, self._pos = stream, offset, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence == 2 and self._size is None:
            raise OSError("the end of a gzip stream is not known before it is inflated")
        pos += (0, self._pos, self._size or 0)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        if self._size is not None:
            left = max(0, self._size - self._pos)
            n = left if n is None or n < 0 else min(n, left)
        elif n is None or n < 0:
            raise OSError("a gzip stream is read by length, not to its end")
        data = self._stream.read(self._offset + self._pos, n)
        self._pos += len(data)
        return data

    def readinto(self, b: bytearray | memoryview) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


class _Cut:
    """A netCDF classic header being parsed: the file's first bytes, more of them read when the header is
    longer."""

    def __init__(self, read: Callable[[int, int], bytes], where: str) -> None:
        self._read, self._where, self._buf, self.at = read, where, read(0, 1 << 16), 0

    def take(self, n: int) -> bytes:
        while self.at + n > len(self._buf):
            more = self._read(len(self._buf), max(len(self._buf), self.at + n - len(self._buf)))
            if not more:
                raise ValueError(f"{self._where}: the netCDF header is cut off at byte {len(self._buf)}")
            self._buf += more
        self.at += n
        return self._buf[self.at - n:self.at]

    def number(self, n: int = 4) -> int:
        return int.from_bytes(self.take(n), "big")

    def padded(self, n: int) -> bytes:
        data = self.take(n)
        self.take(-n % 4)
        return data


class _Variable:
    """What a block says about one variable, and the read of a box of it: `read(z0, z1, y0, y1, x0, x1)` gives
    the values as stored, (z1 - z0, y1 - y0, x1 - x0)."""

    def __init__(self, name: str, dims: list[tuple[str, int]], dtype: np.dtype, attrs: dict,
                 read: Callable[[int, int, int, int, int, int], np.ndarray] | None, chunked: bool) -> None:
        self.name, self.dims, self.dtype, self.attrs, self.read, self.chunked = name, dims, dtype, attrs, read, chunked

    def __str__(self) -> str:
        dims = ", ".join(f"{d} {n}" for d, n in self.dims)
        return f"{self.name} ({self.dtype.name}; {dims})"


def _classic(read: Callable[[int, int], bytes], where: str) -> tuple[dict, list[_Variable]]:
    """(global attributes, variables) of a netCDF classic file (CDF-1, CDF-2 64-bit offset, CDF-5 64-bit data),
    from its header; `read(offset, n)` gives the file's bytes."""
    cut = _Cut(read, where)
    magic = cut.take(4)
    if magic[:3] != b"CDF" or magic[3] not in (1, 2, 5):
        raise ValueError(f"{where}: not a netCDF classic file: its first bytes are {magic!r}")
    count = 8 if magic[3] == 5 else 4       # CDF-5 counts in 64 bits
    records = cut.number(count)

    def name() -> str:
        return cut.padded(cut.number(count)).decode("utf-8", "replace")

    def listed(tag: int) -> int:
        """The length of a dim_list, att_list or var_list; an absent one is written as two zeros."""
        got, n = cut.number(), cut.number(count)
        if got not in (0, tag) or (got == 0 and n):
            raise ValueError(f"{where}: the netCDF header has tag {got} where {tag} is expected (byte {cut.at})")
        return n

    def attributes() -> dict:
        out: dict = {}
        for _ in range(listed(NC_ATTRIBUTE)):
            key, kind, n = name(), cut.number(), cut.number(count)
            if kind not in NC_TYPES:
                raise ValueError(f"{where}: attribute {key!r} has the unknown netCDF type {kind}")
            dtype = np.dtype(NC_TYPES[kind])
            data = cut.padded(n * dtype.itemsize)
            out[key] = data.decode("utf-8", "replace") if kind == 2 else np.frombuffer(data, dtype)
        return out

    dims = [(name(), cut.number(count)) for _ in range(listed(NC_DIMENSION))]
    attrs = attributes()
    variables: list[_Variable] = []
    for _ in range(listed(NC_VARIABLE)):
        key = name()
        ids = [cut.number(count) for _ in range(cut.number(count))]
        own = attributes()
        kind, _vsize, begin = cut.number(), cut.number(count), cut.number(4 if magic[3] == 1 else 8)
        if kind not in NC_TYPES or any(i >= len(dims) for i in ids):
            raise ValueError(f"{where}: variable {key!r} has the unknown netCDF type {kind} or a dimension that "
                             "is not in the file")
        shape = [dims[i] for i in ids]
        dtype = np.dtype(NC_TYPES[kind])
        reader = None
        # a record variable (its first dimension the unlimited one, length 0 in the header) lies in the file
        # interleaved with the other record variables: not one run of rows, and not read here
        if len(shape) == 3 and shape[0][1] > 0:
            reader = _rows(read, begin, tuple(n for _, n in shape), dtype, f"{where} variable {key!r}")
        elif len(shape) == 3:
            shape[0] = (shape[0][0], records)
        variables.append(_Variable(key, shape, dtype, own, reader, False))
    return attrs, variables


def _rows(read: Callable[[int, int], bytes], begin: int, shape: tuple[int, ...], dtype: np.dtype,
          where: str) -> Callable[[int, int, int, int, int, int], np.ndarray]:
    """The read of a box of a variable that lies at `begin` as one run of big-endian values, z by z and row by
    row: of each plane the bytes of the rows asked for, whole, and the columns cut from them."""
    _, ny, nx = shape
    row = nx * dtype.itemsize

    def box(z0: int, z1: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        out = np.empty((z1 - z0, y1 - y0, x1 - x0), dtype)
        if not out.size:
            return out
        for z in range(z0, z1):
            data = read(begin + (z * ny + y0) * row, (y1 - y0) * row)
            if len(data) != (y1 - y0) * row:
                raise ValueError(f"{where}: plane {z} is cut off: {len(data)} of {(y1 - y0) * row} bytes of its "
                                 f"rows {y0}..{y1 - 1}")
            out[z - z0] = np.frombuffer(data, dtype).reshape(y1 - y0, nx)[:, x0:x1]
        return out

    return box


def _netcdf4(f: h5py.File) -> tuple[dict, list[_Variable]]:
    """(global attributes, variables) of a netCDF-4 file: the root group's datasets that are not dimensions
    only, each with the names of its dimensions (its HDF5 dimension scales)."""
    variables: list[_Variable] = []
    for key, ds in f.items():
        if not isinstance(ds, h5py.Dataset):
            continue
        own = _attributes(ds)
        if _text(own.get("CLASS", "")) == "DIMENSION_SCALE" and ds.ndim < 2:    # a dimension, not a variable
            continue
        try:
            names = [ds.dims[i][0].name.rsplit("/", 1)[-1] for i in range(ds.ndim)]
        except Exception:       # no dimension scales attached: an HDF5 file that netCDF did not write
            names = ["?"] * ds.ndim
        variables.append(_Variable(key, list(zip(names, (int(n) for n in ds.shape))), np.dtype(ds.dtype),
                                   own, _chunks(ds) if ds.ndim == 3 else None, ds.chunks is not None))
    return _attributes(f), variables


def _attributes(obj: h5py.File | h5py.Dataset) -> dict:
    out: dict = {}
    for key in obj.attrs:
        try:
            out[key] = obj.attrs[key]
        except Exception:       # a type h5py does not read: not one of the attributes used here
            continue
    return out


def _chunks(ds: h5py.Dataset) -> Callable[[int, int, int, int, int, int], np.ndarray]:
    def box(z0: int, z1: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        return np.asarray(ds[z0:z1, y0:y1, x0:x1])

    return box


def _text(value: object) -> str:
    """An attribute as text: netCDF-4 hands text on as bytes, and both pad it with NULs."""
    if isinstance(value, np.ndarray) and value.size == 1:
        value = value.reshape(-1)[0]
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return str(value).strip("\x00 \t\r\n")


def _numbers(value: object) -> list[float] | None:
    try:
        return [float(v) for v in np.ravel(value)]
    except (TypeError, ValueError):
        return None


class _Block:
    """The variable in one file: the planes [z0, z1) of the volume it holds."""

    def __init__(self, where: str, attrs: dict, variables: list[_Variable], variable: str | None,
                 unsigned: bool | None, keep: object = None) -> None:
        self.where, self.attrs, self._keep = where, attrs, keep
        cube = [v for v in variables if len(v.dims) == 3 and v.dtype.kind in "iuf"]
        offers = (f"its variables of three dimensions: {', '.join(str(v) for v in cube[:LISTED]) or 'none'}"
                  + (f"; its other variables: {', '.join(str(v) for v in variables if v not in cube)[:600]}"
                     if len(cube) < len(variables) else ""))
        if variable is None:
            if len(cube) != 1:
                raise ValueError(f"{where}: params.variable is needed, the file has {len(cube)} variables of three "
                                 f"dimensions to choose from; {offers}")
            var = cube[0]
        else:
            named = [v for v in cube if v.name == variable]
            if not named:
                raise ValueError(f"{where}: no variable {variable!r} of three dimensions and a number type; "
                                 f"{offers}")
            var = named[0]
        self.variable = var
        ends = [d.lower()[-4:] for d, _ in var.dims]
        if ends != ["zdim", "ydim", "xdim"]:
            raise ValueError(f"{where}: variable {var} does not have the dimensions <name>_zdim, <name>_ydim, "
                             "<name>_xdim in this order, as Mango writes a volume; this snippet reads no other "
                             "order")
        if var.read is None:
            raise ValueError(f"{where}: variable {var} is a record variable (its z dimension is the unlimited one), "
                             "which this snippet does not read")
        self.shape: tuple[int, int, int] = tuple(n for _, n in var.dims)
        self._read = var.read
        self.chunked = var.chunked
        self.dtype = _shown(var, attrs, unsigned, where)
        self._stored = var.dtype
        total, span = _numbers(attrs.get("zdim_total")), _numbers(attrs.get("zdim_range"))
        self.total: int | None = int(total[0]) if total and len(total) == 1 else None
        self.z0: int | None = None
        if span and len(span) == 2:
            self.z0, last = int(span[0]), int(span[1])
            if last - self.z0 + 1 != self.shape[0] or self.z0 < 0:
                raise ValueError(f"{where}: zdim_range [{self.z0}, {last}] does not fit the {self.shape[0]} planes "
                                 f"of variable {var}")

    @property
    def z1(self) -> int:
        return self.z0 + self.shape[0]

    def read(self, z0: int, z1: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Planes z0..z1 counted in the volume."""
        a = self._read(z0 - self.z0, z1 - self.z0, y0, y1, x0, x1)
        if a.shape != (z1 - z0, y1 - y0, x1 - x0):
            raise ValueError(f"{self.where}: variable {self.variable.name!r} read back as {list(a.shape)}, not "
                             f"{[z1 - z0, y1 - y0, x1 - x0]}")
        if a.dtype.kind == "i" and self.dtype.kind == "u":     # the same bits, in the stored byte order
            a = np.ascontiguousarray(a).view(np.dtype(f"{a.dtype.byteorder}u{a.dtype.itemsize}"))
        return a.astype(self.dtype, copy=False)


def _shown(var: _Variable, attrs: dict, unsigned: bool | None, where: str) -> np.dtype:
    """The dtype the values are handed on in: the stored one in native byte order, or the unsigned type of the
    same width for signed integers that hold unsigned values. netCDF classic has no unsigned 16-bit type, so
    Mango stores a tomogram's unsigned short values in an NC_SHORT variable and names the type at the end of the
    file's `data_description` ('... <ushort>'); the netCDF convention for the same is the variable attribute
    `_Unsigned = "true"`. A description that names a type of another width (a `segmented` block that kept its
    tomogram's description) says nothing about the variable. `params.unsigned` decides when it is given."""
    stored = var.dtype.newbyteorder("=")
    if unsigned is None:
        described = re.search(r"<\s*(\w+)\s*>\s*$", _text(attrs.get("data_description", "")))
        unsigned = stored.kind == "i" and (
            _text(var.attrs.get("_Unsigned", "")).lower() == "true"
            or (described is not None and DESCRIBED_UNSIGNED.get(described.group(1).lower()) == stored.itemsize))
    elif unsigned and stored.kind != "i":
        raise ValueError(f"{where}: params.unsigned is for a variable stored as signed integers; {var} is not")
    return np.dtype(f"u{stored.itemsize}") if unsigned else stored


def _voxel_size(attrs: dict) -> dict[str, float] | None:
    """nm per axis from the global attributes `voxel_size_xyz` (x, y, z) and `voxel_unit`; None without them, for
    a unit that is not known or a size that is not a positive number."""
    size, unit = _numbers(attrs.get("voxel_size_xyz")), UNITS.get(_text(attrs.get("voxel_unit", "")).lower())
    if not size or len(size) != 3 or unit is None or not all(np.isfinite(v) and v > 0 for v in size):
        return None
    return {"z": size[2] * unit, "y": size[1] * unit, "x": size[0] * unit}


def _open_block(read: Callable[[int, int], bytes], file: Callable[[], BinaryIO], where: str, variable: str | None,
                unsigned: bool | None) -> _Block:
    """One netCDF file as a block: `read(offset, n)` gives its bytes, `file()` it as a seekable file for h5py."""
    magic = read(0, 8)
    if magic == HDF5:
        fh = file()
        try:
            f = h5py.File(fh, "r")
        except OSError as e:
            raise ValueError(f"{where}: h5py cannot open this netCDF-4 (HDF5) file: {e}") from None
        attrs, variables = _netcdf4(f)
        return _Block(where, attrs, variables, variable, unsigned, keep=(f, fh))
    if magic[:3] == b"CDF":
        attrs, variables = _classic(read, where)
        return _Block(where, attrs, variables, variable, unsigned)
    raise ValueError(f"{where}: not a netCDF file: its first bytes are {magic!r} (netCDF classic starts with "
                     "b'CDF', netCDF-4 with the HDF5 signature)")


class _Volume:
    """The blocks stacked along z. Of a tar.gz the first block is opened at once: it says how many planes the
    volume has (`zdim_total`) and which of them it holds; the others are looked for when a read needs them."""

    def __init__(self, first: _Block, more: Callable[[], _Block | None], where: str) -> None:
        self._blocks, self._more, self._where = [first], more, where
        if first.total is None or first.z0 is None:
            raise ValueError(f"{first.where}: the file has no zdim_total and zdim_range attributes, by which the "
                             "blocks of a Mango volume say which planes they hold; this snippet stacks no other "
                             "blocks")
        self._found = [first.where]
        self._ended = False
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (first.total, first.shape[1], first.shape[2])
        self.dtype: np.dtype = first.dtype
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(first.attrs)
        # a chunked netCDF-4 variable is read chunk by chunk; rows that lie as they are cost about their plane
        self.access: str = "chunk" if first.chunked else "plane"
        self._fits(first)

    def _fits(self, b: _Block) -> None:
        first = self._blocks[0]
        if b.total != first.total or b.z0 is None or b.z1 > first.total or b.shape[1:] != first.shape[1:] \
                or b.dtype != first.dtype:
            raise ValueError(f"{b.where}: variable {b.variable} with zdim_range from {b.z0} of zdim_total {b.total} "
                             f"is not a block of the volume {first.where} starts: {first.variable}, zdim_total "
                             f"{first.total}")
        for other in self._blocks:
            if other is not b and b.z0 < other.z1 and other.z0 < b.z1:
                raise ValueError(f"{b.where} holds planes {b.z0}..{b.z1 - 1}, which {other.where} "
                                 f"({other.z0}..{other.z1 - 1}) holds too")

    def _block(self, z: int) -> _Block:
        """The block that holds plane z, walking the archive on until it is found."""
        while True:
            for b in self._blocks:
                if b.z0 <= z < b.z1:
                    return b
            b = None if self._ended else self._more()
            if b is None:
                self._ended = True
                held = ", ".join(f"{b.where.rsplit(' member ', 1)[-1]} ({b.z0}..{b.z1 - 1})" for b in self._blocks)
                raise ValueError(f"{self._where}: no block holds plane {z} of the {self.shape[0]} that zdim_total "
                                 f"names; the blocks found: {held}")
            self._blocks.append(b)
            self._fits(b)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        box: list[tuple[int, int]] = []
        cut: list[int | slice] = []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            if isinstance(sel, slice):
                r = range(n)[sel]
                box.append((min(r[0], r[-1]), max(r[0], r[-1]) + 1) if len(r) else (0, 0))
                cut.append(slice(None, None, r.step))
            else:
                i = range(n)[sel]       # IndexError when out of range, like numpy
                box.append((i, i + 1))
                cut.append(0)
        (z0, z1), (y0, y1), (x0, x1) = box
        out = np.empty((z1 - z0, y1 - y0, x1 - x0), self.dtype)
        z = z0
        while z < z1 and out.size:
            b = self._block(z)
            top = min(z1, b.z1)
            out[z - z0:top - z0] = b.read(z, top, y0, y1, x0, x1)
            z = top
        return np.array(out[tuple(cut)], order="C")


def _tar_blocks(stream: _Inflated, where: str, variable: str | None,
                unsigned: bool | None) -> Callable[[], _Block | None]:
    """The archive's next block at each call, None behind the last: its regular members ending in `.nc`, in the
    archive's order. A member's header lies behind the member before it, so each call inflates that far."""
    try:
        tar = tarfile.open(fileobj=_View(stream), mode="r:")
    except tarfile.TarError as e:
        raise ValueError(f"{where}: the gzip stream does not hold a tar archive ({e}); this snippet reads a "
                         "tar.gz of netCDF blocks or one netCDF file") from None
    seen: list[str] = []

    def following() -> _Block | None:
        while True:
            try:
                info = tar.next()
            except tarfile.TarError as e:
                raise ValueError(f"{where}: the tar archive cannot be read on behind member "
                                 f"{seen[-1] if seen else 'none'!r} ({e})") from None
            if info is None:
                if not any(n.lower().endswith(".nc") for n in seen):
                    raise ValueError(f"{where}: the archive has no member ending in .nc; its members: "
                                     f"{', '.join(seen[:LISTED]) or 'none'}")
                return None
            seen.append(info.name)
            if not (info.isreg() and info.name.lower().endswith(".nc")):
                continue
            if info.sparse is not None:
                raise ValueError(f"{where}: member {info.name!r} is a sparse tar member, which is not read")
            offset, size = info.offset_data, info.size

            def read(at: int, n: int) -> bytes:
                return stream.read(offset + at, max(0, min(n, size - at)))

            return _open_block(read, lambda: _View(stream, offset, size), f"{where} member {info.name}", variable,
                               unsigned)

    return following


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"netcdf-blocks-targz-krokicki-178 reads one tar.gz of netCDF blocks or one netCDF file, "
                         f"got {len(src.urls)} urls")
    url = src.urls[0]
    variable, unsigned = src.params.get("variable"), src.params.get("unsigned")
    if variable is not None and not isinstance(variable, str):
        raise ValueError(f"params.variable must be the name of a netCDF variable, got {variable!r}")
    if unsigned is not None and not isinstance(unsigned, bool):
        raise ValueError(f"params.unsigned must be true or false, got {unsigned!r}")
    try:
        raw: BinaryIO = io.open(url)
    except NeedsFetch:      # a deflated zip member, or a server without Range: staged whole
        raw = open(io.fetch(url), "rb")
    raw.seek(0)
    magic = raw.read(8)
    if magic[:2] == GZIP:
        following = _tar_blocks(_Inflated(raw, url), url, variable, unsigned)
        first = following()
        if first is None:       # not reached: an archive without a block is refused by the walk
            raise ValueError(f"{url}: the archive has no netCDF block")
        return _Volume(first, following, url)

    def read(at: int, n: int) -> bytes:
        raw.seek(at)
        return raw.read(n)

    whole = _open_block(read, lambda: raw, url, variable, unsigned)
    if whole.total is None:     # a volume in one file needs no word on its place
        whole.total = whole.shape[0]
    if whole.z0 is None:
        whole.z0 = 0
    if (whole.z0, whole.total) != (0, whole.shape[0]):
        raise ValueError(f"{url}: the file holds planes {whole.z0}..{whole.z1 - 1} "
                         f"of a volume of {whole.total} (zdim_range, zdim_total): one block of several. This "
                         "snippet stacks the blocks of a tar.gz; one block alone is not the volume")
    return _Volume(whole, lambda: None, url)
