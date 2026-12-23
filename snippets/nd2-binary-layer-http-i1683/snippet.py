"""One Nikon ND2 file (NIS-Elements, container "Ver3.0") at a plain URL: its image frame as cyx, or, with
params.layer, one of its binary layers as a yx label of object ids on the frame's grid.

The container is parsed here (the nd2 package is not on the allowlist). A file is a run of chunks, each a 16-byte
header (magic 0x0ABECEDA, name length, data length, little-endian), a NUL-padded name ending in "!" and the data.
Its last 40 bytes point at a chunk map naming every chunk's offset. `open_array` reads that map, the
`ImageAttributesLV!` chunk (size, components, bit depth, compression) and `ImageCalibrationLV|0!` (pixel size),
both in Nikon's "lite variant" binary encoding.

The image is `ImageDataSeq|<frame>!`: an 8-byte timestamp, then rows of `uiWidthBytes` bytes with the components
interleaved (y, x, c). `read` asks for the rows of the region as one byte range.

The binary layers (the masks NIS-Elements draws over the image) are listed in `CustomDataVar|BinaryMetadata_v1!`,
an XML or lite variant document with one item per layer: its name (strName) and the tag of its data (strFileTag).
A layer's data for a frame is `CustomDataSeq|<tag>|<frame>!`: the uint32 length of what follows inflated, then one
zlib stream. Inflated, all uint32: a header (3, columns, rows, objects, bytes that follow, ?, 0) and one record per
object: (id, first column, first row, last column, last row, bytes of the record, rows, ?, 0), then per row
(row, runs) and per run (first column, length). A chunk that is the single byte 0 is a layer with no objects.
`read` inflates the stream once and paints the runs of the objects whose boxes meet the region.
"""
import math
import struct
import xml.etree.ElementTree as ET
import zlib
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = 0x0ABECEDA
FILE_SIGNATURE = b"ND2 FILE SIGNATURE CHUNK NAME01!"
MAP_SIGNATURE = b"ND2 CHUNK MAP SIGNATURE 0000001!"
MAP_NAME = b"ND2 FILEMAP SIGNATURE NAME 0001!"
BINARY_META = b"CustomDataVar|BinaryMetadata_v1!"
MAX_META = 16 << 20         # the largest metadata chunk decoded (attributes, calibration, the list of layers)
MAX_LAYER = 1 << 30         # the largest inflated layer accepted
MAX_DEPTH = 16              # nesting of a variant
SCALARS = {2: "<i", 3: "<I", 4: "<q", 5: "<Q", 6: "<d", 7: "<Q"}    # lite variant type -> struct format
COMPRESSION = {0: "lossless (zlib)", 1: "lossy"}                    # eCompression; 2 is none
LAYER_HEAD = struct.Struct("<7I")       # 3, columns, rows, objects, bytes that follow, ?, 0
OBJECT_HEAD = struct.Struct("<9I")      # id, c0, r0, c1, r1 (inclusive), bytes of the record, rows, ?, 0

Entries = list[tuple[str, object]]      # a decoded level: (name, value) in file order; a nested level is Entries


def _lite_variant(data: bytes, pos: int, end: int, depth: int = 0) -> Entries:
    """Decode the entries in data[pos:end]: each a type byte, a name length in UTF-16 units, the name, the value.
    A level (type 11) nests; byte arrays are skipped. Raises ValueError on anything that does not fit."""
    out: Entries = []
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
            out.append((name, value))
    except (IndexError, struct.error, UnicodeDecodeError) as e:
        raise ValueError(f"truncated or malformed lite variant: {e}") from None
    return out


def _xml_variant(data: bytes) -> Entries:
    """The same tree from an XML variant: <variant><Name runtype=".."> with children, or with a value="..".
    Values stay strings."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("an XML variant with a DOCTYPE is not read")
    try:
        root = ET.fromstring(data.rstrip(b"\0"))
    except ET.ParseError as e:
        raise ValueError(f"malformed XML variant: {e}") from None

    def level(node: ET.Element, depth: int) -> Entries:
        if depth > MAX_DEPTH:
            raise ValueError("XML variant nested too deep")
        return [(child.tag, child.get("value") if len(child) == 0 else level(child, depth + 1)) for child in node]

    return level(root, 0)


def _bare(name: str) -> str:
    """A variant name without its lower-case type prefix: strName -> Name, uiBinLayerID -> BinLayerID."""
    return name.lstrip("abcdefghijklmnopqrstuvwxyz") or name


def _layer_items(entries: Entries, depth: int = 0) -> list[dict[str, object]]:
    """Every level of the tree that names a layer and the tag of its data, in file order, wherever it is nested."""
    here = {_bare(name): value for name, value in entries if not isinstance(value, list)}
    if isinstance(here.get("Name"), str) and isinstance(here.get("FileTag"), str) and here["FileTag"]:
        return [here]
    found: list[dict[str, object]] = []
    for _, value in entries:
        if isinstance(value, list) and depth < MAX_DEPTH:
            found += _layer_items(value, depth + 1)
    return found


def _span(index: int | slice, n: int) -> tuple[int, int, int | slice | np.ndarray]:
    """The run lo..hi of 0..n that `index` lies in, and `index` restated within that run."""
    if not isinstance(index, slice):
        i = range(n)[index]
        return i, i + 1, 0
    picked = range(n)[index]
    if len(picked) == 0:
        return 0, 0, slice(0, 0)
    lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
    return lo, hi, slice(None) if picked.step == 1 else np.asarray(picked) - lo


class _Nd2:
    """The container: the chunk map, the image attributes, the pixel size and the list of binary layers."""

    def __init__(self, io: IO, url: str, frame: int | None):
        self.url = url
        self._fh: BinaryIO
        try:
            self._fh, self.ranged = io.open(url), True
            self._fh.read(1)
        except NeedsFetch:      # no Content-Length, or a server without Range: stage the whole file
            self._fh, self.ranged = open(io.fetch(url), "rb"), False
        self.size = self._fh.seek(0, 2)
        if self.size < 16 + len(FILE_SIGNATURE) + 40:
            raise ValueError(f"{url}: {self.size} bytes, too short for an ND2 file")
        if struct.unpack("<I", self.at(0, 4))[0] != MAGIC or self.at(16, 32) != FILE_SIGNATURE:
            raise ValueError(f"{url}: not an ND2 file (no chunk magic and file signature at the start); "
                             "the older JPEG2000-based ND2 is not read")
        version = self.chunk(0, FILE_SIGNATURE, 64)[:6]
        if version != b"Ver3.0":
            raise ValueError(f"{url}: ND2 container version {version!r}, only 'Ver3.0' is read")
        self.chunks = self._chunk_map()

        attrs = dict(self._variant(b"ImageAttributesLV!")).get("SLxImageAttributes")
        if not isinstance(attrs, list):
            raise ValueError(f"{url}: ImageAttributesLV has no SLxImageAttributes")
        self.attrs: dict[str, object] = dict(attrs)
        try:
            self.nx, self.ny, self.comp = (self._count(k) for k in ("uiWidth", "uiHeight", "uiComp"))
            self.bits = self._count("uiBpcInMemory")
            self.frames = self._count("uiSequenceCount")
        except KeyError as e:
            raise ValueError(f"{url}: SLxImageAttributes has no {e.args[0]}") from None

        if frame is None:
            if self.frames != 1:
                raise ValueError(f"{url}: the file holds {self.frames} frames (uiSequenceCount); "
                                 "set params.frame to the one to read")
            frame = 0
        if not 0 <= frame < self.frames:
            raise ValueError(f"{url}: params.frame {frame} is outside the file's {self.frames} frames")
        self.frame = frame

        self.voxel_size_nm: dict[str, float] | None = None
        if b"ImageCalibrationLV|0!" in self.chunks:
            found = dict(self._variant(b"ImageCalibrationLV|0!")).get("SLxCalibration")
            cal: dict[str, object] = dict(found) if isinstance(found, list) else {}
            um = cal.get("dCalibration")
            # dAspect other than 1 is not interpreted (which axis it scales is not documented): no voxel size
            if (cal.get("bValid") is True and isinstance(um, float) and math.isfinite(um) and um > 0
                    and cal.get("dAspect", 1.0) == 1.0):
                self.voxel_size_nm = {"y": um * 1000.0, "x": um * 1000.0}

    def _count(self, key: str) -> int:
        value = self.attrs[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 1 << 31:
            raise ValueError(f"SLxImageAttributes.{key} is {value!r}")
        return value

    def at(self, offset: int, n: int) -> bytes:
        self._fh.seek(offset)
        buf = self._fh.read(n)
        if len(buf) != n:
            raise ValueError(f"{self.url}: file ends inside bytes {offset}..{offset + n}")
        return buf

    def header(self, name: bytes) -> tuple[int, int]:
        """(data offset, data length) of the chunk the map lists as `name`, checked at its offset."""
        if name not in self.chunks:
            raise ValueError(f"{self.url}: the chunk map has no {name.decode()}")
        return self._header(self.chunks[name], name)

    def _header(self, offset: int, name: bytes) -> tuple[int, int]:
        if not 0 <= offset <= self.size - 16:
            raise ValueError(f"{self.url}: chunk {name.decode()} at {offset} is outside the file")
        magic, name_len, length = struct.unpack("<IIQ", self.at(offset, 16))
        start = offset + 16 + name_len
        if magic != MAGIC or name_len < len(name) or start + length > self.size:
            raise ValueError(f"{self.url}: no valid chunk header for {name.decode()} at {offset}")
        if self.at(offset + 16, len(name)) != name:
            raise ValueError(f"{self.url}: the chunk at {offset} is not {name.decode()}")
        return start, length

    def chunk(self, offset: int, name: bytes, limit: int) -> bytes:
        start, length = self._header(offset, name)
        if length > limit:
            raise ValueError(f"{self.url}: chunk {name.decode()} is {length} bytes, more than {limit}")
        return self.at(start, length)

    def _chunk_map(self) -> dict[bytes, int]:
        """Chunk name -> offset of its header, from the map the file's last 40 bytes point at."""
        tail = self.at(self.size - 40, 40)
        if tail[:32] != MAP_SIGNATURE:
            raise ValueError(f"{self.url}: no chunk map signature at the end of the file (truncated?)")
        data = self.chunk(struct.unpack("<Q", tail[32:])[0], MAP_NAME, self.size)
        chunks: dict[bytes, int] = {}
        pos = 0
        while True:     # entries: a name ending in "!", then offset and size as uint64; the signature ends them
            stop = data.find(b"!", pos)
            if stop < 0 or stop + 17 > len(data) or data[pos:stop + 1] == MAP_SIGNATURE:
                return chunks
            chunks[data[pos:stop + 1]] = struct.unpack_from("<Q", data, stop + 1)[0]
            pos = stop + 17

    def _variant(self, name: bytes) -> Entries:
        if name not in self.chunks:
            raise ValueError(f"{self.url}: the chunk map has no {name.decode()}")
        data = self.chunk(self.chunks[name], name, MAX_META)
        try:
            return _xml_variant(data) if data.lstrip()[:1] == b"<" else _lite_variant(data, 0, len(data))
        except ValueError as e:
            raise ValueError(f"{self.url}: {name.decode()}: {e}") from None

    def layers(self) -> list[tuple[str, bytes]]:
        """(name, chunk name of its data for this frame) of each binary layer the file lists, in file order."""
        if BINARY_META not in self.chunks:
            return []
        return [(str(item["Name"]), b"CustomDataSeq|%s|%d!" % (str(item["FileTag"]).encode(), self.frame))
                for item in _layer_items(self._variant(BINARY_META))]

    def layer_stream(self, chunk: bytes) -> bytes:
        """The inflated data of one layer, b"" for a layer without objects."""
        start, length = self.header(chunk)
        if length > MAX_LAYER:
            raise ValueError(f"{self.url}: {chunk.decode()} is {length} bytes")
        data = self.at(start, length)
        if data == b"\0":       # how NIS-Elements writes a layer that has no object in this frame
            return b""
        if length < 4:
            raise ValueError(f"{self.url}: {chunk.decode()} is {length} bytes, neither empty nor a layer")
        declared = struct.unpack_from("<I", data)[0]
        if declared > MAX_LAYER:
            raise ValueError(f"{self.url}: {chunk.decode()} declares {declared} bytes inflated")
        inflater = zlib.decompressobj()
        try:
            stream = inflater.decompress(data[4:], declared + 1)    # never more than it declares
        except zlib.error as e:
            raise ValueError(f"{self.url}: {chunk.decode()} does not inflate: {e}") from None
        if len(stream) != declared or not inflater.eof:
            raise ValueError(f"{self.url}: {chunk.decode()} declares {declared} bytes inflated and holds "
                             f"{'more' if len(stream) > declared else 'another length'}")
        return stream

    def layer_objects(self, chunk: bytes, stream: bytes) -> np.ndarray:
        """One row per object of an inflated layer: id, c0, r0, c1, r1, offset of its rows, bytes of its rows,
        rows. Checks the layer's header against the frame and that the records fill the stream exactly."""
        what = f"{self.url}: {chunk.decode()}"
        if not stream:
            return np.zeros((0, 8), np.int64)
        if len(stream) < LAYER_HEAD.size:
            raise ValueError(f"{what}: {len(stream)} bytes inflated, less than a layer's header")
        version, nx, ny, count, follow, _, _ = LAYER_HEAD.unpack_from(stream)
        if version != 3:
            raise ValueError(f"{what}: binary layer encoding {version}, only 3 is read")
        if (ny, nx) != (self.ny, self.nx):
            raise ValueError(f"{what}: the layer is {ny} x {nx}, the image {self.ny} x {self.nx}")
        if follow != len(stream) - LAYER_HEAD.size:
            raise ValueError(f"{what}: the header says {follow} bytes follow, {len(stream) - LAYER_HEAD.size} do")
        table = np.zeros((count, 8), np.int64)
        pos = LAYER_HEAD.size
        for i in range(count):
            if pos + OBJECT_HEAD.size > len(stream):
                raise ValueError(f"{what}: the stream ends inside object {i + 1} of {count}")
            oid, c0, r0, c1, r1, nbytes, rows, _, _ = OBJECT_HEAD.unpack_from(stream, pos)
            body = nbytes - OBJECT_HEAD.size
            if body < 0 or body % 8 or pos + nbytes > len(stream) or not (c0 <= c1 < nx and r0 <= r1 < ny):
                raise ValueError(f"{what}: object {i + 1} (id {oid}) has box rows {r0}..{r1}, columns {c0}..{c1} "
                                 f"and {nbytes} bytes, which do not fit the layer")
            table[i] = oid, c0, r0, c1, r1, pos + OBJECT_HEAD.size, body, rows
            pos += nbytes
        if pos != len(stream):
            raise ValueError(f"{what}: {len(stream) - pos} bytes are left after the layer's {count} objects")
        return table

    def describe_layers(self) -> str:
        """What a binding chooses params.layer from: each layer's name with its objects and the ids they carry."""
        lines = []
        for name, chunk in self.layers():
            if chunk not in self.chunks:
                lines.append(f"{name!r} (listed, but without data: no {chunk.decode()})")
                continue
            try:
                table = self.layer_objects(chunk, self.layer_stream(chunk))
            except ValueError as e:
                lines.append(f"{name!r} (unreadable: {e})")
                continue
            ids = np.unique(table[:, 0])
            if len(table) == 0:
                lines.append(f"{name!r} (no objects: all 0)")
            elif len(table) == 1:
                lines.append(f"{name!r} (1 object, id {ids[0]})")
            elif len(ids) == len(table):
                lines.append(f"{name!r} ({len(table)} objects, each its own id, {ids[0]}..{ids[-1]})")
            elif len(ids) == 1:
                lines.append(f"{name!r} ({len(table)} objects, all with id {ids[0]}: a mask of 0 and {ids[0]})")
            else:
                lines.append(f"{name!r} ({len(table)} objects sharing {len(ids)} ids, {ids[0]}..{ids[-1]})")
        return ", ".join(lines)


class _Frame:
    """The image frame as cyx."""

    def __init__(self, nd2: _Nd2):
        self._nd2 = nd2
        attrs, url = nd2.attrs, nd2.url
        compression = attrs.get("eCompression", 2)
        if compression != 2:
            raise ValueError(f"{url}: eCompression {compression!r} "
                             f"({COMPRESSION.get(compression, 'unknown')}); only uncompressed frames are read")
        if nd2.bits not in (8, 16) or attrs.get("ePixelType", 1) != 1:
            raise ValueError(f"{url}: uiBpcInMemory {nd2.bits}, ePixelType {attrs.get('ePixelType')!r}; "
                             "only unsigned 8- and 16-bit pixels are read")
        self.dtype = np.dtype(np.uint8 if nd2.bits == 8 else np.uint16)
        self._stored = self.dtype.newbyteorder("<")
        packed = nd2.nx * nd2.comp * self._stored.itemsize
        row = attrs.get("uiWidthBytes", packed)     # bytes from one row to the next; may pad the row
        if isinstance(row, bool) or not isinstance(row, int) or row < packed:
            raise ValueError(f"{url}: uiWidthBytes {row!r} is less than a row of {packed} bytes")
        self._row = row
        self.axes = "cyx"
        self.shape: tuple[int, ...] = (nd2.comp, nd2.ny, nd2.nx)
        self.voxel_size_nm = nd2.voxel_size_nm
        self.access = "chunk" if nd2.ranged else "file"
        name = b"ImageDataSeq|%d!" % nd2.frame
        start, length = nd2.header(name)
        if length < 8 + nd2.ny * row:
            raise ValueError(f"{url}: {name.decode()} holds {length} bytes, less than a timestamp and "
                             f"{nd2.ny} rows of {row} bytes")
        self._data = start + 8      # after the frame's timestamp (a float64)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        c, y, x = (region.get(a, slice(None)) for a in "cyx")
        comp, ny, nx = self.shape
        lo, hi, rows = _span(y, ny)
        if hi == lo:
            return np.empty(self.shape, self.dtype)[c, y, x]
        buf = self._nd2.at(self._data + lo * self._row, (hi - lo) * self._row)      # rows lo..hi: one range
        packed = nx * comp * self._stored.itemsize
        block = np.frombuffer(buf, np.uint8).reshape(hi - lo, self._row)[:, :packed]    # drop any row padding
        block = np.ascontiguousarray(block).view(self._stored).reshape(hi - lo, nx, comp)
        out = block.transpose(2, 0, 1)[c]                   # (c, rows, x), or (rows, x) for one component
        return np.ascontiguousarray(out[..., rows, :][..., x]).astype(self.dtype, copy=False)


class _Layer:
    """One binary layer as yx: 0 where no object is, elsewhere the id of the object."""

    def __init__(self, nd2: _Nd2, name: str, chunk: bytes):
        self._nd2, self._chunk, self.name = nd2, chunk, name
        nd2.header(chunk)                   # the layer's data is there; it is inflated at the first read
        self.axes = "yx"
        self.shape: tuple[int, ...] = (nd2.ny, nd2.nx)
        self.dtype = np.dtype(np.uint32)    # ids are stored as uint32
        self.voxel_size_nm = nd2.voxel_size_nm
        self.access = "plane" if nd2.ranged else "file"     # one zlib stream holds every object of the layer
        self._decoded: tuple[bytes, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = (region.get(a, slice(None)) for a in "yx")
        ny, nx = self.shape
        y0, y1, rows = _span(y, ny)
        x0, x1, cols = _span(x, nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if out.size:
            if self._decoded is None:
                stream = self._nd2.layer_stream(self._chunk)
                self._decoded = stream, self._nd2.layer_objects(self._chunk, stream)
            stream, table = self._decoded
            inside = ((table[:, 2] < y1) & (table[:, 4] >= y0) & (table[:, 1] < x1) & (table[:, 3] >= x0))
            for oid, c0, r0, c1, r1, start, nbytes, nrows in table[inside].tolist():   # in file order
                self._paint(out, y0, x0, oid, (c0, r0, c1, r1), nrows,
                            np.frombuffer(stream, "<u4", nbytes // 4, start).tolist())
        return np.ascontiguousarray(out[rows][..., cols])

    def _paint(self, out: np.ndarray, y0: int, x0: int, oid: int, box: tuple[int, int, int, int], nrows: int,
               words: list[int]) -> None:
        """Write `oid` on the runs of one object that fall in `out`, whose corner is (y0, x0) of the layer.
        Objects outside a region are passed over by their boxes, so a run outside its object's box is refused."""
        c0, r0, c1, r1 = box
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        i, problem = 0, ""
        try:
            for _ in range(nrows):
                row, runs = words[i], words[i + 1]
                i += 2
                for _ in range(runs):
                    col, stop = words[i], words[i] + words[i + 1]
                    i += 2
                    if not (r0 <= row <= r1 and c0 <= col < stop <= c1 + 1):
                        problem = (f"row {row}, columns {col}..{stop - 1} lie outside its box "
                                   f"(rows {r0}..{r1}, columns {c0}..{c1})")
                        break
                    if y0 <= row < y1 and col < x1 and stop > x0:
                        out[row - y0, max(col, x0) - x0:min(stop, x1) - x0] = oid
                if problem:
                    break
            else:
                if i != len(words):
                    problem = f"{4 * (len(words) - i)} bytes are left after its {nrows} rows"
        except IndexError:
            problem = "its rows run past its record"
        if problem:
            raise ValueError(f"{self._nd2.url}: {self._chunk.decode()} (layer {self.name!r}): "
                             f"object id {oid}: {problem}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"nd2-binary-layer-http-i1683 reads one file, got {len(src.urls)} urls")
    frame = src.params.get("frame")
    if frame is not None and (isinstance(frame, bool) or not isinstance(frame, int) or frame < 0):
        raise ValueError(f"params.frame must be a frame index from 0, got {frame!r}")
    nd2 = _Nd2(io, src.urls[0], frame)
    if "layer" not in src.params:
        return _Frame(nd2)

    wanted = src.params["layer"]
    layers = nd2.layers()
    if not layers:
        raise ValueError(f"{nd2.url}: the file has no binary layers ("
                         + ("its BinaryMetadata_v1 lists none" if BINARY_META in nd2.chunks
                            else "no CustomDataVar|BinaryMetadata_v1 chunk")
                         + "), so params.layer has nothing to name; without params.layer the image frame is read")
    matches = [chunk for name, chunk in layers if name == wanted]
    if len(matches) != 1:
        problem = (f"{len(matches)} layers are named {wanted!r}, which the snippet cannot tell apart" if matches
                   else f"params.layer {wanted!r} is not a binary layer of the file")
        raise ValueError(f"{nd2.url}: {problem}; frame {nd2.frame} has the layers: {nd2.describe_layers()}")
    if matches[0] not in nd2.chunks:
        raise ValueError(f"{nd2.url}: layer {wanted!r} is listed, but the file has no {matches[0].decode()} "
                         f"(no data of it for frame {nd2.frame})")
    return _Layer(nd2, str(wanted), matches[0])
