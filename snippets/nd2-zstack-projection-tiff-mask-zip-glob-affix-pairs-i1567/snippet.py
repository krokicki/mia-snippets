"""A set of Nikon ND2 z stacks (NIS-Elements, "Ver3.0" chunk container), each presented as one plane: the
maximum over the file's z frames, per component. One file per z plane and the components as c: zcyx. Also the
single-page TIFF masks that were drawn on those projections, one file per plane: zyx.

The files of an array are named by glob urls, `<zip url>::<glob>` over a zip's members or `<dir url>/::<glob>`
over an HTTP directory index. A file's stem is what the glob's wildcards stand for: its path without the text
before the glob's first wildcard and the text after its last one, so `raw_images/*.nd2` and
`cleaned_images/C1-MAX_*.tif` give `stack 001.nd2` and `C1-MAX_stack 001.tif` the same stem. `params.pair`
names the urls of the other arrays; a file is then kept only when every one of them holds a file of the same
stem, and the planes of all of them are ordered by stem, so plane k of a mask array is the mask of plane k of
the images.

The `nd2` package is not on the harness allowlist, so the container is parsed here. An ND2 file is a run of
chunks, each a 16-byte header (magic 0x0ABECEDA, name length, data length, little-endian), a NUL-padded name
ending in "!" and the data. The file's last 40 bytes point at a chunk map (name -> offset). Read from it:

- `ImageAttributesLV!`: width, height, row stride, components, bit depth, frame count, compression;
- `ImageMetadataLV!`: the experiment, a chain of loops, which must say that the frames are one z stack;
- `ImageCalibrationLV|0!`: the pixel size (um), when the file states a valid one;
- `ImageDataSeq|<frame>!`: an 8-byte time stamp, then the rows of the frame, components interleaved (y, x, c).

The `LV` chunks are in Nikon's "lite variant" encoding, decoded by `_lite_variant`. `open_array` lists the
containers and reads the first file's metadata; every other file is opened when a plane of it is read. A
deflated zip member cannot be read by range and is taken whole. A read of an ND2 plane takes the rows of its
region in every frame of the file and keeps the largest value of each pixel. A read of a mask plane decodes
the file's page.
"""
import math
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nd2-zstack-projection-tiff-mask-zip-glob-affix-pairs-i1567"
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
NAMED = 6                   # names an error gives of a folder, or of the stems without a partner
FOLDERS = 12                # folders of a container an error describes
SOURCES = ("Files are chosen by glob urls, `<zip url>::<glob>` over a zip's members (their paths in the zip) or "
           "`<dir url>/::<glob>` over the names of an HTTP directory index, in fnmatch syntax (`*` crosses `/`), "
           "e.g. 'https://host/Pig%201.zip::Pig 1/Pig 1 EDL/raw_images/*.nd2'. A file's stem is its path "
           "without the text before the glob's first wildcard and the text after its last one")
T = TypeVar("T")
Many = Callable[[list[tuple[str, int, int]]], list[bytes | None]]   # io.read_many


# -- urls: the files of a glob, and the files of several globs that share a stem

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


def _holds(names: list[str]) -> str:
    """The folders that a container's files lie in, with the number of files and the first names of each."""
    folders: dict[str, list[str]] = {}
    for name in names:
        folder, _, last = name.rpartition("/")
        if last and not name.startswith("__MACOSX/"):       # not a folder's own entry, not a macOS resource fork
            folders.setdefault(folder + "/" if folder else "", []).append(last)
    shown = [f"{_cut(f) if f else 'at the top'} ({len(found)} files: {_few(sorted(found)[:2])})"
             for f, found in sorted(folders.items())[:FOLDERS]]
    return (f"it holds {sum(map(len, folders.values()))} files in {len(folders)} folders, "
            f"{'the first of them' if len(folders) > FOLDERS else 'which are'} {'; '.join(shown)}")


def _matches(io: IO, url: str, what: str) -> dict[str, str]:
    """{stem: file url} of the files that a glob url stands for: a file's stem is its path in the container
    without the text before the glob's first wildcard and the text after its last one."""
    container, glob = _split(url)
    if glob is None or not any(ch in glob for ch in WILDCARDS):
        raise ValueError(f"{what}: {url!r} is no glob url (no `::<glob>` with a wildcard). {SOURCES}")
    names = io.list(container)
    found = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, glob))
    if not found:
        raise ValueError(f"{what}: no file of {container} matches {glob!r}: {_holds(names)}. {SOURCES}")
    head = glob[:min(glob.find(ch) for ch in WILDCARDS if ch in glob)]
    tail = glob[max(glob.rfind(ch) for ch in "*?]") + 1:]
    stems: dict[str, str] = {}
    for name in found:
        if len(name) < len(head) + len(tail) or not (name.startswith(head) and name.endswith(tail)):
            raise ValueError(f"{what}: {_cut(name)} matches {glob!r} but does not begin with {head!r} and end "
                             f"with {tail!r}, the glob's text before its first and after its last wildcard; "
                             "write the glob without brackets around a literal")
        stem = name[len(head):len(name) - len(tail)]
        if stem in stems:       # cannot happen while a container's names are distinct; kept as a check
            raise ValueError(f"{what}: two files of {url!r} have the stem {_cut(stem)}")
        stems[stem] = container + name if container.endswith("/") else f"{container}::{name}"
    return stems


def _stems(io: IO, urls: list[str], what: str) -> dict[str, str]:
    """{stem: file url} of the files that the glob urls of one array stand for."""
    stems: dict[str, str] = {}
    for url in urls:
        found = _matches(io, url, what)
        for stem in sorted(found.keys() & stems.keys()):
            raise ValueError(f"{what}: {_cut(stems[stem])} and {_cut(found[stem])} have the same stem "
                             f"{_cut(stem)}; an array holds one file per stem, so give each url a glob whose "
                             "wildcards stand for what tells its files from the other urls'")
        stems.update(found)
    return stems


def _strings(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)


def _planes(io: IO, urls: list[str], pair: object, only: object, exclude: object, count: object) -> list[str]:
    """The file of each plane: without `pair`, `only` and `exclude` the files of the urls in url order (a
    glob's by stem), otherwise the files whose stem every array of `pair` holds too, a pattern of `only`
    matches (when given) and no pattern of `exclude` matches, by stem."""
    if not urls:
        raise ValueError(f"{NAME} needs at least one url")
    if isinstance(count, bool) or not isinstance(count, int | None) or (count is not None and count < 1):
        raise ValueError(f"params.count is the number of planes, a whole number from 1; got {count!r}")
    for key, patterns in (("only", only), ("exclude", exclude)):
        if patterns is not None and not _strings(patterns):
            raise ValueError(f"params.{key} is a list of fnmatch patterns over the stems of the files that are "
                             f"{'kept' if key == 'only' else 'left out'}, e.g. ['* 017', '* 04?']; got "
                             f"{patterns!r:.300}")
    if pair is None and only is None and exclude is None:
        files: list[str] = []
        for url in urls:
            if any(ch in (_split(url)[1] or "") for ch in WILDCARDS):
                files += [u for _, u in sorted(_matches(io, url, "the array's urls").items())]
            else:
                files.append(url)       # a file by itself
        if len(set(files)) != len(files):
            raise ValueError("the urls (after glob expansion) name the same file twice")
        if count is not None and count != len(files):
            raise ValueError(f"params.count is {count}, and the urls stand for {len(files)} files: "
                             f"{_few(files)}. A changed listing would shift z, so give the count that is "
                             "meant after looking at the files")
        return files
    arrays = [[p] if isinstance(p, str) else p for p in pair] if isinstance(pair, list) else []
    if pair is not None and not (arrays and all(_strings(a) for a in arrays)):
        raise ValueError("params.pair is a list with one entry per other array whose files pair with this "
                         "array's: that array's glob url, or the list of its glob urls, e.g. "
                         "['https://host/Pig%201.zip::Pig 1/Pig 1 EDL/cleaned_images/C1-MAX_*.tif']; got "
                         f"{pair!r:.300}. {SOURCES}")
    mine = _stems(io, urls, "the array's urls")
    theirs = [_stems(io, a, f"params.pair[{i}]") for i, a in enumerate(arrays)]
    sides = [("the array's urls", mine)] + [(f"params.pair[{i}]", stems) for i, stems in enumerate(theirs)]
    both = sorted(set(mine).intersection(*theirs))
    if not both:
        said = "; ".join(f"{what}: {len(stems)} files, the stems beginning {_few(sorted(stems)[:3])}"
                         for what, stems in sides)
        raise ValueError("no stem is held by this array and by every array of params.pair. Files pair when "
                         "their stems are equal, so put what the names of one side have and the other's lack (a "
                         f"prefix such as 'C1-MAX_', a folder, an ending) into the globs' fixed text. {said}. "
                         f"{SOURCES}")
    held = f"{len(both)} stems {'this array and every array of params.pair hold' if arrays else 'of the urls'}"
    hits: dict[str, set[str]] = {}
    for key, patterns in (("only", only), ("exclude", exclude)):
        hits[key] = set()
        for pattern in patterns if isinstance(patterns, list) else []:
            hit = [s for s in both if fnmatchcase(s, pattern)]
            if not hit:     # a pattern that chooses nothing is a mistake, or a listing that changed
                raise ValueError(f"params.{key}: {pattern!r} matches none of the {held} ({_few(both)}); a "
                                 "pattern is matched against the whole stem (fnmatch)")
            hits[key].update(hit)
    kept = [s for s in both if (only is None or s in hits["only"]) and s not in hits["exclude"]]
    if not kept:
        raise ValueError(f"params.only {only!r:.300} and params.exclude {exclude!r:.300} leave none of the {held} "
                         f"({_few(both)})")
    if count is not None and count != len(kept):
        alone = "; ".join(f"{what}: {len(stems) - len(both)} of {len(stems)} files without a partner"
                          + (f" ({_few(sorted(set(stems) - set(both)))})" if len(stems) > len(both) else "")
                          for what, stems in sides)
        raise ValueError(f"params.count is {count}, and {len(kept)} planes are left of the {held} after "
                         f"params.only and params.exclude. {alone}. A changed listing would shift z, so give "
                         "the count that is meant after looking at these")
    return [mine[s] for s in kept]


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
    """What one single-page TIFF mask says about itself; holds no file handle."""
    kind = "TIFF"
    voxel_size_nm: dict[str, float] | None = None   # a mask is on the grid of the image it labels

    def __init__(self, fh: BinaryIO, url: str):
        with _open_tiff(fh) as tif:
            pages = len(tif.pages)
            p = tif.pages[0]
            if pages != 1 or not isinstance(p, tifffile.TiffPage) or p.axes != "YX":
                series = tif.series[0] if tif.series else None
                layout = "" if series is None else (f", which tifffile reads as {len(tif.series)} series, the "
                                                    f"first with axes {series.axes!r} of shape {tuple(series.shape)}")
                raise ValueError(f"{url}: {pages} page(s){layout}; page 0 has axes {getattr(p, 'axes', None)!r}. "
                                 "This snippet reads a TIFF of one page with one sample per pixel (YX) as a mask "
                                 "plane: a projection TIFF with a page per channel is not a mask (the ND2 stack "
                                 "it was made from is read as the image), and a mask on one page of several is "
                                 "read by nd2-zstack-projection-tiff-page-mask-pairs-i1365 (params.page)")
            self.shape: tuple[int, ...] = (int(p.shape[0]), int(p.shape[1]))
            self.dtype = np.dtype(p.dtype).newbyteorder("=")
            if self.dtype.kind not in "biu":
                raise ValueError(f"{url}: the page holds samples of type {self.dtype}; this snippet reads masks "
                                 "of an integer or boolean type")

    def says(self) -> str:
        return f"TIFF {self.dtype} {'x'.join(map(str, self.shape))} (y, x)"

    def decoded(self, fh: BinaryIO) -> np.ndarray:
        """The page as stored (no photometric interpretation: an inverting LUT changes no value), decoded whole
        by tifffile: (y, x)."""
        with _open_tiff(fh) as tif:
            return np.asarray(tif.pages[0].asarray()).reshape(self.shape).astype(self.dtype, copy=False)


# -- the stack

def _same_size(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(math.isclose(a[k], b[k], rel_tol=1e-6) for k in "yx")


class _Stack:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._many: Many | None = getattr(io, "read_many", None)    # absent in a harness pinned before it
        self._files: dict[int, _Nd2 | _Tiff] = {}       # per file, parsed when first read
        self._staged: set[int] = set()                  # files that could not be read by range
        self._last: tuple[int, np.ndarray] | None = None    # the mask page decoded last
        first = self._with(0, lambda fh: self._file(0, fh))
        self.axes = "zcyx" if isinstance(first, _Nd2) else "zyx"
        self.shape: tuple[int, ...] = (len(urls), *first.shape)
        self.dtype = first.dtype
        self.voxel_size_nm = first.voxel_size_nm        # y and x; z is a file index, not a length
        # A file that cannot be read by range (a deflated zip member) costs the file. Read by range, an ND2
        # plane costs the rows of the box (in each frame of its file) and a mask plane its page, decoded whole.
        self.access = "file" if self._staged else "chunk" if isinstance(first, _Nd2) else "plane"

    def _with(self, k: int, use: Callable[[BinaryIO], T]) -> T:
        """`use` on file k, opened by range; a file that cannot be (a deflated zip member, a server without
        Range or Content-Length: NeedsFetch at open or at the first read) is staged whole."""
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
            f = _Tiff(fh, url) if fh.read(4) in TIFF_MAGIC else _Nd2(fh, url)
            if k > 0:
                first = self._files[0]
                if (f.kind != first.kind or f.shape != first.shape or f.dtype != first.dtype
                        or not _same_size(f.voxel_size_nm, first.voxel_size_nm)):
                    raise ValueError(f"{url}: {f.says()}, but the first file ({self._urls[0]}) is "
                                     f"{first.says()}. The files of one array must agree, since an array states "
                                     "one shape and one pixel size: leave this file's stem out with "
                                     "params.exclude on every array of its group, and bind it (and the others "
                                     "like it) as a group of its own, the same globs with params.only")
            self._files[k] = f
        return self._files[k]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane k at full width: (c, rows, x) of an ND2 file, (rows, x) of a mask."""
        def use(fh: BinaryIO) -> np.ndarray:
            f = self._file(k, fh)
            if isinstance(f, _Nd2):     # io.read_many takes plain urls only: no staged file, no zip member
                plain = k not in self._staged and _split(self._urls[k])[1] is None
                return f.rows(fh, lo, hi, self._many if plain else None)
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
    params = src.params
    return _Stack(io, _planes(io, list(src.urls), params.get("pair"), params.get("only"), params.get("exclude"),
                              params.get("count")))
