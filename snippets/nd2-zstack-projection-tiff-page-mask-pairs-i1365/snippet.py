"""A set of Nikon ND2 z stacks (NIS-Elements, "Ver3.0" chunk container), each presented as one plane: the
maximum over the file's z frames, per component. One file per z plane and the components as c: zcyx. Also the
TIFF masks that were drawn on those projections, one page of each file as the file's plane: zyx.

The files of an array are named by glob urls over HTTP directory indexes, `<dir url>/::<pattern>`. A pattern
has one segment per folder level (`well_*/*_cells.tif`), and the folders a segment matches are listed one by
one. `params.pair` names the urls of the other arrays; a file is then kept only when every one of them holds a
file of the same stem, and the planes of all of them are ordered by stem, so plane k of a mask array is the
mask of plane k of the images.

The `nd2` package is not on the harness allowlist, so the container is parsed here. An ND2 file is a run of
chunks, each a 16-byte header (magic 0x0ABECEDA, name length, data length, little-endian), a NUL-padded name
ending in "!" and the data. The file's last 40 bytes point at a chunk map (name -> offset). Read from it:

- `ImageAttributesLV!`: width, height, row stride, components, bit depth, frame count, compression;
- `ImageMetadataLV!`: the experiment, a chain of loops, which must say that the frames are one z stack;
- `ImageCalibrationLV|0!`: the pixel size (um), when the file states a valid one;
- `ImageDataSeq|<frame>!`: an 8-byte time stamp, then the rows of the frame, components interleaved (y, x, c).

The `LV` chunks are in Nikon's "lite variant" encoding, decoded by `_lite_variant`. `open_array` lists the
folders and reads the first file's metadata; every other file is opened when a plane of it is read. A read of
an ND2 plane asks for the rows of its region in every frame of the file (one byte range per frame, asked for
together) and keeps the largest value of each pixel. A read of a mask plane decodes the chosen page.
"""
import math
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nd2-zstack-projection-tiff-page-mask-pairs-i1365"
MAGIC = 0x0ABECEDA
FILE_SIGNATURE = b"ND2 FILE SIGNATURE CHUNK NAME01!"    # name of the first chunk; its data is the version
MAP_SIGNATURE = b"ND2 CHUNK MAP SIGNATURE 0000001!"     # the file's last 40 bytes: this, then the map's offset
MAP_NAME = b"ND2 FILEMAP SIGNATURE NAME 0001!"          # name of the chunk map's chunk
ATTRIBUTES, EXPERIMENT, CALIBRATION = b"ImageAttributesLV!", b"ImageMetadataLV!", b"ImageCalibrationLV|0!"
STAMP = 8                   # the float64 (ms) before a frame's pixels
MAX_META = 64 << 20         # the largest metadata chunk decoded (attributes, experiment, calibration)
MAX_DEPTH = 32              # nesting of a lite variant
SCALARS = {2: "<i", 3: "<I", 4: "<q", 5: "<Q", 6: "<d", 7: "<Q"}    # lite variant type -> struct format
COMPRESSION = {0: "lossless (zlib)", 1: "lossy"}                    # eCompression; 2 is none
Z_LOOP, SPECTRAL_LOOP = 4, 6                                        # SLxExperiment.eType
LOOP_NAMES = {1: "time", 2: "XY position", 4: "z stack", 6: "spectral", 8: "ND time"}
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")               # classic and BigTIFF, either byte order
WILDCARDS = "*?["
NAMED = 6                   # names an error gives of a folder or of the files without a partner
DEPTH = 4                   # folder levels an error describes, following the first folder of each
LOOKED_AT = 12              # mask files decoded, at most, to say what the pages of a file hold
MEASURED = 1 << 26          # pixels of the largest mask file decoded for that
MAX_LIST = 64 << 20         # the longest text file list read
LIST_HEADER = "files"       # first cell of a BioStudies file list's first line
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
SOURCES = ("Files are chosen as `<source>::<pattern>` (or the source as the url and the pattern as params.glob): "
           "the source is a folder's url ending in / (its HTTP directory index, walked one folder level per "
           "segment of the pattern) or the url of a text file list (one path per line below the list's folder, "
           "e.g. a BioStudies file list), and the pattern is in fnmatch syntax with one segment per folder level "
           "(`*` stays inside a name), e.g. 'https://host/run/::*.nd2' or "
           "'https://host/Files/cells.tsv::cells/well_*/*_cells.tif'")
T = TypeVar("T")
Many = Callable[[list[tuple[str, int, int]]], list[bytes | None]]   # io.read_many


# -- urls: globs over folders, and the files of several globs that share a stem

def _split(url: str) -> tuple[str, str | None]:
    """(container, member or glob) of `<container>::<member>`, or (url, None): the `::` of the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _cut(name: str) -> str:
    """A name for an error: a long one keeps its start and its end, where the names of a set differ."""
    return repr(name if len(name) <= 100 else name[:40] + "..." + name[-57:])


def _few(names: list[str]) -> str:
    return ", ".join(_cut(n) for n in names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _walk(io: IO, url: str, parts: list[str]) -> list[str]:
    """The paths below the folder at `url` that the pattern's segments match: one index listing for the folder
    and one for every subfolder that a segment before the last matches."""
    names = io.list(url)
    if len(parts) == 1:
        return [n for n in names if not n.endswith("/") and fnmatchcase(n, parts[0])]
    return [n + rest for n in names if n.endswith("/") and fnmatchcase(n[:-1], parts[0])
            for rest in _walk(io, url + n, parts[1:])]


def _holds(io: IO, url: str) -> str:
    """What the folder at `url` holds, and the first folder of each level below it, down to one with files."""
    said, rel = [], ""
    for _ in range(DEPTH):
        names = io.list(url + rel)
        dirs, files = [n for n in names if n.endswith("/")], [n for n in names if not n.endswith("/")]
        said.append(f"{rel or 'the folder'} holds {len(dirs)} folders ({_few(dirs)}) and {len(files)} files "
                    f"({_few(files)})")
        if files or not dirs:
            break
        rel += dirs[0]
    return "; ".join(said)


def _quote(path: str) -> str:
    """A path of a file list as it stands in a url: every byte outside the unreserved set percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode())


def _listed(io: IO, url: str, what: str) -> list[str]:
    """The paths a text file list names, in the list's order: the first tab-separated cell of each line,
    without the header line of a BioStudies file list. A path named on two lines is one file."""
    try:
        with io.open(url) as fh:
            size = fh.seek(0, 2)
            fh.seek(0)
            data = fh.read(min(size, MAX_LIST + 1))
    except NeedsFetch:
        data = io.fetch(url).read_bytes()
    try:
        if len(data) > MAX_LIST:
            raise ValueError(f"it is longer than {MAX_LIST} bytes")
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = data.decode("utf-8-sig").splitlines()
    except ValueError as e:
        raise ValueError(f"{what}: {url} is not a text file list ({e}; it starts {data[:24]!r}). {SOURCES}") from None
    cells = [line.split("\t")[0].strip() for line in lines]
    if cells and cells[0].lower() == LIST_HEADER:
        cells = cells[1:]
    paths = list(dict.fromkeys(c for c in cells if c))
    for path in paths:
        parts = path.split("/")
        if any(part in ("", ".", "..") for part in parts) or "::" in path or ":" in parts[0]:
            raise ValueError(f"{what}: {url}: the line {_cut(path)} is not a path below the list's folder. {SOURCES}")
    return paths


def _list_holds(paths: list[str]) -> str:
    """The folders a file list's paths lie in, with the number of files and the first names of each."""
    folders: dict[str, list[str]] = {}
    for path in paths:
        folder, _, name = path.rpartition("/")
        folders.setdefault(folder + "/" if folder else "", []).append(name)
    shown = [f"{_cut(f) if f else 'beside the list'} ({len(names)} files: {_few(names[:2])})"
             for f, names in list(folders.items())[:NAMED]]
    return (f"the list names {len(paths)} files in {len(folders)} folders, "
            f"{'the first of them' if len(folders) > NAMED else 'which are'} {'; '.join(shown)}")


def _matches(io: IO, url: str, what: str, glob: str | None = None) -> tuple[dict[str, str], str]:
    """({stem: file url}, ending) of the files that a pattern chooses from a source, `<source>::<pattern>` (or
    the source and `glob`): the ending is the text after the pattern's last wildcard, a file's stem its name
    (without folders) before that ending."""
    container, pattern = _split(url)
    if pattern is not None and glob is not None:
        raise ValueError(f"{what}: {url!r} carries a pattern and params.glob is {glob!r}; give the pattern once")
    pattern = glob if pattern is None else pattern
    if not isinstance(pattern, str) or not any(ch in pattern for ch in WILDCARDS):
        raise ValueError(f"{what}: {url!r} names no pattern with a wildcard (got {pattern!r}). {SOURCES}")
    parts = pattern.split("/")
    if "" in parts:
        raise ValueError(f"{what}: the pattern {pattern!r} has an empty segment. {SOURCES}")
    if container.endswith("/"):
        base, found = container, _walk(io, container, parts)
        holds = "" if found else _holds(io, container)
    else:
        base, paths = container[:container.rfind("/") + 1], _listed(io, container, what)
        found = [_quote(path) for path in paths if len(path.split("/")) == len(parts)
                 and all(fnmatchcase(name, part) for name, part in zip(path.split("/"), parts))]
        holds = "" if found else _list_holds(paths)
    if not found:
        raise ValueError(f"{what}: no file of {container} matches {pattern!r} (one segment per folder level, "
                         f"`*` stays inside a name): {holds}")
    ending = parts[-1][max(parts[-1].rfind(ch) for ch in "*?]") + 1:]
    stems: dict[str, str] = {}
    for path in found:
        name = path.rpartition("/")[2]
        stem = name[:len(name) - len(ending)] if ending else name
        if stem in stems:
            raise ValueError(f"{what}: {_cut(stems[stem])} and {_cut(base + path)} have the same stem "
                             f"{_cut(stem)} (the name before {ending!r}); narrow the pattern")
        stems[stem] = base + path
    return stems, ending


def _stems(io: IO, urls: list[str], what: str, glob: str | None = None) -> tuple[dict[str, str], list[str]]:
    """({stem: file url}, endings) of the files that the urls of one array stand for."""
    stems: dict[str, str] = {}
    endings: list[str] = []
    for url in urls:
        found, ending = _matches(io, url, what, glob)
        for stem in found.keys() & stems.keys():
            raise ValueError(f"{what}: {_cut(stems[stem])} and {_cut(found[stem])} have the same stem "
                             f"{_cut(stem)}; an array holds one file per stem")
        stems.update(found)
        endings += [ending] if ending not in endings else []
    return stems, endings


def _planes(io: IO, urls: list[str], glob: object, pair: object, count: object) -> list[str]:
    """The file of each plane: without `pair` the files of the urls in url order (a pattern's by stem), with
    it the files whose stem every array of `pair` holds too, by stem."""
    if not urls:
        raise ValueError(f"{NAME} needs at least one url")
    if isinstance(count, bool) or not isinstance(count, int | None) or (count is not None and count < 1):
        raise ValueError(f"params.count is the number of planes, a whole number from 1; got {count!r}")
    if not isinstance(glob, str | None):
        raise ValueError(f"params.glob is a pattern (a string), e.g. 'cells/well_*/*_cells.tif'; got {glob!r}")
    if pair is None:
        files: list[str] = []
        for url in urls:
            if _split(url)[1] is None and glob is None:
                files.append(url)       # a file by itself
            else:
                files += [u for _, u in sorted(_matches(io, url, "the array's urls", glob)[0].items())]
        if len(set(files)) != len(files):
            raise ValueError("the urls (after glob expansion) name the same file twice")
        if count is not None and count != len(files):
            raise ValueError(f"params.count is {count}, and the urls stand for {len(files)} files: "
                             f"{_few(files)}. A changed listing would shift z, so give the count that is "
                             "meant after looking at the files")
        return files
    arrays = [[p] if isinstance(p, str) else p for p in pair] if isinstance(pair, list) else None
    if not arrays or not all(isinstance(a, list) and a and all(isinstance(u, str) for u in a) for a in arrays):
        raise ValueError("params.pair is a list with one entry per other array whose files pair with this "
                         "array's: that array's `<source>::<pattern>`, or the list of them, e.g. "
                         "['https://host/Files/cells.tsv::cells/well_*/*_cells.tif']; got " + repr(pair)[:300]
                         + f". {SOURCES}")
    mine, ending = _stems(io, urls, "the array's urls", glob)
    theirs = [_stems(io, a, f"params.pair[{i}]") for i, a in enumerate(arrays)]
    both = sorted(set(mine).intersection(*(stems for stems, _ in theirs)))
    sides = [("the array's urls", mine, ending)] + [(f"params.pair[{i}]", *t) for i, t in enumerate(theirs)]
    if not both:
        said = "; ".join(f"{what}: {len(stems)} files, the name before {' or '.join(map(repr, endings))}, "
                         f"beginning {_few(sorted(stems)[:3])}" for what, stems, endings in sides)
        raise ValueError("no stem is held by this array and by every array of params.pair. A file's stem is "
                         "its name (without folders) before the text that follows its pattern's last wildcard, "
                         f"and files pair when their stems are equal. {said}")
    if count is not None and count != len(both):
        alone = "; ".join(f"{what}: {len(stems) - len(both)} of {len(stems)} files without a partner"
                          + (f" ({_few(sorted(set(stems) - set(both)))})" if len(stems) > len(both) else "")
                          for what, stems, _ in sides)
        raise ValueError(f"params.count is {count}, and {len(both)} stems are held by this array and by every "
                         f"array of params.pair. {alone}. A changed listing would shift z, so give the count "
                         "that is meant after looking at these")
    return [mine[s] for s in both]


# -- ND2

def _at(fh: BinaryIO, url: str, offset: int, n: int) -> bytes:
    fh.seek(offset)
    buf = fh.read(n)
    if len(buf) != n:
        raise ValueError(f"{url}: file ends inside bytes {offset}..{offset + n}")
    return buf


def _ranges(fh: BinaryIO, url: str, spans: list[tuple[int, int]], many: Many | None) -> list[bytes]:
    """The bytes [start, end) of each span: asked for together where the job's io can (`read_many`)."""
    if many is None:
        return [_at(fh, url, start, end - start) for start, end in spans]
    bodies = many([(url, start, end) for start, end in spans])
    for (start, end), body in zip(spans, bodies):
        if body is None or len(body) != end - start:
            raise ValueError(f"{url}: no answer of {end - start} bytes for bytes {start}..{end}")
    return [body for body in bodies if body is not None]


def _lite_variant(data: bytes, pos: int, end: int, depth: int = 0) -> dict[str, object]:
    """Decode the entries in data[pos:end]: each a type byte, a name length in UTF-16 units, the name, the value.
    A level (type 11) nests; byte arrays are skipped. Raises ValueError on anything that does not fit."""
    out: dict[str, object] = {}
    try:
        while pos < end:
            start = pos
            kind, n = data[pos], data[pos + 1]
            pos += 2
            name = data[pos:pos + 2 * n].decode("utf-16-le").rstrip("\0")
            pos += 2 * n
            if kind == 1:
                value: object = data[pos] != 0
                pos += 1
            elif kind in SCALARS:
                value = struct.unpack_from(SCALARS[kind], data, pos)[0]
                pos += struct.calcsize(SCALARS[kind])
            elif kind == 8:                 # NUL-terminated UTF-16 string
                stop = pos
                while data[stop:stop + 2] not in (b"\0\0", b""):
                    stop += 2
                value = data[pos:stop].decode("utf-16-le")
                pos = stop + 2
            elif kind == 9:                 # byte array: skipped
                value = None
                pos += 8 + struct.unpack_from("<Q", data, pos)[0]
            elif kind == 11:                # level: item count, length from the entry's start, entries, offsets
                count, length = struct.unpack_from("<IQ", data, pos)
                if depth >= MAX_DEPTH or not pos + 12 <= start + length <= end:
                    raise ValueError(f"bad level {name!r}")
                value = _lite_variant(data, pos + 12, start + length, depth + 1)
                pos = start + length + 8 * count
            else:
                raise ValueError(f"unknown entry type {kind} for {name!r}")
            if pos > end:
                raise ValueError(f"entry {name!r} runs past its level")
            out[name] = value
    except (IndexError, struct.error, UnicodeDecodeError) as e:
        raise ValueError(f"truncated or malformed lite variant: {e}") from None
    return out


class _Nd2:
    """What one ND2 file says about its z stack; holds no file handle."""
    kind = "ND2"

    def __init__(self, fh: BinaryIO, url: str):
        self._url = url
        self._size = fh.seek(0, 2)
        if self._size < 16 + len(FILE_SIGNATURE) + 40:
            raise ValueError(f"{url}: {self._size} bytes, too short for an ND2 file")
        if struct.unpack("<I", _at(fh, url, 0, 4))[0] != MAGIC or _at(fh, url, 16, 32) != FILE_SIGNATURE:
            raise ValueError(f"{url}: neither a TIFF nor an ND2 file (no chunk magic and file signature at the "
                             "start); the older JPEG2000-based ND2 is not read")
        version = self._chunk(fh, 0, FILE_SIGNATURE, 64)[:6]
        if version != b"Ver3.0":
            raise ValueError(f"{url}: ND2 container version {version!r}, only 'Ver3.0' is read")
        self._chunks = self._chunk_map(fh)

        attrs = self._variant(fh, ATTRIBUTES).get("SLxImageAttributes")
        if not isinstance(attrs, dict):
            raise ValueError(f"{url}: {ATTRIBUTES.decode()} has no SLxImageAttributes")
        try:
            nx, ny, comp = (self._count(attrs, k) for k in ("uiWidth", "uiHeight", "uiComp"))
            bits, frames = self._count(attrs, "uiBpcInMemory"), self._count(attrs, "uiSequenceCount")
        except KeyError as e:
            raise ValueError(f"{url}: SLxImageAttributes has no {e.args[0]}") from None
        compression = attrs.get("eCompression", 2)
        if compression != 2:
            raise ValueError(f"{url}: eCompression {compression!r} "
                             f"({COMPRESSION.get(compression, 'unknown')}); only uncompressed frames are read")
        if bits not in (8, 16) or attrs.get("ePixelType", 1) != 1:
            raise ValueError(f"{url}: uiBpcInMemory {bits}, ePixelType {attrs.get('ePixelType')!r}; "
                             "only unsigned 8- and 16-bit pixels are read")
        self.dtype = np.dtype(np.uint8 if bits == 8 else np.uint16)
        self._stored = self.dtype.newbyteorder("<")
        self._packed = nx * comp * self._stored.itemsize
        stride = attrs.get("uiWidthBytes", self._packed)    # bytes from one row to the next; may pad the row
        if isinstance(stride, bool) or not isinstance(stride, int) or stride < self._packed:
            raise ValueError(f"{url}: uiWidthBytes {stride!r} is less than a row of {self._packed} bytes")
        self._stride = stride
        self.shape: tuple[int, ...] = (comp, ny, nx)

        self._z_stack(fh, frames)           # raises unless the frames are the positions of one z loop
        self.frames = frames
        missing = [k for k in range(frames) if b"ImageDataSeq|%d!" % k not in self._chunks]
        if missing:
            raise ValueError(f"{url}: the chunk map has no ImageDataSeq chunk for {len(missing)} of the "
                             f"{frames} frames (first: {missing[0]})")
        self._starts: list[int] | None = None       # per frame the offset of its first row, checked at a read

        self.voxel_size_nm: dict[str, float] | None = None
        if CALIBRATION in self._chunks:
            cal = self._variant(fh, CALIBRATION).get("SLxCalibration")
            um = cal.get("dCalibration") if isinstance(cal, dict) else None
            # dAspect other than 1 is not interpreted (which axis it scales is not documented): no voxel size
            if (isinstance(cal, dict) and cal.get("bValid") is True and isinstance(um, float)
                    and math.isfinite(um) and um > 0 and cal.get("dAspect", 1.0) == 1.0):
                self.voxel_size_nm = {"y": um * 1000.0, "x": um * 1000.0}

    def says(self) -> str:
        size = "no pixel size" if self.voxel_size_nm is None else f"{self.voxel_size_nm['y']:g} nm per pixel"
        return f"ND2 {self.dtype} {'x'.join(map(str, self.shape))} (c, y, x), {size}"

    def _z_stack(self, fh: BinaryIO, frames: int) -> None:
        """Raises, naming the experiment's loops, unless the file's frames are the positions of one z loop (or
        the file holds one frame, which is its own projection)."""
        loops: list[tuple[int, object]] = []        # (eType, uiCount) from the outermost loop inwards
        level = self._variant(fh, EXPERIMENT).get("SLxExperiment") if EXPERIMENT in self._chunks else None
        while isinstance(level, dict) and len(loops) < MAX_DEPTH:
            kind, pars = level.get("eType"), level.get("uLoopPars")
            pars = pars if isinstance(pars, dict) else {}
            loops.append((kind if isinstance(kind, int) else -1, pars.get("uiCount")))
            deeper = level.get("ppNextLevelEx")
            below = list(deeper.values()) if isinstance(deeper, dict) else []
            if level.get("uiNextLevelCount", 0) not in (0, 1) or len(below) > 1:
                raise ValueError(f"{self._url}: the experiment branches into {level.get('uiNextLevelCount')} "
                                 f"loops below its {LOOP_NAMES.get(loops[-1][0], loops[-1][0])} loop; this "
                                 "snippet projects a file whose frames are one z stack")
            level = below[0] if level.get("uiNextLevelCount", 0) == 1 and below else None
        # the spectral loop is the components of a frame, not frames; any other loop multiplies the frames
        z = [n for kind, n in loops if kind == Z_LOOP]
        others = [n for kind, n in loops if kind not in (Z_LOOP, SPECTRAL_LOOP)]
        one_stack = (z == [frames] or (frames == 1 and all(n == 1 for n in z)))
        if not one_stack or any(isinstance(n, int) and not isinstance(n, bool) and n > 1 for n in others):
            said = ", ".join(f"{LOOP_NAMES.get(kind, f'type {kind}')}"
                             + ("" if kind == SPECTRAL_LOOP else f" x {n}") for kind, n in loops) or "none"
            raise ValueError(f"{self._url}: {frames} frame(s) (uiSequenceCount), and the experiment's loops, "
                             f"outermost first, are: {said}. This snippet takes the maximum over the frames of "
                             "a file only when they are the positions of one z stack loop (its count equal to "
                             "the frame count, no other loop with more than one position); a time series or "
                             "multipoint file is read one frame per array by nd2-http (params.frame)")

    @staticmethod
    def _count(attrs: dict, key: str) -> int:
        value = attrs[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 1 << 31:
            raise ValueError(f"SLxImageAttributes.{key} is {value!r}")
        return value

    def _parse_header(self, head: bytes, offset: int, name: bytes) -> tuple[int, int]:
        """(data offset, data length) from the first 16 + len(name) bytes of the chunk at `offset`."""
        magic, name_len, length = struct.unpack("<IIQ", head[:16])
        start = offset + 16 + name_len
        if magic != MAGIC or name_len < len(name) or start + length > self._size:
            raise ValueError(f"{self._url}: no valid chunk header for {name.decode()} at {offset}")
        if head[16:16 + len(name)] != name:
            raise ValueError(f"{self._url}: the chunk at {offset} is not {name.decode()}")
        return start, length

    def _header(self, fh: BinaryIO, offset: int, name: bytes) -> tuple[int, int]:
        if not 0 <= offset <= self._size - 16 - len(name):
            raise ValueError(f"{self._url}: chunk {name.decode()} at {offset} is outside the file")
        return self._parse_header(_at(fh, self._url, offset, 16 + len(name)), offset, name)

    def _chunk(self, fh: BinaryIO, offset: int, name: bytes, limit: int) -> bytes:
        start, length = self._header(fh, offset, name)
        if length > limit:
            raise ValueError(f"{self._url}: chunk {name.decode()} is {length} bytes, more than {limit}")
        return _at(fh, self._url, start, length)

    def _chunk_map(self, fh: BinaryIO) -> dict[bytes, int]:
        """Chunk name -> offset of its header, from the map the file's last 40 bytes point at."""
        tail = _at(fh, self._url, self._size - 40, 40)
        if tail[:32] != MAP_SIGNATURE:
            raise ValueError(f"{self._url}: no chunk map signature at the end of the file (truncated?)")
        data = self._chunk(fh, struct.unpack("<Q", tail[32:])[0], MAP_NAME, self._size)
        chunks: dict[bytes, int] = {}
        pos = 0
        while True:     # entries: a name ending in "!", then offset and size as uint64; the signature ends them
            stop = data.find(b"!", pos)
            if stop < 0 or stop + 17 > len(data) or data[pos:stop + 1] == MAP_SIGNATURE:
                return chunks
            chunks[data[pos:stop + 1]] = struct.unpack_from("<Q", data, stop + 1)[0]
            pos = stop + 17

    def _variant(self, fh: BinaryIO, name: bytes) -> dict[str, object]:
        if name not in self._chunks:
            raise ValueError(f"{self._url}: the chunk map has no {name.decode()}")
        data = self._chunk(fh, self._chunks[name], name, MAX_META)
        try:
            return _lite_variant(data, 0, len(data))
        except ValueError as e:
            raise ValueError(f"{self._url}: {name.decode()}: {e}") from None

    def _frames(self, fh: BinaryIO, many: Many | None) -> list[int]:
        """Per frame the offset of its first row, after each frame's chunk header is checked."""
        if self._starts is None:
            names = [b"ImageDataSeq|%d!" % k for k in range(self.frames)]
            spans = []
            for name in names:
                offset = self._chunks[name]
                if not 0 <= offset <= self._size - 16 - len(name):
                    raise ValueError(f"{self._url}: chunk {name.decode()} at {offset} is outside the file")
                spans.append((offset, offset + 16 + len(name)))
            starts = []
            for name, (offset, _), head in zip(names, spans, _ranges(fh, self._url, spans, many)):
                start, length = self._parse_header(head, offset, name)
                if length < STAMP + self.shape[1] * self._stride:
                    raise ValueError(f"{self._url}: {name.decode()} holds {length} bytes, less than a time "
                                     f"stamp and {self.shape[1]} rows of {self._stride} bytes")
                starts.append(start + STAMP)
            self._starts = starts
        return self._starts

    def rows(self, fh: BinaryIO, lo: int, hi: int, many: Many | None) -> np.ndarray:
        """Rows [lo, hi) of every component at full width, (c, rows, x): of each pixel the largest value among
        the file's frames. One byte range per frame, asked for together."""
        comp, _, nx = self.shape
        spans = [(start + lo * self._stride, start + hi * self._stride) for start in self._frames(fh, many)]
        out: np.ndarray | None = None
        for buf in _ranges(fh, self._url, spans, many):
            block = np.frombuffer(buf, np.uint8).reshape(hi - lo, self._stride)[:, :self._packed]   # no padding
            frame = np.ascontiguousarray(block).view(self._stored)
            out = frame.astype(self.dtype) if out is None else np.maximum(out, frame, out=out)   # astype copies
        assert out is not None      # a file holds at least one frame (uiSequenceCount >= 1)
        return out.reshape(hi - lo, nx, comp).transpose(2, 0, 1)


# -- TIFF masks

def _open_tiff(fh: BinaryIO) -> tifffile.TiffFile:
    fh.seek(0)                                      # tifffile reads a handle from where it stands
    return tifffile.TiffFile(fh)


class _Tiff:
    """What one TIFF says about the page that is its plane; holds no file handle."""
    kind = "TIFF"
    voxel_size_nm: dict[str, float] | None = None   # a mask is on the grid of the image it labels

    def __init__(self, fh: BinaryIO, url: str, page: int | None):
        self._url = url
        with _open_tiff(fh) as tif:
            self.pages = len(tif.pages)
            series = tif.series[0] if tif.series else None
            self.layout = (f"{self.pages} page(s)" if series is None else
                           f"{self.pages} page(s), which tifffile reads as {len(tif.series)} series, the first "
                           f"with axes {series.axes!r} of shape {tuple(series.shape)}")
            first = tif.pages[0]
            if isinstance(first, tifffile.TiffPage) and first.description:
                self.layout += f"; page 0's description is {_cut(first.description)}"
            self.page = 0 if page is None else page
            if not 0 <= self.page < self.pages:
                raise ValueError(f"{url}: params.page is {page}, and the file holds {self.layout}: the pages "
                                 f"are 0..{self.pages - 1}")
            p = tif.pages[self.page]
            if not isinstance(p, tifffile.TiffPage) or p.axes != "YX":
                raise ValueError(f"{url}: page {self.page} has axes {getattr(p, 'axes', None)!r} "
                                 f"{tuple(getattr(p, 'shape', ()))}; this snippet reads a page of one sample "
                                 "per pixel (YX) as a mask plane")
            self.shape: tuple[int, ...] = (int(p.shape[0]), int(p.shape[1]))
            self.dtype = np.dtype(p.dtype).newbyteorder("=")
            if self.dtype.kind not in "biu":
                raise ValueError(f"{url}: page {self.page} holds samples of type {self.dtype}; this snippet "
                                 "reads masks of an integer or boolean type")

    def says(self) -> str:
        return f"TIFF page {self.page} {self.dtype} {'x'.join(map(str, self.shape))} (y, x)"

    def decoded(self, fh: BinaryIO) -> np.ndarray:
        """The page, decoded whole by tifffile: (y, x)."""
        with _open_tiff(fh) as tif:
            return np.asarray(tif.pages[self.page].asarray()).reshape(self.shape).astype(self.dtype, copy=False)


def _pages_hold(fh: BinaryIO) -> list[np.ndarray] | None:
    """Every page of a mask file, decoded; None for a file whose pages are not all YX or that is too large."""
    with _open_tiff(fh) as tif:
        pages = list(tif.pages)
        if (not all(isinstance(p, tifffile.TiffPage) and p.axes == "YX" for p in pages)
                or sum(int(np.prod(p.shape)) for p in pages) > MEASURED):
            return None
        return [np.asarray(p.asarray()) for p in pages]


def _describe_pages(pages: list[np.ndarray]) -> str:
    """What each page of one mask file holds, and how its objects relate to page 0's."""
    said = []
    first = pages[0]
    for k, page in enumerate(pages):
        on = page != 0
        ids = np.unique(page[on])
        text = (f"page {k}: {page.dtype} {'x'.join(map(str, page.shape))}, {ids.size} nonzero values"
                + (f" ({int(ids.min())}..{int(ids.max())})" if ids.size else "")
                + f" on {int(np.count_nonzero(on))} pixels")
        if k and page.shape == first.shape:
            if np.array_equal(page, first):
                text += ", equal to page 0 in every pixel"
            elif ids.size:
                # an object of this page is an object of page 0 when its pixels are all the pixels of one value there
                there, here = first[on].astype(np.int64), page[on].astype(np.int64)
                pairs, sizes = np.unique(np.stack([there, here]), axis=1, return_counts=True)
                whole = dict(zip(*np.unique(first[first != 0].astype(np.int64), return_counts=True)))
                under: dict[int, list[tuple[int, int]]] = {}    # value here -> (value of page 0, pixels) under it
                for (v, w), n in zip(pairs.T.tolist(), sizes.tolist()):
                    under.setdefault(w, []).append((v, n))
                same = sum(1 for found in under.values()
                           if len(found) == 1 and found[0][0] != 0 and whole.get(found[0][0]) == found[0][1])
                text += (f"; {same} of its {ids.size} objects are objects of page 0 pixel for pixel, "
                         + ("under the same values" if np.array_equal(page[on], first[on]) else "under other values")
                         + (", and page 0 holds no further object" if np.array_equal(on, first != 0) else
                            f", and page 0 holds {len(whole) - same} further object(s)"))
            else:
                text += f", where page 0 holds {np.unique(first[first != 0]).size} object(s)"
        said.append(text)
    return "; ".join(said)


# -- the stack

def _same_size(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(math.isclose(a[k], b[k], rel_tol=1e-6) for k in "yx")


class _Stack:
    def __init__(self, io: IO, urls: list[str], page: int | None):
        self._io, self._urls, self._page = io, urls, page
        self._many: Many | None = getattr(io, "read_many", None)    # absent in a harness pinned before it
        self._files: dict[int, _Nd2 | _Tiff] = {}       # per file, parsed when first read
        self._staged: set[int] = set()                  # files that could not be read by range
        self._last: tuple[int, np.ndarray] | None = None    # the mask page decoded last
        first = self._with(0, lambda fh: self._file(0, fh))
        if isinstance(first, _Nd2):
            if page is not None:
                raise ValueError(f"params.page is {page}, and {urls[0]} is an ND2 file: page chooses the page "
                                 "of a TIFF mask, and an ND2 array takes no page")
            self.axes = "zcyx"
        else:
            if page is None and first.pages > 1:
                raise ValueError(f"{urls[0]} holds {first.layout}. This snippet presents one page of each file "
                                 f"as the file's plane, so params.page is needed: one of 0..{first.pages - 1}, "
                                 f"the same page of every file. {self._pages_say()}")
            self.axes = "zyx"
        self.shape: tuple[int, ...] = (len(urls), *first.shape)
        self.dtype = first.dtype
        self.voxel_size_nm = first.voxel_size_nm        # y and x; z is a file index, not a length
        # An ND2 plane read by range costs the rows of the box (in each frame of its file), a mask plane its
        # page, which is decoded whole; a file that cannot be read by range costs the file.
        self.access = "file" if self._staged else "chunk" if isinstance(first, _Nd2) else "plane"

    def _with(self, k: int, use: Callable[[BinaryIO], T]) -> T:
        """`use` on file k, opened by range; a file that cannot be (a server without Range or Content-Length:
        NeedsFetch at open or at the first read) is staged whole."""
        if k not in self._staged:
            try:
                with self._io.open(self._urls[k]) as fh:
                    return use(fh)
            except NeedsFetch:
                self._staged.add(k)
        with open(self._io.fetch(self._urls[k]), "rb") as fh:
            return use(fh)

    def _file(self, k: int, fh: BinaryIO) -> _Nd2 | _Tiff:
        """File k's layout, checked against the first file's."""
        if k not in self._files:
            url = self._urls[k]
            fh.seek(0)
            f = _Tiff(fh, url, self._page) if fh.read(4) in TIFF_MAGIC else _Nd2(fh, url)
            if k > 0:
                first = self._files[0]
                if (f.kind != first.kind or f.shape != first.shape or f.dtype != first.dtype
                        or not _same_size(f.voxel_size_nm, first.voxel_size_nm)):
                    raise ValueError(f"{url}: {f.says()}, but the first file ({self._urls[0]}) is "
                                     f"{first.says()}. The files of one array must agree: bind those of another "
                                     "size or pixel size as an array of their own, each with a glob that "
                                     "matches only its files")
                if isinstance(f, _Tiff) and self._page is None and f.pages > 1:
                    raise ValueError(f"{url} holds {f.layout}, and the first file ({self._urls[0]}) one page; "
                                     "params.page says which page of every file is its plane")
            self._files[k] = f
        return self._files[k]

    def _pages_say(self) -> str:
        """What the pages hold in the first file of the array that has a nonzero pixel, for the choice of
        params.page: only an error says this, an opened array has read no pixel."""
        empty = 0
        for k in range(min(len(self._urls), LOOKED_AT)):
            pages = self._with(k, _pages_hold)
            if pages is None:
                break
            if any(np.any(p) for p in pages):
                before = f" (the {empty} file(s) before it are 0 in every pixel)" if empty else ""
                return f"In {self._urls[k]}{before}: {_describe_pages(pages)}"
            empty += 1
        return (f"The first {empty} file(s) are 0 in every pixel of every page" if empty else
                "The pages were not decoded to say more (a page with several samples, or a large file)")

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane k at full width: (c, rows, x) of an ND2 file, (rows, x) of a mask."""
        def use(fh: BinaryIO) -> np.ndarray:
            f = self._file(k, fh)
            if isinstance(f, _Nd2):
                return f.rows(fh, lo, hi, None if k in self._staged else self._many)
            if self._last is None or self._last[0] != k:
                self._last = (k, f.decoded(fh))
            return self._last[1][lo:hi]
        return self._with(k, use)

    def _plane(self, k: int, index: tuple[int | slice, ...]) -> np.ndarray:
        y, x = index[-2:]
        ny = self.shape[-2]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty(self.shape[1:], self.dtype)[index]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        out = self._rows(k, lo, hi)[index[:-2]]
        if not isinstance(y, slice):
            out = out[..., 0, :]
        elif rows.step != 1:
            out = out[..., np.asarray(rows) - lo, :]
        return np.array(out[..., x], dtype=self.dtype, order="C")   # a copy: it does not hold a whole page

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], index)     # IndexError when out of range, like numpy
        planes = [self._plane(k, index) for k in range(len(self._urls))[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *index)]


def open_array(src: Source, io: IO) -> Array:
    page = src.params.get("page")
    if isinstance(page, bool) or not isinstance(page, int | None) or (page is not None and page < 0):
        raise ValueError(f"params.page is the number of a TIFF mask's page, counted from 0; got {page!r}")
    params = src.params
    return _Stack(io, _planes(io, list(src.urls), params.get("glob"), params.get("pair"), params.get("count")), page)
