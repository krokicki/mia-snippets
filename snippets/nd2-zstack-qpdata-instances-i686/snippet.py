"""A Nikon ND2 z stack as zcyx, and the QuPath .qpdata that outlines objects on its planes as zyx instance ids.

One url per array, a zip member or a plain URL; the file's first bytes say which of the two it is.

ND2 (NIS-Elements, container "Ver3.0"; the nd2 package is not on the allowlist, so the container is parsed here).
A file is a run of chunks, each a 16-byte header (magic 0x0ABECEDA, name length, data length, little-endian), a
NUL-padded name ending in "!" and the data; its last 40 bytes point at a chunk map naming every chunk's offset.
`ImageAttributesLV!` gives the frame size, components, bit depth and frame count, `ImageCalibrationLV|0!` the
pixel size and `ImageMetadataLV!` the experiment: a chain of loops (time, spectral, z stack, ...). The frames are
stacked along z only when that chain says they are the positions of one z loop. Pixels are in
`ImageDataSeq|<frame>!`: an 8-byte timestamp, then rows of `uiWidthBytes` bytes, components interleaved (y, x, c).

.qpdata (QuPath's per-image data file) is a Java object serialization stream. Nothing is deserialized: the
stream's grammar is walked into plain records (class names, field values, the delimited data a class wrote), and
from them come the image-server JSON (width, height, sizeZ, calibration) and each object's ROI. Every annotation
and detection that has no class is filled on the z plane its ROI names, with an id of its own.
"""
import json
import math
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "nd2-zstack-qpdata-instances-i686"

# ---------------------------------------------------------------------------------------------------- ND2

ND2_MAGIC = 0x0ABECEDA
FILE_SIGNATURE = b"ND2 FILE SIGNATURE CHUNK NAME01!"
MAP_SIGNATURE = b"ND2 CHUNK MAP SIGNATURE 0000001!"
MAP_NAME = b"ND2 FILEMAP SIGNATURE NAME 0001!"
MAX_META = 64 << 20         # the largest metadata chunk decoded (the experiment of the files seen is 43 kB)
MAX_DEPTH = 32              # nesting of a lite variant
SCALARS = {2: "<i", 3: "<I", 4: "<q", 5: "<Q", 6: "<d", 7: "<Q"}    # lite variant type -> struct format
COMPRESSION = {0: "lossless (zlib)", 1: "lossy"}                    # eCompression; 2 is none
Z_LOOP, SPECTRAL_LOOP = 4, 6                                        # SLxExperiment.eType
LOOP_NAMES = {1: "time", 2: "XY position", 4: "z stack", 6: "spectral", 8: "ND time"}


def _lite_variant(data: bytes, pos: int, end: int, depth: int = 0) -> dict[str, object]:
    """Decode the entries in data[pos:end]: each a type byte, a name length in UTF-16 units, the name, the value.
    A level (type 11) nests; byte arrays are skipped. Raises ValueError on anything that does not fit."""
    out: dict[str, object] = {}
    try:
        while pos < end:
            start = pos
            kind, n = data[pos], data[pos + 1]
            pos += 2
            name = data[pos:pos + 2 * n].decode("utf-16-le").rstrip("\0")
            pos += 2 * n
            if kind == 1:
                value: object = data[pos] != 0
                pos += 1
            elif kind in SCALARS:
                value = struct.unpack_from(SCALARS[kind], data, pos)[0]
                pos += struct.calcsize(SCALARS[kind])
            elif kind == 8:                 # NUL-terminated UTF-16 string
                stop = pos
                while data[stop:stop + 2] not in (b"\0\0", b""):
                    stop += 2
                value = data[pos:stop].decode("utf-16-le")
                pos = stop + 2
            elif kind == 9:                 # byte array: skipped
                value = None
                pos += 8 + struct.unpack_from("<Q", data, pos)[0]
            elif kind == 11:                # level: item count, length from the entry's start, entries, offsets
                count, length = struct.unpack_from("<IQ", data, pos)
                if depth >= MAX_DEPTH or not pos + 12 <= start + length <= end:
                    raise ValueError(f"bad level {name!r}")
                value = _lite_variant(data, pos + 12, start + length, depth + 1)
                pos = start + length + 8 * count
            else:
                raise ValueError(f"unknown entry type {kind} for {name!r}")
            if pos > end:
                raise ValueError(f"entry {name!r} runs past its level")
            out[name] = value
    except (IndexError, struct.error, UnicodeDecodeError) as e:
        raise ValueError(f"truncated or malformed lite variant: {e}") from None
    return out


def _span(index: int | slice, n: int) -> range:
    """The positions along an axis of length n that an int or a slice selects."""
    return range(n)[index] if isinstance(index, slice) else range(range(n)[index], range(n)[index] + 1)


class _Nd2Stack:
    """The frames of one ND2 file as z, its components as c."""

    axes: str = "zcyx"

    def __init__(self, fh: BinaryIO, access: str, url: str) -> None:
        self._fh, self.access, self._url = fh, access, url
        self._size = fh.seek(0, 2)
        if self._size < 16 + len(FILE_SIGNATURE) + 40 or self._at(16, 32) != FILE_SIGNATURE:
            raise ValueError(f"{url}: no ND2 file signature after the first chunk header")
        version = self._chunk(0, FILE_SIGNATURE, 64)[:6]
        if version != b"Ver3.0":
            raise ValueError(f"{url}: ND2 container version {version!r}, only 'Ver3.0' is read")
        self._chunks = self._chunk_map()

        attrs = self._variant(b"ImageAttributesLV!").get("SLxImageAttributes")
        if not isinstance(attrs, dict):
            raise ValueError(f"{url}: ImageAttributesLV has no SLxImageAttributes")
        try:
            width, height, comp = (self._count(attrs, k) for k in ("uiWidth", "uiHeight", "uiComp"))
            bits = self._count(attrs, "uiBpcInMemory")
            frames = self._count(attrs, "uiSequenceCount")
        except KeyError as e:
            raise ValueError(f"{url}: SLxImageAttributes has no {e.args[0]}") from None
        compression = attrs.get("eCompression", 2)
        if compression != 2:
            raise ValueError(f"{url}: eCompression {compression!r} "
                             f"({COMPRESSION.get(compression, 'unknown')}); only uncompressed frames are read")
        if bits not in (8, 16) or attrs.get("ePixelType", 1) != 1:
            raise ValueError(f"{url}: uiBpcInMemory {bits}, ePixelType {attrs.get('ePixelType')!r}; "
                             "only unsigned 8- and 16-bit pixels are read")
        self.dtype = np.dtype(np.uint8 if bits == 8 else np.uint16)
        self._stored = self.dtype.newbyteorder("<")
        packed = width * comp * self._stored.itemsize
        self._row = attrs.get("uiWidthBytes", packed)     # bytes from one row to the next; may pad the row
        if not isinstance(self._row, int) or self._row < packed:
            raise ValueError(f"{url}: uiWidthBytes {self._row!r} is less than a row of {packed} bytes")

        z_step = self._z_loop(frames)       # raises unless the frames are the positions of one z loop
        missing = [k for k in range(frames) if b"ImageDataSeq|%d!" % k not in self._chunks]
        if missing:
            raise ValueError(f"{url}: the chunk map has no ImageDataSeq chunk for {len(missing)} of the "
                             f"{frames} frames (first: {missing[0]})")
        self.shape: tuple[int, ...] = (frames, comp, height, width)
        self._frames: dict[int, int] = {}   # frame -> offset of its first row, checked when first read

        self.voxel_size_nm: dict[str, float] | None = None
        if b"ImageCalibrationLV|0!" in self._chunks:
            cal = self._variant(b"ImageCalibrationLV|0!").get("SLxCalibration")
            um = cal.get("dCalibration") if isinstance(cal, dict) else None
            # dAspect other than 1 is not interpreted (which axis it scales is not documented): no voxel size
            if (isinstance(cal, dict) and cal.get("bValid") is True and isinstance(um, float)
                    and math.isfinite(um) and um > 0 and cal.get("dAspect", 1.0) == 1.0):
                self.voxel_size_nm = {"y": um * 1000.0, "x": um * 1000.0}
                if z_step is not None:
                    self.voxel_size_nm = {"z": z_step * 1000.0, **self.voxel_size_nm}

    def _z_loop(self, frames: int) -> float | None:
        """The z step in µm (None when the file states none) of the z loop that the file's frames are the
        positions of. Raises, naming the experiment's loops, when the frames are anything else."""
        loops: list[tuple[int, object]] = []        # (eType, uiCount) from the outermost loop inwards
        step: object = None
        level = self._variant(b"ImageMetadataLV!").get("SLxExperiment") if b"ImageMetadataLV!" in self._chunks \
            else None
        while isinstance(level, dict) and len(loops) < MAX_DEPTH:
            kind, pars = level.get("eType"), level.get("uLoopPars")
            pars = pars if isinstance(pars, dict) else {}
            loops.append((kind if isinstance(kind, int) else -1, pars.get("uiCount")))
            if kind == Z_LOOP:
                step = pars.get("dZStep")
            deeper = level.get("ppNextLevelEx")
            below = list(deeper.values()) if isinstance(deeper, dict) else []
            if level.get("uiNextLevelCount", 0) not in (0, 1) or len(below) > 1:
                raise ValueError(f"{self._url}: the experiment branches into {level.get('uiNextLevelCount')} "
                                 f"loops below its {LOOP_NAMES.get(loops[-1][0], loops[-1][0])} loop; this "
                                 f"snippet reads a file whose frames are one z stack")
            level = below[0] if level.get("uiNextLevelCount", 0) == 1 and below else None
        # the spectral loop is the components of a frame, not frames; any other loop multiplies the frames
        z = [n for kind, n in loops if kind == Z_LOOP]
        others = [n for kind, n in loops if kind not in (Z_LOOP, SPECTRAL_LOOP)]
        if len(z) != 1 or z[0] != frames or any(isinstance(n, int) and n > 1 for n in others):
            said = ", ".join(f"{LOOP_NAMES.get(kind, f'type {kind}')}"
                             + ("" if kind == SPECTRAL_LOOP else f" x {n}") for kind, n in loops) or "none"
            raise ValueError(f"{self._url}: {frames} frame(s) (uiSequenceCount), and the experiment's loops, "
                             f"outermost first, are: {said}. This snippet stacks the frames along z only when "
                             f"they are the positions of one z stack loop (its count equal to the frame count, "
                             f"no other loop with more than one position); a time series or multipoint file "
                             f"is read one frame per array by nd2-http (params.frame)")
        return abs(step) if isinstance(step, float) and math.isfinite(step) and step != 0 else None

    @staticmethod
    def _count(attrs: dict, key: str) -> int:
        value = attrs[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 1 << 31:
            raise ValueError(f"SLxImageAttributes.{key} is {value!r}")
        return value

    def _at(self, offset: int, n: int) -> bytes:
        self._fh.seek(offset)
        buf = self._fh.read(n)
        if len(buf) != n:
            raise ValueError(f"{self._url}: file ends inside bytes {offset}..{offset + n}")
        return buf

    def _header(self, offset: int, name: bytes) -> tuple[int, int]:
        """(data offset, data length) of the chunk whose header is at `offset`, which must be named `name`."""
        if not 0 <= offset <= self._size - 16:
            raise ValueError(f"{self._url}: chunk {name.decode()} at {offset} is outside the file")
        magic, name_len, length = struct.unpack("<IIQ", self._at(offset, 16))
        start = offset + 16 + name_len
        if magic != ND2_MAGIC or name_len < len(name) or start + length > self._size:
            raise ValueError(f"{self._url}: no valid chunk header for {name.decode()} at {offset}")
        if self._at(offset + 16, len(name)) != name:
            raise ValueError(f"{self._url}: the chunk at {offset} is not {name.decode()}")
        return start, length

    def _chunk(self, offset: int, name: bytes, limit: int) -> bytes:
        start, length = self._header(offset, name)
        if length > limit:
            raise ValueError(f"{self._url}: chunk {name.decode()} is {length} bytes, more than {limit}")
        return self._at(start, length)

    def _chunk_map(self) -> dict[bytes, int]:
        """Chunk name -> offset of its header, from the map the file's last 40 bytes point at."""
        tail = self._at(self._size - 40, 40)
        if tail[:32] != MAP_SIGNATURE:
            raise ValueError(f"{self._url}: no chunk map signature at the end of the file (truncated?)")
        data = self._chunk(struct.unpack("<Q", tail[32:])[0], MAP_NAME, self._size)
        chunks: dict[bytes, int] = {}
        pos = 0
        while True:     # entries: a name ending in "!", then offset and size as uint64; the signature ends them
            stop = data.find(b"!", pos)
            if stop < 0 or stop + 17 > len(data) or data[pos:stop + 1] == MAP_SIGNATURE:
                return chunks
            chunks[data[pos:stop + 1]] = struct.unpack_from("<Q", data, stop + 1)[0]
            pos = stop + 17

    def _variant(self, name: bytes) -> dict[str, object]:
        if name not in self._chunks:
            raise ValueError(f"{self._url}: the chunk map has no {name.decode()}")
        data = self._chunk(self._chunks[name], name, MAX_META)
        try:
            return _lite_variant(data, 0, len(data))
        except ValueError as e:
            raise ValueError(f"{self._url}: {name.decode()}: {e}") from None

    def _rows(self, frame: int) -> int:
        """The offset of the first row of a frame, after its chunk header is checked."""
        if frame not in self._frames:
            name = b"ImageDataSeq|%d!" % frame
            start, length = self._header(self._chunks[name], name)
            if length < 8 + self.shape[2] * self._row:
                raise ValueError(f"{self._url}: {name.decode()} holds {length} bytes, less than a timestamp "
                                 f"and {self.shape[2]} rows of {self._row} bytes")
            self._frames[frame] = start + 8         # after the frame's timestamp (a float64)
        return self._frames[frame]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, c, y, x = (region.get(a, slice(None)) for a in "zcyx")
        nz, comp, ny, nx = self.shape
        planes, rows = _span(z, nz), _span(y, ny)
        if not planes or not rows:
            return np.empty(self.shape, self.dtype)[z, c, y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        packed = nx * comp * self._stored.itemsize
        out = []
        for k in planes:        # rows lo..hi of a frame are one byte range: all components, the full width
            buf = self._at(self._rows(k) + lo * self._row, (hi - lo) * self._row)
            block = np.frombuffer(buf, np.uint8).reshape(hi - lo, self._row)[:, :packed]    # drop row padding
            block = np.ascontiguousarray(block).view(self._stored).reshape(hi - lo, nx, comp)
            part = block.transpose(2, 0, 1)[c]              # (c, rows, x), or (rows, x) for one component
            if not isinstance(y, slice):
                part = part[..., 0, :]
            elif rows.step != 1:
                part = part[..., np.asarray(rows) - lo, :]
            out.append(part[..., x])
        stack = np.stack(out) if isinstance(z, slice) else out[0]
        return np.array(stack, dtype=self.dtype)        # native byte order, contiguous, 0-d kept


# ---------------------------------------------------------------------------------------------------- .qpdata

JAVA_MAGIC = b"\xac\xed\x00\x05"
# stream tags (Java Object Serialization Specification, 6.4.2)
NULL, REFERENCE, CLASSDESC, OBJECT, STRING, ARRAY, CLASS = 0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x76
BLOCKDATA, ENDBLOCKDATA, RESET, BLOCKDATALONG = 0x77, 0x78, 0x79, 0x7A
LONGSTRING, PROXYCLASSDESC, ENUM = 0x7C, 0x7D, 0x7E
BASE_HANDLE = 0x7E0000
SC_WRITE_METHOD, SC_SERIALIZABLE, SC_EXTERNALIZABLE, SC_BLOCK_DATA = 0x01, 0x02, 0x04, 0x08
SCALAR = {"B": ">b", "C": ">H", "D": ">d", "F": ">f", "I": ">i", "J": ">q", "S": ">h", "Z": ">?"}
VECTOR = {"B": ">i1", "C": ">u2", "D": ">f8", "F": ">f4", "I": ">i4", "J": ">i8", "S": ">i2", "Z": "?"}

HIERARCHY = "qupath.lib.objects.hierarchy.PathObjectHierarchy"
PATH_OBJECT = "qupath.lib.objects.PathObject"
DRAWN = ("qupath.lib.objects.PathAnnotationObject", "qupath.lib.objects.PathDetectionObject")
PATH_CLASS = "qupath.lib.objects.classes.PathClass"
ROI = "qupath.lib.roi."
MICRON = ("µm", "μm")            # micro sign (what QuPath writes) and Greek mu

Polygon = list[np.ndarray]                 # rings, each (n, 2) float64 x, y; even-odd among them (holes)


class _Obj:
    """One serialized object: its class names from the most derived up, its fields, the data its classes wrote."""

    def __init__(self, classes: tuple[str, ...]) -> None:
        self.classes = classes
        self.fields: dict[str, object] = {}
        self.data: list[object] = []          # bytes (block data) and nested values, in stream order

    def isa(self, name: str) -> bool:
        return name in self.classes


class _JavaStream:
    """A reader of the serialization grammar. Values: None, str, bytes (block data), numpy arrays (primitive
    arrays), lists (object arrays), dicts (class descriptors), ("enum", class, constant) and _Obj."""

    def __init__(self, data: bytes, url: str) -> None:
        self._b, self._p, self._url = data, 4, url
        self._handles: list[object] = []

    def at_end(self) -> bool:
        return self._p >= len(self._b)

    def _take(self, n: int) -> bytes:
        if n < 0 or self._p + n > len(self._b):
            raise ValueError(f"{self._url}: truncated or corrupt stream at byte {self._p} (wanted {n} bytes)")
        self._p += n
        return self._b[self._p - n:self._p]

    def _num(self, fmt: str) -> int | float | bool:
        return struct.unpack(fmt, self._take(struct.calcsize(fmt)))[0]

    def _peek(self) -> int:
        if self.at_end():
            raise ValueError(f"{self._url}: stream ends inside an object")
        return self._b[self._p]

    def _utf(self, long: bool = False) -> str:
        return self._take(int(self._num(">q" if long else ">H"))).decode("utf-8", "replace")

    def _new(self, value: object) -> int:
        self._handles.append(value)
        return len(self._handles) - 1

    def _ref(self) -> object:
        h = int(self._num(">i")) - BASE_HANDLE
        if not 0 <= h < len(self._handles):
            raise ValueError(f"{self._url}: back reference to an unknown handle at byte {self._p - 4}")
        return self._handles[h]

    def content(self) -> object:
        """The next block of primitive data (bytes) or the next object."""
        tag = self._peek()
        if tag in (BLOCKDATA, BLOCKDATALONG):
            self._p += 1
            return self._take(int(self._num(">B" if tag == BLOCKDATA else ">i")))
        return self._object()

    def _annotation(self) -> list[object]:
        """What a class wrote itself, up to the end marker; adjacent byte blocks are joined."""
        out: list[object] = []
        while self._peek() != ENDBLOCKDATA:
            v = self.content()
            if isinstance(v, bytes) and out and isinstance(out[-1], bytes):
                out[-1] += v
            else:
                out.append(v)
        self._p += 1
        return out

    def _class_desc(self) -> dict | None:
        tag = int(self._num(">B"))
        if tag == NULL:
            return None
        if tag == REFERENCE:
            d = self._ref()
            if not isinstance(d, dict):
                raise ValueError(f"{self._url}: a class reference at byte {self._p - 5} is not a class descriptor")
            return d
        if tag == CLASSDESC:
            d: dict = {"name": self._utf()}
            self._take(8)                                       # serialVersionUID
            self._new(d)
            d["flags"] = self._num(">B")
            fields = []
            for _ in range(int(self._num(">H"))):
                kind = chr(int(self._num(">B")))
                name = self._utf()
                if kind in "L[":
                    self._object()                              # the field's class name, a string
                elif kind not in SCALAR:
                    raise ValueError(f"{self._url}: unknown field type {kind!r} at byte {self._p}")
                fields.append((kind, name))
            d["fields"] = fields
            self._annotation()
            d["super"] = self._class_desc()
            return d
        if tag == PROXYCLASSDESC:
            d = {"name": "<proxy>", "flags": SC_SERIALIZABLE, "fields": []}
            self._new(d)
            for _ in range(int(self._num(">i"))):
                self._utf()
            self._annotation()
            d["super"] = self._class_desc()
            return d
        raise ValueError(f"{self._url}: unexpected tag {tag:#x} for a class descriptor at byte {self._p - 1}")

    def _object(self) -> object:
        tag = int(self._num(">B"))
        if tag == NULL:
            return None
        if tag == REFERENCE:
            return self._ref()
        if tag in (STRING, LONGSTRING):
            s = self._utf(tag == LONGSTRING)
            self._new(s)
            return s
        if tag in (CLASSDESC, PROXYCLASSDESC):
            self._p -= 1
            return self._class_desc()
        if tag == CLASS:
            named = self._class_desc()
            self._new(named)
            return named
        if tag == RESET:
            self._handles = []
            return self.content()
        if tag not in (ENUM, ARRAY, OBJECT):
            raise ValueError(f"{self._url}: unexpected tag {tag:#x} at byte {self._p - 1}")
        desc = self._class_desc()
        if desc is None:
            raise ValueError(f"{self._url}: object without a class at byte {self._p}")
        if tag == ENUM:
            h = self._new(None)
            self._handles[h] = ("enum", desc["name"], self._object())
            return self._handles[h]
        if tag == ARRAY:
            h = self._new(None)
            n, kind = int(self._num(">i")), desc["name"][1:2]
            if kind in VECTOR:
                dt = np.dtype(VECTOR[kind])
                self._handles[h] = np.frombuffer(self._take(n * dt.itemsize), dt)
            else:
                items: list[object] = []
                self._handles[h] = items
                for _ in range(n):
                    items.append(self._object())
            return self._handles[h]
        chain = []
        d: dict | None = desc
        while d is not None:
            chain.append(d)
            d = d["super"]
        obj = _Obj(tuple(c["name"] for c in chain))
        self._new(obj)
        if desc["flags"] & SC_EXTERNALIZABLE:                   # written once, by the object's writeExternal
            if not desc["flags"] & SC_BLOCK_DATA:
                raise ValueError(f"{self._url}: {desc['name']} was written without block data (stream protocol "
                                 f"1), so its content has no delimiters and cannot be read without the class")
            obj.data = self._annotation()
            return obj
        for c in reversed(chain):                               # superclass first
            if not c["flags"] & SC_SERIALIZABLE:
                continue
            for kind, name in c["fields"]:
                obj.fields[name] = self._num(SCALAR[kind]) if kind in SCALAR else self._object()
            if c["flags"] & SC_WRITE_METHOD:
                obj.data += self._annotation()
        return obj


def _wkb(data: bytes, url: str) -> list[Polygon]:
    """The polygons of a well-known-binary geometry (as JTS writes it): Polygon, MultiPolygon or a collection."""
    pos = 0

    def num(code: str, count: int = 1) -> np.ndarray:
        nonlocal pos
        dt = np.dtype(code)
        if pos + count * dt.itemsize > len(data):
            raise ValueError(f"{url}: truncated WKB geometry")
        pos += count * dt.itemsize
        return np.frombuffer(data, dt, count, pos - count * dt.itemsize)

    def geometry() -> list[Polygon]:
        order = "<" if int(num("u1")[0]) else ">"
        kind = int(num(order + "u4")[0])
        if kind & 0x20000000:                                   # EWKB: an SRID follows
            num(order + "u4")
        dims, flat = 2 + bool(kind & 0x80000000) + bool(kind & 0x40000000), kind & 0x1FFFFFFF   # EWKB Z, M flags
        if 1000 <= flat < 4000:                                 # ISO WKB: 1000 Z, 2000 M, 3000 ZM
            dims, flat = 2 + (1, 1, 2)[flat // 1000 - 1], flat % 1000
        if flat == 3:
            rings = []
            for _ in range(int(num(order + "u4")[0])):
                n = int(num(order + "u4")[0])
                if n:
                    rings.append(num(order + "f8", n * dims).reshape(n, dims)[:, :2].astype(np.float64))
            return [rings]
        if flat in (6, 7):
            out: list[Polygon] = []
            for _ in range(int(num(order + "u4")[0])):
                out += geometry()
            return out
        names = {1: "Point", 2: "LineString", 4: "MultiPoint", 5: "MultiLineString"}
        raise ValueError(f"{url}: a GeometryROI holds a WKB {names.get(flat, f'type {flat}')}, which encloses no "
                         f"pixels; only Polygon, MultiPolygon and collections of them are filled")

    return [p for p in geometry() if p]


def _polygons(roi: _Obj, url: str) -> list[Polygon] | None:
    """The polygons of an area ROI; None for a ROI type this snippet does not fill."""
    f, kind = roi.fields, roi.classes[0].removeprefix(ROI)
    if kind.startswith("PolygonROI") and isinstance(f.get("x"), np.ndarray) and isinstance(f.get("y"), np.ndarray) \
            and len(f["x"]) == len(f["y"]):
        return [[np.column_stack([f["x"], f["y"]]).astype(np.float64)]] if len(f["x"]) >= 3 else []
    if kind.startswith("RectangleROI") and all(isinstance(f.get(k), float) for k in ("x", "y", "x2", "y2")):
        return [[np.array([[f["x"], f["y"]], [f["x2"], f["y"]], [f["x2"], f["y2"]], [f["x"], f["y2"]]])]]
    if kind.startswith("GeometryROI") and isinstance(f.get("wkb"), np.ndarray):
        return _wkb(f["wkb"].tobytes(), url)
    return None


def _fill(rings: Polygon, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Even-odd fill of rows y0..y1, columns x0..x1: True where the pixel centre (x + 0.5, y + 0.5) is inside."""
    a = np.concatenate(rings)
    b = np.concatenate([np.roll(r, -1, axis=0) for r in rings])
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb)
    first = np.clip(np.ceil(np.minimum(a[:, 1], b[:, 1]) - 0.5), y0, y1).astype(np.int64)
    stop = np.clip(np.ceil(np.maximum(a[:, 1], b[:, 1]) - 0.5), y0, y1).astype(np.int64)
    n = stop - first
    e = np.repeat(np.arange(len(a)), n)
    rows = np.arange(len(e)) - np.repeat(np.cumsum(n) - n, n) + first[e]
    xc = a[e, 0] + (rows + 0.5 - a[e, 1]) * (b[e, 0] - a[e, 0]) / (b[e, 1] - a[e, 1])
    cols = np.clip(np.ceil(xc - 0.5), x0, x1).astype(np.int64)     # first pixel centre at or right of the crossing
    count = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)             # uint8 wraps at 256, which keeps the parity
    np.add.at(count, (rows - y0, cols - x0), 1)
    return (np.cumsum(count, axis=1, dtype=np.uint8)[:, :-1] & 1).astype(bool)


class _Shape:
    """One object: its id, its polygons and the pixel box that can hold their pixel centres."""

    def __init__(self, ident: int, polygons: list[Polygon], url: str) -> None:
        self.ident, self.polygons = ident, polygons
        pts = np.concatenate([r for p in polygons for r in p])
        if not np.isfinite(pts).all():
            raise ValueError(f"{url}: object {ident} has a vertex that is not a finite number")
        lo, hi = np.ceil(pts.min(axis=0) - 0.5), np.ceil(pts.max(axis=0) - 0.5)
        self.x0, self.y0, self.x1, self.y1 = int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1])


def _class_name(path_class: _Obj) -> str:
    """A PathClass as QuPath prints it: 'Name', or 'Parent: Name' for a derived class."""
    parent, name = path_class.fields.get("parentClass"), str(path_class.fields.get("name"))
    return f"{_class_name(parent)}: {name}" if isinstance(parent, _Obj) and parent.fields.get("name") else name


def _offers(found: list[tuple[str, bool, str | None, list[_Obj]]]) -> str:
    """What the file holds, for an error: its objects by kind, class and ROI type, with the z planes they name."""
    groups: dict[tuple[str, str, str], list[object]] = {}
    for kind, _, name, rois in found:
        roi = "+".join(r.classes[0].removeprefix(ROI).split("$")[0] for r in rois) or "no ROI"
        key = (kind, "no class" if name is None else f"class {name!r}", roi)
        groups.setdefault(key, []).append(rois[0].fields.get("z") if rois else None)
    said = []
    for (kind, cls, roi), zs in groups.items():
        on = [z for z in zs if isinstance(z, int)]
        said.append(f"{len(zs)} {kind} ({cls}, {roi}" + (f", z {min(on)}..{max(on)}" if on else "") + ")")
    return "; ".join(said) or "none"


class _QuPathInstances:
    """The unclassified annotations and detections of a .qpdata, each filled with its own id on its ROI's plane."""

    axes: str = "zyx"
    access: str = "file"          # the whole .qpdata is read at open; a read only fills polygons

    def __init__(self, data: bytes, url: str) -> None:
        stream = _JavaStream(data, url)
        server, hierarchy = None, None
        while hierarchy is None and not stream.at_end():
            v = stream.content()
            if server is None and isinstance(v, str) and v.lstrip().startswith("{"):
                server = v
            elif isinstance(v, _Obj) and v.isa(HIERARCHY):
                hierarchy = v
        if hierarchy is None or not isinstance(hierarchy.fields.get("rootObject"), _Obj):
            raise ValueError(f"{url}: no PathObjectHierarchy with a root object in this stream")
        try:
            meta = json.loads(server or "")["server"]["metadata"]
            width, height = int(meta["width"]), int(meta["height"])
            depth, times = int(meta.get("sizeZ", 1)), int(meta.get("sizeT", 1))
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"{url}: no image-server JSON with a width and height before the hierarchy (QuPath "
                             f"writes it from data file version 3); the image grid is unknown") from None
        if width < 1 or height < 1 or depth < 1 or times != 1:
            raise ValueError(f"{url}: image {width}x{height}, sizeZ {depth}, sizeT {times}: only an image of "
                             f"one timepoint is read")
        self.shape: tuple[int, ...] = (depth, height, width)
        self.image_name: str | None = meta.get("name")
        self.voxel_size_nm: dict[str, float] | None = None
        try:
            cal = meta["pixelCalibration"]
            (py, uy), (px, ux) = ((float(cal[k]["value"]), cal[k]["unit"]) for k in ("pixelHeight", "pixelWidth"))
            if uy in MICRON and ux in MICRON and py > 0 and px > 0:
                self.voxel_size_nm = {"y": py * 1000.0, "x": px * 1000.0}
                pz, uz = float(cal["zSpacing"]["value"]), cal["zSpacing"]["unit"]
                if uz in MICRON and pz > 0:
                    self.voxel_size_nm = {"z": pz * 1000.0, **self.voxel_size_nm}
        except (ValueError, KeyError, TypeError):
            pass

        # every path object under the root that has a ROI or is an annotation or detection, in file order:
        # (kind, whether it is an annotation or a detection, class name or None, its ROIs)
        found: list[tuple[str, bool, str | None, list[_Obj]]] = []
        todo = [hierarchy.fields["rootObject"]]
        while todo:
            obj = todo.pop()
            parts = [v for v in obj.data if isinstance(v, _Obj)]
            todo += reversed([v for v in parts if v.isa(PATH_OBJECT)])
            rois = [v for v in parts if v.classes[0].startswith(ROI)]
            classes = [v for v in parts if v.isa(PATH_CLASS)]
            drawn = any(obj.isa(k) for k in DRAWN)
            if rois or drawn:
                found.append((obj.classes[0].rsplit(".", 1)[-1], drawn,
                              _class_name(classes[0]) if classes else None, rois))

        self._planes: dict[int, list[_Shape]] = {}      # z -> the objects on it, in id order
        ident = 0
        for kind, drawn, name, rois in found:
            if name is not None or not drawn:
                continue                # a classified object, or one that is no annotation or detection
            polygons = _polygons(rois[0], url) if len(rois) == 1 else None
            if polygons is None:
                raise ValueError(f"{url}: an unclassified {kind} has {len(rois)} ROI(s)"
                                 + (f" of type {rois[0].classes[0].removeprefix(ROI)}" if len(rois) == 1 else "")
                                 + f"; this snippet fills objects with one polygon, rectangle or geometry (WKB "
                                 f"polygon) ROI. The file's objects: {_offers(found)}")
            z, t = rois[0].fields.get("z", 0), rois[0].fields.get("t", 0)
            if not isinstance(z, int) or not 0 <= z < depth or t != 0:
                raise ValueError(f"{url}: an unclassified {kind} is on z {z!r}, t {t!r}, outside the image's "
                                 f"{depth} z plane(s) and one timepoint. The file's objects: {_offers(found)}")
            ident += 1                  # an object keeps its number also when its ROI encloses nothing
            if polygons:
                self._planes.setdefault(z, []).append(_Shape(ident, polygons, url))
        if not ident:
            raise ValueError(f"{url}: no annotation or detection without a class to give an id to. The file's "
                             f"objects: {_offers(found)}")
        self.n_objects = ident
        self.dtype: np.dtype = np.dtype(np.uint16 if ident <= 0xFFFF else np.uint32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        planes, rows, cols = (_span(i, n) for i, n in zip((z, y, x), self.shape))
        if not planes or not rows or not cols:
            return np.zeros(self.shape, self.dtype)[z, y, x]
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        out = np.zeros((len(planes), y1 - y0, x1 - x0), self.dtype)
        for i, k in enumerate(planes):
            for s in self._planes.get(k, ()):           # in id order: where two overlap, the later object wins
                ya, yb, xa, xb = max(s.y0, y0), min(s.y1, y1), max(s.x0, x0), min(s.x1, x1)
                if ya >= yb or xa >= xb:
                    continue
                inside = np.zeros((yb - ya, xb - xa), bool)
                for rings in s.polygons:
                    inside |= _fill(rings, ya, yb, xa, xb)
                out[i, ya - y0:yb - y0, xa - x0:xb - x0][inside] = s.ident
        if rows.step != 1 or cols.step != 1:
            out = out[:, np.asarray(rows)[:, None] - y0, np.asarray(cols)[None, :] - x0]
        return out[slice(None) if isinstance(z, slice) else 0,
                   slice(None) if isinstance(y, slice) else 0,
                   slice(None) if isinstance(x, slice) else 0]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file per array (an .nd2 or a .qpdata), got {len(src.urls)} urls")
    url = src.urls[0]
    fh: BinaryIO
    try:
        fh, access = io.open(url), "chunk"
        head = fh.read(4)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the whole file is staged
        fh, access = open(io.fetch(url), "rb"), "file"
        head = fh.read(4)
    if head == JAVA_MAGIC:
        fh.seek(0)
        with fh:
            return _QuPathInstances(fh.read(), url)
    if len(head) == 4 and struct.unpack("<I", head)[0] == ND2_MAGIC:
        return _Nd2Stack(fh, access, url)
    fh.close()
    raise ValueError(f"{url}: the file starts with {head!r}: neither an ND2 chunk (da ce be 0a) nor a Java "
                     f"serialization stream (ac ed 00 05, a QuPath .qpdata); the older JPEG2000-based ND2 is "
                     f"not read")
