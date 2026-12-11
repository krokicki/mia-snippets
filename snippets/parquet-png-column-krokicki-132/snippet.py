"""One column of PNG images of an Apache Parquet table, its rows stacked along z.

A Parquet file is a table: here each row is one sample and a column holds that sample's image as the bytes of a
PNG file (a Hugging Face `Image` column is a struct of `bytes` and `path`). `params.column` names the column;
the array is `zyx` for grey PNGs and `zcyx` for colour ones, z being the row of the table (through the urls in
their order), so that two columns of one table, an image and its mask, pair row by row.

No Parquet library is on the allowlist, so the file is parsed here: the footer and the page headers are Thrift
compact structs, a page's values are length-prefixed byte strings (PLAIN) or indices into a dictionary page, with
definition levels in front that say which rows are null. `open_array` reads the footer of every file and the
first page of the column (for the first PNG's header: size, bit depth, colour type); `read` finds a row's page
through the column's offset index (or by walking the page headers when the file has none), reads that page and
decodes the row's PNG whole.
"""
import struct
from bisect import bisect_right
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("grey",)
MAGIC = b"PAR1"
TYPES = ("boolean", "int32", "int64", "int96", "float", "double", "binary", "fixed-length binary")
BYTE_ARRAY = 6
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
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # PNG colour type -> samples per pixel: grey, RGB, grey+alpha, RGBA
DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 4: (8, 16), 6: (8, 16)}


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

    def __init__(self, index: int, path: tuple[str, ...], element: dict, max_def: int, max_rep: int):
        self.index, self.path, self.max_def, self.max_rep = index, path, max_def, max_rep
        self.type = element.get(1)
        self.text = 6 in element or 10 in element   # a converted or logical type: a string, JSON, a decimal...
        # how params.column names it: a struct of `bytes` and `path` (an Image column) by the struct's name
        self.name = ".".join(path[:-1] if len(path) > 1 and path[-1] == "bytes" else path)

    @property
    def images(self) -> bool:
        return self.type == BYTE_ARRAY and not self.text and not self.max_rep

    def __str__(self) -> str:
        kind = TYPES[self.type] if isinstance(self.type, int) and 0 <= self.type < len(TYPES) else "?"
        if self.type == BYTE_ARRAY and self.text:
            kind = "string"
        return f"{'.'.join(self.path)} ({kind}{', a list' if self.max_rep else ''})"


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

    walk(0, (), 0, 0)
    return leaves


def _column(url: str, meta: dict, column: object) -> _Leaf:
    """The leaf params.column names, or an error that lists the table's columns."""
    leaves = _leaves(meta[2])
    if isinstance(column, str):
        want = tuple(column.split("."))
        for leaf in leaves:
            if leaf.images and (leaf.path == want or leaf.path == want + ("bytes",) or leaf.name == column):
                return leaf
    offers = [leaf.name for leaf in leaves if leaf.images]
    others = [str(leaf) for leaf in leaves if not leaf.images]
    raise ValueError(
        f"{url}: params.column must name the column that holds the images, got {column!r}. The table has "
        f"{meta.get(3)} rows and these columns of binary values (one could hold image files): "
        f"{', '.join(map(repr, offers)) or 'none'}; its other columns: {', '.join(others) or 'none'}")


class _Chunk:
    """One column chunk: the rows of one column in one row group of one file."""

    def __init__(self, io: IO, url: str, leaf: _Leaf, group: int, rows: int, chunk: dict):
        meta = chunk.get(3)
        self.what = f"{url}: column {'.'.join(leaf.path)!r}, row group {group}"
        if chunk.get(1) or not isinstance(meta, dict):
            raise ValueError(f"{self.what}: its pages are in another file or its metadata is encrypted")
        self._io, self.url, self.rows = io, url, rows
        self._codec, self._max_def = meta[4], leaf.max_def
        data, dictionary = meta[9], meta.get(11) or 0
        self._start = dictionary if 0 < dictionary < data else data     # the chunk's first page
        self._end = self._start + meta[7]
        self._index = (chunk[4], chunk[5]) if chunk.get(4) and chunk.get(5) else None    # the OffsetIndex
        self._pages: list[tuple[int, int, int]] | None = None   # data pages: (first row, offset, size with header)
        self._walked = (self._start, 0)         # without an index: the next page header to read, the rows before it
        self._dictionary: list[memoryview] | None = None
        self._kept: tuple[int, list[memoryview | None]] = (0, [])       # the last page read: first row, its rows

    def row(self, i: int) -> memoryview:
        """The value of row i of the chunk."""
        first, values = self._kept
        if not first <= i < first + len(values):
            try:
                first, values = _reading(self._io, self.url, lambda fh: self._read(fh, i))
            except (IndexError, KeyError, TypeError, struct.error) as e:
                raise ValueError(f"{self.what}: the page of row {i} cannot be parsed ({type(e).__name__}: {e})") \
                    from None
            if not i < first + len(values):
                raise ValueError(f"{self.what}: the page at row {first} holds {len(values)} rows, the page index "
                                 f"says row {i} is among them")
            self._kept = (first, values)
        value = values[i - first]
        if value is None:
            raise ValueError(f"{self.what}: row {i} is null; this snippet reads a column with an image in every row")
        return value

    def _read(self, fh: BinaryIO, i: int) -> tuple[int, list[memoryview | None]]:
        """The data page that holds row i: its first row and its rows."""
        first, offset, size = self._locate(fh, i)
        return first, self._values(fh, *self._page(fh, offset, size))

    def _locate(self, fh: BinaryIO, i: int) -> tuple[int, int, int]:
        """The data page that holds row i: (its first row, its offset, its size)."""
        if self._pages is None:
            self._pages = []
            if self._index:
                fh.seek(self._index[0])
                index, _ = _struct(fh.read(self._index[1]), 0)
                self._pages = [(loc[3], loc[1], loc[2]) for loc in index[1]]
                self._walked = (self._end, self.rows)
        offset, rows = self._walked
        while rows <= i:                        # no offset index: read page headers up to the row's page
            if offset >= self._end:
                raise ValueError(f"{self.what}: its pages hold {rows} rows, the footer says {self.rows}")
            header, length = self._header(fh, offset)
            n = {DATA_V1: lambda: header[5][1], DATA_V2: lambda: header[8][3]}.get(header[1], lambda: 0)()
            if header[3] < 0 or n < 0:
                raise ValueError(f"{self.what}: the page header at byte {offset} has a negative size")
            if n:
                self._pages.append((rows, offset, length + header[3]))
            offset, rows = offset + length + header[3], rows + n
            self._walked = (offset, rows)
        return self._pages[bisect_right(self._pages, i, key=lambda page: page[0]) - 1]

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

    def _values(self, fh: BinaryIO, header: dict, body: memoryview) -> list[memoryview | None]:
        """The rows of a data page: each value as stored, None for a null."""
        width = self._max_def.bit_length()
        if header[1] == DATA_V1:
            n, encoding = header[5][1], header[5][2]
            data, p, levels = _inflate(self.what, body, self._codec, header[2]), 0, None
            if self._max_def:
                if header[5].get(3, RLE) != RLE:
                    raise ValueError(f"{self.what}: definition levels are {ENCODINGS.get(header[5][3])}-encoded, "
                                     "which this snippet does not read")
                (size,) = struct.unpack_from("<I", data, 0)
                levels, p = _hybrid(data, 4, width, n), 4 + size
        elif header[1] == DATA_V2:
            n, encoding, size = header[8][1], header[8][4], header[8].get(5, 0) + header[8].get(6, 0)
            levels = _hybrid(body, header[8].get(6, 0), width, n) if self._max_def else None
            data, p = body[size:], 0
            if header[8].get(7, True):
                data = _inflate(self.what, data, self._codec, header[2] - size)
        else:
            raise ValueError(f"{self.what}: a page of type {header[1]} where a data page is expected")
        present = np.ones(n, bool) if levels is None else levels == self._max_def
        count = int(present.sum())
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
        return [next(values) if here else None for here in present]

    def _read_dictionary(self, fh: BinaryIO) -> list[memoryview]:
        header, length = self._header(fh, self._start)
        if header[1] != DICTIONARY_PAGE or header[7].get(2, PLAIN) not in (PLAIN, 2):
            raise ValueError(f"{self.what}: a page refers to a dictionary, and the chunk does not start with a "
                             "PLAIN dictionary page")
        header, body = self._page(fh, self._start, length + header[3])
        return _plain(_inflate(self.what, body, self._codec, header[2]), 0, header[7][1])


def _png_header(data: memoryview, what: str) -> tuple[int, int, int, int]:
    """(height, width, colour type, bit depth) of the PNG file `data`."""
    head = bytes(data[:PNG_HEADER])
    if len(head) < PNG_HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{what} is not a PNG file: {len(data)} bytes starting {head[:8]!r}; this snippet reads "
                         "columns of PNG files")
    height, width = int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big")
    depth, colour = head[24], head[25]
    if colour == 3:
        raise ValueError(f"{what} is a palette PNG; the decoder would replace the stored indices by palette "
                         "colours, so this snippet does not read it")
    if colour not in SAMPLES or depth not in DEPTHS[colour] or not width or not height:
        raise ValueError(f"{what}: PNG colour type {colour}, bit depth {depth}, {width}x{height} is not a valid "
                         "PNG header")
    return height, width, colour, depth


class _Stack:
    def __init__(self, column: str, chunks: list[_Chunk], samples: str | None):
        self._column, self._chunks, self._samples = column, chunks, samples
        self._firsts = [0]                      # the first row of each chunk, and the number of rows at the end
        for chunk in chunks:
            self._firsts.append(self._firsts[-1] + chunk.rows)
        self._header = height, width, colour, depth = _png_header(self._row(0), self._what(0))
        n = SAMPLES[colour]
        plane = n == 1 or samples == "grey"
        self.axes = "zyx" if plane else "zcyx"
        self.shape = (self._firsts[-1],) + ((height, width) if plane else (n, height, width))
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self.voxel_size_nm = None       # a table of image files states no pixel size, and z counts rows
        self.access = "plane"           # a row is one PNG: any region of it costs its page and decoding it whole
        self._decoded: tuple[int, np.ndarray] | None = None     # the last row decoded

    def _what(self, row: int) -> str:
        return f"{self._chunks[bisect_right(self._firsts, row) - 1].url}: row {row} of column {self._column!r}"

    def _row(self, row: int) -> memoryview:
        k = bisect_right(self._firsts, row) - 1
        return self._chunks[k].row(row - self._firsts[k])

    def _image(self, row: int) -> np.ndarray:
        """Row `row` decoded as the array presents a plane, (Y, X) or (C, Y, X)."""
        if self._decoded is not None and self._decoded[0] == row:
            return self._decoded[1]
        data, what = self._row(row), self._what(row)
        header = height, width, colour, depth = _png_header(data, what)
        if header != self._header:
            raise ValueError(f"{what} is a PNG of {width}x{height}, colour type {colour}, bit depth {depth}; row 0 "
                             f"is {self._header[1]}x{self._header[0]}, colour type {self._header[2]}, bit depth "
                             f"{self._header[3]}. This snippet stacks rows of one size and kind")
        a = np.asarray(imagecodecs.png_decode(bytes(data)))
        stored = (height, width) + ((SAMPLES[colour],) if SAMPLES[colour] > 1 else ())
        if a.shape != stored or a.dtype != self.dtype:
            raise ValueError(f"{what} decoded as {a.dtype} {a.shape}, its header says {self.dtype} {stored}; a tRNS "
                             "chunk (transparency the decoder turns into an alpha sample) does that, and this "
                             "snippet does not read such a file")
        top = (1 << depth) - 1
        if depth < 8 and int(a.max()) > top:
            # libpng stretches 1/2/4-bit grey to 0..255 (stored * 255 / top); undo it, exactly or not at all
            if np.any(a % (255 // top)):
                raise ValueError(f"{what}: decoded values are not multiples of {255 // top}, so the stored "
                                 f"0..{top} values cannot be recovered")
            a = a // (255 // top)
        if a.ndim == 3:
            if self._samples == "grey":
                if not np.array_equal(a, np.broadcast_to(a[:, :, :1], a.shape)):
                    raise ValueError(f"{what}: samples differ, so this is not a grey image or mask stored as "
                                     "colour; drop params.samples to read the samples as a c axis")
                a = np.ascontiguousarray(a[:, :, 0])
            else:
                a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
        self._decoded = (row, a)
        return a

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows = range(self.shape[0])[region.get("z", slice(None))]
        rest = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        if isinstance(rows, int):
            return np.array(self._image(rows)[rest])    # a copy: the caller may write to it
        if not rows:
            return np.empty((0,) + np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[rest].shape, self.dtype)
        return np.stack([self._image(row)[rest] for row in rows])


def open_array(src: Source, io: IO) -> Array:
    samples = src.params.get("samples")
    if samples is not None and samples not in MODES:
        raise ValueError(f"params.samples must be one of {MODES}, got {samples!r}")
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
    return _Stack(name, chunks, samples)
