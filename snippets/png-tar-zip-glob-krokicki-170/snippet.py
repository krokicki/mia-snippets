"""Grey PNG images, one file per z plane (`zyx`), that are members of a zip which is itself a member of a plain,
uncompressed tar; optionally only the images that a text list in the same tar says to keep.

The url is the tar's own. Nothing is fetched whole: the tar's headers are walked by range reads (512 bytes each,
pax and GNU long-name headers included) to find where the zip named by `zip` lies, the zip's directory is read
from the end of that byte range, and each PNG is read from its own bytes inside the zip when `read` asks for its
plane. The planes are the zip's PNG members that the glob `members` matches (every member ending in .png without
it), in the order of their names.

`keep` names a text member of the tar that lists identifiers, one per line: a PNG is a plane only when its file
name begins with one of them. It is for a deposit that ships its images unfiltered and says in a list beside them
which to keep.

`open_array` reads the tar's headers, the zip's directory, the list and the first PNG's header; `read` checks
each file it decodes against the first (grey, height, width, bit depth) and against the CRC the zip states."""
import io as stdio
import struct
import tarfile
import zipfile
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-tar-zip-glob-krokicki-170"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
SHOWN = 40                  # tar members quoted in an error that lists what the tar offers
SHOWN_FILES = 12            # zip members quoted in an error (one zip holds thousands of long names)
LIST_BYTES = 64 << 20       # a keep list longer than this is not read
TEXT = (".txt", ".csv", ".tsv", ".lst", ".list")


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
            raise OSError(f"bytes {self._offset + self._pos}..{self._offset + end} read back as {len(data)} bytes")
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _quote(names: list[str], shown: int = SHOWN) -> str:
    return ", ".join(repr(n) for n in names[:shown]) + (f", ... ({len(names)} in all)" if len(names) > shown else "")


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _endings(names: list[str]) -> str:
    """How many of the names end in each extension, for an error that says what a zip holds."""
    count: dict[str, int] = {}
    for n in names:
        ending = "." + _base(n).rpartition(".")[2].lower() if "." in _base(n) else "(no extension)"
        count[ending] = count.get(ending, 0) + 1
    return ", ".join(f"{n} {ending}" for ending, n in sorted(count.items()))


def _walk(base: BinaryIO, url: str, wanted: list[str]) -> dict[str, tuple[int, int]]:
    """name -> (offset of its bytes, length) of the tar's regular members, a leading ./ aside. The walk goes
    header by header and ends at the tar's end, or before it once every name of `wanted` has been met as a
    member's full name: a tar's headers lie between its members, so those behind the last one needed cost a
    range read each and say nothing that is used."""
    files: dict[str, tuple[int, int]] = {}
    missing = {w.removeprefix("./") for w in wanted}
    try:
        with tarfile.open(fileobj=base, mode="r:") as tar:
            for m in tar:
                if not m.isreg() or m.issparse():
                    continue
                name = m.name.removeprefix("./")
                files[name] = (m.offset_data, m.size)
                missing.discard(name)
                if wanted and not missing:
                    break
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar ({e}); a tar.gz or a zip needs another snippet") from None
    return files


def _member_of_tar(files: dict[str, tuple[int, int]], url: str, param: str, wanted: str, offers: str) -> str:
    """The tar member that `wanted` names: by its full name, or by the end of it after a /, when one member ends
    so. `files` is the whole tar's whenever the full name is not in it (`_walk`)."""
    name = wanted.removeprefix("./")
    if name in files:
        return name
    found = [n for n in files if n.endswith("/" + name)]
    if len(found) != 1:
        raise ValueError(f"params.{param} {wanted!r} names {'no' if not found else 'several'} "
                         f"member{'s' if found else ''} of {url}{': ' + _quote(found) if found else ''}; {offers}")
    return found[0]


def _zips(files: dict[str, tuple[int, int]]) -> str:
    zips = [n for n in files if n.lower().endswith(".zip") and not _base(n).startswith("._")]
    return (f"the tar's zip members: {_quote(zips)}" if zips else
            f"the tar has no member ending in .zip; its files: {_quote(list(files))}")


def _lists(files: dict[str, tuple[int, int]]) -> str:
    texts = [n for n in files if n.lower().endswith(TEXT) and not _base(n).startswith("._")]
    return (f"the tar's text members: {_quote(texts)}" if texts else
            f"the tar has no member ending in {' '.join(TEXT)}; its files: {_quote(list(files))}")


def _identifiers(base: BinaryIO, name: str, offset: int, length: int) -> set[str]:
    """The first field of every line of the tar's text member `name`: quoted (all between the first pair of
    double or single quotes), or up to the first blank, tab, comma or semicolon."""
    if length > LIST_BYTES:
        raise ValueError(f"params.keep {name!r} is {length} bytes; a list of up to {LIST_BYTES} bytes is read")
    text = _Part(base, offset, length).read().decode("utf-8", errors="replace")
    ids = set()
    for line in text.splitlines():
        line = line.strip().lstrip("﻿")
        if line[:1] in ("'", '"'):
            field = line[1:].partition(line[0])[0]
        else:
            field = line.replace("\t", " ").replace(",", " ").replace(";", " ").partition(" ")[0]
        if field.strip():
            ids.add(field.strip())
    if not ids:
        raise ValueError(f"params.keep {name!r} lists no identifier: its {length} bytes hold no line with a first "
                         "field")
    return ids


def _listed(name: str, ids: set[str]) -> bool:
    """Whether the file name begins with one of the identifiers, ending where a letter or digit does not follow
    (so that `ev_1` does not keep `ev_10.png`)."""
    file = _base(name)
    return any(file[:i] in ids for i in range(1, len(file) + 1) if i == len(file) or not file[i].isalnum())


def _directory(part: _Part, url: str, name: str) -> dict[str, zipfile.ZipInfo]:
    """name -> directory entry of the files of the zip `part` (a name written twice is its later entry)."""
    try:
        with zipfile.ZipFile(part) as archive:
            infos = archive.infolist()
    except zipfile.BadZipFile as e:
        raise ValueError(f"member {name!r} of {url} is not a zip file: {e}") from None
    return {i.filename: i for i in infos
            if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not _base(i.filename).startswith("._")}


def _choose(entries: dict[str, zipfile.ZipInfo], name: str, members: str | None,
            ids: set[str] | None, keep: str | None) -> list[zipfile.ZipInfo]:
    """The zip's entries that are the planes, in name order: those `members` matches (every .png without it),
    and of them those the keep list names."""
    names = sorted(entries)
    pngs = [n for n in names if n.lower().endswith(".png")]
    holds = f"the zip {name!r} holds {len(names)} files ({_endings(names)})"
    if members is None:
        chosen = pngs
        if not chosen:
            raise ValueError(f"{holds}, none ending in .png: {_quote(names, SHOWN_FILES)}")
    else:
        chosen = [n for n in names if fnmatchcase(n, members)]
        if not chosen:
            raise ValueError(f"params.members {members!r} matches no file: {holds}; "
                             f"{'its PNG files' if pngs else 'its files'}: {_quote(pngs or names, SHOWN_FILES)}. "
                             "The pattern is matched against a member's whole name, folders included, and '*' "
                             "also crosses '/'")
        other = [n for n in chosen if not n.lower().endswith(".png")]
        if other:
            raise ValueError(f"params.members {members!r} matches {len(other)} files of the zip {name!r} that do "
                             f"not end in .png: {_quote(other, SHOWN_FILES)}; every plane is a PNG. Its PNG files: "
                             f"{_quote(pngs, SHOWN_FILES)}")
    if ids is not None:
        matched = chosen
        chosen = [n for n in matched if _listed(n, ids)]
        if not chosen:
            raise ValueError(f"params.keep {keep!r} lists {len(ids)} identifiers ({_quote(sorted(ids), 4)}), and "
                             f"none of them begins the file name of any of the {len(matched)} PNG files chosen in "
                             f"the zip {name!r}: {_quote(matched, 4)}. A file is kept when its name begins with a "
                             "listed identifier and no letter or digit follows it")
    for n in chosen:
        info = entries[n]
        if info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(f"member {n!r} of the zip {name!r} is encrypted or packed with method "
                             f"{info.compress_type}; stored and deflated members are read")
    return [entries[n] for n in chosen]


def _header(head: bytes, where: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the first HEAD bytes of a grey PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{where} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{where}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 0 or depth not in (8, 16):
        raise ValueError(f"{where}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads 8 "
                         "and 16 bit grey PNGs (colour type 0), one plane per file. A narrower params.members "
                         "leaves files out")
    return height, width, depth


class _Planes:
    """One PNG per z plane. The last file decoded is kept, so the patches of one plane cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs reading and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution (72, 96, 300 dpi), not a pixel size

    def __init__(self, part: _Part, name: str, infos: list[zipfile.ZipInfo]):
        self._part, self._name, self._infos = part, name, infos
        height, width, depth = _header(self._bytes(0, HEAD), self._where(0))
        self.shape = (len(infos), height, width)
        self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._infos))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._infos))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _where(self, k: int) -> str:
        return f"member {self._infos[k].filename!r} of the zip {self._name!r}"

    def _bytes(self, k: int, n: int | None = None) -> bytes:
        """The first n bytes of member k, or all of it, checked against the length and CRC of its directory
        entry: a stored member's own bytes, a deflated one inflated (a PNG's pixels are deflated already, so the
        member is about as long packed as not)."""
        info = self._infos[k]
        self._part.seek(info.header_offset)
        head = self._part.read(30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{self._where(k)} has no local header at byte {info.header_offset} of the zip")
        self._part.seek(info.header_offset + 30 + sum(struct.unpack("<HH", head[26:30])))
        stored = info.compress_type == zipfile.ZIP_STORED
        if n is not None:       # the start alone: of a deflated member, what its first bytes inflate to
            packed = self._part.read(min(info.compress_size, n if stored else n + 4096))
            return packed[:n] if stored else zlib.decompressobj(-15).decompress(packed, n)
        packed = self._part.read(info.compress_size)
        if len(packed) != info.compress_size:
            raise OSError(f"{self._where(k)}: {info.compress_size} bytes read back as {len(packed)}")
        data = packed if stored else zlib.decompressobj(-15).decompress(packed, info.file_size + 1)
        if len(data) != info.file_size:
            raise OSError(f"{self._where(k)} is {len(data)} bytes{'' if stored else ' or more'}, its directory "
                          f"entry says {info.file_size}")
        if zlib.crc32(data) != info.CRC:
            raise OSError(f"{self._where(k)} has CRC {zlib.crc32(data):08x}, its directory entry says "
                          f"{info.CRC:08x}")
        return data

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._grey(k))
        return self._last[1]

    def _grey(self, k: int) -> np.ndarray:
        """File k as its plane (Y, X), checked against the first file."""
        where, first = self._where(k), self._infos[0].filename
        data = self._bytes(k)
        height, width, depth = _header(data[:HEAD], where)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{where} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {first!r}; an array has "
                             "one shape. A narrower params.members leaves files out")
        if depth != 8 * self.dtype.itemsize:
            raise ValueError(f"{where} is a {depth} bit PNG, but the array is {self.dtype}, as its first file "
                             f"{first!r} is stored; the files of one array must have one bit depth. A narrower "
                             "params.members leaves files out")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{where}: the PNG does not decode: {e}") from e
        if a.shape != (height, width) or a.dtype != self.dtype:
            # a grey PNG that names a transparent value (tRNS) decodes with an alpha sample beside the grey one
            raise ValueError(f"{where}: a {depth} bit grey PNG of {height}x{width} decoded to {a.dtype} {a.shape}, "
                             "not to one grey sample per pixel (a tRNS chunk gives it an alpha sample); this "
                             "snippet reads plain grey PNGs")
        return np.ascontiguousarray(a)


def _open(base: BinaryIO, url: str, params: dict) -> _Planes:
    wanted, members, keep = params.get("zip"), params.get("members"), params.get("keep")
    for param, value in (("members", members), ("keep", keep)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{param} must be a string or absent, got {value!r}")
    named = isinstance(wanted, str) and bool(wanted)
    files = _walk(base, url, [wanted, *([keep] if keep else [])] if named else [])
    if not named:
        raise ValueError(f"params.zip must name the zip inside {url} that holds the PNG files, got {wanted!r}; "
                         f"{_zips(files)}")
    name = _member_of_tar(files, url, "zip", wanted, _zips(files))
    ids = None
    if keep:
        listed = _member_of_tar(files, url, "keep", keep, _lists(files))
        ids = _identifiers(base, listed, *files[listed])
    part = _Part(base, *files[name])
    return _Planes(part, name, _choose(_directory(part, url, name), name, members, ids, keep))


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the PNG files of one zip of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url[url.find("://") + 3:]:
        raise ValueError(f"{NAME} takes the tar's plain url, with the zip inside it as params.zip and a glob over "
                         f"the zip's files as params.members, not {url!r}")
    try:
        return _open(io.open(url), url, src.params)
    except NeedsFetch:      # a server without Range: the tar has to be staged whole
        return _open(open(io.fetch(url), "rb"), url, src.params)
