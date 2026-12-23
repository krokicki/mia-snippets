"""One VAST volume file read by range: a .vsv image ('VSV2', 8-bit grey) or a .vsseg segmentation layer
('VSS1', 16-bit segment ids), presented zyx at full resolution.

The layout was worked out from the bytes of the files of S-BIAD3895 (no public description of the format was
used); README.md says what was established and how. All integers are little-endian.

Both files hold the volume as blocks of 16 x 16 x 16 voxels behind a tree of tables, one tree per mip level:

  level table   one u64 file offset per mip level, to the level's top node
  node          16 x 16 x 16 entries (index x + 16 y + 256 z), each the offset of a node one step down or, at
                the last step, of a leaf table; 0 = nothing stored below
  leaf table    16 x 16 x 16 blocks (256 voxels along each axis), each with the offset of its block; 0 = no block
  block         16 planes of 16 x 16 voxels

A .vsv node is 4096 u64; its leaf table is 4096 u16 block sizes, then 4096 u64 offsets. A .vsseg node and leaf
table are 4096 u8 flags, then 4096 u64 offsets.

A .vsv block is one of two kinds, named by its first byte: 01 v, two bytes, a block that is the value v
throughout; 02 k, the block's 4096 voxels (plane after plane, each plane along a Z-order curve) cut into
4096 >> k units of 2**k voxels, k from 0 to 12, each unit bit-packed by itself. Up to k = 8 a unit lies inside
one plane; from k = 9 on it holds 2, 4, 8 or all 16 planes.
"""
from __future__ import annotations

import struct
from typing import Callable

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

EDGE = 16                     # voxels along a block's edge, and entries along a table's edge
TABLE = EDGE ** 3             # entries of a node or leaf table, blocks of a leaf table, voxels of a block
SPAN = EDGE * EDGE            # voxels along a leaf table's edge
CAPACITY = 256                # rows of a .vsseg segment table
ROW = 512                     # bytes of one segment name (UTF-16)
HELD = 64                     # leaf tables kept in memory
BATCH = 32 << 20              # bytes of blocks asked for in one call
GAP = 64 << 10                # blocks this near in the file are read as one run of bytes
RUN = 8 << 20                 # the longest such run
TOGETHER = 2048               # .vsv blocks unpacked side by side

_I = np.arange(256)


def _even_bits(v: np.ndarray) -> np.ndarray:
    v = v & 0x55
    v = (v | (v >> 1)) & 0x33
    return (v | (v >> 2)) & 0x0F


# a plane of a .vsv block stores its 256 voxels along a Z-order curve: bit 0 of the position is bit 0 of x,
# bit 1 is bit 0 of y, and so on. RASTER[y * 16 + x] is the position of voxel (y, x) on the curve.
RASTER = np.empty(256, np.intp)
RASTER[_even_bits(_I >> 1) * EDGE + _even_bits(_I)] = _I


KINDS = ("If the bytes are text (an error document of the server), the transfer changed them and the read is to be "
         "made again in a new job; if they are a kind of block this reader does not know, it needs a new reader.")


class VastError(ValueError):
    """The file is not what this reader was written for, or a param names nothing in it."""


def _vsv_blocks(bodies: list[memoryview], k: int, planes: np.ndarray, url: str) -> np.ndarray:
    """Planes `planes` (0 to 15) of .vsv blocks that all start with 02 k, as (block, plane, y, x).

    Behind its two bytes a block is 4096 >> k units, which cut its 4096 voxels (plane after plane, each plane
    along the Z-order curve) into runs of 2**k. A unit is its bit depth n (0 to 8), its lowest value, and 2**k
    offsets from that value of n bits each, packed from the low bit of each byte. The blocks are walked side by
    side, a unit a step, and only the voxels asked for are unpacked."""
    sizes = np.fromiter((len(body) for body in bodies), np.int64, len(bodies))
    starts = np.cumsum(sizes) - sizes
    buf = np.frombuffer(b"".join(bodies) + bytes(4), np.uint8)
    units = TABLE >> k
    depth = np.empty((len(bodies), units), np.int64)
    low = np.empty((len(bodies), units), np.int64)
    payload = np.empty((len(bodies), units), np.int64)
    p, last = starts + 2, buf.size - 2
    for u in range(units):
        q = np.minimum(p, last)                        # a block that ends early is caught below
        depth[:, u], low[:, u], payload[:, u] = buf[q], buf[q + 1], p + 2
        p = p + 2 + ((depth[:, u] << k) + 7 >> 3)
    wrong = np.nonzero((p != starts + sizes) | (depth > 8).any(axis=1))[0]
    if wrong.size:
        i = int(wrong[0])
        raise VastError(f"{url}: a block of {sizes[i]} bytes that starts with {bytes(bodies[i][:2]).hex()} does "
                        f"not hold {units} units of at most 8 bits a voxel that end at its size (bytes "
                        f"{bytes(bodies[i][:16]).hex()}...): not a block this reader knows, or bytes that the "
                        f"transfer changed. {KINDS}")
    at = planes[:, None] * SPAN + RASTER[None, :]      # where each voxel asked for lies in the block's sequence
    unit, within = at >> k, at & ((1 << k) - 1)
    n = depth[:, unit]
    bit = payload[:, unit] * 8 + n * within
    byte = np.minimum(bit >> 3, last)
    word = buf[byte].astype(np.int64) | (buf[byte + 1].astype(np.int64) << 8)
    values = low[:, unit] + ((word >> (bit & 7)) & ((1 << n) - 1))
    if int(values.max()) > 255:
        raise VastError(f"{url}: a unit whose lowest value and offset pass 255 in an 8-bit volume")
    return values.astype(np.uint8).reshape(len(bodies), len(planes), EDGE, EDGE)


def _vsseg_block(block: memoryview, url: str) -> np.ndarray | int:
    """A .vsseg block: 12 bytes (bytes per voxel = 2, 1 where the block is one id, a u32 the file counts edits
    with), then one u16 id or 4096 of them, x fastest, then y, then z."""
    if len(block) < 14 or block[0] != 2 or block[1] > 1:
        raise VastError(f"{url}: a block starts with bytes {bytes(block[:4]).hex()}; this reader decodes 16-bit "
                        f"blocks that are plain (02 00) or one id (02 01)")
    if block[1] == 1:
        return int.from_bytes(block[12:14], "little")
    if len(block) < 12 + 2 * TABLE:
        raise VastError(f"{url}: a plain block of {len(block)} bytes, not {12 + 2 * TABLE}")
    return np.frombuffer(block, "<u2", TABLE, 12).reshape(EDGE, EDGE, EDGE)


class VastArray:
    axes = "zyx"
    access = "chunk"

    def __init__(self, url: str, io: IO, params: dict):
        self._url, self._io = url, io
        self._many: Callable | None = getattr(io, "read_many", None)
        self._file = None
        head = self._read([(0, 256)])[0]
        magic = head[:4]
        if magic == b"VSV2":
            self._image = True
            (levels,), (table,) = struct.unpack_from("<I", head, 0x38), struct.unpack_from("<Q", head, 0x48)
            size, edges, voxel = (struct.unpack_from("<3I", head, 0x68), struct.unpack_from("<6I", head, 0x74),
                                  struct.unpack_from("<3f", head, 0x98))
            self.dtype = np.dtype(np.uint8)
        elif magic == b"VSS1":
            self._image = False
            (levels,), table = struct.unpack_from("<I", head, 0x0C), 0x74
            size, edges, voxel = (struct.unpack_from("<3I", head, 0x38), struct.unpack_from("<6I", head, 0x44),
                                  struct.unpack_from("<3f", head, 0x10))
            (self._last,), (meta,) = struct.unpack_from("<Q", head, 0x64), struct.unpack_from("<Q", head, 0x6C)
            if struct.unpack_from("<I", head, 8)[0] != 2 or meta != table + 8 * levels:
                raise VastError(f"{url}: a VSS1 header this reader does not know (bytes per voxel "
                                f"{struct.unpack_from('<I', head, 8)[0]}, segment table at {meta})")
            self._meta = meta
            self.dtype = np.dtype(np.uint16)
        else:
            raise VastError(f"{url}: starts with {magic!r}; this reader takes a VAST .vsv ('VSV2') or .vsseg "
                            f"('VSS1') file")
        if edges != (EDGE,) * 6 or not 1 <= levels <= 32 or min(size) < 1:
            raise VastError(f"{url}: size {size}, {levels} mip levels and block/table edges {edges}; this reader "
                            f"decodes blocks and tables of 16 along every axis")
        self.shape = (size[2], size[1], size[0])
        # the header states three numbers and no unit; VAST's own dialogs give a voxel size in nm
        self.voxel_size_nm = ({"z": float(voxel[2]), "y": float(voxel[1]), "x": float(voxel[0])}
                              if min(voxel) > 0 else None)
        self._top = struct.unpack_from("<Q", self._read([(table, table + 8)])[0])[0]
        # a level has as many steps of nodes above its leaf tables as its longest axis needs
        self._steps, tables = 1, max(-(-n // SPAN) for n in size)
        while EDGE ** self._steps < tables:
            self._steps += 1
        self._nodes: dict[int, np.ndarray] = {}
        self._leaves: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray] | None] = {}
        self._keep: np.ndarray | None = None
        chosen, collapse = params.get("segments"), params.get("collapse", False)
        if not isinstance(collapse, bool):
            raise VastError(f"`collapse` is true or false, not {collapse!r}")
        if self._image:
            if chosen is not None or collapse:
                raise VastError(f"{url}: `segments` and `collapse` are for a .vsseg file; this is a .vsv image, "
                                f"which has no segments")
        elif chosen is not None or collapse:
            self._keep = self._chosen(chosen, collapse)

    # ---- bytes -------------------------------------------------------------------------------------------

    def _read(self, spans: list[tuple[int, int]]) -> list[bytes]:
        if self._many is not None:
            bodies = self._many([(self._url, start, end) for start, end in spans])
        else:
            if self._file is None:
                self._file = self._io.open(self._url)
            bodies = []
            for start, end in spans:
                self._file.seek(start)
                bodies.append(self._file.read(end - start))
        for (start, end), body in zip(spans, bodies):
            if body is None or len(body) != end - start:
                raise VastError(f"{self._url}: bytes {start} to {end} are not in the file "
                                f"({'no file' if body is None else len(body)} read): a truncated or changed file")
        return bodies

    # ---- segments ----------------------------------------------------------------------------------------

    def segments(self) -> list[dict]:
        """The segment table of a .vsseg: one row per id from 0 (Background) to the last one the header names."""
        c, count = CAPACITY, self._last + 1
        if count > c:
            raise VastError(f"{self._url}: {count} segments; this reader knows the table of up to {c}")
        meta = self._read([(self._meta, self._meta + 8 + c * (64 + ROW))])[0]
        anchor = np.frombuffer(meta, "<i4", 3 * c, 8 + 8 * c).reshape(c, 3)
        box = np.frombuffer(meta, "<i4", 6 * c, 8 + 20 * c).reshape(c, 6)
        tree = np.frombuffer(meta, "<i4", 4 * c, 8 + 44 * c).reshape(c, 4)
        rows = []
        for i in range(count):
            at = 8 + 64 * c + ROW * i
            name = meta[at:at + ROW].decode("utf-16-le", "replace").split("\0")[0]
            parent = int(tree[i, 0])
            if not name or not 0 <= parent < count:
                raise VastError(f"{self._url}: segment {i} of {count} has no name or a parent {parent} outside "
                                f"the table: not the segment table this reader knows")
            rows.append({"id": i, "name": name, "parent": parent, "painted": bool(anchor[i, 0] >= 0),
                         "box": [int(v) for v in box[i]]})
        return rows

    def _offer(self, rows: list[dict]) -> str:
        lines = []
        for r in rows[1:]:
            where = (f"painted, x {r['box'][0]}-{r['box'][3]} y {r['box'][1]}-{r['box'][4]} "
                     f"z {r['box'][2]}-{r['box'][5]}" if r["painted"] else "never painted")
            under = f", child of {r['parent']} {rows[r['parent']]['name']!r}" if r["parent"] else ""
            lines.append(f"{r['id']} {r['name']!r} ({where}{under})")
        return (f"{self._url} has {len(rows) - 1} segments beside 0 'Background' (id name, as the file's segment "
                f"table gives them; voxels hold the id): " + "; ".join(lines))

    def _chosen(self, wanted: object, collapse: bool) -> np.ndarray:
        """What each stored id reads as: its top-level parent's id under `collapse`, then 0 unless `segments`
        names it. An id the table does not hold reads as itself, or 0 where `segments` is set."""
        rows = self.segments()
        reads = np.arange(1 << 16, dtype=np.uint16)
        if collapse:
            for r in rows[1:]:
                top, steps = r["id"], 0
                while rows[top]["parent"] and steps < len(rows):       # a parent of 0 is the top of the tree
                    top, steps = rows[top]["parent"], steps + 1
                reads[r["id"]] = top
        if wanted is None:
            return reads
        if isinstance(wanted, (str, int)) and not isinstance(wanted, bool):
            wanted = [wanted]
        if not isinstance(wanted, list) or not wanted:
            raise VastError(f"`segments` is a list of segment ids or names, not {wanted!r}. {self._offer(rows)}")
        kept = np.zeros(1 << 16, bool)
        for one in wanted:
            ids = [r["id"] for r in rows[1:]
                   if (r["id"] == one if isinstance(one, int) and not isinstance(one, bool) else r["name"] == one)]
            if not ids:
                raise VastError(f"`segments` names {one!r}, which is no segment of the file. {self._offer(rows)}")
            kept[ids] = True
        return np.where(kept[reads], reads, 0).astype(np.uint16)

    # ---- the tree ----------------------------------------------------------------------------------------

    def _load_nodes(self, offsets: list[int]) -> None:
        offsets = [o for o in dict.fromkeys(offsets) if o not in self._nodes]
        skip = 0 if self._image else TABLE
        bodies = self._read([(o + skip, o + skip + 8 * TABLE) for o in offsets])
        for o, body in zip(offsets, bodies):
            self._nodes[o] = np.frombuffer(body, "<u8")

    def _load_leaves(self, keys: list[tuple[int, int, int]]) -> None:
        """Leaf tables by their (z, y, x) place in the level, in units of 256 voxels."""
        missing = [k for k in keys if k not in self._leaves]
        if not missing:
            return
        if len(self._leaves) + len(missing) > HELD:
            self._leaves.clear()                          # and every key asked for is loaded again
        else:
            keys = missing
        at = {k: self._top for k in keys}                 # walk every key down one step of nodes at a time
        for step in range(self._steps - 1, -1, -1):
            self._load_nodes([o for o in at.values() if o])
            for k, o in at.items():
                if o:
                    z, y, x = (v // EDGE ** step % EDGE for v in k)
                    at[k] = int(self._nodes[o][x + EDGE * y + SPAN * z])
        found = [k for k in keys if at[k]]
        head = 2 * TABLE if self._image else TABLE
        bodies = self._read([(at[k], at[k] + head + 8 * TABLE) for k in found])
        for k in keys:
            self._leaves[k] = None
        for k, body in zip(found, bodies):
            self._leaves[k] = (np.frombuffer(body, "<u2" if self._image else np.uint8, TABLE),
                               np.frombuffer(body, "<u8", TABLE, head))

    # ---- voxels ------------------------------------------------------------------------------------------

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index = []
        for axis, n in zip(self.axes, self.shape):
            r = region.get(axis, slice(None))
            if isinstance(r, slice):
                index.append(range(*r.indices(n)))
            elif not -n <= r < n:
                raise IndexError(f"{axis} index {r} outside 0..{n - 1}")
            else:
                index.append(range(r % n, r % n + 1))
        zs, ys, xs = index
        out_shape = tuple(len(r) for r in index)
        squeeze = tuple(i for i, a in enumerate(self.axes) if not isinstance(region.get(a, slice(None)), slice))
        if 0 in out_shape:
            return np.zeros(out_shape, self.dtype).squeeze(squeeze)
        # the box that spans the rows and columns asked for; planes are taken one by one, so a step along z
        # reads only the planes it names
        y0, y1 = min(ys[0], ys[-1]), max(ys[0], ys[-1]) + 1
        x0, x1 = min(xs[0], xs[-1]), max(xs[0], xs[-1]) + 1
        box = np.zeros((len(zs), y1 - y0, x1 - x0), self.dtype)
        planes: dict[int, list[tuple[int, int]]] = {}          # block along z -> (plane in block, plane in box)
        for i, z in enumerate(zs):
            planes.setdefault(z // EDGE, []).append((z % EDGE, i))
        for lz in sorted({bz // EDGE for bz in planes}):
            for ly in range(y0 // SPAN, (y1 - 1) // SPAN + 1):
                keys = [(lz, ly, lx) for lx in range(x0 // SPAN, (x1 - 1) // SPAN + 1)]
                self._load_leaves(keys)
                self._fill(box, [key for key in keys if self._leaves[key] is not None], planes, y0, y1, x0, x1)
        if self._keep is not None:
            box = self._keep[box]
        box = box[:, ys[0] - y0::ys.step, xs[0] - x0::xs.step] if (ys.step, xs.step) != (1, 1) else box
        return np.ascontiguousarray(box).squeeze(squeeze)

    def _fill(self, box: np.ndarray, keys: list[tuple[int, int, int]], planes: dict[int, list[tuple[int, int]]],
              y0: int, y1: int, x0: int, x1: int) -> None:
        """Write into `box` what the blocks of a row of leaf tables hold of it. The blocks are asked for together,
        at most BATCH bytes a time, so that `io` fetches what lies side by side in the file in one request and
        several requests at once."""
        wanted, held = [], 0
        for lz, ly, lx in keys:
            first, offsets = self._leaves[(lz, ly, lx)]
            for bz in (b for b in planes if b // EDGE == lz):
                for by in range(max(y0 // EDGE, ly * EDGE), min((y1 - 1) // EDGE, ly * EDGE + EDGE - 1) + 1):
                    for bx in range(max(x0 // EDGE, lx * EDGE), min((x1 - 1) // EDGE, lx * EDGE + EDGE - 1) + 1):
                        e = bx % EDGE + EDGE * (by % EDGE) + SPAN * (bz % EDGE)
                        offset = int(offsets[e])
                        if not offset:
                            continue                   # no block: 0, which a label reads as Background
                        if self._image:
                            size = int(first[e])
                        else:
                            size = 14 if first[e] == 1 else 12 + 2 * TABLE
                        wanted.append((bz, by, bx, offset, size))
                        held += size
                        if held >= BATCH:
                            self._place(box, wanted, planes, y0, y1, x0, x1)
                            wanted, held = [], 0
        if wanted:
            self._place(box, wanted, planes, y0, y1, x0, x1)

    def _place(self, box: np.ndarray, wanted: list[tuple[int, int, int, int, int]],
               planes: dict[int, list[tuple[int, int]]], y0: int, y1: int, x0: int, x1: int) -> None:
        """Read the blocks `wanted` (block z, y, x, offset, size) and write what they hold of `box` into it.
        Blocks that lie within GAP bytes of each other in the file are asked for as one run of bytes: VAST
        writes the blocks of a region one after another, and a read is then a few runs, not one per block."""
        runs: list[list[int]] = []
        part: list[tuple[int, int]] = [(0, 0)] * len(wanted)
        for j in sorted(range(len(wanted)), key=lambda j: wanted[j][3]):
            offset, size = wanted[j][3:]
            if runs and offset - runs[-1][1] <= GAP and offset + size - runs[-1][0] <= RUN:
                runs[-1][1] = max(runs[-1][1], offset + size)
            else:
                runs.append([offset, offset + size])
            part[j] = (len(runs) - 1, offset - runs[-1][0])
        read = [memoryview(body) for body in self._read([(start, end) for start, end in runs])]
        bodies = [read[r][at:at + wanted[j][4]] for j, (r, at) in enumerate(part)]
        places = []
        for bz, by, bx, _, _ in wanted:
            ya, yb = max(y0, by * EDGE), min(y1, by * EDGE + EDGE)
            xa, xb = max(x0, bx * EDGE), min(x1, bx * EDGE + EDGE)
            places.append(((slice(ya - by * EDGE, yb - by * EDGE), slice(xa - bx * EDGE, xb - bx * EDGE)),
                           (slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))))
        if not self._image:
            for (bz, *_), (inner, outer), body in zip(wanted, places, bodies):
                block = _vsseg_block(body, self._url)
                for pz, i in planes[bz]:
                    box[(i, *outer)] = block if isinstance(block, int) else block[(pz, *inner)]
            return
        packed: dict[tuple[int, int], list[int]] = {}          # (block along z, k) -> blocks decoded together
        for j, ((bz, *_), (inner, outer), body) in enumerate(zip(wanted, places, bodies)):
            if len(body) == 2 and body[0] == 1:
                for _, i in planes[bz]:
                    box[(i, *outer)] = body[1]                  # 01 v: the block is v throughout
            elif len(body) > 2 and body[0] == 2 and body[1] <= 12:
                packed.setdefault((bz, body[1]), []).append(j)
            else:
                raise VastError(f"{self._url}: a block of {len(body)} bytes starts with bytes "
                                f"{bytes(body[:2]).hex()}; this reader decodes 01 v (two bytes, one value) and "
                                f"02 k (bit-packed units of 2**k voxels, k 0 to 12). {KINDS}")
        for (bz, k), group in packed.items():
            into, within = [i for _, i in planes[bz]], np.array([pz for pz, _ in planes[bz]])
            for at in range(0, len(group), TOGETHER):
                some = group[at:at + TOGETHER]
                decoded = _vsv_blocks([bodies[j] for j in some], k, within, self._url)
                for j, block in zip(some, decoded):
                    inner, outer = places[j]
                    box[(into, *outer)] = block[(slice(None), *inner)]


def open_array(src: Source, io: IO) -> Array:
    """Open one .vsv or .vsseg file. Reads the header and, where a param needs it, the segment table."""
    if len(src.urls) != 1:
        raise VastError(f"this reader takes one .vsv or .vsseg file, not {len(src.urls)} urls")
    return VastArray(src.urls[0], io, src.params)
