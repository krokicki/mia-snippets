"""One Hyperion imaging mass cytometry TXT file, a pixel table, as a channel image `cyx` of float32.

The file is tab-separated text: one header line, then one row per pixel, X fastest, then Y. The first six columns
are Start_push, End_push, Pushes_duration, X, Y, Z; every column after them is a channel, named
`marker(isotope)` in the header, e.g. `CD45(Sm149Di)`, and holds that pixel's ion count with three decimals.
The image has max(Y) + 1 rows and max(X) + 1 columns, and the file states no pixel size.

Opening reads the header line and the last row by range (two blocks): the last row's X and Y give the width and
the height. Where Z counts the pixels, the last row's Z has to agree with them, so an image whose last row is
not whole (an acquisition that was stopped) is refused there. A read fetches the file whole (rows of text have no fixed length, so no row can be asked for by
range), finds once where each image row starts, and parses only the image rows the region covers. Every row
parsed is checked to be the pixel expected there (its X and Y columns), and the number of rows to be height x
width, so a file that is cut short, has a gap or is ordered otherwise raises and is never read as a shifted
image.

`channels` keeps the named channel columns in the order given, `exclude` drops the named ones and keeps the
file's order; without either the array has every channel column. A name the file does not have raises an error
that lists the file's channel columns."""
import io as _bytes

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imc-txt-pixel-table-i929"
LEAD = ("Start_push", "End_push", "Pushes_duration", "X", "Y", "Z")   # the columns before the channels
X_COL, Y_COL, Z_COL = LEAD.index("X"), LEAD.index("Y"), LEAD.index("Z")
ENDS = 1 << 16          # bytes read at each end of the file when it is opened: the header line, the last row
SCAN = 1 << 24          # bytes of the staged file searched for line ends at a time
PARSE = 1 << 26         # about this much text is parsed at a time, in whole image rows
MAX_EDGE = 1 << 24      # X and Y are compared as float32, which is exact for whole numbers below this
ORDER = "this snippet reads a table with one row per pixel, X fastest, then Y, with no pixel missing"

_kept: dict[tuple, tuple[int, int, np.ndarray]] = {}   # the rows parsed last: {(url, columns): (first, end, block)}


class _Table:
    axes = "cyx"
    access = "file"                         # any region costs the whole file's bytes
    voxel_size_nm = None                    # the file states no pixel size
    dtype = np.dtype(np.float32)

    def __init__(self, url: str, io: IO, fields: int, columns: tuple[int, ...], height: int, width: int):
        self._url, self._io, self._fields, self._columns = url, io, fields, columns
        self._height, self._width = height, width
        self.shape = (len(columns), height, width)
        self._path = None                   # the staged file, fetched by the first read
        self._starts: np.ndarray | None = None   # byte offset of each image row's first pixel, and of their end

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"{self._url}: region names the axes {unknown}; the array has {self.axes!r}")
        c, y, x = (region.get(a, slice(None)) for a in self.axes)
        rows = np.arange(self._height)[y]           # the image rows asked for, in the order asked; an int, one row
        if rows.size == 0:
            return np.empty((len(self._columns), 0, self._width), self.dtype)[c][..., x]
        first = int(rows.min())
        block = self._rows(first, int(rows.max()) + 1)
        return np.array(block[c][..., rows - first, :][..., x])     # a copy: the block is kept for the next read

    def _rows(self, first: int, end: int) -> np.ndarray:
        """Image rows [first, end) of every channel of the array, (c, end - first, width). The rows parsed last
        are kept, one block for all arrays, so the reads of one box, a channel each, parse its rows once."""
        key = (self._url, self._columns)
        if key in _kept:
            at, stop, block = _kept[key]
            if at <= first and end <= stop:
                return block[:, first - at:end - at]
        _kept.clear()                               # before the new block is made: never two in memory
        block = self._parse(first, end)
        _kept[key] = (first, end, block)
        return block

    def _parse(self, first: int, end: int) -> np.ndarray:
        starts, width = self._index(), self._width
        out = np.empty((len(self._columns), end - first, width), self.dtype)
        with open(self._path, "rb") as fh:
            a = first
            while a < end:
                # whole image rows a to b, about PARSE bytes of text and one row at least
                b = int(np.searchsorted(starts, starts[a] + PARSE, side="right")) - 1
                b = min(max(b, a + 1), end)
                fh.seek(int(starts[a]))
                text = fh.read(int(starts[b] - starts[a]))
                where = f"{self._url}: image rows {a} to {b - 1}"
                try:        # every column, so that a row with more or fewer numbers than the header names raises
                    table = np.loadtxt(_bytes.BytesIO(text), delimiter="\t", dtype=self.dtype, comments=None,
                                       ndmin=2)
                except ValueError as e:
                    raise ValueError(f"{where}: {e} (each row is to hold {self._fields} tab-separated numbers, "
                                     "one for each column the header names)") from None
                if table.shape != ((b - a) * width, self._fields):
                    raise ValueError(f"{where}: {table.shape[0]} rows of {table.shape[1]} numbers where "
                                     f"{b - a} x {width} pixels of {self._fields} are expected")
                table = table.reshape(b - a, width, self._fields)
                want_x = np.arange(width, dtype=self.dtype)
                want_y = np.arange(a, b, dtype=self.dtype)[:, None]
                wrong = np.argwhere((table[..., X_COL] != want_x) | (table[..., Y_COL] != want_y))
                if len(wrong):
                    r, k = (int(v) for v in wrong[0])
                    raise ValueError(f"{where}: the row of text for pixel X={k} Y={a + r} holds X="
                                     f"{table[r, k, X_COL]:g} Y={table[r, k, Y_COL]:g}; {ORDER}")
                out[:, a - first:b - first] = table[..., list(self._columns)].transpose(2, 0, 1)
                a = b
        return out

    def _index(self) -> np.ndarray:
        """Byte offsets in the staged file of each image row's first pixel row, and of the end of the last: the
        line ends counted once, `width` rows of text to an image row. Raises unless the file has height x width
        rows after its header."""
        if self._starts is not None:
            return self._starts
        self._path = self._io.fetch(self._url)
        height, width = self._height, self._width
        starts = np.full(height + 1, -1, np.int64)
        pixels = height * width
        seen, size, last = 0, 0, -1                 # line ends so far, bytes so far, where the last line end is
        with open(self._path, "rb") as fh:
            while chunk := fh.read(SCAN):
                ends = np.flatnonzero(np.frombuffer(chunk, np.uint8) == 10) + size
                # the line end numbered y * width (from 0: the header's) comes before image row y's first pixel
                wanted = np.arange(-(-seen // width) * width, seen + len(ends), width)
                wanted = wanted[wanted <= pixels]
                starts[wanted // width] = ends[wanted - seen] + 1
                seen, size = seen + len(ends), size + len(chunk)
                last = int(ends[-1]) if len(ends) else last
            fh.seek(last + 1)
            open_row = bool(fh.read(ENDS).strip())  # a last row of text that has no line end
            if seen == pixels and open_row:
                starts[height] = size
            fh.seek(max(int(starts[height]), 0))
            # after the last pixel's row only blank lines may follow
            extra = starts[height] < 0 or size - starts[height] > ENDS or bool(fh.read(ENDS).strip())
        if extra:
            raise ValueError(f"{self._url}: {seen - 1 + open_row} rows of text follow the header, but the last "
                             f"row's X and Y say {height} x {width} = {pixels} pixels; {ORDER}")
        self._starts = starts
        return starts


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _ends(url: str, io: IO) -> tuple[bytes, bytes, int]:
    """(the first ENDS bytes, the last ENDS bytes, the size) of the file, by range where the file allows it."""
    try:
        fh = io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the whole file is staged
        fh = open(io.fetch(url), "rb")
    with fh:
        size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(min(ENDS, size))
        fh.seek(max(0, size - ENDS))
        return head, fh.read(), size


def _listed(names: list[str]) -> str:
    return f"the file has {len(names)} channel columns: " + ", ".join(f"{n!r}" for n in names)


def _chosen(names: list[str], params: dict, url: str) -> tuple[int, ...]:
    """The channel columns the params choose, as indices into `names`, in the array's channel order."""
    keep, drop = params.get("channels"), params.get("exclude")
    if keep is not None and drop is not None:
        raise ValueError(f"{url}: params.channels and params.exclude are both set; give one. {_listed(names)}")
    for what, value in (("channels", keep), ("exclude", drop)):
        if value is None:
            continue
        if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
            raise ValueError(f"{url}: params.{what} {value!r} is not a list of channel column names, each a "
                             f"string written as the header has it; {_listed(names)}")
        absent = [v for v in value if names.count(v) != 1]
        if absent:
            twice = [v for v in absent if names.count(v) > 1]
            raise ValueError(f"{url}: params.{what} names {absent}, which the file does not have"
                             + (f" exactly once ({twice} more than once)" if twice else "") + f"; {_listed(names)}")
        if len(set(value)) != len(value):
            raise ValueError(f"{url}: params.{what} {value} names a channel twice")
    if keep is not None:
        return tuple(names.index(v) for v in keep)
    chosen = tuple(i for i, n in enumerate(names) if drop is None or n not in drop)
    if not chosen:
        raise ValueError(f"{url}: params.exclude leaves no channel; {_listed(names)}")
    return chosen


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one TXT file per array, got {len(src.urls)} urls")
    url = src.urls[0]
    head, tail, size = _ends(url, io)
    line, found, _ = head.partition(b"\n")
    columns = [c.strip() for c in _text(line).split("\t")]
    if not found and size > len(head) or tuple(columns[:len(LEAD)]) != LEAD or len(columns) == len(LEAD):
        raise ValueError(f"{url}: not a Hyperion TXT pixel table: its first line is to name the columns "
                         f"{', '.join(LEAD)} and then one or more channels, tab-separated; the file starts with "
                         f"{head[:120]!r}")
    names = columns[len(LEAD):]
    chosen = _chosen(names, src.params, url)
    # the last row of text: the pixel with the largest X and Y, since X runs fastest, then Y
    body = tail if size > len(tail) else tail[len(line) + 1:]
    rows = [r for r in body.split(b"\n") if r.strip()]
    if size > len(tail) and len(rows) < 2:      # the tail's first row is cut, so a whole row needs a second
        raise ValueError(f"{url}: no whole row of text in the last {len(tail)} bytes; rows of this table are "
                         f"expected to hold {len(columns)} numbers")
    if not rows:
        raise ValueError(f"{url}: the table has a header and no pixel rows")
    last = _text(rows[-1]).strip().split("\t")
    try:
        if len(last) != len(columns):
            raise ValueError
        [float(v) for v in last]
        width, height = int(last[X_COL]) + 1, int(last[Y_COL]) + 1
    except ValueError:
        raise ValueError(f"{url}: the last row of text is not a whole pixel row of {len(columns)} numbers with "
                         f"whole X and Y (the file may be cut short): {_text(rows[-1])[:200]!r}") from None
    if not (0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE):
        raise ValueError(f"{url}: the last row says X={last[X_COL]} Y={last[Y_COL]}, which is not an image size "
                         "this snippet reads")
    # the first two rows, where the ends read hold them whole: pixel (0, 0), and whether Z counts the pixels
    first = [r.strip().split(b"\t") for r in head[len(line) + 1:].split(b"\n")[:3]]
    first = [r for r in first[:-1 if size > len(head) else None] if len(r) == len(columns)][:2]
    if first and (first[0][X_COL], first[0][Y_COL]) != (b"0", b"0"):
        raise ValueError(f"{url}: the first row is X={_text(first[0][X_COL])} Y={_text(first[0][Y_COL])}, not "
                         f"X=0 Y=0; {ORDER}")
    counted = len(first) == 2 and [r[Z_COL] for r in first] == [b"0", b"1"]
    if counted and last[Z_COL] != str(width * height - 1):
        raise ValueError(f"{url}: the last row is X={last[X_COL]} Y={last[Y_COL]} Z={last[Z_COL]}, where Z "
                         f"counts the pixels from 0: the table holds {last[Z_COL]} + 1 pixels, which is not "
                         f"{height} rows of {width}. Its last image row is not whole, so the last row does not "
                         "give the width (an acquisition that was stopped, or a file cut short); this snippet "
                         "reads a table that holds every pixel of its image, and does not fill in or drop rows")
    return _Table(url, io, len(columns), tuple(len(LEAD) + i for i in chosen), height, width)
