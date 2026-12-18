"""One Zeiss CZI (ZISRAW) confocal z-stack that is a member of a zip (`<zip url>::<member>.czi`), as `czyx`, or
one channel of it as `zyx`.

No CZI library is on the harness allowlist, so the container is parsed here: file header -> subblock directory
-> one uncompressed grey subblock per (channel, z) -> the metadata XML for the voxel size and the channel names.

The directory and the XML lie behind the pixels, at the file's end, and a Deflate stream has no way in but from
its start. A deflated member is therefore staged whole with `io.fetch`, which inflates it and checks its CRC
(access `file`); a stored member, or a CZI at a plain URL, is read by byte range (access `plane`). Either way
`read` takes from the file the rows it is asked for of the planes it is asked for."""
import struct
from typing import BinaryIO, NamedTuple
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SEGMENT = 32                    # every ZISRAW segment starts with: 16-byte id, int64 allocated, int64 used
FILL = 256                      # a subblock's sizes and its copy of the directory entry are filled to this
PIXEL_TYPES = {0: "u1", 1: "<u2", 2: "<f4"}                     # Gray8, Gray16, Gray32Float
PIXEL_NAMES = {0: "Gray8", 1: "Gray16", 2: "Gray32Float", 3: "Bgr24", 4: "Bgr48", 8: "Bgr96Float", 9: "Bgra32",
               10: "Gray64ComplexFloat", 11: "Bgr192ComplexFloat", 12: "Gray32", 13: "Gray64"}
COMPRESSIONS = {0: "uncompressed", 1: "JPEG", 2: "LZW", 4: "JPEG XR", 5: "zstd0", 6: "zstd1"}
APPLEDOUBLE = b"\x00\x05\x16\x07"      # what macOS's zip writes beside each file, as __MACOSX/._<name>


class _Entry(NamedTuple):
    """A subblock's directory entry (DirectoryEntryDV)."""
    pixel: int
    position: int
    part: int
    compression: int
    dims: dict[str, tuple[int, int, int]]      # dimension letter -> (start, size, stored size)


def _segment(fh: BinaryIO, pos: int, want: bytes, n: int) -> tuple[bytes, int]:
    """(the first `n` data bytes, the allocated size) of the segment at `pos`, whose id must be `want`."""
    fh.seek(pos)
    head = fh.read(SEGMENT + n)
    sid = head[:16].rstrip(b"\0")
    if sid != want or len(head) < SEGMENT + n:
        raise ValueError(f"CZI: expected segment {want.decode()} at byte {pos}, found {sid!r} "
                         f"({len(head)} of {SEGMENT + n} bytes)")
    return head[SEGMENT:], struct.unpack_from("<q", head, 16)[0]


def _entry(buf: bytes, p: int) -> tuple[_Entry, int]:
    """One DirectoryEntryDV at buf[p:]: (entry, its length in bytes)."""
    if buf[p:p + 2] != b"DV" or len(buf) < p + 32:
        raise ValueError(f"CZI: subblock directory entry has schema {buf[p:p + 2]!r}, only 'DV' is read")
    pixel, position, part, compression = struct.unpack_from("<iqii", buf, p + 2)
    (count,) = struct.unpack_from("<i", buf, p + 28)
    if not 0 <= count <= (len(buf) - p - 32) // 20:
        raise ValueError(f"CZI: a subblock directory entry of {count} dimensions runs past the directory's end")
    dims = {}
    for j in range(count):          # DimensionEntryDV1: char[4] name, int32 start, size, float32, int32 stored
        name, start, size, _, stored = struct.unpack_from("<4siifi", buf, p + 32 + 20 * j)
        dims[name.rstrip(b"\0").decode("ascii", "replace")] = (start, size, stored)
    return _Entry(pixel, position, part, compression, dims), 32 + 20 * count


def _picks(n: int, key: int | slice) -> np.ndarray:
    """The indices along an axis of length n that a region's key selects: 0-d for an int, 1-d for a slice."""
    return np.arange(n)[key]


class _Stack:
    """A CZI z-stack: one uncompressed grey full-resolution subblock per (channel, z)."""

    def __init__(self, fh: BinaryIO, ranged: bool, channel: int | None):
        self._fh = fh
        self.access = "plane" if ranged else "file"
        head, _ = _segment(fh, 0, b"ZISRAWFILE", 80)
        major, _ = struct.unpack_from("<ii", head, 0)
        part, directory, metadata = struct.unpack_from("<iqq", head, 48)
        if major != 1 or part != 0 or directory <= 0:
            raise ValueError(f"CZI: file header has major version {major}, file part {part}, directory at "
                             f"{directory}; only a single-part version 1 file with a subblock directory is read")
        head, allocated = _segment(fh, directory, b"ZISRAWDIRECTORY", 128)
        (count,) = struct.unpack_from("<i", head, 0)
        if count <= 0 or allocated < 128 + 32 * count:
            raise ValueError(f"CZI: the subblock directory names {count} subblocks in {allocated} bytes")
        buf = fh.read(allocated - 128)              # the handle is just past the directory's 128-byte head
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

    def __del__(self) -> None:          # the harness never closes arrays; the handle goes with the array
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
                                 f"{sorted(str(names.get(v, v)) for v in values)}; one is read")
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
                if len(starts) != 1 or len(sizes) != 1 or sizes[0] <= 0:
                    raise ValueError(f"CZI: the subblocks differ along {d} (starts {starts[:8]}, sizes {sizes[:8]}): "
                                     "the tiles of a mosaic are not read, one subblock is one whole plane")
            elif sizes != [1]:
                raise ValueError(f"CZI: a subblock spans {sizes[-1]} positions of dimension {d}; one 2D plane "
                                 "per subblock is read")
            elif d not in "CZ" and len(starts) != 1:
                raise ValueError(f"CZI: the subblocks span {len(starts)} positions of dimension {d} "
                                 f"({starts[0]} to {starts[-1]}); this snippet reads one stack: one scene, one "
                                 "time point, no mosaic tiles (X, Y, C and Z only)")
        keys = [(e.dims.get("C", (0,))[0], e.dims.get("Z", (0,))[0]) for e in full]
        self._cs, self._zs = sorted({c for c, _ in keys}), sorted({z for _, z in keys})
        if len(set(keys)) != len(keys) or len(keys) != len(self._cs) * len(self._zs):
            raise ValueError(f"CZI: {len(keys)} full-resolution subblocks for {len(self._cs)} channels x "
                             f"{len(self._zs)} z planes: not one plane per (channel, z)")
        self._entries = dict(zip(keys, full))
        self._plane = (first.dims["Y"][1], first.dims["X"][1])
        self.dtype = np.dtype(PIXEL_TYPES[first.pixel])

    def _xml(self, pos: int) -> ElementTree.Element | None:
        head, _ = _segment(self._fh, pos, b"ZISRAWMETADATA", 256)
        (size,) = struct.unpack_from("<i", head, 0)
        try:
            return ElementTree.fromstring(self._fh.read(size))
        except ElementTree.ParseError:
            return None

    def _offset(self, key: tuple[int, int]) -> int:
        """The byte of a plane's first pixel. SubBlock segment: int32 metadata size, int32 attachment size, int64
        data size, its own copy of the directory entry, filled to 256 bytes; then metadata, then the pixels."""
        if key not in self._data:
            e = self._entries[key]
            sub, _ = _segment(self._fh, e.position, b"ZISRAWSUBBLOCK", FILL)
            meta_size, _, data_size = struct.unpack_from("<iiq", sub, 0)
            (count,) = struct.unpack_from("<i", sub, 16 + 28)
            if 0 <= count and 16 + 32 + 20 * count > FILL:      # more than ten dimensions run past the fill
                sub, _ = _segment(self._fh, e.position, b"ZISRAWSUBBLOCK", 16 + 32 + 20 * count)
            own, n = _entry(sub, 16)
            if (own.pixel, own.compression, own.dims) != (e.pixel, e.compression, e.dims):
                raise ValueError(f"CZI: the subblock at byte {e.position} differs from its directory entry")
            ny, nx = self._plane
            if meta_size < 0 or data_size != ny * nx * self.dtype.itemsize:
                raise ValueError(f"CZI: the subblock at byte {e.position} holds {data_size} bytes after "
                                 f"{meta_size} of metadata, not {ny}x{nx} {self.dtype.name} pixels")
            self._data[key] = e.position + SEGMENT + max(FILL, 16 + n) + meta_size
        return self._data[key]

    def _rows(self, data: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """Rows `ys`, columns `xs` of the plane whose pixels start at byte `data`: one read, the rows from the
        first to the last asked for at full width."""
        nx, item = self._plane[1], self.dtype.itemsize
        lo, hi = int(ys.min()), int(ys.max()) + 1
        self._fh.seek(data + lo * nx * item)
        raw = self._fh.read((hi - lo) * nx * item)
        if len(raw) != (hi - lo) * nx * item:
            raise ValueError(f"CZI: rows {lo} to {hi} of the plane at byte {data} read back short "
                             f"({len(raw)} of {(hi - lo) * nx * item} bytes)")
        return np.frombuffer(raw, self.dtype).reshape(hi - lo, nx)[ys - lo][:, xs]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if not set(region) <= set(self.axes):
            raise ValueError(f"region names {sorted(set(region) - set(self.axes))}; this array's axes are "
                             f"{self.axes!r}")
        ny, nx = self._plane
        c = _picks(len(self._cs), region.get("c", slice(None))) if self._channel is None else np.int64(self._channel)
        z = _picks(len(self._zs), region.get("z", slice(None)))
        ys, xs = (_picks(n, region.get(a, slice(None))) for n, a in ((ny, "y"), (nx, "x")))
        out = np.empty((c.size, z.size, ys.size, xs.size), self.dtype)
        if out.size:
            for i, ci in enumerate(np.atleast_1d(c)):
                for j, zi in enumerate(np.atleast_1d(z)):
                    data = self._offset((self._cs[ci], self._zs[zi]))
                    out[i, j] = self._rows(data, np.atleast_1d(ys), np.atleast_1d(xs))
        # an axis indexed by an int is dropped, as numpy drops it; a fixed channel is such an axis
        return out.reshape([n for n, key in zip(out.shape, (c, z, ys, xs)) if key.ndim])


def _scaling(root: ElementTree.Element | None) -> dict[str, float] | None:
    """Metadata/Scaling/Items/Distance[@Id=X|Y|Z]/Value, which CZI gives in metres, as nm for the axes the file
    states; None when it states none."""
    out = {}
    for d in (root.findall("./Metadata/Scaling/Items/Distance") if root is not None else []):
        axis, value = (d.get("Id") or "").lower(), d.findtext("Value")
        try:
            if axis in ("z", "y", "x") and value and 0 < float(value) < float("inf"):
                out[axis] = float(value) * 1e9
        except ValueError:
            pass
    return out or None


def _nm(text: str | None) -> str | None:
    """A wavelength, or a range of them as `low-high`, in whole nm; None for anything else."""
    try:
        return "-".join(f"{float(v):.0f}" for v in text.split("-")) + " nm" if text else None
    except ValueError:
        return None


def _channel_names(root: ElementTree.Element | None, n: int) -> list[str]:
    """What the file says of each channel, in the subblocks' C order (the order of
    Metadata/Information/Image/Dimensions/Channels): its name, fluorophore, excitation wavelength and detection
    range."""
    found = root.findall("./Metadata/Information/Image/Dimensions/Channels/Channel") if root is not None else []
    names = []
    for ch in found[:n]:
        text = (ch.get("Name") or "unnamed")[:60]
        said = [(ch.findtext("Fluor") or "")[:40] or None,
                *(f"{k} {v}" for k, v in (("excitation", _nm(ch.findtext("ExcitationWavelength"))),
                                          ("detection", _nm(ch.findtext("DetectionWavelength/Ranges")))) if v)]
        said = [s for s in said if s]
        names.append(f"{text} ({', '.join(said)})" if said else text)
    return names + ["unnamed"] * (n - len(names))


def open_array(src: Source, io: IO) -> Array:
    channel = src.params.get("channel")
    if channel is not None and (isinstance(channel, bool) or not isinstance(channel, int)):
        raise ValueError(f"params.channel must be an integer channel index, got {channel!r}")
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one CZI per array, one url (`<zip url>::<member>.czi`); got "
                         f"{len(src.urls)}. A zip of several stacks is one raw entry per member")
    url = src.urls[0]
    try:
        fh, ranged = io.open(url), True
    except NeedsFetch:      # a deflated member (or a server without Range): staged whole, inflated and CRC-checked
        fh, ranged = open(io.fetch(url), "rb"), False
    magic = fh.read(10)
    if magic != b"ZISRAWFILE":
        fh.close()
        what = ("an AppleDouble file, the macOS metadata a zip keeps as __MACOSX/._<name> beside the member "
                "that is the image") if magic[:4] == APPLEDOUBLE else "not a CZI (ZISRAWFILE)"
        raise ValueError(f"{url} starts with {magic!r}: {what}")
    return _Stack(fh, ranged, channel)
