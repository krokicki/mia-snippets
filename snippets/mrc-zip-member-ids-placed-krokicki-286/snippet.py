"""One MRC file from a zip member or a plain URL, as zyx; float label ids as integers, placed in a taller volume.

The 1024-byte header is parsed here and a read takes rows of one plane. A stored member or a plain URL is read by
range requests (`io.open`); a deflated member cannot be, so it is staged whole with `io.fetch` when the array is
opened and read from the staged file (`access: file`). It reads every file as mrc-zip-member-ids-krokicki-212 does
(`ids`: a float volume of label ids comes back as int32, a value that is not a whole number refused; `stack`) and
adds three things:

- a header that sets no axis order (mapc/mapr/maps 0 0 0: nothing but nx, ny, nz and the mode, as the SHREC 2019
  reconstructions have) is read in the format's default order, x fastest;
- `z_offset` and `z_size` place the file's sections in a volume of `z_size` sections, the first at `z_offset`,
  every other section 0 and read without a byte: a label drawn on a slab of its raw (SHREC's hitbox volumes, 200
  sections that are sections 156..355 of the 512 of the reconstruction) is then on the raw's grid;
- a second url, a particle table (text rows `class z y x ...`, row k describing the particle whose id in the
  volume is k), turns the ids into class ids: each voxel holds the 1-based position, in `classes`, of the class
  of its particle's row.
"""
import struct
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Callable, ContextManager, Iterator, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "mrc-zip-member-ids-placed-krokicki-286"

MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817                                   # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1                                     # imodFlags bit 0: mode 0 is stored as value - 128
MRC_SUFFIXES = (".mrc", ".mrcs", ".rec", ".map", ".st", ".ali")
LISTED = 100                                              # names an error lists at most
ID_DTYPE = np.dtype(np.int32)                             # what float ids are returned as
ID_MAX = 1 << 24                                          # up to here every whole number is a float32
SHOWN = 8                                                 # values an error about ids shows at most
TABLE_MAX = 64 << 20                                      # bytes; a particle table is some 35 bytes a row


class _File(NamedTuple):
    """One url's file: how it is opened for a read, its length, how its bytes come and its first 1024 bytes."""
    url: str
    open: Callable[[], ContextManager[BinaryIO]]
    size: int
    access: str
    head: bytes

    @property
    def text(self) -> bool:
        """A text file and not an MRC: an MRC header starts with nx as an int32, which has a zero byte."""
        return len(self.head) > 0 and 0 not in self.head


def _byte_order(h: bytes) -> str:
    """`<` or `>`: from MACHST (0x44 little, 0x11 big); a file that leaves it unset is read in the order that
    gives a mode MRC knows."""
    if h[212] in (0x44, 0x11):
        return "<" if h[212] == 0x44 else ">"
    return next((o for o in "<>" if 0 <= struct.unpack_from(o + "i", h, 12)[0] <= 101), "<")


class _Mrc:
    axes = "zyx"

    def __init__(self, f: _File, stack: bool | None, ids: bool, lut: np.ndarray | None,
                 z_offset: int | None, z_size: int | None) -> None:
        self._open = f.open
        self.access: str = f.access
        h = f.head
        if len(h) < 1024:
            raise ValueError(f"file is {len(h)} bytes, too short for an MRC header")
        order = _byte_order(h)
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        ispg, nsymbt = struct.unpack_from(order + "2i", h, 88)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        doubt = f"; is this an MRC file? Bytes 208-211 are {h[208:212]!r} ('MAP ' in MRC2014) and it starts {h[:8]!r}"
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"bad MRC header: nx, ny, nz = {nx, ny, nz}, nsymbt = {nsymbt}{doubt}")
        if mode not in MODES:
            raise ValueError(f"unsupported MRC mode {mode} (supported: {sorted(MODES)}){doubt}")
        # 0 0 0 is a header that sets no axis order (one with nothing but nx, ny, nz and the mode): the format's
        # default order, x fastest, as 1 2 3.
        if maps not in ((1, 2, 3), (0, 0, 0)):
            raise ValueError(f"unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3 (x fastest, z slowest) "
                             "and 0 0 0 (unset, read as 1 2 3)")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set, as
        # the value itself when it is clear. Either way the values are uint8. Without the stamp it is MRC2014's int8.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        self._flip = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        self._file_dtype = np.dtype("u1" if imod_bytes else order + MODES[mode])
        # Ids stored as floats (modes 2 and 12) are returned as int32, each value checked as it is read. An
        # integer mode already is what a label needs, and `ids` changes nothing there. With a class table every
        # id, of either kind, is replaced by its row's class.
        self._float_ids: bool = (ids or lut is not None) and self._file_dtype.kind == "f"
        self._lut = lut
        self.dtype: np.dtype = (lut.dtype if lut is not None else
                                ID_DTYPE if self._float_ids else self._file_dtype.newbyteorder("="))
        # The file's nz sections are sections z0 .. z0 + nz - 1 of the array; without z_offset/z_size they are it.
        self._nz, self._z0 = nz, z_offset or 0
        if (z_offset is None) != (z_size is None):
            raise ValueError(f"z_offset and z_size are set together: z_size is the number of sections of the "
                             f"volume this file is placed in (those of the raw it pairs with) and z_offset the "
                             f"section its first one becomes. The file has {nz} sections of {ny} x {nx} (y, x)")
        if z_size is not None and not 0 <= self._z0 <= z_size - nz:
            fits = (f"z_offset can be 0..{z_size - nz}" if z_size >= nz else
                    f"z_size must be at least {nz}")
            raise ValueError(f"z_offset {z_offset} and z_size {z_size} do not hold this file's {nz} sections "
                             f"(it is {nz} x {ny} x {nx}, zyx): {fits}")
        self.shape: tuple[int, ...] = (nz if z_size is None else z_size, ny, nx)
        self._data = 1024 + nsymbt
        end = self._data + nx * ny * nz * self._file_dtype.itemsize
        if f.size < end:
            raise ValueError(f"file too short: {f.size} bytes, the header ({nz} x {ny} x {nx}, mode {mode}, "
                             f"{nsymbt} bytes of extended header) says the data ends at {end}")
        # The cell is in Å over m samples (MRC2014); n stands in for an unset m. In a stack z is an index of
        # independent images, so its step is no size, whatever the header's z cell says. MRC2014 marks a stack by
        # space group 0, but writers do not agree (CryoSPARC writes particle stacks with 0 and with 1, old IMOD
        # wrote volumes with 0), so the binding's `stack` overrules the header.
        self.stack: bool = ispg == 0 if stack is None else stack
        # 7 significant digits, all a float32 cell holds: 254.4 Å over 200 pixels is 0.1272 nm, not 0.12719999694...
        step = {a: float(f"{c / (m if m > 0 else n) / 10:.7g}")
                for a, c, m, n in zip("xyz", cell, (mx, my, mz), (nx, ny, nz))}
        spatial = "xy" if self.stack else "xyz"
        self.voxel_size_nm: dict[str, float] | None = (
            {a: step[a] for a in spatial} if all(step[a] > 0 for a in spatial) else None)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = [region.get(a, slice(None)) for a in self.axes]
        single = [not isinstance(i, slice) for i in index]
        planes, rows, cols = (_indices(i, n, a) for i, n, a in zip(index, self.shape, self.axes))
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        stored = [(i, k - self._z0) for i, k in enumerate(planes) if 0 <= k - self._z0 < self._nz]
        if out.size and stored:           # sections outside the file's stay 0, and no byte is read for them
            nx = self.shape[2]
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = nx * self._file_dtype.itemsize
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            with self._open() as fh:
                for i, k in stored:
                    fh.seek(self._data + (k * self.shape[1] + lo) * row)      # rows lo..hi of section k: one read
                    block = fh.read((hi - lo) * row)
                    if len(block) != (hi - lo) * row:
                        raise OSError(f"plane {k}: got {len(block)} bytes of rows {lo}..{hi}, expected {(hi - lo) * row}")
                    values = np.frombuffer(block, self._file_dtype).reshape(hi - lo, nx)[pick]
                    if self._flip:
                        values = values ^ np.uint8(self._flip)
                    if self._float_ids:
                        _refuse_fractions(values, k)
                    out[i] = values if self._lut is None else _classes(values, self._lut, k)
        return out[tuple(0 if one else slice(None) for one in single)]


def _refuse_fractions(values: np.ndarray, plane: int) -> None:
    """Float values that are to be ids are whole numbers, every one: a fraction, a NaN or a number past what a
    float32 counts exactly means the file holds something else, and rounding it would make a label of it."""
    v = values.astype(np.float64)         # float16 cannot hold ID_MAX to be compared with
    whole = np.isfinite(v) & (v == np.rint(v)) & (np.abs(v) <= ID_MAX)
    if whole.all():
        return
    bad = values[~whole]
    seen = np.unique(bad)                 # sorted, NaN once and last
    shown = ", ".join(f"{v:.6g}" for v in seen[:SHOWN]) + (f", ... ({len(seen)} different)" if len(seen) > SHOWN else "")
    raise ValueError(f"the values are to be ids, but plane {plane} of the file holds values that are not whole "
                     f"numbers up to {ID_MAX}: {shown} ({bad.size} of the {values.size} values read). This file "
                     f"does not hold label ids as floats (it is an intensity volume, a probability map or a "
                     f"distance map): without ids and without a table it is returned as "
                     f"{values.dtype.newbyteorder('=').name}; do not bind it as a label of ids")


def _classes(values: np.ndarray, lut: np.ndarray, plane: int) -> np.ndarray:
    """The class of each id: id k is row k of the table, counted from 1, and 0 stays 0."""
    ids = values.astype(np.int64)
    if ids.size and (ids.min() < 0 or ids.max() >= len(lut)):
        bad = np.unique(ids[(ids < 0) | (ids >= len(lut))])
        shown = ", ".join(str(v) for v in bad[:SHOWN]) + (f", ... ({len(bad)} different)" if len(bad) > SHOWN else "")
        raise ValueError(f"plane {plane} of the volume holds the ids {shown}, and the table has {len(lut) - 1} "
                         f"rows (ids 1..{len(lut) - 1}): this table does not list the particles of this volume. "
                         "Bind the table that belongs to it")
    return lut[ids]


def _indices(i: int | slice, n: int, axis: str) -> range:
    """The indices along one axis that `i` asks for: a slice as numpy takes it, an int as the one index it names."""
    if isinstance(i, slice):
        return range(n)[i]
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(n)[int(i) % n:int(i) % n + 1]


@contextmanager
def _kept(fh: BinaryIO) -> Iterator[BinaryIO]:
    """A range file stays open over its array's reads: opening a stored zip member again costs a request."""
    yield fh


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or None): "::" in the path, as io splits a member url."""
    at = url.find("::", url.find("/", url.find("://") + 3))
    return (url[:at], url[at + 2:]) if at >= 0 else (url, None)


def _listed(names: list[str]) -> str:
    more = f", ... ({len(names)} in all; `harness list` gives every one)" if len(names) > LISTED else ""
    return ", ".join(names[:LISTED]) + more


def _offered(io: IO, container: str, asked: str) -> str:
    """The entries of a zip or a directory index that a url could have meant, for an error: its MRC-named ones,
    or those of the asked name's own extension when that is another (a table's .txt); the first LISTED."""
    dot = asked.rfind(".")
    own = asked[dot:].lower() if dot > asked.rfind("/") else ""
    suffixes = MRC_SUFFIXES if own in MRC_SUFFIXES or not own else (own,)
    names = sorted(n for n in io.list(container) if n.lower().endswith(suffixes))
    return f"its {'MRC' if suffixes is MRC_SUFFIXES else '*' + own} files: " + (
        _listed(names) if names else f"none (nothing in it is named {' or '.join('*' + s for s in suffixes)})")


def _one_file(io: IO, url: str) -> str:
    """The url of the one file `url` stands for: itself, or the single match of a glob."""
    container, member = _split(url)
    try:
        found = io.expand(url)
    except ValueError as e:              # a glob that nothing matches
        if member is None:
            raise
        raise ValueError(f"nothing in {container} matches {member!r}; {_offered(io, container, member)}") from e
    if len(found) != 1:
        names = [_split(f)[1] or f.rsplit("/", 1)[-1] for f in found]
        raise ValueError(f"{NAME} reads one file per url, and {member!r} matches {len(found)} in {container}: "
                         f"{_listed(names)}. Name one, and bind each file as its own array")
    return found[0]


def _file(io: IO, url: str) -> _File:
    """The file of a url and its first 1024 bytes: read by range (`chunk`), or from a copy staged whole (`file`)
    when it is a deflated zip member or its server does not serve ranges."""
    zip_url, member = _split(url)
    try:
        fh = io.open(url)
    except NeedsFetch:                   # a deflated member, or a file whose server states no length
        fh = None
    except KeyError as e:
        if member is None:
            raise
        raise KeyError(f"no member {member!r} in {zip_url}; {_offered(io, zip_url, member)}") from e
    if fh is not None:
        try:
            size = fh.seek(0, 2)
            fh.seek(0)
            return _File(url, lambda: _kept(fh), size, "chunk", fh.read(1024))
        except NeedsFetch:               # a server that ignores Range
            pass
    path: Path = io.fetch(url)           # the whole file, staged once; a cache hit costs no bytes
    with path.open("rb") as staged:
        return _File(url, lambda: path.open("rb"), path.stat().st_size, "file", staged.read(1024))


def _number(cell: str) -> bool:
    try:
        return float(cell) == float(cell)
    except ValueError:
        return False


def _rows(f: _File) -> list[str]:
    """The class of every row of a particle table, in file order: white-space separated `class z y x` and
    whatever follows (SHREC: three angles), one particle a line, no header line."""
    if f.size > TABLE_MAX:
        raise ValueError(f"{f.url}: {f.size} bytes, more than a particle table of {TABLE_MAX} bytes")
    with f.open() as fh:
        fh.seek(0)
        data = fh.read(f.size)
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError as e:
        raise ValueError(f"{f.url}: not a text table ({e})") from e
    names: list[str] = []
    for n, line in enumerate(lines, 1):
        cells = line.split()
        if not cells:
            continue
        if len(cells) < 4 or not all(_number(c) for c in cells[1:4]):
            raise ValueError(f"{f.url} line {n}: {line[:80]!r} is not a particle row, which is a class and three "
                             "numbers (class z y x), separated by white space, and may go on after them")
        names.append(cells[0])
    if not names:
        raise ValueError(f"{f.url}: the table has no rows")
    return names


def _lut(names: list[str], classes: list | None, url: str) -> np.ndarray:
    """Class id by particle id: entry k is the 1-based position in `classes` of row k's class, entry 0 is 0."""
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    offered = (f"{url} has {len(names)} rows of {len(counts)} classes: "
               + _listed([f"{c} ({k} rows)" for c, k in sorted(counts.items())]))
    if classes is None:
        raise ValueError(f"classes is required with a particle table: the table's class names in class id order "
                         f"(a voxel holds the 1-based position of its particle's class). {offered}")
    if (not isinstance(classes, list) or not classes
            or not all(isinstance(c, (str, int)) and not isinstance(c, bool) and str(c).strip() for c in classes)):
        raise ValueError(f"classes must be a list of class names, got {classes!r}. {offered}")
    order = [str(c).strip() for c in classes]
    if len(set(order)) != len(order):
        raise ValueError(f"classes names a class twice: {order}. {offered}")
    if unlisted := sorted(set(counts) - set(order)):
        raise ValueError(f"classes {order} does not list {unlisted}, which the table has: every class of the "
                         f"table needs an id, so that no particle is dropped unseen. {offered}")
    index = {c: i for i, c in enumerate(order, 1)}
    lut = np.zeros(len(names) + 1, np.uint8 if len(order) <= 255 else np.uint16)
    lut[1:] = [index[name] for name in names]
    return lut


def _whole(value: object, name: str) -> int | None:
    if value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0):
        return value
    raise ValueError(f"{name} must be a whole number of sections >= 0, got {value!r}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) not in (1, 2):
        raise ValueError(f"{NAME} reads one url (an MRC file) or two (an MRC volume of particle ids and the "
                         f"particle table that gives each id's class), got {len(src.urls)}; bind each file as "
                         "its own array")
    stack: bool | None = src.params.get("stack")
    if stack is not None and not isinstance(stack, bool):
        raise ValueError(f"stack must be true, false or absent (the header's space group decides), got {stack!r}")
    ids: bool | None = src.params.get("ids")
    if ids is not None and not isinstance(ids, bool):
        raise ValueError(f"ids must be true, false or absent (false: values as the file's mode stores them), got {ids!r}")
    z_offset = _whole(src.params.get("z_offset"), "z_offset")
    z_size = _whole(src.params.get("z_size"), "z_size")
    classes: list | None = src.params.get("classes")
    files = [_file(io, _one_file(io, url)) for url in src.urls]
    tables = [f for f in files if f.text]
    if len(files) == 1:
        if tables:
            raise ValueError(f"{files[0].url} is a text file and not an MRC (it starts {files[0].head[:40]!r}). A "
                             "particle table is bound as a label with two urls: the table and the MRC volume of "
                             "particle ids whose id k is the table's row k")
        if classes is not None:
            raise ValueError("classes names the classes of a particle table, and this array has one url, an MRC "
                             "file: add the table's url, or remove the param")
        return _Mrc(files[0], stack, bool(ids), None, z_offset, z_size)
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls are a text table; exactly one must be, and the other the "
                         "MRC volume of particle ids: " + "; ".join(
                             f"{f.url} {'is text' if f.text else 'is not text'} (it starts {f.head[:16]!r})"
                             for f in files))
    if ids is False:
        raise ValueError("ids: false with a particle table: the volume's values are looked up in the table as "
                         "ids, so they are ids. Remove the param")
    volume = next(f for f in files if not f.text)
    return _Mrc(volume, stack, True, _lut(_rows(tables[0]), classes, tables[0].url), z_offset, z_size)
