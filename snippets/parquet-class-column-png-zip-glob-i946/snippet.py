"""A label only: one class per image, from two columns of an Apache Parquet table, on the grid of a stack of PNG
files (zip members chosen by glob, or plain urls), one file per z plane.

The table has one row per image: a key column names the image's file and a class column holds its class as text
(or as an integer). The urls are the table and the image files, told apart by their first bytes. The planes are
the image files in the order `png-zip-grey-glob-krokicki-92` gives them (the urls in their order, a glob's files
sorted by name), so the label pairs with that raw plane by plane. Every pixel of plane z holds the 1-based
position in `params.classes` of the class of the row whose key names file z.

No Parquet library is on the allowlist, so the file is parsed here: the footer and the page headers are Thrift
compact structs, a page's values are PLAIN or indices into a dictionary page, with definition levels in front
that say which rows are null. `open_array` reads the footer, the column chunks of the two columns (never the
other columns) and the first image's PNG header (for the height and width); `read` costs no bytes.
"""
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"PAR1"
PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
TYPES = ("boolean", "int32", "int64", "int96", "float", "double", "binary", "fixed-length binary")
INT32, INT64, BYTE_ARRAY = 1, 2, 6
CODECS = {0: "uncompressed", 1: "snappy", 2: "gzip", 3: "lzo", 4: "brotli", 5: "lz4 (Hadoop framing)", 6: "zstd",
          7: "lz4_raw"}
ENCODINGS = {0: "PLAIN", 2: "PLAIN_DICTIONARY", 3: "RLE", 4: "BIT_PACKED", 5: "DELTA_BINARY_PACKED",
             6: "DELTA_LENGTH_BYTE_ARRAY", 7: "DELTA_BYTE_ARRAY", 8: "RLE_DICTIONARY", 9: "BYTE_STREAM_SPLIT"}
PLAIN, DICTIONARY, RLE = 0, (2, 8), 3
DATA_V1, DICTIONARY_PAGE, DATA_V2 = 0, 2, 3     # PageHeader.type
CLASSES_MAX = 255               # the label is uint8
SHOWN = 12                      # values, files or columns listed in an error
EXAMPLE_MOST = 4 << 20          # a column chunk longer than this is not read for the example an error shows
FORMS = ("whole name", "file name", "file name without the extension")    # what a key may be of a file
T = TypeVar("T")


# ---- Thrift compact protocol: a struct is returned as {field id: value}, nested structs and lists alike ----

def _varint(b: bytes | memoryview, p: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = b[p]
        p += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, p
        shift += 7


def _zigzag(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


def _value(b: bytes | memoryview, p: int, kind: int) -> tuple[object, int]:
    if kind in (1, 2):                              # a bool field: the value is in the type
        return kind == 1, p
    if kind == 3:
        return struct.unpack_from("b", b, p)[0], p + 1
    if kind in (4, 5, 6):                           # i16, i32, i64
        n, p = _varint(b, p)
        return _zigzag(n), p
    if kind == 7:
        return struct.unpack_from("<d", b, p)[0], p + 8
    if kind == 8:                                   # binary or string
        n, p = _varint(b, p)
        if p + n > len(b):
            raise IndexError("a string runs past the end")
        return bytes(b[p:p + n]), p + n
    if kind in (9, 10):                             # list, set
        head = b[p]
        p += 1
        n, kind = head >> 4, head & 15
        if n == 15:
            n, p = _varint(b, p)
        items = []
        for _ in range(n):
            if kind in (1, 2):                      # a bool in a list is a byte
                item, p = b[p] == 1, p + 1
            else:
                item, p = _value(b, p, kind)
            items.append(item)
        return items, p
    if kind == 12:
        return _struct(b, p)
    raise ValueError(f"Thrift compact type {kind} is not one Parquet metadata uses")


def _struct(b: bytes | memoryview, p: int) -> tuple[dict, int]:
    """The struct at b[p:] and the position after it. A buffer that ends inside it raises IndexError or
    struct.error."""
    out: dict = {}
    field = 0
    while True:
        head = b[p]
        p += 1
        if not head:
            return out, p
        if head >> 4:
            field += head >> 4
        else:
            n, p = _varint(b, p)
            field = _zigzag(n)
        out[field], p = _value(b, p, head & 15)


# ---- Parquet ----

def _hybrid(b: memoryview, p: int, width: int, n: int) -> np.ndarray:
    """n values of `width` bits in Parquet's RLE/bit-packed hybrid encoding, starting at b[p]."""
    out = np.empty(n, np.int64)
    done = 0
    while done < n:
        head, p = _varint(b, p)
        if head & 1:                                # groups of 8 values, bit-packed from the low bit
            size = (head >> 1) * width
            m = min((head >> 1) * 8, n - done)
            if p + size > len(b):
                raise IndexError("a bit-packed run runs past the end")
            bits = np.unpackbits(np.frombuffer(b, np.uint8, size, p), bitorder="little")[:m * width]
            out[done:done + m] = bits.reshape(m, width).astype(np.int64) @ (1 << np.arange(width, dtype=np.int64))
            p += size
        else:                                       # one value, repeated
            size = (width + 7) // 8
            m = min(head >> 1, n - done)
            if p + size > len(b):
                raise IndexError("a run's value runs past the end")
            out[done:done + m] = int.from_bytes(b[p:p + size], "little")
            p += size
        if not m:
            raise ValueError("an empty run")
        done += m
    return out


def _plain(kind: int, b: memoryview, p: int, n: int) -> list[bytes]:
    """n PLAIN values starting at b[p], each as text: a byte string as its bytes (4-byte little-endian length,
    then the bytes), an integer as its decimal digits."""
    if kind in (INT32, INT64):
        size = 4 if kind == INT32 else 8
        if p + n * size > len(b):
            raise IndexError("the integers run past the end of their page")
        return [b"%d" % v for v in np.frombuffer(b, f"<i{size}", n, p).tolist()]
    out = []
    for _ in range(n):
        (size,) = struct.unpack_from("<I", b, p)
        p += 4
        if p + size > len(b):
            raise IndexError("a value runs past the end of its page")
        out.append(bytes(b[p:p + size]))
        p += size
    return out


def _inflate(what: str, data: memoryview, codec: int, size: int) -> memoryview:
    if codec == 0 or not len(data) and not size:
        return data
    raw = bytes(data)
    if codec == 1:
        out = imagecodecs.snappy_decode(raw)
    elif codec == 2:
        out = imagecodecs.gzip_decode(raw)
    elif codec == 4:
        out = imagecodecs.brotli_decode(raw)
    elif codec == 6:
        out = imagecodecs.zstd_decode(raw)
    elif codec == 7:
        out = imagecodecs.lz4_decode(raw, header=False, out=size)
    else:
        raise ValueError(f"{what}: pages compressed with {CODECS.get(codec, codec)}, which this snippet does not "
                         "inflate (it reads uncompressed, snappy, gzip, brotli, zstd and lz4_raw)")
    if len(out) != size:
        raise ValueError(f"{what}: a page inflates to {len(out)} bytes, its header says {size}")
    return memoryview(out)


def _reading(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work(the open file)`: read by range, or from the whole file, staged, where ranges will not do (a
    server that ignores Range, a deflated zip member), which the open or the first read says."""
    try:
        with io.open(url) as fh:
            return work(fh)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return work(fh)


def _footer(io: IO, url: str) -> dict:
    """The file's FileMetaData."""
    def read(fh: BinaryIO) -> bytes:
        size = fh.seek(0, 2)
        fh.seek(max(size - 8, 0))
        tail = fh.read(8)
        if len(tail) < 8 or tail[4:] != MAGIC:
            fh.seek(0)
            what = ("an encrypted Parquet file (footer magic PARE), which this snippet does not read"
                    if tail[4:] == b"PARE" else f"not a Parquet file: it starts {fh.read(8)!r} and ends {tail!r}")
            raise ValueError(f"{url}: {what}")
        (length,) = struct.unpack("<I", tail[:4])
        if length > size - 8:
            raise ValueError(f"{url}: the footer says it is {length} bytes long in a file of {size}")
        fh.seek(size - 8 - length)
        return fh.read(length)

    data = _reading(io, url, read)
    try:
        meta, _ = _struct(data, 0)
        if not isinstance(meta.get(2), list) or not isinstance(meta.get(4, []), list):
            raise ValueError("no schema")
    except (IndexError, ValueError, struct.error, RecursionError) as e:
        raise ValueError(f"{url}: the Parquet footer cannot be parsed ({type(e).__name__}: {e})") from None
    return meta


class _Leaf:
    """A leaf of the schema: one stored column, named by its path joined with dots."""

    def __init__(self, index: int, path: tuple[str, ...], element: dict, max_def: int, max_rep: int):
        self.index, self.name, self.max_def, self.max_rep = index, ".".join(path), max_def, max_rep
        self.type = element.get(1)
        text = 6 in element or 10 in element    # a converted or logical type: a string, an enum...
        self.kind = "?"
        if isinstance(self.type, int) and 0 <= self.type < len(TYPES):
            self.kind = "string" if self.type == BYTE_ARRAY and text else TYPES[self.type]
        # what a key or a class can be read from: one text or one integer per row
        self.offered = not max_rep and (self.kind == "string" or self.type in (INT32, INT64))

    def __str__(self) -> str:
        return f"{self.name} ({self.kind}{', a list' if self.max_rep else ''})"


def _leaves(schema: list[dict]) -> list[_Leaf]:
    leaves: list[_Leaf] = []

    def walk(i: int, path: tuple[str, ...], max_def: int, max_rep: int) -> int:
        element = schema[i]
        if i:       # the root is the table, not a column
            path += (element.get(4, b"").decode("utf-8", "replace"),)
            max_def += element.get(3, 0) != 0       # optional or repeated: one more definition level
            max_rep += element.get(3, 0) == 2
        children = element.get(5, 0)
        if i and not children:
            leaves.append(_Leaf(len(leaves), path, element, max_def, max_rep))
        i += 1
        for _ in range(children):
            i = walk(i, path, max_def, max_rep)
        return i

    try:
        walk(0, (), 0, 0)
    except (IndexError, AttributeError, TypeError) as e:
        raise ValueError(f"the schema of the Parquet footer cannot be parsed ({type(e).__name__}: {e})") from None
    return leaves


def _pages(what: str, raw: memoryview, leaf: _Leaf, codec: int, rows: int) -> list[bytes | None]:
    """The values of a column chunk, whose pages are `raw`: one per row, as text, None for a null."""
    out: list[bytes | None] = []
    dictionary: list[bytes] | None = None
    width = leaf.max_def.bit_length()
    p = 0
    while len(out) < rows:
        if p >= len(raw):
            raise ValueError(f"{what}: its pages hold {len(out)} rows, the footer says {rows}")
        try:
            header, p = _struct(raw, p)
        except ValueError as e:
            raise ValueError(f"{what}: no page header at byte {p} of the column chunk ({e})") from None
        if header[3] < 0 or p + header[3] > len(raw):
            raise ValueError(f"{what}: a page of {header[3]} bytes runs past the end of the column chunk")
        body, p = raw[p:p + header[3]], p + header[3]
        if header[1] == DICTIONARY_PAGE:
            if header[7].get(2, PLAIN) not in (PLAIN, 2):
                raise ValueError(f"{what}: a dictionary page that is {ENCODINGS.get(header[7][2], header[7][2])}"
                                 "-encoded, which this snippet does not read")
            dictionary = _plain(leaf.type, _inflate(what, body, codec, header[2]), 0, header[7][1])
            continue
        if header[1] == DATA_V1:
            n, encoding = header[5][1], header[5][2]
            data, at, levels = _inflate(what, body, codec, header[2]), 0, None
            if leaf.max_def:
                if header[5].get(3, RLE) != RLE:
                    raise ValueError(f"{what}: definition levels are {ENCODINGS.get(header[5][3])}-encoded, "
                                     "which this snippet does not read")
                (size,) = struct.unpack_from("<I", data, 0)
                levels, at = _hybrid(data, 4, width, n), 4 + size
        elif header[1] == DATA_V2:
            n, encoding, size = header[8][1], header[8][4], header[8].get(5, 0) + header[8].get(6, 0)
            levels = _hybrid(body, header[8].get(6, 0), width, n) if leaf.max_def else None
            data, at = body[size:], 0
            if header[8].get(7, True):
                data = _inflate(what, data, codec, header[2] - size)
        else:
            continue                                # an index page: not rows
        present = np.ones(n, bool) if levels is None else levels == leaf.max_def
        count = int(present.sum())
        if encoding == PLAIN:
            stored = _plain(leaf.type, data, at, count)
        elif encoding in DICTIONARY:
            if dictionary is None:
                raise ValueError(f"{what}: a page refers to a dictionary, and the chunk has no dictionary page "
                                 "before it")
            stored = [dictionary[k] for k in _hybrid(data, at + 1, data[at], count).tolist()] if count else []
        else:
            raise ValueError(f"{what}: values are {ENCODINGS.get(encoding, encoding)}-encoded, which this snippet "
                             "does not read (it reads PLAIN and dictionary pages)")
        values = iter(stored)
        out.extend(next(values) if here else None for here in present.tolist())
    if len(out) != rows:
        raise ValueError(f"{what}: its pages hold {len(out)} rows, the footer says {rows}")
    return out


def _chunk(io: IO, url: str, leaf: _Leaf, group: int, row_group: dict, most: int | None = None) \
        -> list[bytes | None]:
    """The values of one column in one row group: the column chunk is read whole, in one read, and its pages
    are decoded. With `most`, a chunk longer than that is not read (ValueError)."""
    what = f"{url}: column {leaf.name!r}, row group {group}"
    try:
        rows, chunk = row_group[3], row_group[1][leaf.index]
        meta = chunk.get(3)
        if chunk.get(1) or not isinstance(meta, dict):
            raise ValueError(f"{what}: its pages are in another file or its metadata is encrypted")
        codec, data, dictionary, size = meta[4], meta[9], meta.get(11) or 0, meta[7]
        start = dictionary if 0 < dictionary < data else data       # the chunk's first page
        if start < 4 or size < 0 or most is not None and size > most:
            raise ValueError(f"{what}: a column chunk of {size} bytes at byte {start}, which is not read")
        if not rows:
            return []

        def read(fh: BinaryIO) -> bytes:
            fh.seek(start)
            return fh.read(size)

        raw = _reading(io, url, read)
        if len(raw) != size:
            raise ValueError(f"{what}: the file ends {size - len(raw)} bytes before the column chunk does")
        return _pages(what, memoryview(raw), leaf, codec, rows)
    except (IndexError, KeyError, TypeError, AttributeError, struct.error) as e:
        raise ValueError(f"{what} cannot be parsed ({type(e).__name__}: {e})") from None


def _text(value: bytes | None, most: int = 80) -> str:
    """A value of the table as an error shows it."""
    if value is None:
        return "(null)"
    text = value.decode("utf-8", "replace")
    return repr(text[:most] + ("..." if len(text) > most else ""))


def _offers(io: IO, url: str, meta: dict, leaves: list[_Leaf]) -> str:
    """What the table offers a column param: its columns of one text or one integer per row, each with the
    value of its first row, and its other columns."""
    def example(leaf: _Leaf) -> str:
        try:
            group = next(g for g in enumerate(meta.get(4, [])) if g[1].get(3))
            return f", e.g. {_text(_chunk(io, url, leaf, *group, most=EXAMPLE_MOST)[0], 60)}"
        except (StopIteration, ValueError, AttributeError):
            return ""

    offered = [leaf for leaf in leaves if leaf.offered]
    shown = [f"{leaf.name!r} ({leaf.kind}{example(leaf)})" for leaf in offered[:SHOWN]]
    others = [str(leaf) for leaf in leaves if not leaf.offered]
    return (f"The table has {meta.get(3)} rows and these columns of one text or one integer per row (a key or a "
            f"class is one of them): {', '.join(shown) or 'none'}"
            + (f", ... ({len(offered)} in all: {', '.join(repr(leaf.name) for leaf in offered[SHOWN:])})"
               if len(offered) > SHOWN else "")
            + f"; its other columns: {', '.join(others[:3 * SHOWN]) or 'none'}"
            + (f", ... ({len(others)} in all)" if len(others) > 3 * SHOWN else ""))


def _column(io: IO, url: str, meta: dict, leaves: list[_Leaf], param: str, role: str, column: object) -> _Leaf:
    """The leaf a column param names, or an error that lists the table's columns."""
    for leaf in leaves:
        if leaf.offered and leaf.name == column:
            return leaf
    raise ValueError(f"{url}: params.{param} must name the column that {role}, got {column!r}. "
                     + _offers(io, url, meta, leaves))


# ---- the image files ----

def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What params.skip and a key are matched against: a zip member's name, a plain file's whole url."""
    return _split(url)[1] or url


def _forms(url: str) -> tuple[str, str, str]:
    """The three forms of a file's name that a key may be (FORMS): whole, file name, file name without the
    extension. A plain url's query is not part of its file name."""
    member = _split(url)[1]
    name = member if member is not None else url
    file = (member if member is not None else url.split("?", 1)[0]).rstrip("/").rpartition("/")[2]
    return name, file, file.rpartition(".")[0] or file


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file."""
    return _reading(io, url, lambda fh: fh.read(n))


def _plane(io: IO, url: str) -> tuple[int, int]:
    """(height, width) from a PNG's header."""
    head = _head(io, url, PNG_HEAD)
    if len(head) < PNG_HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG with an IHDR chunk after its signature (starts {head[:8]!r})")
    width, height = struct.unpack(">II", head[16:24])
    if not width or not height:
        raise ValueError(f"{url}: a PNG of {width}x{height} (width x height)")
    return height, width


# ---- the label ----

class _Classes:
    """zyx class ids: every pixel of plane z holds the class of the image file that plane z is."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None       # a table of classes and a PNG state no pixel size

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self.shape: tuple[int, ...] = (len(ids), height, width)
        self.dtype: np.dtype = np.dtype("uint8")
        self._ids = ids                                 # one class id per plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        ids, rows, cols = np.asarray(self._ids[z]), np.arange(ny)[y], np.arange(nx)[x]  # an int out of range raises
        out = np.empty(ids.shape + rows.shape + cols.shape, self.dtype)
        out[...] = ids.reshape(ids.shape + (1,) * (rows.ndim + cols.ndim))
        return out


def _listed(counts: dict[bytes | None, int]) -> str:
    """A column's values with their row counts, for an error."""
    values = sorted((v for v in counts if v is not None))
    shown = [f"{_text(v)} ({counts[v]} rows)" for v in values[:2 * SHOWN]]
    return (f"{len(values)} values: {', '.join(shown) or 'none'}"
            + (f", ... (not all {len(values)} are listed)" if len(values) > len(shown) else "")
            + (f"; {counts[None]} rows are null" if None in counts else ""))


def _rows(keys: list[bytes | None], values: list[bytes | None], urls: list[str], table: str, key_column: str,
          class_column: str) -> list[int]:
    """The row of each file: the one whose key is the file's name, in the one form (FORMS) in which every file
    has a row."""
    first: dict[bytes, int] = {}
    conflict: dict[bytes, int] = {}             # a key that two rows with different classes hold: the second row
    for row, key in enumerate(keys):
        if key is None:
            continue
        if key not in first:
            first[key] = row
        elif values[row] != values[first[key]]:
            conflict.setdefault(key, row)
    forms = [tuple(f.encode() for f in _forms(url)) for url in urls]
    found = [sum(names[k] in first for names in forms) for k in range(len(FORMS))]
    if len(urls) not in found:
        best = max(range(len(FORMS)), key=lambda k: found[k])
        missing = [names[best].decode() for names in forms if names[best] not in first]
        raise ValueError(
            f"params.key_column {key_column!r} of {table} does not name every image file: of the {len(urls)} files "
            f"the urls name, " + ", ".join(f"{n} have a row by their {form}" for n, form in zip(found, FORMS))
            + f". Without a row, by their {FORMS[best]}: {missing[:5]}{' ...' if len(missing) > 5 else ''}. The "
            f"column's first values are {', '.join(_text(k) for k in keys[:3])}, in {len(keys)} rows. Every file "
            "needs a row whose key is its name in one of the three forms, the same form for all files; params.skip "
            "leaves a file out (give the raw the same skip)")
    form = found.index(len(urls))
    rows: list[int] = []
    taken: dict[int, str] = {}
    for url, names in zip(urls, forms):
        key = names[form]
        row = first[key]
        if key in conflict:
            raise ValueError(f"{table}: rows {row} and {conflict[key]} both have {_text(key)} in {key_column!r}, the "
                             f"key of {_name(url)}, with the classes {_text(values[row])} and "
                             f"{_text(values[conflict[key]])} in {class_column!r}: the file has no one class")
        if row in taken:
            raise ValueError(f"{table}: row {row} ({key_column!r} {_text(key)}) is the row of two files, "
                             f"{taken[row]} and {_name(url)}, which share their {FORMS[form]}; a row is the class "
                             "of one file")
        taken[row] = _name(url)
        rows.append(row)
    return rows


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    class_column, key_column, classes, skip = (params.get(k) for k in ("class_column", "key_column", "classes", "skip"))
    for param, column in (("class_column", class_column), ("key_column", key_column)):
        if column is not None and not (isinstance(column, str) and column):
            raise ValueError(f"params.{param} must be a column's name (text), got {column!r}")
    if classes is not None and not (isinstance(classes, list) and 1 <= len(classes) <= CLASSES_MAX
                                    and all(isinstance(c, str) for c in classes)
                                    and len(set(classes)) == len(classes)):
        raise ValueError(f"params.classes must be a list of 1 to {CLASSES_MAX} different values of the class column, "
                         f"each as the table writes it (text; a number in quotes), got {classes!r}")
    if skip is not None and not (isinstance(skip, list) and skip and all(isinstance(s, str) and s for s in skip)):
        raise ValueError("params.skip must be a list of file name patterns such as ['*/img_007.png'], got "
                         f"{skip!r}")

    # the urls: Parquet tables and image files, told apart by the first bytes of each url's first file
    tables: list[str] = []
    images: list[str] = []
    for url in src.urls:
        files = _expand(url, io)
        head = _head(io, files[0], 8)
        if head[:4] == MAGIC:
            tables += files
        elif head == PNG:
            images += files
        else:
            raise ValueError(f"{files[0]} starts {head!r}: neither a Parquet table (PAR1) nor a PNG file. This "
                             "snippet reads the table that holds the classes and the PNG files it names")
    if not tables or not images:
        raise ValueError(f"the urls must name the Parquet table and the PNG files (a zip glob or plain urls); they "
                         f"name {len(tables)} Parquet files and {len(images)} PNG files")
    if len(set(images)) != len(images):
        raise ValueError("the urls (after glob expansion) name the same image file twice")
    for pattern in skip or []:
        if not any(fnmatchcase(_name(u), pattern) for u in images):
            raise ValueError(f"params.skip pattern {pattern!r} matches none of the {len(images)} image files the "
                             f"urls name (the first is {_name(images[0])!r}, the last {_name(images[-1])!r}); a "
                             "pattern is matched against a zip member's whole name, folders included, or a plain "
                             "file's url, and '*' also crosses '/'")
    kept = [u for u in images if not any(fnmatchcase(_name(u), pattern) for pattern in skip or [])]
    if not kept:
        raise ValueError(f"params.skip leaves none of the {len(images)} image files the urls name")

    # the two columns, through every row group of every table
    keys: list[bytes | None] = []
    values: list[bytes | None] = []
    for url in tables:
        meta = _footer(io, url)
        leaves = _leaves(meta[2])
        of_class = _column(io, url, meta, leaves, "class_column", "holds each image's class", class_column)
        of_key = _column(io, url, meta, leaves, "key_column", "names each row's image file", key_column)
        for group, row_group in enumerate(meta.get(4, [])):
            values += _chunk(io, url, of_class, group, row_group)
            keys += _chunk(io, url, of_key, group, row_group)
    table = tables[0] if len(tables) == 1 else f"the {len(tables)} tables ({tables[0]}, ...)"

    counts: dict[bytes | None, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    if len(counts) - (None in counts) > CLASSES_MAX:
        raise ValueError(f"params.class_column {class_column!r} of {table} has {len(counts) - (None in counts)} "
                         f"different values in {len(values)} rows (the first {_text(values[0])}): it is not a column "
                         f"of classes, of which this snippet reads {CLASSES_MAX} at most")
    if classes is None:
        raise ValueError(f"params.classes is required: the values of {class_column!r} in class id order (id = "
                         f"position, from 1). {table} has {_listed(counts)}")
    ids = {c.encode(): k for k, c in enumerate(classes, 1)}
    absent = [c for c in classes if c.encode() not in counts]
    unnamed = [_text(v) for v in sorted(v for v in counts if v is not None and v not in ids)]
    if absent or unnamed:
        raise ValueError(f"params.classes {classes} does not fit {class_column!r} of {table}: "
                         + "; ".join(part for part in (
                             f"{absent[:SHOWN]} are not values of the column" if absent else "",
                             f"its values {', '.join(unnamed[:SHOWN])} are not in classes" if unnamed else "") if part)
                         + f". The column has {_listed(counts)}; classes must hold each of them once, in class id "
                         "order")

    rows = _rows(keys, values, kept, table, key_column, class_column)
    # a row without a class (null) is 0: the table states no class for that image
    of_plane = np.array([0 if values[row] is None else ids[values[row]] for row in rows], np.uint8)
    return _Classes(of_plane, *_plane(io, kept[0]))
