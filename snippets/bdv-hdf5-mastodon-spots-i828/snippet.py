"""One timepoint of a BigDataViewer HDF5 image, and the spots of a Mastodon project at one timepoint on its grid.

Written for Zenodo 4630933 (ELEPHANT's supplementary data), three sequences of four files each:

    <stem>.h5         BigDataViewer HDF5: t<5 digits>/s<2 digits>/<level>/cells, zyx, uint16 values stored as int16
    <stem>.xml        BigDataViewer SpimData XML: per setup the size (x y z) and the voxel size, per timepoint and
                      setup the affine that maps voxel indices to the space the spots are in
    <stem>.mastodon   Mastodon project, a zip: model.raw (the spots, 3-D ellipsoids, and the links between them),
                      tags.raw (the tag sets and which spot carries which tag), project.xml

What the urls are decides what is read (their first bytes say which file is which, not their names):

    raw     the .h5, and optionally its .xml (the voxel size)       -> the cells of timepoint t, zyx
    label   the .mastodon and its .xml (the grid and the affine)    -> the spots of timepoint t painted on the
                                                                       zyx grid of the XML's setup, as ids

See README.md.
"""
import re
import struct
import xml.etree.ElementTree as ElementTree
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "bdv-hdf5-mastodon-spots-i828"
HDF5_MAGIC, ZIP_MAGIC = b"\x89HDF\r\n\x1a\n", b"PK\x03\x04"
JAVA_STREAM = b"\xac\xed\x00\x05"            # java.io.ObjectOutputStream: magic and version
BLOCK, BLOCK_LONG = 0x77, 0x7A               # TC_BLOCKDATA (1-byte length), TC_BLOCKDATALONG (4-byte length)
# A spot as Mastodon's ModelSerializer writes it: the pool's bytes from `position` on, in the byte order of the
# machine that wrote them (x86: little-endian), unlike the stream's own counts, which are big-endian.
SPOT = np.dtype([("pos", "<f8", 3), ("t", "<i4"), ("cov", "<f8", 6), ("bsr2", "<f8")])     # 84 bytes; pos is x y z
LINK_BYTES = 16                              # source, target, source-out index, target-in index (4 ints)
XML_LIMIT, MODEL_LIMIT = 16 * 2 ** 20, 512 * 2 ** 20
NM = {"nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
      "micrometers": 1e3, "micrometre": 1e3, "micrometres": 1e3, "mm": 1e6}
MARKS = ("point", "ellipsoid")
SHOWN = 12
Sel = int | slice


# ---------------------------------------------------------------------------------------------------- files

def _open(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(file, whether it had to be staged whole): by range where the file allows it."""
    try:
        return io.open(url), False
    except NeedsFetch:
        return open(io.fetch(url), "rb"), True


def _whole(io: IO, url: str, limit: int) -> bytes:
    with _open(io, url)[0] as f:
        size = f.seek(0, 2)
        if size > limit:
            raise ValueError(f"{NAME}: {url} is {size} bytes; this snippet reads at most {limit} of such a file")
        f.seek(0)
        return f.read(size)


def _kind(io: IO, url: str) -> str:
    """What a url is by its first bytes: 'hdf5', 'project' (a zip), 'xml', or 'other: <bytes>'."""
    with _open(io, url)[0] as f:
        head = f.read(8)
    if head == HDF5_MAGIC:
        return "hdf5"
    if head[:4] == ZIP_MAGIC:
        return "project"
    if head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
        return "xml"
    return f"other: starts {head!r}"


def _runs(numbers: list[int]) -> str:
    """Sorted whole numbers as runs: 0..194, 200, 202..249."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:SHOWN]]
    return ", ".join(shown) + (f", ... ({len(runs)} runs, the last ends at {runs[-1][1]})" if len(runs) > SHOWN else "")


def _whole_number(params: dict, key: str, default: int | None = None) -> int | None:
    value = params.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{NAME}: params.{key} must be a whole number from 0, got {value!r}")
    return value


# ------------------------------------------------------------------------------------------- the SpimData XML

class _Sequence:
    """What a BigDataViewer SpimData XML states: setups (size, voxel size), timepoints, registrations."""

    def __init__(self, data: bytes, url: str):
        self.url = url
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise ValueError(f"{NAME}: {url} declares a DOCTYPE or entities; a SpimData XML has none")
        try:
            self._root = ElementTree.fromstring(data)
        except ElementTree.ParseError as e:
            raise ValueError(f"{NAME}: {url} is not well-formed XML: {e}") from None
        desc = self._root.find("SequenceDescription")
        if self._root.tag != "SpimData" or desc is None:
            raise ValueError(f"{NAME}: {url} is an XML document <{self._root.tag}>, not a BigDataViewer <SpimData> "
                             "with a <SequenceDescription>")
        self.setups: dict[int, tuple[tuple[int, int, int], tuple[float, float, float] | None, str]] = {}
        try:
            for vs in desc.iterfind("ViewSetups/ViewSetup"):
                size = tuple(int(v) for v in (vs.findtext("size") or "").split())
                voxel = tuple(float(v) for v in (vs.findtext("voxelSize/size") or "").split())
                unit = NM.get((vs.findtext("voxelSize/unit") or "").strip())
                if len(size) != 3 or min(size) < 1:
                    raise ValueError(f"size {vs.findtext('size')!r}")
                nm = tuple(v * unit for v in voxel) if unit and len(voxel) == 3 and min(voxel) > 0 else None
                self.setups[int(vs.findtext("id") or "")] = (size, nm, (vs.findtext("name") or "").strip()[:60])
            tp = desc.find("Timepoints")
            if tp is None or tp.get("type") != "range":
                raise ValueError(f"<Timepoints type={None if tp is None else tp.get('type')!r}>; this snippet reads "
                                 "type=\"range\" (first, last)")
            self.first, self.last = int(tp.findtext("first") or ""), int(tp.findtext("last") or "")
        except ValueError as e:
            raise ValueError(f"{NAME}: {url}: cannot read the sequence description: {e}") from None
        if not self.setups or self.last < self.first:
            raise ValueError(f"{NAME}: {url} describes no setup or no timepoint")

    def setup(self, setup: int | None) -> int:
        if setup is None and len(self.setups) == 1:
            return next(iter(self.setups))
        if setup not in self.setups:
            offers = "; ".join(f"{k} ({name!r}, x y z {' '.join(map(str, size))})"
                               for k, (size, _, name) in sorted(self.setups.items())[:SHOWN])
            raise ValueError(f"{NAME}: params.setup {setup!r}: {self.url} describes {len(self.setups)} setups: {offers}")
        return setup

    def affine(self, t: int, setup: int) -> np.ndarray:
        """The 3 x 4 matrix that maps voxel indices (x y z) of `setup` at timepoint index `t` to global space: the
        product of the registration's ViewTransforms in the order they are listed (the last is applied first)."""
        tid = self.first + t
        for reg in self._root.iterfind("ViewRegistrations/ViewRegistration"):
            if reg.get("timepoint") != str(tid) or reg.get("setup") != str(setup):
                continue
            model = np.eye(4)
            for vt in reg.iterfind("ViewTransform"):
                try:
                    numbers = [float(v) for v in (vt.findtext("affine") or "").split()]
                except ValueError:
                    numbers = []
                if len(numbers) != 12 or not np.isfinite(numbers).all():
                    raise ValueError(f"{NAME}: {self.url}: a ViewTransform (type {vt.get('type')!r}) of timepoint "
                                     f"{tid}, setup {setup} is not an <affine> of 12 numbers")
                model = model @ np.vstack([np.reshape(numbers, (3, 4)), [0, 0, 0, 1]])
            if abs(np.linalg.det(model[:3, :3])) < 1e-12:
                raise ValueError(f"{NAME}: {self.url}: the affine of timepoint {tid}, setup {setup} cannot be inverted")
            return model[:3]
        raise ValueError(f"{NAME}: {self.url} has no ViewRegistration of timepoint {tid}, setup {setup}")


# ------------------------------------------------------------------------------------------- selections

def _index(sel: Sel, n: int) -> Sel:
    """One axis selection: a non-negative int, or a positive-step slice with stop >= start."""
    if isinstance(sel, slice):
        start, stop, step = sel.indices(n)
        if step < 1:
            raise ValueError(f"{NAME} reads only positive slice steps, got {sel}")
        return slice(start, max(start, stop), step)
    return range(n)[sel]        # IndexError when out of range, like numpy


# ------------------------------------------------------------------------------------------- raw: the cells

class _Cells:
    """One `cells` dataset of a BigDataViewer HDF5 file: a timepoint of a setup at one resolution level, zyx."""

    axes = "zyx"

    def __init__(self, f: h5py.File, cells: h5py.Dataset, voxel_nm: dict[str, float] | None, staged: bool):
        self._f, self._cells = f, cells
        self.shape = tuple(int(n) for n in cells.shape)
        # BigDataViewer writes unsigned 16-bit values into an int16 dataset: the same bits, read back unsigned
        self.dtype = np.dtype(np.uint16) if cells.dtype == np.int16 else np.dtype(cells.dtype).newbyteorder("=")
        self.voxel_size_nm = voxel_nm
        self.access = "file" if staged else "chunk" if cells.chunks else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        sel = tuple(_index(region.get(a, slice(None)), n) for a, n in zip(self.axes, self.shape))
        return np.asarray(self._cells[sel]).astype(self.dtype, copy=False)      # h5py reads the chunks under it


def _numbered(group: h5py.Group, pattern: str) -> list[int]:
    """The numbers of a group's members named like `pattern` (link names only: no member is opened)."""
    return sorted(int(m[1]) for m in (re.fullmatch(pattern, k) for k in group.keys()) if m)


def _open_cells(io: IO, url: str, seq: _Sequence | None, params: dict) -> Array:
    for key in ("mark", "tags"):
        if key in params:
            raise ValueError(f"{NAME}: params.{key} is for a label (a .mastodon project and its .xml); "
                             f"the urls here name a BigDataViewer HDF5 file, which is read as a raw")
    t, setup, level = (_whole_number(params, k, d) for k, d in (("t", None), ("setup", None), ("level", 0)))
    fh, staged = _open(io, url)
    f = h5py.File(fh, "r")
    try:
        first = seq.first if seq else 0
        # A timepoint is looked up by its name. Listing the root would read the link table of every timepoint,
        # which lies scattered through the whole file (dozens of range requests); only an error pays for that.
        tgroup = None if t is None else f.get(f"t{first + t:05d}")
        if not isinstance(tgroup, h5py.Group):
            timepoints = _numbered(f, r"t(\d{5,})")
            if not timepoints:
                raise ValueError(f"{NAME}: {url} has no group t<5 digits>, so it is not a BigDataViewer HDF5 file; "
                                 f"its root holds: {', '.join(sorted(f.keys())[:SHOWN])}")
            raise ValueError(f"{NAME}: params.t {t!r}: the file holds the timepoints "
                             f"{_runs([n - first for n in timepoints])} (t is the 0-based index; the group is "
                             f"t<{first} + t>)")
        setups = _numbered(tgroup, r"s(\d{2,})")
        if setup is None and len(setups) == 1:
            setup = setups[0]
        if setup not in setups:
            names = {k: f" ({v[2]!r})" for k, v in seq.setups.items()} if seq else {}
            raise ValueError(f"{NAME}: params.setup {setup!r}: timepoint {t} holds the setups "
                             f"{', '.join(f'{s}{names.get(s, str())}' for s in setups[:SHOWN])}")
        sgroup = tgroup[f"s{setup:02d}"]
        levels = _numbered(sgroup, r"(\d+)")
        factors = None
        if level != 0 or level not in levels:      # one row per level: the downsampling in x y z
            factors = f.get(f"s{setup:02d}/resolutions")
            factors = np.asarray(factors, float) if isinstance(factors, h5py.Dataset) else None
            if factors is not None and (factors.ndim != 2 or factors.shape[1] != 3 or len(factors) <= max(levels, default=0)):
                factors = None
        if level not in levels:
            offers = ", ".join(f"{k}" + (f" (x y z downsampled {' '.join(f'{v:g}' for v in factors[k])})"
                                         if factors is not None else "") for k in levels[:SHOWN])
            raise ValueError(f"{NAME}: params.level {level!r}: setup {setup} holds the levels {offers}")
        cells = sgroup[str(level)].get("cells")
        if not isinstance(cells, h5py.Dataset) or cells.ndim != 3 or cells.dtype.kind not in "iu":
            found = "no dataset 'cells'" if not isinstance(cells, h5py.Dataset) else \
                f"'cells' of shape {list(cells.shape)} and dtype {cells.dtype}"
            raise ValueError(f"{NAME}: {url}: t{first + t:05d}/s{setup:02d}/{level} holds {found}; "
                             "a BigDataViewer image is a 3-D integer dataset (z, y, x)")
        voxel = None
        if seq is not None:
            size, nm, _ = seq.setups[seq.setup(setup)]
            if level == 0 and tuple(cells.shape) != size[::-1]:
                raise ValueError(f"{NAME}: {seq.url} gives setup {setup} the size x y z {' '.join(map(str, size))} "
                                 f"and {url} holds it as z y x {list(cells.shape)}: the XML is not this file's")
            if nm is not None and (level == 0 or factors is not None):
                scale = factors[level] if level else (1.0, 1.0, 1.0)
                voxel = {a: float(nm[i] * scale[i]) for i, a in ((2, "z"), (1, "y"), (0, "x"))}
        return _Cells(f, cells, voxel, staged)
    except BaseException:
        f.close()
        raise


# ------------------------------------------------------------------------------------------- label: the spots

def _primitives(data: bytes, what: str) -> bytes:
    """The primitive data a Java ObjectOutputStream starts with: its block-data records joined, up to the first
    object (or the end)."""
    if data[:4] != JAVA_STREAM:
        raise ValueError(f"{NAME}: {what} does not start as a Java object stream (ac ed 00 05): {data[:8]!r}")
    pos, parts = 4, []
    while pos < len(data) and data[pos] in (BLOCK, BLOCK_LONG):
        if data[pos] == BLOCK:
            n, pos = data[pos + 1] if pos + 1 < len(data) else -1, pos + 2
        else:
            n, pos = struct.unpack(">i", data[pos + 1:pos + 5])[0] if pos + 5 <= len(data) else -1, pos + 5
        if n < 0 or pos + n > len(data):
            raise ValueError(f"{NAME}: {what} ends inside a block of its Java object stream")
        parts.append(data[pos:pos + n])
        pos += n
    return b"".join(parts)


def _spots(data: bytes, what: str) -> np.ndarray:
    """The spots of a Mastodon `model.raw`, in the file's order: a count, that many 84-byte spots, a count of
    links and 16 bytes a link. A file that does not add up to exactly that is refused."""
    block = _primitives(data, what)
    n = struct.unpack(">i", block[:4])[0] if len(block) >= 4 else -1
    end = 4 + n * SPOT.itemsize
    links = struct.unpack(">i", block[end:end + 4])[0] if n >= 0 and len(block) >= end + 4 else -1
    if links < 0 or end + 4 + links * LINK_BYTES != len(block):
        raise ValueError(f"{NAME}: {what} is not laid out as this snippet reads a Mastodon model ({n} spots of "
                         f"{SPOT.itemsize} bytes and {links} links of {LINK_BYTES} bytes do not make up its "
                         f"{len(block)} bytes of graph data): another version of the format")
    spots = np.frombuffer(block, SPOT, n, 4)
    if n and not (np.isfinite(spots["pos"]).all() and np.isfinite(spots["cov"]).all() and spots["t"].min() >= 0):
        raise ValueError(f"{NAME}: {what}: the spots do not read as little-endian positions and timepoints "
                         "(a file written on a big-endian machine, or another version of the format)")
    return spots


class _Tags:
    """A Mastodon `tags.raw`: the tag sets, and for every spot (by its index in model.raw) the tags it carries."""

    def __init__(self, data: bytes, what: str, n_spots: int):
        block = _primitives(data, what)
        self._pos, self._block, self._what = 0, block, what
        self.sets: dict[str, dict[str, int]] = {}          # tag set -> tag -> tag id
        for _ in range(self._int()):
            self._int()
            name = self._utf()
            tags = self.sets.setdefault(name, {})
            for _ in range(self._int()):
                tag_id = self._int()
                tags[self._utf()] = tag_id
                self._int()                                 # the tag's colour
        groups = [frozenset(self._int() for _ in range(self._int())) for _ in range(self._int())]
        count = self._int()
        pairs = np.frombuffer(block, ">i4", 2 * count, self._pos).reshape(count, 2) \
            if count >= 0 and self._pos + 8 * count <= len(block) else None
        if pairs is None or (count and (pairs.min() < 0 or pairs[:, 0].max() >= n_spots or pairs[:, 1].max() >= len(groups))):
            raise ValueError(f"{NAME}: {what} is not laid out as this snippet reads Mastodon tags")
        self._groups, self._group_of = groups, np.zeros(n_spots, np.int64)
        self._group_of[pairs[:, 0]] = pairs[:, 1]           # a spot without an entry has group 0, no tags

    def _int(self) -> int:
        if self._pos + 4 > len(self._block):
            raise ValueError(f"{NAME}: {self._what} is not laid out as this snippet reads Mastodon tags")
        self._pos += 4
        return struct.unpack(">i", self._block[self._pos - 4:self._pos])[0]

    def _utf(self) -> str:
        n = struct.unpack(">H", self._block[self._pos:self._pos + 2])[0] if self._pos + 2 <= len(self._block) else -1
        if n < 0 or self._pos + 2 + n > len(self._block):
            raise ValueError(f"{NAME}: {self._what} is not laid out as this snippet reads Mastodon tags")
        self._pos += 2 + n
        return self._block[self._pos - n:self._pos].decode("utf-8", "replace")

    def carrying(self, tag_ids: set[int]) -> np.ndarray:
        """Per spot: whether it carries one of the tags."""
        return np.array([bool(g & tag_ids) for g in self._groups], bool)[self._group_of]

    def offers(self, at_t: np.ndarray) -> str:
        """The tag sets and tags, each with how many spots carry it in all and at the timepoint."""
        lines = []
        for name, tags in self.sets.items():
            counts = []
            for tag, tag_id in tags.items():
                has = self.carrying({tag_id})
                if has.any():
                    counts.append(f"{tag} ({int(has.sum())} spots, {int((has & at_t).sum())} at t)")
            unused = len(tags) - len(counts)
            lines.append(f"{name}: " + (", ".join(counts[:SHOWN]) or "no spot carries a tag of it")
                         + (f", and {unused + max(0, len(counts) - SHOWN)} more tags" if unused or len(counts) > SHOWN else ""))
        return "; ".join(lines) or "the project has no tag set"


class _Spots:
    """The spots of one timepoint painted on a zyx grid: 0, and a spot's id (1 + its index in model.raw) on the
    voxel its centre falls in (`point`) or on every voxel whose centre lies inside its ellipsoid (`ellipsoid`)."""

    axes = "zyx"
    access = "plane"        # a plane costs no bytes once the model is read

    def __init__(self, shape: tuple[int, int, int], dtype: np.dtype, voxel_nm: dict[str, float] | None,
                 ids: np.ndarray, centre: np.ndarray, voxel: np.ndarray, form: np.ndarray | None,
                 lo: np.ndarray, hi: np.ndarray):
        self.shape, self.dtype, self.voxel_size_nm = shape, dtype, voxel_nm
        # per spot, in x y z: the centre in voxel coordinates, the voxel it falls in, the ellipsoid's quadratic
        # form in voxel coordinates (None for points), and the first and last voxel the spot can reach
        self._ids, self._centre, self._voxel, self._form, self._lo, self._hi = ids, centre, voxel, form, lo, hi

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        sel = [_index(region.get(a, slice(None)), n) for a, n in zip(self.axes, self.shape)]
        box = [(s.start, s.stop) if isinstance(s, slice) else (s, s + 1) for s in sel]
        out = self._paint(*box[0], *box[1], *box[2])
        return out[tuple(slice(None, None, s.step) if isinstance(s, slice) else 0 for s in sel)]

    def _paint(self, z0: int, z1: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        out = np.zeros((z1 - z0, y1 - y0, x1 - x0), self.dtype)
        first, last = np.array([x0, y0, z0]), np.array([x1, y1, z1]) - 1
        near = np.flatnonzero(((self._lo <= last) & (self._hi >= first)).all(axis=1)) if out.size else []
        if self._form is None:
            for k in near[::-1]:        # the lowest id last, so that it holds a voxel two spots fall in
                x, y, z = self._voxel[k]
                out[z - z0, y - y0, x - x0] = self._ids[k]
            return out
        best = np.full(out.shape, np.inf)       # the smallest ellipsoid distance (squared) seen at each voxel
        for k in near:                          # in id order; only a strictly nearer spot takes a voxel over
            a, b = np.maximum(self._lo[k], first), np.minimum(self._hi[k], last) + 1
            ux, uy, uz = (np.arange(a[i], b[i]) - self._centre[k, i] for i in range(3))
            ux, uy, uz = ux[None, None, :], uy[None, :, None], uz[:, None, None]
            q = self._form[k]
            d2 = (q[0, 0] * ux * ux + q[1, 1] * uy * uy + q[2, 2] * uz * uz
                  + 2 * (q[0, 1] * ux * uy + q[0, 2] * ux * uz + q[1, 2] * uy * uz))
            own = self._voxel[k]
            if (own >= a).all() and (own < b).all():       # a spot always holds the voxel its centre falls in
                d2[own[2] - a[2], own[1] - a[1], own[0] - a[0]] = -1.0
            window = (slice(a[2] - z0, b[2] - z0), slice(a[1] - y0, b[1] - y0), slice(a[0] - x0, b[0] - x0))
            take = (d2 <= 1.0) & (d2 < best[window])
            best[window][take] = d2[take]
            out[window][take] = self._ids[k]
        return out


def _open_spots(io: IO, url: str, seq: _Sequence, params: dict) -> Array:
    if "level" in params:
        raise ValueError(f"{NAME}: params.level is for a raw (a BigDataViewer HDF5 file); the spots are painted on "
                         "the full-resolution grid the XML describes")
    t, setup = _whole_number(params, "t"), seq.setup(_whole_number(params, "setup"))
    mark, wanted = params.get("mark", MARKS[0]), params.get("tags")
    if mark not in MARKS:
        raise ValueError(f"{NAME}: params.mark {mark!r} is not one of: {', '.join(MARKS)}")
    members = io.list(url)
    if "model.raw" not in members:
        raise ValueError(f"{NAME}: {url} is a zip without a member model.raw, so not a Mastodon project; it holds: "
                         f"{', '.join(members[:SHOWN])}")
    spots = _spots(_whole(io, f"{url}::model.raw", MODEL_LIMIT), f"{url}::model.raw")
    at_t = spots["t"] == (-1 if t is None else t)
    carrying = None
    if wanted is not None:
        if "tags.raw" not in members:
            raise ValueError(f"{NAME}: params.tags {wanted!r}: {url} has no member tags.raw, so no tags")
        tags = _Tags(_whole(io, f"{url}::tags.raw", MODEL_LIMIT), f"{url}::tags.raw", len(spots))
        name, _, listed = wanted.partition(":") if isinstance(wanted, str) else ("", "", "")
        labels = [v.strip() for v in listed.split(",") if v.strip()]
        known = tags.sets.get(name.strip(), {})
        if not labels or any(v not in known for v in labels):
            raise ValueError(f"{NAME}: params.tags {wanted!r} is not '<tag set>:<tag>[,<tag>...]' of this project; "
                             f"it offers (t = {t}): {tags.offers(at_t)}")
        carrying = tags.carrying({known[v] for v in labels})
    keep = at_t if carrying is None else at_t & carrying
    last = seq.last - seq.first
    if t is None or t > last or not keep.any():
        tagged = "" if carrying is None else \
            f", those with the tags {wanted!r} at {_runs(spots['t'][carrying].tolist()) or 'none'}"
        raise ValueError(f"{NAME}: params.t {t!r}: the project holds spots at the timepoints "
                         f"{_runs(spots['t'].tolist()) or 'none'}{tagged}, and the XML describes timepoints "
                         f"0..{last} (t is the 0-based index)")
    size, nm, _ = seq.setups[setup]
    affine = seq.affine(t, setup)
    inverse = np.linalg.inv(affine[:, :3])
    picked = np.flatnonzero(keep)
    centre = (spots["pos"][picked] - affine[:, 3]) @ inverse.T      # voxel coordinates x y z; a voxel's centre is whole
    voxel = np.floor(centre + 0.5).astype(np.int64)
    outside = np.flatnonzero(((voxel < 0) | (voxel >= np.array(size))).any(axis=1))
    if outside.size:
        k = outside[0]
        raise ValueError(f"{NAME}: {outside.size} of the {picked.size} spots at t = {t} lie outside the grid "
                         f"x y z {' '.join(map(str, size))} of setup {setup}: the first, spot {picked[k] + 1}, at "
                         f"{spots['pos'][picked[k]].round(3).tolist()} is voxel {voxel[k].tolist()}. "
                         "The XML is not this project's, or the spots were made on another image")
    form, lo, hi = None, voxel, voxel
    if mark == "ellipsoid":
        c = spots["cov"][picked]
        cov = np.stack([c[:, [0, 1, 2]], c[:, [1, 3, 4]], c[:, [2, 4, 5]]], axis=1)    # xx xy xz / xy yy yz / xz yz zz
        bad = np.flatnonzero(np.linalg.eigvalsh(cov).min(axis=1) <= 0)
        if bad.size:
            raise ValueError(f"{NAME}: spot {picked[bad[0]] + 1} at t = {t} has a covariance that is not positive "
                             f"definite, so no ellipsoid ({bad.size} such spots); mark: point paints their centres")
        form = affine[:, :3].T @ np.linalg.inv(cov) @ affine[:, :3]     # (g - p)' C^-1 (g - p) in voxel offsets
        reach = np.sqrt(np.diagonal(inverse @ cov @ inverse.T, axis1=1, axis2=2))   # half extent along x y z
        lo = np.minimum(np.maximum(np.ceil(centre - reach).astype(np.int64), 0), voxel)
        hi = np.maximum(np.minimum(np.floor(centre + reach).astype(np.int64), np.array(size) - 1), voxel)
    dtype = np.dtype(np.uint16 if len(spots) < 2 ** 16 else np.uint32)      # by the whole file, the same at every t
    voxel_nm = None if nm is None else {"z": nm[2], "y": nm[1], "x": nm[0]}
    return _Spots(size[::-1], dtype, voxel_nm, (picked + 1).astype(dtype), centre, voxel, form, lo, hi)


# ------------------------------------------------------------------------------------------- entry

def open_array(src: Source, io: IO) -> Array:
    kinds = {url: _kind(io, url) for url in src.urls}
    h5, projects, xmls = ([u for u in src.urls if kinds[u] == k] for k in ("hdf5", "project", "xml"))
    if len(h5) + len(projects) != 1 or len(xmls) > 1 or len(src.urls) != 1 + len(xmls) or (projects and not xmls):
        found = "; ".join(f"{u} is {'a zip' if k == 'project' else k}" for u, k in kinds.items())
        raise ValueError(f"{NAME} takes one BigDataViewer .h5 (a raw; its SpimData .xml beside it is optional and "
                         "gives the voxel size), or one .mastodon project and the SpimData .xml of its image (a "
                         f"label: the XML gives the grid and the affine). Got: {found or 'no url'}")
    seq = _Sequence(_whole(io, xmls[0], XML_LIMIT), xmls[0]) if xmls else None
    if h5:
        return _open_cells(io, h5[0], seq, dict(src.params))
    return _open_spots(io, projects[0], seq, dict(src.params))
