"""A label only: the mesh objects of one Blender layer of a NeuroMorph .blend file, filled as one `zyx` label of
instance ids on the grid of the image stack the meshes were drawn on (one single-page TIFF per z slice).

`urls`, told apart by their names, in any order:

    one .blend              an uncompressed Blender file of the versions that keep objects in 20 layers (up to
                            2.79), read as data: its block table, its own description of its structs (DNA1), and
                            from those the scene's properties, the objects and their meshes. Nothing in it is run:
                            the Python texts it embeds are never read
    the stack's .tif files  plain urls, zip members, or a glob (`<zip>::Mouse 1/Mouse1_stack/*.tif`): bind the
                            raw's own urls. They are counted and the first is opened for its rows, columns and
                            resolution; no pixel is decoded

Where a mesh lies on the grid is what the file itself says. NeuroMorph keeps the stack's size in the scene
(`x_side`, `y_side`, `z_side`, in the unit of the mesh coordinates: micrometres) and shows image k of N on the
plane z = k * z_side / (N - 1), across x from 0 to x_side, its top row at y = y_side - (rows / columns) * x_side
(0 for a square image) and y growing down the rows. So

    column = x / (x_side / columns)        row = rows + (y - y_side) / (x_side / columns)
    slice  = z / (z_side / (N - 1))

and voxel (slice k, row j, column i) holds the id of the object whose surface encloses the point at column
i + 0.5, row j + 0.5 on the plane of slice k, 0 where none does. Ids are 1.. in the order of the object names of
the layer; where several objects enclose a voxel, the one that encloses the least volume keeps it.

`open_array` fetches the .blend (a deflated zip member cannot be read in part) and reads its tables; the vertices
of the layer are read at the first `read`, which fills only the planes and the window it is asked for.
"""
import struct
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "blend-neuromorph-layer-meshes-tiff-grid-i1584"
LAYERS = 20                     # a Blender scene of these versions has 20 layers: bit n - 1 of Object.lay
OB_MESH = 1                     # Object.type of a mesh object
OB_EMPTY = 0
SIDES = ("x_side", "y_side", "z_side")
SHOWN = 6                       # names listed per layer in an error
MICRON_NM = 1000.0
IDP_STRING, IDP_INT, IDP_FLOAT, IDP_GROUP, IDP_DOUBLE = 0, 1, 2, 6, 8
SCALAR = {"char": "b", "uchar": "B", "short": "h", "ushort": "H", "int": "i", "float": "f", "double": "d",
          "int64_t": "q", "uint64_t": "Q"}
Index = int | slice


class Blend:
    """A .blend file as data: the file blocks by the address they had in memory, and the layout of every struct
    as the file's DNA1 block states it, so no offset is assumed for a version."""

    def __init__(self, path: Path, name: str) -> None:
        self.name = name
        self.file: BinaryIO = open(path, "rb")
        head = self.file.read(12)
        if head[:2] == b"\x1f\x8b" or head[:4] == b"\x28\xb5\x2f\xfd":
            raise ValueError(f"{NAME}: {name} is a compressed .blend (gzip or zstd); this snippet reads the "
                             f"uncompressed file only")
        if head[:7] != b"BLENDER" or head[7:8] not in b"_-" or head[8:9] not in b"vV" or not head[9:12].isdigit():
            raise ValueError(f"{NAME}: {name} does not start with a Blender file header (BLENDER, pointer size, "
                             f"byte order, version): it starts with {head!r}")
        self.pointer = 8 if head[7:8] == b"-" else 4
        self.order = "<" if head[8:9] == b"v" else ">"
        self.version = int(head[9:12])
        self.blocks: dict[int, tuple[int, int, int, int]] = {}      # old address -> offset, size, struct, count
        self.coded: dict[str, list[int]] = {}                       # block code -> old addresses, in file order
        header = struct.Struct(self.order + ("4siQii" if self.pointer == 8 else "4siIii"))
        size = self.file.seek(0, 2)
        at, dna = 12, None
        while at + header.size <= size:
            self.file.seek(at)
            code, length, old, sdna, count = header.unpack(self.file.read(header.size))
            if code[:4] == b"ENDB":
                break
            if length < 0 or at + header.size + length > size:
                raise ValueError(f"{NAME}: {name}: the block at byte {at} gives a length of {length}, past the "
                                 f"file's {size} bytes: the file is cut or is not a .blend of this layout")
            if code == b"DNA1":
                dna = (at + header.size, length)
            else:
                self.blocks[old] = (at + header.size, length, sdna, count)
                self.coded.setdefault(code.rstrip(b"\0").decode("latin-1"), []).append(old)
            at += header.size + length
        if dna is None:
            raise ValueError(f"{NAME}: {name} has no DNA1 block, which describes its structs")
        self._dna(self._at(*dna))
        self._layouts: dict[str, dict[str, tuple[int, str, bool, int]]] = {}

    def _at(self, offset: int, length: int) -> bytes:
        self.file.seek(offset)
        return self.file.read(length)

    def _dna(self, d: bytes) -> None:
        """SDNA: NAME (field names), TYPE (type names), TLEN (their sizes), STRC (each struct's fields)."""
        o = self.order

        def strings(tag: bytes, at: int) -> tuple[list[str], int]:
            if d[at:at + 4] != tag:
                raise ValueError(f"{NAME}: {self.name}: DNA1 has {d[at:at + 4]!r} where {tag!r} is expected")
            count, = struct.unpack_from(o + "i", d, at + 4)
            at, out = at + 8, []
            for _ in range(count):
                end = d.index(b"\0", at)
                out.append(d[at:end].decode("latin-1"))
                at = end + 1
            return out, (at + 3) & ~3

        if d[:4] != b"SDNA":
            raise ValueError(f"{NAME}: {self.name}: DNA1 does not start with SDNA")
        names, at = strings(b"NAME", 4)
        self.types, at = strings(b"TYPE", at)
        if d[at:at + 4] != b"TLEN":
            raise ValueError(f"{NAME}: {self.name}: DNA1 has no TLEN")
        self.sizes = dict(zip(self.types, struct.unpack_from(f"{o}{len(self.types)}h", d, at + 4)))
        at = (at + 4 + 2 * len(self.types) + 3) & ~3
        if d[at:at + 4] != b"STRC":
            raise ValueError(f"{NAME}: {self.name}: DNA1 has no STRC")
        count, = struct.unpack_from(o + "i", d, at + 4)
        at += 8
        self.structs: list[tuple[str, list[tuple[str, str]]]] = []
        for _ in range(count):
            kind, fields = struct.unpack_from(o + "hh", d, at)
            pairs = struct.unpack_from(f"{o}{2 * fields}h", d, at + 4)
            self.structs.append((self.types[kind], [(self.types[pairs[2 * i]], names[pairs[2 * i + 1]])
                                                    for i in range(fields)]))
            at += 4 + 4 * fields
        self.index = {name: i for i, (name, _) in enumerate(self.structs)}

    def layout(self, kind: str) -> dict[str, tuple[int, str, bool, int]]:
        """Field name -> (offset, type, is a pointer, number of items) of one struct."""
        if kind not in self._layouts:
            if kind not in self.index:
                raise ValueError(f"{NAME}: {self.name} (Blender {self.version}) describes no struct {kind}")
            at, out = 0, {}
            for of, declared in self.structs[self.index[kind]][1]:
                pointer = declared.startswith(("*", "(*"))
                items = 1
                for part in declared.split("[")[1:]:
                    items *= int(part.rstrip("]"))
                plain = declared.split("[")[0].strip("*()")
                out[plain] = (at, of, pointer, items)
                at += (self.pointer if pointer else self.sizes[of]) * items
            self._layouts[kind] = out
        return self._layouts[kind]

    def where(self, kind: str, path: str) -> tuple[int, str, bool, int]:
        """A field by its dotted path through nested structs (`id.name`)."""
        at, found = 0, (0, kind, False, 1)
        for part in path.split("."):
            fields = self.layout(found[1])
            if part not in fields:
                raise ValueError(f"{NAME}: {self.name} (Blender {self.version}): struct {found[1]} has no field "
                                 f"{part}; it has {', '.join(sorted(fields))}")
            found = fields[part]
            at += found[0]
        return at, found[1], found[2], found[3]

    def get(self, data: bytes, kind: str, path: str) -> Any:
        """A field's value: a number, a tuple of numbers, a pointer (the address), or a char array's text."""
        at, of, pointer, items = self.where(kind, path)
        if pointer:
            values = struct.unpack_from(self.order + ("Q" if self.pointer == 8 else "I") * items, data, at)
        elif of == "char" and items > 1:
            return data[at:at + items].split(b"\0")[0].decode("utf-8", "replace")
        elif of in SCALAR:
            values = struct.unpack_from(self.order + SCALAR[of] * items, data, at)
        else:
            raise ValueError(f"{NAME}: {self.name}: field {path} of {kind} is a {of}, not a number")
        return values[0] if items == 1 else values

    def block(self, address: int, kind: str | None = None) -> bytes | None:
        """The bytes of the block that was at `address`; None for no block, or one too short for `kind`."""
        found = self.blocks.get(address)
        if found is None or (kind is not None and found[1] < self.sizes.get(kind, 0)):
            return None
        return self._at(found[0], found[1])

    def records(self, address: int, kind: str, count: int, field: str, dtype: str, width: int) -> np.ndarray:
        """Field `field` (`width` numbers of `dtype`) of the `count` structs `kind` stored at `address`."""
        found = self.blocks.get(address)
        step = self.sizes[kind]
        if found is None or found[1] < count * step:
            raise ValueError(f"{NAME}: {self.name}: no block of {count} {kind} at the address a mesh names")
        at = self.where(kind, field)[0]
        whole = np.dtype({"names": ["v"], "formats": [(self.order + dtype, (width,))], "offsets": [at],
                          "itemsize": step})
        return np.frombuffer(self._at(found[0], count * step), dtype=whole)["v"]

    def properties(self, data: bytes) -> dict[str, Any]:
        """The custom properties of an ID block (its first level): numbers and texts by name."""
        out: dict[str, Any] = {}
        group = self.block(self.get(data, "ID", "properties"), "IDProperty")
        if group is None or self.get(group, "IDProperty", "type") != IDP_GROUP:
            return out
        address, seen = self.get(group, "IDProperty", "data.group.first"), set()
        while address and address not in seen:
            seen.add(address)
            p = self.block(address, "IDProperty")
            if p is None:
                break
            kind, key = self.get(p, "IDProperty", "type"), self.get(p, "IDProperty", "name")
            at = self.where("IDProperty", "data.val")[0]
            if kind == IDP_INT:
                out[key] = struct.unpack_from(self.order + "i", p, at)[0]
            elif kind == IDP_FLOAT:
                out[key] = struct.unpack_from(self.order + "f", p, at)[0]
            elif kind == IDP_DOUBLE:
                out[key] = struct.unpack_from(self.order + "d", p, at)[0]
            elif kind == IDP_STRING:
                text = self.block(self.get(p, "IDProperty", "data.pointer"))
                out[key] = (text or b"").split(b"\0")[0].decode("utf-8", "replace")
            address = self.get(p, "IDProperty", "next")
        return out


class Solid:
    """One object's surface on the grid: corners as (column, row, slice), triangles as corner numbers."""

    def __init__(self, corners: np.ndarray, triangles: np.ndarray) -> None:
        self.corners, self.triangles = corners, triangles
        z = corners[:, 2][triangles]
        self.low, self.high = z.min(axis=1), z.max(axis=1)
        self.least, self.most = corners.min(axis=0), corners.max(axis=0)
        a, b, c = (corners[triangles[:, i]].astype(np.float64) for i in range(3))
        self.volume = abs(float(np.einsum("ij,ij->", a, np.cross(b, c)))) / 6.0

    def outline(self, k: int) -> np.ndarray:
        """The segments (ax, ay, bx, by) in which the plane of slice k cuts the surface. A corner counts as above
        the plane when its z is greater than k, so every cut triangle has one corner alone on its side, and a
        cut edge gives the same point from both triangles that share it (taken from its lower corner)."""
        cut = self.triangles[(self.low <= k) & (self.high > k)]
        if not len(cut):
            return np.empty((0, 4))
        p = self.corners[cut].astype(np.float64)                    # triangles, corners, (x, y, z)
        above = p[:, :, 2] > k
        alone = np.argmax(above == (above.sum(axis=1) == 1)[:, None], axis=1)
        rows = np.arange(len(cut))
        ends = []
        for other in (1, 2):
            a, b = p[rows, alone], p[rows, (alone + other) % 3]
            swap = a[:, 2] > b[:, 2]
            lower, upper = np.where(swap[:, None], b, a), np.where(swap[:, None], a, b)
            t = (k - lower[:, 2]) / (upper[:, 2] - lower[:, 2])
            ends.append(lower[:, :2] + t[:, None] * (upper[:, :2] - lower[:, :2]))
        return np.hstack(ends)


def fill(segments: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0..y1, columns x0..x1 of the area the outline encloses, by the even-odd rule at pixel centres: a
    pixel is inside when an odd number of the outline's crossings of its row lie left of its centre. A row that
    the outline crosses an odd number of times is not closed there (a surface with a hole) and stays empty."""
    height, width = y1 - y0, x1 - x0
    ax, ay, bx, by = segments.T
    swap = ay > by
    ax, bx, ay, by = np.where(swap, bx, ax), np.where(swap, ax, bx), np.where(swap, by, ay), np.where(swap, ay, by)
    first = np.maximum(np.ceil(ay - 0.5), y0).astype(np.int64)          # rows j with ay <= j + 0.5 < by
    last = np.minimum(np.ceil(by - 0.5), y1).astype(np.int64)
    count = np.maximum(last - first, 0)
    if not count.sum():
        return np.zeros((height, width), dtype=bool)
    which = np.repeat(np.arange(len(count)), count)
    row = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + first[which]
    x = ax[which] + (row + 0.5 - ay[which]) / (by[which] - ay[which]) * (bx[which] - ax[which])
    column = np.clip(np.floor(x + 0.5), x0, x1 + 1).astype(np.int64) - x0   # the first pixel right of a crossing
    hits = np.bincount((row - y0) * (width + 2) + column, minlength=height * (width + 2))
    hits = hits.reshape(height, width + 2)
    closed = hits.sum(axis=1) % 2 == 0
    return ((np.cumsum(hits[:, :width], axis=1) % 2) == 1) & closed[:, None]


class LayerLabel:
    """The array: axes zyx, the stack's shape, an unsigned id per voxel."""

    axes = "zyx"
    access = "plane"

    def __init__(self, blend: Blend, chosen: list[tuple[str, bytes]], shape: tuple[int, int, int],
                 sides: tuple[float, float, float], voxel_size_nm: dict[str, float], layer: int) -> None:
        self._blend, self._chosen, self._sides = blend, chosen, sides
        self.shape = shape
        self.layer = layer
        self.objects = [name for name, _ in chosen]                 # objects[id - 1] is the object of an id
        self.dtype = np.dtype(np.uint16 if len(chosen) < 2 ** 16 else np.uint32)
        self.voxel_size_nm = voxel_size_nm
        self._solids: list[tuple[int, Solid]] | None = None

    def _load(self) -> list[tuple[int, Solid]]:
        """Every object's surface on the grid, the one enclosing the most volume first."""
        if self._solids is None:
            b = self._blend
            slices, rows, columns = self.shape
            pixel = self._sides[0] / columns                        # the image is shown x_side wide
            between = self._sides[2] / (slices - 1) if slices > 1 else 1.0
            meshes: dict[int, tuple[np.ndarray, np.ndarray] | None] = {}
            solids = []
            for number, (name, ob) in enumerate(self._chosen, start=1):
                address = b.get(ob, "Object", "data")
                if address not in meshes:
                    meshes[address] = _mesh(b, address, name)
                if meshes[address] is None:
                    continue
                points, triangles = meshes[address]
                m = np.array(b.get(ob, "Object", "obmat"), dtype=np.float64).reshape(4, 4)
                world = points.astype(np.float64) @ m[:3, :3] + m[3, :3]    # Blender keeps matrices by column
                grid = np.empty_like(world)
                grid[:, 0] = world[:, 0] / pixel
                grid[:, 1] = rows + (world[:, 1] - self._sides[1]) / pixel
                grid[:, 2] = world[:, 2] / between
                solids.append((number, Solid(grid.astype(np.float32), triangles)))
            solids.sort(key=lambda pair: -pair[1].volume)
            self._solids = solids
        return self._solids

    def read(self, region: dict[str, Index]) -> np.ndarray:
        spans, drop = [], []
        for axis, size in zip(self.axes, self.shape):
            index = region.get(axis, slice(None))
            if isinstance(index, slice):
                spans.append(range(*index.indices(size)))
            else:
                if not -size <= index < size:
                    raise IndexError(f"{NAME}: {axis} = {index} is outside 0..{size - 1}")
                spans.append(range(index % size, index % size + 1))
                drop.append(self.axes.index(axis))
        zs, ys, xs = spans
        out = np.zeros((len(zs), len(ys), len(xs)), dtype=self.dtype)
        if out.size:
            y0, y1, x0, x1 = min(ys), max(ys) + 1, min(xs), max(xs) + 1
            rows, columns = np.array(ys) - y0, np.array(xs) - x0
            for number, solid in self._load():
                if (solid.most[0] <= x0 or solid.least[0] >= x1 or solid.most[1] <= y0 or solid.least[1] >= y1
                        or solid.most[2] <= min(zs) or solid.least[2] > max(zs)):
                    continue
                for at, k in enumerate(zs):
                    segments = solid.outline(k)
                    if len(segments):
                        inside = fill(segments, y0, y1, x0, x1)[np.ix_(rows, columns)]
                        out[at][inside] = number
        return np.squeeze(out, axis=tuple(drop)) if drop else out


def _mesh(b: Blend, address: int, name: str) -> tuple[np.ndarray, np.ndarray] | None:
    """A mesh's corners (x, y, z) and its faces as triangles (a face of n corners as a fan of n - 2)."""
    me = b.block(address, "Mesh")
    if me is None:
        return None
    corners, faces, loops = (b.get(me, "Mesh", key) for key in ("totvert", "totpoly", "totloop"))
    if not corners or not faces:
        if b.get(me, "Mesh", "totface"):
            raise ValueError(f"{NAME}: {b.name}: the mesh of object {name} keeps its faces the old way (MFace, "
                             f"before Blender 2.63), which this snippet does not read")
        return None
    points = b.records(b.get(me, "Mesh", "mvert"), "MVert", corners, "co", "f4", 3)
    corner_of = b.records(b.get(me, "Mesh", "mloop"), "MLoop", loops, "v", "i4", 1)[:, 0]
    start = b.records(b.get(me, "Mesh", "mpoly"), "MPoly", faces, "loopstart", "i4", 1)[:, 0]
    sides = b.records(b.get(me, "Mesh", "mpoly"), "MPoly", faces, "totloop", "i4", 1)[:, 0]
    if (start < 0).any() or (start + sides > loops).any() or corner_of.min() < 0 or corner_of.max() >= corners:
        raise ValueError(f"{NAME}: {b.name}: the mesh of object {name} names corners or loops it does not have")
    triangles = []
    for n in np.unique(sides[sides >= 3]):
        ring = corner_of[start[sides == n][:, None] + np.arange(n)]
        for i in range(1, n - 1):
            triangles.append(ring[:, [0, i, i + 1]])
    if not triangles:
        return None
    return points, np.concatenate(triangles).astype(np.int32)


def _grid(urls: list[str], io: IO) -> tuple[int, int, int, float | None]:
    """Slices, rows, columns of the stack, and the pixel size in nm its first slice states (ImageJ's unit of
    micrometres with the XResolution tag), else None."""
    try:
        opened: Any = io.open(urls[0])
    except NeedsFetch:              # a deflated zip member: staged whole
        opened = io.fetch(urls[0])
    with tifffile.TiffFile(opened) as tif:
        page = tif.pages[0]
        if len(page.shape) != 2:
            raise ValueError(f"{NAME}: the first slice, {urls[0]}, is not one grey plane: its page is "
                             f"{page.shape} ({page.axes})")
        rows, columns = (int(n) for n in page.shape)
        pixel = None
        unit = str((tif.imagej_metadata or {}).get("unit", "")).lower()
        tag = page.tags.get("XResolution")
        if unit in ("um", "micron", "microns", "µm", "\\u00b5m") and tag is not None and tag.value[0] > 0:
            pixel = MICRON_NM * tag.value[1] / tag.value[0]
    return len(urls), rows, columns, pixel


def _name(url: str) -> str:
    return PurePosixPath(url.split("::")[-1].split("?")[0]).name


def _layers(b: Blend) -> tuple[dict[int, list[tuple[str, bytes]]], dict[int, list[str]]]:
    """The mesh objects of each layer (name, Object block) by name, and the names of each layer's empties."""
    if "lay" not in b.layout("Object"):
        raise ValueError(f"{NAME}: {b.name} is of Blender {b.version}, whose objects are in collections and have "
                         f"no layer; this snippet reads the 20 layers of Blender up to 2.79")
    meshes: dict[int, list[tuple[str, bytes]]] = {}
    empties: dict[int, list[str]] = {}
    for address in b.coded.get("OB", []):
        ob = b.block(address, "Object")
        if ob is None:
            continue
        kind, name, bits = b.get(ob, "Object", "type"), b.get(ob, "Object", "id.name")[2:], b.get(ob, "Object", "lay")
        for layer in range(1, LAYERS + 1):
            if bits >> (layer - 1) & 1:
                if kind == OB_MESH:
                    meshes.setdefault(layer, []).append((name, ob))
                elif kind == OB_EMPTY:
                    empties.setdefault(layer, []).append(name)
    for found in meshes.values():
        found.sort(key=lambda pair: pair[0])
    return meshes, empties


def _offer(meshes: dict[int, list[tuple[str, bytes]]], empties: dict[int, list[str]]) -> str:
    lines = []
    for layer in sorted(set(meshes) | set(empties)):
        names = [name for name, _ in meshes.get(layer, [])]
        shown = ", ".join(names[:SHOWN]) + (", ..." if len(names) > SHOWN else "")
        groups = f"; empties: {', '.join(sorted(empties[layer])[:SHOWN])}" if layer in empties else ""
        lines.append(f"layer {layer}: {len(names)} mesh objects ({shown}){groups}")
    return "; ".join(lines) or "no layer holds an object"


def open_array(src: Source, io: IO) -> Array:
    files: list[str] = []
    for url in src.urls:
        for one in io.expand(url):
            if one not in files:
                files.append(one)
    blends = [u for u in files if _name(u).lower().endswith(".blend")]
    slices = [u for u in files if _name(u).lower().endswith((".tif", ".tiff"))]
    if len(blends) != 1 or not slices or len(blends) + len(slices) != len(files):
        raise ValueError(f"{NAME}: urls must be one .blend file and the .tif slices of its image stack (plain "
                         f"urls, zip members or a glob); got {len(blends)} .blend, {len(slices)} .tif and "
                         f"{len(files) - len(blends) - len(slices)} other: "
                         f"{', '.join(_name(u) for u in files[:SHOWN])}")
    blend = Blend(io.fetch(blends[0]), _name(blends[0]))
    meshes, empties = _layers(blend)
    layer = src.params.get("layer")
    if isinstance(layer, bool) or not isinstance(layer, int) or not meshes.get(layer):
        raise ValueError(f"{NAME}: param layer = {layer!r} must be the number (1 to {LAYERS}; the first row of "
                         f"Blender's layer grid is 1 to 10, the second 11 to 20) of a layer that holds mesh "
                         f"objects. {blend.name} has: {_offer(meshes, empties)}")
    scene: dict[str, Any] = {}
    for address in blend.coded.get("SC", []):
        found = blend.properties(blend.block(address) or b"")
        if all(isinstance(found.get(side), (int, float)) and found[side] > 0 for side in SIDES):
            scene = found
            break
    if not scene:
        raise ValueError(f"{NAME}: no scene of {blend.name} has NeuroMorph's image stack properties "
                         f"{', '.join(SIDES)} (the stack's size in mesh units), so the file does not say where "
                         f"its meshes lie on an image stack")
    count, rows, columns, pixel = _grid(slices, io)
    images = scene.get("number_of_images")
    if isinstance(images, int) and images > 1 and images != count:
        raise ValueError(f"{NAME}: the scene of {blend.name} places {images} images along z_side "
                         f"(number_of_images) and the urls name {count} slices: this is not the stack the "
                         f"meshes were drawn on, or not all of it")
    sides = (float(scene["x_side"]), float(scene["y_side"]), float(scene["z_side"]))
    voxel = {"z": sides[2] / (count - 1) * MICRON_NM if count > 1 else sides[2] * MICRON_NM,
             "y": pixel or sides[0] / columns * MICRON_NM, "x": pixel or sides[0] / columns * MICRON_NM}
    return LayerLabel(blend, meshes[layer], (count, rows, columns), sides, voxel, layer)
