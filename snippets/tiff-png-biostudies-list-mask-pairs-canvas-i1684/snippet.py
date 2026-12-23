"""Grey single-page TIFF images and their masks (grey PNGs of any bit depth, single-page TIFFs), as the rows of
one tab-separated BioStudies annotation list pair them, read as one zyx array: a row per z plane.

The url is the list (first line the column names; each further line one annotation file, naming in
`source_image` the image it annotates). `params.column` names the column whose file is each row's plane,
`params.rows` and `params.drop` choose rows by their cells, so two arrays that take the same list with the same
`rows` and `drop` hold the same rows in the same order and pair plane for plane by the list's own word, whatever
folders the files lie in. Without `rows` the error says what the list holds: the kinds of file of each column
as patterns, with their row counts.

The files may differ in height and width: with several rows every plane has `params.canvas` [height, width],
the file's pixels unchanged at its origin and 0 beyond them; one chosen row is read at its own shape.

A plane holds the stored samples of its file (a TIFF's whole numbers, an 8- or 16-bit grey PNG's), or with
`params.binary` 0 and 1: 1 where the sample is the full scale of its own file (1 in a 1-bit file, 255 in an
8-bit one), 0 where it is 0, and any other sample raises. `params.grid` names the column of the image each
row's file must have the height and width of, checked when a plane is read.

`open_array` reads the list and the first row's header; `read` reads the files of the planes it is asked for:
of an uncompressed TIFF only the rows asked for, by range; any other file whole.
"""
import struct
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAMED = 3           # cells an error shows of a column
KINDS = 40          # kinds of file an error lists of a column
SHAPES = 12         # shapes the error of a missing canvas lists
PROBE = 4096        # the first bytes of a file that are asked for to measure it (they hold a PNG's IHDR, and the
#                     first IFD of a TIFF that keeps it before its data)
BATCH = 256         # files measured in one io.read_many
PNG = b"\x89PNG\r\n\x1a\n"
TIFFS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
COLOURS = {2: "RGB", 3: "palette indices", 4: "grey with alpha", 6: "RGB with alpha"}
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
PAIRED = "on this array and on the array paired with it"


class _NotHeld(ValueError):
    """The list names a file that its host does not hold (HTTP 404 or 410)."""


class _Table(NamedTuple):
    url: str
    header: list[str]
    rows: list[list[str]]       # one per file, as many cells as the header


class _Head(NamedTuple):
    """What a file's header says. `dtype` and `bits` are of the samples as `_Planes` gets them decoded: a
    bilevel TIFF and a PNG below 8 bits are uint8 with their stored values."""
    kind: str                           # "PNG" or "TIFF"
    height: int
    width: int
    dtype: np.dtype
    bits: int                           # bits per stored sample
    rows: tuple[int, str] | None        # a TIFF whose rows lie in the file one after another, uncompressed: the
    #                                     offset of the first and the byte order
    voxel_size_nm: dict[str, float] | None

    def said(self) -> str:
        return f"{self.kind} {self.bits}-bit {self.dtype} {self.height} x {self.width}"


# ---- the list

def _few(values: list[str]) -> str:
    return ", ".join(repr(v) for v in values[:NAMED]) + (", ..." if len(values) > NAMED else "")


def _table(io: IO, url: str) -> _Table:
    """The file list at `url`: its column names and its rows, empty lines left out."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url}: this snippet takes the url of one tab-separated BioStudies file list (a plain "
                         "file), not a glob, a zip member or a folder")
    data = io.fetch(url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = [line.split("\t") for line in data.decode("utf-8-sig").splitlines() if line.strip()]
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r})") from None
    del data
    if not lines or (len(lines[0]) == 1 and lines[0][0].lstrip()[:1] in ("[", "{")):
        start = "\t".join(lines[0])[:40] if lines else ""
        raise ValueError(f"{url} is not a tab-separated file list (it starts {start!r}); BioStudies keeps each "
                         "list as .json and as .tsv: give the .tsv")
    header = [c.strip() for c in lines[0]]
    if len(set(header)) != len(header) or "" in header:
        raise ValueError(f"{url}: its first line must name each column once, got {header}")
    rows = lines[1:]
    for n, cells in enumerate(rows):
        if len(cells) > len(header):
            raise ValueError(f"{url}: non-empty line {n + 2} has {len(cells)} cells for {len(header)} columns "
                             f"{header}")
        if len(cells) < len(header):
            rows[n] = cells + [""] * (len(header) - len(cells))
    if not rows:
        raise ValueError(f"{url} names no file: it holds only the column names {header}")
    return _Table(url, header, rows)


def _kind(cell: str) -> str:
    """The fnmatch pattern for the files that lie as this one does: its first folder, its last two folders and
    its extension ('CCI - Apotome/*/nf_pred/masks/*.png'). A cell that is no path is its own kind."""
    *folders, name = cell.split("/")
    name = "*." + name.rsplit(".", 1)[1] if "." in name else "*"
    if not folders:
        return cell
    return "/".join([*folders, name] if len(folders) <= 3 else [folders[0], "*", *folders[-2:], name])


def _holds(t: _Table, rows: list[list[str]]) -> str:
    """What the rows hold, column by column: of a column of paths the kinds of file as patterns with their row
    counts, each with the cells its rows have in the columns that are no paths; of any other column its cells
    with their row counts."""
    paths = [sum("/" in r[i] for r in rows) * 2 > len(rows) for i in range(len(t.header))]
    said = []
    for i, name in enumerate(t.header):
        if not paths[i]:
            cells = Counter(r[i] for r in rows).most_common()
            said.append(f"column {name!r}, {len(cells)} distinct cells: "
                        + ", ".join(f"{c!r} ({n} row{'s' * (n != 1)})" for c, n in cells[:8]) + (", ..." if len(cells) > 8 else ""))
            continue
        kinds: dict[str, list[list[str]]] = {}
        for r in rows:
            kinds.setdefault(_kind(r[i]), []).append(r)
        parts = []
        for kind, own in sorted(kinds.items(), key=lambda item: (-len(item[1]), item[0]))[:KINDS]:
            notes = []
            for j, other in enumerate(t.header):
                cells = list(dict.fromkeys(r[j] for r in own)) if not paths[j] else []
                if 0 < len(cells) <= 2:
                    notes.append(f"; {other}: " + " and ".join(repr(c) for c in cells))
            parts.append(f"{kind!r} ({len(own)} row{'s' * (len(own) != 1)}{''.join(notes)})")
        said.append(f"column {name!r}, paths of {len(kinds)} kinds (as patterns that choose them): "
                    + ", ".join(parts) + (", ..." if len(kinds) > KINDS else ""))
    return "; ".join(said)


def _offers(t: _Table) -> str:
    """The columns of a list, each with its number of distinct cells and the first of them."""
    said = []
    for i, name in enumerate(t.header):
        values = list(dict.fromkeys(r[i] for r in t.rows))
        said.append(f"{name!r} ({len(values)} distinct in {len(t.rows)} rows: {_few(values)})")
    return "; ".join(said)


def _column(t: _Table, name: object, param: str) -> int:
    if not isinstance(name, str) or name not in t.header:
        raise ValueError(f"params.{param} {'is needed' if name is None else f'{name!r} is no column of the list'}"
                         f": the name of a column of {t.url}, whose columns are {_offers(t)}")
    return t.header.index(name)


def _chosen(t: _Table, keep: dict, drop: dict | None) -> list[list[str]]:
    """The rows that params.rows keeps and params.drop does not leave out, in the list's order. A row is kept
    when, in every column `rows` names, its cell matches one of that column's patterns."""
    rows = t.rows
    for param, choice in (("rows", keep), ("drop", drop)):
        if choice is None:
            continue
        if not isinstance(choice, dict) or not choice:
            raise ValueError(f"params.{param} must be a mapping of column name to fnmatch pattern or list of "
                             f"patterns, got {choice!r}")
        for name, patterns in choice.items():
            i = _column(t, name, param)
            patterns = [patterns] if isinstance(patterns, str) else patterns
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) for p in patterns):
                raise ValueError(f"params.{param}[{name!r}] must be an fnmatch pattern or a list of them, got "
                                 f"{choice[name]!r}")
            hit = [False] * len(rows)
            for p in patterns:
                plain = not any(ch in p for ch in "*?[")        # a whole cell: no pattern to run on a long list
                one = [r[i] == p for r in rows] if plain else [fnmatchcase(r[i], p) for r in rows]
                if not any(one):
                    raise ValueError(f"params.{param}: no row{' left' if len(rows) < len(t.rows) else ''} of "
                                     f"{t.url} has a cell in column {name!r} that matches {p!r} (fnmatch, case-"
                                     f"sensitive, `*` also crosses `/`). The {len(rows)} rows hold: "
                                     f"{_holds(t, rows)}")
                hit = [a or b for a, b in zip(hit, one)]
            rows = [r for r, h in zip(rows, hit) if h == (param == "rows")]
        if not rows:
            raise ValueError(f"params.{param} leaves no row of {t.url}")
    return rows


def _root(url: str, root: object) -> str:
    """The folder the list's paths lie below: params.root, else the submission's Files/ folder when the list is
    below one (a BioStudies list names its files from there), else the list's own folder."""
    if root is None:
        at = url.rfind("/Files/")
        return url[:at + len("/Files/")] if at >= 0 else url[:url.rfind("/") + 1]
    if not isinstance(root, str) or "://" not in root or not root.endswith("/") or "::" in root:
        raise ValueError(f"params.root must be the url of a folder, ending in /, got {root!r}")
    return root


def _url(root: str, cell: str, t: _Table, column: str) -> str:
    """The url of the file a cell names: its path below the root, percent-encoded."""
    parts = cell.split("/")
    if not cell or any(s in ("", ".", "..") for s in parts) or "::" in cell or ":" in parts[0]:
        raise ValueError(f"{t.url}: the cell {cell!r} of column {column!r} is not the path of a file below "
                         f"{root}; the list's columns are {_offers(t)}")
    return root + "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in cell.encode())


# ---- the files

@contextmanager
def _file(io: IO, url: str) -> Iterator[BinaryIO]:
    """The file at `url`, read by range (or whole, where its host serves no ranges)."""
    try:
        try:
            fh = io.open(url)
        except NeedsFetch:
            fh = open(io.fetch(url), "rb")
    except Exception as e:
        if getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
            raise _NotHeld(f"{url}: the list names this file and its host does not hold it (HTTP "
                             f"{e.response.status_code}). Leave its row out with params.drop, {PAIRED}") from e
        raise
    with fh:
        yield fh


def _png_head(start: bytes, url: str) -> _Head:
    if len(start) < 29 or start[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk at its start ({len(start)} bytes read)")
    width, height, bits, colour = struct.unpack(">IIBB", start[16:26])
    if colour != 0 or bits not in (1, 2, 4, 8, 16):
        raise ValueError(f"{url}: a PNG of colour type {colour} ({COLOURS.get(colour, 'unknown')}) with {bits} "
                         f"bits per sample, {height} x {width}; this snippet reads grey PNGs (colour type 0), "
                         f"one whole number a pixel. Leave its row out with params.drop, {PAIRED}")
    return _Head("PNG", height, width, np.dtype(np.uint16 if bits == 16 else np.uint8), bits, None, None)


def _tiff_head(fh: BinaryIO, url: str) -> _Head:
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]
        shape, pages = tuple(page.shape), len(tif.pages)
        dtype = np.dtype(page.dtype)
        if pages != 1 or len(shape) != 2 or page.photometric == 3 or dtype.kind not in "buif":
            raise ValueError(f"{url}: a TIFF of {pages} pages, the first {dtype} {shape}"
                             f"{' with a colour map' if page.photometric == 3 else ''}; this snippet reads TIFFs "
                             "of one page with one number a pixel (YX, no colour map). Leave its row out with "
                             f"params.drop, {PAIRED}")
        rows = None
        if page.is_contiguous and page.compression == 1 and page.fillorder == 1 and page.predictor == 1 \
                and dtype.kind != "b" and page.bitspersample == dtype.itemsize * 8:
            rows = (int(page.dataoffsets[0]), tif.byteorder)
        nm = None
        try:        # pixels per centimetre, the one unit of a plain TIFF that is a length of the sample
            if int(page.tags["ResolutionUnit"].value) == 3:
                (xn, xd), (yn, yd) = page.tags["XResolution"].value, page.tags["YResolution"].value
                if xn > 0 and xd > 0 and yn > 0 and yd > 0:
                    nm = {"y": 1e7 * yd / yn, "x": 1e7 * xd / xn}
        except (KeyError, TypeError, ValueError):
            pass
        bits = 1 if dtype.kind == "b" else dtype.itemsize * 8
        return _Head("TIFF", shape[0], shape[1], np.dtype(np.uint8) if dtype.kind == "b" else dtype, bits, rows, nm)


def _head(io: IO, url: str, start: bytes | None = None) -> _Head:
    """The header of the file at `url`, known by its first bytes. `start` are those bytes where they were read
    already (measuring): a TIFF whose first IFD lies beyond them is opened for it."""
    if start is not None and start[:8] == PNG:
        return _png_head(start, url)
    if start is not None and start[:4] in TIFFS:
        try:
            return _tiff_head(BytesIO(start), url)
        except ValueError:
            raise
        except Exception:       # the IFD or one of its values lies beyond the bytes read
            pass
    with _file(io, url) as fh:
        first = fh.read(PROBE) if start is None else start
        if not first:
            raise ValueError(f"{url}: an empty file (0 bytes). Leave its row out with params.drop, {PAIRED}")
        if first[:8] == PNG:
            return _png_head(first, url)
        if first[:4] in TIFFS:
            fh.seek(0)
            return _tiff_head(fh, url)
    raise ValueError(f"{url}: neither a PNG nor a TIFF (it starts {first[:8]!r}). Leave its row out with "
                     f"params.drop, {PAIRED}, or choose the kind of file with params.rows")


def _png(data: bytes, head: _Head, url: str) -> np.ndarray:
    """The stored samples of a grey PNG. The decoder is given its IHDR, IDAT and IEND chunks only, so that no
    other chunk (tRNS, gAMA, sBIT) changes a value, and its scaling of a 1-, 2- or 4-bit sample to 0..255 is
    undone exactly."""
    kept, at, ended = [PNG], 8, False
    while at + 12 <= len(data) and not ended:
        n, name = struct.unpack(">I4s", data[at:at + 8])
        if at + 12 + n > len(data):
            break
        if name in (b"IHDR", b"IDAT", b"IEND"):
            kept.append(data[at:at + 12 + n])
        at, ended = at + 12 + n, name == b"IEND"
    if not ended:
        raise ValueError(f"{url}: the PNG ends inside a chunk or before its IEND ({len(data)} bytes came)")
    a = imagecodecs.png_decode(b"".join(kept))
    if a.shape != (head.height, head.width) or a.dtype != (np.uint16 if head.bits == 16 else np.uint8):
        raise ValueError(f"{url}: decodes as {a.dtype} {a.shape}, but its header says {head.said()}")
    if head.bits < 8:
        scale = 255 // ((1 << head.bits) - 1)
        if (a % scale).any():
            raise ValueError(f"{url}: a {head.bits}-bit PNG whose decoded samples are not multiples of {scale}; "
                             "its stored samples cannot be told")
        a = a // scale
    return a


class _Planes:
    """The files of the chosen rows, one z plane each. `of` are the images whose height and width the files of
    `urls` must have (params.grid), or None."""

    def __init__(self, io: IO, urls: list[str], of: list[str] | None, canvas: tuple[int, int] | None,
                 binary: bool):
        self._io, self._urls, self._of, self._binary = io, urls, of, binary
        self._heads: dict[int, _Head] = {}          # plane -> the header of its file, checked
        self._whole: tuple[int, np.ndarray] | None = None       # the last file that was decoded whole
        first = _head(io, urls[0])
        self.dtype = np.dtype(np.uint8) if binary else first.dtype
        if canvas is None:
            if len(urls) > 1:
                raise ValueError(self._canvas_needed())
            canvas = (first.height, first.width)
        self.axes = "zyx"
        self.shape = (len(urls), *canvas)
        self.voxel_size_nm = first.voxel_size_nm
        # an uncompressed TIFF is read by the rows asked for; any other file costs its plane
        self.access = "chunk" if first.rows is not None else "plane"
        self._check(0, first)
        self._heads[0] = first

    def _canvas_needed(self) -> str:
        """Why the open fails without a canvas: every chosen file measured, and the canvas that holds them."""
        io, urls, n = self._io, self._urls, len(self._urls)
        many = getattr(io, "read_many", None)
        heads: list[_Head] = []
        gone: list[str] = []
        unread: list[str] = []
        for i in range(0, n, BATCH):
            batch = urls[i:i + BATCH]
            try:
                try:
                    starts = many([(u, 0, PROBE) for u in batch]) if many else [b""] * len(batch)
                except NeedsFetch:      # a file of the batch states no length: each is opened by itself
                    starts = [b""] * len(batch)
                for url, start in zip(batch, starts):
                    if start is None:
                        gone.append(url)
                        continue
                    try:
                        heads.append(_head(io, url, start or None))
                    except _NotHeld:
                        gone.append(url)
                    except ValueError as e:
                        unread.append(str(e))
            except BudgetExceeded as e:
                held = f"[{max(h.height for h in heads)}, {max(h.width for h in heads)}]" if heads else "none"
                raise BudgetExceeded(
                    f"the job's byte cap ended the measuring of the {n} chosen files for a missing params.canvas "
                    f"after {len(heads)} of them (the canvas that holds those: {held}). A file costs its first "
                    "1 MiB block, or all of it when it is smaller: measure on the array of the masks where they "
                    "are small PNGs (with params.grid they have their images' shapes), or choose fewer rows with "
                    f"params.rows. {e}") from e
        bad = ""
        if gone:
            bad += (f" {len(gone)} of them the host does not hold (HTTP 404; first {gone[0]}): "
                    f"leave their rows out with params.drop, {PAIRED}.")
        if unread:
            bad += f" {len(unread)} of them are not read: " + " ".join(f"{e}." for e in unread[:8])
        if not heads:
            return f"{n} rows are chosen (first {urls[0]}) and none of their files is read.{bad}"
        shapes = Counter((h.height, h.width) for h in heads).most_common()
        kinds = Counter(f"{h.kind} {h.bits}-bit" for h in heads).most_common()
        hs, ws = [h.height for h in heads], [h.width for h in heads]
        return (f"{n} rows are chosen (first {urls[0]}, last {urls[-1]}) and params.canvas is missing: [height, "
                f"width] of the plane every row gets, its file at the origin and 0 beyond it. By their headers "
                f"the {len(heads)} files are {min(hs)} to {max(hs)} high and {min(ws)} to {max(ws)} wide, in "
                f"{len(shapes)} shape{'s' * (len(shapes) != 1)}: set params.canvas to [{max(hs)}, {max(ws)}], {PAIRED}. The shapes [Y, X], "
                "most frequent first: " + ", ".join(f"[{y}, {x}] ({c} files)" for (y, x), c in shapes[:SHAPES])
                + (", ..." if len(shapes) > SHAPES else "") + ". The files are "
                + ", ".join(f"{k} ({c})" for k, c in kinds)
                + ("; a file below 8 bits is read with params.binary only" if any(h.bits < 8 for h in heads)
                   and not self._binary else "") + "." + bad
                + " To read one file at its own shape, without fill, choose its one row with params.rows.")

    def _check(self, k: int, head: _Head) -> None:
        """A plane's file against the array: its samples, its place on the canvas, and with params.grid the
        height and width of the image its row names."""
        url = self._urls[k]
        if self._binary:
            if head.dtype.kind != "u":
                raise ValueError(f"{url}: {head.said()} is no mask of unsigned whole numbers, which params.binary "
                                 "is for")
        elif head.bits < 8:
            raise ValueError(f"{url}: {head.said()}: a file of {head.bits} bits per sample is read with "
                             "params.binary: true only (1 where the sample is the file's full scale, 0 where it "
                             "is 0), since its samples do not mean what an 8-bit mask's do (1 here, 255 there)")
        elif head.dtype != self.dtype:
            raise ValueError(f"{url}: {head.said()} differs in dtype from the first row's file ({self.dtype}), "
                             f"which the files of one array share. Leave its row out with params.drop, {PAIRED}, "
                             "and bind it as an array of its own with params.rows")
        if head.height > self.shape[1] or head.width > self.shape[2]:
            raise ValueError(f"{url}: {head.height} x {head.width} does not fit params.canvas "
                             f"{list(self.shape[1:])} (height, width): nothing is cropped. Give a canvas of at "
                             f"least [{max(head.height, self.shape[1])}, {max(head.width, self.shape[2])}], or "
                             f"leave the row out with params.drop, {PAIRED}")
        if self._of is not None:
            image = _head(self._io, self._of[k])
            if (image.height, image.width) != (head.height, head.width):
                raise ValueError(f"{url}: {head.height} x {head.width}, but the image its row names in the "
                                 f"params.grid column, {self._of[k]}, is {image.height} x {image.width}: they "
                                 f"are not on one grid. Leave the row out with params.drop, {PAIRED}")

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo to hi of plane k's file, those the file has, at the file's width and as the array's values."""
        url = self._urls[k]
        if k not in self._heads:
            head = _head(self._io, url)
            self._check(k, head)
            self._heads[k] = head
        head = self._heads[k]
        hi = min(hi, head.height)
        if lo >= hi:
            return np.zeros((0, head.width), self.dtype)
        if head.rows is not None:
            row = head.width * head.dtype.itemsize
            with _file(self._io, url) as fh:
                fh.seek(head.rows[0] + lo * row)
                data = fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise ValueError(f"{url}: the file ends inside its rows {lo} to {hi} ({head.said()})")
            a = np.frombuffer(data, head.dtype.newbyteorder(head.rows[1])).reshape(hi - lo, head.width)
            a = a.astype(head.dtype)
        else:
            if self._whole is None or self._whole[0] != k:
                with _file(self._io, url) as fh:
                    if head.kind == "PNG":
                        whole = _png(fh.read(), head, url)
                    else:
                        with tifffile.TiffFile(fh) as tif:
                            whole = tif.pages[0].asarray()
                        if whole.shape != (head.height, head.width):
                            raise ValueError(f"{url}: decodes as {whole.shape}, but its header says {head.said()}")
                        whole = whole.astype(head.dtype)        # a bilevel page: False and True as 0 and 1
                self._whole = (k, whole)
            a = self._whole[1][lo:hi]
        if not self._binary:
            return a
        full = (1 << head.bits) - 1
        other = (a != 0) & (a != full)
        if other.any():
            values, counts = np.unique(a[other], return_counts=True)
            raise ValueError(f"{url}: params.binary reads a mask of two values, 0 and its file's full scale "
                             f"({full} for {head.said()}), and rows {lo} to {hi} hold {int(other.sum())} pixels "
                             f"of {len(values)} other values, "
                             + ", ".join(f"{int(v)} ({int(c)})" for v, c in zip(values[:8], counts[:8]))
                             + (", ..." if len(values) > 8 else "") + ": a mask of ids or of shares is not "
                             "binary. Read it without params.binary (its stored values), or leave the row out "
                             f"with params.drop, {PAIRED}")
        return (a == full).astype(np.uint8)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        n, height, width = self.shape
        zs = range(n)[sel["z"]]                  # IndexError when an index is out of range, like numpy
        ys = np.arange(height)[sel["y"]]
        np.empty(width, bool)[sel["x"]]          # the same for x
        planes = []
        for k in ([zs] if isinstance(zs, int) else zs):
            if ys.size == 0:
                planes.append(np.zeros((*ys.shape, width), self.dtype)[..., sel["x"]])
                continue
            lo, hi = int(ys.min()), int(ys.max()) + 1
            rows = self._rows(k, lo, hi)
            box = np.zeros((hi - lo, width), self.dtype)
            box[:rows.shape[0], :rows.shape[1]] = rows
            planes.append(box[ys - lo][..., sel["x"]])
        if isinstance(zs, int):
            return planes[0]
        if not planes:
            return np.zeros((0, *np.empty((height, width), bool)[sel["y"], sel["x"]].shape), self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is needed, the tab-separated file list, got {len(src.urls)}")
    count, canvas, binary = p.get("count"), p.get("canvas"), p.get("binary", False)
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a whole number above 0, got {count!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two whole numbers above 0, got {canvas!r}")
    if not isinstance(binary, bool):
        raise ValueError(f"params.binary must be true or false, got {binary!r}")
    t = _table(io, src.urls[0])
    at = _column(t, p.get("column"), "column")
    on = None if p.get("grid") is None else _column(t, p["grid"], "grid")
    column = t.header[at]
    if on == at:
        raise ValueError(f"params.grid names the column of the images the files of column {column!r} belong to, "
                         f"not that column itself; the list's columns are {_offers(t)}")
    if p.get("rows") is None:
        raise ValueError("params.rows is needed: {column name: fnmatch pattern or list of patterns} (case-"
                         "sensitive, `*` also crosses `/`), the rows that are the planes of this array, the same "
                         "on a raw and on its label; {" + repr(column) + ": '*'} takes every row. The "
                         f"{len(t.rows)} rows of {t.url} hold: {_holds(t, t.rows)}")
    rows = _chosen(t, p["rows"], p.get("drop"))
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, but the list gives {len(rows)} rows (params.rows "
                         f"{p.get('rows')!r}, params.drop {p.get('drop')!r}; first {rows[0][at]!r}, last "
                         f"{rows[-1][at]!r}); the list has changed, or the count is another array's")
    seen: dict[str, int] = {}
    for n, r in enumerate(rows):
        if seen.setdefault(r[at], n) != n:
            other = [f"{h!r} ({rows[seen[r[at]]][i]!r} and {r[i]!r})" for i, h in enumerate(t.header)
                     if rows[seen[r[at]]][i] != r[i]]
            raise ValueError(f"two rows of {t.url} name {r[at]!r} in column {column!r}, and a file is one plane. "
                             f"They differ in column {', '.join(other) or '(none)'}: keep one kind of row with "
                             f"params.rows. The {len(rows)} chosen rows hold: {_holds(t, rows)}")
    root = _root(t.url, p.get("root"))
    urls = [_url(root, r[at], t, column) for r in rows]
    of = None if on is None else [_url(root, r[on], t, t.header[on]) for r in rows]
    return _Planes(io, urls, of, None if canvas is None else (canvas[0], canvas[1]), binary)
