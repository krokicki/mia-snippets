"""Single-page grey TIFF members of a zip, chosen by glob, one file per z plane, where the files of one folder are
not all of one dtype: the array's dtype is the smallest integer dtype that holds every file's (uint8 and uint16
files give uint16), and each plane's stored values are returned in it unchanged.

`open_array` reads the zip's directory and the TIFF header (the IFD) of every chosen member, through range reads
of the zip, so the shape and dtype of every file are known before a pixel is read: files of differing shape, of
dtypes that no integer dtype holds, with more than one page or with colour raise there, with the list of what the
files are. A deflated member is inflated only as far as its header needs, which is its first bytes when the IFD
leads the file and all of it when the IFD follows the pixels. `read` inflates the members of the planes it is
asked for, each whole and checked against the zip's CRC, and decodes them.
"""
import zlib
from collections import Counter
from io import BytesIO
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

WINDOW = 1 << 20            # the zip is read in pieces of this size (io's block size), kept one at a time
CHUNK = 1 << 14             # compressed bytes inflated per step while a header is read
SHOWN = 8                   # shapes, dtypes, folders or names an error lists
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

Header = tuple[tuple[int, int], np.dtype]       # (height, width) and the dtype of one file, in native byte order


class _Zip:
    """One zip, read by range through `io.open` (staged whole when the server gives no ranges): its directory,
    and any bytes of it through a window that is kept, so that members lying side by side cost one read."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._f: BinaryIO = io.open(url)
            self.members = self._directory()
        except NeedsFetch:                      # no Range on this server (its first read says so): the whole zip
            self._f = open(io.fetch(url), "rb")
            self.members = self._directory()
        self._start, self._run = 0, b""

    def _directory(self) -> dict[str, ZipInfo]:
        with ZipFile(self._f) as z:             # closing a ZipFile leaves a passed-in file open
            return {i.filename: i for i in z.infolist() if not i.is_dir()}

    def at(self, pos: int, n: int) -> bytes:
        """Bytes [pos, pos + n) of the zip; fewer at its end."""
        if not (self._start <= pos and pos + n <= self._start + len(self._run)):
            self._start = pos - pos % WINDOW
            self._f.seek(self._start)
            self._run = self._f.read(max(WINDOW, pos + n - self._start))
        return self._run[pos - self._start:pos - self._start + n]


class _Member:
    """A zip member's data as a read-only seekable file. A deflated member is inflated as far as it has been read
    and no further, and what was inflated is kept, so seeking back costs nothing and seeking to the end (how
    tifffile asks for the size) inflates nothing."""

    def __init__(self, z: _Zip, member: str):
        self.name = f"{z.url}::{member}"
        self._z, self._info = z, z.members[member]
        info = self._info
        if info.flag_bits & 1:
            raise ValueError(f"{self.name} is encrypted")
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{self.name}: zip compression method {info.compress_type}; this snippet reads stored "
                             "and deflated members")
        local = z.at(info.header_offset, 30)
        if len(local) != 30 or local[:4] != b"PK\x03\x04":
            raise ValueError(f"{self.name}: the zip has no local file header where its directory says")
        # the local header's own name and extra field lengths: its extra field may differ from the directory's
        name_len, extra_len = int.from_bytes(local[26:28], "little"), int.from_bytes(local[28:30], "little")
        self._data = info.header_offset + 30 + name_len + extra_len
        self._size, self._pos = info.file_size, 0
        self._inflate = zlib.decompressobj(-15) if info.compress_type == ZIP_DEFLATED else None
        self._taken = 0                         # compressed bytes given to the inflater
        self._buf = bytearray()                 # the inflated bytes so far (deflated members only)

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b""
        if self._inflate is None:
            data = self._z.at(self._data + self._pos, end - self._pos)
        else:
            while len(self._buf) < end and self._taken < self._info.compress_size:
                step = min(CHUNK, self._info.compress_size - self._taken)
                piece = self._z.at(self._data + self._taken, step)
                if len(piece) != step:
                    raise ValueError(f"{self.name}: the zip ends inside this member")
                self._taken += step
                self._buf += self._inflate.decompress(piece)
                if len(self._buf) > self._size:
                    raise ValueError(f"{self.name} inflates to more than the {self._size} bytes the zip's "
                                     "directory gives")
            data = bytes(self._buf[self._pos:end])
        if len(data) != end - self._pos:
            raise ValueError(f"{self.name}: {len(data)} of {end - self._pos} bytes at {self._pos}; the member is "
                             f"shorter than the {self._size} bytes the zip's directory gives")
        self._pos = end
        return data

    def whole(self) -> bytes:
        """All of the member, checked against the size and CRC-32 of the zip's directory."""
        self.seek(0)
        data = self.read()
        if zlib.crc32(data) != self._info.CRC:
            raise ValueError(f"{self.name}: its bytes do not have the CRC-32 the zip's directory gives")
        return data


def _series(tif: tifffile.TiffFile, name: str) -> tifffile.TiffPageSeries:
    """The one grey image of a TIFF; a file that is anything else raises and says what it is."""
    s = tif.series[0]
    if len(tif.pages) != 1 or len(tif.series) != 1 or s.axes != "YX":
        raise ValueError(f"{name}: {len(tif.pages)} page(s) in {len(tif.series)} series, the first with tifffile "
                         f"axes {s.axes!r} and shape {tuple(s.shape)}; this snippet reads files of one grey page "
                         "(axes YX): no stacks, no RGB or other samples per pixel")
    if tif.pages[0].photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{name}: a palette (colour-mapped) TIFF; its values are colour indices")
    return s


def _open_tiff(fh: BytesIO | _Member, name: str) -> tifffile.TiffFile:
    head = fh.read(4)
    fh.seek(0)
    if head not in TIFF_MAGIC:
        raise ValueError(f"{name} is not a TIFF (it starts {head!r}); the glob must choose TIFF files only")
    return tifffile.TiffFile(fh)


def _header(m: _Member) -> Header:
    with _open_tiff(m, m.name) as tif:
        s = _series(tif, m.name)
        return (int(s.shape[0]), int(s.shape[1])), np.dtype(s.dtype).newbyteorder("=")


def _counted(values: list, names: list[str]) -> str:
    """'<value> (<n> files, e.g. <name>)' for each distinct value, most frequent first."""
    first: dict = {}
    for v, n in zip(values, names):
        first.setdefault(v, n)
    shown = [f"{v} ({k} file{'s' if k != 1 else ''}, e.g. {first[v]})" for v, k in Counter(values).most_common(SHOWN)]
    more = len(set(values)) - len(shown)
    return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")


def _holding(dtypes: list[np.dtype], names: list[str]) -> np.dtype:
    """The dtype every file's values are returned in: the files' own when they agree, else the smallest integer
    dtype that holds every file's integer dtype."""
    distinct = sorted(set(dtypes), key=str)
    if len(distinct) == 1:
        return distinct[0]
    said = f"the files are of {len(distinct)} dtypes: {_counted([str(d) for d in dtypes], names)}"
    if not all(d.kind in "biu" for d in distinct):
        raise ValueError(f"{said}. This snippet brings integer files of differing width into one array; floats or "
                         "complex values among them are not converted. Bind the files of each dtype as their own "
                         "array, with a glob or member urls that choose only them")
    held = np.result_type(*distinct)
    if held.kind not in "biu":                  # uint64 with a signed dtype: numpy answers float64
        raise ValueError(f"{said}. No integer dtype holds all of them. Bind the files of each dtype as their own "
                         "array, with a glob or member urls that choose only them")
    return held


def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: `a.tiff`, `a-1.tiff` sort as `a.png`, `a-1.png` do
    under the same key, so a glob of masks and a glob of images over the same stems pair plane for plane."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob); the member is '' for a url without one. The '::' is looked for in the url's
    path, as io does, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, "") if i < 0 else (url[:i], url[i + 2:])


def _offers(z: _Zip) -> str:
    """The folders of a zip that hold TIFF files, with how many each holds."""
    folders = Counter(n.rpartition("/")[0] + "/" for n in z.members if n.lower().endswith((".tif", ".tiff")))
    if not folders:
        return f"{z.url} holds no .tif or .tiff member (of {len(z.members)} files)"
    shown = [f"{f if f != '/' else '(top level)'} ({k})" for f, k in sorted(folders.items())[:SHOWN]]
    more = len(folders) - len(shown)
    return (f"{z.url} holds .tif/.tiff members in: {', '.join(shown)}"
            + (f", and {more} more folders" if more > 0 else ""))


def _choose(urls: tuple[str, ...], io: IO) -> list[tuple[_Zip, str]]:
    """Every member the urls name (`<zip url>::<member or fnmatch glob>`), each glob's matches sorted by stem, the
    urls in binding order."""
    zips: dict[str, _Zip] = {}
    chosen: list[tuple[_Zip, str]] = []
    for url in urls:
        zip_url, member = _split(url)
        if not member or zip_url.endswith("/"):
            raise ValueError(f"{url}: this snippet reads zip members, written <zip url>::<member or glob>")
        z = zips.get(zip_url) or zips.setdefault(zip_url, _Zip(zip_url, io))
        try:
            found = sorted(io.expand(url), key=_stem_key)
        except ValueError as e:                 # a glob that matches nothing
            raise ValueError(f"{e}. {_offers(z)}") from None
        for u in found:
            name = _split(u)[1]
            if name not in z.members:
                raise ValueError(f"{zip_url} has no member {name!r}. {_offers(z)}")
            chosen.append((z, name))
    if not chosen:
        raise ValueError("the binding gives no urls")
    names = [f"{z.url}::{m}" for z, m in chosen]
    if len(set(names)) != len(names):
        twice = [n for n, k in Counter(names).items() if k > 1]
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} file(s) twice, e.g. {twice[0]}")
    return chosen


class _Stack:
    """One file per plane, axes zyx (yx for a single file), every plane in the dtype that holds all files."""

    def __init__(self, chosen: list[tuple[_Zip, str]]):
        self._chosen = chosen
        names = [f"{z.url}::{m}" for z, m in chosen]
        self._headers = [_header(_Member(z, m)) for z, m in chosen]
        shapes = [h[0] for h in self._headers]
        if len(set(shapes)) != 1:
            raise ValueError(f"the {len(chosen)} files are not of one height x width: {_counted(shapes, names)}. "
                             "An array has one shape: bind the files of each size as their own array, with a glob "
                             "or member urls that choose only them")
        self.dtype = _holding([h[1] for h in self._headers], names)
        self.axes = "zyx" if len(chosen) > 1 else "yx"
        self.shape = ((len(chosen),) if len(chosen) > 1 else ()) + shapes[0]
        self.access = "plane"           # a y/x region costs its file: a zip member is inflated from its start
        self.voxel_size_nm = None       # TIFF resolution tags describe print size, not the sample
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._file(0)[inner]
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            ks = range(len(self._chosen))[z]
            if not ks:
                return np.zeros((0,) + self._file(0)[inner].shape, self.dtype)
            return np.stack([self._file(k)[inner] for k in ks])
        return self._file(range(len(self._chosen))[z])[inner]   # IndexError when out of range, like numpy

    def _file(self, k: int) -> np.ndarray:
        """File k as (Y, X) in the array's dtype, its values as stored."""
        if self._last is None or self._last[0] != k:
            m = _Member(*self._chosen[k])
            with _open_tiff(BytesIO(m.whole()), m.name) as tif:
                a = np.asarray(_series(tif, m.name).asarray())
            shape, dtype = self._headers[k]
            if a.shape != shape or a.dtype.newbyteorder("=") != dtype:
                raise ValueError(f"{m.name} decodes as {a.dtype} {a.shape}, but its header said {dtype} {shape}")
            self._last = (k, a.astype(self.dtype, copy=False))      # widening only: every value is kept
        return self._last[1]


def open_array(src: Source, io: IO) -> Array:
    return _Stack(_choose(src.urls, io))
