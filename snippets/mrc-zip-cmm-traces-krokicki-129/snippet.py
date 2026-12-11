"""An MRC tomogram that may be a deflated zip member, and the filament traces picked in it (Chimera marker-set
`.cmm` files) drawn on its grid.

What `urls` hold decides which array is opened; each url may be a glob, and the files are told apart by content:

- **raw**: exactly one MRC volume and nothing else -> `zyx`, as `mrc-http-3` reads it. A stored member or a plain
  URL is read by range, rows of one plane per read (access `chunk`); a deflated member cannot be, so it is staged
  whole with `io.fetch` at open and its rows are read from the staged file (access `file`).
- **label**: the same MRC volume (read for its header only) and one or more marker files, each named
  `<tomogram>_fil<N>[_<version>].cmm` -> `zyx` instance ids on the tomogram's grid: filament N holds id N at the
  voxels of its markers, with `lines` also at the voxels of the straight lines that join them, with `radius` in
  a ball around each of those. Every other voxel is 0.

A marker `<marker x= y= z= .../>` is at Chimera's coordinates, in which voxel i of an axis is centred on
i * (the size Chimera gave a voxel). The file states neither that size nor which way y and z run against the
stored rows and sections, so the binding does: `marker_units_per_voxel`, `y_origin`, `z_origin`.

    column  = floor(x / marker_units_per_voxel + 0.5)
    row     = floor(y / marker_units_per_voxel + 0.5)      y_origin last_row:      ny - 1 - that
    section = floor(z / marker_units_per_voxel + 0.5)      z_origin last_section:  nz - 1 - that
"""
import math
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817                                   # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1                                     # imodFlags bit 0: mode 0 is stored as value - 128
TEXT_MAX = 64 << 20                     # a marker line is about 150 bytes; a file over this is not a trace
NAME = re.compile(r"(?P<tomogram>.+)_fil(?P<n>[0-9]+)(?:_(?P<version>[A-Za-z0-9]+))?\.cmm")
PICKED = "picked"                       # the version of a file without a suffix: <tomogram>_fil<N>.cmm
TAG = re.compile(r"<(?:!--.*?--|\?.*?\?|(?P<close>/)?(?P<name>[A-Za-z_][\w.-]*)(?P<attrs>[^<>]*?)(?P<empty>/)?)>",
                 re.DOTALL)
ATTR = re.compile(r"""\s*([A-Za-z_][\w.:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
Y_ORIGINS, Z_ORIGINS = ("first_row", "last_row"), ("first_section", "last_section")
LABEL_PARAMS = ("marker_units_per_voxel", "y_origin", "z_origin", "lines", "radius", "traces")
RADIUS_MAX = 64
BLOCK = 1 << 21                         # voxels painted at once around the marked ones, at most
SHOWN = 12                              # entries listed in an error at most
Index = int | slice


def _shown(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _name(url: str) -> str:
    """The file name of a url or zip member, without its folders."""
    return url.split("::")[-1].rstrip("/").rpartition("/")[2]


class _Header:
    """The 1024-byte MRC header: what mrc-http-3 takes from it."""

    def __init__(self, h: bytes, url: str) -> None:
        if len(h) < 1024:
            raise ValueError(f"{url} is {len(h)} bytes, too short for an MRC header")
        order = ">" if h[212] == 0x11 else "<"                     # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        if mode not in MODES:
            raise ValueError(f"{url}: unsupported MRC mode {mode} (supported: {sorted(MODES)})")
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{url}: bad MRC header: n = {nx, ny, nz}, nsymbt = {nsymbt}")
        if maps != (1, 2, 3):
            raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set,
        # as the value itself when it is clear. Without the stamp mode 0 is the MRC2014 int8.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        self.flip: int = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        self.file_dtype: np.dtype = np.dtype("u1" if imod_bytes else order + MODES[mode])
        self.dtype: np.dtype = self.file_dtype.newbyteorder("=")
        self.shape: tuple[int, int, int] = (nz, ny, nx)
        self.data: int = 1024 + nsymbt
        self.end: int = self.data + nx * ny * nz * self.dtype.itemsize
        # cell is in Å over m samples (MRC2014); fall back to n when m is unset
        n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
        self.voxel_size_nm: dict[str, float] | None = (
            {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None)


class _Volume:
    """zyx voxels of one MRC file, rows of one plane per read."""
    axes: str = "zyx"

    def __init__(self, fh: BinaryIO, header: _Header, access: str, url: str) -> None:
        self._fh, self._h = fh, header
        self.access: str = access
        self.shape: tuple[int, ...] = header.shape
        self.dtype: np.dtype = header.dtype
        self.voxel_size_nm: dict[str, float] | None = header.voxel_size_nm
        if fh.seek(0, 2) < header.end:
            raise ValueError(f"{url} is too short: {fh.tell()} bytes, its header says the data ends at {header.end}")

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, int):
            return np.stack([self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]])
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row = nx * self.dtype.itemsize
        self._fh.seek(self._h.data + (k * ny + lo) * row)          # rows lo..hi of plane k: one range
        block = np.frombuffer(self._fh.read((hi - lo) * row), self._h.file_dtype).reshape(hi - lo, nx)
        out = block[np.asarray(rows) - lo][:, x].astype(self.dtype)
        return out ^ np.uint8(self._h.flip) if self._h.flip else out


def _open(io: IO, url: str) -> tuple[BinaryIO, str, bytes]:
    """(the file, how it is read, its first 1024 bytes): by range when the server and the zip allow it, else
    staged whole."""
    try:
        fh = io.open(url)
        return fh, "chunk", fh.read(1024)
    except NeedsFetch:          # a deflated zip member, a server without Range
        fh = open(io.fetch(url), "rb")
        return fh, "file", fh.read(1024)


def _number(text: str | None) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text if text is not None else "")
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _markers(text: str, url: str) -> tuple[np.ndarray, np.ndarray, int]:
    """((x, y, z) of every marker of a Chimera marker file (n, 3), in file order; the pairs of markers that the
    file's lines join, as indices (m, 2); how many <link> elements it has). The lines are its <link id1 id2>
    elements when it has any, else each marker and the next of its marker set."""
    xyz: list[tuple[float, float, float]] = []
    pairs: list[tuple[int, int]] = []
    links = 0
    ids: dict[str, int] | None = None       # marker id -> index, of the open marker set
    last: int | None = None                 # the marker before, in the open set
    chained: list[tuple[int, int]] = []     # consecutive markers of every set
    sets = at = 0
    line = 1
    for m in TAG.finditer(text):
        between = text[at:m.start()]
        if between.strip():
            line += between[:len(between) - len(between.lstrip())].count("\n")
            raise ValueError(f"{url} line {line}: {between.strip()[:60]!r} is not an element of a Chimera marker "
                             "file (<marker_set>, <marker .../>, <link .../>)")
        line += between.count("\n")
        where = f"{url} line {line}"                 # the line this element starts on
        line += m.group(0).count("\n")
        at = m.end()
        name = m.group("name")
        if name is None or name == "marker_sets":       # a comment, an <?xml?> line, ChimeraX's wrapper
            continue
        attrs = {k: a if a is not None else b for k, a, b in ATTR.findall(m.group("attrs"))}
        if name == "marker_set":
            if m.group("close"):
                ids = last = None
            else:
                ids, last, sets = {}, None, sets + 1
        elif name == "marker" and not m.group("close"):
            if ids is None:
                raise ValueError(f"{where}: a <marker> outside any <marker_set>")
            x, y, z = (_number(attrs.get(k)) for k in "xyz")
            if x is None or y is None or z is None or "id" not in attrs:
                raise ValueError(f"{where}: a marker needs id, x, y and z, the three finite numbers; it has "
                                 f"{m.group(0)[:120]!r}")
            if attrs["id"] in ids:
                raise ValueError(f"{where}: marker id {attrs['id']} is given twice in one marker set")
            ids[attrs["id"]] = len(xyz)
            if last is not None:
                chained.append((last, len(xyz)))
            last = len(xyz)
            xyz.append((x, y, z))
        elif name == "link" and not m.group("close"):
            ends = [ids.get(attrs.get(k, "")) if ids is not None else None for k in ("id1", "id2")]
            if ends[0] is None or ends[1] is None:
                raise ValueError(f"{where}: {m.group(0)[:120]!r} does not join two markers that stand before it "
                                 "in its marker set")
            pairs.append((ends[0], ends[1]))
            links += 1
        elif name not in ("marker", "link"):
            raise ValueError(f"{where}: element <{name}> is not of a Chimera marker file (<marker_set>, "
                             "<marker .../>, <link .../>)")
    if text[at:].strip():
        line += text[at:len(text) - len(text[at:].lstrip())].count("\n")
        raise ValueError(f"{url} line {line}: {text[at:].strip()[:60]!r} after the last element")
    if not xyz:
        raise ValueError(f"{url}: no <marker id= x= y= z=/> in its {len(text)} characters ({sets} marker set(s); "
                         f"it starts {text[:60]!r}); leave an empty trace out of the urls")
    joined = pairs if links else chained
    return np.array(xyz, np.float64), np.array(joined, np.int64).reshape(-1, 2), links


def _crossed(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The voxels that the straight segments a[k] -> b[k] pass through (positions in voxel units, voxel i spanning
    [i, i + 1)), as (m, 3). A segment is cut where it crosses a voxel face, and each piece lies in the voxel of
    its midpoint."""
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
    return np.clip(np.floor(middle).astype(np.int64), lo[e], hi[e])


class _Traces:
    """zyx instance ids: each filament's number at its marked voxels, and within `radius` voxels of them the number
    of the nearest; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the traces are read at open): the harness may search it

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray,
                 zyx: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        # one entry per marked voxel: where two filaments meet, the lower id keeps the voxel
        nz, ny, nx = shape
        flat = (zyx[:, 0] * ny + zyx[:, 1]) * nx + zyx[:, 2]
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first]
        self._at = np.stack(np.unravel_index(flat[first], shape))        # (3, marked voxels)
        self._radius = radius
        reach = np.arange(-radius, radius + 1)
        ball = np.stack(np.meshgrid(reach, reach, reach, indexing="ij")).reshape(3, -1)
        far = (ball ** 2).sum(axis=0)
        self._ball, self._far = ball[:, far <= radius * radius], far[far <= radius * radius]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept = [], [], []
        near = np.ones(self._ids.size, bool)
        for axis, n, at in zip(self.axes, self.shape, self._at):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
                sizes.append(picked.size)
            else:
                picked = np.array([range(n)[sel]])      # an int out of range raises IndexError, like numpy
                to[picked] = 0
                sizes.append(1)
            if picked.size:
                near &= (at >= picked.min() - self._radius) & (at <= picked.max() + self._radius)
            kept.append(isinstance(sel, slice))
            place.append(to)
        count = int(np.prod(sizes))
        final = [n for n, keep in zip(sizes, kept) if keep]
        if not count or not near.any():
            return np.zeros(final, self.dtype)
        centres, ids = self._at[:, near], self._ids[near]
        if not self._radius:                            # each marked voxel once: nothing to weigh
            out = np.zeros(sizes, self.dtype)
            z, y, x = (to[at] for to, at in zip(place, centres))
            hit = (z >= 0) & (y >= 0) & (x >= 0)
            out[z[hit], y[hit], x[hit]] = ids[hit]
            return out.reshape(final)
        # every voxel takes the nearest marked voxel within the radius, the lower id of two equally near: the
        # smallest of distance^2 * span + id over the marked voxels in reach
        span = int(self._ids.max()) + 1
        nothing = np.iinfo(np.int64).max
        best = np.full(count, nothing, np.int64)
        step = max(1, BLOCK // self._far.size)
        for k in range(0, ids.size, step):
            voxel = centres[:, k:k + step, None] + self._ball[:, None, :]           # (3, centres, ball)
            key = self._far[None, :] * span + ids[k:k + step, None]
            hit = np.ones(key.shape, bool)
            index = np.zeros(key.shape, np.int64)
            for to, n, v, size in zip(place, self.shape, voxel, sizes):
                inside = (v >= 0) & (v < n)
                o = to[np.where(inside, v, 0)]
                hit &= inside & (o >= 0)
                index = index * size + o
            np.minimum.at(best, index[hit], key[hit])
        out = np.where(best == nothing, 0, best % span).astype(self.dtype)
        return out.reshape(final)


def _label(src: Source, volume: str, header: _Header, files: list[tuple[str, str]]) -> Array:
    p = src.params
    unit = p.get("marker_units_per_voxel")
    if isinstance(unit, bool) or not isinstance(unit, (int, float)) or not math.isfinite(unit) or unit <= 0:
        raise ValueError(
            f"params.marker_units_per_voxel is required for a label and must be a number > 0, got {unit!r}: the "
            "length of one voxel edge in the unit of the markers' x, y, z. 1 when the markers are in voxels (Chimera "
            "gives a voxel the size 1 when the MRC header states none), the voxel size in Angstrom when they are in "
            f"Angstrom. The header of {volume} gives a voxel of "
            + ("no size" if header.voxel_size_nm is None else
               " x ".join(f"{header.voxel_size_nm[a] * 10:g}" for a in "xyz") + " Angstrom (x, y, z)"))
    y_origin, z_origin = p.get("y_origin"), p.get("z_origin")
    if y_origin not in Y_ORIGINS or z_origin not in Z_ORIGINS:
        raise ValueError(
            f"params.y_origin must be one of {list(Y_ORIGINS)} and params.z_origin one of {list(Z_ORIGINS)} for a "
            f"label, got y_origin {y_origin!r} and z_origin {z_origin!r}: where the markers' y and z count from, "
            "against the rows and sections of the MRC as stored. The marker files do not say")
    lines, radius = p.get("lines", False), p.get("radius", 0)
    if not isinstance(lines, bool):
        raise ValueError(f"params.lines must be true or false, got {lines!r}: false (default) marks the voxels of "
                         "the markers, true also those of the straight lines that join them")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    stem = _name(volume).rpartition(".")[0] or _name(volume)
    named: list[tuple[int, str, str, str]] = []         # filament number, version, url, text
    for url, text in files:
        m = NAME.fullmatch(_name(url))
        if m is None or m.group("tomogram") != stem:
            raise ValueError(
                f"{url}: a marker file is paired with its tomogram by name, {stem}_fil<N>.cmm or "
                f"{stem}_fil<N>_<version>.cmm for the volume {volume} (N the filament's number, which is its id); "
                f"this one is named {_name(url)!r}"
                + (f", a filament of tomogram {m.group('tomogram')!r}. A file's folder says nothing: bind the "
                   f"files by name, with a glob such as */{stem}_fil*.cmm" if m else ""))
        named.append((int(m.group("n")), m.group("version") or PICKED, url, text))
    versions = sorted({v for _, v, _, _ in named})
    wanted = p.get("traces")
    if wanted is None and len(versions) > 1 or wanted is not None and wanted not in versions:
        raise ValueError(
            f"params.traces must be one of {versions}, got {wanted!r}: the urls hold "
            + "; ".join(f"{sum(v == w for _, w, _, _ in named)} file(s) of version {v!r} "
                        f"({_shown([_name(u) for _, w, u, _ in named if w == v])})" for v in versions)
            + f". {PICKED!r} is a file without a suffix after _fil<N>; each version traces the same filaments, so "
              "one is drawn")
    named = sorted(f for f in named if wanted is None or f[1] == wanted)
    twice = [f"{a[2]} and {b[2]}" for a, b in zip(named, named[1:]) if a[0] == b[0]]
    if twice or named[0][0] < 1:
        raise ValueError("a filament's id is the number N of its file name _fil<N>, from 1, and each is given once; "
                         + (f"given twice: {_shown(twice)}" if twice else f"{named[0][2]} has N = 0"))
    nz, ny, nx = header.shape
    size = np.array([nx, ny, nz])
    ids, voxels = [], []
    for number, _, url, text in named:
        xyz, joined, _ = _markers(text, url)
        at = xyz / unit                                 # in voxels: voxel i is centred on i
        if y_origin == "last_row":
            at[:, 1] = ny - 1 - at[:, 1]
        if z_origin == "last_section":
            at[:, 2] = nz - 1 - at[:, 2]
        voxel = np.floor(at + 0.5).astype(np.int64)
        outside = np.flatnonzero(((voxel < 0) | (voxel >= size)).any(axis=1))
        if outside.size:
            k = int(outside[0])
            low, high = xyz.min(axis=0), xyz.max(axis=0)
            raise ValueError(
                f"{url}: {outside.size} of its {len(xyz)} markers lie outside the {nx} x {ny} x {nz} voxels (x, y, "
                f"z) of {volume}, the first marker {k + 1} at ({xyz[k][0]:g}, {xyz[k][1]:g}, {xyz[k][2]:g}), voxel "
                f"({at[k][0]:.1f}, {at[k][1]:.1f}, {at[k][2]:.1f}) with marker_units_per_voxel {unit:g}. The file's "
                f"markers span x {low[0]:g} to {high[0]:g}, y {low[1]:g} to {high[1]:g}, z {low[2]:g} to "
                f"{high[2]:g}; the volume takes -0.5 to {(nx - 0.5) * unit:g}, {(ny - 0.5) * unit:g} and "
                f"{(nz - 0.5) * unit:g}. The trace is not of this tomogram, or marker_units_per_voxel is wrong")
        marked = [voxel]
        if lines and len(joined):
            a, b = joined[:, 0], joined[:, 1]
            apart = (voxel[a] != voxel[b]).any(axis=1)
            marked.append(_crossed(at[a[apart]] + 0.5, at[b[apart]] + 0.5))
        marked = np.concatenate(marked)
        voxels.append(marked[:, ::-1])                  # x, y, z -> z, y, x
        ids.append(np.full(len(marked), number, np.int64))
    return _Traces((nz, ny, nx), header.voxel_size_nm, np.concatenate(ids), np.concatenate(voxels), radius)


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    volumes: list[tuple[str, BinaryIO, str, bytes]] = []
    files: list[tuple[str, str]] = []
    for url in urls:
        fh, access, head = _open(io, url)
        if b"\0" in head or not head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
            volumes.append((url, fh, access, head))     # not a marker file: read as an MRC volume
            continue
        with fh:
            data = head + fh.read(TEXT_MAX + 1 - len(head))
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or len(data) > TEXT_MAX:
            raise ValueError(f"{url} starts like a marker file ({head[:30]!r}) but is not UTF-8 text of at most "
                             f"{TEXT_MAX >> 20} MiB")
        files.append((url, text))
    if len(volumes) != 1:
        for _, fh, _, _ in volumes:
            fh.close()
        raise ValueError(
            f"the urls must hold exactly one MRC volume, alone (the raw) or with the marker files (.cmm) of its "
            f"filaments (the label); they hold {len(volumes)} file(s) that are not marker files "
            f"({_shown([u for u, _, _, _ in volumes])}) and {len(files)} marker file(s) "
            f"({_shown([u for u, _ in files])}). Bind one tomogram per array: a glob that matches several "
            "tomograms is several arrays")
    url, fh, access, head = volumes[0]
    header = _Header(head, url)
    if not files:
        given = [k for k in LABEL_PARAMS if k in src.params]
        if given:
            fh.close()
            raise ValueError(f"params {given} are for a label, and the urls hold the MRC volume {url} and no "
                             "marker file (.cmm): add the filaments' marker files, or remove the params for the raw")
        return _Volume(fh, header, access, url)
    fh.close()
    return _label(src, url, header, files)
