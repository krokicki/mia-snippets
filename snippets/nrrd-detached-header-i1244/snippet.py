"""One 3D NRRD volume whose header is detached (.nhdr): the header names another file that holds the data.

The header is parsed here. Its `data file` is looked for beside the header (the same folder of an HTTP host or of a
zip), unless the binding gives the data file's own URL as a second URL. A raw encoding is read by range requests:
opening costs the header and the data file's size, a read the rows it asks for of each plane. A gzip encoding is one
stream, so its file is staged whole when the array is opened and inflated once at the first read. Values are returned
as stored, in the machine's byte order, on the stored index grid: NRRD's first axis (x) varies fastest, so sizes
`nx ny nz` are shape (nz, ny, nx).
"""
import re
import zlib
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "nrrd-detached-header-i1244"

HEADER_MAX = 1 << 16    # bytes of a header file that are read: a detached header is a few hundred
BATCH = 64 << 20        # bytes asked for at once when a read spans many planes
LISTED = 100            # names an error lists at most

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
PARAM_UNITS = {"nm": 1.0, "um": 1e3, "mm": 1e6}                              # what `spacing_unit` may be, in nm
UNITS_NM = {**PARAM_UNITS, "nanometer": 1.0, "nanometers": 1.0, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3,
            "micrometer": 1e3, "micrometers": 1e3, "millimeter": 1e6, "millimeters": 1e6}
NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
VECTOR = re.compile(rf"\(\s*({NUMBER})\s*,\s*({NUMBER})\s*,\s*({NUMBER})\s*\)")
QUOTED = re.compile(r'"([^"]*)"')
SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")    # not escaped in a URL path


class _Header:
    """What a detached NRRD header says of a 3D volume: its size, how and where its values are stored, its voxel
    size."""

    def __init__(self, raw: bytes, where: str, unit: object) -> None:
        if raw[:7] != b"NRRD000":
            raise ValueError(f"{where}: not an NRRD header: it starts {raw[:8]!r}; {NAME} takes the url of a detached "
                             "header (.nhdr), alone or with the url of its data file")
        ends = [i for sep in (b"\n\n", b"\r\n\r\n") if (i := raw.find(sep)) >= 0]
        text = raw[:min(ends)] if ends else raw             # a detached header may end with the file, as these do
        fields: dict[str, str] = {}
        for line in text.decode("utf-8", "replace").splitlines()[1:]:
            name, colon, value = line.partition(":")
            if line.startswith("#") or not colon or value.startswith("="):
                continue                                    # a comment, or a `key:=value` pair
            fields["".join(name.lower().split())] = value.strip()       # `data file` and `datafile` are one field
        self.fields = fields
        self.said = "; ".join(f"{k}: {v}" for k, v in fields.items())[:600]
        if "datafile" not in fields:
            how = ("its data follow the header in the same file (an attached .nrrd)" if ends else
                   f"the header is not complete in its first {len(raw)} bytes" if len(raw) > HEADER_MAX else
                   "no data follow it either")
            raise ValueError(f"{where}: the NRRD header names no `data file`: {how}. {NAME} reads a detached header, "
                             f"whose data are another file. The header says: {self.said}")
        try:
            sizes = [int(s) for s in fields["sizes"].split()]
            dimension = int(fields["dimension"])
        except (KeyError, ValueError):
            raise ValueError(f"{where}: the NRRD header has no readable `dimension` and `sizes`: {self.said}") from None
        if dimension != 3 or len(sizes) != 3 or min(sizes) < 1:
            raise ValueError(f"{where}: NRRD dimension {dimension}, sizes {sizes}; {NAME} reads one 3D volume, "
                             "sizes `nx ny nz` (2 dimensions are one plane, 4 a volume with channels or a "
                             "segmentation with layers)")
        if any(k not in ("domain", "space", "???") for k in fields.get("kinds", "").lower().split()):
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
        self.data_file = fields["datafile"]
        words = self.data_file.split()
        if not words or words[0] == "LIST" or (len(words) >= 4 and "%" in self.data_file
                                                and all(re.fullmatch(r"[-+]?\d+", w) for w in words[1:4])):
            raise ValueError(f"{where}: `data file: {self.data_file}` spreads the data over several files (a list, or "
                             f"a numbered name with first, last and step); {NAME} reads one data file")
        try:
            self.skip = int(fields.get("byteskip", "0"))
            lines = int(fields.get("lineskip", "0"))
        except ValueError:
            self.skip, lines = 0, 1
        if lines or self.skip < -1 or (self.skip == -1 and self.encoding != "raw"):
            raise ValueError(f"{where}: `line skip: {fields.get('lineskip')}`, `byte skip: {fields.get('byteskip')}`, "
                             f"encoding {self.encoding}: {NAME} skips whole bytes at the start of the data file "
                             "(`byte skip: n`), or takes the file's end (`byte skip: -1`, raw encoding only), and "
                             "no lines")
        self.count = sizes[0] * sizes[1] * sizes[2] * self.stored.itemsize      # bytes of the decoded data
        self.voxel_size_nm = self._voxel(where, unit)

    def _voxel(self, where: str, unit: object) -> dict[str, float] | None:
        """The length of each axis's step in nm: the header's steps in the unit it names, or in `unit` (the
        param `spacing_unit`) where it names none."""
        f = self.fields
        steps: list[float] | None = None
        if "spacedirections" in f:
            vectors = VECTOR.findall(f["spacedirections"])
            if len(vectors) != 3:
                raise ValueError(f"{where}: space directions {f['spacedirections']!r} are not three vectors: an "
                                 f"axis that is not spatial (channels) is not read by {NAME}")
            steps = [sum(float(v) ** 2 for v in vector) ** 0.5 for vector in vectors]
            names = QUOTED.findall(f.get("spaceunits", ""))
            stated = f"space directions: {f['spacedirections']}; space units: {f.get('spaceunits', '(none)')}"
        else:
            try:
                steps = [float(v) for v in f["spacings"].split()]
            except (KeyError, ValueError):
                steps = None
            names = QUOTED.findall(f.get("units", ""))
            stated = f"spacings: {f.get('spacings', '(none)')}; units: {f.get('units', '(none)')}"
        if steps is not None and (len(steps) != 3 or not all(0 < s < float("inf") for s in steps)):
            steps = None
        names = [n.strip().lower() for n in names if n.strip()]
        choices = f"spacing_unit is one of {', '.join(PARAM_UNITS)}, or left out. The header says: {stated}"
        if unit is not None and (not isinstance(unit, str) or unit not in PARAM_UNITS):
            raise ValueError(f"{where}: spacing_unit {unit!r} is not a unit {NAME} knows; {choices}")
        if unit is not None and steps is None:
            raise ValueError(f"{where}: spacing_unit {unit!r} gives no voxel size, because the header states no "
                             f"three positive steps for it to be the unit of; leave it out. {choices}")
        if names:                                   # the header names its unit
            scale = [UNITS_NM.get(n) for n in names]
            if unit is not None and (len(scale) != 3 or any(s != PARAM_UNITS[unit] for s in scale)):
                raise ValueError(f"{where}: spacing_unit {unit!r} is not the unit the header names; the param is "
                                 f"for a header that names none, leave it out. {choices}")
            if steps is None or len(scale) != 3 or None in scale:
                return None                         # a unit that is no length, or not one for each axis
        elif unit is None:
            return None                             # steps without a unit are no size
        else:
            scale = [PARAM_UNITS[unit]] * 3
        return {axis: float(f"{steps[k] * scale[k]:.9g}") for k, axis in enumerate("xyz")}


class _Detached:
    axes = "zyx"

    def __init__(self, io: IO, head: _Header, url: str, where: str) -> None:
        """`url` is the data file: a plain url or a zip member. Raw data are read by range from it, unless it cannot
        be (a deflated member, a server that states no length); a gzip stream is staged whole."""
        self._io, self._head, self._url, self._where = io, head, url, where
        self._fh: BinaryIO | None = None
        self._path: Path | None = None
        self._volume: np.ndarray | None = None
        self._many = None if _member(url)[1] is not None else getattr(io, "read_many", None)
        if head.encoding == "raw":
            try:
                self._fh = io.open(url)
            except NeedsFetch:
                pass
        if self._fh is None:
            self._path = io.fetch(url)              # the whole file, staged once; a cache hit costs no bytes
        size = self._path.stat().st_size if self._path is not None else self._fh.seek(0, 2)
        self._offset = size - head.count if head.skip < 0 else head.skip
        if head.encoding == "raw" and (self._offset < 0 or size < self._offset + head.count):
            raise ValueError(f"{where}: the data file {url} is {size} bytes; the header (sizes "
                             f"{head.fields['sizes']}, type {head.fields['type']}, raw, byte skip {head.skip}) needs "
                             f"{max(head.skip, 0) + head.count}. Is it this header's data file?")
        self.shape: tuple[int, ...] = head.shape
        self.dtype: np.dtype = head.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = head.voxel_size_nm
        self.access: str = "chunk" if self._path is None else "file"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = [region.get(a, slice(None)) for a in self.axes]
        single = [not isinstance(i, slice) for i in index]
        planes, rows, cols = (_indices(i, n, a) for i, n, a in zip(index, self.shape, self.axes))
        out = np.empty((len(planes), len(rows), len(cols)), self.dtype)
        if out.size and self._head.encoding != "raw":
            out[:] = self._whole()[np.ix_(np.asarray(planes), np.asarray(rows), np.asarray(cols))]
        elif out.size:
            ny, nx = self.shape[1:]
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = nx * self.dtype.itemsize
            length = (hi - lo) * row                                    # rows lo..hi of a plane: one range
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            step = max(1, BATCH // length)
            for i in range(0, len(planes), step):                       # the planes of a box, BATCH at a time
                starts = [self._offset + (k * ny + lo) * row for k in planes[i:i + step]]
                for j, block in enumerate(self._ranges(starts, length)):
                    out[i + j] = np.frombuffer(block, self._head.stored).reshape(hi - lo, nx)[pick]
        return out[tuple(0 if one else slice(None) for one in single)]

    def _ranges(self, starts: list[int], length: int) -> list[bytes]:
        """`length` bytes of the data file from each of `starts`: at once where `io` reads many, else in turn."""
        blocks: list[bytes | None] = []
        if self._path is None:
            try:
                if self._many is not None:
                    blocks = self._many([(self._url, start, start + length) for start in starts])
                else:
                    blocks = [_at(self._fh, start, length) for start in starts]
            except NeedsFetch:                      # a server that ignores Range: the file whole, once
                self._path, self.access = self._io.fetch(self._url), "file"
        if self._path is not None:
            with self._path.open("rb") as fh:
                blocks = [_at(fh, start, length) for start in starts]
        for start, block in zip(starts, blocks):
            if block is None or len(block) != length:
                raise OSError(f"{self._where}: the data file {self._url} gave "
                              f"{'nothing' if block is None else len(block)} of the {length} bytes at {start}")
        return blocks

    def _whole(self) -> np.ndarray:
        """The volume of a gzip encoding, inflated once and kept. `byte skip` counts inflated bytes."""
        if self._volume is None:
            head = self._head
            need = head.skip + head.count
            data = bytearray(need)
            got = 0
            inflate = zlib.decompressobj(31)        # gzip framing
            with self._path.open("rb") as fh:
                while got < need and not inflate.eof and (piece := fh.read(1 << 20)):
                    try:                            # never more than the header's count, whatever the stream holds
                        part = inflate.decompress(piece, need - got)
                    except zlib.error as e:
                        raise ValueError(f"{self._where}: the data file {self._url} is not the gzip stream the "
                                         f"NRRD header states: {e}") from None
                    data[got:got + len(part)] = part
                    got += len(part)
            if got != need:
                raise ValueError(f"{self._where}: the data file {self._url} inflates to {got} bytes, fewer than "
                                 f"the {need} of a {head.stored.name} volume {head.shape} after a byte skip of "
                                 f"{head.skip}")
            self._volume = np.frombuffer(data, head.stored, offset=head.skip).reshape(head.shape)
        return self._volume


def _at(fh: BinaryIO, start: int, length: int) -> bytes:
    fh.seek(start)
    return fh.read(length)


def _indices(i: int | slice, n: int, axis: str) -> range:
    """The indices along one axis that `i` asks for: a slice as numpy takes it, an int as the one index it names."""
    if isinstance(i, slice):
        return range(n)[i]
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(n)[int(i) % n:int(i) % n + 1]


def _member(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), split at the "::" in the path as `io` splits it."""
    at = url.find("::", url.find("/", url.find("://") + 3))
    return (url[:at], url[at + 2:]) if at >= 0 else (url, None)


def _names(io: IO, zip_url: str, folder: str, headers: bool) -> str:
    """The members of a zip under `folder`, for an error, each quoted as it is: the .nhdr headers, or the others."""
    names = sorted(n for n in io.list(zip_url) if n.startswith(folder) and not n.endswith("/")
                   and n.lower().endswith(".nhdr") == headers)
    more = f", ... ({len(names)} in all; `harness list` gives every member)" if len(names) > LISTED else ""
    return ", ".join(repr(n) for n in names[:LISTED]) + more if names else "none"


def _start(io: IO, url: str) -> bytes:
    """The first bytes of a file, HEADER_MAX and one more at most: a detached header whole."""
    zip_url, member = _member(url)
    try:
        with io.open(url) as fh:
            return fh.read(HEADER_MAX + 1)
    except NeedsFetch:                              # a deflated member, a server without Range: the file whole
        with io.fetch(url).open("rb") as fh:
            return fh.read(HEADER_MAX + 1)
    except KeyError as e:
        if member is None:
            raise
        raise KeyError(f"no member {member!r} in {zip_url} ({NAME} reads one header, named in full and exactly, "
                       f"not a glob); its .nhdr members: {_names(io, zip_url, '', True)}") from e


def _beside(header_url: str, name: str, where: str) -> str:
    """The url of the data file a header names, relative to the header's own folder."""
    path = name[2:] if name.startswith("./") else name
    if (path.startswith("/") or "://" in path or re.match(r"[A-Za-z]:", path) or ".." in path.split("/")
            or not path.strip("/")):
        raise ValueError(f"{where}: `data file: {name}` is not a path below the header's folder, so {NAME} does not "
                         "know where the file is; give its url as the second url of the array, after the header's")
    zip_url, member = _member(header_url)
    if member is not None:
        return f"{zip_url}::{member[:member.rfind('/') + 1]}{path}"
    if "?" in header_url or "#" in header_url:
        raise ValueError(f"{where}: the header's url carries a query, so a file beside it has no url {NAME} can "
                         f"tell; give the url of its data file ({name!r}) as the second url of the array")
    quoted = "".join(chr(b) if b in SAFE else f"%{b:02X}" for b in path.encode("utf-8"))
    return header_url[:header_url.rfind("/") + 1] + quoted


def _is_named_header(url: str) -> bool:
    zip_url, member = _member(url)
    return (zip_url.split("?")[0] if member is None else member).lower().endswith(".nhdr")


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) not in (1, 2):
        raise ValueError(f"{NAME} reads one volume per array: the url of a detached NRRD header (.nhdr), alone or "
                         f"with the url of its data file; got {len(urls)} urls. Bind each volume as its own array")
    # the header is the url named .nhdr; under other names, the one whose file starts as an NRRD header does
    starts: dict[str, bytes] = {}
    for url in sorted(urls, key=lambda u: not _is_named_header(u)):
        starts[url] = _start(io, url)
        if starts[url][:7] == b"NRRD000":
            break
    else:
        if len(urls) == 2:
            raise ValueError(f"{NAME}: neither url is an NRRD header: " + ", ".join(
                f"{u} starts {start[:8]!r}" for u, start in starts.items()) + "; one of the two is the detached "
                "header (.nhdr), the other its data file")
    zip_url, member = _member(url)
    where = url if member is None else f"{zip_url} member {member!r}"
    head = _Header(starts[url], where, src.params.get("spacing_unit"))
    given = [u for u in urls if u != url]
    data_url = given[0] if given else _beside(url, head.data_file, where)
    try:
        return _Detached(io, head, data_url, where)
    except (HostNotAllowed, BudgetExceeded, ValueError, MemoryError):
        raise
    except Exception as e:
        if given:                                   # the binding says where the data file is
            raise
        data_zip, data_member = _member(data_url)
        if data_member is not None and isinstance(e, KeyError):
            raise KeyError(f"{where}: the header's `data file: {head.data_file}` is no member {data_member!r} of "
                           "the zip; the other members of the header's folder: "
                           f"{_names(io, data_zip, data_member[:data_member.rfind('/') + 1], False)}") from e
        raise OSError(f"{where}: the header's `data file: {head.data_file}` was looked for beside the header, at "
                      f"{data_url}, and could not be opened ({type(e).__name__}: {e}). If the file is elsewhere, give "
                      "its url as the second url of the array, after the header's") from e
