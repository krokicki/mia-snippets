"""A label only: the closed triangle surfaces of segmented cells in one VTK XML PolyData file (.vtp), filled as
`zyx` instance ids on the grid of the TIFF stack the cells were segmented in.

`urls` are told apart by what they hold, in any order: exactly one TIFF (read for its z, y, x sizes and its
ImageJ calibration only: no pixel of it) and exactly one .vtp. `id_array` names the CellData (or PointData)
array of the .vtp that numbers the cell each triangle belongs to. Mesh coordinates are metres from the corner
of the first voxel:

    column, row, page (continuous) = (x, y, z) * 1e9 / voxel size in nm (x, y, z)

and voxel (page k, row j, column i) holds `id + 1` of the cell whose surface encloses its centre
(i + 0.5, j + 0.5, k + 0.5), 0 where no cell does. Which time frame of the TIFF the mesh belongs to is the
binding's choice of raw; the label is the same grid for every frame.

`open_array` reads the TIFF's first page directory and the whole .vtp (ascii, inline base64 and appended arrays,
plain or zlib-compressed); `read` fills the planes and the window it is asked for.
"""
import base64
import re
import zlib

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
TIFF_AXIS = {"T": "t", "Z": "z", "Q": "z", "I": "z", "C": "c", "Y": "y", "X": "x"}     # tifffile letter -> tczyx
UNIT_NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3,
           "micrometer": 1e3, "mm": 1e6}
VTK_TYPE = {"Int8": "i1", "UInt8": "u1", "Int16": "i2", "UInt16": "u2", "Int32": "i4", "UInt32": "u4",
            "Int64": "i8", "UInt64": "u8", "Float32": "f4", "Float64": "f8"}
TAG = re.compile(rb"<(/?)([A-Za-z_]\w*)((?:\s+[\w:]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(/?)>")
ATTR = re.compile(rb"([\w:]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
SECTIONS = ("FieldData", "PointData", "CellData", "Points", "Verts", "Lines", "Strips", "Polys")
VTP_MAX = 2 << 30               # the meshes of this kind are 20 to 100 MB of text
SHOWN = 40                      # entries listed in an error at most
Index = int | slice


class _Vtp:
    """The arrays of a VTK XML PolyData file, decoded on request. `arrays[(section, name)]` is one <DataArray>."""

    def __init__(self, data: bytes, url: str):
        self.data, self.url = data, url
        end = data.find(b"<AppendedData")       # raw appended bytes follow it: tags are read only up to here
        self.arrays: dict[tuple[str, str], dict] = {}
        self.strings: list[tuple[str, str]] = []
        self.pieces: list[dict[str, str]] = []
        self.root: dict[str, str] = {}
        self.appended: tuple[int, int, str] | None = None
        section, open_array = None, None
        for m in TAG.finditer(data, 0, len(data) if end < 0 else end):
            closing, name, selfclosing = bool(m[1]), m[2].decode(), bool(m[4])
            attrs = {k.decode(): (a or b).decode("utf-8", "replace") for k, a, b in ATTR.findall(m[3])}
            if closing:
                if name in ("DataArray", "Array") and open_array is not None:
                    open_array["end"], open_array = m.start(), None
                elif name == section:
                    section = None
            elif name == "VTKFile":
                self.root = attrs
            elif name == "Piece":
                self.pieces.append(attrs)
            elif name in SECTIONS:
                section = None if selfclosing else name
            elif name in ("DataArray", "Array") and section is not None:
                key = (section, attrs.get("Name", ""))
                if name == "Array" or attrs.get("type") == "String":
                    self.strings.append(key)
                else:
                    self.arrays[key] = {**attrs, "start": m.end(), "end": m.end()}
                    open_array = None if selfclosing else self.arrays[key]
        if self.root.get("type") != "PolyData":
            raise ValueError(f"{url}: a VTK XML file of type {self.root.get('type')!r}; this snippet reads PolyData "
                             "(.vtp)" if self.root else f"{url}: no <VTKFile> element: not a VTK XML file")
        if len(self.pieces) != 1:
            raise ValueError(f"{url}: {len(self.pieces)} <Piece> elements; this snippet reads a .vtp of one piece")
        self.order = {"LittleEndian": "<", "BigEndian": ">"}.get(self.root.get("byte_order", "LittleEndian"))
        self.header = VTK_TYPE.get(self.root.get("header_type", "UInt32"))
        self.compressor = self.root.get("compressor")
        if end >= 0:
            m = TAG.match(data, end)
            enc = dict((k.decode(), (a or b).decode()) for k, a, b in ATTR.findall(m[3])).get("encoding", "base64") \
                if m else "base64"
            start = data.find(b"_", end if m is None else m.end())
            stop = data.rfind(b"</AppendedData")
            self.appended = (start + 1, stop if stop > start else len(data), enc)

    def count(self, what: str) -> int:
        return int(self.pieces[0].get(what, 0))

    def _binary(self, text: bytes, raw: bool, what: str) -> bytes:
        """The bytes of one array from its stored form: a header of `header_type` integers, then the data."""
        if self.order is None or self.header not in ("u4", "u8"):
            raise ValueError(f"{self.url}: byte_order {self.root.get('byte_order')!r}, header_type "
                             f"{self.root.get('header_type')!r}; binary arrays are read as LittleEndian or BigEndian "
                             "with a UInt32 or UInt64 header")
        if self.compressor not in (None, "", "vtkZLibDataCompressor"):
            raise ValueError(f"{self.url}: {what} is compressed with {self.compressor!r}; this snippet inflates "
                             "vtkZLibDataCompressor only")
        h = np.dtype(self.order + self.header)

        def take(n_items: int, at: int) -> tuple[np.ndarray, int]:
            """n header integers stored at `at`, and where the stored bytes after them begin."""
            n = n_items * h.itemsize
            if raw:
                return np.frombuffer(text[at:at + n], h), at + n
            chars = -(-n // 3) * 4          # the header is a base64 stream of its own, or the start of the data's
            return np.frombuffer(base64.b64decode(text[at:at + chars])[:n], h), at + chars

        if not self.compressor:
            (size,), after = take(1, 0)
            if raw:
                return text[after:after + int(size)]
            whole = base64.b64decode(text)
            if len(whole) >= h.itemsize + int(size):        # header and data encoded as one stream
                return whole[h.itemsize:h.itemsize + int(size)]
            return base64.b64decode(text[after:])[:int(size)]
        (blocks, _, _), _ = take(3, 0)
        sizes, after = take(3 + int(blocks), 0)
        body = text[after:] if raw else base64.b64decode(text[after:])
        out, at = [], 0
        for n in sizes[3:].tolist():
            out.append(zlib.decompress(body[at:at + n]))
            at += n
        return b"".join(out)

    def get(self, section: str, name: str) -> np.ndarray:
        """One array in native byte order, shaped (tuples, components) when it has more than one component."""
        a = self.arrays[(section, name)]
        what = f"{section} array {name!r}"
        if a.get("type") not in VTK_TYPE:
            raise ValueError(f"{self.url}: {what} has type {a.get('type')!r}, not one of {sorted(VTK_TYPE)}")
        dtype, fmt = np.dtype(VTK_TYPE[a["type"]]), a.get("format", "ascii")
        text = self.data[a["start"]:a["end"]]
        try:
            if fmt == "ascii":
                # integers through float64 would lose ids past 2^53: none of a mesh's counts or ids is that long
                out = np.array(text.split(), dtype=dtype.newbyteorder("=") if dtype.kind == "f" else np.int64)
                out = out.astype(dtype, copy=False)
            elif fmt == "binary":
                out = np.frombuffer(self._binary(b"".join(text.split()), False, what), dtype.newbyteorder(self.order))
            elif fmt == "appended":
                if self.appended is None:
                    raise ValueError("the file has no <AppendedData>")
                start, stop, enc = self.appended
                at = start + int(a.get("offset", 0))
                later = [start + int(b["offset"]) for b in self.arrays.values()
                         if b.get("format") == "appended" and int(b.get("offset", 0)) > int(a.get("offset", 0))]
                piece = self.data[at:min(later + [stop])]
                raw = enc == "raw"
                out = np.frombuffer(self._binary(piece if raw else b"".join(piece.split()), raw, what),
                                    dtype.newbyteorder(self.order))
            else:
                raise ValueError(f"format {fmt!r} is not ascii, binary or appended")
        except (ValueError, zlib.error, TypeError) as e:
            raise ValueError(f"{self.url}: {what} cannot be decoded: {e}") from None
        out = out.astype(dtype.newbyteorder("="), copy=False)
        comps = int(a.get("NumberOfComponents", 1))
        if comps > 1:
            if out.size % comps:
                raise ValueError(f"{self.url}: {what} has {out.size} values for {comps} components")
            out = out.reshape(-1, comps)
        return out


def _closed(tri: np.ndarray, ids: np.ndarray) -> np.ndarray:
    """The ids whose triangles do not form a closed surface: an edge used an odd number of times."""
    e = np.sort(np.concatenate([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1).astype(np.int64)
    owner = np.tile(ids, 3)
    rows = np.stack([owner, e[:, 0], e[:, 1]], axis=1)
    u, n = np.unique(rows, axis=0, return_counts=True)
    return np.unique(u[n % 2 == 1, 0])


def _offers(vtp: _Vtp, tri: np.ndarray) -> str:
    """What the file offers for id_array: every whole-number array with one value per triangle or per point."""
    lines = []
    for (section, name), a in vtp.arrays.items():
        if section not in ("CellData", "PointData") or int(a.get("NumberOfComponents", 1)) != 1 \
                or VTK_TYPE.get(a.get("type"), "f")[0] == "f":
            continue
        try:
            ids = _triangle_ids(vtp, section, name, tri)
        except ValueError as e:
            lines.append(f"{name} ({section}): not one value per triangle ({str(e).split(': ', 1)[-1][:90]})")
            continue
        u = np.unique(ids)
        if len(u) and u[0] < 0:
            shape = "has negative values"
        else:
            bad = _closed(tri, ids)
            shape = "each a closed surface" if not len(bad) else f"{len(bad)} of them not closed surfaces"
        lines.append(f"{name} ({section}): {len(u)} value{'s' if len(u) != 1 else ''} {u.min() if len(u) else '-'}..{u.max() if len(u) else '-'}, "
                     f"{shape}")
        if len(lines) >= SHOWN:
            lines.append("...")
            break
    names = sorted(f"{n} ({s})" for s, n in vtp.strings if s in ("CellData", "PointData"))
    return ("; ".join(lines) or "no whole-number array with one component in CellData or PointData") + \
        (f". String arrays, which cannot be ids: {', '.join(names[:SHOWN])}" if names else "")


def _triangle_ids(vtp: _Vtp, section: str, name: str, tri: np.ndarray) -> np.ndarray:
    """One id per triangle from a CellData array, or from a PointData array whose three points agree."""
    values = vtp.get(section, name)
    if section == "CellData":
        if values.shape != (len(tri),):
            raise ValueError(f"{vtp.url}: CellData array {name!r} has {values.size} values for {len(tri)} polygons")
        return values.astype(np.int64)
    if values.shape != (vtp.count("NumberOfPoints"),):
        raise ValueError(f"{vtp.url}: PointData array {name!r} has {values.size} values for "
                         f"{vtp.count('NumberOfPoints')} points")
    per = values.astype(np.int64)[tri]
    if not ((per[:, 0] == per[:, 1]) & (per[:, 1] == per[:, 2])).all():
        raise ValueError(f"{vtp.url}: PointData array {name!r} gives the three points of a triangle different "
                         "values, so it does not number the triangle's cell")
    return per[:, 0]


def _mesh(vtp: _Vtp, id_array: object) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(points (n, 3) in metres as x, y, z; triangles (m, 3) of point numbers; the id of each triangle)."""
    url = vtp.url
    other = {k: vtp.count(f"NumberOf{k}") for k in ("Verts", "Lines", "Strips") if vtp.count(f"NumberOf{k}")}
    points = [n for s, n in vtp.arrays if s == "Points"]
    if len(points) != 1 or ("Polys", "connectivity") not in vtp.arrays or ("Polys", "offsets") not in vtp.arrays:
        raise ValueError(f"{url}: a PolyData needs one <Points> array and <Polys> connectivity and offsets; the file "
                         f"has {sorted(vtp.arrays)[:SHOWN]}")
    pts = vtp.get("Points", points[0])
    conn, offsets = vtp.get("Polys", "connectivity"), vtp.get("Polys", "offsets")
    n = vtp.count("NumberOfPoints")
    if pts.ndim != 2 or pts.shape != (n, 3) or not np.isfinite(pts).all():
        raise ValueError(f"{url}: <Points> holds {pts.shape} values for NumberOfPoints={n}; expected ({n}, 3) finite "
                         "coordinates")
    if not len(offsets) or len(offsets) != vtp.count("NumberOfPolys"):
        raise ValueError(f"{url}: {len(offsets)} polygon offsets for NumberOfPolys={vtp.count('NumberOfPolys')}"
                         + (f"; the file holds {other} instead, which are not surfaces" if other else ""))
    if not (np.diff(offsets, prepend=0) == 3).all() or len(conn) != 3 * len(offsets):
        sizes = np.unique(np.diff(offsets.astype(np.int64), prepend=0))
        raise ValueError(f"{url}: polygons of {sizes.tolist()[:SHOWN]} points; this snippet fills surfaces made of "
                         "triangles only")
    tri = conn.astype(np.int64).reshape(-1, 3)
    if tri.min() < 0 or tri.max() >= n:
        raise ValueError(f"{url}: polygon point numbers {tri.min()}..{tri.max()} for {n} points")
    if not isinstance(id_array, str) or not id_array:
        raise ValueError(f"{url}: params.id_array is required: the name of the array that numbers the cell each "
                         f"triangle belongs to. The file offers: {_offers(vtp, tri)}")
    section = next((s for s in ("CellData", "PointData") if (s, id_array) in vtp.arrays), None)
    if section is None:
        raise ValueError(f"{url}: params.id_array {id_array!r} is not an array of the file. It offers: "
                         f"{_offers(vtp, tri)}")
    a = vtp.arrays[(section, id_array)]
    if int(a.get("NumberOfComponents", 1)) != 1 or VTK_TYPE.get(a.get("type"), "f")[0] == "f":
        raise ValueError(f"{url}: params.id_array {id_array!r} is {a.get('type')} with "
                         f"{a.get('NumberOfComponents', 1)} component(s), not one whole number per triangle. The file "
                         f"offers: {_offers(vtp, tri)}")
    ids = _triangle_ids(vtp, section, id_array, tri)
    if ids.min() < 0:
        raise ValueError(f"{url}: params.id_array {id_array!r} has negative values ({ids.min()}), so it does not "
                         f"number cells. The file offers: {_offers(vtp, tri)}")
    bad = _closed(tri, ids)
    if len(bad):
        raise ValueError(f"{url}: with params.id_array {id_array!r} the triangles of {len(bad)} value(s) "
                         f"({bad[:SHOWN].tolist()}) do not form closed surfaces, so they enclose no volume to fill. "
                         f"The file offers: {_offers(vtp, tri)}")
    return pts.astype(np.float64), tri, ids


def _open(io: IO, url: str) -> tuple[object, bytes]:
    """A file as tifffile and bytes.find can read it, and its first bytes."""
    try:
        f = io.open(url)
        return f, f.read(64)
    except NeedsFetch:          # a deflated zip member, a server without Range: stage the whole file
        path = io.fetch(url)
        with open(path, "rb") as f:
            return path, f.read(64)


def _grid(source: object, url: str, given: object) -> tuple[tuple[int, int, int], dict[str, float]]:
    """((pages, rows, columns), voxel size in nm) of a TIFF stack; `given` is params.voxel_size_nm."""
    if hasattr(source, "seek"):
        source.seek(0)
    with tifffile.TiffFile(source) as tif:
        s = tif.series[0]
        sizes = {}
        for letter, n in zip(s.axes, s.shape):
            a = TIFF_AXIS.get(letter)
            if a in sizes or (a is None and n > 1) or (letter == "S" and n > 1):
                raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} are not a grey stack with one "
                                 "z, y and x axis (time and channel axes are passed over)")
            if a is not None:
                sizes[a] = int(n)
        if not {"z", "y", "x"} <= set(sizes):
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} have no z axis: a mesh is filled "
                             "on a zyx stack")
        said: dict[str, float] = {}
        meta = tif.imagej_metadata or {}
        if tif.is_imagej and meta.get("unit") in UNIT_NM:
            scale, tags = UNIT_NM[meta["unit"]], tif.pages[0].tags
            for a, tag in (("y", "YResolution"), ("x", "XResolution")):
                num, den = tags[tag].value if tag in tags else (0, 0)
                if num and den:
                    said[a] = den / num * scale
            if meta.get("spacing"):
                said["z"] = float(meta["spacing"]) * scale
        says = (f"ImageJ unit {meta.get('unit')!r}, spacing {meta.get('spacing')!r}, "
                f"{ {a: round(v, 3) for a, v in said.items()} } nm") if tif.is_imagej else "no ImageJ metadata"
    if given is None:
        if set(said) != {"z", "y", "x"}:
            raise ValueError(f"{url}: the TIFF does not state its voxel size on z, y and x ({says}), and mesh "
                             "coordinates are metres: set params.voxel_size_nm to [z, y, x] in nm, from the "
                             "dataset's description (with a reason in the binding)")
        voxel = said
    else:
        ok = isinstance(given, (list, tuple)) and len(given) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float("inf") for v in given)
        if not ok:
            raise ValueError(f"params.voxel_size_nm {given!r} must be three positive numbers [z, y, x] in nm; the "
                             f"TIFF says: {says}")
        voxel = dict(zip("zyx", (float(v) for v in given)))
    return (sizes["z"], sizes["y"], sizes["x"]), voxel


class _Cells:
    axes = "zyx"
    access = "plane"            # everything is read at open: a plane costs no bytes

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float], pts: np.ndarray, tri: np.ndarray,
                 ids: np.ndarray, url: str):
        self.shape, self.voxel_size_nm = shape, voxel
        self.dtype = np.dtype(np.uint16 if int(ids.max()) + 1 <= 65535 else np.uint32)
        if int(ids.max()) + 1 > 0xFFFFFFFF:
            raise ValueError(f"{url}: ids up to {ids.max()} do not fit a uint32 label")
        # continuous voxel coordinates: voxel i covers [i, i + 1) and its centre is i + 0.5
        p = pts * 1e9 / np.array([voxel["x"], voxel["y"], voxel["z"]])
        lo, hi = p.min(axis=0), p.max(axis=0)
        size = np.array(shape[::-1], dtype=float)
        inside = np.clip(np.minimum(hi, size) - np.maximum(lo, 0), 0, None)
        if (inside < 0.5 * (hi - lo)).any():        # a mesh mostly outside is in other units or of another image
            raise ValueError(
                f"{url}: the mesh spans x {lo[0]:.1f}..{hi[0]:.1f}, y {lo[1]:.1f}..{hi[1]:.1f}, z {lo[2]:.1f}.."
                f"{hi[2]:.1f} voxels (coordinates in metres x 1e9 / voxel size {voxel} nm) and the grid is x 0.."
                f"{shape[2]}, y 0..{shape[1]}, z 0..{shape[0]}: less than half of the mesh is on the grid on some "
                "axis, so this is not the image the cells were segmented in, or the voxel size is wrong")
        order = np.argsort(ids, kind="stable")      # triangles grouped by id, ids rising
        self._tri = p[tri[order]]                   # (m, 3 corners, xyz)
        self._ids = ids[order]
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)

    def _plane(self, k: int, ys: range, xs: range) -> np.ndarray:
        """The ids on plane k, in the window of rows ys and columns xs (both step 1)."""
        out = np.zeros((len(ys), len(xs)), dtype=self.dtype)
        zc = k + 0.5
        cut = np.flatnonzero((self._zlo < zc) & (self._zhi >= zc))
        if not len(cut) or not out.size:
            return out
        t, ids = self._tri[cut], self._ids[cut]
        above = t[:, :, 2] >= zc                                    # a corner on the plane counts as above it
        # each cut triangle has one corner alone on its side: the two edges from it cross the plane
        alone = np.where(above.sum(axis=1) == 1, np.argmax(above, axis=1), np.argmin(above, axis=1))
        rows_ = np.arange(len(t))
        ends = []
        for step in (1, 2):
            a, b = t[rows_, alone], t[rows_, (alone + step) % 3]
            swap = a[:, 2] > b[:, 2]                                # always from the lower corner to the upper, so
            lo = np.where(swap[:, None], b, a)                      # that the two triangles of an edge get the
            hi = np.where(swap[:, None], a, b)                      # same point
            f = (zc - lo[:, 2]) / (hi[:, 2] - lo[:, 2])
            ends.append(lo[:, :2] + f[:, None] * (hi[:, :2] - lo[:, :2]))
        p, q = ends                                                 # the outline's segments, as (x, y)
        swap = p[:, 1] > q[:, 1]
        lo, hi = np.where(swap[:, None], q, p), np.where(swap[:, None], p, q)
        # the segment crosses the centre line of row j (y = j + 0.5) when lo.y < j + 0.5 <= hi.y
        first = np.maximum(np.floor(lo[:, 1] - 0.5).astype(np.int64) + 1, ys.start)
        last = np.minimum(np.floor(hi[:, 1] - 0.5).astype(np.int64), ys.stop - 1)
        n = np.clip(last - first + 1, 0, None)
        seg = np.repeat(np.arange(len(n)), n)
        if not len(seg):
            return out
        j = first[seg] + (np.arange(len(seg)) - np.repeat(np.cumsum(n) - n, n))
        f = (j + 0.5 - lo[seg, 1]) / (hi[seg, 1] - lo[seg, 1])
        x = lo[seg, 0] + f * (hi[seg, 0] - lo[seg, 0])
        # the first column whose centre is at or right of the crossing, within the window (len(xs): none)
        i = np.clip(np.ceil(x - 0.5), xs.start, xs.stop).astype(np.int64) - xs.start
        owner = ids[seg]
        width = len(xs) + 1
        for value in np.unique(owner)[::-1]:            # falling, so that the lower id keeps a shared voxel
            mine = owner == value
            jj, ii = j[mine] - ys.start, i[mine]
            j0, j1, i0 = jj.min(), jj.max() + 1, ii.min()
            if i0 >= len(xs):
                continue
            w = width - i0
            flips = np.bincount((jj - j0) * w + (ii - i0), minlength=(j1 - j0) * w).reshape(j1 - j0, w)
            inside = (np.cumsum(flips, axis=1)[:, :-1] % 2).astype(bool)        # crossings to the left: odd
            out[j0:j1, i0:][inside] = value + 1
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        idx = [region.get(a, slice(None)) for a in "zyx"]
        spans = []
        for a, n, r in zip("zyx", self.shape, idx):
            if isinstance(r, slice):
                spans.append(range(n)[r])
            else:
                if not -n <= r < n:
                    raise IndexError(f"{a} index {r} out of range for {n}")
                spans.append(range(n)[r:r + 1] if r >= 0 else range(n)[n + r:n + r + 1])
        zs, ys, xs = spans
        y0, y1 = (min(ys), max(ys) + 1) if len(ys) else (0, 0)
        x0, x1 = (min(xs), max(xs) + 1) if len(xs) else (0, 0)
        out = np.zeros((len(zs), len(ys), len(xs)), dtype=self.dtype)
        if out.size:
            pick = np.ix_([y - y0 for y in ys], [x - x0 for x in xs])
            for n, k in enumerate(zs):
                out[n] = self._plane(k, range(y0, y1), range(x0, x1))[pick]
        return out[tuple(slice(None) if isinstance(r, slice) else 0 for r in idx)]


def open_array(src: Source, io: IO) -> Array:
    unknown = set(src.params) - {"id_array", "voxel_size_nm"}
    if unknown:
        raise ValueError(f"unknown params {sorted(unknown)}; this snippet takes id_array and voxel_size_nm")
    tiffs, meshes, read = [], [], []
    for url in src.urls:
        source, head = _open(io, url)
        if head[:4] in TIFF_MAGIC:
            tiffs.append((url, source))
            read.append(f"{url}: a TIFF")
        elif b"<VTKFile" in head or head.lstrip()[:5] == b"<?xml":
            meshes.append((url, source))
            read.append(f"{url}: XML")
        else:
            read.append(f"{url}: neither a TIFF nor VTK XML (first bytes {head[:8]!r})")
    if len(tiffs) != 1 or len(meshes) != 1 or len(read) != 2:
        raise ValueError("urls must be exactly one TIFF stack (the grid) and one .vtp mesh file, in any order; got "
                         + "; ".join(read))
    shape, voxel = _grid(tiffs[0][1], tiffs[0][0], src.params.get("voxel_size_nm"))
    url, source = meshes[0]
    if hasattr(source, "seek"):
        source.seek(0)
        data = source.read(VTP_MAX + 1)
    else:
        with open(source, "rb") as f:
            data = f.read(VTP_MAX + 1)
    if len(data) > VTP_MAX:
        raise ValueError(f"{url}: over {VTP_MAX} bytes; not a mesh file this snippet holds in memory")
    pts, tri, ids = _mesh(_Vtp(data, url), src.params.get("id_array"))
    return _Cells(shape, voxel, pts, tri, ids, url)
