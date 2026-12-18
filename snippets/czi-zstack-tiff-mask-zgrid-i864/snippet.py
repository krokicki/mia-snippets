"""One Zeiss CZI (ZISRAW) z-stack at a plain URL, read by byte range as `czyx` (or one channel as `zyx`); or,
given that CZI and the multi-page integer TIFF that segments it, the TIFF placed on the CZI's z planes.

No CZI library is on the harness allowlist, so the container is parsed here: file header -> subblock directory
(at the file's end) -> one uncompressed grey subblock per (channel, z). A plane's pixels are a plain little-endian
block, so `read` asks for the rows it needs of the planes it needs and nothing else.

The label form exists for a mask that has the stack's y and x but another number of z planes, because it was
made on a copy of the stack resampled along z to the xy pixel size (38 planes of 500 nm -> 55 planes of 346 nm).
Raw plane z takes the mask page that holds its centre, floor((z + 0.5) * pages / planes): whole pages, nothing
interpolated. The count of pages is checked against the CZI's own scaling before anything is placed."""
import struct
from typing import BinaryIO, NamedTuple
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SEGMENT = 32                    # every ZISRAW segment starts with: 16-byte id, int64 allocated, int64 used
PIXEL_TYPES = {0: "u1", 1: "<u2", 2: "<f4"}                     # Gray8, Gray16, Gray32Float
PIXEL_NAMES = {0: "Gray8", 1: "Gray16", 2: "Gray32Float", 3: "Bgr24", 4: "Bgr48", 8: "Bgr96Float", 9: "Bgra32",
               10: "Gray64ComplexFloat", 11: "Bgr192ComplexFloat", 12: "Gray32", 13: "Gray64"}
COMPRESSIONS = {0: "uncompressed", 1: "JPEG", 2: "LZW", 4: "JPEG XR", 5: "zstd0", 6: "zstd1"}
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")


class _Entry(NamedTuple):
    """A subblock's directory entry (DirectoryEntryDV)."""
    pixel: int
    position: int
    part: int
    compression: int
    dims: dict[str, tuple[int, int, int]]      # dimension letter -> (start, size, stored size)


def _segment(fh: BinaryIO, pos: int, want: bytes, n: int) -> bytes:
    """The first `n` data bytes of the segment at `pos`, whose id must be `want`."""
    fh.seek(pos)
    head = fh.read(SEGMENT + n)
    sid = head[:16].rstrip(b"\0")
    if sid != want or len(head) < SEGMENT + n:
        raise ValueError(f"CZI: expected segment {want.decode()} at byte {pos}, found {sid!r} "
                         f"({len(head)} of {SEGMENT + n} bytes)")
    return head[SEGMENT:]


def _entry(buf: bytes, p: int) -> tuple[_Entry, int]:
    """One DirectoryEntryDV at buf[p:]: (entry, its length in bytes)."""
    if buf[p:p + 2] != b"DV":
        raise ValueError(f"CZI: subblock directory entry has schema {buf[p:p + 2]!r}, only 'DV' is read")
    pixel, position, part, compression = struct.unpack_from("<iqii", buf, p + 2)
    (count,) = struct.unpack_from("<i", buf, p + 28)
    dims = {}
    for j in range(count):          # DimensionEntryDV1: char[4] name, int32 start, size, float32, int32 stored
        name, start, size, _, stored = struct.unpack_from("<4siifi", buf, p + 32 + 20 * j)
        dims[name.rstrip(b"\0").decode("ascii")] = (start, size, stored)
    return _Entry(pixel, position, part, compression, dims), 32 + 20 * count


def _picks(n: int, key: int | slice) -> np.ndarray:
    """The indices along an axis of length n that a region's key selects: 0-d for an int, 1-d for a slice."""
    return np.arange(n)[key]


def _rows(fh: BinaryIO, data: int, shape: tuple[int, int], dtype: np.dtype, ys: np.ndarray,
          xs: np.ndarray) -> np.ndarray:
    """Rows `ys`, columns `xs` of an uncompressed plane whose pixels start at byte `data`: one byte range, the
    rows from the first to the last asked for at full width."""
    ny, nx = shape
    if ys.size == 0 or xs.size == 0:
        return np.empty((ys.size, xs.size), dtype)
    lo, hi = int(ys.min()), int(ys.max()) + 1
    want = (hi - lo) * nx * dtype.itemsize
    fh.seek(data + lo * nx * dtype.itemsize)
    raw = fh.read(want)
    if len(raw) != want:
        raise ValueError(f"rows {lo}..{hi} of the plane at byte {data} read back short ({len(raw)} of {want} bytes)")
    return np.frombuffer(raw, dtype).reshape(hi - lo, nx)[ys - lo][:, xs]


class _Czi:
    """A CZI z-stack: one uncompressed grey full-resolution subblock per (channel, z)."""

    def __init__(self, fh: BinaryIO, ranged: bool, channel: int | None):
        self._fh = fh
        self.access = "plane" if ranged else "file"
        head = _segment(fh, 0, b"ZISRAWFILE", 80)
        major, _ = struct.unpack_from("<ii", head, 0)
        part, directory, metadata = struct.unpack_from("<iqq", head, 48)
        if major != 1 or part != 0 or directory <= 0:
            raise ValueError(f"CZI: file header has major version {major}, file part {part}, directory at "
                             f"{directory}; only a single-part version 1 file with a subblock directory is read")
        (count,) = struct.unpack_from("<i", _segment(fh, directory, b"ZISRAWDIRECTORY", 128), 0)
        fh.seek(directory + SEGMENT - 8)
        (used,) = struct.unpack("<q", fh.read(8))
        fh.seek(directory + SEGMENT + 128)
        buf = fh.read(used - 128)
        entries, p = [], 0
        for _ in range(count):
            e, n = _entry(buf, p)
            entries.append(e)
            p += n
        self._layout(entries)
        xml = self._xml(metadata) if metadata > 0 else None
        self.voxel_size_nm = _scaling(xml)
        self.channels = _channel_names(xml, len(self._cs))
        if channel is not None and not 0 <= channel < len(self._cs):
            raise ValueError(f"params.channel {channel} is not a channel of this CZI; it has {len(self._cs)}: "
                             + ", ".join(f"{i}: {name}" for i, name in enumerate(self.channels)))
        self._channel = channel
        nz, (ny, nx) = len(self._zs), self._plane
        self.axes = "czyx" if channel is None else "zyx"
        self.shape = (len(self._cs), nz, ny, nx) if channel is None else (nz, ny, nx)
        self._data: dict[tuple[int, int], int] = {}       # (C start, Z start) -> byte of the plane's first pixel

    def __del__(self):          # the harness never closes arrays; the handle goes with the array
        self._fh.close()

    def _layout(self, entries: list[_Entry]) -> None:
        """The (c, z) grid the full-resolution subblocks fill, or a ValueError naming what is not read."""
        if any(not {"X", "Y"} <= set(e.dims) for e in entries):
            raise ValueError("CZI: a subblock has no X or Y dimension")
        # a pyramid copy stores fewer pixels than the extent it covers; it is skipped, not counted
        full = [e for e in entries if all(e.dims[a][2] == e.dims[a][1] for a in "XY")]
        if not full:
            raise ValueError(f"CZI: no full-resolution subblock among {len(entries)}")
        first = full[0]
        for what, values, names in (("pixel type", {e.pixel for e in full}, PIXEL_NAMES),
                                    ("compression", {e.compression for e in full}, COMPRESSIONS)):
            if len(values) != 1:
                raise ValueError(f"CZI: the subblocks have several {what}s: "
                                 f"{sorted(str(names.get(v, v)) for v in values)}")
        if first.compression != 0:
            raise ValueError(f"CZI: the subblocks' compression is "
                             f"{COMPRESSIONS.get(first.compression, first.compression)}; only uncompressed is read")
        if first.pixel not in PIXEL_TYPES:
            raise ValueError(f"CZI: pixel type {PIXEL_NAMES.get(first.pixel, first.pixel)}; only Gray8, Gray16 "
                             "and Gray32Float are read")
        if any(e.part != 0 for e in full):
            raise ValueError("CZI: a subblock is in another file part, not in this file")
        for d in sorted({d for e in full for d in e.dims}):
            starts = sorted({e.dims[d][0] for e in full if d in e.dims})
            sizes = sorted({e.dims[d][1] for e in full if d in e.dims})
            if d in "XY":
                if len(starts) != 1 or len(sizes) != 1:
                    raise ValueError(f"CZI: the subblocks differ along {d} (starts {starts[:8]}, sizes {sizes[:8]}): "
                                     "the tiles of a mosaic are not read, one subblock is one whole plane")
            elif sizes != [1]:
                raise ValueError(f"CZI: a subblock spans {sizes[-1]} positions of dimension {d}; one 2D plane "
                                 "per subblock is read")
            elif d not in "CZ" and len(starts) != 1:
                raise ValueError(f"CZI: the subblocks span {len(starts)} positions of dimension {d}; this snippet "
                                 "reads one stack: one scene, one time point, no mosaic tiles (dimensions X, Y, "
                                 "C and Z only)")
        keys = [(e.dims.get("C", (0,))[0], e.dims.get("Z", (0,))[0]) for e in full]
        self._cs, self._zs = sorted({c for c, _ in keys}), sorted({z for _, z in keys})
        if len(set(keys)) != len(keys) or len(keys) != len(self._cs) * len(self._zs):
            raise ValueError(f"CZI: {len(keys)} full-resolution subblocks for {len(self._cs)} channels x "
                             f"{len(self._zs)} z planes: not one plane per (channel, z)")
        self._entries = dict(zip(keys, full))
        self._plane = (first.dims["Y"][1], first.dims["X"][1])
        self.dtype = np.dtype(PIXEL_TYPES[first.pixel])

    def _xml(self, pos: int) -> ElementTree.Element | None:
        (size,) = struct.unpack_from("<i", _segment(self._fh, pos, b"ZISRAWMETADATA", 256), 0)
        self._fh.seek(pos + SEGMENT + 256)
        try:
            return ElementTree.fromstring(self._fh.read(size))
        except ElementTree.ParseError:
            return None

    def _offset(self, key: tuple[int, int]) -> int:
        """The byte of a plane's first pixel. SubBlock segment: int32 metadata size, int32 attachment size, int64
        data size, its own copy of the directory entry, filled to 256 bytes; then metadata, then the pixels."""
        if key not in self._data:
            e = self._entries[key]
            sub = _segment(self._fh, e.position, b"ZISRAWSUBBLOCK", 256)
            meta_size, _, data_size = struct.unpack_from("<iiq", sub, 0)
            (count,) = struct.unpack_from("<i", sub, 16 + 28)
            if 16 + 32 + 20 * count > 256:      # an entry with more than ten dimensions runs past the fill
                sub = _segment(self._fh, e.position, b"ZISRAWSUBBLOCK", 16 + 32 + 20 * count)
            own, n = _entry(sub, 16)
            if (own.pixel, own.compression, own.dims) != (e.pixel, e.compression, e.dims):
                raise ValueError(f"CZI: the subblock at byte {e.position} differs from its directory entry")
            ny, nx = self._plane
            if data_size != ny * nx * self.dtype.itemsize:
                raise ValueError(f"CZI: the subblock at byte {e.position} holds {data_size} bytes, not "
                                 f"{ny}x{nx} {self.dtype.name} pixels")
            self._data[key] = e.position + SEGMENT + max(256, 16 + n) + meta_size
        return self._data[key]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self._plane
        c = _picks(len(self._cs), region.get("c", slice(None))) if self._channel is None else np.int64(self._channel)
        z = _picks(len(self._zs), region.get("z", slice(None)))
        ys, xs = (_picks(n, region.get(a, slice(None))) for n, a in ((ny, "y"), (nx, "x")))
        out = np.empty((c.size, z.size, ys.size, xs.size), self.dtype)
        for i, ci in enumerate(np.atleast_1d(c)):
            for j, zi in enumerate(np.atleast_1d(z)):
                data = self._offset((self._cs[ci], self._zs[zi]))
                out[i, j] = _rows(self._fh, data, self._plane, self.dtype, np.atleast_1d(ys), np.atleast_1d(xs))
        return _shaped(out, [c.ndim, z.ndim, ys.ndim, xs.ndim])


def _shaped(out: np.ndarray, kept: list[int]) -> np.ndarray:
    """`out` without the axes a region indexed by an int (numpy's rule), which are of length 1 here."""
    return out.reshape([n for n, keep in zip(out.shape, kept) if keep])


def _scaling(root: ElementTree.Element | None) -> dict[str, float] | None:
    """Metadata/Scaling/Items/Distance[@Id=X|Y|Z]/Value, which CZI gives in metres; None when one is missing."""
    out = {}
    for d in (root.findall("./Metadata/Scaling/Items/Distance") if root is not None else []):
        axis, value = (d.get("Id") or "").lower(), d.findtext("Value")
        try:
            if axis in ("z", "y", "x") and value and float(value) > 0:
                out[axis] = float(value) * 1e9
        except ValueError:
            pass
    return out if set(out) == {"z", "y", "x"} else None


def _nm(text: str | None) -> str | None:
    """A wavelength, or a range of them as `low-high`, in whole nm; None for anything else."""
    try:
        return "-".join(f"{float(v):.0f}" for v in text.split("-")) + " nm" if text else None
    except ValueError:
        return None


def _channel_names(root: ElementTree.Element | None, n: int) -> list[str]:
    """What the file says of each channel, in the subblocks' C order (the order of
    Metadata/Information/Image/Dimensions/Channels): its name, excitation wavelength and detection range."""
    found = root.findall("./Metadata/Information/Image/Dimensions/Channels/Channel") if root is not None else []
    names = []
    for ch in found[:n]:
        text = (ch.get("Name") or "unnamed")[:60]
        waves = [f"{k} {v}" for k, v in (("excitation", _nm(ch.findtext("ExcitationWavelength"))),
                                         ("detection", _nm(ch.findtext("DetectionWavelength/Ranges")))) if v]
        names.append(f"{text} ({', '.join(waves)})" if waves else text)
    return names + ["unnamed"] * (n - len(names))


class _MaskOnStack:
    """A multi-page TIFF, one page per plane, whose pages span the depth of a CZI z-stack: each of the stack's
    planes takes the page that holds its centre."""

    def __init__(self, tif: tifffile.TiffFile, fh: BinaryIO, ranged: bool, grid: _Czi):
        self._tif, self._fh = tif, fh
        tif.pages.useframes = False             # every page's own tags: its shape, dtype and offsets
        pages = [p for p in tif.pages]
        first = pages[0]
        described = (tif.imagej_metadata or {}).get("images", 1) if tif.is_imagej else 1
        if len(pages) == 1 and described != 1:      # ImageJ's own stacks over 4 GB: one IFD, the planes behind it
            raise ValueError(f"label TIFF has one page and an ImageJ description of {described} images; a stack "
                             "whose planes are not one page each is not read")
        if first.dtype is None or first.dtype.kind not in "iub":
            raise ValueError(f"label TIFF dtype is {first.dtype}; whole pages are placed, never interpolated, so "
                             "only an integer or boolean mask is read")
        if len(first.shape) != 2:
            raise ValueError(f"label TIFF pages are {first.shape} ({first.axes}); one grey 2D plane per page is read")
        for k, p in enumerate(pages):
            if p.shape != first.shape or p.dtype != first.dtype:
                raise ValueError(f"label TIFF page {k} is {p.shape} {p.dtype} and page 0 {first.shape} "
                                 f"{first.dtype}; every page must be a plane of the same size and type")
        nz, ny, nx = grid.shape[-3:]
        if tuple(first.shape) != (ny, nx):
            raise ValueError(f"label TIFF pages are {tuple(first.shape)} (y, x) and the CZI's planes {(ny, nx)}; "
                             "the mask must have the stack's y and x, only z is placed")
        self._place(len(pages), nz, grid.voxel_size_nm)
        self._pages = pages
        self._plane = (ny, nx)
        self.axes, self.shape = "zyx", (nz, ny, nx)
        self.dtype = np.dtype(first.dtype).newbyteorder("=")
        self._stored = np.dtype(first.dtype).newbyteorder(tif.byteorder)
        self.voxel_size_nm = grid.voxel_size_nm     # the array is on the CZI's grid; the TIFF states no size
        self.access = "plane" if ranged else "file"
        self._grid = grid                           # keeps the CZI's handle open as long as this array

    def __del__(self):
        self._tif.close()
        self._fh.close()

    def _place(self, pages: int, planes: int, voxel: dict[str, float] | None) -> None:
        """self._page[z]: the mask page that raw plane z takes. The pages are taken to span the stack's depth,
        which holds when there is one page per plane, or when the page count is the plane count scaled by the
        CZI's own z step over its xy pixel size (the mask of a stack resampled to isotropic voxels)."""
        if pages != planes:
            if voxel is None:
                raise ValueError(f"label TIFF has {pages} pages and the CZI {planes} z planes, and the CZI states "
                                 "no X, Y and Z scaling to explain the difference by; the mask is not placed")
            expected = sorted({planes * voxel["z"] / voxel[a] for a in "yx"})
            if not any(abs(pages - e) < 1 for e in expected):
                raise ValueError(
                    f"label TIFF has {pages} pages and the CZI {planes} z planes of {voxel['z']:.2f} nm with "
                    f"pixels of {voxel['y']:.2f} x {voxel['x']:.2f} nm: a mask made on the stack resampled to "
                    f"its xy pixel size would have {' or '.join(f'{e:.2f}' for e in expected)} pages (within "
                    "one), so these pages are not known to span the stack's depth and the mask is not placed")
        self._page = np.minimum(((np.arange(planes) + 0.5) * pages / planes).astype(np.int64), pages - 1)

    def _read_page(self, k: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        page = self._pages[k]
        if page.is_memmappable:                 # uncompressed, one run of bytes: only the rows asked for
            return _rows(self._fh, page.dataoffsets[0], self._plane, self._stored, ys, xs)
        return page.asarray()[ys][:, xs]        # a compressed page is decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z = _picks(nz, region.get("z", slice(None)))
        ys, xs = (_picks(n, region.get(a, slice(None))) for n, a in ((ny, "y"), (nx, "x")))
        out = np.empty((z.size, ys.size, xs.size), self.dtype)
        for j, zi in enumerate(np.atleast_1d(z)):
            out[j] = self._read_page(int(self._page[zi]), np.atleast_1d(ys), np.atleast_1d(xs))
        return _shaped(out, [z.ndim, ys.ndim, xs.ndim])


def _open(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(file, read by range?)"""
    try:
        return io.open(url), True
    except NeedsFetch:          # a server without Range: stage the whole file
        return open(io.fetch(url), "rb"), False


def open_array(src: Source, io: IO) -> Array:
    channel = src.params.get("channel")
    if channel is not None and (isinstance(channel, bool) or not isinstance(channel, int)):
        raise ValueError(f"params.channel must be an integer channel index, got {channel!r}")
    files: dict[str, list[tuple[BinaryIO, bool]]] = {"czi": [], "tiff": []}
    for url in src.urls:
        fh, ranged = _open(io, url)
        magic = fh.read(4)
        if magic == b"ZISR":
            files["czi"].append((fh, ranged))
        elif magic in TIFF_MAGIC:
            files["tiff"].append((fh, ranged))
        else:
            raise ValueError(f"{url} starts with {magic!r}: neither a CZI (ZISRAW) nor a TIFF")
    counts = f"{len(files['czi'])} CZI and {len(files['tiff'])} TIFF"
    if len(files["czi"]) != 1 or len(files["tiff"]) > 1:
        raise ValueError(f"this snippet reads one CZI url (the stack), or two urls, a mask TIFF and the CZI it "
                         f"segments (the mask on the stack's z planes); got {counts}")
    if not files["tiff"]:
        return _Czi(*files["czi"][0], channel)
    if channel is not None:
        raise ValueError("params.channel picks a channel of the CZI stack (one CZI url); the mask form, a TIFF "
                         "and its CZI, has no channels and takes no params")
    fh, ranged = files["tiff"][0]
    fh.seek(0)
    return _MaskOnStack(tifffile.TiffFile(fh), fh, ranged, _Czi(*files["czi"][0], None))
