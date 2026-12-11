"""A label only: PyKNOSSOS tracings (`.nmx`, a zip of NML documents, or a bare `.nml`) drawn as `zyx` instance ids
on the voxel grid of one scale of a Neuroglancer precomputed layer, the image they were traced in.

`urls` are told apart by what they hold, in any order: exactly one precomputed `info` (JSON; read for the grid
only: size, resolution and voxel_offset of one scale, no chunk of the layer) and one or more tracings: an .nmx or
.nml as a plain url, a zip member or a member glob, or a whole zip of .nmx files as one url. An NML document is

    <things><parameters><scale x= y= z=/> ...</parameters>
      <thing id="12.0"><nodes><node id= x= y= z=/> ...</nodes><edges><edge source= target=/> ...</edges></thing>

and a node sits at

    position in nm    = (x, y, z) of the node * the document's <scale>      (PyKNOSSOS writes nm and scale 1)
    column, row, plane = floor(position / the scale's resolution) - its voxel_offset

holding the id of its `<thing>`. With `edges`, every voxel the straight line between the two nodes of an `<edge>`
passes through holds the id too. Every other voxel is 0. `open_array` reads the info and every tracing and refuses
a node outside the grid; `read` paints the region it is asked for, from the nodes and edges that reach it.
"""
import json
import math
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

ZIP_MAGIC = b"PK\x03\x04"
INFO_MAX = 16 << 20         # a precomputed info is a few kB
NMX_MAX = 512 << 20         # one .nmx inside a zip of them: the largest of the tested record is 0.6 MB
NML_MAX = 512 << 20         # one NML document, inflated: the largest of the tested record is 3 MB
ID_MAX = 0xFFFFFFFF         # ids are painted as uint16, or uint32 past 65,535
SHOWN = 20                  # entries listed in an error at most
Index = int | slice


def _read(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter). Every url is needed whole, and many are deflated
    zip members that no range can read, so each is staged with `io.fetch`."""
    with open(io.fetch(url), "rb") as f:
        return f.read(n)


def _number(text: object) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text)     # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _listed(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _grid(data: bytes, url: str, scale: object) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """(size in voxels, resolution in nm, voxel_offset in voxels, key) of one scale of a precomputed info, each
    x, y, z as the info gives them."""
    try:
        info = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        info = None
    scales = info.get("scales") if isinstance(info, dict) else None
    if not isinstance(scales, list) or not scales or not all(isinstance(s, dict) for s in scales):
        raise ValueError(f"{url} starts like JSON but is not the info of a Neuroglancer precomputed layer (an "
                         f"object with a list `scales`); it starts {data[:80]!r}. The grid url is the `info` object "
                         "of the image layer the tracings were made in")
    offered = [f"{i}: key {s.get('key')!r}, resolution {s.get('resolution')} nm, size {s.get('size')} (x, y, z)"
               for i, s in enumerate(scales)]
    if isinstance(scale, bool) or not isinstance(scale, int) or not 0 <= scale < len(scales):
        raise ValueError(f"params.scale {scale!r} names no scale of {url}: give the index of one of "
                         + "; ".join(offered[:SHOWN]) + ". Default 0. Use the scale the raw is read at")
    s = scales[scale]
    values = []
    for key, default in (("size", None), ("resolution", None), ("voxel_offset", [0, 0, 0])):
        got = s.get(key, default)
        numbers = [_number(v) for v in got] if isinstance(got, list) else []
        if len(numbers) != 3 or None in numbers or (key != "voxel_offset" and min(numbers) <= 0) \
                or (key != "resolution" and any(v != int(v) for v in numbers)):
            raise ValueError(f"{url} scale {scale} (key {s.get('key')!r}): {key} {got!r} is not three "
                             f"{'whole ' if key != 'resolution' else ''}numbers"
                             f"{' above 0' if key != 'voxel_offset' else ''} (x, y, z)")
        values.append(np.array(numbers, np.float64))
    return values[0].astype(np.int64), values[1], values[2].astype(np.int64), str(s.get("key"))


def _nml(data: bytes, where: str) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """The things of one NML document: (id, node positions in nm (n, 3) x y z, edges as pairs of node indexes)."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{where}: an NML document with a DOCTYPE or entity declaration is not read")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{where} is not XML ({e}); it starts {data[:60]!r}") from None
    if root.tag != "things":
        raise ValueError(f"{where}: the root element is <{root.tag[:40]}>, an NML document's is <things>")
    scale = root.find("parameters/scale")
    factor = [_number(scale.get(k)) for k in "xyz"] if scale is not None else []
    if len(factor) != 3 or None in factor or min(factor) <= 0:
        raise ValueError(f"{where}: no <parameters><scale x= y= z=/> with three numbers above 0 (found "
                         f"{dict(scale.attrib) if scale is not None else 'no <scale>'}): the scale says how many nm a "
                         "coordinate unit is, and the nodes cannot be placed without it")
    things = []
    for thing in root.iter("thing"):
        number = _number(thing.get("id"))
        if number is None or number != int(number) or not 1 <= number <= ID_MAX:
            raise ValueError(f"{where}: <thing id={thing.get('id')!r}>: the id is the label value and must be a "
                             f"whole number from 1 to {ID_MAX}")
        index: dict[str, int] = {}
        xyz: list[tuple[float, float, float]] = []
        for node in thing.iter("node"):
            name = node.get("id")
            x, y, z = (_number(node.get(k)) for k in "xyz")
            if name is None or x is None or y is None or z is None:
                raise ValueError(f"{where}: thing {int(number)}: <node> {dict(node.attrib)} needs an id and "
                                 "finite x, y, z")
            if name in index:
                raise ValueError(f"{where}: thing {int(number)}: node id {name!r} is used twice")
            index[name] = len(xyz)
            xyz.append((x, y, z))
        pairs: list[tuple[int, int]] = []
        for edge in thing.iter("edge"):
            ends = edge.get("source"), edge.get("target")
            if ends[0] not in index or ends[1] not in index:
                raise ValueError(f"{where}: thing {int(number)}: <edge source={ends[0]!r} target={ends[1]!r}> "
                                 "names a node the thing does not have")
            pairs.append((index[ends[0]], index[ends[1]]))      # type: ignore[index]
        things.append((int(number), np.array(xyz, np.float64).reshape(-1, 3) * np.array(factor),
                       np.array(pairs, np.int64).reshape(-1, 2)))
    return things


def _members(z: zipfile.ZipFile, name: str, members: str) -> list[tuple[str, bytes]]:
    """(name, bytes) of the NML documents of one .nmx that `members` matches."""
    infos = sorted((i for i in z.infolist() if not i.is_dir()), key=lambda i: i.filename)
    chosen = [i for i in infos if fnmatchcase(i.filename, members)]
    if not chosen:
        raise ValueError(f"{name}: params.members {members!r} matches none of its {len(infos)} members: "
                         + _listed([i.filename for i in infos]) + ". `*` crosses `/`; default '*.nml'")
    for i in chosen:
        if i.file_size > NML_MAX:
            raise ValueError(f"{name}::{i.filename}: {i.file_size} bytes inflated, over the {NML_MAX >> 20} MiB an "
                             "NML document is read up to")
    return [(f"{name}::{i.filename}", z.read(i)) for i in chosen]       # read checks the member's CRC


def _documents(io: IO, url: str, head: bytes, nmx: str, members: str) -> list[tuple[str, str, bytes]]:
    """(tracing, document name, bytes) of the NML documents of one tracing url: the url itself, the members of an
    .nmx that `members` matches, or those of every .nmx that `nmx` matches in a zip of .nmx files."""
    if head[:4] != ZIP_MAGIC:
        return [(url, url, _read(io, url, NML_MAX + 1))]
    try:
        with zipfile.ZipFile(io.fetch(url)) as z:       # whole: the documents are deflated, and all are read
            infos = sorted((i for i in z.infolist() if not i.is_dir()), key=lambda i: i.filename)
            if not any(i.filename.lower().endswith(".nmx") for i in infos):
                return [(url, name, data) for name, data in _members(z, url, members)]
            chosen = [i for i in infos if fnmatchcase(i.filename, nmx)]
            if not chosen:
                raise ValueError(f"{url} is a zip of .nmx files and params.nmx {nmx!r} matches none of its "
                                 f"{len(infos)} members: " + _listed([i.filename for i in infos])
                                 + ". `*` crosses `/`; default '*.nmx'")
            found = []
            for i in chosen:
                name = f"{url}::{i.filename}"
                if i.file_size > NMX_MAX:
                    raise ValueError(f"{name}: {i.file_size} bytes, over the {NMX_MAX >> 20} MiB an .nmx is read "
                                     "up to")
                data = z.read(i)
                if data[:4] != ZIP_MAGIC:
                    raise ValueError(f"{name} is not an .nmx (a zip; it starts {data[:16]!r}): params.nmx {nmx!r} "
                                     "must match only the .nmx files of the zip, which holds "
                                     + _listed([i.filename for i in infos]))
                with zipfile.ZipFile(BytesIO(data)) as inner:
                    found += [(name, document, text) for document, text in _members(inner, name, members)]
            return found
    except zipfile.BadZipFile as e:
        raise ValueError(f"{url} starts like a zip but is not one that can be read ({e}): an .nmx is a zip of "
                         "NML documents") from None


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The voxels that the straight segments a[k] -> b[k] pass through (positions in voxel units, voxel i spanning
    [i, i + 1)), as (segment index, voxel (m, 3)). A segment is cut where it crosses a voxel face, and each piece
    lies in the voxel of its midpoint."""
    lo = np.floor(np.minimum(a, b)).astype(np.int64)
    hi = np.floor(np.maximum(a, b)).astype(np.int64)
    every = np.arange(len(a))
    segment, t = [every, every], [np.zeros(len(a)), np.ones(len(a))]
    for k in range(3):
        count = hi[:, k] - lo[:, k]                         # faces crossed along this axis
        e = np.repeat(every, count)
        face = lo[e, k] + 1 + np.arange(e.size) - np.repeat(np.cumsum(count) - count, count)
        segment.append(e)
        t.append((face - a[e, k]) / (b[e, k] - a[e, k]))    # count > 0: the ends differ on this axis
    seg, cut = np.concatenate(segment), np.concatenate(t)
    order = np.lexsort((cut, seg))
    seg, cut = seg[order], cut[order]
    piece = seg[1:] == seg[:-1]
    e = seg[:-1][piece]
    middle = a[e] + ((cut[:-1][piece] + cut[1:][piece]) / 2)[:, None] * (b[e] - a[e])
    return e, np.clip(np.floor(middle).astype(np.int64), lo[e], hi[e])


class _Tracings:
    """zyx instance ids: each thing's id at the voxels of its nodes (and edges); every other voxel 0. The nodes
    are kept sorted by plane and the edges by their lowest plane, so a region is painted from those that can
    reach it."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the tracings are read at open): the harness may search it

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float], ids: np.ndarray, at: np.ndarray,
                 edges: np.ndarray | None) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        voxels = np.floor(at).astype(np.int32)              # x, y, z
        order = np.argsort(voxels[:, 2], kind="stable")
        self._at, self._voxel, self._ids = at[order], voxels[order], ids[order].astype(self.dtype)
        self._ends = np.zeros((0, 2), np.int64)
        self._low = self._high = np.zeros(0, np.int32)
        self._span = 0
        if edges is not None and len(edges):
            new = np.empty(len(order), np.int64)
            new[order] = np.arange(len(order))
            ends = new[edges]
            ends = ends[(self._voxel[ends[:, 0]] != self._voxel[ends[:, 1]]).any(axis=1)]   # within a voxel: the nodes
            planes = self._voxel[:, 2][ends]
            low, high = planes.min(axis=1), planes.max(axis=1)
            by = np.argsort(low, kind="stable")
            self._ends, self._low, self._high = ends[by], low[by], high[by]
            self._span = int((high - low).max(initial=0))   # planes the longest edge passes

    def _marks(self, low: list[int], high: list[int]) -> tuple[np.ndarray, np.ndarray]:
        """(voxels (m, 3) x y z, ids) of every mark inside the box low..high (x, y, z, both ends included)."""
        lo, hi = np.array(low), np.array(high)
        plane = self._voxel[:, 2]
        first, last = np.searchsorted(plane, lo[2], "left"), np.searchsorted(plane, hi[2], "right")
        voxel = self._voxel[first:last]
        inside = ((voxel >= lo) & (voxel <= hi)).all(axis=1)
        marks, ids = [voxel[inside].astype(np.int64)], [self._ids[first:last][inside]]
        if len(self._ends):
            first = np.searchsorted(self._low, lo[2] - self._span, "left")
            last = np.searchsorted(self._low, hi[2], "right")
            ends = self._ends[first:last][self._high[first:last] >= lo[2]]
            a, b = self._voxel[ends[:, 0]], self._voxel[ends[:, 1]]
            ends = ends[(np.minimum(a, b) <= hi).all(axis=1) & (np.maximum(a, b) >= lo).all(axis=1)]
            edge, voxel = _crossed(self._at[ends[:, 0]], self._at[ends[:, 1]])
            inside = ((voxel >= lo) & (voxel <= hi)).all(axis=1)
            marks.append(voxel[inside])
            ids.append(self._ids[ends[:, 0]][edge[inside]])
        return np.concatenate(marks), np.concatenate(ids)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept, low, high = [], [], [], [], []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
            else:
                picked = np.array([range(n)[sel]])      # an int out of range raises IndexError, like numpy
                to[picked] = 0
            sizes.append(picked.size)
            kept.append(isinstance(sel, slice))
            place.append(to)
            low.append(int(picked.min(initial=n)))
            high.append(int(picked.max(initial=-1)))
        out = np.zeros(sizes, self.dtype)
        if out.size:
            voxel, ids = self._marks(low[::-1], high[::-1])
            z, y, x = (to[voxel[:, k]] for to, k in zip(place, (2, 1, 0)))
            hit = (z >= 0) & (y >= 0) & (x >= 0)        # a stepped slice leaves voxels of the box out
            z, y, x, ids = z[hit], y[hit], x[hit], ids[hit]
            flat = (z * sizes[1] + y) * sizes[2] + x
            order = np.lexsort((ids, flat))
            flat, ids = flat[order], ids[order]
            first = np.ones(flat.size, bool)
            first[1:] = flat[1:] != flat[:-1]           # where two ids meet in a voxel, the lower keeps it
            out.reshape(-1)[flat[first]] = ids[first]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def open_array(src: Source, io: IO) -> Array:
    draw = src.params.get("edges", False)
    if not isinstance(draw, bool):
        raise ValueError(f"params.edges must be true or false, got {draw!r}: false (default) marks the voxels of "
                         "the nodes, true also those of the straight lines of the <edge> elements")
    members = src.params.get("members", "*.nml")
    if not isinstance(members, str) or not members:
        raise ValueError(f"params.members must be a glob over the member names of an .nmx (fnmatch syntax, `*` "
                         f"crosses `/`), got {members!r}; default '*.nml', every NML document of the .nmx")
    nmx = src.params.get("nmx", "*.nmx")
    if not isinstance(nmx, str) or not nmx:
        raise ValueError(f"params.nmx must be a glob over the member names of a zip of .nmx files (fnmatch syntax, "
                         f"`*` crosses `/`), got {nmx!r}; default '*.nmx', every .nmx of the zip")
    urls = [u for url in src.urls for u in io.expand(url)]
    grids, tracings, seen = [], [], []
    for url in urls:
        head = _read(io, url, 64)
        start = head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1]
        if head[:4] == ZIP_MAGIC or start == b"<":
            tracings.append((url, head))
            seen.append(f"{url}: " + ("XML, read as NML" if start == b"<" else "a zip, read as .nmx or a zip of .nmx"))
        elif start == b"{":
            grids.append(url)
            seen.append(f"{url}: JSON, read as a precomputed info")
        else:
            raise ValueError(f"{url} is neither a zip (.nmx), nor XML (.nml), nor JSON (a precomputed info): it "
                             f"starts {head[:16]!r}. The urls are one precomputed info and the tracings")
    if len(grids) != 1 or not tracings:
        raise ValueError(f"the urls must be exactly one Neuroglancer precomputed info (found {len(grids)}), the "
                         f"grid the label is drawn on, and at least one tracing, .nmx or .nml (found "
                         f"{len(tracings)}), in any order; got " + _listed(seen))
    size, resolution, offset, key = _grid(_read(io, grids[0], INFO_MAX), grids[0], src.params.get("scale", 0))
    ids, positions, edges, owner = [], [], [], {}
    count = 0
    for url, head in tracings:
        for tracing, name, data in _documents(io, url, head, nmx, members):
            if len(data) > NML_MAX:
                raise ValueError(f"{name}: over the {NML_MAX >> 20} MiB an NML document is read up to")
            for number, nm, pairs in _nml(data, name):
                if owner.setdefault(number, tracing) != tracing:
                    raise ValueError(f"thing id {number} is in {owner[number]} and in {name}: an id is one "
                                     "instance of the label, and two tracings that hold the same id would be "
                                     "drawn as one. Leave one of them out")
                at = nm / resolution - offset           # in voxels of the grid: voxel i spans [i, i + 1)
                outside = np.flatnonzero(((at < 0) | (at >= size)).any(axis=1))
                if outside.size:
                    k = int(outside[0])
                    raise ValueError(
                        f"{name}: {outside.size} of the {len(nm)} nodes of thing {number} lie outside the "
                        f"{size[0]} x {size[1]} x {size[2]} voxels (x, y, z) of scale {key!r} of {grids[0]} "
                        f"(resolution {resolution[0]:g} x {resolution[1]:g} x {resolution[2]:g} nm, voxel_offset "
                        f"{offset[0]}, {offset[1]}, {offset[2]}), the first at ({nm[k][0]:g}, {nm[k][1]:g}, "
                        f"{nm[k][2]:g}) nm (node coordinates * the document's <scale>), voxel ({at[k][0]:.1f}, "
                        f"{at[k][1]:.1f}, {at[k][2]:.1f}). The thing's nodes span x {nm[:, 0].min():g} to "
                        f"{nm[:, 0].max():g}, y {nm[:, 1].min():g} to {nm[:, 1].max():g}, z {nm[:, 2].min():g} to "
                        f"{nm[:, 2].max():g} nm. The tracing is not of this volume, or its coordinates are not "
                        "nm in the frame of this layer")
                ids.append(np.full(len(nm), number, np.int64))
                positions.append(at)
                edges.append(pairs + count)
                count += len(nm)
    if not count:
        raise ValueError(f"the {len(tracings)} tracing url(s) hold no <node>: " + _listed(seen))
    voxel_size = {"z": float(resolution[2]), "y": float(resolution[1]), "x": float(resolution[0])}
    return _Tracings((int(size[2]), int(size[1]), int(size[0])), voxel_size, np.concatenate(ids),
                     np.concatenate(positions), np.concatenate(edges) if draw else None)
