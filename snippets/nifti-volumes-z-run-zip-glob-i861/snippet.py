"""A set of single-file NIfTI-1 volumes of one shape (.nii.gz or .nii), one independent volume per file, laid end
to end along z into one run: zyx (N * nz, ny, nx). File k holds the planes k * nz .. (k + 1) * nz - 1, so every
plane of the array is one whole plane of one file and no plane joins two files.

Each url is a file, a `<zip url>::<glob>` over a zip's members, a `<dir url>/::<glob>` over an HTTP directory
index, or, with `params.glob`, a text file list (one path per line, relative to the list's folder) of which `glob`
chooses the files; the files follow each other in url order, then name order. The 348-byte header is parsed here
(no nibabel). `open_array` reads the lists or indexes and the first file's header only. A gzip file cannot be read
by range: the first read that touches it stages it whole with `io.fetch` and inflates it as a stream up to the
planes asked for; an uncompressed .nii is read by row range. A read opens only the files whose planes it asks for.

Every step that makes requests (a list or an index, the first file's header, one file's staging and read) is tried
again when it fails in transit, on top of `io`'s own tries of each request: see WAITS.
"""
import gzip
import math
import struct
import time
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEADER = 348
GZIP = b"\x1f\x8b"
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
UNIT_NM = {1: 1e9, 2: 1e6, 3: 1e3}      # xyzt_units & 7: m, mm, um; 0 is "unknown"
OPEN_FILES = 8                          # files kept open, the last ones read
KEEP = 32 << 20                         # bytes of inflated planes kept per open gzip file
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a step that failed in transit
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a timeout, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx, 429 and 408 answers, and the plain OSError
    `io` raises for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit. Any other error (the byte cap, a host
    that is not allowed, a 404, a file that is not what the array expects) is raised at once. What still fails
    names `url`."""
    started = time.monotonic()
    for wait in WAITS:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
        time.sleep(wait)
    try:
        return step()
    except Exception as e:
        if not _transient(e):
            raise
        raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {len(WAITS) + 1}, "
                             f"{time.monotonic() - started:.0f} s after the first)") from e


class _Header:
    """What a file's first 348 bytes say: the file's shape, how its voxels are stored and what is returned."""

    def __init__(self, url: str, h: bytes, stored_values: bool):
        order = None if len(h) < HEADER else next(
            (o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            if len(h) < HEADER:
                what = f"{len(h)} bytes, too short for a NIfTI-1 header"
            elif 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0]):
                what = "NIfTI-2 is not supported"
            else:
                what = "not a NIfTI-1 file (sizeof_hdr)"
            if h and h.isascii() and b"\0" not in h:
                what += (f": it is text that starts {h[:120].decode('ascii')!r}. If it is a file list, set "
                         "params.glob to the paths of it that are the files, e.g. '*.nii.gz'")
            raise ValueError(f"{url}: {what}")
        if h[344:348] != b"n+1\0":
            raise ValueError(f"{url}: magic {h[344:348]!r}, only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{url}: bad dim {dim}")
        if any(n != 1 for n in dim[4:dim[0] + 1]):
            raise ValueError(f"{url}: dim {dim} has more than x, y, z; time and vector dimensions are not read")
        if datatype not in DATATYPES:
            raise ValueError(f"{url}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self.stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self.stored.itemsize * 8:
            raise ValueError(f"{url}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{url}: bad vox_offset {vox_offset}")
        self.data = int(vox_offset)

        # NIfTI stores x fastest: the file is a C-order (z, y, x) block
        self.axes = "zyx" if dim[0] >= 3 else "yx"
        self.nz, self.ny, self.nx = (dim[3] if dim[0] >= 3 else 1), dim[2], dim[1]
        self.shape: tuple[int, ...] = (self.nz, self.ny, self.nx)[-len(self.axes):]

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self.scale: tuple[float, float] | None = None
        if not stored_values and math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{url}: scl_inter {inter} with scl_slope {slope}")
            self.scale = (slope, inter)
        native = self.stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        self.dtype = native if self.scale is None else np.dtype(np.float32 if small else np.float64)

        unit = UNIT_NM.get(h[123] & 7)
        zooms = dict(zip("xyz", pixdim[1:4]))
        self.voxel_size_nm: dict[str, float] | None = None
        if unit is not None and all(math.isfinite(zooms[a]) and zooms[a] > 0 for a in self.axes):
            # pixdim is float32: its shortest decimal (0.05, not 0.05000000074505806) times the unit
            self.voxel_size_nm = {a: float(str(np.float32(zooms[a]))) * unit for a in self.axes}

    def layout(self) -> tuple:
        """What every file of one run has in common."""
        return self.shape, self.dtype, self.voxel_size_nm

    def __str__(self) -> str:
        scaled = "" if self.scale is None else f" (stored {self.stored.name}, scl_slope {self.scale[0]:g})"
        return f"{self.axes} {list(self.shape)} {self.dtype.name}{scaled}, voxel size {self.voxel_size_nm} nm"


def _peek(io: IO, url: str) -> tuple[bytes, bool, bool]:
    """The first 348 bytes of a file's NIfTI stream, whether the file is gzip (its content decides, not its name)
    and whether it is read by range. A gzip file gives its header from its first block, without being fetched."""
    try:
        fh, ranged = io.open(url), True
        gz = fh.read(2) == GZIP
    except NeedsFetch:      # no Content-Length, or a server without Range: stage the whole file
        fh, ranged = open(io.fetch(url), "rb"), False
        gz = fh.read(2) == GZIP
    with fh:
        fh.seek(0)
        return (gzip.GzipFile(fileobj=fh).read(HEADER) if gz else fh.read(HEADER)), gz, ranged


class _File:
    """One open file of the run: its header, and its voxels by plane and row."""

    def __init__(self, io: IO, url: str, stored_values: bool, expect_gzip: bool):
        self.url = url
        self._fh: BinaryIO | None = None
        if not expect_gzip:     # a plain .nii is read by range; one that turns out gzip is fetched like the others
            try:
                fh = io.open(url)
                if fh.read(2) == GZIP:
                    fh.close()
                else:
                    self._fh, self.gz, self.ranged = fh, False, True
            except NeedsFetch:
                pass
        if self._fh is None:
            path = io.fetch(url)
            with open(path, "rb") as f:
                self.gz = f.read(2) == GZIP
            self._fh, self.ranged = (gzip.open(path, "rb") if self.gz else open(path, "rb")), False
        try:
            self._fh.seek(0)
            self.header = _Header(url, self._read(HEADER), stored_values)
            h = self.header
            if not self.gz:
                end = h.data + h.nz * h.ny * h.nx * h.stored.itemsize
                if self._fh.seek(0, 2) < end:
                    raise ValueError(f"{url}: file too short: {self._fh.tell()} bytes, header says data ends at {end}")
        except BaseException:
            self.close()
            raise
        self._planes: dict[int, np.ndarray] = {}    # gzip: whole planes inflated, the last ones read last

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()

    def _read(self, n: int) -> bytes:
        try:
            return self._fh.read(n)
        except (EOFError, gzip.BadGzipFile, zlib.error) as e:
            raise ValueError(f"{self.url}: the gzip stream is damaged or cut short: {e}") from e

    def _block(self, first_row: int, n_rows: int) -> np.ndarray:
        """`n_rows` whole rows from row `first_row` of the volume (rows counted through all planes), as stored."""
        h = self.header
        row = h.nx * h.stored.itemsize
        try:
            self._fh.seek(h.data + first_row * row)     # gzip: inflates forward, or again from the start
        except (EOFError, gzip.BadGzipFile, zlib.error) as e:
            raise ValueError(f"{self.url}: the gzip stream is damaged or cut short: {e}") from e
        buf = self._read(n_rows * row)
        if len(buf) != n_rows * row:
            raise ValueError(f"{self.url}: file ends inside the voxel data")
        return np.frombuffer(buf, h.stored).reshape(n_rows, h.nx)

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of plane k, as stored. A gzip stream only runs forward, so its plane is inflated whole and
        kept: the next box is often on it. A plain file gives the rows as one byte range."""
        h = self.header
        if not self.gz or h.ny * h.nx * h.stored.itemsize > KEEP:
            return self._block(k * h.ny + lo, hi - lo)
        plane = self._planes.pop(k, None)
        if plane is None:
            plane = self._block(k * h.ny, h.ny)
            while self._planes and (len(self._planes) + 1) * plane.nbytes > KEEP:
                del self._planes[next(iter(self._planes))]
        self._planes[k] = plane
        return plane[lo:hi]

    def read(self, zs: list[int], ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """Voxels [zs, ys, xs] of this file, as the values the array returns."""
        h = self.header
        lo, hi = int(ys.min()), int(ys.max()) + 1
        out = np.empty((len(zs), len(ys), len(xs)), h.dtype)
        for i in sorted(range(len(zs)), key=zs.__getitem__):    # ascending z: the stream is not inflated twice
            picked = self._rows(zs[i], lo, hi)[np.ix_(ys - lo, xs)]
            if h.scale is None:
                out[i] = picked
            else:
                slope, inter = (h.dtype.type(v) for v in h.scale)
                out[i] = picked.astype(h.dtype) * slope + inter
        return out


class _Run:
    def __init__(self, io: IO, urls: list[str], stored_values: bool):
        self._io, self._urls, self._stored_values = io, urls, stored_values
        header, self._gz, ranged = _retry(lambda: _peek(io, urls[0]), urls[0])
        self._first = h = _Header(urls[0], header, stored_values)
        n = len(urls)
        # one file is the file itself (yx when it is 2D); several follow each other along z, nz planes each
        self.axes = h.axes if n == 1 else "zyx"
        self.shape: tuple[int, ...] = (n * h.nz, h.ny, h.nx)[-len(self.axes):]
        self.dtype = h.dtype
        self.voxel_size_nm = h.voxel_size_nm
        # a lone file that had to be staged whole is `file`; in a run a read costs the files its planes are in
        self.access = "file" if n == 1 and (self._gz or not ranged) else "chunk"
        self._open: dict[int, _File] = {}       # files open now, the last one read last

    def _file(self, k: int) -> _File:
        f = self._open.pop(k, None)
        if f is None:
            f = _File(self._io, self._urls[k], self._stored_values, self._gz)
            if f.header.layout() != self._first.layout():
                f.close()
                raise ValueError(
                    f"{f.url} is {f.header}, but the first file of this array, {self._urls[0]}, is {self._first}: "
                    "the files of one array follow each other along z, so they have one shape, dtype and voxel "
                    "size. Bind this file in another array (a narrower glob, or its own url)"
                    + ("" if self._stored_values or (f.header.scale is None) == (self._first.scale is None) else
                       ", or set stored_values: true to read every file's stored numbers without its scl_slope"))
            while len(self._open) >= OPEN_FILES:
                self._open.pop(next(iter(self._open))).close()
        self._open[k] = f
        return f

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index, kept = [], []
        for a, n in zip(self.axes, self.shape):
            key = region.get(a, slice(None))
            if isinstance(key, slice):
                index.append(np.arange(n)[key])
                kept.append(len(index[-1]))
            else:
                index.append(np.array([range(n)[key]]))     # IndexError when out of range, like numpy
        ys, xs = index[-2:]
        zs = index[0] if len(index) == 3 else np.zeros(1, int)
        out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            file_of = zs // self._first.nz
            for k in np.unique(file_of).tolist():
                iz = np.flatnonzero(file_of == k)
                own = (zs[iz] - k * self._first.nz).tolist()        # the planes asked of file k, in its own z
                # one step: the file's staging or open, the check of its header, and the read
                out[iz] = _retry(lambda: self._file(k).read(own, ys, xs), self._urls[k])
        return out.reshape(kept)


def _by_suffix(names: list[str]) -> str:
    """'300 .nii.gz, 1 .txt; the first: a.nii.gz, b.nii.gz, c.nii.gz' for the files of one folder."""
    suffixes: dict[str, int] = {}
    for n in names:
        suffix = n[n.find(".", 1):] if "." in n[1:] else "(no suffix)"
        suffixes[suffix] = suffixes.get(suffix, 0) + 1
    return ", ".join(f"{c} {s}" for s, c in sorted(suffixes.items())) + f"; the first: {', '.join(sorted(names)[:3])}"


def _expand(io: IO, url: str) -> list[str]:
    """The files a url stands for. A glob that matches nothing raises with what its zip or folder holds."""
    try:
        return _retry(lambda: io.expand(url), url)
    except ValueError as e:
        container, sep, pattern = url.partition("::")
        if not sep:
            raise
        names = _retry(lambda: io.list(container), container)
        if container.endswith("/"):     # an HTTP directory index: its own files, and its subfolders by name
            folders = [n for n in names if n.endswith("/")]
            files = [n for n in names if not n.endswith("/")]
            holds = []
            if files:
                holds.append(f"{len(files)} files ({_by_suffix(files)})")
            if folders:
                holds.append(f"{len(folders)} folders, each bound with its own url <folder url>/::<glob>: "
                             + ", ".join(folders[:40]) + (", ..." if len(folders) > 40 else ""))
            raise ValueError(f"no file of {container} matches {pattern!r} ({e}). The folder's index holds: "
                             + ("; ".join(holds) or "nothing")) from e
        inside: dict[str, list[str]] = {}       # a zip: its members by folder
        for n in names:
            if not n.endswith("/"):
                inside.setdefault(n[:n.rfind("/") + 1], []).append(n[n.rfind("/") + 1:])
        holds = [f"{f or '(no folder)'} ({_by_suffix(members)})" for f, members in sorted(inside.items())]
        raise ValueError(f"no member of {container} matches {pattern!r} (fnmatch over the whole member path; `*` "
                         f"also crosses `/`). The zip holds {sum(map(len, inside.values()))} files in "
                         f"{len(inside)} folders: " + ("; ".join(holds[:40]) or "nothing")
                         + ("; ..." if len(holds) > 40 else "")) from e


def _listed(io: IO, url: str, pattern: str) -> list[str]:
    """The files of a text file list that `pattern` matches, as urls, sorted by path. The list names one file a
    line, in its first tab-separated cell, as a path below the list's own folder (a BioStudies file list). A
    pattern that matches nothing raises with the folders the list names."""
    text = _retry(lambda: io.fetch(url).read_bytes(), url)
    if text[:2] == GZIP or b"\0" in text[:4096]:
        raise ValueError(f"{url}: params.glob is set, so every url is a text file list (one path a line, relative "
                         "to the list's folder), and this file is not text. Leave glob out to bind NIfTI files or "
                         "<zip url>::<glob> and <dir url>/::<glob> urls")
    cells = (line.split("\t")[0].strip() for line in text.decode("utf-8", "replace").splitlines())
    paths = sorted({c for c in cells if c})
    matched = [p for p in paths if fnmatchcase(p, pattern)]
    if not matched:
        folders: dict[str, list[str]] = {}
        for p in paths:
            folders.setdefault(p[:p.rfind("/") + 1], []).append(p[p.rfind("/") + 1:])
        holds = [f"{f or '(no folder)'} ({_by_suffix(names)})" for f, names in sorted(folders.items())]
        raise ValueError(f"params.glob {pattern!r} matches no path of {url} (fnmatch; `*` also crosses `/`). It "
                         f"names {len(paths)} paths in {len(folders)} folders: " + "; ".join(holds[:40])
                         + ("; ..." if len(holds) > 40 else ""))
    for p in matched:
        if p.startswith("/") or "://" in p or ".." in p.split("/"):
            raise ValueError(f"{url}: the path {p!r} is not below the list's folder")
    base = url[:url.rfind("/") + 1]
    return [base + "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in p.encode()) for p in matched]


def open_array(src: Source, io: IO) -> Array:
    stored = src.params.get("stored_values", False)
    pattern = src.params.get("glob")
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.glob must be an fnmatch pattern over the paths of a file list, got {pattern!r}")
    if not isinstance(stored, bool):
        raise ValueError(f"params.stored_values must be true or false, got {stored!r}")
    if not src.urls:
        raise ValueError("no urls: give NIfTI files, <zip url>::<glob> or <dir url>/::<glob> over the zips or folders that hold "
                         "them, or file lists with params.glob")
    urls = [u for url in src.urls for u in (_expand(io, url) if pattern is None else _listed(io, url, pattern))]
    seen: set[str] = set()
    for u in urls:
        if u in seen:
            raise ValueError(f"{u} is named twice by the urls: every file is one run of planes")
        seen.add(u)
    return _Run(io, urls, stored)
