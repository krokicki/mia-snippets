"""The images and pixel-label masks that a MATLAB Image Labeler `groundTruth` object pairs, all of them members
of one plain, uncompressed tar: one pair per z plane (`zyx`), the image array from single-page grey TIFFs, the
label array from the grey PNG masks, whose values are the PixelLabelIDs of the object's label definitions.

The pairing is the object's, never the names' or the archive's order. A `groundTruth` saved in a v5 MAT-file is a
class object, whose properties MATLAB keeps in the file's subsystem element (MCOS); it is decoded here with numpy
and zlib. What it saves is one struct:

- `DataSource.Source{k}`: the path of image k, on the machine it was labelled on;
- `LabelData(k).PixelLabelData`: the path of the mask PNG of image k (empty when image k has no mask);
- `LabelDefinitions(j).Name` and `.PixelLabelID`: the class of each mask value.

Those paths are not the tar's. A path is taken below the folder that all of the object's paths share
(`/home/lzh/hair/seg_pic_label/PixelLabelData_1/Label_1.png` as `PixelLabelData_1/Label_1.png`), and its file is
the tar member whose name ends with that, at a `/` or as a whole (`seg/PixelLabelData_1/Label_1.png`).

A tar has no index: its members lie one after another, each behind a 512-byte header. The url is the tar's own
and the tar is never fetched whole. `open_array` finds the MAT-file by its name among the tar's first files, then
walks the headers by range reads from the header at `params.start` until every file it needs has been passed:
the masks for the label array, the masks and the images for the image array. Where the next header is less than
8 MiB on, the walk reads on without a gap, 8 MiB a request and then 32 MiB as four at once, so the files it
passes are in the job's block cache and reading them later costs no request; a larger file is hopped over, a
request for its header. Plane k is the k-th pair of the object, of those whose mask has `params.size`.
"""
import io as stdio
import struct
import tarfile
import zlib
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "groundtruth-mat5-pixel-labels-tiff-png-tar-i1162"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 8 * BLOCK       # the most io puts in one request; a header nearer than this is read up to, not hopped to
PARALLEL = 4            # requests io has in flight at once: the walk reads on by this many of AHEAD
LISTED = 32             # files of the tar's start that are searched for params.ground_truth, or listed without it
MAT_MAX = 64 * BLOCK    # a MAT-file larger than this is not read as a groundTruth: it holds something else
SHOWN = 12              # folders, sizes or names quoted in an error
PNG = b"\x89PNG\r\n\x1a\n"
MI = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 9: "f8", 12: "i8", 13: "u8", 16: "u1",
      17: "u2", 18: "u4"}                           # MAT-file data types as numpy types
MATRIX, COMPRESSED = 14, 15
CELL, STRUCT, OBJECT, CHAR, SPARSE, OPAQUE = 1, 2, 3, 4, 5, 17
REFERENCE = 0xDD000000  # the first word of an array that refers to class objects
T = TypeVar("T")


# ------------------------------------------------------------------------------------------- MAT v5 and MCOS

class _Struct:
    """A MATLAB struct array: `fields[name]` lists the field's values, one per element in column order."""

    def __init__(self, dims: tuple[int, ...], fields: dict[str, list]):
        self.dims, self.fields, self.count = dims, fields, int(np.prod(dims))

    def get(self, name: str, k: int = 0) -> object:
        values = self.fields.get(name)
        return values[k] if values is not None and k < len(values) else None


class _Opaque:
    """A reference to class objects: the class name and the reference array (ids into the MCOS subsystem)."""

    def __init__(self, cls: str, meta: object):
        self.cls, self.meta = cls, meta


class _Mat:
    """The elements of a MAT v5 byte stream."""

    def __init__(self, buf: bytes, order: str):
        self.b, self.o = buf, order

    def tag(self, p: int) -> tuple[int, int, int, int]:
        """(type, byte count, data offset, next element) of the element at p."""
        word, = struct.unpack_from(self.o + "I", self.b, p)
        if word >> 16:                              # a small element: type and count share the first word
            return word & 0xFFFF, word >> 16, p + 4, p + 8
        n, = struct.unpack_from(self.o + "I", self.b, p + 4)
        return word, n, p + 8, p + 8 + ((n + 7) & ~7)

    def numeric(self, p: int) -> tuple[np.ndarray, int]:
        t, n, d, nxt = self.tag(p)
        if t not in MI:
            raise ValueError(f"MAT-file data type {t} where numbers were expected")
        dt = np.dtype(MI[t]).newbyteorder(self.o)
        return np.frombuffer(self.b, dt, n // dt.itemsize, d), nxt

    def element(self, p: int) -> tuple[str, object, int]:
        """(name, value, next element) of the element at p."""
        t, n, d, nxt = self.tag(p)
        if t == COMPRESSED:
            name, value, _ = _Mat(zlib.decompress(self.b[d:d + n]), self.o).element(0)
            return name, value, d + n               # a compressed element is not padded
        if t != MATRIX:
            return "", self.numeric(p)[0], nxt
        if n == 0:
            return "", np.zeros((0, 0)), nxt
        return (*self.matrix(d), nxt)

    def matrix(self, p: int) -> tuple[str, object]:
        flags, p = self.numeric(p)
        cls, logical = int(flags[0]) & 0xFF, bool(int(flags[0]) & 0x200)
        if cls == OPAQUE:                           # name, type system ("MCOS"), class name, reference array
            name, p = self.numeric(p)
            _, p = self.numeric(p)
            cname, p = self.numeric(p)
            return name.tobytes().decode("latin-1"), _Opaque(cname.tobytes().decode("latin-1"), self.element(p)[1])
        dims, p = self.numeric(p)
        dims = tuple(int(x) for x in dims)
        name, p = self.numeric(p)
        name, count = name.tobytes().decode("latin-1"), int(np.prod(dims))
        if cls == CELL:
            out = np.empty(count, object)
            for k in range(count):
                _, out[k], p = self.element(p)
            return name, out
        if cls in (STRUCT, OBJECT):
            if cls == OBJECT:
                _, p = self.numeric(p)
            length, p = self.numeric(p)
            raw, p = self.numeric(p)
            raw, length = raw.tobytes(), int(length[0])
            names = [raw[i:i + length].split(b"\0")[0].decode("latin-1") for i in range(0, len(raw), length)]
            fields: dict[str, list] = {f: [] for f in names}
            for _ in range(count):
                for f in names:
                    _, value, p = self.element(p)
                    fields[f].append(value)
            return name, _Struct(dims, fields)
        if cls == SPARSE:
            raise ValueError("a sparse matrix, which a groundTruth object does not hold")
        real, p = self.numeric(p)
        if cls == CHAR:                             # 8-bit text is UTF-8, 16-bit text UTF-16 code units
            return name, real.tobytes().decode("utf-8", "replace") if real.dtype.itemsize == 1 \
                else real.astype("<u2").tobytes().decode("utf-16-le", "replace")
        a = real.reshape(dims, order="F")
        return name, a.astype(bool) if logical else a


def _said(value: object) -> str:
    """What a value of the MAT-file is, for an error."""
    if isinstance(value, _Opaque):
        return f"an object of class {value.cls}"
    if isinstance(value, _Struct):
        return f"a struct array {'x'.join(map(str, value.dims))} with fields {', '.join(value.fields) or 'none'}"
    if isinstance(value, str):
        return f"the text {value[:80]!r}"
    if isinstance(value, np.ndarray):
        if value.dtype == object:
            return f"a cell array of {len(value)}"
        if len(value) and int(value.ravel()[0]) == REFERENCE and value.dtype == np.dtype("uint32"):
            return "a class object (a table of an older MATLAB release is one)"
        return f"a {value.dtype} array {'x'.join(map(str, value.shape))}"
    return "not decoded" if value is None else type(value).__name__


def _saved(buf: bytes, where: str) -> _Struct:
    """The struct that the one `groundTruth` object of a v5 MAT-file saved (what its saveobj returned)."""
    if buf.startswith(b"\x89HDF") or b"MATLAB 7.3 MAT-file" in buf[:64]:
        raise ValueError(f"{where} is a v7.3 MAT-file (HDF5); this snippet reads a groundTruth saved as v5 (-v7)")
    if len(buf) < 136 or not buf.startswith(b"MATLAB 5.0 MAT-file") or buf[126:128] not in (b"IM", b"MI"):
        raise ValueError(f"{where} is not a MATLAB v5 MAT-file (it starts {buf[:20]!r})")
    order = "<" if buf[126:128] == b"IM" else ">"
    at, = struct.unpack_from(order + "Q", buf, 116)
    mat, p, blob = _Mat(buf, order), 128, None
    variables: dict[str, object] = {}
    while p + 8 <= len(buf):
        try:
            name, value, nxt = mat.element(p)
        except (ValueError, IndexError, struct.error, zlib.error):     # a variable of a kind not decoded here
            t, n, d, nxt = mat.tag(p)
            name, value, nxt = f"(the element at byte {p})", None, d + n if t == COMPRESSED else nxt
        if p == at:
            blob = value
        else:
            variables[name] = value
        p = nxt
    offered = ", ".join(f"{n!r} ({_said(v)})" for n, v in variables.items()) or "none"
    found = [(n, v) for n, v in variables.items() if isinstance(v, _Opaque) and v.cls == "groundTruth"]
    if len(found) != 1 or not isinstance(blob, np.ndarray):
        raise ValueError(f"{where} holds {len(found)} objects of class groundTruth, and this snippet reads a file "
                         f"with one; its variables are {offered}")
    name, ref = found[0]
    b = blob.tobytes()
    top = _Mat(b[8:], "<" if b[2:4] == b"IM" else ">").element(0)[1]
    wrapper = top.get("MCOS") if isinstance(top, _Struct) else None
    if not isinstance(wrapper, _Opaque) or not isinstance(wrapper.meta, np.ndarray) or len(wrapper.meta) < 3:
        raise ValueError(f"{where}: the subsystem element holds no MCOS object data")
    cells = wrapper.meta                            # cell 0: the object table; 2..: property values; -1: defaults
    m = cells[0].tobytes()
    count, = struct.unpack_from(order + "I", m, 4)
    offs = struct.unpack_from(order + "8I", m, 8)
    names, p = [], 40
    for _ in range(count):
        e = m.index(b"\0", p)
        names.append(m[p:e].decode("latin-1"))
        p = e + 1
    u4 = np.dtype(order + "u4")
    objects = np.frombuffer(m, u4, (offs[3] - offs[2]) // 4, offs[2]).reshape(-1, 6)
    meta = np.asarray(ref.meta).ravel()
    if len(meta) < 5 or int(meta[0]) != REFERENCE or int(np.prod(meta[2:2 + int(meta[1])])) != 1:
        raise ValueError(f"{where}: variable {name!r} is not one groundTruth object but an array of them "
                         f"(reference {meta[:8].tolist()})")
    oid = int(meta[2 + int(meta[1])])
    if not 0 < oid < len(objects):
        raise ValueError(f"{where}: variable {name!r} names object {oid}, the file has {len(objects) - 1}")
    _, _, _, type1, type2, _ = (int(x) for x in objects[oid])
    start, end, index = (offs[1], offs[2], type1) if type1 else (offs[3], offs[4], type2)
    props: dict[str, object] = {}
    p, k = start, 0
    while p < end and index:                        # the index-th property block: name, kind, value triples
        n, = struct.unpack_from(order + "I", m, p)
        if k == index:
            for prop, kind, value in np.frombuffer(m, u4, 3 * n, p + 4).reshape(n, 3).tolist():
                if kind == 1 and 2 + value < len(cells):
                    props[names[prop - 1]] = cells[2 + value]
            break
        p, k = p + ((4 + 12 * n + 7) & ~7), k + 1
    saved = props.get("any")                        # what saveobj returned is kept under this one name
    if not isinstance(saved, _Struct) or saved.count != 1:
        raise ValueError(f"{where}: the groundTruth object {name!r} was not saved as the struct its saveobj "
                         f"returns; its saved properties are {', '.join(f'{n!r} ({_said(v)})' for n, v in props.items()) or 'none'}")
    return saved


class _Truth(NamedTuple):
    images: list[str]           # DataSource.Source, one path per image
    masks: list[str]            # LabelData.PixelLabelData, the mask of each image, '' when it has none
    classes: list[tuple[str, list[int]]]    # LabelDefinitions: name and PixelLabelIDs, in the object's order
    where: str

    def said(self) -> str:
        """What the object holds, for an error: the classes and ids, and a few of the paths."""
        classes = ", ".join(f"{name!r} = {' and '.join(map(str, ids)) or 'no pixel label id'}"
                            for name, ids in self.classes[:SHOWN * 4]) or "none"
        pairs = [(i, m) for i, m in zip(self.images, self.masks) if m]
        step = max(1, len(pairs) // 3)
        shown = "; ".join(f"{m!r} for {i!r}" for i, m in pairs[::step][:4])
        return (f"{self.where} holds a groundTruth object of {len(self.images)} images, {len(pairs)} of them with "
                f"a pixel label mask. Its label definitions (class name = the value of its pixels in the masks; a "
                f"pixel no class was drawn on is 0): {classes}. Its paths, mask for image, e.g. {shown or 'none'}")


def _text(value: object) -> str | None:
    """A char array as text; an empty one of any type (MATLAB's '' or []) as ''; anything else as None."""
    if isinstance(value, str):
        return value
    if isinstance(value, np.ndarray) and value.dtype != object and value.size == 0:
        return ""
    return None


def _truth(buf: bytes, where: str) -> _Truth:
    saved = _saved(buf, where)
    source, data, defs = saved.get("DataSource"), saved.get("LabelData"), saved.get("LabelDefinitions")
    files = source.get("Source") if isinstance(source, _Struct) else None
    if not isinstance(files, np.ndarray) or files.dtype != object or not len(files) \
            or not all(isinstance(f, str) and f for f in files):
        raise ValueError(f"{where}: the groundTruth's DataSource.Source is {_said(files)}, not a cell array of "
                         "image file paths; an object over a video or a custom reader is not read here")
    images = [str(f) for f in files]
    if not isinstance(data, _Struct) or "PixelLabelData" not in data.fields:
        raise ValueError(f"{where}: the groundTruth's LabelData is {_said(data)}; this snippet reads the field "
                         "PixelLabelData of a struct array, the mask file of each image")
    masks = [_text(v) for v in data.fields["PixelLabelData"]]
    if len(masks) != len(images) or any(m is None for m in masks):
        raise ValueError(f"{where}: LabelData.PixelLabelData has {len(masks)} entries, "
                         f"{sum(m is None for m in masks)} of them no text, for {len(images)} images")
    if not isinstance(defs, _Struct) or "Name" not in defs.fields:
        raise ValueError(f"{where}: the groundTruth's LabelDefinitions is {_said(defs)}, not a struct array "
                         "with the field Name")
    classes = []
    for k in range(defs.count):
        ids = defs.get("PixelLabelID", k)
        ids = np.asarray(ids).ravel() if isinstance(ids, np.ndarray) and ids.dtype != object else np.zeros(0)
        classes.append((str(_text(defs.get("Name", k)) or f"(definition {k + 1})"), [int(i) for i in ids]))
    return _Truth(images, [str(m) for m in masks], classes, where)


def _below_common(paths: list[str]) -> list[str]:
    """Each path below the folder that all of them share, with / between its parts."""
    parts = [[q for q in p.replace("\\", "/").split("/") if q] for p in paths]
    depth, most = 0, min(len(p) for p in parts) - 1         # a file name is never part of the shared folder
    while depth < most and all(p[depth] == parts[0][depth] for p in parts):
        depth += 1
    return ["/".join(p[depth:]) for p in parts]


# --------------------------------------------------------------------------------------------------- the tar

class _Member(NamedTuple):
    name: str           # as the tar spells it, a leading ./ aside
    header: int         # byte of the member's first header record
    offset: int         # byte of the member's data
    size: int


class _Walk(NamedTuple):
    found: dict[str, _Member]               # what `match` gave for a file -> that file
    folders: dict[str, tuple[int, int]]     # folder -> (files passed, byte of its first file's header)
    mats: list[_Member]                     # the .mat files passed
    files: int                              # regular files passed
    end: int                                # byte the walk stopped at: the next header, or the tar's end
    whole: bool                             # the walk reached the tar's end
    start: int
    size: int                               # of the tar


class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read that is less than
    AHEAD behind the bytes held reads on from them without a gap, AHEAD bytes a request, and from the second such
    read PARALLEL of them at once, so what the walk passes is in io's block cache; any other read takes the rest
    of its block, which is what io fetches for it."""

    def __init__(self, raw: BinaryIO, pos: int):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data, self._run = pos, 0, b"", 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.size, self._pos + n)
        if end <= self._pos:
            return b""
        held = self._at + len(self._data)
        if self._pos < self._at or end > held:
            whole = -(-end // BLOCK) * BLOCK        # io fetches whole blocks: a read ends where one does
            if self._data and self._at <= self._pos < held + AHEAD:
                first = held                        # read on: held is a block's end, so the requests are whole
                stop = max(whole, held + (PARALLEL if self._run else 1) * AHEAD)
                self._run += 1
            else:
                first, stop, self._run = self._pos, whole, 0
            stop = min(self.size, stop)
            self._raw.seek(first)
            data = self._raw.read(stop - first)
            if len(data) != stop - first:
                raise OSError(f"bytes {first}..{stop} of the tar read back as {len(data)} bytes")
            if self._pos < first:                   # the read begins in what is held
                self._data = self._data[self._pos - self._at:] + data
            else:
                self._data = data[self._pos - first:]
            self._at = self._pos
        data = self._data[self._pos - self._at:end - self._at]
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _walk(raw: BinaryIO, url: str, start: int, match: Callable[[str], str | None], need: int,
          limit: int | None = None) -> _Walk:
    """The regular files of the tar from the header at byte `start`, header by header, until `need` different
    answers of `match` have been found, `limit` files have been passed, or the tar ends."""
    window = _Window(raw, start)
    size = window.size
    if start >= size:
        raise ValueError(f"params.start {start} lies behind the end of {url} ({size} bytes)")
    try:        # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
        tarfile.TarInfo.frombuf(window.read(RECORD), tarfile.ENCODING, "surrogateescape")
    except tarfile.TarError as e:
        raise ValueError(f"{url}: byte {start} is not the start of a tar header ({e}). " + (
            "The file is not a plain tar: a tar.gz, tar.bz2 or zip needs another snippet" if start == 0 else
            "params.start must be the byte of a file's header, as this snippet's errors give it for the tar's "
            "folders")) from None
    window.seek(start)
    found: dict[str, _Member] = {}
    folders: dict[str, tuple[int, int]] = {}
    mats: list[_Member] = []
    files, whole = 0, True
    try:
        with tarfile.open(fileobj=window, mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                m = _Member(info.name.removeprefix("./"), info.offset, info.offset_data, info.size)
                files += 1
                folder = m.name.rpartition("/")[0]
                seen = folders.get(folder, (0, m.header))
                folders[folder] = (seen[0] + 1, seen[1])
                if m.name.lower().endswith(".mat"):
                    mats.append(m)
                key = match(m.name)
                if key is not None:
                    if key in found:
                        raise ValueError(f"{url} holds two files for {key!r}: {found[key].name!r} (header at byte "
                                         f"{found[key].header}) and {m.name!r} (header at byte {m.header}); which "
                                         "of them is meant is not decided here")
                    found[key] = m
                if len(found) == need or files == limit:
                    whole = False
                    break
            end = tar.offset
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar from byte {start}: {e}") from None
    return _Walk(found, folders, mats, files, min(end, size), whole, start, size)


def _folders(walk: _Walk) -> str:
    """What the walk passed, for an error: each folder with its number of files and the byte of its first header,
    in archive order; and where the walk stopped."""
    listed = [f"{(folder + '/') if folder else '(top level)'!r} ({count} files, first header at byte {header})"
              for folder, (count, header) in walk.folders.items()]
    if len(listed) > SHOWN:     # the first and the last: what lies deep in a tar is often what is looked for
        listed[SHOWN // 2:-(SHOWN // 2)] = [f"... ({len(listed) - SHOWN} more folders) ..."]
    if not listed:
        return f"the tar holds no file from byte {walk.start} on"
    span = (f"that is every file from byte {walk.start} to the tar's end" if walk.whole else
            f"the walk stopped after {walk.files} files, at byte {walk.end} of {walk.size}, so the last folder may "
            "hold more")
    return f"the tar's folders from byte {walk.start}, in its order: {', '.join(listed)}; {span}"


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range
    (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def _bytes(raw: BinaryIO, m: _Member, count: int | None = None) -> bytes:
    """The member's bytes, or its first `count`."""
    want = m.size if count is None else min(count, m.size)
    raw.seek(m.offset)
    data = raw.read(want)
    if len(data) != want:
        raise ValueError(f"{m.name}: {len(data)} of its {want} bytes could be read; the tar ends inside it")
    return data


# -------------------------------------------------------------------------------------- the masks and images

def _mask_kind(raw: BinaryIO, m: _Member) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) of a mask, from its PNG header."""
    head = _bytes(raw, m, 33)
    if len(head) < 26 or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{m.name}: not a PNG file (it starts {head[:8]!r}); a pixel label mask of the Image "
                         "Labeler is one")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour != 0 or depth not in (8, 16):
        raise ValueError(f"{m.name} is a PNG of colour type {colour} with {depth} bits per sample; this snippet "
                         "reads masks stored as 8 or 16 bit grey PNGs, whose values are the PixelLabelIDs")
    return height, width, np.dtype(np.uint8 if depth == 8 else np.uint16)


def _tiff(raw: BinaryIO, m: _Member) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(raw, offset=m.offset, size=m.size, name=m.name.rpartition("/")[2])
    except tifffile.TiffFileError as e:
        raise ValueError(f"{m.name}: not a TIFF file ({e}): it starts {_bytes(raw, m, 8)!r}") from None


def _image_kind(tif: tifffile.TiffFile, m: _Member) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) of an image, from its TIFF directory; no pixel is read."""
    page = tif.pages[0]
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    if (len(tif.pages) != 1 or dtype is None or dtype.kind not in "ui" or page.samplesperpixel != 1
            or int(page.photometric) != 1 or page.imagedepth != 1):
        raise ValueError(f"{m.name} holds {len(tif.pages)} page(s), the first of {page.imagelength} x "
                         f"{page.imagewidth} (height x width) with {page.samplesperpixel} sample(s) per pixel, "
                         f"{dtype}, photometric {getattr(page.photometric, 'name', page.photometric)}; this "
                         "snippet reads images stored as TIFF files of one grey page (MINISBLACK) of integers")
    return page.imagelength, page.imagewidth, dtype.newbyteorder("=")


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a grey page. Of an uncompressed strip only the bytes of the rows asked
    for are read; of any other strip or tile that meets the box, all, which are decoded."""
    dtype = np.dtype(page.dtype)
    out = np.zeros((y1 - y0, x1 - x0), dtype.newbyteorder("="))
    fh = page.parent.filehandle
    plain = (int(page.compression) == 1 and not page.is_tiled and int(page.predictor) == 1
             and int(page.fillorder) == 1 and page.bitspersample == 8 * dtype.itemsize)
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        row = w * dtype.itemsize
        if plain and count >= (yb - y) * row:   # the rows of an uncompressed strip lie at bytes the directory gives
            fh.seek(offset + (ya - y) * row)
            data = fh.read((yb - ya) * row)
            if len(data) != (yb - ya) * row:
                raise ValueError(f"{fh.name}: the TIFF ends inside strip {i}")
            seg = np.frombuffer(data, dtype.newbyteorder(page.parent.byteorder)).reshape(yb - ya, w)
            seg = seg[:, xa - x:xb - x]
        else:
            fh.seek(offset)
            seg = page.decode(fh.read(count), i, jpegtables=page.jpegtables)[0]     # (1, rows, columns, 1)
            if seg is None:
                raise ValueError(f"{fh.name}: strip or tile {i} of the TIFF could not be decoded")
            seg = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg
    return out


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice | np.ndarray]:
    """What a region says of an axis of length n: the run lo:hi that holds what it asks for, and the index that
    takes it from that run."""
    if not isinstance(sel, slice):
        k = range(n)[sel]           # IndexError when out of range, like numpy
        return k, k + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(None) if r.step == 1 else np.arange(r.start - lo, r.stop - lo, r.step)


class _Pairs:
    """One member per z plane: the images, or the masks, of the pairs chosen, in the groundTruth's order."""

    def __init__(self, io: IO, url: str, members: list[_Member], image: bool, height: int, width: int,
                 dtype: np.dtype):
        self._io, self._url, self._members, self._image = io, url, members, image
        self.axes = "zyx"
        self.shape = (len(members), height, width)
        self.dtype = dtype
        self.access = "plane"           # a z plane is one member
        self.voxel_size_nm = None       # neither the masks nor the TIFF resolution tags give a pixel size (README)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"the region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        n, height, width = self.shape
        y0, y1, pick_y = _span(region.get("y", slice(None)), height)
        x0, x1, pick_x = _span(region.get("x", slice(None)), width)

        def plane(k: int) -> np.ndarray:
            a = self._part(k, y0, y1, x0, x1)
            a = a[:, pick_x]            # from the last axis: an integer leaves the other in place
            return a[pick_y]

        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return plane(range(n)[sel])     # IndexError when out of range, like numpy
        planes = [plane(k) for k in range(n)[sel]]
        if not planes:
            empty = np.empty((y1 - y0, x1 - x0), self.dtype)[:, pick_x][pick_y]
            return np.empty((0,) + empty.shape, self.dtype)
        return np.stack(planes)

    def _part(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of member k."""
        m, kind = self._members[k], (self.shape[1], self.shape[2], self.dtype)
        if y0 >= y1 or x0 >= x1:
            return np.empty((y1 - y0, x1 - x0), self.dtype)

        def image(raw: BinaryIO) -> np.ndarray:
            tif = _tiff(raw, m)         # its directory again, from the blocks io kept at open
            if _image_kind(tif, m) != kind:
                raise ValueError(f"{m.name}: now reads as {_image_kind(tif, m)}, it was {kind} when the array "
                                 "was opened")
            return _box(tif.pages[0], y0, y1, x0, x1)

        def mask(raw: BinaryIO) -> np.ndarray:
            a = imagecodecs.png_decode(_bytes(raw, m))      # a PNG is one stream: the whole mask is decoded
            if a.shape != kind[:2] or a.dtype != self.dtype:
                raise ValueError(f"{m.name} decodes as {a.dtype} {a.shape}, its PNG header said {self.dtype} "
                                 f"{kind[:2]}")
            return a[y0:y1, x0:x1]

        return _archive(self._io, self._url, image if self._image else mask)


def _size_text(size: tuple[int, int]) -> str:
    return f"[{size[0]}, {size[1]}]"


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    name, which = src.params.get("ground_truth"), src.params.get("array")
    size, start = src.params.get("size"), src.params.get("start", 0)
    if isinstance(start, bool) or not isinstance(start, int) or start < 0 or start % RECORD:
        raise ValueError(f"params.start must be the byte of a tar header, a multiple of {RECORD}, got {start!r}")
    if size is not None and not (isinstance(size, (list, tuple)) and len(size) == 2 and all(
            isinstance(s, int) and not isinstance(s, bool) and s > 0 for s in size)):
        raise ValueError(f"params.size must be [height, width] of the masks of the pairs to read, got {size!r}")
    if name is not None and (not isinstance(name, str) or not name):
        raise ValueError(f"params.ground_truth must be the name of a MAT-file in the tar, got {name!r}")

    # the groundTruth object: a small file, looked for among the tar's first files only
    lead = _archive(io, url, lambda raw: _walk(
        raw, url, 0, lambda member: member if member == (name or "").removeprefix("./") else None, 1, LISTED))
    if not lead.found:
        mats = ", ".join(f"{m.name!r} ({m.size} bytes)" for m in lead.mats[:SHOWN]) or "none"
        raise ValueError(
            (f"params.ground_truth is needed: the name in {url} of the MAT-file that holds the Image Labeler's "
             "groundTruth object (it is small: paths and label definitions)" if name is None else
             f"params.ground_truth {name!r} is not among the first {lead.files} files of {url}, where this "
             "snippet looks for it") + f". The .mat files there: {mats}; {_folders(lead)}")
    mat = next(iter(lead.found.values()))
    if mat.size > MAT_MAX:
        raise ValueError(f"params.ground_truth {name!r} is a file of {mat.size} bytes, which is not read as a "
                         f"groundTruth object: that holds paths and label definitions, not arrays. The .mat files "
                         f"among the tar's first {lead.files}: "
                         f"{', '.join(f'{m.name!r} ({m.size} bytes)' for m in lead.mats[:SHOWN])}")
    truth = _truth(_archive(io, url, lambda raw: _bytes(raw, mat)), f"{url} member {mat.name!r}")
    if which not in ("image", "label"):
        raise ValueError(f"params.array must be 'image' (the images, for a raw array) or 'label' (their pixel "
                         f"label masks), got {which!r}. {truth.said()}")

    pairs = [k for k, m in enumerate(truth.masks) if m]     # an image without a mask is no plane of either array
    if not pairs:
        raise ValueError(f"no image of the groundTruth has a pixel label mask. {truth.said()}")
    below = _below_common([truth.images[k] for k in pairs] + [truth.masks[k] for k in pairs])
    image_of, mask_of = dict(zip(pairs, below[:len(pairs)])), dict(zip(pairs, below[len(pairs):]))
    wanted = set(mask_of.values()) | (set(image_of.values()) if which == "image" else set())
    if len(wanted) != len(pairs) * (2 if which == "image" else 1):
        raise ValueError(f"the groundTruth names a file twice among its {len(pairs)} pairs, so its pairs are not "
                         f"one image and one mask each. {truth.said()}")

    def match(member: str) -> str | None:       # the longest ending of the name, cut at a /, that a path has
        parts = member.split("/")
        return next((key for key in ("/".join(parts[i:]) for i in range(len(parts))) if key in wanted), None)

    walk = _archive(io, url, lambda raw: _walk(raw, url, start, match, len(wanted)))
    lost = wanted - set(walk.found)
    missing = [key for key in list(mask_of.values()) + list(image_of.values()) if key in lost]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(wanted)} files the groundTruth names were not found in {url} "
                         f"from byte {start} on, e.g. {', '.join(map(repr, missing[:4]))}: a file of a path is the "
                         f"tar member whose name ends with the path below the folder all the paths share. "
                         f"{_folders(walk)}. {truth.said()}")
    roots = {m.name[:len(m.name) - len(key)] for key, m in walk.found.items()}
    if len(roots) != 1:
        raise ValueError(f"the files the groundTruth names lie under {len(roots)} folders of {url} "
                         f"({', '.join(map(repr, sorted(roots)[:SHOWN]))}), not under one as its paths do")

    masks = {k: walk.found[mask_of[k]] for k in pairs}
    kinds = _archive(io, url, lambda raw: {k: _mask_kind(raw, masks[k]) for k in pairs})
    by_size: dict[tuple[int, int], list[int]] = {}
    for k in pairs:
        by_size.setdefault(kinds[k][:2], []).append(k)
    if size is None and len(by_size) == 1:
        size = next(iter(by_size))
    chosen = by_size.get((size[0], size[1])) if size is not None else None
    if chosen is None:
        sizes = "; ".join(
            f"{_size_text(s)} ({len(ks)} pairs, e.g. {masks[ks[0]].name!r} with its image {image_of[ks[0]]!r})"
            for s, ks in sorted(by_size.items(), key=lambda item: -len(item[1]))[:SHOWN])
        raise ValueError(
            (f"params.size is needed: the {len(pairs)} masks are of {len(by_size)} sizes and one array holds the "
             "pairs of one" if size is None else f"no mask is of params.size {_size_text((size[0], size[1]))}")
            + f". As [height, width]: {sizes}. Give the image array and its label array the same size")
    height, width = int(size[0]), int(size[1])
    dtypes = {kinds[k][2] for k in chosen}
    if which == "label":
        if len(dtypes) != 1:
            raise ValueError(f"the {len(chosen)} masks of size {_size_text((height, width))} are stored as "
                             f"{' and '.join(sorted(map(str, dtypes)))}, and one array has one dtype")
        return _Pairs(io, url, [masks[k] for k in chosen], False, height, width, dtypes.pop())

    images = [walk.found[image_of[k]] for k in chosen]

    def image_kinds(raw: BinaryIO) -> list[tuple[int, int, np.dtype]]:
        return [_image_kind(_tiff(raw, m), m) for m in images]

    found = _archive(io, url, image_kinds)      # their directories, from the blocks the walk left in io's cache
    odd = [(m, kind) for m, kind in zip(images, found) if kind[:2] != (height, width)]
    if odd:
        raise ValueError(f"{len(odd)} of the {len(images)} images differ in size from their mask, which is "
                         f"{_size_text((height, width))}, e.g. {odd[0][0].name!r} is "
                         f"{_size_text(odd[0][1][:2])}; such a pair is not one grid")
    dtypes = {kind[2] for kind in found}
    if len(dtypes) != 1:
        raise ValueError(f"the {len(images)} images of size {_size_text((height, width))} are stored as "
                         f"{' and '.join(sorted(map(str, dtypes)))}, and one array has one dtype")
    return _Pairs(io, url, images, True, height, width, dtypes.pop())
