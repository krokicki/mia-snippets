"""A CATMAID project deposited as files, with no CATMAID server: the image stack as one zip of tiles per section
and the tracings as a database export.

The tile folder holds a file-based image stack (CATMAID's tile source type 1) packed a section to a zip:
`<folder><section>.zip` with members `<section>/<row>_<col>_<zoom>.<ext>`, one grey 8-bit JPEG tile each, beside
a `metadata.json` that the tile export wrote (`volume_width_px`, `volume_height_px`, `extension`). There is no
stack info document, so the grid comes from the folder itself: x and y from `metadata.json`, z from the zips the
folder's index lists (the highest section number + 1). The size of a tile is read from the first tile decoded.

Without `marks` the array is the raw volume, `zyx` uint8: the zoom-0 tiles placed at (row * tile height,
col * tile width) and cut to the volume. A section number that has no zip (a lost section) is a plane of 0, and
so is a tile that its zip does not list; neither costs a request. `read` lists the zips of the sections it
touches (a zip's directory, by range) and fetches only the member tiles its region overlaps.

With `marks` the array is a label on that grid, drawn from the second url, a CATMAID export in Django's fixture
format (`manage.py catmaid_export_data`: one JSON list of `{model, pk, fields}` records). `nodes` marks the pixel
of every `catmaid.treenode` with its skeleton's id (uint32); `synapses` marks with 1 (uint8) the pixel of every
`catmaid.connector` that a `catmaid.treenodeconnector` links as presynaptic_to or postsynaptic_to. Locations are
project coordinates in nm; `voxel_size_nm` (which no file here states) turns them into pixels, with no
translation, and a point outside the volume raises, unless it is a treenode of a skeleton that `drop_skeletons`
names, which is left out whole.

`open_array` reads the folder's index and `metadata.json`, and neither a zip nor the export.
"""
import json
import operator
import re
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MARKS = ("nodes", "synapses")
SYNAPTIC = ("presynaptic_to", "postsynaptic_to")     # the link relations of CATMAID's synaptic connector
JPEG = b"\xff\xd8\xff"
KEPT_TILES = 32          # decoded tiles kept between reads (32 MiB of 1024 x 1024 tiles)
KEPT_SECTIONS = 16       # zip directories (the tiles they list) kept between reads


def _json(io: IO, url: str, what: str) -> object:
    data = io.fetch(url).read_bytes()
    try:
        return json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not JSON, so not {what} ({e}); it starts {data[:60]!r}") from None


def _index(sel: object, n: int, axis: str) -> tuple[np.ndarray, bool]:
    """The indices along one axis that `sel` (an int, a slice or nothing) asks for, and whether the axis is dropped."""
    if sel is None:
        return np.arange(n), False
    if isinstance(sel, slice):
        return np.arange(n)[sel], False
    i = operator.index(sel)
    if not -n <= i < n:
        raise IndexError(f"{axis} {i} is outside the array's {n}")
    return np.array([i % n]), True


def _run(idx: np.ndarray) -> bool:
    """Whether the indices are one ascending run without gaps, which is read in place."""
    return idx.size > 0 and int(idx[-1]) - int(idx[0]) + 1 == idx.size and (idx.size == 1 or int(idx[1]) > int(idx[0]))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class _Grid:
    """What the tile folder says about the stack: its size in pixels, its sections' zips and the tiles' extension."""

    def __init__(self, io: IO, folder: str, voxel: object) -> None:
        self.folder = folder
        names = io.list(folder)
        self.zips = {int(m[1]): n for n in names if (m := re.fullmatch(r"(\d+)\.zip", n))}
        if "metadata.json" not in names or not self.zips:
            raise ValueError(f"{folder}: not a folder of CATMAID tile zips, which holds metadata.json and one zip "
                             f"per section (0.zip, 1.zip, ...); its index lists {len(names)} names: {names[:20]}")
        url = folder + "metadata.json"
        meta = _json(io, url, "the tile export's metadata.json")
        if not isinstance(meta, dict):
            raise ValueError(f"{url}: not a JSON object with volume_width_px, volume_height_px and extension")
        width, height, ext = (meta.get(k) for k in ("volume_width_px", "volume_height_px", "extension"))
        if not (_whole(width) and _whole(height) and width > 0 and height > 0 and isinstance(ext, str)
                and re.fullmatch(r"\.?\w+", ext)):
            raise ValueError(f"{url}: no usable volume_width_px, volume_height_px (whole numbers > 0) and extension "
                             f"(as '.jpg'); it states {meta}")
        self.shape = (max(self.zips) + 1, height, width)     # z is the section's number: one without a zip is a plane
        self.ext = ext.lstrip(".")
        stated = {k: meta.get(k) for k in ("units", "resolution_x", "resolution_y", "resolution_z")}
        if voxel is None:
            self.voxel = None
        elif (isinstance(voxel, (list, tuple)) and len(voxel) == 3
              and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float("inf") for v in voxel)):
            self.voxel = dict(zip("zyx", (float(v) for v in voxel)))
        else:
            raise ValueError(f"params.voxel_size_nm {voxel!r}: three positive numbers [z, y, x] in nm, in the "
                             f"array's axis order. {url} states {stated}, so the size of a voxel comes from "
                             "outside the tile folder (the deposit's description, the record)")
        self.stated = stated


class _Volume:
    """A stack-shaped array; subclasses fill a (y, x) box of one section, which arrives as zeros."""
    axes = "zyx"
    access = "chunk"
    dtype: np.dtype

    def __init__(self, grid: _Grid) -> None:
        self.grid = grid
        self.shape = grid.shape
        self.voxel_size_nm = None if grid.voxel is None else dict(grid.voxel)

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise KeyError(f"region names {sorted(unknown)}; the array's axes are {self.axes}")
        (zi, zd), (yi, yd), (xi, xd) = (_index(region.get(k), n, k) for k, n in zip(self.axes, self.shape))
        out = np.zeros((zi.size, yi.size, xi.size), self.dtype)
        if out.size:
            y0, x0 = int(yi.min()), int(xi.min())
            whole = _run(yi) and _run(xi)
            for k, z in enumerate(zi.tolist()):
                if whole:
                    self._fill(out[k], z, y0, x0)
                else:   # a stepped or reversed region: its bounding box, then the pixels asked for
                    box = np.zeros((int(yi.max()) - y0 + 1, int(xi.max()) - x0 + 1), self.dtype)
                    self._fill(box, z, y0, x0)
                    out[k] = box[np.ix_(yi - y0, xi - x0)]
        return out[0 if zd else slice(None), 0 if yd else slice(None), 0 if xd else slice(None)]


class _Tiles(_Volume):
    """The zoom-0 tiles of the section zips as the stack's volume; a section without a zip and a tile its zip
    does not list are 0."""
    dtype = np.dtype("uint8")

    def __init__(self, grid: _Grid, io: IO) -> None:
        super().__init__(grid)
        self.io = io
        self.size: tuple[int, int] | None = None        # (height, width) of a tile, from the first one decoded
        self.listed: dict[int, dict[tuple[int, int], str]] = {}
        self.kept: dict[tuple[int, int, int], np.ndarray] = {}

    def _section(self, z: int) -> dict[tuple[int, int], str]:
        """The member of each zoom-0 tile (row, col) that the section's zip holds, from the zip's directory."""
        if z not in self.listed:
            tiles: dict[tuple[int, int], str] = {}
            if z in self.grid.zips:      # no zip: a section the deposit does not have, which holds no image
                url = self.grid.folder + self.grid.zips[z]
                members = self.io.list(url)
                name = re.compile(rf"{z}/(\d+)_(\d+)_0\.{re.escape(self.grid.ext)}")
                tiles = {(int(m[1]), int(m[2])): n for n in members if (m := name.fullmatch(n))}
                if not tiles:
                    raise ValueError(f"{url}: no zoom-0 tile among its {len(members)} members, which this snippet "
                                     f"reads as {z}/<row>_<col>_0.{self.grid.ext}; it holds {members[:20]}")
            if len(self.listed) >= KEPT_SECTIONS:
                self.listed.pop(next(iter(self.listed)), None)
            self.listed[z] = tiles
        return self.listed[z]

    def _tile(self, z: int, row: int, col: int) -> np.ndarray:
        key = (z, row, col)
        if key not in self.kept:
            url = f"{self.grid.folder}{self.grid.zips[z]}::{self._section(z)[row, col]}"
            data = self.io.fetch(url).read_bytes()      # the member alone, by range; io inflates it and checks its CRC
            if data[:3] != JPEG:
                raise ValueError(f"{url}: {len(data)} bytes that are not a JPEG (it starts {data[:8]!r}); a tile "
                                 "the section's zip lists has to hold an image")
            tile = imagecodecs.jpeg_decode(data)
            if tile.ndim != 2 or tile.dtype != self.dtype:
                raise ValueError(f"{url}: a tile of shape {tile.shape} {tile.dtype}; this snippet reads grey 8-bit "
                                 "tiles as zyx uint8")
            if self.size is None:
                self.size = (int(tile.shape[0]), int(tile.shape[1]))
            if tile.shape != self.size:
                raise ValueError(f"{url}: a {tile.shape[0]}x{tile.shape[1]} tile where the first tile read was "
                                 f"{self.size[0]}x{self.size[1]}; this snippet reads a stack whose tiles all have "
                                 "one size (edge tiles padded)")
            if len(self.kept) >= KEPT_TILES:
                self.kept.pop(next(iter(self.kept)), None)
            self.kept[key] = tile
        return self.kept[key]

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        tiles = self._section(z)
        if not tiles:
            return      # a section without a zip: `out` is 0
        if self.size is None:
            self._tile(z, *min(tiles))      # any tile says the size; this one is the nearest to the origin
        th, tw = self.size
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        for row in range(y0 // th, (y1 - 1) // th + 1):
            for col in range(x0 // tw, (x1 - 1) // tw + 1):
                if (row, col) not in tiles:
                    continue      # no member: a tile the export did not write, and `out` is 0 there
                ty, tx = row * th, col * tw
                a, b = max(y0, ty), min(y1, ty + th)     # the part of the box this tile holds
                c, d = max(x0, tx), min(x1, tx + tw)
                out[a - y0:b - y0, c - x0:d - x0] = self._tile(z, row, col)[a - ty:b - ty, c - tx:d - tx]


def _neurons(records: list) -> dict[object, str]:
    """The name of the neuron each skeleton is a model of, for an error to say which tracing it means."""
    try:
        model_of = {r["pk"] for r in records
                    if r.get("model") == "catmaid.relation" and r["fields"].get("relation_name") == "model_of"}
        names = {r["pk"]: r["fields"].get("name") for r in records if r.get("model") == "catmaid.classinstance"}
        return {f["class_instance_a"]: str(names[f["class_instance_b"]])[:60] for r in records
                if r.get("model") == "catmaid.classinstanceclassinstance" and (f := r["fields"])["relation"] in model_of
                and f["class_instance_b"] in names}
    except (KeyError, TypeError):
        return {}


class _Marks(_Volume):
    """The treenodes or the synaptic connectors of the export as points on the stack's grid."""

    def __init__(self, grid: _Grid, io: IO, url: str, marks: str, drop: list[int]) -> None:
        super().__init__(grid)
        self.io, self.url, self.marks, self.drop = io, url, marks, sorted(set(drop))
        self.dtype = np.dtype("uint32" if marks == "nodes" else "uint8")
        self.points: np.ndarray | None = None      # rows (z, y, x, value), sorted by z; loaded at the first read

    def _chosen(self, records: list) -> list[tuple[int, dict, int]]:
        """(pk, fields, value) of the records that are marked."""
        models = Counter(r.get("model") for r in records)
        offers = ", ".join(f"{n} {m}" for m, n in sorted(models.items(), key=lambda kv: str(kv[0])))
        if self.marks == "nodes":
            chosen = [(r["pk"], r["fields"], r["fields"]["skeleton"]) for r in records
                      if r.get("model") == "catmaid.treenode"]
            if not chosen:
                raise ValueError(f"{self.url}: no catmaid.treenode record to mark; the export holds {offers}")
            if not all(_whole(v) and 0 < v < 2 ** 32 for _, _, v in chosen):
                raise ValueError(f"{self.url}: a catmaid.treenode whose skeleton is not an id from 1 to 2^32 - 1")
            return chosen
        relations = {r["pk"]: r["fields"]["relation_name"] for r in records if r.get("model") == "catmaid.relation"}
        linked: dict[object, set] = {}
        for r in records:
            if r.get("model") == "catmaid.treenodeconnector":
                name = relations.get(r["fields"]["relation"], r["fields"]["relation"])
                linked.setdefault(name, set()).add(r["fields"]["connector"])
        synaptic = set().union(*(linked.get(name, set()) for name in SYNAPTIC))
        connectors = {r["pk"]: r["fields"] for r in records if r.get("model") == "catmaid.connector"}
        if not synaptic:
            links = ", ".join(f"{len(v)} by {k}" for k, v in sorted(linked.items(), key=lambda kv: str(kv[0])))
            raise ValueError(f"{self.url}: no connector that a catmaid.treenodeconnector links as "
                             f"{' or '.join(SYNAPTIC)}, so no synapse to mark; connectors linked: {links or 'none'}; "
                             f"the export holds {offers}")
        if not synaptic <= connectors.keys():
            raise ValueError(f"{self.url}: {len(synaptic - connectors.keys())} synaptic links name a connector "
                             f"that has no catmaid.connector record (e.g. {sorted(synaptic - connectors.keys())[:5]})")
        return [(pk, connectors[pk], 1) for pk in sorted(synaptic)]

    def _kept(self, records: list, nm: np.ndarray, values: np.ndarray, outside: np.ndarray) -> np.ndarray:
        """Which treenodes are marked: all but those of the skeletons `drop_skeletons` names, which have to be
        exactly the skeletons with a node outside the stack."""
        found = sorted(set(values[outside].tolist()))
        if found != self.drop:
            names, voxel = _neurons(records), self.grid.voxel
            said = []
            if found:
                each = []
                for s in found[:10]:
                    of, out = values == s, (values == s) & outside
                    each.append(f"skeleton {s}{f' (neuron {names[s]!r})' if s in names else ''}: {int(out.sum())} "
                                f"of its {int(of.sum())} treenodes, at z, y, x = {nm[out].min(axis=0).tolist()} to "
                                f"{nm[out].max(axis=0).tolist()} nm")
                said.append(f"{int(outside.sum())} of {len(values)} treenodes, of {len(found)} skeletons, lie "
                            f"outside the stack {list(self.grid.shape)} (z, y, x) at params.voxel_size_nm {voxel} "
                            f"with no translation: {'; '.join(each)}{'; ...' if len(found) > 10 else ''}")
            stray = sorted(set(self.drop) - set(found))
            if stray:
                said.append(f"params.drop_skeletons names {stray}, which {'has' if len(stray) == 1 else 'have'} no "
                            "treenode outside the stack: only a skeleton with a treenode outside it can be dropped")
            raise ValueError(f"{self.url}: {'. '.join(said)}. A tracing drawn off the image is left out, whole, by "
                             f"params.drop_skeletons: {found}; when many skeletons lie outside, the voxel size or "
                             "the grid is wrong for these tracings. All treenodes span z, y, x = "
                             f"{nm.min(axis=0).tolist()} to {nm.max(axis=0).tolist()} nm")
        return ~np.isin(values, self.drop)

    def _load(self) -> np.ndarray:
        records = _json(self.io, self.url, "a CATMAID export")
        if not (isinstance(records, list) and records
                and all(isinstance(r, dict) and isinstance(r.get("fields"), dict) for r in records)):
            raise ValueError(f"{self.url}: not a CATMAID export in Django's fixture format (one JSON list of "
                             "{model, pk, fields} records, as manage.py catmaid_export_data writes it)")
        what = "treenode" if self.marks == "nodes" else "connector"
        try:
            chosen = self._chosen(records)
            try:
                nm = np.array([[float(f[k]) for k in ("location_z", "location_y", "location_x")]
                               for _, f, _ in chosen])
            except ValueError as e:
                raise TypeError(e) from None
        except (KeyError, TypeError) as e:
            raise ValueError(f"{self.url}: a record without the fields a CATMAID export gives it (pk; a treenode's "
                             "skeleton, a link's relation and connector, a relation's relation_name; location_x, "
                             f"location_y, location_z as numbers): {type(e).__name__}: {e}") from None
        # the section nearest in z; in y and x the pixel the point falls in (pixel i spans [i, i + 1) stack units)
        voxel, shape = self.grid.voxel, self.grid.shape
        at = np.floor(nm / [voxel[k] for k in "zyx"] + [0.5, 0.0, 0.0]).astype(np.int64)
        values = np.array([v for _, _, v in chosen], np.int64)
        outside = ((at < 0) | (at >= shape)).any(axis=1)
        if self.marks == "nodes":
            kept = self._kept(records, nm, values, outside)
            at, values = at[kept], values[kept]
        elif outside.any():
            i = int(np.flatnonzero(outside)[0])
            raise ValueError(f"{self.url}: {int(outside.sum())} of {len(chosen)} {what}s lie outside the stack "
                             f"{list(shape)} (z, y, x), e.g. {what} {chosen[i][0]} at z, y, x = {nm[i].tolist()} nm, "
                             f"which is voxel {at[i].tolist()} at params.voxel_size_nm {voxel}: the tracings are "
                             "not on this grid with that voxel size and no translation. All of them span z, y, x = "
                             f"{nm.min(axis=0).tolist()} to {nm.max(axis=0).tolist()} nm")
        points = np.column_stack([at, values])
        points = points[np.lexsort(points.T[::-1])]                  # by z, y, x, then value
        first = np.ones(len(points), bool)
        first[1:] = (points[1:, :3] != points[:-1, :3]).any(axis=1)  # one mark a pixel: the lowest id
        return points[first]

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        if self.points is None:
            self.points = self._load()
        p = self.points
        p = p[np.searchsorted(p[:, 0], z, "left"):np.searchsorted(p[:, 0], z, "right")]
        h, w = out.shape
        p = p[(p[:, 1] >= y0) & (p[:, 1] < y0 + h) & (p[:, 2] >= x0) & (p[:, 2] < x0 + w)]
        out[p[:, 1] - y0, p[:, 2] - x0] = p[:, 3]


def open_array(src: Source, io: IO) -> Array:
    marks, voxel, drop = (src.params.get(k) for k in ("marks", "voxel_size_nm", "drop_skeletons"))
    if marks is not None and marks not in MARKS:
        raise ValueError(f"params.marks {marks!r}: one of {list(MARKS)} for a label of the export's tracings, or "
                         "leave it out for the tile volume")
    if drop is not None and (marks != "nodes" or not isinstance(drop, list) or not drop
                             or not all(_whole(s) for s in drop)):
        raise ValueError(f"params.drop_skeletons {drop!r} with params.marks {marks!r}: a list of skeleton ids "
                         "(whole numbers), with marks nodes only: the skeletons that have a treenode outside the "
                         "stack, which are left out of the label. Without it the first read of marks nodes names "
                         "every such skeleton, if there is one")
    folders = [u for u in src.urls if u.endswith("/")]
    plain = [u for u in src.urls if not u.endswith("/")]
    if len(folders) != 1 or len(plain) != (0 if marks is None else 1):
        wanted = "one, the folder of the section zips (with its trailing /)" if marks is None else \
            "two, the CATMAID export (.json, no trailing /) and the folder of the section zips, whose grid the " \
            "label is on (with its trailing /)"
        raise ValueError(f"urls {list(src.urls)}: {'without' if marks is None else 'with'} params.marks {wanted}")
    grid = _Grid(io, folders[0], voxel)
    if marks is None:
        return _Tiles(grid, io)
    if grid.voxel is None:
        raise ValueError("params.voxel_size_nm is needed with params.marks: [z, y, x] in nm, which turns the "
                         f"export's project coordinates (nm) into pixels. {folders[0]}metadata.json states "
                         f"{grid.stated}, so it comes from outside the tile folder (the deposit's description, "
                         "the record)")
    return _Marks(grid, io, plain[0], marks, drop or [])
