"""One 3D NRRD volume (data attached, raw or gzip encoding) from a zip member or a plain URL, as zyx.

The NRRD header is parsed here. A stored member or a plain URL whose encoding is raw is read by range requests
(`io.open`): opening costs the header, a read the rows it asks for. A deflated member cannot be read by range, so
it is staged whole with `io.fetch` when the array is opened and read from the staged file; a gzip encoding is one
stream, staged likewise and inflated once at the first read. Values are returned as stored, in the machine's byte
order, on the stored index grid: NRRD's first axis (x) varies fastest, so sizes `nx ny nz` are shape (nz, ny, nx).

`components: true` is for a label volume painted with a few labels used over and over, so that objects which touch
differ (ITK-SNAP's six default labels over hundreds of nuclei): the array is then an instance id per connected
component of one stored value, found over the whole volume at the first read.
"""
import re
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Callable, ContextManager, Iterator

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "nrrd-zip-member-i717"

START = 1 << 16         # bytes read for the header at first
HEADER_MAX = 1 << 22    # a header that has not ended by here is not read
LISTED = 200            # member names an error lists at most

TYPES = {"i1": ("signed char", "int8", "int8_t"),
         "u1": ("uchar", "unsigned char", "uint8", "uint8_t"),
         "i2": ("short", "short int", "signed short", "signed short int", "int16", "int16_t"),
         "u2": ("ushort", "unsigned short", "unsigned short int", "uint16", "uint16_t"),
         "i4": ("int", "signed int", "int32", "int32_t"),
         "u4": ("uint", "unsigned int", "uint32", "uint32_t"),
         "i8": ("longlong", "long long", "long long int", "signed long long", "signed long long int", "int64",
                "int64_t"),
         "u8": ("ulonglong", "unsigned long long", "unsigned long long int", "uint64", "uint64_t"),
         "f4": ("float",),
         "f8": ("double",)}
DTYPE = {name: code for code, names in TYPES.items() for name in names}     # NRRD type -> numpy code
UNITS_NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0,
            "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3,
            "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6}
NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
VECTOR = re.compile(rf"\(\s*({NUMBER})\s*,\s*({NUMBER})\s*,\s*({NUMBER})\s*\)")
QUOTED = re.compile(r'"([^"]*)"')


class _Header:
    """What an NRRD header says of a 3D volume: its size, how its values are stored, its voxel size."""

    def __init__(self, text: bytes, where: str) -> None:
        fields: dict[str, str] = {}
        for line in text.decode("utf-8", "replace").splitlines()[1:]:
            if line.startswith("#") or ":=" in line.split(": ")[0]:
                continue                            # a comment or a `key:=value` pair
            name, colon, value = line.partition(":")
            if colon:
                fields[name.strip().lower()] = value.strip()
        self.fields = fields
        try:
            sizes = [int(s) for s in fields["sizes"].split()]
            dimension = int(fields["dimension"])
        except (KeyError, ValueError):
            raise ValueError(f"{where}: the NRRD header has no readable `dimension` and `sizes`") from None
        if dimension != 3 or len(sizes) != 3 or min(sizes) < 1:
            raise ValueError(f"{where}: NRRD dimension {dimension}, sizes {sizes}; {NAME} reads one 3D volume, "
                             "sizes `nx ny nz` (2 dimensions are one plane, 4 a volume with channels or a "
                             "segmentation with layers)")
        kinds = fields.get("kinds", "").lower().split()
        if any(k not in ("domain", "space", "???") for k in kinds):
            raise ValueError(f"{where}: NRRD kinds {fields['kinds']!r}: an axis that is not spatial (channels, a "
                             f"vector, a list) is not read by {NAME}")
        self.shape: tuple[int, int, int] = (sizes[2], sizes[1], sizes[0])   # NRRD's first axis (x) varies fastest
        code = DTYPE.get(" ".join(fields.get("type", "").lower().split()))
        if code is None:
            raise ValueError(f"{where}: NRRD type {fields.get('type')!r}; {NAME} reads integers of 8 to 64 bits, "
                             "float and double")
        order = {"little": "<", "big": ">"}.get(fields.get("endian", "").lower())
        if code[1] != "1" and order is None:
            raise ValueError(f"{where}: NRRD type {fields['type']!r} needs `endian: little` or `big`, got "
                             f"{fields.get('endian')!r}")
        self.stored = np.dtype(code if code[1] == "1" else f"{order}{code}")
        self.encoding = {"raw": "raw", "gzip": "gzip", "gz": "gzip"}.get(fields.get("encoding", "").lower(), "")
        if not self.encoding:
            raise ValueError(f"{where}: NRRD encoding {fields.get('encoding')!r}; {NAME} reads raw and gzip")
        for name in ("data file", "datafile", "line skip", "lineskip", "byte skip", "byteskip"):
            if fields.get(name, "0") != "0":
                raise ValueError(f"{where}: NRRD field {name!r} = {fields[name]!r} is not supported; {NAME} reads "
                                 "data that follow the header directly")
        self.count = sizes[0] * sizes[1] * sizes[2] * self.stored.itemsize      # bytes of the decoded data
        self.voxel_size_nm = self._voxel(where)

    def _voxel(self, where: str) -> dict[str, float] | None:
        """The length of each axis's step in nm, when the header states both the steps and their unit."""
        f = self.fields
        if "space directions" in f:
            vectors = VECTOR.findall(f["space directions"])
            if len(vectors) != 3:
                raise ValueError(f"{where}: space directions {f['space directions']!r} are not three vectors: an "
                                 f"axis that is not spatial (channels) is not read by {NAME}")
            steps = [sum(float(v) ** 2 for v in vector) ** 0.5 for vector in vectors]
            units = QUOTED.findall(f.get("space units", ""))
        elif "spacings" in f:
            try:
                steps = [float(v) for v in f["spacings"].split()]
            except ValueError:
                return None
            units = QUOTED.findall(f.get("units", ""))
        else:
            return None
        scale = [UNITS_NM.get(u.strip().lower()) for u in units]
        if len(steps) != 3 or len(scale) != 3 or None in scale or not all(0 < s < float("inf") for s in steps):
            return None                             # no unit named (ITK-SNAP, 3D Slicer): the steps are no size
        return {axis: float(f"{steps[k] * scale[k]:.9g}") for k, axis in enumerate("xyz")}


def _header(fh: BinaryIO, size: int, where: str) -> tuple[_Header, int]:
    """The parsed header and the offset of the data that follow its blank line."""
    fh.seek(0)
    start = fh.read(min(size, START))
    if start[:7] != b"NRRD000":
        raise ValueError(f"{where}: not an NRRD file: it starts {start[:8]!r} (a detached header's data file, an "
                         f"AppleDouble `._` file or another format is not read by {NAME})")
    while True:
        ends = [(i, i + len(sep)) for sep in (b"\n\n", b"\r\n\r\n") if (i := start.find(sep)) >= 0]
        if ends:
            end, data = min(ends)
            return _Header(start[:end], where), data
        if len(start) >= min(size, HEADER_MAX):
            raise ValueError(f"{where}: no blank line ends the NRRD header in its first {len(start)} bytes: a "
                             f"detached header (.nhdr), whose data are another file, is not read by {NAME}")
        start += fh.read(min(size, HEADER_MAX) - len(start))


class _Nrrd:
    axes = "zyx"

    def __init__(self, opener: Callable[[], ContextManager[BinaryIO]], size: int, access: str, where: str,
                 components: bool, fetch: Callable[[], Path] | None = None) -> None:
        """`opener` gives the file, by range or staged. `fetch` stages it when it is read by range so far and its
        encoding, or `components`, turns out to need the whole of it."""
        self._open, self._where, self._components = opener, where, components
        with opener() as fh:
            head, self._offset = _header(fh, size, where)
        self._head = head
        self._volume: np.ndarray | None = None
        self._path: Path | None = None
        if components and head.stored.kind not in "iu":
            raise ValueError(f"{where}: components is for label ids, and this file's type is "
                             f"{head.fields['type']!r}; leave the param out to read the values")
        if head.encoding == "raw" and size < self._offset + head.count:
            raise ValueError(f"{where}: the file is {size} bytes; its header ({head.fields['sizes']}, "
                             f"{head.fields['type']}, raw) says the data end at {self._offset + head.count}")
        if (head.encoding != "raw" or components) and fetch is not None:
            # a gzip stream is read from its start, and components are those of the volume: the whole file, once
            self._path, access = fetch(), "file"
        self.shape: tuple[int, ...] = head.shape
        self.dtype: np.dtype = np.dtype(np.uint32) if components else head.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = head.voxel_size_nm
        self.access: str = access

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = [region.get(a, slice(None)) for a in self.axes]
        single = [not isinstance(i, slice) for i in index]
        planes, rows, cols = (_indices(i, n, a) for i, n, a in zip(index, self.shape, self.axes))
        out = np.empty((len(planes), len(rows), len(cols)), self.dtype)
        if out.size and (self._components or self._head.encoding != "raw"):
            out[:] = self._whole()[np.ix_(np.asarray(planes), np.asarray(rows), np.asarray(cols))]
        elif out.size:
            ny, nx = self.shape[1:]
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = nx * self.dtype.itemsize
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            with self._file() as fh:
                for i, k in enumerate(planes):
                    fh.seek(self._offset + (k * ny + lo) * row)       # rows lo..hi of plane k: one read
                    block = fh.read((hi - lo) * row)
                    if len(block) != (hi - lo) * row:
                        raise OSError(f"{self._where}: plane {k}: got {len(block)} bytes of rows {lo}..{hi}, "
                                      f"expected {(hi - lo) * row}")
                    out[i] = np.frombuffer(block, self._head.stored).reshape(hi - lo, nx)[pick]
        return out[tuple(0 if one else slice(None) for one in single)]

    def _file(self) -> ContextManager[BinaryIO]:
        return self._path.open("rb") if self._path is not None else self._open()

    def _whole(self) -> np.ndarray:
        """The volume of a gzip encoding or of `components`, decoded once and kept."""
        if self._volume is None:
            head = self._head
            with self._file() as fh:
                fh.seek(self._offset)
                if head.encoding == "raw":
                    data = fh.read(head.count)
                else:
                    inflate = zlib.decompressobj(31)        # gzip framing
                    parts: list[bytes] = []
                    got = 0
                    while got <= head.count and not inflate.eof and (piece := fh.read(1 << 20)):
                        try:                        # never more than the header's count, whatever the stream holds
                            parts.append(inflate.decompress(piece, head.count + 1 - got))
                        except zlib.error as e:
                            raise ValueError(f"{self._where}: the data are not the gzip stream the NRRD header "
                                             f"states: {e}") from None
                        got += len(parts[-1])
                    data = b"".join(parts)
            if len(data) != head.count:
                raise ValueError(f"{self._where}: the data are {'more than ' if len(data) > head.count else ''}"
                                 f"{len(data)} bytes, not the {head.count} of a {head.stored.name} volume "
                                 f"{head.shape}")
            volume = np.frombuffer(data, head.stored).reshape(head.shape)
            self._volume = _label_components(volume) if self._components else volume
        return self._volume


def _label_components(volume: np.ndarray) -> np.ndarray:
    """An id per connected component of one nonzero value of `volume`, 0 where it is 0. Voxels are connected
    through their faces (6 neighbours in zyx). Ids are 1..n in the order of each component's first voxel, z first,
    then y, then x."""
    mask = volume != 0
    count = int(np.count_nonzero(mask))
    node = np.full(volume.shape, -1, np.int64)
    node[mask] = np.arange(count)                   # the voxels that hold a value, numbered in zyx order
    first: list[np.ndarray] = []
    second: list[np.ndarray] = []
    for axis in range(volume.ndim):                 # the pairs of neighbours along each axis with one value
        a = tuple(slice(0, -1) if k == axis else slice(None) for k in range(volume.ndim))
        b = tuple(slice(1, None) if k == axis else slice(None) for k in range(volume.ndim))
        same = mask[a] & (volume[a] == volume[b])
        first.append(node[a][same])
        second.append(node[b][same])
    left, right = np.concatenate(first), np.concatenate(second)
    parent = np.arange(count)                       # union-find: each tree's root is its lowest voxel
    while True:
        pa, pb = parent[left], parent[right]
        apart = pa != pb
        if not apart.any():
            break
        left, right, pa, pb = left[apart], right[apart], pa[apart], pb[apart]
        np.minimum.at(parent, np.maximum(pa, pb), np.minimum(pa, pb))       # the higher root joins the lower
        while True:                                 # every voxel points at its root again
            up = parent[parent]
            if np.array_equal(up, parent):
                break
            parent = up
    out = np.zeros(volume.shape, np.uint32)         # an id fits: a volume of 2**32 voxels is not held in memory
    out[mask] = np.unique(parent, return_inverse=True)[1].reshape(-1) + 1
    return out


def _indices(i: int | slice, n: int, axis: str) -> range:
    """The indices along one axis that `i` asks for: a slice as numpy takes it, an int as the one index it names."""
    if isinstance(i, slice):
        return range(n)[i]
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(n)[int(i) % n:int(i) % n + 1]


@contextmanager
def _kept(fh: BinaryIO) -> Iterator[BinaryIO]:
    """A range file stays open over its array's reads: opening a stored zip member again costs a request."""
    yield fh


def _apple(name: str) -> bool:
    """A macOS resource fork that Finder's zip adds beside each file: never data."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _nrrd_members(io: IO, zip_url: str) -> str:
    """The NRRD members of a zip, for an error: each name quoted as it is, spaces and case included."""
    names = sorted(n for n in io.list(zip_url) if n.lower().endswith(".nrrd") and not _apple(n))
    more = f", ... ({len(names)} in all; `harness list` gives every member)" if len(names) > LISTED else ""
    return ", ".join(repr(n) for n in names[:LISTED]) + more if names else "none (no member is named *.nrrd)"


def open_array(src: Source, io: IO) -> Array:
    components = src.params.get("components", False)
    if not isinstance(components, bool):
        raise ValueError(f"components must be true or false (the default: the stored values), got {components!r}")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one NRRD file per array, got {len(src.urls)} urls; bind each file as its "
                         "own array")
    url = src.urls[0]
    at = url.find("::", url.find("/", url.find("://") + 3))      # "::" in the path, as io splits a member url
    zip_url, member = (url[:at], url[at + 2:]) if at >= 0 else (url, None)
    where = url if member is None else f"{zip_url} member {member!r}"
    if member is not None and _apple(member):
        raise ValueError(f"{where} is a macOS resource fork, not data; the zip's NRRD members: "
                         f"{_nrrd_members(io, zip_url)}")
    try:
        fh = io.open(url)
    except NeedsFetch:                   # a deflated member, or a file whose server states no length
        fh = None
    except KeyError as e:
        if member is None:
            raise
        raise KeyError(f"no member {member!r} in {zip_url} ({NAME} reads one member, named in full and exactly, "
                       f"not a glob); its NRRD members: {_nrrd_members(io, zip_url)}") from e
    if fh is not None:
        try:
            return _Nrrd(lambda: _kept(fh), fh.seek(0, 2), "chunk", where, components, lambda: io.fetch(url))
        except NeedsFetch:               # a server that ignores Range
            pass
    path: Path = io.fetch(url)           # the whole file, staged once; a cache hit costs no bytes
    return _Nrrd(lambda: path.open("rb"), path.stat().st_size, "file", where, components)
