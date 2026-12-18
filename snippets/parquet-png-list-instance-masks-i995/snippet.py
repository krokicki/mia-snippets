"""The masks of a list column of an Apache Parquet table, one instance-id plane per row, rows stacked along z.

A Parquet file is a table: here each row is one sample, and a list column holds that sample's instance masks,
one PNG file per object (a Hugging Face `List(Image)` column: a list of structs of `bytes` and `path`), a
different number in each row. `params.column` names the column. The array is `zyx`, z being the row of the table
(through the urls in their order), and a row's plane holds the id k + 1 where element k of its list is not zero
and 0 elsewhere. Where two masks overlap the later element of the list keeps the pixel; an empty or null list is
a plane of zeros. So the array pairs row by row with an image column of the same table, read by
parquet-png-column-krokicki-132.

No Parquet library is on the allowlist, so the file is parsed here: the footer and the page headers are Thrift
compact structs; a page's values are length-prefixed byte strings (PLAIN) or indices into a dictionary page, with
repetition levels in front that say where a row's list starts and definition levels that say which entries are
elements, which are nulls and which stand for an empty list. `open_array` reads the footer of every file and the
column's pages up to its first mask (for the PNG header: the plane's size); `read` finds a row's page through the
column's offset index (or by walking the pages when the file has none), reads it and decodes the row's PNGs.
"""
import struct
from bisect import bisect_right
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"PAR1"
TYPES = ("boolean", "int32", "int64", "int96", "float", "double", "binary", "fixed-length binary")
BYTE_ARRAY = 6
REPEATED = 2                            # SchemaElement.repetition_type
CODECS = {0: "uncompressed", 1: "snappy", 2: "gzip", 3: "lzo", 4: "brotli", 5: "lz4 (Hadoop framing)", 6: "zstd",
          7: "lz4_raw"}
ENCODINGS = {0: "PLAIN", 2: "PLAIN_DICTIONARY", 3: "RLE", 4: "BIT_PACKED", 5: "DELTA_BINARY_PACKED",
             6: "DELTA_LENGTH_BYTE_ARRAY", 7: "DELTA_BYTE_ARRAY", 8: "RLE_DICTIONARY", 9: "BYTE_STREAM_SPLIT"}
PLAIN, DICTIONARY, RLE = 0, (2, 8), 3
DATA_V1, DICTIONARY_PAGE, DATA_V2 = 0, 2, 3     # PageHeader.type
HEADER_GUESS = 1024                     # bytes read for a page header at first; one with statistics can be longer
HEADER_MOST = 1 << 24
T = TypeVar("T")
SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_HEADER = 33                         # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
DTYPE = np.dtype(np.uint16)             # ids 1..65535: the masks of one row
Element = memoryview | None             # one element of a row's list: a PNG file, or None for a null


# ---- Thrift compact protocol: a struct is returned as {field id: value}, nested structs and lists alike ----

def _varint(b: bytes, p: int) -> tuple[int, int]:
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


def _value(b: bytes, p: int, kind: int) -> tuple[object, int]:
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


def _struct(b: bytes, p: int) -> tuple[dict, int]:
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

def _hybrid(b: bytes, p: int, width: int, n: int) -> np.ndarray:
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


def _plain(b: memoryview, p: int, n: int) -> list[memoryview]:
    """n PLAIN byte strings (4-byte little-endian length, then the bytes) starting at b[p], not copied."""
    out = []
    for _ in range(n):
        (size,) = struct.unpack_from("<I", b, p)
        p += 4
        if p + size > len(b):
            raise IndexError("a value runs past the end of its page")
        out.append(b[p:p + size])
        p += size
    return out


def _inflate(what: str, data: memoryview, codec: int, size: int) -> memoryview:
    if codec == 0:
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
        raise ValueError(f"{what}: pages compressed with {CODECS.get(codec, codec)}, which this snippet does not inflate "
                         "(it reads uncompressed, snappy, gzip, brotli, zstd and lz4_raw)")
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
    """A leaf of the schema: one stored column."""

    def __init__(self, index: int, path: tuple[str, ...], short: tuple[str, ...], element: dict, max_def: int,
                 max_rep: int, list_def: int):
        self.index, self.path, self.max_def, self.max_rep = index, path, max_def, max_rep
        self.list_def = list_def                    # the lowest definition level of an entry that is an element
        self.type = element.get(1)
        self.text = 6 in element or 10 in element   # a converted or logical type: a string, JSON, a decimal...
        # how params.column names it: without the list's own two levels (`list.element`), and a struct of `bytes`
        # and `path` (an Image) by the struct's name: mask.list.element.bytes is 'mask'
        self.name = ".".join(short[:-1] if len(short) > 1 and short[-1] == "bytes" else short)

    @property
    def masks(self) -> bool:
        return self.type == BYTE_ARRAY and not self.text and self.max_rep == 1

    def __str__(self) -> str:
        kind = TYPES[self.type] if isinstance(self.type, int) and 0 <= self.type < len(TYPES) else "?"
        if self.type == BYTE_ARRAY and self.text:
            kind = "string"
        lists = ("", ", a list", ", a list of lists")[min(self.max_rep, 2)]
        return f"{'.'.join(self.path)} ({kind}{lists})"


def _leaves(schema: list[dict]) -> list[_Leaf]:
    leaves: list[_Leaf] = []

    def walk(i: int, path: tuple[str, ...], short: tuple[str, ...], max_def: int, max_rep: int, list_def: int,
             wrapper: bool) -> int:
        """`wrapper`: this node is the only child of a list's repeated group (`element`), a level without a name
        of its own."""
        element = schema[i]
        children = element.get(5, 0)
        inner = False
        if i:       # the root is the table, not a column
            name = element.get(4, b"").decode("utf-8", "replace")
            path += (name,)
            max_def += element.get(3, 0) != 0       # optional or repeated: one more definition level
            if element.get(3, 0) == REPEATED:
                max_rep += 1
                list_def = max_def
                # the three-level list `<name> (LIST) { repeated group list { <element> } }` is named <name>
                inner = children == 1 and len(short) > 0
                if not inner and not short:
                    short += (name,)                # a bare repeated field is its own name
            elif not wrapper:
                short += (name,)
        if i and not children:
            leaves.append(_Leaf(len(leaves), path, short or path[-1:], element, max_def, max_rep, list_def))
        i += 1
        for _ in range(children):
            i = walk(i, path, short, max_def, max_rep, list_def, inner)
        return i

    walk(0, (), (), 0, 0, 0, False)
    return leaves


def _column(url: str, meta: dict, column: object) -> _Leaf:
    """The leaf params.column names, or an error that lists the table's columns."""
    leaves = _leaves(meta[2])
    if isinstance(column, str):
        want = tuple(column.split("."))
        for match in (lambda leaf: leaf.path == want, lambda leaf: leaf.path == want + ("bytes",),
                      lambda leaf: leaf.name == column):
            found = [leaf for leaf in leaves if leaf.masks and match(leaf)]
            if len(found) == 1:
                return found[0]
    offers = [leaf.name for leaf in leaves if leaf.masks]
    if len(set(offers)) < len(offers):              # two fields of one element struct: only the full paths tell
        offers = [".".join(leaf.path) for leaf in leaves if leaf.masks]
    others = [str(leaf) for leaf in leaves if not leaf.masks]
    raise ValueError(
        f"{url}: params.column must name the list column that holds the masks, got {column!r}. The table has "
        f"{meta.get(3)} rows and these list columns of binary values (one could hold a list of mask files per "
        f"row): {', '.join(map(repr, offers)) or 'none'}; its other columns: {', '.join(others) or 'none'}")


class _Chunk:
    """One column chunk: the rows of one column in one row group of one file."""

    def __init__(self, io: IO, url: str, leaf: _Leaf, group: int, rows: int, chunk: dict):
        meta = chunk.get(3)
        self.what = f"{url}: column {'.'.join(leaf.path)!r}, row group {group}"
        if chunk.get(1) or not isinstance(meta, dict):
            raise ValueError(f"{self.what}: its pages are in another file or its metadata is encrypted")
        self._io, self.url, self.rows = io, url, rows
        self._codec, self._max_def, self._list_def = meta[4], leaf.max_def, leaf.list_def
        data, dictionary = meta[9], meta.get(11) or 0
        self._start = dictionary if 0 < dictionary < data else data     # the chunk's first page
        self._end = self._start + meta[7]
        self._index = (chunk[4], chunk[5]) if chunk.get(4) and chunk.get(5) else None    # the OffsetIndex
        # data pages: (the first row that starts in it, offset, size with header, it starts inside a row)
        self._pages: list[tuple[int, int, int, bool]] | None = None
        self._walked = (self._start, 0)     # without an index: the next page header to read, the rows before it
        self._dictionary: list[memoryview] | None = None
        self._kept: tuple[int, list[list[Element]]] = (0, [])       # the last page read: first row, its rows

    def row(self, i: int) -> list[Element]:
        """The list of row i of the chunk: its elements in order, None for a null one."""
        first, rows = self._kept
        if not first <= i < first + len(rows):
            try:
                first, rows = _reading(self._io, self.url, lambda fh: self._read(fh, i))
            except (IndexError, KeyError, TypeError, StopIteration, struct.error) as e:
                raise ValueError(f"{self.what}: the page of row {i} cannot be parsed ({type(e).__name__}: {e})") \
                    from None
            if not i < first + len(rows):
                raise ValueError(f"{self.what}: the page at row {first} holds {len(rows)} rows, the page index "
                                 f"says row {i} is among them")
            self._kept = (first, rows)
        return rows[i - first]

    def _read(self, fh: BinaryIO, i: int) -> tuple[int, list[list[Element]]]:
        """The rows that start in the data page where row i starts, each whole, and the first one's number."""
        k = self._locate(fh, i)
        first, offset, size, _ = self._pages[k]
        lead, rows = self._values(fh, *self._page(fh, offset, size))
        if lead and self._index:
            raise ValueError(f"{self.what}: the page at byte {offset} starts inside a row, which a file with a "
                             "page index does not do")
        # a V1 page of a file without a page index may end inside a row: the row goes on in the next pages
        while rows and self._more(fh, k + 1) and self._pages[k + 1][3]:
            k += 1
            lead, started = self._values(fh, *self._page(fh, *self._pages[k][1:3]))
            rows[-1].extend(lead)
            if started:
                break
        return first, rows

    def _more(self, fh: BinaryIO, k: int) -> bool:
        """Whether the chunk has a data page k, reading page headers up to it where there is no index."""
        while len(self._pages) <= k and self._walked[0] < self._end:
            self._walk(fh)
        return len(self._pages) > k

    def _walk(self, fh: BinaryIO) -> None:
        """Without an offset index: read the next page's header, and note the page where it is a data page."""
        offset, rows = self._walked
        header, length = self._header(fh, offset)
        if header[3] < 0:
            raise ValueError(f"{self.what}: the page header at byte {offset} has a negative size")
        size = length + header[3]
        if header[1] == DATA_V2:                    # a V2 page holds whole rows and says how many
            if header[8][3] < 0:
                raise ValueError(f"{self.what}: the page header at byte {offset} has a negative number of rows")
            self._pages.append((rows, offset, size, False))
            rows += header[8][3]
        elif header[1] == DATA_V1:                  # a V1 page says how many entries: its levels say which start a row
            repetition = self._levels(*self._page(fh, offset, size))[0]
            inside = bool(len(repetition) and repetition[0])
            if inside and not self._pages:
                raise ValueError(f"{self.what}: its first page starts inside a row")
            self._pages.append((rows, offset, size, inside))
            rows += int((repetition == 0).sum())
        self._walked = (offset + size, rows)

    def _locate(self, fh: BinaryIO, i: int) -> int:
        """The number of the data page in which row i starts."""
        if self._pages is None:
            self._pages = []
            if self._index:
                fh.seek(self._index[0])
                index, _ = _struct(fh.read(self._index[1]), 0)
                self._pages = [(loc[3], loc[1], loc[2], False) for loc in index[1]]
                self._walked = (self._end, self.rows)
        while self._walked[1] <= i:                 # no offset index: read the pages up to the row's
            if self._walked[0] >= self._end:
                raise ValueError(f"{self.what}: its pages hold {self._walked[1]} rows, the footer says {self.rows}")
            self._walk(fh)
        k = bisect_right(self._pages, i, key=lambda page: page[0]) - 1
        if k < 0:
            raise ValueError(f"{self.what}: its page index starts at row {self._pages[0][0]}, not at row 0")
        return k

    def _header(self, fh: BinaryIO, offset: int) -> tuple[dict, int]:
        """The page header at `offset` and its length."""
        size = HEADER_GUESS
        while True:
            fh.seek(offset)
            data = fh.read(size)
            try:
                return _struct(data, 0)
            except (IndexError, struct.error):
                if len(data) < size or size >= HEADER_MOST:
                    raise ValueError(f"{self.what}: no page header at byte {offset}") from None
                size *= 8

    def _page(self, fh: BinaryIO, offset: int, size: int) -> tuple[dict, memoryview]:
        """The page at `offset`: its header and its body as stored."""
        fh.seek(offset)
        data = fh.read(size)
        header, length = _struct(data, 0)
        if header[3] < 0 or length + header[3] > len(data):
            raise ValueError(f"{self.what}: the page at byte {offset} is {length + header[3]} bytes long by its "
                             f"header and {len(data)} by the page index or the file's end")
        return header, memoryview(data)[length:length + header[3]]

    def _levels(self, header: dict, body: memoryview) -> tuple[np.ndarray, np.ndarray, memoryview, int, int]:
        """Of a data page: the repetition and the definition level of each entry, the bytes that hold its values,
        where in them the values start, and their encoding."""
        width = self._max_def.bit_length()
        if header[1] == DATA_V1:
            page = header[5]
            n, encoding = page[1], page[2]
            for field, what in ((3, "definition"), (4, "repetition")):
                if page.get(field, RLE) != RLE:
                    raise ValueError(f"{self.what}: {what} levels are {ENCODINGS.get(page[field], page[field])}-"
                                     "encoded, which this snippet does not read")
            data, p, levels = _inflate(self.what, body, self._codec, header[2]), 0, []
            for bits in (1, width):                 # each: a 4-byte length, then the levels
                (size,) = struct.unpack_from("<I", data, p)
                levels.append(_hybrid(data, p + 4, bits, n))
                p += 4 + size
            return levels[0], levels[1], data, p, encoding
        if header[1] == DATA_V2:
            page = header[8]
            n, encoding, definition, repetition = page[1], page[4], page.get(5, 0), page.get(6, 0)
            levels = [_hybrid(body, 0, 1, n), _hybrid(body, repetition, width, n)]
            data = body[repetition + definition:]
            if page.get(7, True):
                data = _inflate(self.what, data, self._codec, header[2] - repetition - definition)
            return levels[0], levels[1], data, 0, encoding
        raise ValueError(f"{self.what}: a page of type {header[1]} where a data page is expected")

    def _values(self, fh: BinaryIO, header: dict, body: memoryview) -> tuple[list[Element], list[list[Element]]]:
        """A data page's entries as lists: the elements in front of its first row (the end of a row that started
        in an earlier page), and the rows that start in it."""
        repetition, definition, data, p, encoding = self._levels(header, body)
        count = int((definition == self._max_def).sum())
        if encoding == PLAIN:
            stored = _plain(data, p, count)
        elif encoding in DICTIONARY:
            if self._dictionary is None:
                self._dictionary = self._read_dictionary(fh)
            stored = [self._dictionary[k] for k in _hybrid(data, p + 1, data[p], count)] if count else []
        else:
            raise ValueError(f"{self.what}: values are {ENCODINGS.get(encoding, encoding)}-encoded, which this "
                             "snippet does not read (it reads PLAIN and dictionary pages)")
        values = iter(stored)
        lead: list[Element] = []
        rows: list[list[Element]] = []
        current = lead
        for start, level in zip((repetition == 0).tolist(), definition.tolist()):
            if start:
                current = []
                rows.append(current)
            if level == self._max_def:
                current.append(next(values))
            elif level >= self._list_def:           # an element that is null; below: a null or an empty list
                current.append(None)
        return lead, rows

    def _read_dictionary(self, fh: BinaryIO) -> list[memoryview]:
        header, length = self._header(fh, self._start)
        if header[1] != DICTIONARY_PAGE or header[7].get(2, PLAIN) not in (PLAIN, 2):
            raise ValueError(f"{self.what}: a page refers to a dictionary, and the chunk does not start with a "
                             "PLAIN dictionary page")
        header, body = self._page(fh, self._start, length + header[3])
        return _plain(_inflate(self.what, body, self._codec, header[2]), 0, header[7][1])


def _png_header(data: memoryview, what: str) -> tuple[int, int, int, int]:
    """(height, width, colour type, bit depth) of the PNG file `data`, a mask this snippet reads."""
    head = bytes(data[:PNG_HEADER])
    if len(head) < PNG_HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{what} is not a PNG file: {len(data)} bytes starting {head[:8]!r}; this snippet reads "
                         "lists of PNG files")
    height, width = int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big")
    depth, colour = head[24], head[25]
    if colour not in DEPTHS or depth not in DEPTHS[colour] or not width or not height:
        raise ValueError(f"{what}: PNG colour type {colour}, bit depth {depth}, {width}x{height} is not a valid "
                         "PNG header")
    if colour not in (0, 2):
        raise ValueError(f"{what} is a {KINDS[colour]} PNG. This snippet reads masks stored as grey or RGB PNGs, "
                         "where a pixel belongs to the mask when a stored sample is not zero; what a palette "
                         "index or an alpha sample says about the mask it does not guess")
    return height, width, colour, depth


class _Planes:
    def __init__(self, column: str, chunks: list[_Chunk]):
        self._column, self._chunks = column, chunks
        self._firsts = [0]                      # the first row of each chunk, and the number of rows at the end
        for chunk in chunks:
            self._firsts.append(self._firsts[-1] + chunk.rows)
        self.axes = "zyx"
        self.shape = (self._firsts[-1],) + self._size()
        self.dtype = DTYPE
        self.voxel_size_nm = None       # a table of image files states no pixel size, and z counts rows
        self.access = "plane"           # a row is a list of PNGs: any region of it costs its page and decoding them
        self._decoded: tuple[int, np.ndarray] | None = None     # the last row's plane

    def _what(self, row: int, element: int) -> str:
        url = self._chunks[bisect_right(self._firsts, row) - 1].url
        return f"{url}: element {element} of row {row} of column {self._column!r}"

    def _row(self, row: int) -> list[Element]:
        k = bisect_right(self._firsts, row) - 1
        return self._chunks[k].row(row - self._firsts[k])

    def _size(self) -> tuple[int, int]:
        """(height, width) of the first mask of the table: the size of every plane."""
        for row in range(self._firsts[-1]):
            for k, data in enumerate(self._row(row)):
                if data is not None:
                    return _png_header(data, self._what(row, k))[:2]
        raise ValueError(f"{self._chunks[0].url}: no row of column {self._column!r} has a mask in its list (all "
                         f"{self._firsts[-1]} rows are empty or null), so the planes have no size")

    def _mask(self, data: memoryview, what: str) -> np.ndarray:
        """The pixels of one mask file, (Y, X) bool: where a stored sample is not zero."""
        height, width, colour, depth = _png_header(data, what)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{what} is a PNG of {width}x{height}; the planes are {self.shape[2]}x{self.shape[1]}, "
                             "the size of the table's first mask. This snippet reads masks of one size, the "
                             "grid of the row's image")
        a = np.asarray(imagecodecs.png_decode(bytes(data)))
        stored = (height, width) + ((3,) if colour == 2 else ())
        if a.shape != stored:
            raise ValueError(f"{what} decoded as {a.dtype} {a.shape}, its header says {stored}; a tRNS chunk "
                             "(transparency the decoder turns into an alpha sample) does that, and this snippet "
                             "does not read such a file")
        return a.any(axis=2) if a.ndim == 3 else a != 0

    def _plane(self, row: int) -> np.ndarray:
        """Row `row` as its plane of ids, (Y, X)."""
        if self._decoded is not None and self._decoded[0] == row:
            return self._decoded[1]
        elements = self._row(row)
        if len(elements) > np.iinfo(DTYPE).max:
            raise ValueError(f"{self._what(row, 0)}: the row's list has {len(elements)} elements, more than the "
                             f"{np.iinfo(DTYPE).max} ids of {DTYPE}")
        plane = np.zeros(self.shape[1:], DTYPE)
        for k, data in enumerate(elements):     # in list order: a later mask is written over an earlier one
            if data is not None:
                plane[self._mask(data, self._what(row, k))] = k + 1
        self._decoded = (row, plane)
        return plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows = range(self.shape[0])[region.get("z", slice(None))]
        rest = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        if isinstance(rows, int):
            return np.array(self._plane(rows)[rest])    # a copy: the caller may write to it
        if not rows:
            return np.empty((0,) + np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[rest].shape, self.dtype)
        return np.stack([self._plane(row)[rest] for row in rows])


def open_array(src: Source, io: IO) -> Array:
    column = src.params.get("column")
    urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError("the urls name no file")
    chunks, name = [], ""
    for url in urls:
        meta = _footer(io, url)
        leaf = _column(url, meta, column)
        name = leaf.name
        for group, row_group in enumerate(meta.get(4, [])):
            try:
                chunk = _Chunk(io, url, leaf, group, row_group[3], row_group[1][leaf.index])
            except (IndexError, KeyError, TypeError) as e:
                raise ValueError(f"{url}: row group {group} of the footer cannot be read ({type(e).__name__}: {e})") \
                    from None
            if chunk.rows:
                chunks.append(chunk)
    if not chunks:
        raise ValueError(f"{urls[0]}: column {name!r} has no rows")
    return _Planes(name, chunks)
