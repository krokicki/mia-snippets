"""Cell outlines of a Swain-lab `cTimelapse` (a MATLAB class object saved in a v5 MAT-file), filled as instance
ids on the grid of the PNG frames they were drawn on, one z plane per time point (`zyx`); with `image`, those
PNG frames themselves.

A `cTimelapse.mat` of the segmentation software (github.com/pswain/segmentation-software) holds one object of
class `timelapseTraps`. MATLAB keeps a class object's properties in the file's subsystem element (MCOS), which is
decoded here with numpy and zlib. Of the object this snippet reads:

- `cTimepoint(t).filename{c}`: the image file of time point t and channel c (`channelNames{c}`);
- `cTimepoint(t).trapLocations(k).xcenter/ycenter` and `cTrapSize.bb_width/bb_height`: the box of trap k;
- `cTimepoint(t).trapInfo(k).cell(i).segmented`: the outline of cell i, a sparse logical image of the trap box;
- `cTimepoint(t).trapInfo(k).cellLabel(i)`: the cell's tracking label, unique in its trap;
- `image_rotation`, `imSize`: the software rotates a frame before it works on it, and the outlines are on the
  rotated grid. They are turned back here onto the grid of the stored PNG.

An optional second url is the deposit's curation object (class `experimentCompareObject`), whose
`curatedtimepointTraps{position}` marks the (time point, trap) pairs a person curated; only those are painted.

The zip is read through `io.open` of the zip itself: a zip over 4 GiB written without zip64 records keeps member
offsets modulo 2**32, which are unwrapped here in directory order and checked against the local headers. A member
is one read, its local header and data together, so it costs the host one request.
"""
import struct
import zlib

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MI = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 9: "f8", 12: "i8", 13: "u8", 16: "u1",
      17: "u2", 18: "u4"}                           # MAT-file data types as numpy types
MATRIX, COMPRESSED = 14, 15
CELL, STRUCT, OBJECT, CHAR, SPARSE, OPAQUE = 1, 2, 3, 4, 5, 17
ID_STEP = 10000                                     # id = trap * ID_STEP + cellLabel
PNG = b"\x89PNG\r\n\x1a\n"
HEADER_SLACK = 1024                                 # bytes read past a local header as guessed, for a longer extra field


# ---------------------------------------------------------------------------------------------- MAT v5 and MCOS

class _Struct:
    """A MATLAB struct array: `fields[name]` lists the field's values, one per element in column order."""

    def __init__(self, dims: tuple[int, ...], fields: dict[str, list]):
        self.dims, self.fields, self.count = dims, fields, int(np.prod(dims))

    def get(self, name: str, k: int = 0) -> object:
        values = self.fields.get(name)
        return values[k] if values is not None and k < len(values) else None


class _Sparse:
    """A MATLAB sparse matrix: the row indices `ir` of the stored elements, column starts `jc`, and whether each
    stored element is nonzero."""

    def __init__(self, shape: tuple[int, ...], ir: np.ndarray, jc: np.ndarray, on: np.ndarray):
        self.shape, self.ir, self.jc, self.on = shape, ir, jc, on

    def dense(self) -> np.ndarray:
        out = np.zeros(self.shape, bool)
        n = int(self.jc[-1]) if len(self.jc) else 0
        cols = np.repeat(np.arange(len(self.jc) - 1), np.diff(self.jc.astype(np.int64)))
        if len(self.ir) < n or len(self.on) < n:
            raise ValueError(f"a sparse matrix of {n} stored elements with {len(self.ir)} row indices and "
                             f"{len(self.on)} values")
        out[self.ir[:n][self.on[:n]], cols[self.on[:n]]] = True
        return out


class _Opaque:
    """A reference to class objects: the class name and the reference array (ids into the MCOS subsystem)."""

    def __init__(self, cls: str, meta: object):
        self.cls, self.meta = cls, meta


class _Mat:
    """The elements of a MAT v5 byte stream."""

    def __init__(self, buf: bytes, order: str):
        self.b, self.o = buf, order

    def tag(self, p: int) -> tuple[int, int, int, int]:
        """(type, byte count, data offset, next element) of the element at p."""
        word, = struct.unpack_from(self.o + "I", self.b, p)
        if word >> 16:                              # a small element: type and count share the first word
            return word & 0xFFFF, word >> 16, p + 4, p + 8
        n, = struct.unpack_from(self.o + "I", self.b, p + 4)
        return word, n, p + 8, p + 8 + ((n + 7) & ~7)

    def numeric(self, p: int) -> tuple[np.ndarray, int]:
        t, n, d, nxt = self.tag(p)
        if t not in MI:
            raise ValueError(f"MAT-file data type {t} where numbers were expected")
        dt = np.dtype(MI[t]).newbyteorder(self.o)
        return np.frombuffer(self.b, dt, n // dt.itemsize, d), nxt

    def element(self, p: int) -> tuple[str, object, int]:
        """(name, value, next element) of the element at p."""
        t, n, d, nxt = self.tag(p)
        if t == COMPRESSED:
            name, value, _ = _Mat(zlib.decompress(self.b[d:d + n]), self.o).element(0)
            return name, value, d + n               # a compressed element is not padded
        if t != MATRIX:
            return "", self.numeric(p)[0], nxt
        if n == 0:
            return "", np.zeros((0, 0)), nxt
        return (*self.matrix(d), nxt)

    def matrix(self, p: int) -> tuple[str, object]:
        flags, p = self.numeric(p)
        cls, logical = int(flags[0]) & 0xFF, bool(int(flags[0]) & 0x200)
        if cls == OPAQUE:                           # name, type system ("MCOS"), class name, reference array
            name, p = self.numeric(p)
            _, p = self.numeric(p)
            cname, p = self.numeric(p)
            return name.tobytes().decode("latin-1"), _Opaque(cname.tobytes().decode("latin-1"), self.element(p)[1])
        dims, p = self.numeric(p)
        dims = tuple(int(x) for x in dims)
        name, p = self.numeric(p)
        name, count = name.tobytes().decode("latin-1"), int(np.prod(dims))
        if cls == CELL:
            out = np.empty(count, object)
            for k in range(count):
                _, out[k], p = self.element(p)
            return name, out
        if cls in (STRUCT, OBJECT):
            if cls == OBJECT:
                _, p = self.numeric(p)
            length, p = self.numeric(p)
            raw, p = self.numeric(p)
            raw, length = raw.tobytes(), int(length[0])
            names = [raw[i:i + length].split(b"\0")[0].decode("latin-1") for i in range(0, len(raw), length)]
            fields: dict[str, list] = {f: [] for f in names}
            for _ in range(count):
                for f in names:
                    _, value, p = self.element(p)
                    fields[f].append(value)
            return name, _Struct(dims, fields)
        if cls == SPARSE:
            ir, p = self.numeric(p)
            jc, p = self.numeric(p)
            _, n, d, _ = self.tag(p)
            # a logical sparse matrix keeps one byte per stored element, whatever type its tag names
            on = np.frombuffer(self.b, np.uint8, n, d) != 0 if logical else self.numeric(p)[0] != 0
            return name, _Sparse(dims, ir, jc, on)
        real, p = self.numeric(p)
        if cls == CHAR:
            return name, real.tobytes().decode("utf-8", "replace") if real.dtype.itemsize == 1 \
                else "".join(chr(int(c)) for c in real)
        a = real.reshape(dims, order="F")
        return name, a.astype(bool) if logical else a


class _Objects:
    """The class objects of one MAT-file: its variables and the MCOS subsystem that holds their properties."""

    def __init__(self, buf: bytes, url: str):
        if len(buf) < 136 or not buf.startswith(b"MATLAB 5.0 MAT-file") or buf[126:128] not in (b"IM", b"MI"):
            raise ValueError(f"{url} is not a MATLAB v5 MAT-file (starts {buf[:20]!r}); a v7.3 file is HDF5")
        self.url = url
        self.o = "<" if buf[126:128] == b"IM" else ">"
        at, = struct.unpack_from(self.o + "Q", buf, 116)
        mat, p, blob = _Mat(buf, self.o), 128, None
        self.variables: dict[str, object] = {}
        while p < len(buf):
            name, value, nxt = mat.element(p)
            if p == at:
                blob = value
            else:
                self.variables[name] = value
            p = nxt
        if not isinstance(blob, np.ndarray):
            raise ValueError(f"{url} has no subsystem element, so it holds no class objects; its variables are "
                             f"{self._offered()}")
        b = blob.tobytes()
        top = _Mat(b[8:], "<" if b[2:4] == b"IM" else ">").element(0)[1]
        wrapper = top.get("MCOS") if isinstance(top, _Struct) else None
        if not isinstance(wrapper, _Opaque) or not isinstance(wrapper.meta, np.ndarray):
            raise ValueError(f"{url}: the subsystem element holds no MCOS object data")
        self.cells = wrapper.meta                   # cell 0: the object table; 2..: property values; -1: defaults
        m = self.m = self.cells[0].tobytes()
        nstr, = struct.unpack_from(self.o + "I", m, 4)
        self.offs = struct.unpack_from(self.o + "8I", m, 8)
        self.names, p = [], 40
        for _ in range(nstr):
            e = m.index(b"\0", p)
            self.names.append(m[p:e].decode("latin-1"))
            p = e + 1
        u4 = np.dtype(self.o + "u4")
        self.classes = np.frombuffer(m, u4, (self.offs[1] - self.offs[0]) // 4, self.offs[0]).reshape(-1, 4)
        self.objects = np.frombuffer(m, u4, (self.offs[3] - self.offs[2]) // 4, self.offs[2]).reshape(-1, 6)

    def _offered(self) -> str:
        shown = [f"{n!r} ({'an object of class ' + v.cls if isinstance(v, _Opaque) else type(v).__name__})"
                 for n, v in self.variables.items()]
        return ", ".join(shown) or "none"

    def _block(self, start: int, end: int, index: int) -> dict[str, object]:
        """The index-th property block of a segment of the object table: name, kind, value triples."""
        p, k = start, 0
        while p < end:
            n, = struct.unpack_from(self.o + "I", self.m, p)
            if k == index:
                out: dict[str, object] = {}
                rows = np.frombuffer(self.m, np.dtype(self.o + "u4"), 3 * n, p + 4).reshape(n, 3)
                for name, kind, value in rows.tolist():
                    out[self.names[name - 1]] = self.cells[2 + value] if kind == 1 else bool(value) if kind == 2 \
                        else self.names[value - 1]
                return out
            p, k = p + ((4 + 12 * n + 7) & ~7), k + 1
        raise ValueError(f"{self.url}: the MCOS object table has no property block {index}")

    def properties(self, cls: str) -> dict[str, object]:
        """The properties of the file's one object of class `cls`: the class defaults, then what was saved."""
        found = [(n, v) for n, v in self.variables.items() if isinstance(v, _Opaque) and v.cls == cls]
        if len(found) != 1:
            raise ValueError(f"{self.url} holds {len(found)} objects of class {cls}; its variables are "
                             f"{self._offered()}")
        name, ref = found[0]
        meta = np.asarray(ref.meta).ravel()
        if len(meta) < 5 or int(meta[0]) != 0xDD000000 or int(np.prod(meta[2:2 + int(meta[1])])) != 1:
            raise ValueError(f"{self.url}: variable {name!r} is not one {cls} object (reference {meta[:8].tolist()})")
        oid = int(meta[2 + int(meta[1])])
        if not 0 < oid < len(self.objects):
            raise ValueError(f"{self.url}: variable {name!r} names object {oid}, the file has {len(self.objects) - 1}")
        cid, _, _, type1, type2, _ = (int(x) for x in self.objects[oid])
        props: dict[str, object] = {}
        defaults = self.cells[-1][cid] if isinstance(self.cells[-1], np.ndarray) and cid < len(self.cells[-1]) else None
        if isinstance(defaults, _Struct) and defaults.count:
            props.update({f: v[0] for f, v in defaults.fields.items()})
        if type1:
            props.update(self._block(self.offs[1], self.offs[2], type1))
        elif type2:
            props.update(self._block(self.offs[3], self.offs[4], type2))
        return props


def _numbers(v: object) -> list[float]:
    return [float(x) for x in np.asarray(v).ravel()] if isinstance(v, np.ndarray) and v.dtype != object else []


def _round(v: float) -> int:
    """MATLAB's round: halves away from zero."""
    return int(np.floor(abs(v) + 0.5) * (1 if v >= 0 else -1))


# ---------------------------------------------------------------------------------------------------- the zip

def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


class _Zip:
    """The members of a zip, read by range through `io.open` of the zip. A zip without zip64 records whose 32-bit
    offsets wrapped (it is over 4 GiB) has them unwrapped in directory order; any other zip is left to `io`."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        # offset, method, stored size, size, CRC and the length of the local header as the directory has it
        self.own: dict[str, tuple[int, int, int, int, int, int]] | None = None
        self.fh = io.open(url)
        size = self.fh.seek(0, 2)
        at = max(0, size - 65557)
        self.fh.seek(at)
        tail = self.fh.read()
        i = tail.rfind(b"PK\x05\x06")
        if i < 0 or len(tail) < i + 22:
            raise ValueError(f"{url} is not a zip: no end-of-directory record in its last {len(tail)} bytes")
        count, cd_size, cd_off = struct.unpack("<HII", tail[i + 10:i + 20])
        start = at + i - cd_size
        zip64 = tail[max(0, i - 20):i].startswith(b"PK\x06\x07") or count == 0xFFFF or cd_off == 0xFFFFFFFF
        if zip64 or start == cd_off:                # a zip as the format has it: io reads its members
            self.names = [n for n in io.list(url) if not n.endswith("/")]
            return
        self.fh.seek(start)
        cd, p, prev, wraps = self.fh.read(cd_size), 0, -1, 0
        own: dict[str, tuple[int, int, int, int, int, int]] = {}
        while p + 46 <= len(cd) and cd[p:p + 4] == b"PK\x01\x02":
            flags, method = struct.unpack("<HH", cd[p + 8:p + 12])
            crc, stored, length, nl, el, cl = struct.unpack("<IIIHHH", cd[p + 16:p + 34])
            off, = struct.unpack("<I", cd[p + 42:p + 46])
            wraps += off < prev                     # offsets rise through the directory: a fall is a wrap
            prev = off
            own[cd[p + 46:p + 46 + nl].decode("utf-8" if flags & 0x800 else "cp437")] = \
                (off + (wraps << 32), method, stored, length, crc, 30 + nl + el)
            p += 46 + nl + el + cl
        wraps += cd_off < prev
        if len(own) != count or cd_off + (wraps << 32) != start:
            raise ValueError(f"{url}: the zip's directory is at byte {start}, its end record says {cd_off} and "
                             f"{count} members; unwrapping 32-bit offsets in directory order gives "
                             f"{cd_off + (wraps << 32)} and {len(own)} members, so the offsets cannot be trusted")
        self.own = own
        self.names = [n for n in own if not n.endswith("/")]

    def read(self, member: str, first: int | None = None) -> bytes:
        """The member's bytes, inflated and checked against the directory's size and CRC; with `first`, only
        that many of its first bytes (unchecked: a header)."""
        if self.own is None:
            with open(self.io.fetch(f"{self.url}::{member}"), "rb") as fh:
                return fh.read() if first is None else fh.read(first)
        if member not in self.own:
            raise KeyError(f"no member {member!r} in {self.url}")
        off, method, stored, length, crc, header = self.own[member]
        want = stored if first is None else min(stored, first + 1024)
        # the local header and the data in one read, so one request: the header's extra field is not the
        # directory's, hence the slack; a header longer still costs a second read for what is missing
        self.fh.seek(off)
        got = self.fh.read(header + HEADER_SLACK + want)
        if len(got) < 30 or got[:4] != b"PK\x03\x04" or method not in (0, 8):
            raise ValueError(f"{self.url}: no local header of {member!r} at byte {off} (found {got[:4]!r}, "
                             f"compression method {method})")
        nl, el = struct.unpack("<HH", got[26:30])
        data = got[30 + nl + el:30 + nl + el + want]
        if len(data) < want:
            self.fh.seek(off + 30 + nl + el + len(data))
            data += self.fh.read(want - len(data))
        if first is not None:
            return zlib.decompressobj(-15).decompress(data, first) if method == 8 else data[:first]
        if method == 8:
            data = zlib.decompress(data, -15)
        if len(data) != length or zlib.crc32(data) != crc:
            raise ValueError(f"{self.url}::{member}: size or CRC32 differs from the zip's directory")
        return data


# ------------------------------------------------------------------------------------------------ the timelapse

def _fill(outline: np.ndarray) -> np.ndarray:
    """An outline with its holes filled, as MATLAB's imfill(outline, 'holes'): every pixel that the background
    cannot reach from the border by 4-connected steps."""
    free = np.ones((outline.shape[0] + 2, outline.shape[1] + 2), bool)
    free[1:-1, 1:-1] = ~outline
    seen = np.zeros_like(free)
    seen[0], seen[-1], seen[:, 0], seen[:, -1] = True, True, True, True
    while True:
        grown = seen.copy()
        grown[1:] |= seen[:-1]
        grown[:-1] |= seen[1:]
        grown[:, 1:] |= seen[:, :-1]
        grown[:, :-1] |= seen[:, 1:]
        grown &= free
        if grown.sum() == seen.sum():
            return ~seen[1:-1, 1:-1]
        seen = grown


class _Timelapse:
    """What this snippet reads of a cTimelapse object, and of the curation object when there is one."""

    def __init__(self, props: dict[str, object], url: str, curated: np.ndarray | None):
        self.url, self.curated = url, curated
        tp = props.get("cTimepoint")
        if not isinstance(tp, _Struct) or not tp.count or "filename" not in tp.fields:
            raise ValueError(f"{url}: the cTimelapse has no cTimepoint struct array with file names (properties: "
                             f"{sorted(props)})")
        self.tp, self.count = tp, tp.count
        names = props.get("channelNames")
        self.channels = [str(c) for c in names] if isinstance(names, np.ndarray) and names.dtype == object else []
        angle = (_numbers(props.get("image_rotation")) or [0.0])[0]
        if angle % 90:
            raise ValueError(f"{url}: image_rotation is {angle} degrees; the outlines are on a grid rotated by an "
                             "angle that is no multiple of 90, which this snippet does not turn back")
        if _numbers(props.get("imScale")):
            raise ValueError(f"{url}: imScale is {_numbers(props.get('imScale'))}; the outlines are on a rescaled "
                             "grid, which this snippet does not map back")
        self.turns = int(angle // 90) % 4           # the software works on rot90(frame, turns)
        size = [int(v) for v in _numbers(props.get("imSize"))]
        if len(size) != 2 or min(size) < 1:
            raise ValueError(f"{url}: the cTimelapse states no image size (imSize {size})")
        self.work = (size[0], size[1])              # (rows, columns) of the grid the outlines are on
        self.frame = self.work if self.turns % 2 == 0 else (size[1], size[0])
        box = props.get("cTrapSize")
        self.traps = bool(np.asarray(props.get("trapsPresent")).any()) and isinstance(box, _Struct)
        self.half = (int(_numbers(box.get("bb_height"))[0]), int(_numbers(box.get("bb_width"))[0])) \
            if self.traps else (0, 0)
        self.offset = np.asarray(props.get("offset"), float) if _numbers(props.get("offset")) else np.zeros((0, 2))
        first = self._trap_info(0)
        if curated is not None and curated.shape != (self.count, first.count if first is not None else 0):
            raise ValueError(f"{url} has {self.count} time points and {first.count if first is not None else 0} "
                             f"traps, the curation matrix of params.position is for {curated.shape[0]} time points "
                             f"and {curated.shape[1]} traps: it is another position's")
        self.outlined = [t + 1 for t in range(self.count) if self._marked(t)]

    def _trap_info(self, t: int) -> _Struct | None:
        info = self.tp.get("trapInfo", t)
        return info if isinstance(info, _Struct) else None

    def _marked(self, t: int) -> bool:
        """Whether time point t (0-based) carries outlines: a curated trap, or without a curation object a trap
        with cells."""
        info = self._trap_info(t)
        if info is None:
            return False
        if self.curated is not None:
            return bool(self.curated[t, :info.count].any())
        return any(bool(np.asarray(info.get("cellsPresent", k)).any()) for k in range(info.count))

    def file(self, t: int, channel: int) -> str | None:
        """The file name (no folders) of time point t (0-based) in a channel, or None where the object names none."""
        names = self.tp.get("filename", t)
        if not isinstance(names, np.ndarray) or names.dtype != object or channel >= len(names):
            return None
        name = names[channel]
        return name.replace("\\", "/").rpartition("/")[2] or None if isinstance(name, str) else None

    def plane(self, t: int) -> np.ndarray:
        """The label plane of time point t (0-based) on the grid of the stored frame."""
        out = np.zeros(self.work, np.uint32)
        info = self._trap_info(t)
        cells: list[tuple[int, int, int, int, np.ndarray]] = []     # area, id, row, column, filled outline
        for k in range(info.count if info is not None else 0):
            if self.curated is not None and not (k < self.curated.shape[1] and self.curated[t, k]):
                continue
            cell = info.get("cell", k)
            if not isinstance(cell, _Struct) or not bool(np.asarray(info.get("cellsPresent", k)).any()):
                continue
            row = col = 0
            if self.traps:
                where = self.tp.get("trapLocations", t)
                if not isinstance(where, _Struct) or k >= where.count:
                    raise ValueError(f"{self.url}: time point {t + 1} has outlines in trap {k + 1} and no location "
                                     "for it")
                row = _round(_numbers(where.get("ycenter", k))[0]) - 1 - self.half[0]
                col = _round(_numbers(where.get("xcenter", k))[0]) - 1 - self.half[1]
            labels = _numbers(info.get("cellLabel", k))
            for i in range(cell.count):
                seg = cell.get("segmented", i)
                seg = seg.dense() if isinstance(seg, _Sparse) else np.asarray(seg) != 0 \
                    if isinstance(seg, np.ndarray) and seg.dtype != object else None
                if seg is None or seg.ndim != 2 or not seg.any():
                    continue
                if i >= len(labels) or not 0 < labels[i] < ID_STEP or labels[i] != int(labels[i]):
                    raise ValueError(f"{self.url}: time point {t + 1}, trap {k + 1}: cell {i + 1} has an outline "
                                     f"and no label in 1..{ID_STEP - 1} (cellLabel {labels})")
                rows, cols = np.nonzero(seg.any(1))[0], np.nonzero(seg.any(0))[0]
                r0, c0 = int(rows[0]), int(cols[0])
                filled = _fill(seg[r0:int(rows[-1]) + 1, c0:int(cols[-1]) + 1])
                cells.append((int(filled.sum()), (k + 1) * ID_STEP + int(labels[i]), row + r0, col + c0, filled))
        for _, ident, r, c, filled in sorted(cells, key=lambda x: (-x[0], x[1])):   # a small cell over a large one
            r0, c0 = max(r, 0), max(c, 0)
            r1, c1 = min(r + filled.shape[0], out.shape[0]), min(c + filled.shape[1], out.shape[1])
            if r1 > r0 and c1 > c0:
                part = filled[r0 - r:r1 - r, c0 - c:c1 - c]
                out[r0:r1, c0:c1][part] = ident
        return np.ascontiguousarray(np.rot90(out, -self.turns))

    def offers(self, members: set[str] | None) -> str:
        """What the object offers the params, for an error message."""
        shown = []
        for c, name in enumerate(self.channels):
            first, last = self.file(0, c), self.file(self.count - 1, c)
            there = "" if members is None or first is None else " (in the zip)" if first in members \
                else " (not in the zip)"
            shown.append(f"{name!r}: {first} .. {last}{there}" if first else f"{name!r}: no files")
        what = "curated in the curation object" if self.curated is not None else "with cells in a trap"
        marked = ", ".join(map(str, self.outlined[:80])) + (" ..." if len(self.outlined) > 80 else "")
        return (f"The cTimelapse has {self.count} time points (1..{self.count}); {len(self.outlined)} carry "
                f"outlines ({what}): {marked or 'none'}. Its channels and their files of the first and last time "
                f"point: {'; '.join(shown) or 'none'}")


class _Planes:
    """One plane per chosen time point: the filled outlines, or with `channel` the PNG frame of that channel."""
    axes = "zyx"
    access = "plane"            # a frame is one PNG; a label plane is painted whole from its traps
    voxel_size_nm = None        # pixelSize of the object is a nominal camera value, not a calibration of the file

    def __init__(self, lapse: _Timelapse, points: list[int], files: list[str] | None, archive: _Zip | None,
                 dtype: np.dtype):
        self._lapse, self._points, self._files, self._zip = lapse, points, files, archive
        self.shape = (len(points), *lapse.frame)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._points))[z])[idx].copy()
        planes = [self._plane(k)[idx] for k in range(len(self._points))[z]]
        if not planes:
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._frame(k) if self._files else self._lapse.plane(self._points[k]))
        return self._last[1]

    def _frame(self, k: int) -> np.ndarray:
        member = self._files[k]
        url = f"{self._zip.url}::{member}"
        a = _decode(self._zip.read(member), url)
        if a.shape != self.shape[1:] or a.dtype != self.dtype:
            raise ValueError(f"{url} is {a.dtype} {a.shape}; the cTimelapse states frames of {self.shape[1:]} and "
                             f"the first frame is {self.dtype}")
        return a


def _decode(data: bytes, url: str) -> np.ndarray:
    """A grey 8 or 16 bit PNG as its stored values (Y, X)."""
    if data[:8] != PNG or len(data) < 33:
        raise ValueError(f"{url} is not a PNG (starts {data[:8]!r})")
    depth, kind = data[24], data[25]
    if kind != 0 or depth not in (8, 16):
        raise ValueError(f"{url}: a {depth} bit PNG of colour type {kind}; this snippet reads grey 8 and 16 bit "
                         "frames (colour type 0)")
    try:
        a = np.asarray(imagecodecs.png_decode(data))
    except imagecodecs.PngError as e:
        raise ValueError(f"{url}: the PNG does not decode: {e}") from e
    if a.ndim != 2:
        raise ValueError(f"{url}: a grey PNG decoded to shape {a.shape}")
    return np.ascontiguousarray(a)


def _curation(objects: _Objects, position: object) -> np.ndarray:
    """curatedtimepointTraps{position} of a curation object, as a dense (time points, traps) matrix."""
    cells = objects.properties("experimentCompareObject").get("curatedtimepointTraps")
    cells = cells if isinstance(cells, np.ndarray) and cells.dtype == object else np.empty(0, object)
    shapes = [tuple(c.shape) if isinstance(c, (_Sparse, np.ndarray)) else None for c in cells]
    if not len(cells):
        raise ValueError(f"{objects.url}: the curation object marks no curated outlines (curatedtimepointTraps is "
                         "empty; an object that curates tracking has curatedTrapTracking instead)")
    if isinstance(position, bool) or not isinstance(position, int) or not 1 <= position <= len(cells):
        raise ValueError(f"params.position is required with a curation object: which of its {len(cells)} positions "
                         f"the cTimelapse is, from 1, in the order of the experiment's position folders (got "
                         f"{position!r}). Their (time points, traps) are {shapes}")
    c = cells[position - 1]
    return c.dense() if isinstance(c, _Sparse) else np.asarray(c) != 0


def open_array(src: Source, io: IO) -> Array:
    image, points, position = src.params.get("image"), src.params.get("timepoints"), src.params.get("position")
    if not 1 <= len(src.urls) <= 2:
        raise ValueError(f"the binding gives {len(src.urls)} urls; this snippet takes the cTimelapse MAT-file and, "
                         "optionally second, the curation object's MAT-file")
    archives: dict[str, _Zip] = {}

    def load(url: str) -> _Objects:
        container, member = _split(url)
        if member is None:
            with open(io.fetch(url), "rb") as fh:
                return _Objects(fh.read(), url)
        if container not in archives:
            archives[container] = _Zip(io, container)
        if member not in archives[container].names:
            mats = [n for n in archives[container].names if n.endswith(".mat") and not n.startswith("__MACOSX")]
            raise ValueError(f"no member {member!r} in {container}; its .mat members are {mats[:200]}")
        return _Objects(archives[container].read(member), url)

    curated = _curation(load(src.urls[1]), position) if len(src.urls) == 2 else None
    if curated is None and position is not None:
        raise ValueError("params.position chooses a position of the curation object, which is the second url; the "
                         "binding gives one url")
    lapse = _Timelapse(load(src.urls[0]).properties("timelapseTraps"), src.urls[0], curated)
    container, member = _split(src.urls[0])
    archive = archives.get(container)
    members = {n.rpartition("/")[2] for n in archive.names} if archive is not None else None

    if points is None or points == "all":
        chosen = list(range(lapse.count))
    elif points == "outlined":
        chosen = [t - 1 for t in lapse.outlined]
    elif isinstance(points, list) and points and all(isinstance(t, int) and not isinstance(t, bool)
                                                     and 1 <= t <= lapse.count for t in points):
        chosen = [t - 1 for t in points]
    else:
        raise ValueError(f"params.timepoints must be 'all' (default: one plane per time point), 'outlined' (the "
                         f"time points that carry outlines) or a list of time points from 1, got {points!r}. "
                         f"{lapse.offers(members)}")
    if not chosen:
        raise ValueError(f"params.timepoints {points!r} chooses no time point. {lapse.offers(members)}")

    if image is None:
        return _Planes(lapse, chosen, None, None, np.dtype(np.uint32))
    if image not in lapse.channels:
        raise ValueError(f"params.image {image!r} is not a channel of the cTimelapse. {lapse.offers(members)}")
    if archive is None or member is None:
        raise ValueError("params.image reads the frames from the zip the cTimelapse is a member of; the url "
                         f"{src.urls[0]} is not a zip member")
    c = lapse.channels.index(image)
    if c < len(lapse.offset) and lapse.offset[c].any():
        raise ValueError(f"{src.urls[0]}: channel {image!r} is shifted by {lapse.offset[c].tolist()} pixels before "
                         "the software works on it, so its stored frames are not on the grid of the outlines")
    root = member.partition("analysis_files/")[0] if "analysis_files/" in member else ""
    by_name: dict[str, list[str]] = {}
    for n in archive.names:
        if not n.startswith("__MACOSX"):
            by_name.setdefault(n.rpartition("/")[2], []).append(n)
    files = []
    for t in chosen:
        name = lapse.file(t, c)
        found = by_name.get(name, []) if name else []
        if len(found) > 1:                          # the same file name in several sets: the cTimelapse's own
            found = [n for n in found if root and n.startswith(root)]
        if len(found) != 1:
            raise ValueError(f"time point {t + 1} of channel {image!r} is the file {name!r}, which {len(found)} "
                             f"members of {container} are. {lapse.offers(members)}")
        files.append(found[0])
    head = archive.read(files[0], 33)               # the first frame's PNG header only
    if head[:8] != PNG or len(head) < 33:
        raise ValueError(f"{container}::{files[0]} is not a PNG (starts {head[:8]!r})")
    width, height, depth = struct.unpack(">IIB", head[16:25])
    if (height, width) != lapse.frame:
        raise ValueError(f"{container}::{files[0]} is {height}x{width} (height x width); the cTimelapse states "
                         f"frames of {lapse.frame[0]}x{lapse.frame[1]} (imSize {lapse.work}, rotated by "
                         f"{90 * lapse.turns} degrees)")
    return _Planes(lapse, chosen, files, archive, np.dtype("uint8" if depth == 8 else "uint16"))
