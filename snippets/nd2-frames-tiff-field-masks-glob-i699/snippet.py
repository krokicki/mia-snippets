"""A set of multi-frame Nikon ND2 files (NIS-Elements, "Ver3.0" chunk container) chosen by a glob over an HTTP
directory index, read as one array: every frame of every file is one z plane and the components are c (zcyx),
files in name order and the frames of a file in file order. Also the masks of those frames, one single-page YX
TIFF per frame in a folder named after its ND2 file (`0X.nd2` frame k -> `0X/0X-<k+1 as 001>-Mask.tif`), stacked
in the same order (zyx): an array with `read: masks` takes the same url as the images and finds each frame's
mask through the name template `params.masks`.

The `nd2` package is not on the harness allowlist, so the container is parsed here. An ND2 file is a run of
chunks, each a 16-byte header (magic 0x0ABECEDA, name length, data length, little-endian), a NUL-padded name
ending in "!" and the data. The file's last 40 bytes point at a chunk map (name -> offset). Read from it:

- `ImageAttributesLV!`: width, height, row stride, components, bit depth, frame count, compression;
- `ImageCalibrationLV|0!`: the pixel size (um), when the file states a valid one;
- `ImageDataSeq|k!`, k from 0: an 8-byte time stamp, then the rows of frame k, components interleaved (y, x, c).

The two `LV` chunks are in Nikon's "lite variant" encoding, decoded by `_lite_variant`. `open_array` reads the
directory listings and, of every ND2 file, the chunk map and the attributes (its frame count is the number of
planes it adds); pixels, the masks' pages and the pixel size of every file but the first are read when a plane
is. `read` asks for the rows of its region as one byte range.

That is some four requests per ND2 file before the first pixel, each on a connection of its own. A step that
still fails in transit after the harness's own attempts (a proxy's 502 for the tunnel, a dropped connection, a
timeout, a 5xx) is made again here, a few times (`_again`); nothing else is.
"""
import math
import re
import struct
import time
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nd2-frames-tiff-field-masks-glob-i699"
MAGIC = 0x0ABECEDA
MAP_SIGNATURE = b"ND2 CHUNK MAP SIGNATURE 0000001!"     # the file's last 40 bytes: this, then the map's offset
MAP_NAME = b"ND2 FILEMAP SIGNATURE NAME 0001!"          # name of the chunk map's chunk
ATTRIBUTES, CALIBRATION, FRAME = b"ImageAttributesLV!", b"ImageCalibrationLV|0!", b"ImageDataSeq|%d!"
STAMP = 8                   # the float64 (ms) before a frame's pixels
MAX_META = 16 << 20         # the largest attributes or calibration chunk decoded (they are a few hundred bytes)
MAX_DEPTH = 16              # nesting of a lite variant
SCALARS = {2: "<i", 3: "<I", 4: "<q", 5: "<Q", 6: "<d", 7: "<Q"}    # lite variant type -> struct format
COMPRESSION = {0: "lossless (zlib)", 1: "lossy"}                    # eCompression; 2 is none
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
EXAMPLE = "'{name}/{name}-{field}-Mask.tif'"
LISTED = 60                 # the most files an error describes one by one
WAITS = (2.0, 10.0, 30.0, 60.0)     # seconds before each further try of a step that failed in transit
T = TypeVar("T")


# -- transport

def _transient(e: BaseException) -> bool:
    """A failure of the transfer and not of the file: the HTTP client's transport errors (a proxy that answers
    502 for the tunnel, a connection refused, dropped or cut inside a body, a timeout) and a 5xx answer. Told by
    class name, since a snippet may not import the client. A 4xx (a 404, a 429 the harness has waited on), the
    byte cap, a host that is not allowed and everything a file says are not."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int) and status >= 500)


def _again(step: Callable[[], T]) -> T:
    """`step()`, made again after each of WAITS while it fails in transit; the failure of the last try is
    raised, and any other error at once. The harness has by then asked four times within 21 s for the request
    that failed; what it cached of the step is not asked for again."""
    for wait in WAITS:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            time.sleep(wait)
    return step()


def _list(io: IO, url: str) -> list[str]:
    return _again(lambda: io.list(url))


# -- urls and listings

def _split(url: str) -> tuple[str, str | None]:
    """(container, member or glob) of `<container>::<member>`, or (url, None): the `::` of the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _cut(name: str) -> str:
    return repr(name if len(name) <= 80 else name[:77] + "...")


def _some(names: list[str], n: int = 8) -> str:
    return ", ".join(_cut(x) for x in names[:n]) + (f", ... ({len(names)} in all)" if len(names) > n else "")


def _offers(names: list[str]) -> str:
    """What a folder holds, for an error: its files by extension, and its subfolders."""
    folders = [n for n in names if n.endswith("/")]
    kinds: dict[str, list[str]] = {}
    for n in names:
        if not n.endswith("/"):
            kinds.setdefault("*" + (n[n.rfind("."):] if "." in n else ""), []).append(n)
    parts = [f"{len(v)} x {_cut(k)} (e.g. {_cut(v[0])})" for k, v in sorted(kinds.items())[:12]]
    if len(kinds) > 12:
        parts.append(f"... and {len(kinds) - 12} more kinds")
    if folders:
        parts.append("subfolders " + _some(folders, 12))
    return "; ".join(parts) or "nothing"


def _ranges(numbers: list[int]) -> str:
    """Sorted numbers as runs: [1, 2, 3, 5] -> '1-3, 5'."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def _nd2_urls(io: IO, urls: tuple[str, ...]) -> list[tuple[str, str, str]]:
    """(file url, its folder's url, its name without the extension) of every ND2 file the urls stand for: a glob
    over a directory index as its matches sorted by name (io.expand), a plain url as itself; in url order."""
    out: list[tuple[str, str, str]] = []
    for url in urls:
        container, pattern = _split(url)
        if pattern is not None and not container.endswith("/"):
            raise ValueError(f"{url!r}: {NAME} reads the files of an HTTP directory index, `<dir url>/::<glob>` "
                             "(e.g. 'https://host/run/::*.nd2') or plain file urls, not zip members")
        try:
            files = _again(lambda: io.expand(url))
        except ValueError as e:     # a glob that matches nothing: say what is there
            raise ValueError(f"{e}. {container} holds: {_offers(_list(io, container))}") from None
        for u in files:
            folder, _, base = u.rpartition("/")
            out.append((u, folder + "/", base[:base.rfind(".")] if "." in base else base))
    if not out:
        raise ValueError(f"{NAME} needs at least one url")
    keys = [(folder, name) for _, folder, name in out]
    if len(set(keys)) != len(keys):
        twice = sorted({f + n for f, n in keys if keys.count((f, n)) > 1})
        raise ValueError(f"the urls name the same file twice, or two files of one folder that differ only in their "
                         f"extension: {_some(twice)}; a mask is found through the file's name without extension")
    return out


# -- the masks' name template

class _Template:
    """`params.masks`: where the mask of one frame lies, relative to the folder of its ND2 file. `{name}` is the
    ND2 file's name without its extension and `{field}` the frame's number from 1, written in digits with any
    number of leading zeros; a `*` in the file's name stands for any text."""

    def __init__(self, text: object):
        if not isinstance(text, str) or not text:
            raise ValueError(f"params.masks must be a name template such as {EXAMPLE}, got {text!r}")
        *self._folders, self._file = text.split("/")
        bad = [p for p in PLACEHOLDER.findall(text) if p not in ("name", "field")]
        stray = "{" in PLACEHOLDER.sub("", text) or "}" in PLACEHOLDER.sub("", text)
        if (bad or stray or "::" in text or any(p in ("", ".", "..") or "*" in p for p in self._folders)
                or self._file.count("{field}") != 1 or "*{field}" in self._file or "{field}*" in self._file
                or any("{field}" in p for p in self._folders)):
            raise ValueError(
                f"params.masks {text!r} does not fit. It is the mask's path relative to the folder of its ND2 file, "
                f"with the placeholders {{name}} (the ND2 file's name without '.nd2') and {{field}} (the frame's "
                f"number from 1, any zero padding): {{field}} exactly once, in the file's name and not in a folder's; "
                f"no other placeholder, no empty, '.' or '..' folder. A '*' stands for any text, in the file's name "
                f"only and not next to {{field}}. E.g. {EXAMPLE}, or '{{name}}/*-{{field}}-Mask.tif' where the "
                "masks' names do not all begin with their ND2 file's")
        self.text = text

    def folder(self, name: str) -> list[str]:
        return [p.replace("{name}", name) for p in self._folders]

    def fields(self, name: str, listing: list[str]) -> tuple[dict[int, str], list[str]]:
        """({field number: file name}, the folder's other files) of a mask folder's listing for one ND2 file."""
        parts = PLACEHOLDER.split(self._file)       # literal, placeholder, literal, ...
        pattern = "".join(".*".join(map(re.escape, p.split("*"))) if i % 2 == 0
                          else "([0-9]+)" if p == "field" else re.escape(name) for i, p in enumerate(parts))
        found: dict[int, str] = {}
        other: list[str] = []
        for entry in listing:
            m = None if entry.endswith("/") else re.fullmatch(pattern, entry)
            if m is None:
                other.append(entry)
                continue
            if int(m.group(1)) in found:
                raise ValueError(f"{_cut(found[int(m.group(1))])} and {_cut(entry)} are both the mask of field "
                                 f"{int(m.group(1))} of {name!r} by params.masks {self.text!r}")
            found[int(m.group(1))] = entry
        return found, other


# -- ND2

def _at(fh: BinaryIO, url: str, offset: int, n: int) -> bytes:
    fh.seek(offset)
    buf = fh.read(n)
    if len(buf) != n:
        raise ValueError(f"{url}: file ends inside bytes {offset}..{offset + n}")
    return buf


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
    """What one ND2 file says about its frames, from its chunk map and attributes; holds no file handle."""

    def __init__(self, fh: BinaryIO, url: str):
        self.url = url
        self._size = fh.seek(0, 2)
        if self._size < 16 + 40:
            raise ValueError(f"{url}: {self._size} bytes, too short for an ND2 file")
        self._chunks = self._chunk_map(fh)
        if ATTRIBUTES not in self._chunks:
            raise ValueError(f"{url}: the chunk map has no {ATTRIBUTES.decode()} (it names "
                             f"{_some(sorted(n.decode('latin-1') for n in self._chunks))}); only the 'Ver3.0' "
                             "container with lite variant metadata is read, not the older XML-based one")
        attrs = self._variant(fh, ATTRIBUTES).get("SLxImageAttributes")
        if not isinstance(attrs, dict):
            raise ValueError(f"{url}: {ATTRIBUTES.decode()} has no SLxImageAttributes")
        try:
            nx, ny, comp = (self._count(attrs, k) for k in ("uiWidth", "uiHeight", "uiComp"))
            bits, self.frames = self._count(attrs, "uiBpcInMemory"), self._count(attrs, "uiSequenceCount")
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
        missing = [k for k in range(self.frames) if FRAME % k not in self._chunks]
        if missing:
            raise ValueError(f"{url}: the file states {self.frames} frames (uiSequenceCount) but its chunk map has "
                             f"no ImageDataSeq chunk for frame(s) {_ranges(missing)}: an acquisition that was "
                             "stopped early, or a truncated file")
        self._starts: dict[int, int] = {}       # frame -> offset of its first row, once its chunk was checked

    @staticmethod
    def _count(attrs: dict, key: str) -> int:
        value = attrs[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 1 << 31:
            raise ValueError(f"SLxImageAttributes.{key} is {value!r}")
        return value

    def _header(self, fh: BinaryIO, offset: int, name: bytes) -> tuple[int, int]:
        """(data offset, data length) of the chunk whose header is at `offset`, which must be named `name`."""
        if not 0 <= offset <= self._size - 16:
            raise ValueError(f"{self.url}: chunk {name.decode()} at {offset} is outside the file")
        magic, name_len, length = struct.unpack("<IIQ", _at(fh, self.url, offset, 16))
        start = offset + 16 + name_len
        if magic != MAGIC or name_len < len(name) or start + length > self._size:
            raise ValueError(f"{self.url}: no valid chunk header for {name.decode()} at {offset}")
        if _at(fh, self.url, offset + 16, len(name)) != name:
            raise ValueError(f"{self.url}: the chunk at {offset} is not {name.decode()}")
        return start, length

    def _chunk(self, fh: BinaryIO, offset: int, name: bytes, limit: int) -> bytes:
        start, length = self._header(fh, offset, name)
        if length > limit:
            raise ValueError(f"{self.url}: chunk {name.decode()} is {length} bytes, more than {limit}")
        return _at(fh, self.url, start, length)

    def _chunk_map(self, fh: BinaryIO) -> dict[bytes, int]:
        """Chunk name -> offset of its header, from the map the file's last 40 bytes point at."""
        tail = _at(fh, self.url, self._size - 40, 40)
        if tail[:32] != MAP_SIGNATURE:
            raise ValueError(f"{self.url}: not an ND2 file of the 'Ver3.0' chunk container (no chunk map signature "
                             "at its end): another format, the older JPEG2000-based ND2, or a truncated file")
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
        data = self._chunk(fh, self._chunks[name], name, MAX_META)
        try:
            return _lite_variant(data, 0, len(data))
        except ValueError as e:
            raise ValueError(f"{self.url}: {name.decode()}: {e}") from None

    def voxel_size_nm(self, fh: BinaryIO) -> dict[str, float] | None:
        """y and x from the calibration chunk, or None when the file states no valid pixel size."""
        if CALIBRATION not in self._chunks:
            return None
        cal = self._variant(fh, CALIBRATION).get("SLxCalibration")
        um = cal.get("dCalibration") if isinstance(cal, dict) else None
        # dAspect other than 1 is not interpreted (which axis it scales is not documented): no voxel size
        if (isinstance(cal, dict) and cal.get("bValid") is True and isinstance(um, float)
                and math.isfinite(um) and um > 0 and cal.get("dAspect", 1.0) == 1.0):
            return {"y": um * 1000.0, "x": um * 1000.0}
        return None

    def rows(self, fh: BinaryIO, frame: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of every component of one frame at full width, (c, rows, x): one byte range."""
        comp, ny, nx = self.shape
        if frame not in self._starts:
            name = FRAME % frame
            start, length = self._header(fh, self._chunks[name], name)
            if length < STAMP + ny * self._stride:
                raise ValueError(f"{self.url}: {name.decode()} holds {length} bytes, less than a time stamp and "
                                 f"{ny} rows of {self._stride} bytes")
            self._starts[frame] = start + STAMP
        buf = _at(fh, self.url, self._starts[frame] + lo * self._stride, (hi - lo) * self._stride)
        block = np.frombuffer(buf, np.uint8).reshape(hi - lo, self._stride)[:, :self._packed]   # drop row padding
        return np.ascontiguousarray(block).view(self._stored).reshape(hi - lo, nx, comp).transpose(2, 0, 1)


# -- TIFF masks

class _Tiff:
    """What one TIFF says about its one YX page; holds no file handle."""

    def __init__(self, fh: BinaryIO, url: str):
        self.url = url
        fh.seek(0)                                  # tifffile reads a handle from where it stands
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url}: not a TIFF ({e}); params.masks names single-page YX TIFF masks") from None
        with tif:
            series, page = tif.series[0], tif.pages[0]
            if len(tif.series) != 1 or series.axes != "YX":
                raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.series)} "
                                 "series; this snippet reads single-page YX TIFFs (one mask per frame)")
            self.shape: tuple[int, ...] = (int(series.shape[0]), int(series.shape[1]))
            self.dtype = np.dtype(series.dtype).newbyteorder("=")
            if self.dtype.kind not in "biu":
                raise ValueError(f"{url}: TIFF samples of type {self.dtype}; a mask is of an integer or boolean type")
            self._stored = self.dtype.newbyteorder(tif.byteorder)
            # uncompressed samples stored in one run, row after row: rows can be asked for as a byte range
            plain = (bool(page.is_contiguous) and int(page.compression) == 1 and int(page.predictor) == 1
                     and int(page.fillorder) == 1 and not page.is_tiled
                     and sum(page.databytecounts) == self.shape[0] * self.shape[1] * self.dtype.itemsize)
            self._data = int(page.dataoffsets[0]) if plain else None

    def rows(self, fh: BinaryIO, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) at full width, (rows, x): one byte range of an uncompressed page whose strips follow
        each other; any other page (PackBits and other compressions, tiled, strips apart) is decoded whole."""
        nx = self.shape[1]
        if self._data is None:
            fh.seek(0)
            with tifffile.TiffFile(fh) as tif:
                return np.asarray(tif.pages[0].asarray()).reshape(self.shape)[lo:hi]
        row = nx * self._stored.itemsize
        return np.frombuffer(_at(fh, self.url, self._data + lo * row, (hi - lo) * row), self._stored).reshape(-1, nx)


# -- the planes: (file, frame) pairs, and their masks

class _Files:
    """The ND2 files of an array and its planes. Opens every ND2 file once (chunk map and attributes) for its
    frame count; with `template`, lists every file's mask folder and keeps the planes that have both."""

    def __init__(self, io: IO, urls: tuple[str, ...], template: _Template | None, names: dict[str, str],
                 unpaired: str, masks_only: bool):
        self._io = io
        self._staged: set[str] = set()                  # urls that could not be read by range
        named = _nd2_urls(io, urls)
        if template is None and masks_only:
            raise ValueError(self._needs_template(named))
        unknown = sorted(names.keys() - {name for _, _, name in named})
        if unknown:
            raise ValueError(f"params.names has {_some(unknown)}, which no ND2 file of the array is named (without "
                             f"its extension); they are {_some(sorted({name for _, _, name in named}), 40)}")
        used = [(folder, names.get(name, name)) for _, folder, name in named]
        if len(set(used)) != len(used):
            twice = sorted({f + n for f, n in used if used.count((f, n)) > 1})
            raise ValueError(f"by params.names two ND2 files of one folder have the same masks' name: {_some(twice)}")
        self.nd2s = [self.use(url, lambda fh, url=url: _Nd2(fh, url)) for url, _, _ in named]
        self.labels = [url[len(folder):] if len({f for _, f, _ in named}) == 1 else url for url, folder, _ in named]
        first = self.nd2s[0]
        if any(f.shape != first.shape or f.dtype != first.dtype for f in self.nd2s):
            kinds: dict[str, list[str]] = {}
            for f, label in zip(self.nd2s, self.labels):
                kinds.setdefault(f"{f.dtype} {'x'.join(map(str, f.shape))} (c, y, x)", []).append(label)
            raise ValueError("the ND2 files of one array must agree in size and type, but they are: "
                             + "; ".join(f"{k}: {_some(v)}" for k, v in kinds.items())
                             + ". Bind each kind as an array of its own, with a glob that matches only its files")
        self.planes: list[tuple[int, int]] = []         # (index of the file, frame in it), in z order
        self.masks: list[str] = []                      # with a template: each plane's mask url
        self._says: list[str] = []                      # per file, what it holds: for errors
        if template is None:
            self.planes = [(i, k) for i, f in enumerate(self.nd2s) for k in range(f.frames)]
            self._says = [f"{label} {f.frames}" for f, label in zip(self.nd2s, self.labels)]
            return
        differ = []
        claimed = {folder + "/".join(template.folder(names.get(name, name))[:1]) + "/" for _, folder, name in named}
        for i, ((_, folder, name), f, label) in enumerate(zip(named, self.nd2s, self.labels)):
            name = names.get(name, name)                # what the masks call this file
            where = "/".join(template.folder(name))
            url = self._folder(folder, template.folder(name))
            found, other = template.fields(name, _list(io, url)) if url is not None else ({}, [])
            if url is None:
                free = [n for n in _list(io, folder) if n.endswith("/") and folder + n not in claimed]
                has = f"no folder {where + '/'!r}" + (
                    f" (subfolders there that no ND2 file is named after: {_some(free)}; params.names says which "
                    f"name the masks use for a file)" if free else "")
            elif found:
                has = f"masks of fields {_ranges(sorted(found))}"
            else:
                has = (f"no mask ({where + '/' if where else 'its folder'} holds {_offers(other)}, none named as "
                       f"params.masks says)")
            self._says.append(f"{label}: {f.frames} frames, {has}")
            if sorted(found) != list(range(1, f.frames + 1)):
                differ.append(label)
            for k in range(f.frames):
                if k + 1 in found:
                    self.planes.append((i, k))
                    self.masks.append(url + found[k + 1])
        if differ and (unpaired != "drop" or not self.planes):
            raise ValueError(
                f"the frames and the masks (params.masks {template.text!r}) differ for {len(differ)} of "
                f"{len(named)} ND2 files ({_some(differ)}). Frame k of a file (from 0) is field k+1 and needs the "
                f"mask of that number; per file: {self.census()}. `unpaired: drop` on both arrays leaves out a frame "
                f"without a mask and a mask without a frame ({len(self.planes)} planes are left); a glob that "
                "matches fewer files leaves out whole files")

    def census(self) -> str:
        """Every file's frame count (and masks), for an error: what the z length is made of."""
        more = f"; ... and {len(self._says) - LISTED} more files" if len(self._says) > LISTED else ""
        return "; ".join(self._says[:LISTED]) + more

    def _folder(self, base: str, parts: list[str]) -> str | None:
        """The url of the folder `parts` below `base`, or None when a listing on the way does not have it."""
        for part in parts:
            if part + "/" not in _list(self._io, base):
                return None
            base += part + "/"
        return base

    def _needs_template(self, named: list[tuple[str, str, str]]) -> str:
        url, folder, name = named[0]
        listing = _list(self._io, folder)
        inside = ""
        if name + "/" in listing:
            inside = f"; its subfolder {name + '/'!r} holds: {_offers(_list(self._io, folder + name + '/'))}"
        return (f"`read: masks` needs params.masks, the name of a frame's mask relative to the folder of its ND2 "
                f"file, with {{name}} for the ND2 file's name without '.nd2' and {{field}} for the frame's number "
                f"from 1 (any zero padding), e.g. {EXAMPLE}. The folder of {url} holds: {_offers(listing)}{inside}")

    def use(self, url: str, work: Callable[[BinaryIO], T]) -> T:
        """`work` on a file opened by range; a file that cannot be (a server without Range or Content-Length:
        NeedsFetch at open or at the first read) is staged whole. Made again, from opening the file, when it
        fails in transit."""
        return _again(lambda: self._use(url, work))

    def _use(self, url: str, work: Callable[[BinaryIO], T]) -> T:
        if url not in self._staged:
            try:
                with self._io.open(url) as fh:
                    return work(fh)
            except NeedsFetch:
                self._staged.add(url)
        with open(self._io.fetch(url), "rb") as fh:
            return work(fh)


def _same_size(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(math.isclose(a[k], b[k], rel_tol=1e-6) for k in "yx")


class _Stack:
    """The planes of `files` as one array: the frames (zcyx), or with `masks` their masks (zyx)."""
    access = "plane"    # a plane is a frame or a file of its own: its chunk header or its TIFF page is read first

    def __init__(self, files: _Files, masks: bool):
        self._files, self._masks = files, masks
        nd2 = files.nd2s[0]
        self._tiffs: dict[int, _Tiff] = {}              # per plane, parsed when first read
        self._sized: set[int] = {0}                     # ND2 files whose pixel size was compared with the first's
        self.voxel_size_nm: dict[str, float] | None = None      # y and x; z is a frame index, not a length
        if masks:
            first = self._tiff(0)
            self.axes, self.dtype = "zyx", first.dtype
            self.shape: tuple[int, ...] = (len(files.planes), *first.shape)
            if first.shape != nd2.shape[1:]:
                raise ValueError(f"{first.url}: the mask is {first.shape[0]} x {first.shape[1]} (y, x), but the "
                                 f"frames of {nd2.url} are {nd2.shape[1]} x {nd2.shape[2]}: not on the same grid")
        else:
            self.axes, self.dtype = "zcyx", nd2.dtype
            self.shape = (len(files.planes), *nd2.shape)
            self.voxel_size_nm = files.use(nd2.url, nd2.voxel_size_nm)

    def _tiff(self, p: int) -> _Tiff:
        """Plane p's mask, checked against the first plane's."""
        if p not in self._tiffs:
            url = self._files.masks[p]
            f = self._files.use(url, lambda fh: _Tiff(fh, url))
            if p > 0:
                first = self._tiff(0)
                if f.shape != first.shape or f.dtype != first.dtype:
                    raise ValueError(f"{url}: a {f.dtype} mask of {f.shape[0]} x {f.shape[1]}, but the first "
                                     f"({first.url}) is {first.dtype} {first.shape[0]} x {first.shape[1]}; the "
                                     "masks of one array must agree")
            self._tiffs[p] = f
        return self._tiffs[p]

    def _rows(self, p: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane p at full width: (c, rows, x) of a frame, (rows, x) of a mask."""
        if self._masks:
            tiff = self._tiff(p)
            return self._files.use(tiff.url, lambda fh: tiff.rows(fh, lo, hi))
        i, frame = self._files.planes[p]
        nd2, first = self._files.nd2s[i], self._files.nd2s[0]

        def work(fh: BinaryIO) -> np.ndarray:
            if i not in self._sized:        # every file states the first file's pixel size, or it is not one array
                size = nd2.voxel_size_nm(fh)
                if not _same_size(size, self.voxel_size_nm):
                    raise ValueError(f"{nd2.url} states a pixel size of {size} nm, but the first file "
                                     f"({first.url}) {self.voxel_size_nm} nm. The files of one array must agree: "
                                     "bind those of another pixel size as an array of their own")
                self._sized.add(i)
            return nd2.rows(fh, frame, lo, hi)

        return self._files.use(nd2.url, work)

    def _plane(self, p: int, index: tuple[int | slice, ...]) -> np.ndarray:
        y, x = index[-2:]
        ny = self.shape[-2]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty(self.shape[1:], self.dtype)[index]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        out = self._rows(p, lo, hi)[index[:-2]]
        if not isinstance(y, slice):
            out = out[..., 0, :]
        elif rows.step != 1:
            out = out[..., np.asarray(rows) - lo, :]
        return np.array(out[..., x], dtype=self.dtype, order="C")   # a copy: it does not hold the file's bytes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], index)      # IndexError when out of range, like numpy
        planes = [self._plane(p, index) for p in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *index)]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    read, unpaired, expected = params.get("read", "images"), params.get("unpaired"), params.get("planes")
    names = params.get("names") or {}
    if read not in ("images", "masks"):
        raise ValueError(f"params.read is 'images' (the ND2 frames, zcyx: the default) or 'masks' (their TIFF masks, "
                         f"zyx), got {read!r}")
    if unpaired not in (None, "raise", "drop"):
        raise ValueError(f"params.unpaired is 'raise' (the default) or 'drop', got {unpaired!r}")
    if expected is not None and (isinstance(expected, bool) or not isinstance(expected, int)):
        raise ValueError(f"params.planes is the array's number of planes (its z length), an integer; got {expected!r}")
    template = None if params.get("masks") is None else _Template(params["masks"])
    if (unpaired is not None or names) and template is None:
        raise ValueError("params.unpaired says what happens where a file's frames and its masks differ, and "
                         "params.names what the masks call a file: both need params.masks, the masks' name template "
                         f"(e.g. {EXAMPLE})")
    if not isinstance(names, dict) or not all(isinstance(k, str) and isinstance(v, str) and v and "/" not in v
                                              for k, v in names.items()):
        raise ValueError("params.names maps an ND2 file's name (without its extension) to the name its masks use in "
                         f"place of it ({{name}} in params.masks), e.g. {{'HG105': 'HG'}}; got {names!r}")
    files = _Files(io, src.urls, template, names, unpaired or "raise", read == "masks")
    if expected is not None and expected != len(files.planes):
        what = "frames and masks" if template else "frames (uiSequenceCount)"
        raise ValueError(f"params.planes is {expected}, but the array has {len(files.planes)} planes. Per file, "
                         f"{what}: {files.census()}")
    return _Stack(files, read == "masks")
