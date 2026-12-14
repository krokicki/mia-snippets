"""The rectangle labels of a MATLAB Image Labeler session, rasterised on the grids of the TIFF images it names.

The session is what the Image Labeler app of the Computer Vision Toolbox saves: a MATLAB v5 MAT-file whose one
variable is an object of class vision.internal.imageLabeler.tool.Session. MATLAB keeps such objects (its MCOS
classes) apart from the variable, in the file's subsystem; this module parses the MAT-file, the subsystem's object
tables and the session's objects itself (numpy only, nothing is constructed from a name). The session holds the
image file names (paths on the labeller's computer), the label definitions (name, LabelID, type) and, per image
and label, the ROIs; a Rectangle label's ROI is [x y w h] in pixels counted from 1.

The two urls are the session `.mat` and the zip that holds the images (a plain URL, or a zip that is itself a
member of a zip), told apart by their first bytes. `params.images` is a glob over that zip's members; every match
is one z plane, sorted by member name, and carries the rectangles of the session entry it pairs with: by file name
without extension, by what `params.pair_by` finds in both names, or as `params.renamed` says.

`open_array` reads the session, the image zip's directory and the first image's TIFF header; `read` reads the
header of each image it paints. No pixel is decoded.
"""
import io as stdio
import re
import struct
import zlib
from fnmatch import fnmatchcase
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SESSION = "vision.internal.imageLabeler.tool.Session"
RECTANGLE = "Rectangle"
LAYOUT = ("Session.ROILabelSet.DefinitionStruct (Name, LabelID, Type), Session.ImageFilenames and "
          "Session.ROIAnnotations.ROIAnnotationStructManager.AnnotationStructs{1}.AnnotationStruct_, as the Image "
          "Labeler of Computer Vision Toolbox 9.3 (R2020b) saves them")
MAT_BYTES = 64 << 20        # a session file larger than this is not read
INFLATED = 256 << 20        # bytes the compressed elements of one file may inflate to
DEPTH = 64                  # nesting of cells and structs
REF = 0xDD000000            # first word of the uint32 array that stands for MCOS objects
SHOWN = 12                  # names listed in an error before it is cut
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

# MAT-file data types (mi*) that are plain numbers, and array classes (mx*)
_MI = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 9: "f8", 12: "i8", 13: "u8"}
_MI_MATRIX, _MI_COMPRESSED = 14, 15
_MI_TEXT = {16: "utf-8", 17: "utf-16", 18: "utf-32"}
_MX_CELL, _MX_STRUCT, _MX_OBJECT, _MX_CHAR, _MX_SPARSE, _MX_FUNCTION, _MX_OPAQUE = 1, 2, 3, 4, 5, 16, 17
_MX_NUMERIC = range(6, 16)


class _Cell(NamedTuple):
    dims: tuple[int, ...]
    items: list[object]             # column-major


class _Struct(NamedTuple):
    dims: tuple[int, ...]
    fields: list[str]
    items: list[dict[str, object]]  # one dict per element, column-major


class _Opaque(NamedTuple):
    system: str                     # "MCOS" for MATLAB's class objects
    cls: str
    meta: object                    # for MCOS: the uint32 reference array, or FileWrapper__'s cell


class _Other(NamedTuple):
    kind: str                       # an array class this module skips: sparse, function handle, old-style object


class _Label(NamedTuple):
    name: str
    id: int                         # the session's LabelID
    kind: str                       # the session's labelType: Rectangle, Line, PixelLabel, ...


class _Session(NamedTuple):
    files: list[str]                            # ImageFilenames, as stored
    labels: list[_Label]                        # definition order
    rois: list[dict[str, list[np.ndarray]]]     # per image: label name -> its ROIs' Position arrays
    version: str                                # what saved it, for messages


Rect = tuple[int, int, int, int, int]           # x0, y0, xe, ye ([x0, xe) x [y0, ye), 0-based), index into labels


def _cut(text: object, n: int = 120) -> str:
    """A value for an error message, cut short: what a file holds is untrusted text."""
    shown = repr(text)
    return shown if len(shown) <= n else shown[:n] + "..."


def _some(names: list[str]) -> str:
    return ", ".join(_cut(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _show(value: object) -> str:
    """What a parsed MATLAB value is, for an error message."""
    if isinstance(value, np.ndarray):
        return f"a {value.dtype} array {list(value.shape)}"
    if isinstance(value, _Cell):
        return f"a cell array {list(value.dims)}"
    if isinstance(value, _Struct):
        return f"a struct array {list(value.dims)} with fields {_some(value.fields)}"
    if isinstance(value, _Opaque):
        return f"an object of class {_cut(value.cls)}"
    if isinstance(value, _Other):
        return f"a {value.kind}"
    if isinstance(value, str):
        return f"the text {_cut(value)}"
    return "nothing" if value is None else _cut(value)


class _Mat:
    """Reader of MAT-file level 5 data elements in one byte order. Arrays are numpy arrays in MATLAB's shape,
    char rows str, cells and structs _Cell and _Struct, class objects _Opaque; sparse arrays, function handles
    and old-style objects are skipped as _Other."""

    def __init__(self, url: str, order: str):
        self._url, self._e, self._left = url, order, INFLATED

    def fail(self, why: str) -> ValueError:
        return ValueError(f"{self._url}: not a MAT-file this snippet reads: {why}")

    def _tag(self, buf: bytes, pos: int) -> tuple[int, int, int, int]:
        """(data type, start of the data, bytes of data, start of the next element) of the element at pos."""
        if pos + 8 > len(buf):
            raise self.fail(f"a data element starts at byte {pos} of {len(buf)}")
        first, size = struct.unpack_from(self._e + "II", buf, pos)
        if first >> 16:                                 # small element: type and size in one word, data in the next
            kind, size, start, nxt = first & 0xFFFF, first >> 16, pos + 4, pos + 8
            if size > 4:
                raise self.fail(f"a small data element at byte {pos} claims {size} bytes")
        else:
            kind, start, nxt = first, pos + 8, pos + 8 + ((size + 7) & ~7)
        if start + size > len(buf):
            raise self.fail(f"the data element at byte {pos} ({size} bytes) passes the end of its {len(buf)} bytes")
        return kind, start, size, nxt

    def _data(self, buf: bytes, pos: int) -> tuple[np.ndarray | str, int]:
        """A plain element: numbers as a 1-D array, text as str; and where the next element starts."""
        kind, start, size, nxt = self._tag(buf, pos)
        if kind in _MI:
            dtype = np.dtype(self._e + _MI[kind])
            return np.frombuffer(buf, dtype, size // dtype.itemsize, start), nxt
        if kind in _MI_TEXT:
            codec = _MI_TEXT[kind] + ("" if kind == 16 else "-le" if self._e == "<" else "-be")
            return buf[start:start + size].decode(codec, "replace"), nxt
        raise self.fail(f"data type {kind} at byte {pos} where numbers or text are expected")

    def _numbers(self, buf: bytes, pos: int, what: str) -> tuple[np.ndarray, int]:
        value, nxt = self._data(buf, pos)
        if isinstance(value, str):
            raise self.fail(f"text where {what} are expected, at byte {pos}")
        return value, nxt

    def _name(self, buf: bytes, pos: int) -> tuple[str, int]:
        value, nxt = self._numbers(buf, pos, "the bytes of a name")
        return value.tobytes().decode("latin-1"), nxt

    def element(self, buf: bytes, pos: int, depth: int = 0) -> tuple[str, object, int]:
        """(name, value, start of the next element) of the array element at pos, inflated if it is compressed."""
        kind, start, size, nxt = self._tag(buf, pos)
        if kind == _MI_COMPRESSED:
            inflater = zlib.decompressobj()
            try:
                data = inflater.decompress(buf[start:start + size], self._left + 1)
            except zlib.error as e:
                raise self.fail(f"the compressed element at byte {pos} does not inflate ({e})") from None
            if len(data) > self._left:
                raise self.fail(f"its compressed elements inflate to more than {INFLATED} bytes")
            self._left -= len(data)
            name, value, _ = self.element(data, 0, depth)
            return name, value, start + size            # a compressed element is not padded
        if kind != _MI_MATRIX:
            raise self.fail(f"data type {kind} at byte {pos} where an array (miMATRIX) is expected")
        name, value = self._matrix(buf, start, start + size, depth)
        return name, value, nxt

    def _matrix(self, buf: bytes, pos: int, end: int, depth: int) -> tuple[str, object]:
        if depth > DEPTH:
            raise self.fail(f"cells and structs are nested deeper than {DEPTH}")
        if pos == end:
            return "", np.zeros((0, 0))                 # MATLAB's [] where a value is absent
        flags, pos = self._numbers(buf, pos, "array flags")
        if len(flags) < 1:
            raise self.fail("an array has no flags")
        cls, logical, cplx = int(flags[0]) & 0xFF, int(flags[0]) & 0x200, int(flags[0]) & 0x800
        if cls == _MX_OPAQUE:                           # no dimensions: name, type system, class name, contents
            name, pos = self._name(buf, pos)
            system, pos = self._name(buf, pos)
            cname, pos = self._name(buf, pos)
            _, meta, _ = self.element(buf, pos, depth + 1)
            return name, _Opaque(system, cname, meta)
        dims_, pos = self._numbers(buf, pos, "dimensions")
        dims = tuple(int(d) for d in dims_)
        if not dims or min(dims) < 0:
            raise self.fail(f"an array has dimensions {list(dims)}")
        name, pos = self._name(buf, pos)
        count = 1
        for d in dims:
            count *= d
        if cls == _MX_CELL:
            if count * 8 > end - pos:
                raise self.fail(f"a cell array {list(dims)} has fewer bytes than cells")
            items = []
            for _ in range(count):
                _, value, pos = self.element(buf, pos, depth + 1)
                items.append(value)
            return name, _Cell(dims, items)
        if cls == _MX_STRUCT:
            width_, pos = self._numbers(buf, pos, "a field name length")
            names, pos = self._numbers(buf, pos, "field names")
            width = int(width_[0]) if len(width_) else 0
            raw = names.tobytes()
            if width < 1 or len(raw) % width:
                raise self.fail(f"a struct has {len(raw)} bytes of field names of length {width}")
            fields = [raw[i:i + width].split(b"\0")[0].decode("latin-1") for i in range(0, len(raw), width)]
            if count * len(fields) * 8 > end - pos:
                raise self.fail(f"a struct array {list(dims)} has fewer bytes than fields")
            elements = []
            for _ in range(count):
                one = {}
                for field in fields:
                    _, one[field], pos = self.element(buf, pos, depth + 1)
                elements.append(one)
            return name, _Struct(dims, fields, elements)
        if cls == _MX_CHAR:
            value, pos = self._data(buf, pos)
            if count == 0:
                return name, ""
            if len(dims) != 2 or dims[0] != 1:
                return name, _Other(f"char array {list(dims)}")
            if isinstance(value, np.ndarray):
                if value.dtype.itemsize == 2:           # UTF-16 code units
                    value = value.astype("<u2").tobytes().decode("utf-16-le", "replace")
                else:
                    value = "".join(chr(int(c)) for c in value)
            return name, value
        if cls in _MX_NUMERIC:
            if cplx:
                return name, _Other("complex array")
            value, pos = self._numbers(buf, pos, "the numbers of an array")
            if len(value) != count:
                raise self.fail(f"an array {list(dims)} holds {len(value)} numbers")
            value = value.reshape(dims, order="F")
            return name, value.astype(bool) if logical else value
        kinds = {_MX_SPARSE: "sparse array", _MX_FUNCTION: "function handle", _MX_OBJECT: "old-style object"}
        if cls not in kinds:
            raise self.fail(f"array class {cls}")
        return name, _Other(kinds[cls])                 # its bytes are skipped: the element's size says where it ends


def _load(data: bytes, url: str) -> tuple[dict[str, object], np.ndarray | None]:
    """A v5 MAT-file's variables by name, and the bytes of its subsystem (where MATLAB keeps the contents of class
    objects) or None when it has none."""
    if len(data) < 128 or not data.startswith(b"MATLAB 5.0 MAT-file"):
        hint = (" (a v7.3 MAT-file is HDF5 and is not read here)" if data.startswith(b"MATLAB 7.3")
                or data[:8] == b"\x89HDF\r\n\x1a\n" else "")
        raise ValueError(f"{url}: not a MATLAB v5 MAT-file{hint}: header={data[:24]!r}")
    order = {b"IM": "<", b"MI": ">"}.get(data[126:128])
    if order is None:
        raise ValueError(f"{url}: its MAT-file header has the endian indicator {data[126:128]!r}")
    mat = _Mat(url, order)
    offset = struct.unpack_from(order + "Q", data, 116)[0]      # 0 or blanks when there is no subsystem
    variables: dict[str, object] = {}
    subsystem = None
    pos = 128
    while pos < len(data):
        at = pos
        name, value, pos = mat.element(data, pos)
        if at == offset and isinstance(value, np.ndarray) and value.dtype == np.uint8:
            subsystem = value
        else:
            variables[name] = value
    return variables, subsystem


class _Objects:
    """The MCOS objects of a MAT-file's subsystem: the class and the saved properties of each object id.

    The subsystem is a small MAT-file of its own whose struct has the field MCOS, an object of class FileWrapper__
    holding a cell array. Cell 1 is a table: a version, the names every other entry refers to by number, and
    regions of uint32 words - the classes (namespace and name), the objects (class, and the number of a property
    block of one of two kinds) and the property blocks (name, kind of value, value: a name, the number of one of
    the following cells, or a number). The last cell holds each class's default property values."""

    def __init__(self, subsystem: np.ndarray, url: str):
        self._url = url
        raw = subsystem.tobytes()
        order = {b"IM": "<", b"MI": ">"}.get(raw[2:4])
        if len(raw) < 16 or order is None:
            raise self._fail(f"it starts {raw[:8]!r}")
        _, top, _ = _Mat(url, order).element(raw, 8)
        wrapper = top.items[0].get("MCOS") if isinstance(top, _Struct) and len(top.items) == 1 else None
        if not (isinstance(wrapper, _Opaque) and wrapper.cls == "FileWrapper__" and isinstance(wrapper.meta, _Cell)
                and len(wrapper.meta.items) >= 3 and isinstance(wrapper.meta.items[0], np.ndarray)
                and wrapper.meta.items[0].dtype == np.uint8):
            raise self._fail(f"it holds {_show(top)}, not a struct whose field MCOS is a FileWrapper__ of cells")
        self._cells = wrapper.meta.items
        table = self._cells[0].tobytes()
        if len(table) < 40:
            raise self._fail(f"its table has {len(table)} bytes")
        version, count = struct.unpack_from(order + "II", table, 0)
        ends = struct.unpack_from(order + "8I", table, 8)
        if not 2 <= version <= 4:
            raise self._fail(f"its table has version {version}; versions 2 to 4 are read")
        if (not 40 <= ends[0] <= ends[1] <= ends[2] <= ends[3] <= ends[4] <= len(table)
                or any(e % 8 for e in ends[:5])):
            raise self._fail(f"the regions of its table end at {list(ends)} of {len(table)} bytes")
        names = table[40:ends[0]].split(b"\0")
        if len(names) <= count:
            raise self._fail(f"its table promises {count} names and holds {len(names) - 1}")
        self._names = [n.decode("latin-1") for n in names[:count]]

        def words(start: int, end: int) -> list[int]:
            return np.frombuffer(table, order + "u4", (end - start) // 4, start).tolist()

        classes, type1, objects, type2 = (words(a, b) for a, b in zip(ends[:4], ends[1:5]))
        if len(classes) % 4 or len(objects) % 6:
            raise self._fail(f"its class and object tables have {len(classes)} and {len(objects)} words")
        self._classes = [self._class_name(*classes[i:i + 2]) for i in range(0, len(classes), 4)]
        self._objects = [tuple(objects[i:i + 6]) for i in range(0, len(objects), 6)]
        self._blocks = (None, self._property_blocks(type1), self._property_blocks(type2))
        defaults = self._cells[-1]
        self._defaults = defaults.items if isinstance(defaults, _Cell) else []

    def _fail(self, why: str) -> ValueError:
        return ValueError(f"{self._url}: the subsystem that holds its MATLAB objects is not one this snippet "
                          f"reads: {why}")

    def _text(self, number: int) -> str:
        if not 1 <= number <= len(self._names):
            raise self._fail(f"name {number} of {len(self._names)} is referred to")
        return self._names[number - 1]

    def _class_name(self, namespace: int, name: int) -> str:
        if not name:
            return ""
        return (self._text(namespace) + "." if namespace else "") + self._text(name)

    def _property_blocks(self, words: list[int]) -> list[list[tuple[int, int, int]]]:
        """Blocks of (number of properties, then name, kind and value of each), each padded to 8 bytes; block 0 is
        the region's empty first 8 bytes."""
        blocks: list[list[tuple[int, int, int]]] = [[]]
        pos = 2
        while pos < len(words):
            count = words[pos]
            if pos + 1 + 3 * count > len(words):
                raise self._fail(f"a property block of {count} properties passes the end of its region")
            blocks.append([tuple(words[pos + 1 + 3 * k:pos + 4 + 3 * k]) for k in range(count)])
            pos += 1 + 3 * count
            pos += pos % 2
        return blocks

    def refs(self, value: object) -> list[int] | None:
        """The object ids a value stands for, or None when it is not an object reference: a uint32 array of
        0xDD000000, the number of dimensions, the dimensions, one id per element and the class id."""
        if not (isinstance(value, np.ndarray) and value.dtype.kind == "u" and value.dtype.itemsize == 4
                and value.size >= 5 and int(value.flat[0]) == REF):
            return None
        words = [int(w) for w in value.ravel(order="F")]
        ndims = words[1]
        if not 2 <= ndims <= len(words) - 3:
            return None
        count = 1
        for d in words[2:2 + ndims]:
            count *= d
        ids = words[2 + ndims:-1]
        if len(ids) != count or not all(1 <= i < len(self._objects) and self._objects[i][0] == words[-1] for i in ids):
            return None
        return ids

    def class_of(self, obj: int) -> str:
        cls = self._objects[obj][0]
        return self._classes[cls] if 0 <= cls < len(self._classes) else ""

    def state(self, obj: int) -> dict[str, object]:
        """An object's saved properties by name, over its class's defaults. An object whose class saves itself
        through saveobj has the one property 'any', a struct: its fields are returned in its place."""
        cls, _, _, type1, type2, _ = self._objects[obj]
        blocks = self._blocks[1] if type1 else self._blocks[2]
        number = type1 or type2
        if number >= len(blocks):
            raise self._fail(f"object {obj} names property block {number} of {len(blocks) - 1}")
        default = self._defaults[cls] if cls < len(self._defaults) else None
        props = dict(default.items[0]) if isinstance(default, _Struct) and len(default.items) == 1 else {}
        for name, kind, value in blocks[number]:
            if kind == 0:
                props[self._text(name)] = self._text(value)
            elif kind == 1:
                if value + 2 >= len(self._cells):
                    raise self._fail(f"object {obj} names cell {value + 2} of {len(self._cells)}")
                props[self._text(name)] = self._cells[value + 2]
            elif kind == 2:
                props[self._text(name)] = value
            else:
                raise self._fail(f"object {obj} has a property of kind {kind}")
        saved = props.get("any")
        if isinstance(saved, _Struct) and len(saved.items) == 1:
            return saved.items[0]
        return props

    def enum_names(self, value: object) -> list[str] | None:
        """The member names of an enumeration value (a struct with EnumerationInstanceTag and ValueNames, numbers
        into the table's names), or None when the value is not one."""
        if not (isinstance(value, _Struct) and len(value.items) == 1 and "EnumerationInstanceTag" in value.fields):
            return None
        numbers = value.items[0].get("ValueNames")
        if not isinstance(numbers, np.ndarray):
            return None
        return [self._text(int(n)) for n in numbers.ravel(order="F")]


def _read_session(data: bytes, url: str) -> _Session:
    """The image file names, label definitions and ROIs of an Image Labeler session file."""
    variables, subsystem = _load(data, url)
    held = ", ".join(f"{_cut(n)} ({_show(v)})" for n, v in list(variables.items())[:SHOWN]) or "no variable"
    found = [v for v in variables.values() if isinstance(v, _Opaque) and v.system == "MCOS" and v.cls == SESSION]
    if len(found) != 1 or subsystem is None:
        raise ValueError(f"{url}: this snippet reads a MAT-file with one Image Labeler session, a variable of class "
                         f"{SESSION} (what the app's 'Save Session' writes; a groundTruth object exported from "
                         f"the app is another layout). The file holds: {held}")
    objects = _Objects(subsystem, url)

    def fail(path: str, value: object, wanted: str) -> ValueError:
        return ValueError(f"{url}: the session's {path} is {_show(value)}, not {wanted}. This snippet reads "
                          f"{LAYOUT}; a session of another release may be laid out otherwise")

    def follow(value: object, path: str) -> dict[str, object]:
        ids = objects.refs(value)
        if ids is None or len(ids) != 1:
            raise fail(path, value, "one object")
        return objects.state(ids[0])

    session = follow(found[0].meta, "variable")
    about = session.get("Version")
    about = about.items[0] if isinstance(about, _Struct) and len(about.items) == 1 else {}
    version = " ".join(str(about[k]) for k in ("Name", "Version", "Release") if isinstance(about.get(k), str))

    names = session.get("ImageFilenames")
    if not (isinstance(names, _Cell) and names.items and all(isinstance(n, str) and n for n in names.items)):
        raise fail("ImageFilenames", names, "a cell array of file names")

    definitions = follow(session.get("ROILabelSet"), "ROILabelSet").get("DefinitionStruct")
    if not (isinstance(definitions, _Struct) and definitions.items):
        raise fail("ROILabelSet.DefinitionStruct", definitions, "a struct array with one element per label")
    labels = []
    for i, one in enumerate(definitions.items):
        name, number, kinds = one.get("Name"), one.get("LabelID"), objects.enum_names(one.get("Type"))
        where = f"ROILabelSet.DefinitionStruct({i + 1})"
        if not (isinstance(name, str) and name):
            raise fail(f"{where}.Name", name, "a label name")
        if not (isinstance(number, np.ndarray) and number.size == 1 and float(number.flat[0]).is_integer()
                and 1 <= float(number.flat[0]) <= 65535):
            raise fail(f"{where}.LabelID", number, "one whole number from 1 to 65535")
        if kinds is None or len(kinds) != 1:
            raise fail(f"{where}.Type", one.get("Type"), "one labelType enumeration value")
        labels.append(_Label(name, int(number.flat[0]), kinds[0]))
    if len({lb.name for lb in labels}) != len(labels) or len({lb.id for lb in labels}) != len(labels):
        raise ValueError(f"{url}: the session's label definitions repeat a name or a LabelID: "
                         f"{_some([f'{lb.name} ({lb.id})' for lb in labels])}")

    manager = follow(follow(session.get("ROIAnnotations"), "ROIAnnotations").get("ROIAnnotationStructManager"),
                     "ROIAnnotations.ROIAnnotationStructManager")
    path = "ROIAnnotations.ROIAnnotationStructManager.AnnotationStructs"
    signals = manager.get("AnnotationStructs")
    if not (isinstance(signals, _Cell) and len(signals.items) == 1):
        raise fail(path, signals, "a cell array with one annotation set (one image collection)")
    path += "{1}.AnnotationStruct_"
    table = follow(signals.items[0], path[:-18]).get("AnnotationStruct_")
    if not (isinstance(table, _Struct) and len(table.items) == len(names.items)):
        raise fail(path, table, f"a struct array with one element per image file name ({len(names.items)})")
    known = {lb.name: lb for lb in labels}
    if unknown := [f for f in table.fields if f not in known]:
        raise ValueError(f"{url}: the session's annotations have the fields {_some(unknown)}, which are not among "
                         f"its label definitions {_some(list(known))}")
    rois: list[dict[str, list[np.ndarray]]] = []
    for i, one in enumerate(table.items):
        entry: dict[str, list[np.ndarray]] = {}
        for field, value in one.items():
            where = f"{path}({i + 1}).{field}"
            if isinstance(value, np.ndarray) and value.size == 0:
                continue                                # [] where the image has no ROI of this label
            if not (isinstance(value, _Struct) and "Position" in value.fields):
                raise fail(where, value, "[] or a struct array of ROIs with the field Position")
            for k, roi in enumerate(value.items):
                position = roi["Position"]
                if not (isinstance(position, np.ndarray) and position.dtype.kind in "fiu" and position.size):
                    raise fail(f"{where}({k + 1}).Position", position, "an array of numbers")
                entry.setdefault(field, []).append(position)
        rois.append(entry)
    return _Session(list(names.items), labels, rois, version or "an unnamed release")


def _file_name(path: str) -> str:
    """The part after the last / or \\: session paths are those of the labeller's computer, often Windows."""
    return path.replace("\\", "/").rpartition("/")[2]


def _stem(name: str) -> str:
    return name.rpartition(".")[0] or name


def _offered(session: _Session) -> str:
    """The session's labels with what they hold, for an error message."""
    out = []
    for lb in session.labels:
        counts = [len(entry.get(lb.name, [])) for entry in session.rois]
        out.append(f"{_cut(lb.name)} (LabelID {lb.id}, {lb.kind}, {sum(counts)} ROIs in {sum(c > 0 for c in counts)} "
                   f"of {len(counts)} images)")
    return "; ".join(out[:64]) + (f"; ... ({len(out)} labels in all)" if len(out) > 64 else "")


def _rects(session: _Session, entry: int, shape: tuple[int, int], url: str) -> list[Rect]:
    """The rectangles of one session entry as the whole pixels they cover in a (Y, X) image, in the order that
    numbers them: labels in definition order, each label's ROIs in stored order. A Rectangle ROI is [x y w h]
    with x, y the column and row of its top-left pixel counted from 1, covering w columns and h rows."""
    ny, nx = shape
    out: list[Rect] = []
    for index, lb in enumerate(session.labels):
        if lb.kind != RECTANGLE:
            continue
        for k, position in enumerate(session.rois[entry].get(lb.name, [])):
            where = f"{url}: {_cut(_file_name(session.files[entry]))} label {_cut(lb.name)} ROI {k + 1}"
            if position.shape != (1, 4):
                raise ValueError(f"{where}: its Position is {_show(position)}, not one [x y w h] row")
            x, y, w, h = (float(v) for v in position.ravel())
            if not all(v.is_integer() for v in (x, y, w, h)):
                raise ValueError(f"{where}: [x y w h] = {[x, y, w, h]} is not in whole pixels; this snippet does "
                                 "not decide which pixels a fractional rectangle covers")
            if w < 1 or h < 1 or x < 1 or y < 1 or x - 1 + w > nx or y - 1 + h > ny:
                raise ValueError(f"{where}: [x y w h] = {[int(x), int(y), int(w), int(h)]} (pixels counted from 1) "
                                 f"is empty or reaches outside the {nx}x{ny} image it is paired with")
            out.append((int(x) - 1, int(y) - 1, int(x) - 1 + int(w), int(y) - 1 + int(h), index))
    if len(out) > 65535:
        raise ValueError(f"{url}: {_cut(_file_name(session.files[entry]))} has {len(out)} rectangles, more than "
                         "uint16 ids")
    return out


def _paint(shape: tuple[int, int], rects: list[Rect], mode: str, labels: list[_Label], chosen: set[int]) -> np.ndarray:
    """Rectangles filled largest first, so the smaller of two that overlap is on top (their order breaks ties).
    instance: the rectangle's 1-based position among all rectangles of its image (also those of labels that are
    not chosen, so ids agree between arrays); semantic: its label's LabelID. 0 is background."""
    todo = sorted((-(xe - x0) * (ye - y0), i, x0, y0, xe, ye, index)
                  for i, (x0, y0, xe, ye, index) in enumerate(rects) if index in chosen)
    out = np.zeros(shape, np.uint16)
    for _, i, x0, y0, xe, ye, index in todo:
        out[y0:ye, x0:xe] = i + 1 if mode == "instance" else labels[index].id
    return out


def _head(io: IO, url: str, limit: int) -> bytes:
    """The file's first `limit` bytes."""
    try:
        with io.open(url) as f:
            return f.read(limit)
    except NeedsFetch:              # a deflated zip member: staged whole
        with io.fetch(url).open("rb") as f:
            return f.read(limit)


def _open_zip(io: IO, url: str) -> ZipFile:
    """The zip at `url`: read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(open(io.fetch(url), "rb"))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e})") from None


def _folders(infos: list[ZipInfo]) -> str:
    """The zip's folders with how many files of each extension they hold, for an error message."""
    count: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, name = info.filename.rpartition("/")
        ext = "." + name.rpartition(".")[2].lower() if "." in name else "(no extension)"
        count.setdefault(folder + "/" if folder else "(top level)", {}).setdefault(ext, 0)
        count[folder + "/" if folder else "(top level)"][ext] += 1
    shown = [f"{_cut(folder)} ({', '.join(f'{n} {ext}' for ext, n in sorted(exts.items())[:8])})"
             for folder, exts in sorted(count.items())]
    return "; ".join(shown[:SHOWN]) + (f"; ... ({len(shown)} folders in all)" if len(shown) > SHOWN else "")


def _grid(z: ZipFile, info: ZipInfo, url: str) -> tuple[tuple[int, int], int]:
    """(Y, X) and the Orientation tag (1 when absent) of a TIFF member's first page; nothing is decoded."""
    where = f"{url}::{info.filename}"
    data = z.read(info)             # zipfile inflates the member and checks its CRC
    if data[:4] not in TIFF_MAGIC:
        raise ValueError(f"{where} is not a TIFF file (header={data[:4]!r}); this snippet takes the grid of a "
                         "plane from a TIFF header")
    try:
        with tifffile.TiffFile(stdio.BytesIO(data)) as tif:
            page = tif.pages[0]
            tag = page.tags.get("Orientation")
            return (int(page.imagelength), int(page.imagewidth)), int(tag.value) if tag is not None else 1
    except (tifffile.TiffFileError, ValueError, IndexError, struct.error) as e:
        raise ValueError(f"{where}: its TIFF header cannot be read ({type(e).__name__}: {e})") from None


def _pair(session: _Session, members: list[str], pair_by: str | None, renamed: dict[str, str], mat_url: str,
          images: str) -> list[int]:
    """For each image member (file names, in plane order) the index of the session entry it carries. Every member
    gets exactly one entry and every entry one member, or this raises with what is left over on both sides."""
    files = [_file_name(f) for f in session.files]
    for what, names in ((f"{mat_url}: the session names", files), (f"params.images {images!r} matches", members)):
        if twice := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"{what} two files called {_some(twice)} in different folders; images and session "
                             "entries are paired by file name")
    entry_of: dict[str, int] = {}
    for old, new in renamed.items():
        if old not in files or new not in members or new in entry_of:
            raise ValueError(f"params.renamed {{{old!r}: {new!r}}} must map a file name of the session to the file "
                             f"name of one image of params.images, each used once. The session names "
                             f"{_some(sorted(files))}; the images are {_some(sorted(members))}")
        entry_of[new] = files.index(old)

    def key(name: str, what: str) -> object:
        if pair_by is None:
            return _stem(name)
        found = re.search(pair_by, _stem(name))
        if found is None:
            raise ValueError(f"params.pair_by {pair_by!r} finds nothing in the {what} name {_cut(_stem(name))}; it "
                             "must find the text that pairs them in every image and session file name that "
                             "params.renamed does not pair")
        return found.groups() or found.group(0)

    left_files = {i: key(f, "session's file") for i, f in enumerate(files) if f not in renamed}
    left_members = {m: key(m, "image's file") for m in members if m not in entry_of}
    by_key: dict[object, int] = {}
    for i, k in left_files.items():
        if k in by_key:
            raise ValueError(f"params.pair_by {pair_by!r} finds the same text {_cut(k)} in the session's "
                             f"{_cut(files[by_key[k]])} and {_cut(files[i])}")
        by_key[k] = i
    taken: dict[object, str] = {}
    for m, k in left_members.items():
        if k in taken:
            raise ValueError(f"{'params.pair_by ' + repr(pair_by) + ' finds the same text' if pair_by else 'the name'}"
                             f" {_cut(k)} in the images {_cut(taken[k])} and {_cut(m)}; narrow params.images to the "
                             "files the session names")
        taken[k] = m
        if k in by_key:
            entry_of[m] = by_key[k]
    lone_files = sorted(files[i] for i, k in left_files.items() if k not in taken)
    lone_members = sorted(m for m in members if m not in entry_of)
    if lone_files or lone_members:
        how = f"what params.pair_by {pair_by!r} finds in it" if pair_by else "its file name without extension"
        raise ValueError(
            f"{mat_url}: the session's {len(files)} images and the {len(members)} files of params.images {images!r} "
            f"do not pair one to one by {how}. {len(lone_files)} session entries without an image: "
            f"{_some(lone_files) or 'none'}. {len(lone_members)} images without a session entry: "
            f"{_some(lone_members) or 'none'}. Narrow params.images to the files that were labelled, give "
            "params.pair_by (a regular expression that finds the same text in both names), or name single pairs in "
            "params.renamed {session file name: image file name}")
    return [entry_of[m] for m in members]


class _Planes:
    """One image per z plane, axes zyx: the rectangles of its session entry painted on the grid its TIFF header
    gives."""

    def __init__(self, z: ZipFile, zip_url: str, infos: list[ZipInfo], session: _Session, entries: list[int],
                 mode: str, chosen: set[int], mat_url: str):
        self._z, self._zip_url, self._infos, self._mode, self._chosen = z, zip_url, infos, mode, chosen
        self._session, self._entries, self._mat_url = session, entries, mat_url
        self._file_shape = _grid(z, infos[0], zip_url)[0]
        for entry in entries:                           # every image must have the first one's shape
            _rects(session, entry, self._file_shape, mat_url)
        self.axes = "zyx"
        self.shape = (len(infos),) + self._file_shape
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a plane is painted whole; it costs its image's TIFF header
        self.voxel_size_nm = None       # the session states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._infos))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._infos))[z])[inner]      # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        info = self._infos[k]
        shape, orientation = _grid(self._z, info, self._zip_url)
        if shape != self._file_shape:
            raise ValueError(f"{self._zip_url}::{info.filename} is {shape}, not the first image's "
                             f"{self._file_shape}; all images of one array must agree")
        rects = _rects(self._session, self._entries[k], shape, self._mat_url)
        if rects and orientation != 1:
            raise ValueError(f"{self._zip_url}::{info.filename} has TIFF orientation {orientation}, so its stored "
                             "rows and columns are turned against the picture the rectangles were drawn on; this "
                             "snippet cannot tell which of the two the session's coordinates mean")
        return _paint(shape, rects, self._mode, self._session.labels, self._chosen)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, wanted, images, pair_by, renamed = (params.get(k) for k in ("boxes", "labels", "images", "pair_by",
                                                                      "renamed"))
    if len(src.urls) != 2 or any(ch in url.rpartition("::")[2] for url in src.urls for ch in "*?["):
        raise ValueError("this snippet takes two urls (no globs), the Image Labeler session .mat and the zip that "
                         f"holds the images it names, got {list(src.urls)}")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}")
    if pair_by is not None:
        if not isinstance(pair_by, str) or not pair_by:
            raise ValueError(f"params.pair_by must be a regular expression, got {pair_by!r}")
        try:
            re.search(pair_by, "")
        except re.error as e:
            raise ValueError(f"params.pair_by {pair_by!r} is not a regular expression: {e}") from None
    if renamed is not None and not (isinstance(renamed, dict) and renamed
                                    and all(isinstance(k, str) and isinstance(v, str) for k, v in renamed.items())):
        raise ValueError("params.renamed must map session file names to image file names, "
                         f"{{'<name in the session>': '<name in the zip>'}}, got {renamed!r}")
    mats = [url for url in src.urls if _head(io, url, 6) == b"MATLAB"]
    if len(mats) != 1:
        raise ValueError(f"exactly one of the two urls must be a MATLAB MAT-file (the session), the other the zip "
                         f"of the images; {len(mats)} of {list(src.urls)} start with 'MATLAB'")
    mat_url = mats[0]
    zip_url = src.urls[1 - src.urls.index(mat_url)]
    data = _head(io, mat_url, MAT_BYTES + 1)
    if len(data) > MAT_BYTES:
        raise ValueError(f"{mat_url} is larger than {MAT_BYTES} bytes; this snippet reads a labeling session, "
                         "which holds names and coordinates only")
    session = _read_session(data, mat_url)
    names = [lb.name for lb in session.labels]
    if not (isinstance(wanted, list) and wanted and len(set(map(str, wanted))) == len(wanted)
            and all(isinstance(w, str) and w in names for w in wanted)):
        raise ValueError(f"params.labels must list the session's labels to paint (distinct names out of its "
                         f"definitions; give all of them for every rectangle), got {wanted!r}. {mat_url} (saved by "
                         f"{_cut(session.version)}) defines: {_offered(session)}")
    if other := [lb for lb in session.labels if lb.name in wanted and lb.kind != RECTANGLE]:
        raise ValueError(f"params.labels names {_some([f'{lb.name} ({lb.kind})' for lb in other])}: this snippet "
                         f"paints {RECTANGLE} labels only. {mat_url} defines: {_offered(session)}")
    z = _open_zip(io, zip_url)
    files = [i for i in z.infolist() if not i.is_dir()]
    stored = _some(sorted(_file_name(f) for f in session.files))
    if not isinstance(images, str) or not images:
        raise ValueError(f"params.images must be a pattern over the member names of {zip_url} that stands for the "
                         f"images the session names, such as '<folder>/*.tif', got {images!r}. The zip has: "
                         f"{_folders(files)}. The session names {len(session.files)} files: {stored}")
    # a name the directory lists twice is read as zipfile reads it, from its last entry
    matched = {i.filename: i for i in files if fnmatchcase(i.filename, images)}
    if not matched:
        raise ValueError(f"no member of {zip_url} matches params.images {images!r}. The zip has: {_folders(files)}. "
                         f"The session names {len(session.files)} files: {stored}")
    infos = [matched[name] for name in sorted(matched)]             # plane order: member names sorted as strings
    entries = _pair(session, [_file_name(i.filename) for i in infos], pair_by, renamed or {}, mat_url, images)
    chosen = {i for i, lb in enumerate(session.labels) if lb.name in wanted}
    return _Planes(z, zip_url, infos, session, entries, mode, chosen, mat_url)
