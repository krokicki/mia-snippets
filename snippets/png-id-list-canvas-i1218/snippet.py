"""PNG pictures of differing height and width that a host holds one file each and that only text lists name
(a host without a directory index, e.g. raw.githubusercontent.com), one picture per z plane on a canvas the
binding gives.

Each url is a list: a text file with one name per line (`f78844f8ce`), or with `params.column` a comma-separated
table whose first line names its columns (cells may be quoted and hold commas and line breaks), of which that
column's cell is the name (`f78844f8ce.png`). The file of a name is `<params.base><name><params.suffix>`. The
lists are taken in binding order and their names in the order written, a name written again being the plane it
already is, so arrays bound to the same lists (the pictures with one base, their masks with another) hold the
same names plane for plane.

A file is a grey or an RGB PNG of 8 or 16 bits a sample, without alpha or palette: grey is `zyx`, RGB is `zcyx`
(c = R, G, B), or `zyx` with `samples: grey` when the three samples are copies of one grey value (a file whose
samples differ raises). Values are as stored. An array has one shape and the pictures differ in size, so every
plane is `params.canvas` (height, width): the picture unchanged in the centre of its plane, 0 around it. Nothing
is cropped or resampled: a picture larger than the canvas raises when its plane is read.

Every file is a request of its own that `io` hands on whole. With `canvas`, `open_array` fetches the lists and
the first file (for its header); `read` fetches and decodes the file of each plane it is asked for. Without
`canvas`, the headers of at most MEASURED files are read and the error states their sizes and the smallest
canvas that holds them.
"""
import csv
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8 bytes) and its IHDR chunk (25)
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}    # IHDR colour types
READS = "grey and RGB PNGs of 8 or 16 bits a sample (colour types 0 and 2: no alpha, no palette)"
MODES = ("grey",)       # what params.samples may be
MEASURED = 1000         # files whose headers one open reads at most when params.canvas is missing
PARALLEL = 8            # files asked for at once then (io bounds the requests in flight itself)
NAMED = 5               # names, files or cells an error gives before its list is cut
CELL = 40               # characters of a cell an error shows
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
TAKES = ("this snippet takes one or more urls, each a text list of file names: one name per line, or with "
         "params.column the cells of that column of a comma-separated table whose first line names its columns. "
         "The file of a name is params.base + name + params.suffix")


class _Header(NamedTuple):
    """What a PNG's IHDR chunk states."""
    height: int
    width: int
    bits: int
    colour: int

    @property
    def what(self) -> str:
        return f"{self.bits}-bit {COLOURS.get(self.colour, f'colour type {self.colour}')}"

    @property
    def read(self) -> bool:
        return self.colour in (0, 2) and self.bits in (8, 16)


def _cut(items: list[str], shown: int = NAMED) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _short(cell: str) -> str:
    return repr(cell if len(cell) <= CELL else cell[:CELL] + "...")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _status(e: BaseException) -> int | None:
    """The HTTP status an error carries, or None. Told without the client's classes: a snippet may not import it."""
    status = getattr(getattr(e, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


# -- the lists

def _text(io: IO, url: str) -> str:
    """The list at `url` as text."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url} is a folder, a glob or an archive member; {TAKES}. No directory index is read")
    data = io.fetch(url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        text = data.decode("utf-8-sig")
    except ValueError as e:
        raise ValueError(f"{url} is not a text list ({e}; it starts {data[:16]!r}); {TAKES}") from None
    if text.lstrip()[:1] in ("{", "[", "<"):
        raise ValueError(f"{url} is JSON, XML or HTML (it starts {text.lstrip()[:24]!r}), not a list of names; "
                         f"{TAKES}")
    return text


def _rows(text: str) -> list[list[str]]:
    """The rows of a comma-separated table, cells quoted or not, without its empty lines. The csv module's limit
    on a cell's length (131,072 characters) is lifted while it reads: a table of annotations has longer cells."""
    limit = csv.field_size_limit((1 << 31) - 1)
    try:
        return [row for row in csv.reader(StringIO(text, newline="")) if row]
    finally:
        csv.field_size_limit(limit)


def _columns(rows: list[list[str]]) -> str:
    """What a table offers params.column: its columns, each with its number of distinct cells and its first."""
    said = []
    for i, name in enumerate(rows[0]):
        cells = [row[i] for row in rows[1:] if i < len(row)]
        said.append(f"{name.strip()!r} ({len(set(cells))} distinct cells in {len(cells)} rows, the first "
                    f"{_short(cells[0]) if cells else 'none'})")
    return "; ".join(said)


def _listed(io: IO, url: str, column: str | None) -> list[str]:
    """The names the list at `url` writes, in its order."""
    text = _text(io, url)
    if column is None:
        names = [line.strip() for line in text.splitlines() if line.strip()]
        if names and "," in names[0]:
            rows = _rows(text)
            raise ValueError(f"params.column is needed for {url}: its first line holds commas, so it is a "
                             f"comma-separated table and not one name per line. The name of the column whose "
                             f"cells are the file names, of its columns: {_columns(rows)}")
    else:
        rows = _rows(text)
        header = [cell.strip() for cell in rows[0]] if rows else []
        if column not in header:
            raise ValueError(f"params.column {column!r} is no column of {url}"
                             + (f", whose first line names the columns: {_columns(rows)}. A list of one name "
                                "per line (no first line of column names) is bound without params.column"
                                if rows else ", which is empty"))
        if header.count(column) > 1:
            raise ValueError(f"params.column {column!r} names {header.count(column)} columns of {url}: "
                             f"{_columns(rows)}")
        i, names = header.index(column), []
        for n, row in enumerate(rows[1:], 2):
            if len(row) != len(header) or not row[i].strip():
                raise ValueError(f"{url}: row {n} of the table has {len(row)} cells and "
                                 + (f"an empty cell in column {column!r}" if len(row) == len(header) else
                                    f"its first line names {len(header)} columns")
                                 + f" (the row starts {_short(','.join(row))}); every row must name a file")
            names.append(row[i].strip())
    if not names:
        raise ValueError(f"{url} names no file ({len(text)} characters, {len(text.splitlines())} lines); {TAKES}")
    for name in names:
        if (any(part in ("", ".", "..") for part in name.split("/")) or "::" in name or "\\" in name
                or ":" in name.split("/")[0] or "\t" in name):
            raise ValueError(f"{url}: {_short(name)} is not the name of a file below a folder (a relative path "
                             "without '..', a scheme or a tab; a tab-separated table is not read)"
                             + ("" if column else "; if the list is a table, give its column of names as "
                                                  "params.column") + f"; {TAKES}")
    return names


def _names(io: IO, urls: tuple[str, ...], column: str | None) -> tuple[list[str], str]:
    """(the names of the lists, in binding order and each list's own, a name written again left out; what the
    lists hold in words)."""
    written = [name for url in urls for name in _listed(io, url, column)]
    names = list(dict.fromkeys(written))
    said = f"the {len(urls)} list(s) name {len(names)} files"
    if len(written) > len(names):
        said += f" ({len(written)} names, of which {len(written) - len(names)} are written before)"
    return names, f"{said}, the first {_cut([repr(n) for n in names], 3)}"


def _quote(name: str) -> str:
    """A name as it stands in a url: every byte outside the unreserved set and `/` percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED or b == 0x2F else f"%{b:02X}" for b in name.encode())


# -- the files

def _header(data: bytes, url: str) -> _Header:
    """What the file states about itself in its IHDR chunk, the first 33 bytes of a PNG; nothing is decoded."""
    if data[:8] != PNG:
        raise ValueError(f"{url} is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)"))
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG signature and no IHDR chunk after it ({len(data)} bytes)")
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if h == 0 or w == 0:
        raise ValueError(f"{url}: a PNG whose header states {h}x{w} (height x width), no picture")
    return _Header(h, w, data[24], data[25])


class _Files:
    """The files of the names: where each is, and how it is asked for."""

    def __init__(self, io: IO, names: list[str], base: str, suffix: str, column: str | None) -> None:
        self._io, self.names, self._base, self._suffix, self._column = io, names, base, suffix, column
        self.urls = [base + _quote(name) + suffix for name in names]

    def data(self, k: int) -> bytes:
        """File k whole. A 404 is said as what it is here: a name of the list that has no file below the base."""
        url = self.urls[k]
        try:
            return self._io.fetch(url).read_bytes()
        except Exception as e:
            if _status(e) not in (404, 410):
                raise
            hint = ("the suffix is added to every name, and names written with their ending take none"
                    if self._suffix else "names written without an ending take one, e.g. suffix: '.png'")
            if k == 0 and self._column is None:
                hint += ("; if the first line of the list names its columns and is no file, give the column as "
                         "params.column")
            raise FileNotFoundError(
                f"{url}: {_status(e)} from the host. The list names {self.names[k]!r} (plane {k}) and the host "
                f"has no file at params.base + name + params.suffix = {self._base!r} + {self.names[k]!r} + "
                f"{self._suffix!r}. Check the folder of params.base, and params.suffix: {hint}") from e

    def header(self, k: int) -> _Header:
        return _header(self.data(k)[:HEAD], self.urls[k])


def _spread(n: int, k: int) -> list[int]:
    """k of the indexes 0..n-1, evenly spaced from the first to the last; all of them when n <= k."""
    return list(range(n)) if n <= k else sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


def _sizes(files: _Files) -> str:
    """What the files offer a canvas: the heights and widths that the headers of the files state (each file is
    fetched for it, several at once; at most MEASURED, evenly spaced), and the smallest canvas that holds them."""
    chosen = _spread(len(files.urls), MEASURED)
    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(files.header, chosen))
    hs, ws = [h.height for h in heads], [h.width for h in heads]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    kinds = Counter(h.what for h in heads)
    others = [f"{files.urls[k]} ({h.what})" for k, h in zip(chosen, heads) if not h.read]
    every = len(chosen) == len(files.urls)
    said = (f"the headers of {'the' if every else f'{len(chosen)} evenly spaced of the'} {len(files.urls)} "
            f"file(s) state {', '.join(f'{k} x{n}' for k, n in sorted(kinds.items()))}, {min(hs)} to {hs[kh]} "
            f"pixels high and {min(ws)} to {ws[kw]} wide, in {len(set(zip(hs, ws)))} different sizes (height x "
            f"width); the tallest is {files.urls[chosen[kh]]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{files.urls[chosen[kw]]} ({hs[kw]}x{ws[kw]})")
    if others:
        said += f"; {len(others)} of them are not what this snippet reads ({READS}): {_cut(others)}"
    if len(kinds) > 1:
        said += "; the files of one array must be of one kind, the first file's"
    if every:
        return f"{said}; the smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]"
    return (f"{said}. At most {MEASURED} headers are read at one open; a file that was not read may be larger, and "
            "raises when its plane is read, with its size and the canvas that holds it. The smallest canvas that "
            f"holds the files read is canvas: [{hs[kh]}, {ws[kw]}]")


class _Stack:
    """One picture per z plane, in the centre of a canvas of zeros. The file of a plane is fetched when the plane
    is read; the last plane is kept, so the channels and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: a PNG's rows are one deflate stream, so any region costs it all
    voxel_size_nm = None        # a PNG states no pixel size: its pHYs chunk, where it has one, is a print density

    def __init__(self, files: _Files, canvas: tuple[int, int], grey: bool) -> None:
        self._files, self._canvas, self._grey = files, canvas, grey
        self._first = first = files.header(0)
        self._fits(0, first)
        self._c = first.colour == 2 and not grey         # R, G, B as c
        self.axes = "zcyx" if self._c else "zyx"
        self.dtype = np.dtype(np.uint8 if first.bits == 8 else np.uint16)
        self.shape: tuple[int, ...] = (len(files.urls), *((3,) if self._c else ()), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[inner].copy()       # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(self.shape[0])[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0, *np.zeros(self.shape[1:], bool)[inner].shape), self.dtype)   # an empty z range, as numpy

    def _fits(self, k: int, head: _Header) -> None:
        """File k must be a picture this snippet reads, of the first file's kind and no larger than the canvas."""
        url, (H, W) = self._files.urls[k], self._canvas
        if not head.read:
            raise ValueError(f"{url}, plane {k}, is a {head.what} PNG of {head.height}x{head.width} (height x "
                             f"width); this snippet reads {READS}")
        if (head.bits, head.colour) != (self._first.bits, self._first.colour):
            raise ValueError(f"{url}, plane {k}, is a {head.what} PNG, and the first file of the array "
                             f"({self._files.urls[0]}) a {self._first.what} one; the files of one array must be "
                             "of one kind, so that the array has one dtype and one set of axes")
        if head.height > H or head.width > W:
            raise ValueError(f"{url}, plane {k}, is {head.height}x{head.width} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. The smallest canvas that holds it and "
                             f"the present one is canvas: [{max(H, head.height)}, {max(W, head.width)}]")

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            url, (H, W) = self._files.urls[k], self._canvas
            data = self._files.data(k)
            head = _header(data, url)
            self._fits(k, head)
            h, w = head.height, head.width
            try:
                tile = np.asarray(imagecodecs.png_decode(data))
            except MemoryError:
                raise
            except Exception as e:
                raise ValueError(f"{url}, plane {k}: a {head.what} PNG of {h}x{w} by its header ({len(data)} "
                                 f"bytes) that does not decode: {type(e).__name__}: {e}") from e
            want = (h, w, 3) if head.colour == 2 else (h, w)
            if tile.shape != want or tile.dtype != self.dtype:      # a tRNS chunk gives the decoded picture alpha
                raise ValueError(f"{url}, plane {k}: a {head.what} PNG of {h}x{w} by its header, decoded as "
                                 f"{tile.dtype} {tile.shape}, not {self.dtype} {want}; this snippet reads PNGs "
                                 "without transparency only")
            if head.colour == 2 and self._grey:
                differ = (tile[..., 0] != tile[..., 1]) | (tile[..., 0] != tile[..., 2])
                if differ.any():
                    raise ValueError(f"{url}, plane {k}: the R, G and B samples differ in {int(differ.sum())} of "
                                     f"its {h * w} pixels, so it is not a grey picture stored as RGB; drop "
                                     "params.samples to read the samples as a c axis (zcyx)")
                tile = tile[..., 0]
            elif head.colour == 2:
                tile = np.moveaxis(tile, 2, 0)
            plane = np.zeros(self.shape[1:], self.dtype)
            top, left = (H - h) // 2, (W - w) // 2
            plane[..., top:top + h, left:left + w] = tile
            self._last = (k, plane)
        return self._last[1]


def open_array(src: Source, io: IO) -> Array:
    base, suffix, column, count, canvas, samples = (
        src.params.get(k) for k in ("base", "suffix", "column", "count", "canvas", "samples"))
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the heights and widths of the files")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be the number of files (z planes), a positive whole number, got "
                         f"{count!r}")
    if samples is not None and samples not in MODES:
        raise ValueError(f"params.samples must be one of {MODES} or left out, got {samples!r}")
    if column is not None and not (isinstance(column, str) and column.strip() == column and column):
        raise ValueError(f"params.column must be the name of a column of the lists, got {column!r}")
    if suffix is None:
        suffix = ""
    if not isinstance(suffix, str) or any(b not in UNRESERVED for b in suffix.encode()):
        raise ValueError(f"params.suffix must be the ending every file name is given, letters, digits and "
                         f"'-._~' only, e.g. '.png', got {suffix!r}")
    if base is not None and (not isinstance(base, str) or not base.startswith(("http://", "https://"))
                             or not base.endswith("/") or any(ch in base for ch in "?# ") or "::" in base):
        raise ValueError(f"params.base must be the url of the folder that holds the files, http(s) and ending in "
                         f"/, got {base!r}")
    if not src.urls:
        raise ValueError(f"the binding gives no url; {TAKES}")
    names, said = _names(io, src.urls, column)
    if base is None:
        raise ValueError(f"params.base is needed: the url of the folder that holds the files, ending in /; a "
                         f"list says names, not where their files are. The file of a name is params.base + name "
                         f"+ params.suffix (e.g. base 'https://host/images/', suffix '.png' for names without "
                         f"an ending); {said}")
    if count is not None and count != len(names):
        raise ValueError(f"params.count is {count}, but {said}; the lists have changed, or the count is another "
                         "binding's")
    files = _Files(io, names, base, suffix, column)
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(files)}")
    return _Stack(files, (canvas[0], canvas[1]), samples == "grey")
