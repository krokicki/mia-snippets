"""One array of a MATLAB v7.3 MAT-file (HDF5 behind a 512-byte text header), read by range with h5py: a numeric
variable, or the array in one cell of a MATLAB table; a mask stored as floats is presented as integers with `ids`.

Written for the ODT reconstructions of Zenodo 8188948 (`REC_SH-SY5Y_1.mat` ... `_4.mat`), whose variables are

    RECON         single   the refractive index volume
    maskCellpose  logical in files 1 and 2, double (0.0 and 1.0) in files 3 and 4
    maskManual    table    columns Nucleoli, LS (file 3), one row, each cell a logical volume
    maskODTSAS    table    columns Cell, Nucleoli, LS, one row, each cell a logical volume

- `key` names the variable. An array of numbers is read as it is.
- A table is a MATLAB class object. Its dataset holds only a reference into the file's object table
  (`#subsystem#/MCOS`), which is decoded here: the table's `varnames`, `nrows` and `data`, a cell per column. A
  column whose rows are cells of one array each (`maskODTSAS.Cell{1}` in MATLAB) is read with `column: Cell`, and
  `row` where the table has more than one row. The array itself sits under `/#refs#` with a name that means
  nothing (`/#refs#/e`); it is found through the table, never by that name.
- `ids: true` presents an array of floats as the signed integers of its width (float64 -> int64), value for value,
  and a read that meets a value that is not a whole number raises: the array is then not a mask.
- MATLAB stores its dimensions reversed, so a (row, column, slice) volume is stored zxy and presented zyx.

Nothing is walked to open an array: the root's members, and for a table the object table and the cells of its
columns. A param that is missing or does not fit raises with what the file offers: its variables, each array with
MATLAB class, dtype and stored shape, each table with its columns and what their cells hold.

A read of a chunked array by range is planned (`_Chunks`, `_Ahead`). MATLAB cut `RECON` into chunks of every z of
24 columns of one row, so a 256 x 256 patch of one plane lies in 11 runs of 256 chunks, 8 MB each and 12 MB apart.
h5py asks for a chunk at a time, and `io` then fetches one 1 MiB block per request from a host that limits
requests. So before h5py reads, the byte ranges that hold the region's chunks are taken from the nodes above the
leaves of the dataset's chunk index and read through `io`, each as one read (a request per 8 MiB) and several at
once. The plan only brings bytes into `io`'s cache: h5py then reads the region as it always did, and fetches for
itself whatever a plan missed. What h5py reads outside a plan (the file's headers when it is opened, the object
table, a chunk a plan missed) comes a request of 8 MiB at a time instead of 1 MiB (`_Wide`): the headers of
these files lie in their last 10 MB, after `RECON`, which is then 2 requests and not 10.
"""
import struct
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from io import RawIOBase
from itertools import product
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import BinaryIO, Callable, Iterator, TypeVar

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mat73-variable-table-column-i900"
CANONICAL = "czyx"                  # the order every array is presented in
MATLAB_AXES = {2: "xy", 3: "zxy"}   # storage order of a MATLAB (row, column[, slice]) array: dimensions reversed
NUMERIC = ("double", "single", "logical", "int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64")
OBJECT = 0xDD000000                 # the first word of a class object's reference array
LISTED = 40                         # variables, columns or rows named in an error
BLOCK = 1 << 20                     # `io` keeps a file read by range in blocks of this size ...
PIECE = 8 * BLOCK                   # ... and asks for a run of missing ones in requests of up to this
AHEAD = 4                           # reads in flight at once, as many as `io` has requests
LONGEST = 4 * PIECE                 # one read ahead: a longer range is several
ROWS = 4096                         # runs of chunks planned one by one; a region of more is one range
NODES = 64                          # nodes of a chunk index read for a plan; an index of more is not planned
UNDEFINED = 0xFFFFFFFFFFFFFFFF      # the address of what a file has not allocated
Index = int | slice
T = TypeVar("T")


def _class(obj: h5py.Dataset | h5py.Group) -> str:
    """The MATLAB class a dataset or group was saved from ('' for one MATLAB did not write)."""
    cls = obj.attrs.get("MATLAB_class", b"")
    return cls.decode("latin-1") if isinstance(cls, bytes) else str(cls)


def _is_numbers(obj: object) -> bool:
    """An array of numbers: not text, not an empty array (whose dataset holds its dimensions), not an object."""
    return (isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biuf" and "MATLAB_empty" not in obj.attrs
            and "MATLAB_object_decode" not in obj.attrs and _class(obj) in NUMERIC + ("",))


def _is_object(obj: object) -> bool:
    """A class object (a table, a string, a datetime): a reference into the file's object table."""
    return isinstance(obj, h5py.Dataset) and int(obj.attrs.get("MATLAB_object_decode", 0)) == 3


def _what(obj: object) -> str:
    """What a dataset or group is, as an error says it: 'logical, uint8 [654, 654, 654]'."""
    if _is_numbers(obj):
        cls = _class(obj)
        return f"{cls + ', ' if cls else ''}{obj.dtype} {list(obj.shape)}"
    if isinstance(obj, h5py.Dataset) and "MATLAB_empty" in obj.attrs:
        return f"an empty {_class(obj) or 'array'}"
    if _is_object(obj):
        return f"an object of class {_class(obj)}"
    if isinstance(obj, h5py.Group):
        names = list(obj)
        return f"a {_class(obj) or 'group'} ({', '.join(names[:8])}{', ...' if len(names) > 8 else ''})"
    if isinstance(obj, h5py.Dataset):
        return f"a {_class(obj) or 'dataset'} array ({obj.dtype} {list(obj.shape)})"
    return "nothing"


def _cells(f: h5py.File, obj: object) -> list[h5py.Dataset | h5py.Group] | None:
    """The contents of a MATLAB cell array in storage order, or None when `obj` is not a cell array."""
    if not isinstance(obj, h5py.Dataset) or _class(obj) != "cell":
        return None
    if "MATLAB_empty" in obj.attrs or obj.dtype.kind != "O":
        return []
    return [f[ref] for ref in np.ravel(obj[()])]


def _text(obj: object) -> str | None:
    """A MATLAB char array as text, or None when `obj` is not one."""
    if not isinstance(obj, h5py.Dataset) or _class(obj) != "char":
        return None
    if "MATLAB_empty" in obj.attrs:
        return ""
    return "".join(chr(int(c)) for c in np.ravel(obj[()]))


def _count(obj: object) -> int | None:
    """A MATLAB scalar that is a whole number (a table's `nrows`), or None."""
    if not _is_numbers(obj) or obj.size != 1:
        return None
    v = float(np.ravel(obj[()])[0])
    return int(v) if v.is_integer() and v >= 0 else None


class _Objects:
    """The file's class objects: the object table MATLAB keeps in `#subsystem#/MCOS`, a cell array whose first
    cell is the table itself (class names, objects, and per object the cells that hold its saved properties)
    and whose other cells are those property values."""

    def __init__(self, f: h5py.File) -> None:
        sub = f.get("#subsystem#/MCOS")
        if not isinstance(sub, h5py.Dataset) or sub.dtype.kind != "O" or sub.size < 2:
            raise ValueError("the file has no object table ('#subsystem#/MCOS'), which holds what its class "
                             "objects were saved with")
        self._f = f
        self._refs = np.ravel(sub[()])
        head = f[self._refs[0]]
        if not isinstance(head, h5py.Dataset) or head.dtype.kind != "u" or head.size < 40:
            raise ValueError("the first cell of '#subsystem#/MCOS' is not the object table's bytes")
        m = self._m = np.ravel(head[()]).astype(np.uint8).tobytes()
        version, count = struct.unpack_from("<II", m, 0)
        self._offs = offs = struct.unpack_from("<8I", m, 8)
        if not 2 <= version <= 4 or not 40 <= offs[0] <= offs[1] <= offs[2] <= offs[3] <= offs[4] <= len(m):
            raise ValueError(f"the object table is of a layout this snippet does not know (version {version}, "
                             f"segments at {list(offs)} of {len(m)} bytes)")
        self._names: list[str] = []
        p = 40
        for _ in range(count):
            end = m.find(b"\0", p, offs[0])
            if end < 0:
                raise ValueError(f"the object table names {count} strings and holds {len(self._names)}")
            self._names.append(m[p:end].decode("latin-1"))
            p = end + 1
        self._classes = np.frombuffer(m, "<u4", (offs[1] - offs[0]) // 16 * 4, offs[0]).reshape(-1, 4)
        self._objects = np.frombuffer(m, "<u4", (offs[3] - offs[2]) // 24 * 6, offs[2]).reshape(-1, 6)

    def _name(self, index: int) -> str:
        if not 1 <= index <= len(self._names):
            raise ValueError(f"the object table refers to string {index} of {len(self._names)}")
        return self._names[index - 1]

    def _block(self, start: int, end: int, index: int) -> dict[str, h5py.Dataset | h5py.Group]:
        """The index-th property block of one segment: (name, kind, value) triples. Kind 1 is a value kept in a
        cell of '#subsystem#/MCOS'; the other kinds (a flag, a string) hold nothing this snippet reads."""
        p, k = start, 0
        while p + 4 <= end:
            n, = struct.unpack_from("<I", self._m, p)
            if p + 4 + 12 * n > end:
                break
            if k == index:
                out: dict[str, h5py.Dataset | h5py.Group] = {}
                for name, kind, value in np.frombuffer(self._m, "<u4", 3 * n, p + 4).reshape(n, 3).tolist():
                    if kind == 1 and 2 + value < len(self._refs):
                        out[self._name(name)] = self._f[self._refs[2 + value]]
                return out
            p, k = p + ((4 + 12 * n + 7) & ~7), k + 1
        raise ValueError(f"the object table has no property block {index}")

    def properties(self, ds: h5py.Dataset) -> tuple[str, dict[str, h5py.Dataset | h5py.Group]]:
        """(class name, saved properties by name) of the one object the variable `ds` refers to."""
        ref = [int(v) for v in np.ravel(ds[()])]
        if len(ref) < 5 or ref[0] != OBJECT or len(ref) < ref[1] + 4:
            raise ValueError(f"its reference {ref[:8]} is not one into the object table")
        dims = ref[2:2 + ref[1]]
        if int(np.prod(dims)) != 1 or len(ref) != ref[1] + 4:
            raise ValueError(f"it is an array of {' x '.join(str(d) for d in dims)} objects, not one")
        oid = ref[2 + ref[1]]
        if not 1 <= oid < len(self._objects):
            raise ValueError(f"it names object {oid} and the file has {len(self._objects) - 1}")
        cid, _, _, type1, type2, _ = (int(v) for v in self._objects[oid])
        cls = self._name(int(self._classes[cid][1])) if 1 <= cid < len(self._classes) else ""
        o = self._offs
        return cls, (self._block(o[1], o[2], type1) if type1 else self._block(o[3], o[4], type2))


class _Table:
    """A MATLAB table as it was saved: its column names and, per column, what holds the column's rows."""

    def __init__(self, f: h5py.File, key: str, ds: h5py.Dataset) -> None:
        self._f, self.key = f, key
        try:
            cls, props = _Objects(f).properties(ds)
            names = [_text(c) for c in _cells(f, props.get("varnames")) or []]
            data = _cells(f, props.get("data"))
            rows = _count(props.get("nrows"))
            if cls != "table" or data is None or rows is None:
                raise ValueError(f"the object is of class {cls!r}, saved with the properties {sorted(props)}; a "
                                 "table is saved with data, varnames and nrows")
            if len(names) != len(data) or None in names:
                raise ValueError(f"the table names {len(names)} columns and holds {len(data)}")
        except (ValueError, KeyError, struct.error) as e:
            raise ValueError(f"variable {key!r} is a MATLAB object that cannot be read as a table: "
                             f"{e.args[0] if e.args else e}") from e
        self.rows: int = rows
        self.columns: dict[str, h5py.Dataset | h5py.Group] = dict(zip(names, data))

    def cells(self, column: str) -> list[h5py.Dataset | h5py.Group] | None:
        """The column's rows where each is a cell, else None (a column of numbers or text, a row per index)."""
        found = _cells(self._f, self.columns[column])
        return found if found is not None and len(found) == self.rows else None

    def offers(self) -> str:
        """The table's rows and columns, each column with what the cell of its first row holds, as an error
        names them."""
        shown = []
        for name, obj in list(self.columns.items())[:LISTED]:
            found = self.cells(name)
            shown.append(f"{name!r} ({_what(found[0])})" if found else
                         f"{name!r} (not cells of one array each: {_what(obj)})")
        more = f" and {len(self.columns) - LISTED} more" if len(self.columns) > LISTED else ""
        rows = "1 row" if self.rows == 1 else f"{self.rows} rows (what row 1 holds is shown)"
        return f"a table of {rows} with the columns {', '.join(shown) or 'none'}{more}"

    def array(self, column: object, row: object) -> tuple[h5py.Dataset, str]:
        """The array in the cell at (row, column), and how an error names it."""
        if not isinstance(column, str) or column not in self.columns:
            asked = "params.column is needed: the table's column to read" if column is None else \
                f"params.column {column!r} is not a column of the table"
            raise KeyError(f"{asked}; {self.key!r} is {self.offers()}")
        found = self.cells(column)
        if found is None:
            raise ValueError(f"column {column!r} of table {self.key!r} is {_what(self.columns[column])}, a row of "
                             "the table per index: this snippet reads a column whose rows are cells that hold one "
                             f"array each; {self.key!r} is {self.offers()}")
        if row is None and self.rows == 1:
            row = 1
        if isinstance(row, bool) or not isinstance(row, int) or not 1 <= row <= self.rows:
            held = ", ".join(f"{k + 1}: {_what(c)}" for k, c in enumerate(found[:LISTED]))
            raise ValueError(f"params.row {row!r} does not fit table {self.key!r}, whose rows are 1..{self.rows}: it "
                             "takes a whole number counted as MATLAB counts rows, and may be left out only for a "
                             f"table of one row. Column {column!r} holds, by row: {held}"
                             f"{' ...' if self.rows > LISTED else ''}")
        ds = found[row - 1]
        where = f"row {row} of column {column!r} of table {self.key!r}"
        if not _is_numbers(ds):
            raise ValueError(f"{where} holds {_what(ds)}, not an array of numbers; {self.key!r} is {self.offers()}")
        return ds, where


def _offers(f: h5py.File) -> str:
    """The file's variables as an error names them: arrays of numbers with class, dtype and stored shape, tables
    with their columns, anything else by what it is. MATLAB's own groups ('#refs#', '#subsystem#') are left out."""
    shown: list[str] = []

    def visit(group: h5py.Group, prefix: str) -> None:
        for name, obj in group.items():
            if name.startswith("#") or len(shown) > LISTED:
                continue
            if isinstance(obj, h5py.Group) and _class(obj) in ("struct", ""):
                visit(obj, f"{prefix}{name}/")      # a struct's fields are datasets of their own
            elif _is_object(obj) and _class(obj) == "table":
                try:
                    shown.append(f"{prefix}{name} ({_Table(f, prefix + name, obj).offers()})")
                except ValueError as e:
                    shown.append(f"{prefix}{name} ({e})")
            else:
                shown.append(f"{prefix}{name} ({_what(obj)})")

    visit(f, "")
    more = " ..." if len(shown) > LISTED else ""
    return (f"the file's variables (MATLAB class, dtype, stored shape): "
            f"{'; '.join(shown[:LISTED]) or 'none'}{more}")


class _Ahead:
    """Byte ranges of a file read by range, brought into `io`'s cache ahead of h5py: each range one read, which
    `io` makes one request per PIECE of the blocks it does not hold, and AHEAD reads at once."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._url = io, url
        self._free: SimpleQueue[BinaryIO] = SimpleQueue()    # handles not in use: each read has one to itself
        self._held: set[int] = set()                         # blocks read ahead before

    def at(self, start: int, count: int) -> bytes:
        """`count` bytes of the file from `start` (fewer at its end)."""
        try:
            fh = self._free.get_nowait()
        except Empty:
            fh = self._io.open(self._url)
        try:
            fh.seek(start)
            return fh.read(count)
        finally:
            self._free.put(fh)

    def cover(self, start: int, end: int) -> None:
        """Before a read of [start, end): if it needs a block not read ahead before, read ahead from that block
        to the end of the read, and no less than a PIECE."""
        missing = [b for b in range(start // BLOCK, (end - 1) // BLOCK + 1) if b not in self._held]
        if missing:
            self.fetch([(missing[0] * BLOCK, max(end, missing[0] * BLOCK + PIECE))])

    def together(self, work: Callable[[int], T], items: list[int]) -> list[T]:
        """`work` on each item, AHEAD at once; the results in the items' order."""
        if len(items) < 2:
            return [work(item) for item in items]
        with ThreadPoolExecutor(min(AHEAD, len(items))) as pool:
            return list(pool.map(work, items))

    def fetch(self, spans: list[tuple[int, int]]) -> None:
        """Bring the byte ranges [start, end) into the cache. Ranges that touch or share a block are one read,
        and so are two that one read takes in no more requests than two would; the bytes are not kept here."""
        blocks = sorted({b for start, end in spans for b in range(start // BLOCK, (end - 1) // BLOCK + 1)}
                        - self._held)
        runs: list[list[int]] = []                           # [first block, block after the last]
        for b in blocks:
            if runs and b == runs[-1][1]:
                runs[-1][1] = b + 1
            else:
                runs.append([b, b + 1])
        k = 1
        while k < len(runs):                                 # two runs as one, the blocks between them with them
            (first, mid), (start, last) = runs[k - 1], runs[k]
            if _requests(last - first) <= _requests(mid - first) + _requests(last - start):
                runs[k - 1:k + 1] = [[first, last]]
            else:
                k += 1
        step = LONGEST // BLOCK
        reads = [(b, min(last, b + step)) for first, last in runs for b in range(first, last, step)]
        self.together(lambda k: len(self.at(reads[k][0] * BLOCK, (reads[k][1] - reads[k][0]) * BLOCK)),
                      list(range(len(reads))))
        self._held.update(b for first, last in reads for b in range(first, last))


class _Wide(RawIOBase):
    """The file as h5py reads it. A read that needs a block not read before brings the PIECE from that block
    on with it, in one request: what h5py asks for next is mostly beside what it asked for last."""

    def __init__(self, fh: BinaryIO, ahead: _Ahead) -> None:
        self._fh, self._ahead = fh, ahead

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._fh.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._fh.seek(pos, whence)

    def readinto(self, b: bytearray | memoryview) -> int:
        start, count = self._fh.tell(), memoryview(b).nbytes
        if count:
            self._ahead.cover(start, start + count)
        return self._fh.readinto(b)

    def read(self, n: int | None = -1) -> bytes:
        start = self._fh.tell()
        if n is not None and n > 0:
            self._ahead.cover(start, start + n)
        return self._fh.read(n)


def _requests(blocks: int) -> int:
    """The requests `io` makes for a run of that many missing blocks."""
    return -(-blocks * BLOCK // PIECE)


class _Chunks:
    """Where the chunks of one dataset lie in the file, as near as its chunk index says above its leaves.

    The index is a version 1 B-tree (what MATLAB and h5py write by default): its leaves name each chunk's
    address, and lie in the file among the chunks they name, a leaf after the first few of its own chunks.
    Reading the leaves a region needs would cost a request each, so only the nodes above them are read, once
    per array: they give every leaf's first chunk and address, and the chunks of a leaf are taken to lie
    between the leaf before it and the leaf after it. That is how HDF5 lays out a dataset written from its
    start to its end; where a file is laid out otherwise a range misses chunks, and h5py fetches those itself.
    Raises ValueError for an index that is not of this kind, or has more than NODES nodes above its leaves."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, ahead: _Ahead) -> None:
        self._at, self._base = ahead.at, int(f.userblock_size)     # the file's addresses count from its superblock
        self._chunks: tuple[int, ...] = tuple(int(c) for c in ds.chunks)
        rank = len(self._chunks)
        stat = h5py.h5g.get_objinfo(ds.id)                   # the address of the dataset's object header
        if tuple(f.id.get_create_plist().get_sizes()) != (8, 8) or stat.objno[1]:
            raise ValueError("addresses in the file are not 8 bytes")
        layout = next((body for kind, body in self._messages(int(stat.objno[0])) if kind == 0x0008), b"")
        if len(layout) < 11 + 4 * (rank + 1) or layout[:3] != bytes([3, 2, rank + 1]):
            raise ValueError("no version 3 layout message of a chunked dataset")
        self._root, = struct.unpack_from("<Q", layout, 3)
        if self._root == UNDEFINED or struct.unpack_from(f"<{rank}I", layout, 11) != self._chunks:
            raise ValueError("the layout message is not this dataset's, or no chunk is written")
        self._entry = np.dtype([("size", "<u4"), ("mask", "<u4"), ("at", "<u8", (rank + 1,)), ("child", "<u8")])
        self._node_bytes: int = 24 + 2 * 32 * 8 + (2 * 32 + 1) * (8 + 8 * (rank + 1))    # a node of the default width
        level, entries = self._node(self._root)
        count = 1
        while level > 1:        # down to the nodes whose children are the leaves
            children = [int(c) for c in entries["child"]]
            count += len(children)
            if count > NODES:
                raise ValueError(f"the chunk index has more than {NODES} nodes above its leaves")
            # the nodes of a small dataset lie side by side and come in one request, those of a large one apart
            ahead.fetch([(self._base + c, self._base + c + self._node_bytes) for c in children])
            below = [self._node(c) for c in children]
            if {lv for lv, _ in below} != {level - 1}:
                raise ValueError("the chunk index is not a tree of one depth")
            level, entries = level - 1, np.concatenate([e for _, e in below])
        self._leaves: bool = level == 1                      # the entries are leaves, or (a tree of one node) chunks
        self._first: list[tuple[int, ...]] = [tuple(int(v) for v in row[:rank]) for row in entries["at"]]
        self._where: list[int] = [int(v) for v in entries["child"]]
        self._bytes: list[int] = [int(v) for v in entries["size"]]
        steps = [abs(b - a) for a, b in zip(self._where, self._where[1:])]
        self._reach: int = max(steps, default=0)             # how far the chunks of the last leaf may lie past it

    def _messages(self, address: int) -> Iterator[tuple[int, bytes]]:
        """(type, body) of each message of a version 1 object header, through its continuation blocks."""
        version, _, count, _, size = struct.unpack("<BBHII", self._at(self._base + address, 12))
        if version != 1 or size > BLOCK:
            raise ValueError("not a version 1 object header")
        blocks = [(self._base + address + 16, size)]
        for start, length in blocks:                         # a continuation message adds a block
            data, p = self._at(start, length), 0
            while p + 8 <= len(data) and count > 0:
                kind, n = struct.unpack_from("<HH", data, p)
                body = data[p + 8:p + 8 + n]
                if kind == 0x0010 and len(body) >= 16 and len(blocks) < 64:
                    offset, length = struct.unpack_from("<QQ", body)
                    blocks.append((self._base + offset, min(length, BLOCK)))
                yield kind, body
                p, count = p + 8 + n, count - 1

    def _node(self, address: int) -> tuple[int, np.ndarray]:
        """(level, entries) of one node of the index: per entry the first chunk under it (its size in the file
        and its offsets in the array) and the address of the child, a node or at level 0 the chunk."""
        signature, kind, level, used = struct.unpack("<4sBBH", self._at(self._base + address, 8))
        if signature != b"TREE" or kind != 1 or not used:
            raise ValueError("not a node of a chunk index")
        body = self._at(self._base + address + 24, used * self._entry.itemsize)
        if len(body) != used * self._entry.itemsize:
            raise ValueError("a node of the chunk index is cut short")
        return level, np.frombuffer(body, self._entry)

    def _span(self, low: tuple[int, ...], high: tuple[int, ...]) -> tuple[int, int]:
        """A byte range for the chunks from `low` to `high` (their offsets in the array, in index order)."""
        a = max(bisect_right(self._first, low) - 1, 0)
        b = max(bisect_right(self._first, high) - 1, a)
        if not self._leaves:                                 # the chunks themselves
            start = min(self._where[a:b + 1])
            end = max(at + n for at, n in zip(self._where[a:b + 1], self._bytes[a:b + 1]))
        else:
            # the first two leaves were made when the first one filled, after its chunks and some of the second's
            start = self._root if a < 2 else min(self._where[a - 1], self._where[a])
            after = self._where[b + 1] if b + 1 < len(self._where) else self._where[b] + self._reach
            end = max(self._where[b], after) + self._node_bytes
        return self._base + start, self._base + end

    def spans(self, index: list[Index]) -> list[tuple[int, int]]:
        """Byte ranges for the chunks under a hyperslab (per axis a number, or a slice with a positive step)."""
        axes: list[range] = []
        for sel, c in zip(index, self._chunks):
            first, last = (sel.start, sel.stop - 1) if isinstance(sel, slice) else (sel, sel)
            if last < first:
                return []
            axes.append(range(first // c * c, last // c * c + 1, c))
        ends = (axes[-1][0],), (axes[-1][-1],)
        if int(np.prod([len(a) for a in axes[:-1]])) > ROWS:
            rows = [(tuple(a[0] for a in axes[:-1]), tuple(a[-1] for a in axes[:-1]))]
        else:               # along the last axis the chunks follow one another in the index: a run per row of it
            rows = [(row, row) for row in product(*axes[:-1])]
        return [self._span(low + ends[0], high + ends[1]) for low, high in rows]


class _Variable:
    """One array of numbers of the file, presented in czyx order."""
    voxel_size_nm: dict[str, float] | None = None       # a MAT-file has no place for one

    def __init__(self, f: h5py.File, ds: h5py.Dataset, where: str, access: str, axes: object, ids: bool,
                 ahead: _Ahead | None) -> None:
        self._f, self._ds, self._where = f, ds, where
        self._ahead: _Ahead | None = ahead if ds.chunks else None    # a file read by range, and chunks to plan
        self._chunks: _Chunks | None = None
        stored = [int(n) for n in ds.shape]
        if axes is None:
            if not _class(ds):
                raise ValueError(f"{where} ({ds.dtype} {stored}) was not written by MATLAB (it has no MATLAB_class "
                                 "attribute), so its storage order is not MATLAB's; set params.axes, one czyx "
                                 "letter per dimension in storage order")
            axes = MATLAB_AXES.get(ds.ndim)
            if axes is None:
                raise ValueError(f"{where} has rank {ds.ndim}, stored as {stored} (MATLAB's dimensions reversed); "
                                 "set params.axes, one czyx letter per dimension in storage order, with a reason "
                                 "in the binding")
        if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
                or not set(axes) <= set(CANONICAL) or not {"y", "x"} <= set(axes)):
            raise ValueError(f"params.axes {axes!r} does not fit {where}, stored as {stored}: it takes {ds.ndim} "
                             f"different letters of {CANONICAL!r}, y and x among them, one per dimension in storage "
                             "order (MATLAB's order reversed)")
        self._stored: str = axes
        self.axes: str = "".join(a for a in CANONICAL if a in axes)
        self.shape: tuple[int, ...] = tuple(stored[axes.index(a)] for a in self.axes)
        self._ids = ids and ds.dtype.kind == "f"
        self.dtype: np.dtype = np.dtype(f"i{ds.dtype.itemsize}") if self._ids else np.dtype(ds.dtype)
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Index]) -> np.ndarray:
        index: list[Index] = []
        kept: list[str] = []            # the axes the block keeps, in storage order
        undo: list[slice] = []          # per kept axis: reverse what was read forwards
        for a, n in zip(self._stored, self._ds.shape):
            sel, backwards = _index(region.get(a, slice(None)), int(n))
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        self._plan(index)
        block = np.asarray(self._ds[tuple(index)])      # one hyperslab: only the chunks under the region
        if self._ids:
            block = self._whole(block)
        return np.array(block[tuple(undo)].transpose([kept.index(a) for a in CANONICAL if a in kept]), order="C")

    def _plan(self, index: list[Index]) -> None:
        """Read ahead the byte ranges that hold the region's chunks, where the array's chunk index is one
        `_Chunks` knows; an array whose index is of another kind is read by h5py alone."""
        if self._ahead is None:
            return
        if self._chunks is None:
            try:
                self._chunks = _Chunks(self._f, self._ds, self._ahead)
            except (ValueError, struct.error):
                self._ahead = None
                return
        self._ahead.fetch(self._chunks.spans(index))

    def _whole(self, block: np.ndarray) -> np.ndarray:
        """Float values as integers; a value that is not a whole number of the integer type is not an id."""
        with np.errstate(invalid="ignore"):
            out = block.astype(self.dtype)
        bad = ~np.isfinite(block) | (out != block)
        if bad.any():
            values = ", ".join(repr(float(v)) for v in np.unique(block[bad])[:5])
            raise ValueError(f"params.ids: {self._where} holds values that are not whole numbers of {self.dtype} "
                             f"in the region read ({int(bad.sum())} of {block.size}, e.g. {values}); it is stored "
                             f"as {self._ds.dtype} and is not a mask or an array of ids. Bind it without ids as "
                             "an image, or bind the variable that is the mask")
        return out


def _index(sel: Index, n: int) -> tuple[Index, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    the rows it reads come out in the opposite order to the one asked for."""
    if not isinstance(sel, slice):
        return range(n)[sel], False             # IndexError when out of range, like numpy
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py, which finds the HDF5 superblock behind MATLAB's 512-byte header."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}. This snippet reads MATLAB v7.3 "
                      "MAT-files, which start 'MATLAB 7.3 MAT-file'; one that starts 'MATLAB 5.0 MAT-file' is "
                      "not HDF5 and is not read here") from e


def _array(f: h5py.File, access: str, params: dict, ahead: _Ahead | None) -> _Variable:
    key, column, row, ids = params.get("key"), params.get("column"), params.get("row"), params.get("ids", False)
    if not isinstance(ids, bool):
        raise ValueError(f"params.ids must be true or false, got {ids!r}")
    if not isinstance(key, str) or not key.strip("/") or key.strip("/").startswith("#"):
        asked = "params.key is needed: the name of the variable to read" if key is None else \
            f"params.key {key!r} is not the name of a variable"
        raise ValueError(f"{asked}; {_offers(f)}")
    key = key.strip("/")
    obj = f.get(key)
    if obj is None:
        raise KeyError(f"no variable {key!r} in the file; {_offers(f)}")
    if _is_object(obj):
        ds, where = _Table(f, key, obj).array(column, row)
    elif column is not None or row is not None:
        raise ValueError(f"params.column and params.row name a cell of a table, and variable {key!r} is "
                         f"{_what(obj)}; leave them out to read it, or name a table as key; {_offers(f)}")
    elif not _is_numbers(obj):
        raise ValueError(f"variable {key!r} is {_what(obj)}, not an array of numbers; {_offers(f)}")
    else:
        ds, where = obj, f"variable {key!r}"
    return _Variable(f, ds, where, access, params.get("axes"), ids, ahead)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array of one MAT-file, got {len(src.urls)} urls; bind each file's "
                         "arrays as arrays of their own")
    url = src.urls[0]
    ahead: _Ahead | None = None
    try:
        fh: BinaryIO = io.open(url)
        try:
            fh.fileno()     # a whole file in the cache, read in place: nothing to read ahead
        except OSError:
            ahead = _Ahead(io, url)
            fh = _Wide(fh, ahead)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    try:
        return _array(f, access, src.params, ahead)
    except BaseException:
        f.close()
        raise
