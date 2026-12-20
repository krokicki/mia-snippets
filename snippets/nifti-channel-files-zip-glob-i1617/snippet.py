"""2D images stored nnU-Net style as one single-plane NIfTI-1 file per channel, `<case>_<cccc>.nii.gz` (or .nii),
cccc the channel's four digits: one case per z plane with its channel files as the c axis, zcyx (cases, channels,
ny, nx).

Each url is a file, a `<zip url>::<glob>` over a zip's members or a `<dir url>/::<glob>` over an HTTP directory
index. The files are grouped into cases by their name without `_<cccc>`; the channels are the suffixes in number
order, and every case must have all of them. The cases come in url order, then in the order of their case file
names `<case>.nii.gz`, which is the order a glob over the label files of the same cases gives.

The 348-byte header is parsed here (no nibabel). `open_array` reads the listings and the first file's header; a
read stages the channel files of the planes it asks for, one whole file each (a gzip stream cannot be read in
part, and a file is one plane), and checks each against the first file's shape and dtype.

Every step that makes requests (a listing, one file's staging and read) is tried again when it fails in transit,
on top of `io`'s own tries of each request: see WAITS.
"""
import gzip
import math
import re
import struct
import time
import zlib
from typing import Callable, TypeVar

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

HEADER = 348
GZIP = b"\x1f\x8b"
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
UNITS = {0: "unknown", 1: "m", 2: "mm", 3: "um"}        # xyzt_units & 7
UNIT_NM = {1: 1e9, 2: 1e6, 3: 1e3}
NAME = re.compile(r"(?P<case>.+)_(?P<channel>[0-9]{4})(?P<ext>\.nii(?:\.gz)?)")     # of a file name, without folders
KEEP = 64 << 20                         # bytes of decoded planes kept, the last ones read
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
    """What a file's first 348 bytes say: the plane's shape, how its pixels are stored and what is returned."""

    def __init__(self, url: str, h: bytes):
        order = None if len(h) < HEADER else next(
            (o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            if len(h) < HEADER:
                what = f"{len(h)} bytes, too short for a NIfTI-1 header"
            elif 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0]):
                what = "NIfTI-2 is not supported"
            else:
                what = f"not a NIfTI-1 file (sizeof_hdr); it starts {h[:16]!r}"
            raise ValueError(f"{url}: {what}")
        if h[344:348] != b"n+1\0":
            raise ValueError(f"{url}: magic {h[344:348]!r}, only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{url}: bad dim {dim}")
        if any(n != 1 for n in dim[3:dim[0] + 1]):
            raise ValueError(
                f"{url}: dim {list(dim[1:dim[0] + 1])} (x, y, z, ...) is more than one plane. This snippet reads "
                "channel files that are one 2D image each and gives a case one z plane; a volume per channel "
                "file is not read by it")
        if datatype not in DATATYPES:
            raise ValueError(f"{url}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self.stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self.stored.itemsize * 8:
            raise ValueError(f"{url}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{url}: bad vox_offset {vox_offset}")
        self.data = int(vox_offset)
        self.ny, self.nx = dim[2], dim[1]       # NIfTI stores x fastest: the plane is a C-order (y, x) block

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self.scale: tuple[float, float] | None = None
        if math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{url}: scl_inter {inter} with scl_slope {slope}")
            self.scale = (slope, inter)
        native = self.stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        self.dtype = native if self.scale is None else np.dtype(np.float32 if small else np.float64)

        # pixdim is float32: its shortest decimal (0.05, not 0.05000000074505806)
        self.spacing = {"y": float(str(np.float32(pixdim[2]))), "x": float(str(np.float32(pixdim[1])))}
        self.unit = h[123] & 7

    def voxel_size_nm(self) -> dict[str, float] | None:
        """The header's y and x spacing in nm, or None where it names no unit of length or no positive size."""
        if self.unit not in UNIT_NM or not all(math.isfinite(v) and v > 0 for v in self.spacing.values()):
            return None
        return {a: v * UNIT_NM[self.unit] for a, v in self.spacing.items()}

    def layout(self, with_spacing: bool) -> tuple:
        """What every file of one array has in common."""
        return (self.ny, self.nx), self.dtype, (self.spacing, self.unit) if with_spacing else None

    def __str__(self) -> str:
        scaled = "" if self.scale is None else f" (stored {self.stored.name}, scl_slope {self.scale[0]:g})"
        return (f"yx [{self.ny}, {self.nx}] {self.dtype.name}{scaled}, pixel spacing y {self.spacing['y']:g}, "
                f"x {self.spacing['x']:g} {UNITS.get(self.unit, f'(unit code {self.unit})')}")


def _load(io: IO, url: str, header_only: bool = False) -> tuple[_Header, np.ndarray | None]:
    """A file's header and its plane as stored. The file is staged whole: it is one plane, and gzip (told by its
    content, not its name) only inflates from the start."""
    path = io.fetch(url)
    with open(path, "rb") as fh:
        gz = fh.read(2) == GZIP
    try:
        with (gzip.open(path, "rb") if gz else open(path, "rb")) as fh:
            header = _Header(url, fh.read(HEADER))
            if header_only:
                return header, None
            n = header.ny * header.nx * header.stored.itemsize
            fh.seek(header.data)
            buf = fh.read(n)
    except (EOFError, gzip.BadGzipFile, zlib.error) as e:
        raise ValueError(f"{url}: the gzip stream is damaged or cut short: {e}") from e
    if len(buf) != n:
        raise ValueError(f"{url}: file ends inside the pixel data: {len(buf)} of {n} bytes after offset {header.data}")
    return header, np.frombuffer(buf, header.stored).reshape(header.ny, header.nx)


class _Cases:
    def __init__(self, io: IO, cases: list[list[str]], channels: list[str], header_voxel_size: bool):
        self._io, self._cases, self._spacing = io, cases, header_voxel_size
        first_url = cases[0][0]
        self._first, _ = _retry(lambda: _load(io, first_url, header_only=True), first_url)
        h = self._first
        self.axes = "zcyx"
        self.shape: tuple[int, ...] = (len(cases), len(channels), h.ny, h.nx)
        self.dtype = h.dtype
        self.channels = channels                    # the suffix of each c index, e.g. ["0000", "0001", "0002"]
        self.voxel_size_nm: dict[str, float] | None = None
        if header_voxel_size:
            self.voxel_size_nm = h.voxel_size_nm()
            if self.voxel_size_nm is None:
                raise ValueError(
                    f"params.voxel_size_from_header is true, but the header of {first_url} gives no pixel size: "
                    f"it says {h}. Leave the param out: the array then has no voxel size")
        self.access = "plane"                       # any box costs its plane: one whole file
        self._planes: dict[tuple[int, int], np.ndarray] = {}    # (case, channel) decoded, the last ones read last

    def _plane(self, k: int, c: int) -> np.ndarray:
        """Plane (case k, channel c) as the values the array returns."""
        plane = self._planes.pop((k, c), None)
        if plane is None:
            url = self._cases[k][c]
            h, stored = _retry(lambda: _load(self._io, url), url)
            if h.layout(self._spacing) != self._first.layout(self._spacing):
                raise ValueError(
                    f"{url} is {h}, but the first file of this array, {self._cases[0][0]}, is {self._first}: the "
                    "files of one array have one shape and dtype"
                    + (", and one pixel spacing with voxel_size_from_header" if self._spacing else "")
                    + ". Bind the cases of each size as an array of their own (a narrower glob, or their urls)")
            if h.scale is None:
                plane = stored.astype(h.dtype, copy=False)      # native byte order
            else:
                slope, inter = (h.dtype.type(v) for v in h.scale)
                plane = stored.astype(h.dtype) * slope + inter
            while self._planes and (len(self._planes) + 1) * plane.nbytes > KEEP:
                del self._planes[next(iter(self._planes))]
        self._planes[(k, c)] = plane
        return plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index, kept = [], []
        for a, n in zip(self.axes, self.shape):
            key = region.get(a, slice(None))
            if isinstance(key, slice):
                index.append(np.arange(n)[key])
                kept.append(len(index[-1]))
            else:
                index.append(np.array([range(n)[key]]))     # IndexError when out of range, like numpy
        zs, cs, ys, xs = index
        out = np.empty((len(zs), len(cs), len(ys), len(xs)), self.dtype)
        if out.size:
            for i, k in enumerate(zs.tolist()):
                for j, c in enumerate(cs.tolist()):
                    out[i, j] = self._plane(k, c)[np.ix_(ys, xs)]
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


def _some(items: list[str], n: int = 5) -> str:
    return ", ".join(items[:n]) + (f", ... ({len(items)} in all)" if len(items) > n else "")


def _name(url: str) -> str:
    """A file's name without its folders: what follows the last `/`, or the `::` of a member at its zip's root."""
    return url[max(url.rfind("/"), url.rfind("::") + 1) + 1:]


def _group(urls: list[list[str]]) -> tuple[list[list[str]], list[str]]:
    """The files as cases: each case's urls in channel order, and the channel suffixes. `urls` holds the files of
    each bound url. A file is `<case>_<cccc>.nii.gz` or `.nii`; its case is its url without `_<cccc>`, which is
    the url of the case file `<case>.nii.gz` that nnU-Net keeps a case's label under. Cases come in the order of
    the bound urls that first name them, and within one in the order of those case file names."""
    files = [u for group in urls for u in group]
    unnamed = [u for u in files if not NAME.fullmatch(_name(u))]
    if unnamed:
        raise ValueError(
            f"{len(unnamed)} of the {len(files)} files the urls name are not channel files, <case>_<cccc>.nii.gz "
            f"or .nii with cccc four digits (the channel): {_some(unnamed)}. Narrow the glob to the channel "
            "files, e.g. '<folder>/*_[0-9][0-9][0-9][0-9].nii.gz'. A file per case with no channel suffix (an "
            "nnU-Net label, <case>.nii.gz) is not this snippet's to read")
    found: dict[str, dict[str, str]] = {}       # case file url -> channel suffix -> url, in case order
    for group in urls:
        new: dict[str, dict[str, str]] = {}
        for u in group:
            m = NAME.fullmatch(_name(u))
            case = u[:len(u) - len(m["channel"]) - len(m["ext"]) - 1] + m["ext"]
            of = found[case] if case in found else new.setdefault(case, {})
            if m["channel"] in of:
                raise ValueError(f"{u} is named twice by the urls: every file is one channel of one case")
            of[m["channel"]] = u
        found.update(sorted(new.items()))
    channels = sorted({c for of in found.values() for c in of})
    partial = [f"{_name(case)} has {sorted(of)}" for case, of in found.items() if len(of) != len(channels)]
    if partial:
        counts = ", ".join(f"{c}: {sum(c in of for of in found.values())} files" for c in channels)
        raise ValueError(
            f"{len(partial)} of {len(found)} cases lack a channel file: {_some(partial)}. The urls name the "
            f"channels {channels} ({counts}), and every case of an array has every channel. Choose the channels "
            "all cases have with the glob (e.g. '*_000[01].nii.gz'), or bind the complete cases")
    return [[of[c] for c in channels] for of in found.values()], channels


def open_array(src: Source, io: IO) -> Array:
    header_voxel_size = src.params.get("voxel_size_from_header", False)
    if not isinstance(header_voxel_size, bool):
        raise ValueError(f"params.voxel_size_from_header must be true or false, got {header_voxel_size!r}")
    if not src.urls:
        raise ValueError("no urls: give channel files <case>_<cccc>.nii.gz, or <zip url>::<glob> or "
                         "<dir url>/::<glob> over the zips or folders that hold them")
    cases, channels = _group([_expand(io, url) for url in src.urls])
    return _Cases(io, cases, channels, header_voxel_size)
