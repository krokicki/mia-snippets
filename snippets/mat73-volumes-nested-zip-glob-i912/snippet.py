"""A set of MATLAB v7.3 MAT-files (HDF5), each holding one independent 3-D volume of the same shape and dtype,
that are members of a zip which is itself a member of another zip: the url is
`<outer zip url>::<inner zip member>` and `params.member` is the name of one MAT-file in the inner zip or a glob
over its member names. The files are laid end to end along z into one run, zyx (N * nz, ny, nx): plane Z of the
array is plane Z % nz of file Z // nz (name order), so every plane is one whole plane of one file.

A stored inner zip is read by range inside the outer one: its directory once per job (the parsed directory is
shared by the arrays that name the zip), then one read per file, never the inner zip. A file is
held in memory as the zip stores it (a deflated member is inflated and checked against the directory's length
and CRC) and opened with h5py from there; `read` asks h5py for the box, so only the HDF5 chunks under it are
decoded. A deflated inner zip is staged whole with `io.fetch`.

A MATLAB variable (rows, columns, slices) is stored in HDF5 with its dimensions reversed, (slices, columns,
rows), and is presented as zyx with z = slices, y = rows, x = columns. A dataset without the MATLAB_class
attribute is taken as stored, (z, y, x).

Without `member`, or with one that names nothing, the error lists the zip's folders with their file counts and
sizes; without `key` the file's one 3-D dataset of numbers is read, and a file with several lists them."""
import io as stdio
import struct
import threading
import zipfile
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO
from weakref import WeakValueDictionary

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mat73-volumes-nested-zip-glob-i912"
GLOB_CHARS = "*?["
SHOWN = 80                  # folders, members or datasets named in an error before it is cut
SLACK = 256                 # bytes read past a member's local header as guessed: its extra field may be longer there
MEMBER_MAX = 1 << 29        # the longest member held in memory (as stored, and inflated)
KEEP = 1 << 26              # bytes of open files an array keeps (the files read last), and always the last one
MATLAB_NUMBERS = ("uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "int64", "single", "double",
                  "logical")
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}


def _quote(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _split(url: str) -> tuple[str, str]:
    """(outer url, what follows its first '::', or ''), split where `io` splits: in the path, not in an IPv6
    host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, "") if at < 0 else (url[:at], url[at + 2:])


class _Zip:
    """The zip at one url: its directory, read once, and its bytes, read a member at a time."""

    def __init__(self, url: str, io: IO) -> None:
        outer, inner = _split(url)
        if "::" in inner:
            inner, _, rest = inner.partition("::")
            raise ValueError(f"the url names the zip that holds the MAT-files, '<outer zip url>::<inner zip "
                             f"member>', and params.member names the files in it: write the url as "
                             f"{outer}::{inner} and set params.member to {rest!r}; got {url}")
        try:
            try:
                base: BinaryIO = io.open(url)
            except NeedsFetch:      # a deflated inner zip, or a server without Range: the zip whole, once
                base = open(io.fetch(url), "rb")
        except KeyError:
            if not inner:
                raise
            files = [repr(n) for n in io.list(outer) if not n.endswith("/")]
            raise ValueError(f"{outer} has no member {inner!r}; it holds: {_quote(files)}") from None
        self.url, self._base = url, base
        self._io = io           # held, so that no other `io` gets this one's place in _ZIPS while this lives
        self._lock = threading.Lock()       # the zip's bytes have one place
        # zipfile reads the end record and then the whole directory in one read; one buffer of a block serves its
        # small reads at the zip's end
        # (kept: a buffered reader that goes closes the file under it)
        self._reader = stdio.BufferedReader(base, 1 << 20) if isinstance(base, stdio.RawIOBase) else base
        try:
            self.infos: dict[str, zipfile.ZipInfo] = {
                i.filename: i for i in zipfile.ZipFile(self._reader).infolist() if not i.is_dir()}
        except zipfile.BadZipFile as e:
            base.close()
            hint = ("; it looks like one MAT-file: this snippet reads MAT-files in a zip (that may lie in another "
                    "zip), and the url names that zip" if inner.lower().endswith((".mat", ".h5", ".hdf5")) else "")
            raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the MAT-files"
                             f"{hint}") from None
        self._length = base.seek(0, 2)

    def _at(self, pos: int, n: int) -> bytes:
        self._base.seek(pos)
        parts, left = [], n
        while left:                         # a raw file may return fewer bytes than asked for
            piece = self._base.read(left)
            if not piece:
                break
            parts.append(piece)
            left -= len(piece)
        return b"".join(parts)

    def member(self, name: str) -> bytes:
        """The bytes of one member, inflated if the zip deflated it, checked against the directory's length and
        CRC. Its local header and its data come in one read, so a member costs one request."""
        info = self.infos[name]
        where = f"{self.url}::{name}"
        if info.flag_bits & 1:
            raise ValueError(f"{where} is encrypted")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            method = METHODS.get(info.compress_type, "unknown")
            raise ValueError(f"{where} is packed with zip method {info.compress_type} ({method}); this snippet "
                             "reads stored and deflated members")
        if max(info.file_size, info.compress_size) > MEMBER_MAX:
            raise ValueError(f"{where} is {info.file_size:,} bytes ({info.compress_size:,} in the zip); this snippet "
                             f"holds a file in memory and takes files up to {MEMBER_MAX:,} bytes (sets of small "
                             "volumes)")
        start = info.header_offset
        guess = 30 + len(info.filename.encode()) + len(info.extra) + SLACK
        with self._lock:
            got = self._at(start, min(guess + info.compress_size, self._length - start))
            if len(got) < 30 or got[:4] != b"PK\x03\x04":
                raise OSError(f"{where}: no local file header at byte {start} of the zip")
            name_len, extra_len = struct.unpack("<2H", got[26:30])
            first = 30 + name_len + extra_len
            packed = got[first:first + info.compress_size]
            if len(packed) < info.compress_size:        # a local header longer than guessed
                packed += self._at(start + first + len(packed), info.compress_size - len(packed))
        if len(packed) != info.compress_size:
            raise OSError(f"{where}: the zip ends after {len(packed)} of the member's {info.compress_size} bytes")
        if info.compress_type == zipfile.ZIP_DEFLATED:
            try:
                inflater = zlib.decompressobj(-15)
                data = inflater.decompress(packed, info.file_size + 1) if info.file_size else b""
            except zlib.error as e:
                raise OSError(f"{where}: not a deflate stream ({e})") from None
        else:
            data = packed
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise OSError(f"{where}: read {len(data)} bytes with CRC {zlib.crc32(data):08x}, the zip's directory "
                          f"says {info.file_size} bytes with CRC {info.CRC:08x}")
        return data

    def offers(self) -> str:
        """What the zip holds, for an error: its folders as `<folder>/*.<suffix>` patterns, each with its number
        of files and their sizes."""
        groups: dict[str, list[int]] = {}
        for name, info in self.infos.items():
            folder, _, base = name.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
            groups.setdefault(pattern, []).append(info.file_size)
        mats = sorted(p for p in groups if p.lower().endswith(".mat"))
        rest = sorted(p for p in groups if not p.lower().endswith(".mat"))
        shown = [f"{p} ({len(groups[p])} files, {min(groups[p]):,} to {max(groups[p]):,} B)" for p in mats + rest]
        return _quote(shown) or "no file"


# (the job's `io`, url) -> the zip, for as long as an array on it is open: a zip holds its `io`, so the id is its own
_ZIPS: "WeakValueDictionary[tuple[int, str], _Zip]" = WeakValueDictionary()
_OPENING = threading.Lock()


def _zip(url: str, io: IO) -> _Zip:
    """The zip at `url`: the one an open array of this job already reads, with its directory parsed, or a new one.
    The directory's bytes are fetched once per job either way (`io` keeps the blocks it read)."""
    with _OPENING:
        z = _ZIPS.get((id(io), url))
        if z is None:
            z = _ZIPS[(id(io), url)] = _Zip(url, io)
        return z


def _datasets(f: h5py.File) -> list[tuple[str, h5py.Dataset]]:
    """Every array of numbers in the file, by its HDF5 path."""
    found: list[tuple[str, h5py.Dataset]] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        if not isinstance(obj, h5py.Dataset) or name.startswith(("#refs#", "#subsystem#")):   # MATLAB's own
            return
        try:
            numbers = obj.dtype.kind in "biuf"
        except (TypeError, ValueError):     # a type h5py has no numpy dtype for
            return
        if numbers:
            found.append((name, obj))

    f.visititems(visit)
    return found


def _matlab_class(ds: h5py.Dataset) -> str | None:
    """The MATLAB class of a variable of a v7.3 MAT-file ('uint8', 'double', 'char', ...); None for any other
    dataset."""
    matlab = ds.attrs.get("MATLAB_class")
    if matlab is None:
        return None
    return matlab.decode("ascii", "replace") if isinstance(matlab, bytes) else str(matlab)


def _describe(name: str, ds: h5py.Dataset) -> str:
    matlab = _matlab_class(ds)
    return f"{name!r} ({ds.dtype} {list(ds.shape)} as stored{', MATLAB ' + matlab if matlab else ''})"


def _offered(f: h5py.File) -> str:
    rows = [_describe(n, d) for n, d in _datasets(f)]
    return f"the file's datasets of numbers: {_quote(rows) or 'none'}"


class _File:
    """One MAT-file, open in memory, and the dataset that is its volume."""

    def __init__(self, data: bytes, where: str, key: str | None) -> None:
        self.where, self.size = where, len(data)
        try:
            self._f = h5py.File(stdio.BytesIO(data), "r")
        except OSError as e:
            v5 = ("; it is a MATLAB 5 MAT-file (v7 or older), not HDF5: this snippet reads v7.3 files"
                  if data[:19] == b"MATLAB 5.0 MAT-file" else "")
            raise ValueError(f"{where} is not an HDF5 file that h5py can open ({e}){v5}; it starts "
                             f"{data[:24]!r}") from None
        try:
            self.key, self._ds = self._dataset(key)
            matlab = _matlab_class(self._ds)
            if matlab is not None and matlab not in MATLAB_NUMBERS:
                raise ValueError(f"{where}: dataset {self.key!r} is a MATLAB {matlab}, not an array of numbers; "
                                 f"{_offered(self._f)}")
            # MATLAB's (rows, columns, slices) is stored reversed, (slices, columns, rows); any other HDF5
            # dataset is taken as (z, y, x)
            self._order: tuple[int, int, int] = (0, 2, 1) if matlab is not None else (0, 1, 2)
            self.shape: tuple[int, int, int] = tuple(int(self._ds.shape[i]) for i in self._order)
            self.dtype: np.dtype = np.dtype(self._ds.dtype).newbyteorder("=")
        except BaseException:
            self.close()
            raise

    def _dataset(self, key: str | None) -> tuple[str, h5py.Dataset]:
        f, where = self._f, self.where
        if key is None:
            volumes = [(n, d) for n, d in _datasets(f) if d.ndim == 3 and 0 not in d.shape]
            if len(volumes) != 1:
                raise ValueError(f"{where} holds {len(volumes)} 3-D datasets of numbers, so params.key must name "
                                 f"the one to read (a MATLAB variable's name, or an HDF5 path); {_offered(f)}")
            return volumes[0]
        ds = f.get(key) if isinstance(key, str) and key else None
        if not isinstance(ds, h5py.Dataset):
            what = "is a group, not a dataset" if isinstance(ds, h5py.Group) else "is not in the file"
            raise KeyError(f"{where}: params.key {key!r} {what}; {_offered(f)}")
        try:
            numbers = ds.dtype.kind in "biuf"
        except (TypeError, ValueError):
            numbers = False
        if not numbers or ds.ndim != 3 or 0 in ds.shape:
            raise ValueError(f"{where}: dataset {key!r} is not a 3-D array of numbers that holds something (this "
                             f"snippet reads one volume a file); {_offered(f)}")
        return key, ds

    def read(self, z: slice, y: slice, x: slice) -> np.ndarray:
        """The box [z, y, x] of the volume (slices with a positive step, not empty), as (z, y, x). h5py decodes the
        chunks the box covers."""
        stored = [slice(None)] * 3
        for axis, sel in zip(self._order, (z, y, x)):
            stored[axis] = sel
        block = np.asarray(self._ds[tuple(stored)])
        return np.ascontiguousarray(block.transpose(self._order), dtype=self.dtype)

    def close(self) -> None:
        try:
            self._f.close()
        except Exception:
            pass


def _ascending(sel: int | slice, n: int, axis: str) -> tuple[range, bool, bool]:
    """(the indices `sel` asks for along an axis of length n, in ascending order; whether they were asked for in
    descending order; whether `sel` is one index, which drops the axis), as numpy takes an int or a slice."""
    if isinstance(sel, slice):
        r = range(n)[sel]
        return (r, False, False) if r.step > 0 or not len(r) else (r[::-1], True, False)
    i = int(sel)
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(i % n, i % n + 1), False, True


def _slice(r: range) -> slice:
    return slice(r[0], r[-1] + 1, r.step)


class _Run:
    """The files' volumes end to end along z. The files read last stay open, in memory, up to KEEP bytes."""
    axes: str = "zyx"
    voxel_size_nm: dict[str, float] | None = None       # the files state none: see the README
    access: str = "chunk"       # a read costs the files its planes are in, and nothing else is fetched

    def __init__(self, z: _Zip, names: list[str], key: str | None) -> None:
        self._zip, self._names = z, names
        self._lock = threading.RLock()
        self._open: "OrderedDict[int, _File]" = OrderedDict()
        self._key: str | None = key
        first = self._file(0)
        self._key = first.key           # the dataset the first file was read by is every file's
        self._volume: tuple[int, int, int] = first.shape
        self.dtype: np.dtype = first.dtype
        self.shape: tuple[int, ...] = (len(names) * first.shape[0], first.shape[1], first.shape[2])

    def __del__(self) -> None:
        for f in getattr(self, "_open", {}).values():
            f.close()

    def _file(self, k: int) -> _File:
        """File k, open; checked against the first file's volume."""
        if k in self._open:
            self._open.move_to_end(k)
            return self._open[k]
        where = f"{self._zip.url}::{self._names[k]}"
        f = _File(self._zip.member(self._names[k]), where, self._key)
        if k and (f.shape != self._volume or f.dtype != self.dtype):
            holds = f"{f.dtype} {list(f.shape)}"
            f.close()
            raise ValueError(f"{where}: dataset {self._key!r} is {holds} (z, y, x), but the volumes of the array "
                             f"are {self.dtype} {list(self._volume)}, as the first file {self._names[0]!r} is; an "
                             "array has one shape and dtype, so bind files that differ as arrays of their own (a "
                             "member glob for each folder or size)")
        self._open[k] = f
        while len(self._open) > 1 and sum(o.size for o in self._open.values()) > KEEP:
            self._open.popitem(last=False)[1].close()
        return f

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        picked = [_ascending(region.get(a, slice(None)), n, a) for a, n in zip(self.axes, self.shape)]
        (zs, _, _), (ys, _, _), (xs, _, _) = picked
        if not (len(zs) and len(ys) and len(xs)):
            out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        else:
            nz = self._volume[0]
            blocks = []
            with self._lock:
                for k in range(zs[0] // nz, zs[-1] // nz + 1):
                    # the planes of zs that file k holds: the first of them at or after k * nz
                    lo = zs[0] + -(-max(0, k * nz - zs[0]) // zs.step) * zs.step
                    mine = range(lo, min(zs[-1], (k + 1) * nz - 1) + 1, zs.step)
                    if len(mine):
                        local = range(mine[0] - k * nz, mine[-1] - k * nz + 1, zs.step)
                        blocks.append(self._file(k).read(_slice(local), _slice(ys), _slice(xs)))
            out = blocks[0] if len(blocks) == 1 else np.concatenate(blocks)
        turn = tuple(slice(None, None, -1) if back else slice(None) for _, back, _ in picked)
        drop = tuple(0 if one else slice(None) for _, _, one in picked)
        return np.ascontiguousarray(out[turn][drop])


def _names(z: _Zip, member: object) -> list[str]:
    """The files `member` stands for: the one it names, or every file a glob matches, sorted by name."""
    if not isinstance(member, str) or not member:
        raise ValueError(f"params.member is needed: the full name of one MAT-file in {z.url}, or an fnmatch glob "
                         f"over its member names (`*` also crosses `/`), e.g. '<folder>/*.mat'; got {member!r}. "
                         f"The zip holds: {z.offers()}")
    if member in z.infos:
        return [member]
    if not any(ch in member for ch in GLOB_CHARS):
        raise ValueError(f"{z.url} has no member {member!r}; it holds: {z.offers()}")
    names = sorted(n for n in z.infos if fnmatchcase(n, member))
    if not names:
        raise ValueError(f"no member of {z.url} matches params.member {member!r}; it holds: {z.offers()}")
    return names


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, the zip that holds the MAT-files ('<outer zip url>::<inner zip "
                         f"member>', or a plain zip url), and params.member for the files in it; got "
                         f"{len(src.urls)} urls")
    z = _zip(src.urls[0], io)
    key = src.params.get("key")
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError(f"params.key must be a dataset's name (a MATLAB variable, or an HDF5 path), got {key!r}; "
                         "leave it out to read a file's one 3-D dataset")
    return _Run(z, _names(z, src.params.get("member")), key)
