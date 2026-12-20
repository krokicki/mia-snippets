"""Single-file NIfTI-1 volumes of one shape (.nii.gz or .nii) that are members of a zip which is itself a member
of a plain, uncompressed tar, laid end to end along z into one run: zyx (N * nz, ny, nx). File k holds the planes
k * nz .. (k + 1) * nz - 1, so a set of 2-D images kept one per file (nz 1) is one image a plane.

The url is the tar's own. Nothing is fetched whole: the tar's headers are walked by range reads to find where the
zip named by `zip` lies, the zip's directory is read from the end of that byte range, and each file is read from
its own bytes inside the zip when `read` asks for one of its planes. The files are the zip's members that the glob
`members` matches, ordered by the text its wildcards match (the case), digit runs as numbers.

`pair` is the `members` glob of the array this one is paired with (a label's raw, a raw's label): only the cases
that both globs match become planes, so plane i of the two arrays is the same case. `dtype` presents a file
whose values are whole numbers (a mask stored as float32 0.0/1.0) as integers: every value of a file that is
read is checked, and one that is not a whole number or that the type does not hold is an error, never rounded.

The 348-byte header is parsed here (no nibabel). `open_array` reads the tar's headers up to the zip, the zip's
directory and the start of the first file; `read` checks each file it decodes against the first (shape, dtype,
voxel size) and against the length and CRC the zip states.
"""
import io as stdio
import math
import re
import struct
import tarfile
import time
import zipfile
import zlib
from typing import BinaryIO, Callable, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nifti-tar-zip-glob-i1612"
HEADER = 348
GZIP = b"\x1f\x8b"
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
INTEGERS = ("uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "int64")   # params.dtype
UNIT_NM = {1: 1e9, 2: 1e6, 3: 1e3}      # xyzt_units & 7: m, mm, um; 0 is "unknown"
ENDINGS = (".nii.gz", ".nii")
START = 1 << 16                         # bytes of a member read at first for its header, doubled while too few
MEMBER_BYTES = 2 << 30                  # a member longer than this, packed or not, is not read: it is held whole
KEEP = 256 << 20                        # bytes of decoded files kept, the last ones read (the latest always)
SHOWN = 40                              # tar members or zip folders quoted in an error
SHOWN_FILES = 8                         # file names or cases quoted in an error
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a step that failed in transit
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names what was read and the error."""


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


def _retry(step: Callable[[], T], what: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit, on top of `io`'s own tries of each
    request. Any other error (the byte cap, a host that is not allowed, a 404, a file that is not what the array
    expects) is raised at once."""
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
        raise TransitFailure(f"{what}: {type(e).__name__}: {e} (still failing on try {len(WAITS) + 1}, "
                             f"{time.monotonic() - started:.0f} s after the first)") from e


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
        self._base, self._offset, self._length, self._pos = base, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._base.seek(self._offset + self._pos)
        data = self._base.read(end - self._pos)
        if len(data) != end - self._pos:
            raise ValueError(f"bytes {self._offset + self._pos}..{self._offset + end} of the tar read back as "
                             f"{len(data)} bytes")
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: bytearray | memoryview) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _quote(names: list[str], shown: int = SHOWN) -> str:
    return ", ".join(repr(n) for n in names[:shown]) + (f", ... ({len(names)} in all)" if len(names) > shown else "")


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _nifti(name: str) -> bool:
    return name.lower().endswith(ENDINGS)


# ---- the tar ----

def _walk(base: BinaryIO, url: str, wanted: str | None) -> dict[str, tuple[int, int]]:
    """name -> (offset of its bytes, length) of the tar's regular members, a leading ./ aside. The walk goes
    header by header and ends at the tar's end, or before it once `wanted` has been met as a member's full name:
    a tar's headers lie between its members, so those behind the one needed cost a range read each and say
    nothing that is used."""
    files: dict[str, tuple[int, int]] = {}
    try:
        with tarfile.open(fileobj=base, mode="r:") as tar:
            for m in tar:
                if not m.isreg() or m.issparse():
                    continue
                name = m.name.removeprefix("./")
                files[name] = (m.offset_data, m.size)
                if wanted is not None and name == wanted.removeprefix("./"):
                    break
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar ({e}); a tar.gz or a zip needs another snippet") from None
    return files


def _zips(files: dict[str, tuple[int, int]]) -> str:
    zips = [n for n in files if n.lower().endswith(".zip") and not _base(n).startswith("._")]
    return (f"the tar's zip members: {_quote(zips)}" if zips else
            f"the tar has no member ending in .zip; its files: {_quote(list(files))}")


def _zip_in_tar(files: dict[str, tuple[int, int]], url: str, wanted: str) -> str:
    """The tar member that `wanted` names: by its full name, or by the end of it after a /, when one member ends
    so. `files` is the whole tar's whenever the full name is not in it (`_walk`)."""
    name = wanted.removeprefix("./")
    if name in files:
        return name
    found = [n for n in files if n.endswith("/" + name)]
    if len(found) != 1:
        raise ValueError(f"params.zip {wanted!r} names {'no' if not found else 'several'} "
                         f"member{'s' if found else ''} of {url}{': ' + _quote(found) if found else ''}; "
                         f"{_zips(files)}")
    return found[0]


# ---- the zip's directory and the files chosen in it ----

def _directory(part: _Part, url: str, name: str) -> dict[str, zipfile.ZipInfo]:
    """name -> directory entry of the files of the zip `part` (a name written twice is its later entry)."""
    try:
        with zipfile.ZipFile(part) as archive:
            infos = archive.infolist()
    except zipfile.BadZipFile as e:
        raise ValueError(f"member {name!r} of {url} is not a zip file: {e}") from None
    return {i.filename: i for i in infos
            if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not _base(i.filename).startswith("._")}


def _pattern(glob: str) -> re.Pattern:
    """An fnmatch glob as a regular expression with one group per wildcard (`*`, `?`, `[...]`), so that a match
    says what each wildcard stands for. `*` also crosses `/`, as in fnmatch."""
    out, i = [], 0
    while i < len(glob):
        c = glob[i]
        i += 1
        if c == "*":
            out.append("(.*)")
        elif c == "?":
            out.append("(.)")
        elif c == "[":
            j = i + 1 if glob[i:i + 1] == "!" else i
            j = glob.find("]", j + 1 if glob[j:j + 1] == "]" else j)     # a ] right after [ or [! is a member
            if j < 0:
                out.append(r"\[")       # no closing bracket: a plain [
                continue
            body = glob[i:j].replace("\\", "\\\\").replace("[", "\\[")
            i = j + 1
            if body[:1] == "!":
                body = "^" + body[1:]
            elif body[:1] == "^":
                body = "\\" + body
            out.append(f"([{body}])")
        else:
            out.append(re.escape(c))
    try:
        return re.compile("".join(out), re.DOTALL)
    except re.error as e:
        raise ValueError(f"the glob {glob!r} is not read as an fnmatch pattern: {e}") from None


def _order(case: tuple[str, ...]) -> tuple:
    """A case's place among the others: its texts compared run by run, a run of digits as its number, so that
    `a_2` comes before `a_10` whether `.nii.gz` or `_0000.nii.gz` follows in the file's name."""
    runs = tuple((0, int(run), "") if run.isdigit() else (1, 0, run)
                 for text in case for run in [*re.split(r"(\d+)", text), "/"] if run)
    return runs, case


def _cases(names: list[str], glob: str) -> dict[tuple[str, ...], str]:
    """case -> member name of the names `glob` matches; a case is what the glob's wildcards stand for there."""
    pattern = _pattern(glob)
    return {m.groups(): n for n in names if (m := pattern.fullmatch(n)) is not None}


def _by_suffix(names: list[str]) -> str:
    """'224 .nii.gz, 1 .json; the first: a.nii.gz, b.nii.gz, c.nii.gz' for the files of one folder."""
    suffixes: dict[str, int] = {}
    for n in names:
        suffix = n[n.find(".", 1):] if "." in n[1:] else "(no suffix)"
        suffixes[suffix] = suffixes.get(suffix, 0) + 1
    return ", ".join(f"{c} {s}" for s, c in sorted(suffixes.items())) + f"; the first: {', '.join(sorted(names)[:3])}"


def _holds(entries: dict[str, zipfile.ZipInfo], name: str) -> str:
    """What the zip offers a glob: its folders, each with its files by suffix and its first names."""
    inside: dict[str, list[str]] = {}
    for n in entries:
        inside.setdefault(n[:n.rfind("/") + 1], []).append(_base(n))
    holds = [f"{folder or '(no folder)'} ({_by_suffix(files)})" for folder, files in sorted(inside.items())]
    return (f"the zip {name!r} holds {len(entries)} files in {len(inside)} folders: "
            + ("; ".join(holds[:SHOWN]) or "nothing") + ("; ..." if len(holds) > SHOWN else ""))


def _choose(entries: dict[str, zipfile.ZipInfo], name: str, members: str | None,
            pair: str | None) -> list[zipfile.ZipInfo]:
    """The zip's entries that are the files of the run, in the order of their cases: those `members` matches,
    and of them those whose case `pair` matches as well."""
    names = sorted(entries)
    rule = ("The pattern is matched against a member's whole name, folders included (fnmatch; `*` also crosses "
            "`/`), e.g. 'Task015_RPE1/imagesTr/*_0000.nii.gz'")
    if members is None:
        raise ValueError(f"params.members must be a glob over the members of the zip that chooses the NIfTI files "
                         f"of this array (the zip may hold images and labels alike), got None; "
                         f"{_holds(entries, name)}. {rule}")
    mine = _cases(names, members)
    if not mine:
        raise ValueError(f"params.members {members!r} matches no file: {_holds(entries, name)}. {rule}")
    other = [n for n in mine.values() if not _nifti(n)]
    if other:
        raise ValueError(f"params.members {members!r} matches {len(other)} files of the zip {name!r} that end in "
                         f"neither .nii.gz nor .nii: {_quote(other, SHOWN_FILES)}; every file of the run is a "
                         f"NIfTI volume. {_holds(entries, name)}")
    if pair is not None:
        theirs = _cases(names, pair)
        if not theirs:
            raise ValueError(f"params.pair {pair!r} matches no file: {_holds(entries, name)}. It is the "
                             "params.members of the array this one is paired with, a glob over the same zip")
        both = mine.keys() & theirs.keys()
        if not both:
            def show(cases: dict[tuple[str, ...], str]) -> str:
                return _quote(["/".join(c) for c in sorted(cases, key=_order)], SHOWN_FILES)

            raise ValueError(
                f"params.members {members!r} and params.pair {pair!r} match no case in common in the zip {name!r}. "
                f"A case is the text the wildcards of a glob stand for, one text per wildcard joined by / here: "
                f"members gives {len(mine)} cases ({show(mine)}), pair gives {len(theirs)} ({show(theirs)}). Both "
                "globs need their wildcards over the same part of the names, with what differs between an image's "
                "name and its label's written out: '.../imagesTr/*_0000.nii.gz' and '.../labelsTr/*.nii.gz'")
        mine = {case: mine[case] for case in both}
    chosen = [mine[case] for case in sorted(mine, key=_order)]
    for n in chosen:
        info = entries[n]
        if info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(f"member {n!r} of the zip {name!r} is encrypted or packed with method "
                             f"{info.compress_type}; stored and deflated members are read")
        if max(info.compress_size, info.file_size) > MEMBER_BYTES:
            raise ValueError(f"member {n!r} of the zip {name!r} is {info.file_size} bytes ({info.compress_size} "
                             f"packed); this snippet holds a file whole to decode it and reads members of up to "
                             f"{MEMBER_BYTES} bytes")
    return [entries[n] for n in chosen]


# ---- one NIfTI file ----

def _gunzip(data: bytes, limit: int, where: str, whole: bool) -> bytes:
    """Up to `limit` bytes of what the gzip stream `data` inflates to (several gzip members and zero padding
    between them are read). `whole` says `data` is the whole stream, so that one that ends early is an error."""
    out, got = [], 0
    try:
        while data and got < limit:
            data = data.lstrip(b"\0") if out else data      # between members: zero padding, or the next member
            if not data:
                break
            z = zlib.decompressobj(31)      # 31: a gzip member, its CRC and length checked at its end
            piece = z.decompress(data, limit - got)
            out.append(piece)
            got += len(piece)
            if not z.eof:
                if whole and got < limit:
                    raise ValueError(f"{where}: the gzip stream ends before its end marker (a truncated file)")
                break
            data = z.unused_data
    except zlib.error as e:
        raise ValueError(f"{where}: not a valid gzip stream: {e}") from None
    return b"".join(out)


class _Header:
    """What a file's first 348 bytes say: the file's shape, how its voxels are stored and what is returned."""

    def __init__(self, where: str, h: bytes, dtype: str | None):
        order = None if len(h) < HEADER else next(
            (o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            if len(h) < HEADER:
                what = f"{len(h)} bytes, too short for a NIfTI-1 header"
            elif 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0]):
                what = "NIfTI-2 is not supported"
            else:
                what = "not a NIfTI-1 file (sizeof_hdr)"
            raise ValueError(f"{where}: {what}")
        if h[344:348] != b"n+1\0":
            raise ValueError(f"{where}: magic {h[344:348]!r}, only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{where}: bad dim {dim}")
        if any(n != 1 for n in dim[4:dim[0] + 1]):
            raise ValueError(f"{where}: dim {dim} has more than x, y, z; time and vector dimensions are not read")
        if datatype not in DATATYPES:
            raise ValueError(f"{where}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self.stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self.stored.itemsize * 8:
            raise ValueError(f"{where}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{where}: bad vox_offset {vox_offset}")
        self.data = int(vox_offset)

        # NIfTI stores x fastest: the file is a C-order (z, y, x) block; a 2-D file is one plane
        self.nz, self.ny, self.nx = (dim[3] if dim[0] >= 3 else 1), dim[2], dim[1]
        self.end = self.data + self.nz * self.ny * self.nx * self.stored.itemsize

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self.scale: tuple[float, float] | None = None
        if math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{where}: scl_inter {inter} with scl_slope {slope}")
            self.scale = (slope, inter)
        native = self.stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        self.values = native if self.scale is None else np.dtype(np.float32 if small else np.float64)
        self.dtype = np.dtype(dtype) if dtype is not None else self.values

        unit = UNIT_NM.get(h[123] & 7)
        zooms = dict(zip("xyz", pixdim[1:4]))
        self.voxel_size_nm: dict[str, float] | None = None
        if unit is not None and all(math.isfinite(zooms[a]) and zooms[a] > 0 for a in "zyx"):
            # pixdim is float32: its shortest decimal (0.05, not 0.05000000074505806) times the unit
            self.voxel_size_nm = {a: float(str(np.float32(zooms[a]))) * unit for a in "zyx"}

    def layout(self) -> tuple:
        """What every file of one run has in common."""
        return (self.nz, self.ny, self.nx), self.values, self.voxel_size_nm

    def __str__(self) -> str:
        scaled = "" if self.scale is None else f" (stored {self.stored.name}, scl_slope {self.scale[0]:g})"
        return (f"zyx {[self.nz, self.ny, self.nx]} {self.values.name}{scaled}, voxel size "
                f"{self.voxel_size_nm} nm")


def _present(h: _Header, stored: np.ndarray, where: str, named: bool) -> np.ndarray:
    """A file's stored voxels as the values the header gives them, in the type the array has. With params.dtype a
    value that is not a whole number, or that the type does not hold, is an error: nothing is rounded, clipped
    or wrapped."""
    if not named:
        if h.scale is None:
            return stored.astype(h.dtype)                   # native byte order, a copy that owns its memory
        slope, inter = (h.dtype.type(v) for v in h.scale)
        return stored.astype(h.dtype) * slope + inter
    if h.scale is None:
        values = stored
    else:       # the value the NIfTI standard defines, in float64 as nibabel computes it
        values = stored.astype(np.float64) * h.scale[0] + h.scale[1]
    if values.dtype.kind == "f":
        whole = values == np.trunc(values)                  # false for NaN
        if not whole.all():
            odd = values[~whole]
            raise ValueError(
                f"{where}: {odd.size} of {values.size} values are not whole numbers (the first is "
                f"{odd.flat[0].item()!r}, the file holds {values.min().item()!r}..{values.max().item()!r}); "
                f"params.dtype presents a file as integers only when every value is one, and does not round. "
                f"Without params.dtype the file reads as the {h.values.name} it holds")
    lo, hi = values.min().item(), values.max().item()
    if not np.iinfo(h.dtype).min <= lo <= hi <= np.iinfo(h.dtype).max:
        fit = [t for t in INTEGERS if np.iinfo(t).min <= lo and hi <= np.iinfo(t).max]
        raise ValueError(f"{where}: values {lo!r}..{hi!r} do not fit params.dtype {h.dtype.name}; "
                         + (f"params.dtype can be one of {fit} for these values (of {list(INTEGERS)})" if fit
                            else f"none of {list(INTEGERS)} holds them"))
    return values.astype(h.dtype)


class _Run:
    def __init__(self, part: _Part, name: str, infos: list[zipfile.ZipInfo], dtype: str | None):
        self._part, self._name, self._infos, self._dtype = part, name, infos, dtype
        self._first = h = _Header(self._where(0), self._start(0), dtype)
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (len(infos) * h.nz, h.ny, h.nx)
        self.dtype = h.dtype
        self.voxel_size_nm = h.voxel_size_nm
        # a member is deflate or gzip from its first byte to its last: a read costs the files its planes are in.
        # A file of one plane is that plane; of a file of several, the planes of the box it shares with the file
        self.access = "plane" if h.nz == 1 else "chunk"
        self._kept: dict[int, np.ndarray] = {}      # decoded files, the last one read last

    def _where(self, k: int) -> str:
        return f"member {self._infos[k].filename!r} of the zip {self._name!r}"

    def _packed(self, k: int, n: int | None = None) -> bytes:
        """The first n bytes of member k as the zip holds them, or all of them."""
        info = self._infos[k]
        self._part.seek(info.header_offset)
        head = self._part.read(30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{self._where(k)} has no local header at byte {info.header_offset} of the zip")
        self._part.seek(info.header_offset + 30 + sum(struct.unpack("<HH", head[26:30])))
        size = info.compress_size if n is None else min(info.compress_size, n)
        packed = self._part.read(size)
        if len(packed) != size:
            raise ValueError(f"{self._where(k)}: {size} bytes read back as {len(packed)}")
        return packed

    def _start(self, k: int) -> bytes:
        """The first 348 bytes of file k's NIfTI stream, from as little of the member as gives them."""
        info, n = self._infos[k], START
        while True:
            packed = self._packed(k, n)
            if info.compress_type == zipfile.ZIP_STORED:
                data = packed
            else:
                try:
                    data = zlib.decompressobj(-15).decompress(packed, 4 * n)
                except zlib.error as e:
                    raise ValueError(f"{self._where(k)}: the member does not inflate: {e}") from None
            whole = len(packed) == info.compress_size
            h = _gunzip(data, HEADER, self._where(k), False) if data[:2] == GZIP else data[:HEADER]
            if len(h) == HEADER or whole:
                return h
            n *= 2

    def _bytes(self, k: int) -> bytes:
        """Member k whole, checked against the length and CRC of its directory entry."""
        info = self._infos[k]
        packed = self._packed(k)
        if info.compress_type == zipfile.ZIP_STORED:
            data = packed
        else:
            try:
                data = zlib.decompressobj(-15).decompress(packed, info.file_size + 1)
            except zlib.error as e:
                raise ValueError(f"{self._where(k)}: the member does not inflate: {e}") from None
        if len(data) != info.file_size:
            raise ValueError(f"{self._where(k)} is {len(data)} bytes, its directory entry says {info.file_size}")
        if zlib.crc32(data) != info.CRC:
            raise ValueError(f"{self._where(k)} has CRC {zlib.crc32(data):08x}, its directory entry says "
                             f"{info.CRC:08x}")
        return data

    def _volume(self, k: int) -> np.ndarray:
        """File k as its block (nz, ny, nx) of the values the array returns, checked against the first file."""
        where = self._where(k)
        data = self._bytes(k)
        gz = data[:2] == GZIP
        h = _Header(where, _gunzip(data, HEADER, where, True) if gz else data[:HEADER], self._dtype)
        if h.layout() != self._first.layout():
            raise ValueError(
                f"{where} is {h}, but the first file of this array, {self._infos[0].filename!r}, is {self._first}: "
                "the files of one array follow each other along z, so they have one shape, dtype and voxel size. "
                "Bind this file in another array (a narrower params.members)")
        if gz:      # one byte past the data: a stream that ends there has its own CRC and length checked
            data = _gunzip(data, h.end + 1, where, True)
        if len(data) < h.end:
            raise ValueError(f"{where}: the file ends inside the voxel data: {len(data)} bytes, its header says "
                             f"the data ends at {h.end}")
        stored = np.frombuffer(data, h.stored, h.nz * h.ny * h.nx, h.data).reshape(h.nz, h.ny, h.nx)
        return _present(h, stored, where, self._dtype is not None)

    def _file(self, k: int) -> np.ndarray:
        volume = self._kept.pop(k, None)
        if volume is None:
            volume = _retry(lambda: self._volume(k), self._where(k))
            while self._kept and sum(v.nbytes for v in self._kept.values()) + volume.nbytes > KEEP:
                del self._kept[next(iter(self._kept))]
        self._kept[k] = volume
        return volume

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index, kept = [], []
        for a, n in zip(self.axes, self.shape):
            key = region.get(a, slice(None))
            if isinstance(key, slice):
                index.append(np.arange(n)[key])
                kept.append(len(index[-1]))
            else:
                index.append(np.array([range(n)[key]]))     # IndexError when out of range, like numpy
        zs, ys, xs = index
        out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            file_of = zs // self._first.nz
            for k in np.unique(file_of).tolist():
                iz = np.flatnonzero(file_of == k)
                out[iz] = self._file(k)[np.ix_(zs[iz] - k * self._first.nz, ys, xs)]
        return out.reshape(kept)


def _open(base: BinaryIO, url: str, params: dict) -> _Run:
    wanted, members, pair, dtype = (params.get(p) for p in ("zip", "members", "pair", "dtype"))
    for param, value in (("members", members), ("pair", pair)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{param} must be a glob over the zip's members or absent, got {value!r}")
    if dtype is not None and dtype not in INTEGERS:
        raise ValueError(f"params.dtype must be one of {list(INTEGERS)} or absent (the values as the files hold "
                         f"them), got {dtype!r}")
    named = isinstance(wanted, str) and bool(wanted)
    files = _walk(base, url, wanted if named else None)
    if not named:
        raise ValueError(f"params.zip must name the zip inside {url} that holds the NIfTI files, got {wanted!r}; "
                         f"{_zips(files)}")
    name = _zip_in_tar(files, url, wanted)
    part = _Part(base, *files[name])
    return _Run(part, name, _choose(_directory(part, url, name), name, members, pair), dtype)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the NIfTI files of one zip of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url[url.find("://") + 3:]:
        raise ValueError(f"{NAME} takes the tar's plain url, with the zip inside it as params.zip and a glob over "
                         f"the zip's files as params.members, not {url!r}")

    def opened() -> _Run:
        try:
            return _open(io.open(url), url, src.params)
        except NeedsFetch:      # a server without Range: the tar has to be staged whole
            return _open(open(io.fetch(url), "rb"), url, src.params)

    return _retry(opened, url)
