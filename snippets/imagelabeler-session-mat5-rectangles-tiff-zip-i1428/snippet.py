"""The rectangle ROIs of a MATLAB Image Labeler app session, and the images it names: one image per z plane
(`zyx`), the image array from single-page grey TIFFs that are members of a zip, the label array from the
session's rectangles filled on the grid of the same images.

A session is what the Image Labeler app saves with "Save Session": one object of class
`vision.internal.imageLabeler.tool.Session` in a v5 MAT-file. It is not a `groundTruth` object (what the app
exports) and it holds no numeric variable: MATLAB keeps a class object's properties in the file's subsystem
element (MCOS), which is decoded here with numpy and zlib. What the object saves, as Computer Vision Toolbox 9.3
(R2020b) writes it:

- `ImageFilenames{k}`: the path of image k on the machine it was labelled on;
- `ROILabelSet` -> `DefinitionStruct(j)`: `Name`, `LabelID` and `Type` (an enumeration: Rectangle, Line, ...) of
  label j;
- `ROIAnnotations` -> `ROIAnnotationStructManager` -> `AnnotationStructs{1}` -> `AnnotationStruct_(k).<Name>`:
  the ROIs of that label on image k, a struct array with `Position` ([x y w h]) and `LabelUIDs`, or [] for none.

The urls are the MAT-file and the zip that holds the images. A session path is not a member name: an image is
the member whose base name is the path's, or, where the deposit renamed the files, the member whose
`params.member_key` groups equal the path's `params.session_key` groups, or the member `params.pairs` names for
it. Never the order of either list. The planes are the session's images that carry an ROI, in the session's
order, for both arrays.
"""
import re
import struct
import zipfile
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imagelabeler-session-mat5-rectangles-tiff-zip-i1428"
SESSION = "vision.internal.imageLabeler.tool.Session"
MAT_MAX = 64 << 20      # a MAT-file larger than this is not read as a session: that holds paths and ROIs, no pixels
SHOWN = 8               # names, sizes or folders quoted in an error
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
MI = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 9: "f8", 12: "i8", 13: "u8", 16: "u1",
      17: "u2", 18: "u4"}                           # MAT-file data types as numpy types
MATRIX, COMPRESSED = 14, 15
CELL, STRUCT, OBJECT, CHAR, SPARSE, OPAQUE = 1, 2, 3, 4, 5, 17
REFERENCE = 0xDD000000  # the first word of an array that refers to class objects

# (height, width, dtype) of a member, by (zip url, member, CRC, size): the arrays of one job are over the same
# images, and a member is inflated whole to reach its TIFF directory
_KINDS: dict[tuple[str, str, int, int], tuple[int, int, np.dtype]] = {}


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
            raise ValueError("a sparse matrix, which a labeling session does not hold")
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
        if value.size and value.dtype == np.dtype("uint32") and int(value.ravel()[0]) == REFERENCE:
            return "a class object"
        return f"a {value.dtype} array {'x'.join(map(str, value.shape))}"
    return "not decoded" if value is None else type(value).__name__


class _Mcos:
    """The class objects of a v5 MAT-file: its subsystem element, where each object's saved properties are."""

    def __init__(self, blob: np.ndarray, where: str):
        b = blob.tobytes()
        top = _Mat(b[8:], "<" if b[2:4] == b"IM" else ">").element(0)[1]
        wrapper = top.get("MCOS") if isinstance(top, _Struct) else None
        if not isinstance(wrapper, _Opaque) or not isinstance(wrapper.meta, np.ndarray) or len(wrapper.meta) < 3:
            raise ValueError(f"{where}: the subsystem element holds no MCOS object data")
        self.cells = wrapper.meta                   # cell 0: the object table; 2..: property values; -1: defaults
        self.m = m = self.cells[0].tobytes()
        self.o = "<" if b[2:4] == b"IM" else ">"
        count, = struct.unpack_from(self.o + "I", m, 4)
        self.offs = struct.unpack_from(self.o + "8I", m, 8)
        self.names, p = [], 40
        for _ in range(count):
            e = m.index(b"\0", p)
            self.names.append(m[p:e].decode("latin-1"))
            p = e + 1
        self.u4 = np.dtype(self.o + "u4")
        # per class (package name, class name, 0, 0); per object (class, 0, 0, saveobj block, property block, id)
        self.classes = np.frombuffer(m, self.u4, (self.offs[1] - self.offs[0]) // 4, self.offs[0]).reshape(-1, 4)
        self.objects = np.frombuffer(m, self.u4, (self.offs[3] - self.offs[2]) // 4, self.offs[2]).reshape(-1, 6)

    def name(self, index: int) -> str:
        return self.names[index - 1] if 0 < index <= len(self.names) else ""

    def refs(self, value: object) -> list[int]:
        """The object ids an array refers to; [] when it is not a reference to class objects."""
        meta = value.meta if isinstance(value, _Opaque) else value
        if not isinstance(meta, np.ndarray) or meta.dtype == object or meta.dtype.kind != "u" or meta.size < 5:
            return []
        meta = meta.ravel()
        if int(meta[0]) != REFERENCE or 2 + int(meta[1]) >= len(meta):
            return []
        dims = int(meta[1])
        count = int(np.prod(meta[2:2 + dims]))
        ids = [int(i) for i in meta[2 + dims:2 + dims + count]]
        return ids if len(ids) == count and all(0 < i < len(self.objects) for i in ids) else []

    def cls(self, oid: int) -> str:
        package, name = (int(x) for x in self.classes[int(self.objects[oid][0])][:2])
        return f"{self.name(package)}.{self.name(name)}" if package else self.name(name)

    def props(self, oid: int) -> dict[str, object]:
        """The saved properties of object `oid`. An object with a saveobj has one, 'any': what that returned."""
        out: dict[str, object] = {}
        type1, type2 = int(self.objects[oid][3]), int(self.objects[oid][4])
        for start, end, index in ((self.offs[1], self.offs[2], type1), (self.offs[3], self.offs[4], type2)):
            p, k = start, 0
            while p < end and index:                # the index-th property block: name, kind, value triples
                n, = struct.unpack_from(self.o + "I", self.m, p)
                if k == index:
                    for prop, kind, value in np.frombuffer(self.m, self.u4, 3 * n, p + 4).reshape(n, 3).tolist():
                        if kind == 1 and 2 + value < len(self.cells):
                            out[self.name(prop)] = self.cells[2 + value]
                    break
                p, k = p + ((4 + 12 * n + 7) & ~7), k + 1
        return out

    def one(self, value: object, what: str, where: str) -> dict[str, object]:
        """The saved properties of the one object `value` refers to; what its saveobj returned, as its fields."""
        ids = self.refs(value)
        if len(ids) != 1:
            raise ValueError(f"{where}: the session's {what} is {_said(value)}, not one class object")
        props = self.props(ids[0])
        saved = props.get("any")
        if isinstance(saved, _Struct) and saved.count == 1:
            return {name: values[0] for name, values in saved.fields.items()}
        return props


class _Label(NamedTuple):
    name: str
    id: int             # LabelID, the session's own number of the label
    type: str           # the labelType enumeration member: Rectangle, Line, PixelLabel, ...


class _Session(NamedTuple):
    images: list[str]                       # ImageFilenames, one path per image
    labels: list[_Label]                    # ROILabelSet.DefinitionStruct, in the session's order
    rois: list[dict[str, object]]           # per image: label name -> its ROIs as saved ([] for none)
    version: str
    where: str

    def counts(self, name: str) -> tuple[int, int]:
        """(ROIs, images that have one) of a label, counted as saved elements."""
        per = [_count(r.get(name)) for r in self.rois]
        return sum(per), sum(1 for n in per if n)

    def said(self) -> str:
        """What the session holds, for an error: its labels, its images and a few of their paths."""
        labels = "; ".join(f"{lb.name!r} (LabelID {lb.id}, {lb.type}, {self.counts(lb.name)[0]} ROIs on "
                           f"{self.counts(lb.name)[1]} images)" for lb in self.labels[:SHOWN * 4]) or "none"
        with_roi = sum(1 for r in self.rois if any(_count(v) for v in r.values()))
        step = max(1, len(self.images) // 3)
        return (f"{self.where} holds an Image Labeler session ({self.version or 'no toolbox version stated'}) of "
                f"{len(self.images)} images, {with_roi} of them with an ROI. Its label definitions: {labels}. Its "
                f"image paths, e.g. {', '.join(map(repr, self.images[::step][:4])) or 'none'}")


def _count(value: object) -> int:
    """How many ROIs a saved value holds: the elements of a struct array, the rows of a matrix, 0 for []."""
    if isinstance(value, _Struct):
        return value.count
    if isinstance(value, np.ndarray):
        return 0 if value.size == 0 else len(value) if value.dtype == object or value.ndim < 2 else value.shape[0]
    return 0 if value is None else 1


def _type(mcos: _Mcos, value: object) -> str:
    """The member name of an enumeration value (a label's Type), or '' when it is not saved as one."""
    if isinstance(value, _Opaque):
        value = value.meta
    names = value.get("ValueNames") if isinstance(value, _Struct) else None
    if isinstance(names, np.ndarray) and names.dtype != object and names.size == 1:
        return mcos.name(int(names.ravel()[0]))
    return value if isinstance(value, str) else ""


def _session(buf: bytes, where: str) -> _Session:
    """The one Image Labeler session object of a v5 MAT-file."""
    if buf.startswith(b"\x89HDF") or b"MATLAB 7.3 MAT-file" in buf[:64]:
        raise ValueError(f"{where} is a v7.3 MAT-file (HDF5); this snippet reads a session saved as v5")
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
    found = [(n, v) for n, v in variables.items() if isinstance(v, _Opaque) and v.cls == SESSION]
    if len(found) != 1 or not isinstance(blob, np.ndarray):
        raise ValueError(f"{where} holds {len(found)} objects of class {SESSION}, and this snippet reads a file "
                         f"with one (what the Image Labeler app's Save Session writes; an exported groundTruth "
                         f"object is another class); its variables are {offered}")
    variable, ref = found[0]
    mcos = _Mcos(blob, where)
    try:
        top = mcos.one(ref, f"variable {variable!r}", where)
        files, version = top.get("ImageFilenames"), top.get("Version")
        if not isinstance(files, np.ndarray) or files.dtype != object or not len(files) \
                or not all(isinstance(f, str) and f for f in files):
            raise ValueError(f"{where}: the session's ImageFilenames is {_said(files)}, not a cell array of image "
                             f"file paths; its saved properties are {', '.join(top) or 'none'}")
        defs = mcos.one(top.get("ROILabelSet"), "ROILabelSet", where).get("DefinitionStruct")
        if not isinstance(defs, _Struct) or not {"Name", "LabelID", "Type"} <= set(defs.fields):
            raise ValueError(f"{where}: the session's ROILabelSet.DefinitionStruct is {_said(defs)}, not a struct "
                             "array with the fields Name, LabelID and Type")
        labels = []
        for k in range(defs.count):
            number = defs.get("LabelID", k)
            if not isinstance(defs.get("Name", k), str) or not isinstance(number, np.ndarray) or number.size != 1:
                raise ValueError(f"{where}: label definition {k + 1} has the Name {_said(defs.get('Name', k))} and "
                                 f"the LabelID {_said(number)}")
            labels.append(_Label(str(defs.get("Name", k)), int(number.ravel()[0]),
                                 _type(mcos, defs.get("Type", k)) or "(type not decoded)"))
        manager = mcos.one(mcos.one(top.get("ROIAnnotations"), "ROIAnnotations", where).get(
            "ROIAnnotationStructManager"), "ROIAnnotations.ROIAnnotationStructManager", where)
        signals = manager.get("AnnotationStructs")
        if not isinstance(signals, np.ndarray) or signals.dtype != object or len(signals) != 1:
            raise ValueError(f"{where}: the session's AnnotationStructs is {_said(signals)}; an image labeling "
                             "session has one, a cell array of one object")
        table = mcos.one(signals[0], "AnnotationStructs{1}", where).get("AnnotationStruct_")
    except (IndexError, struct.error) as e:
        raise ValueError(f"{where}: the session object's MCOS data is not laid out as this snippet reads it "
                         f"({type(e).__name__}: {e})") from None
    images = [str(f) for f in files]
    if not isinstance(table, _Struct) or table.count != len(images):
        raise ValueError(f"{where}: the session's AnnotationStruct_ is {_said(table)}, not a struct array with one "
                         f"element for each of its {len(images)} images")
    lost = [lb.name for lb in labels if lb.name not in table.fields]
    if lost:
        raise ValueError(f"{where}: the labels {lost} have no field in the session's AnnotationStruct_, whose "
                         f"fields are {list(table.fields)}")
    rois = [{name: values[k] for name, values in table.fields.items()} for k in range(len(images))]
    text = [version.get(f) for f in ("Name", "Version", "Release")] if isinstance(version, _Struct) else []
    return _Session(images, labels, rois, " ".join(t for t in text if isinstance(t, str)), where)


def _rectangles(value: object, what: str) -> list[tuple[float, float, float, float]]:
    """The [x y w h] rows of a label's ROIs on one image: a struct array with Position, or a matrix of rows."""
    if isinstance(value, _Struct):
        if "Position" not in value.fields:
            raise ValueError(f"{what} is {_said(value)}, without the field Position")
        parts = value.fields["Position"]
    else:
        parts = [value]
    rows: list[tuple[float, float, float, float]] = []
    for part in parts:
        if not isinstance(part, np.ndarray) or part.dtype == object or part.dtype.kind not in "iuf":
            raise ValueError(f"{what} has a Position that is {_said(part)}, not numbers")
        if part.size == 0:
            continue
        if part.ndim != 2 or part.shape[1] != 4:
            raise ValueError(f"{what} has a Position of shape {part.shape}; a rectangle's is 1x4, [x y w h] (a "
                             "line's or a polygon's is a list of points, which this snippet does not fill)")
        for x, y, w, h in part.astype(np.float64).tolist():
            if not all(np.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0:
                raise ValueError(f"{what} has the rectangle [{x}, {y}, {w}, {h}], which is no [x y w h] of "
                                 "finite numbers with a width and a height above 0")
            rows.append((x, y, w, h))
    return rows


# ------------------------------------------------------------------------------------------------- the images

def _base(path: str) -> str:
    """The file name of a path of either kind of slash."""
    return path.replace("\\", "/").rpartition("/")[2]


def _some(names: list[str]) -> str:
    shown = ", ".join(repr(n) for n in names[:SHOWN])
    return shown if len(names) <= SHOWN else f"{shown}, ... ({len(names)} in all)"


def _offer(files: list[str]) -> str:
    """What a zip holds, folder by folder: file counts by extension and the first names."""
    folders: dict[str, list[str]] = {}
    for name in files:
        folder, _, base = name.rpartition("/")
        folders.setdefault(folder + "/" if folder else "(top level)", []).append(base)
    lines = []
    for folder, bases in sorted(folders.items())[:SHOWN * 2]:
        counts: dict[str, int] = {}
        for base in bases:
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            counts[ext] = counts.get(ext, 0) + 1
        lines.append(f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(counts.items()))
                     + f" ({', '.join(repr(b) for b in sorted(bases)[:3])}{', ...' if len(bases) > 3 else ''})")
    return f"it holds {len(files)} files in {len(folders)} folders: " + "; ".join(lines)


def _open_zip(io: IO, url: str) -> zipfile.ZipFile:
    """The zip of the images: read by range where it can be, else staged whole (a zip that is a deflated member
    of another zip, a server without Range)."""
    try:
        try:
            return zipfile.ZipFile(io.open(url))
        except NeedsFetch:
            return zipfile.ZipFile(open(io.fetch(url), "rb"))
    except zipfile.BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the second url is the zip that holds the session's images, "
                         "<zip url> or <outer zip url>::<inner zip member>") from None


def _key(rx: re.Pattern[str], base: str) -> tuple[str, ...] | None:
    m = rx.fullmatch(base)
    return None if m is None else tuple(g or "" for g in m.groups())


def _pair(session: _Session, wanted: list[int], files: list[str], glob: str | None,
          keys: tuple[re.Pattern[str], re.Pattern[str]] | None, pairs: dict[str, str], where: str) -> dict[int, str]:
    """The zip member of each wanted image of the session, by name: `pairs`, else the keys, else the base name."""
    pool = [n for n in files if glob is None or fnmatchcase(n, glob)]
    if not pool:
        raise ValueError(f"params.glob {glob!r} matches no member of {where}; {_offer(files)}")
    bases = {k: _base(session.images[k]) for k in wanted}
    unknown = sorted(set(pairs) - {_base(p) for p in session.images})
    if unknown:
        raise ValueError(f"params.pairs names {_some(unknown)}, which no image path of the session ends with; its "
                         f"base names are {_some(sorted(_base(p) for p in session.images))}")
    by_base: dict[str, list[str]] = {}
    for n in pool:
        by_base.setdefault(_base(n), []).append(n)
    by_key: dict[tuple[str, ...], list[str]] = {}
    if keys is not None:
        for n in pool:
            key = _key(keys[1], _base(n))
            if key is not None:
                by_key.setdefault(key, []).append(n)
    out: dict[int, str] = {}
    lost: list[str] = []
    for k in wanted:
        base = bases[k]
        if base in pairs:
            target = pairs[base]
            found, how = [target] if target in pool else by_base.get(target, []), f"params.pairs names {target!r}"
        elif keys is not None:
            key = _key(keys[0], base)
            if key is None:
                raise ValueError(f"params.session_key {keys[0].pattern!r} does not match the base name {base!r} of "
                                 f"the session's image {k + 1}; it is matched against the whole base name of every "
                                 "image that params.pairs does not name")
            found, how = by_key.get(key, []), f"params.member_key gives the key {key} to"
        else:
            found, how = by_base.get(base, []), "its base name is that of"
        if len(found) > 1:
            raise ValueError(f"the session's image {base!r} has {len(found)} members in {where}: {how} "
                             f"{_some(found)}. Which of them is meant is not decided here: narrow params.glob or "
                             "params.member_key, or name the member in params.pairs")
        if found:
            out[k] = found[0]
        else:
            lost.append(base)
    if lost:
        free = sorted(set(pool) - set(out.values()))
        if keys is not None:        # those the member key takes for images first: one of them is the one sought
            free.sort(key=lambda n: _key(keys[1], _base(n)) is None)
        raise ValueError(
            f"{len(lost)} of the session's {len(wanted)} images with ROIs have no member in {where}: "
            f"{_some(lost)}. " + ("An image is the member with the key of its path: the groups of "
                                  f"params.session_key {keys[0].pattern!r} on the path's base name, equal as text "
                                  f"to those of params.member_key {keys[1].pattern!r} on the member's"
                                  if keys is not None else
                                  "Without params.session_key and params.member_key an image is the member whose "
                                  "base name is its path's; where the deposit renamed the files, give both: "
                                  "regular expressions over the whole base name whose groups capture what the "
                                  "two names share")
            + ", and params.pairs {session base name: member name} names the member of an image that this does "
              f"not pair. The {len(free)} members no image was paired with: {_some([_base(n) for n in free])}. "
              f"The zip: {_offer(files)}. {session.said()}")
    twice = sorted({m for m in out.values() if list(out.values()).count(m) > 1})
    if twice:
        raise ValueError(f"the member {twice[0]!r} of {where} was paired with "
                         f"{_some([bases[k] for k in wanted if out[k] == twice[0]])}: two images of the session "
                         "are not one file; the keys or params.pairs must tell them apart")
    return out


def _kind(tif: tifffile.TiffFile, member: str) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) of an image, from its TIFF directory; no pixel is read."""
    page = tif.pages[0]
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    if (len(tif.pages) != 1 or dtype is None or dtype.kind not in "ui" or page.samplesperpixel != 1
            or int(page.photometric) != 1 or page.imagedepth != 1):
        raise ValueError(f"{member!r} holds {len(tif.pages)} page(s), the first of {page.imagelength} x "
                         f"{page.imagewidth} (height x width) with {page.samplesperpixel} sample(s) per pixel, "
                         f"{dtype}, photometric {getattr(page.photometric, 'name', page.photometric)}; this "
                         "snippet reads images stored as TIFF files of one grey page (MINISBLACK) of integers")
    return int(page.imagelength), int(page.imagewidth), dtype.newbyteorder("=")


def _tiff(data: bytes, member: str) -> tifffile.TiffFile:
    if data[:4] not in TIFF:
        raise ValueError(f"{member!r} is not a TIFF file: its first bytes are {data[:8]!r}; this snippet reads "
                         "the session's images, and takes the grid of its labels, from single-page grey TIFFs")
    try:
        return tifffile.TiffFile(BytesIO(data), name=_base(member))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{member!r}: not read as a TIFF file ({e})") from None


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a grey page: only the strips or tiles that meet the box are decoded."""
    dtype = np.dtype(page.dtype)
    out = np.zeros((y1 - y0, x1 - x0), dtype.newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i, jpegtables=page.jpegtables)[0]     # (1, rows, columns, 1)
        if seg is None:
            raise ValueError(f"strip or tile {i} of the TIFF {fh.name!r} could not be decoded")
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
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


class _Planes:
    """One image of the session per z plane: its TIFF's pixels, or its rectangles filled on the TIFF's grid."""

    access = "plane"            # an image is one deflated member; a label plane is painted from memory
    voxel_size_nm = None        # a session states none, and the TIFFs' resolution tags are a print size (README)

    def __init__(self, archive: zipfile.ZipFile | None, members: list[str], height: int, width: int,
                 dtype: np.dtype, boxes: list[list[tuple[int, int, int, int, int]]] | None):
        self._zip, self._members, self._boxes = archive, members, boxes     # no zip is kept open for a label
        self._last: tuple[int, bytes] | None = None     # the member inflated last
        self.axes = "zyx"
        self.shape = (len(members), height, width)
        self.dtype = dtype

    def __del__(self) -> None:  # the harness never closes arrays; the zip's handle goes with the array
        if self._zip is not None:
            self._zip.close()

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
        """Rows y0:y1 and columns x0:x1 of plane k."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if y0 >= y1 or x0 >= x1:
            return out
        if self._boxes is not None:
            for value, top, bottom, left, right in self._boxes[k]:      # in painting order: the last is on top
                out[max(top, y0) - y0:max(min(bottom, y1) - y0, 0), max(left, x0) - x0:max(min(right, x1) - x0, 0)] \
                    = value
            return out
        member = self._members[k]
        if self._last is None or self._last[0] != k:
            self._last = (k, self._zip.read(member))    # inflated whole; zipfile checks the member's CRC32
        with _tiff(self._last[1], member) as tif:
            kind = _kind(tif, member)
            if kind != (self.shape[1], self.shape[2], self.dtype):
                raise ValueError(f"{member!r} now reads as {kind}, it was {(*self.shape[1:], self.dtype)} when "
                                 "the array was opened")
            return _box(tif.pages[0], y0, y1, x0, x1)


def _kinds(archive: zipfile.ZipFile, url: str, members: list[str]) -> list[tuple[int, int, np.dtype]]:
    """(height, width, dtype) of each member, from its TIFF directory."""
    out = []
    for member in members:
        info = archive.getinfo(member)
        key = (url, member, info.CRC, info.file_size)
        if key not in _KINDS:
            with _tiff(archive.read(info), member) as tif:      # a TIFF's directory may follow its pixels
                _KINDS[key] = _kind(tif, member)
        out.append(_KINDS[key])
    return out


def _params(params: dict) -> tuple[str | None, tuple[re.Pattern[str], re.Pattern[str]] | None, dict[str, str],
                                   tuple[int, int] | None]:
    """The pairing and size params, checked: (glob, (session key, member key), pairs, size)."""
    glob, pairs, size = params.get("glob"), params.get("pairs"), params.get("size")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be an fnmatch pattern over the image zip's member names, got {glob!r}")
    given = [name for name in ("session_key", "member_key") if params.get(name) is not None]
    keys = None
    if given:
        if len(given) != 2:
            raise ValueError(f"params.{given[0]} is given without the other: session_key and member_key go "
                             "together, an image being the member whose member_key groups equal the groups of "
                             "session_key on its session path's base name")
        compiled = []
        for name in given:
            value = params[name]
            try:
                rx = re.compile(value) if isinstance(value, str) else None
            except re.error as e:
                raise ValueError(f"params.{name} {value!r} is not a regular expression: {e}") from None
            if rx is None or not rx.groups:
                raise ValueError(f"params.{name} must be a regular expression with at least one capture group, "
                                 f"got {value!r}: a name's key is what its groups capture")
            compiled.append(rx)
        if compiled[0].groups != compiled[1].groups:
            raise ValueError(f"params.session_key has {compiled[0].groups} capture groups and params.member_key "
                             f"{compiled[1].groups}; keys of differing length are never equal")
        keys = (compiled[0], compiled[1])
    if pairs is None:
        pairs = {}
    if not isinstance(pairs, dict) or not all(isinstance(a, str) and isinstance(b, str) and a and b
                                              for a, b in pairs.items()):
        raise ValueError("params.pairs must map the base name of a session path to the name of its member in the "
                         f"image zip (the member's base name, or its full name), got {pairs!r}")
    if size is not None:
        if not (isinstance(size, (list, tuple)) and len(size) == 2 and all(
                isinstance(s, int) and not isinstance(s, bool) and s > 0 for s in size)):
            raise ValueError(f"params.size must be [height, width] of the images to read, got {size!r}")
        size = (size[0], size[1])
    return glob, keys, {str(a): str(b) for a, b in pairs.items()}, size


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} takes two urls, the MAT-file of the labeling session and then the zip that holds "
                         f"its images (<zip url> or <outer zip url>::<inner zip member>); got {len(src.urls)}")
    mat_url, zip_url = src.urls
    which, boxes, chosen = src.params.get("array"), src.params.get("boxes"), src.params.get("labels")
    glob, keys, pairs, size = _params(src.params)

    path = io.fetch(mat_url)        # a session is small, and a zip member may be deflated: taken whole
    if path.stat().st_size > MAT_MAX:
        raise ValueError(f"{mat_url} is a file of {path.stat().st_size} bytes, which is not read as a labeling "
                         "session: that holds paths, label definitions and ROIs, no pixels")
    session = _session(path.read_bytes(), mat_url)
    if which not in ("image", "label"):
        raise ValueError(f"params.array must be 'image' (the session's images, for a raw array) or 'label' (their "
                         f"rectangle ROIs, filled), got {which!r}. {session.said()}")
    if which == "image" and (boxes is not None or chosen is not None):
        raise ValueError("params.boxes and params.labels are for array 'label'; the image array holds every image "
                         "of the session that carries an ROI of any label, so that it pairs with each label array")

    read: list[_Label] = []
    if which == "label":
        if boxes not in ("instance", "semantic"):
            raise ValueError(f"params.boxes must be 'instance' (each rectangle filled with its number among its "
                             f"image's read rectangles, from 1) or 'semantic' (filled with its label's LabelID), "
                             f"got {boxes!r}. {session.said()}")
        names = [lb.name for lb in session.labels]
        if chosen is not None and (not isinstance(chosen, list) or not chosen or len(set(map(str, chosen))) != len(
                chosen) or not all(isinstance(c, str) and c in names for c in chosen)):
            raise ValueError(f"params.labels must be a list of label names of the session, each once, got "
                             f"{chosen!r}. {session.said()}")
        read = [lb for lb in session.labels if chosen is None or lb.name in chosen]     # in the session's order
        other = [f"{lb.name!r} ({lb.type})" for lb in read if lb.type != "Rectangle"]
        if other or not read:
            raise ValueError(f"this snippet fills labels of the type Rectangle, and the labels to read include "
                             f"{', '.join(other) or 'none'}: name the Rectangle labels in params.labels. "
                             f"{session.said()}")
        if boxes == "semantic" and (len({lb.id for lb in read}) != len(read)
                                    or not all(0 < lb.id <= 65535 for lb in read)):
            raise ValueError(f"boxes 'semantic' fills a rectangle with its label's LabelID, and the LabelIDs "
                             f"{[lb.id for lb in read]} are not distinct numbers from 1 to 65535. {session.said()}")

    # the planes: every image of the session with an ROI of any label, whatever labels this array reads
    wanted = [k for k, rois in enumerate(session.rois) if any(_count(v) for v in rois.values())]
    if not wanted:
        raise ValueError(f"no image of the session carries an ROI. {session.said()}")
    archive = _open_zip(io, zip_url)
    try:
        files = [n for n in archive.namelist() if not n.endswith("/")]
        member_of = _pair(session, wanted, files, glob, keys, pairs, zip_url)
        kinds = dict(zip(wanted, _kinds(archive, zip_url, [member_of[k] for k in wanted])))
        by_size: dict[tuple[int, int], list[int]] = {}
        for k in wanted:
            by_size.setdefault(kinds[k][:2], []).append(k)
        if size is None and len(by_size) == 1:
            size = next(iter(by_size))
        planes = by_size.get(size) if size is not None else None
        if planes is None:
            sizes = "; ".join(f"[{s[0]}, {s[1]}] ({len(ks)} images, e.g. {_base(member_of[ks[0]])!r})"
                              for s, ks in sorted(by_size.items(), key=lambda item: -len(item[1]))[:SHOWN])
            raise ValueError(
                (f"params.size is needed: the session's {len(wanted)} images are of {len(by_size)} sizes and one "
                 "array holds the images of one" if size is None else
                 f"no image of the session is of params.size [{size[0]}, {size[1]}]")
                + f". As [height, width]: {sizes}. Give the image array and its label arrays the same size")
        height, width = size
        members = [member_of[k] for k in planes]
        if which == "image":
            dtypes = {kinds[k][2] for k in planes}
            if len(dtypes) != 1:
                raise ValueError(f"the {len(planes)} images of size [{height}, {width}] are stored as "
                                 f"{' and '.join(sorted(map(str, dtypes)))}, and one array has one dtype")
            return _Planes(archive, members, height, width, dtypes.pop(), None)

        painted: list[list[tuple[int, int, int, int, int]]] = []
        for k in planes:
            drawn: list[tuple[int, int, int, int, int]] = []
            number = 0
            for lb in read:
                what = f"{mat_url}: label {lb.name!r} on image {k + 1} ({_base(session.images[k])!r})"
                for x, y, w, h in _rectangles(session.rois[k].get(lb.name), what):
                    number += 1
                    # MATLAB's [x y w h] counts pixels from 1 and spans x - 0.5 to x + w - 0.5: the pixels whose
                    # centre lies in it are the columns x .. x + w - 1 of MATLAB, x - 1 .. x + w - 2 here
                    top, bottom = max(int(np.ceil(y - 1.5)), 0), min(int(np.ceil(y + h - 1.5)), height)
                    left, right = max(int(np.ceil(x - 1.5)), 0), min(int(np.ceil(x + w - 1.5)), width)
                    if top >= bottom or left >= right:
                        raise ValueError(f"{what}: the rectangle [{x}, {y}, {w}, {h}] ([x y w h], from 1) keeps no "
                                         f"pixel of the {height} x {width} image {members[len(painted)]!r}; the "
                                         "ROIs were not drawn on this image")
                    drawn.append((number if boxes == "instance" else lb.id, top, bottom, left, right))
            if number > 65535:
                raise ValueError(f"image {k + 1} of the session has {number} rectangles; the label array is uint16")
            # the rectangle that covers more pixels first, so that of two that overlap the smaller is on top,
            # the later one among equals
            drawn.sort(key=lambda b: -(b[2] - b[1]) * (b[4] - b[3]))
            painted.append(drawn)
    except BaseException:
        archive.close()
        raise
    archive.close()
    return _Planes(None, members, height, width, np.dtype(np.uint16), painted)
