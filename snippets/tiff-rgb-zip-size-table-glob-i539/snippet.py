"""True-colour TIFF files of 8 bits a sample, one picture per file, chosen by glob from a large zip whose members
are deflated: one file per z plane, the colour samples kept as c (`zcyx`, c = red, green, blue; uint8).

The files of a set may be of several sizes, and an array has one shape. Two forms hold them:

- `size` [height, width]: the files of that size are the planes, each exactly its file, nothing filled. One array
  per size reads a set of mixed sizes whole;
- `canvas` [height, width]: every file is a plane, its pixels unchanged in the centre of the canvas, at row
  (height - h) // 2 and column (width - w) // 2, and 0 around them.

Which file has which size comes from a table: a url among the urls whose name ends in `.csv`, a CSV beside the zip
with a row per image (a `Name` and a `Size` cell, the size as `<width>x<height>`). It is one small request, where
a file's own header costs the whole member (these TIFFs keep their image file directory after the pixels, and a
deflated member has no cheap end). Without a table the sizes are measured by fetching every file, which is done
for a small set only, and `canvas` alone needs no sizes at all.

`open_array` reads the zip's directory and the table; no member. `read` fetches the one member a plane needs
(`io.fetch` of `<zip>::<member>`, never the zip), checks it against what open assumed (one RGB page of 8 bits, the
size the table states) and decodes only the strips or tiles that the region meets.
"""
import csv
import re
from io import StringIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
TABLE_MAX = 64 << 20        # bytes of the longest table that is read: a table is text, not an archive
MEASURED_MAX = 32           # files whose sizes are measured, each fetched whole, where no table states them
LISTED = 8                  # sizes, names or rows an error lists
SIZE_TEXT = r"(\d+)\s*[xX×*]\s*(\d+)"

Size = tuple[int, int]      # (height, width)


def _cut(value: object, length: int = 120) -> str:
    """What a file states, for an error: untrusted text, shown as a literal and cut."""
    text = repr(value)
    return text if len(text) <= length else text[:length] + "..."


def _member(url: str) -> int:
    """Where the `::` of a member or glob url lies, or -1 for a plain url."""
    return url.find("::", url.find("/", url.find("://") + 3))


def _names(url: str) -> tuple[str, str]:
    """A file's name without its folders, and that name without its extension: what a table calls the image."""
    at = _member(url)
    base = (url[at + 2:] if at >= 0 else url.split("?", 1)[0]).rsplit("/", 1)[-1]
    return base, base.rsplit(".", 1)[0] if "." in base[1:] else base


def _offer(sizes: list[Size]) -> str:
    """The sizes of a set with the number of files of each, the most frequent first, as params take them."""
    counts: dict[Size, int] = {}
    for size in sizes:
        counts[size] = counts.get(size, 0) + 1
    order = sorted(counts, key=lambda s: (-counts[s], s))
    shown = [f"[{h}, {w}] ({counts[(h, w)]} file{'s' if counts[(h, w)] != 1 else ''})" for h, w in order[:LISTED]]
    return ", ".join(shown) + (f", ... ({len(order)} sizes)" if len(order) > LISTED else "")


# -- the table

def _table_bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            length = fh.seek(0, 2)
            if length > TABLE_MAX:
                raise ValueError(f"the table {url} is {length} bytes; a table of image sizes is a CSV text of at "
                                 f"most {TABLE_MAX} bytes, with a row per image")
            fh.seek(0)
            return fh.read()
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return io.fetch(url).read_bytes()


def _table(io: IO, url: str) -> dict[str, Size]:
    """The size (height, width) of each image the table at url names. The table is a CSV whose header row has a
    `Name` and a `Size` cell; lines before it (titles) are passed over, and every row after it states one image:
    its name, as the file is called without its extension, and its size as `<width>x<height>`."""
    data = _table_bytes(io, url)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    try:
        rows = list(csv.reader(StringIO(text, newline="")))
    except csv.Error as e:
        raise ValueError(f"the table {url} is not read as CSV: {e}") from None
    head = name_at = size_at = -1
    for i, row in enumerate(rows):
        cells = [cell.strip().lower() for cell in row]
        if "name" in cells and "size" in cells:
            head, name_at, size_at = i, cells.index("name"), cells.index("size")
            break
    if head < 0:
        shown = "; ".join(_cut(row) for row in rows[:LISTED]) or "none (the file is empty)"
        raise ValueError(f"the table {url}: no row has the cells 'Name' and 'Size', which head the columns this "
                         f"snippet reads (an image's name without its extension, and its size as "
                         f"<width>x<height>). Its first rows are: {shown}")
    sizes: dict[str, Size] = {}
    for i, row in enumerate(rows[head + 1:], head + 2):
        if not any(cell.strip() for cell in row):
            continue
        name = row[name_at].strip() if name_at < len(row) else ""
        stated = re.fullmatch(SIZE_TEXT, row[size_at].strip()) if size_at < len(row) else None
        if not name or stated is None or not (int(stated[1]) and int(stated[2])):
            raise ValueError(f"the table {url}, row {i}: {_cut(row)} does not state a name and a size as "
                             f"<width>x<height> (e.g. 2040x1528) under the columns {_cut(rows[head])}")
        size = (int(stated[2]), int(stated[1]))
        if sizes.setdefault(name, size) != size:
            raise ValueError(f"the table {url}, row {i}: {_cut(name)} is stated twice, with the sizes (height, "
                             f"width) {list(sizes[name])} and {list(size)}")
    if not sizes:
        raise ValueError(f"the table {url} has no row after its header {_cut(rows[head])}")
    return sizes


def _stated(files: list[str], table: dict[str, Size], url: str) -> list[Size]:
    """The size the table states for each file; a file it does not name raises."""
    sizes, lone = [], []
    for file in files:
        base, stem = _names(file)
        size = table.get(stem) or table.get(base)
        if size is None:
            lone.append(file)
        else:
            sizes.append(size)
    if lone:
        raise ValueError(
            f"{len(lone)} of the {len(files)} files that the urls stand for have no row in the table {url}, e.g. "
            f"{', '.join(lone[:3])}. A row's Name is a file's name without its extension; the table names "
            f"{len(table)} images, e.g. {', '.join(_cut(n, 40) for n in list(table)[:3])}. Give urls that match "
            "the files it lists, or leave the table's url out and give params.canvas")
    return sizes


# -- the files

def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page as (rows, columns, samples): only the strips or tiles that meet the
    box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0, page.samplesperpixel), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (s, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, samples of this segment)
        out[ya - y0:yb - y0, xa - x0:xb - x0, s:s + seg.shape[3]] = seg[0, ya - y:yb - y, xa - x:xb - x]
    return out


class _Files:
    """The TIFF files, fetched one at a time and checked as they are opened. The last one stays open, so the
    patches of a plane cost one fetch."""

    def __init__(self, io: IO, int8_as_uint8: bool):
        self._io, self._int8_as_uint8 = io, int8_as_uint8
        self._last: tuple[str, tifffile.TiffFile, Size] | None = None

    def open(self, url: str) -> tuple[tifffile.TiffFile, Size]:
        if self._last is None or self._last[0] != url:
            if self._last is not None:
                self._last[1].close()
                self._last = None
            try:
                tif = tifffile.TiffFile(self._io.fetch(url))
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files only "
                                 "(macOS sidecars such as __MACOSX/._x.tif match a bare '*.tif')") from None
            try:
                size = self._check(tif, url)
            except BaseException:
                tif.close()
                raise
            self._last = (url, tif, size)
        return self._last[1], self._last[2]

    def _check(self, tif: tifffile.TiffFile, url: str) -> Size:
        """The height and width of a file this snippet reads: one page of three 8-bit samples a pixel, RGB."""
        page = tif.pages[0]
        dtype = np.dtype(page.dtype)
        said = (f"{len(tif.pages)} page{'s' if len(tif.pages) != 1 else ''}, the first of {page.imagelength}x"
                f"{page.imagewidth} (height x width) with {page.samplesperpixel} sample"
                f"{'s' if page.samplesperpixel != 1 else ''} per pixel, {dtype.name}, photometric "
                f"{getattr(page.photometric, 'name', page.photometric)}")
        if (len(tif.pages) != 1 or page.samplesperpixel != 3 or int(page.photometric) != 2
                or dtype.kind not in "ui" or dtype.itemsize != 1):
            raise ValueError(f"{url} holds {said}; this snippet reads files of one true-colour picture: one page "
                             "of three 8-bit samples per pixel, photometric RGB. Give urls that match such files")
        if dtype.kind == "i" and not self._int8_as_uint8:
            signed = _box(page, 0, page.imagelength, 0, page.imagewidth)
            plain = signed.view(np.uint8)
            raise ValueError(
                f"{url} declares its 8-bit samples signed (SampleFormat INT), and the array is uint8. As signed "
                f"numbers they run from {signed.min()} to {signed.max()} with the mean {signed.mean():.1f}; the "
                f"same bytes as unsigned numbers run from {plain.min()} to {plain.max()} with the mean "
                f"{plain.mean():.1f}. Where a writer labelled ordinary 0-255 pixels as signed, the unsigned "
                "reading is the picture (its brightness is then that of the set's other files): set "
                "params.int8_as_uint8: true to read such a file's bytes as they are, with the reason in the "
                "binding. Otherwise give urls that leave the file out")
        return page.imagelength, page.imagewidth


class _Planes:
    axes = "zcyx"
    dtype = np.dtype(np.uint8)
    access = "plane"            # a region of a plane costs fetching its file, a deflated zip member, whole
    voxel_size_nm = None        # the example's files state no resolution, and no file is read at open

    def __init__(self, files: _Files, urls: list[str], sizes: list[Size | None], plane: Size, source: str,
                 filled: bool):
        self._files, self._urls, self._sizes, self._source, self._filled = files, urls, sizes, source, filled
        self.shape: tuple[int, ...] = (len(urls), 3, *plane)

    def _size(self, k: int) -> Size:
        """File k's height and width: what open took from the table, checked against the file once it is here."""
        url, (H, W) = self._urls[k], self.shape[2:]
        size = self._files.open(url)[1]
        if self._sizes[k] is not None and size != self._sizes[k]:
            h, w = self._sizes[k]
            raise ValueError(f"{url} is {size[0]}x{size[1]} (height x width), but {self._source} states "
                             f"{h}x{w} for it ('{w}x{h}' as width x height). The table is wrong about this file, "
                             "or its Size is not <width>x<height>: leave the table's url out and give params.canvas "
                             "(every file on one canvas), or urls that leave the file out")
        if size[0] > H or size[1] > W:
            raise ValueError(f"{url} is {size[0]}x{size[1]} (height x width), larger than params.canvas {H}x{W}; "
                             "nothing is cropped, so give a canvas that holds the largest file")
        if not self._filled and size != (H, W):
            raise ValueError(f"{url} is {size[0]}x{size[1]} (height x width), not the {H}x{W} of the array")
        self._sizes[k] = size
        return size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        H, W = self.shape[2:]
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        zs, cs, rows, cols = (np.atleast_1d(asked[a]) for a in self.axes)
        out = np.zeros((len(zs), len(cs), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(zs.tolist() if out.size else []):
            h, w = self._sizes[k] or self._size(k)      # unknown before its file is here: a canvas without a table
            top, left = (H - h) // 2, (W - w) // 2
            on_y = (rows >= top) & (rows < top + h)
            on_x = (cols >= left) & (cols < left + w)
            if not (on_y.any() and on_x.any()):         # a region on the fill reads no file
                continue
            self._size(k)
            ys, xs = rows[on_y] - top, cols[on_x] - left
            y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            box = _box(self._files.open(self._urls[k])[0].pages[0], y0, y1, x0, x1).view(np.uint8)
            part = box[np.ix_(ys - y0, xs - x0, cs)]                    # (rows, columns, samples asked for)
            out[i][:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = part.transpose(2, 0, 1)
        return out[tuple(0 if np.ndim(asked[a]) == 0 else slice(None) for a in self.axes)]


# -- open

def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _pair(params: dict, key: str) -> Size | None:
    value = params.get(key)
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 2 and all(_whole(v) and v > 0 for v in value)):
        raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def _expand(urls: list[str], io: IO) -> list[str]:
    """The files that urls stand for, in the urls' order, each glob's sorted by name; a url that names or matches
    no file raises."""
    files: list[str] = []
    for url in urls:
        at = _member(url)
        if at >= 0 and not url[:at].endswith("/") and not any(ch in url[at:] for ch in GLOB_CHARS):
            if url[at + 2:] not in io.list(url[:at]):
                raise ValueError(f"urls: {url[:at]} has no member {url[at + 2:]!r}")
            files.append(url)
        else:
            try:
                files += io.expand(url)
            except ValueError as e:     # a glob that matches nothing
                raise ValueError(f"urls: {e}") from None
    if len(set(files)) != len(files):
        raise ValueError("urls: the urls name a file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, canvas, int8_as_uint8 = _pair(p, "size"), _pair(p, "canvas"), p.get("int8_as_uint8")
    if size is not None and canvas is not None:
        raise ValueError("params.size (the files of one size, unfilled) and params.canvas (every file, centred on "
                         "a canvas) are two forms; give one")
    if int8_as_uint8 is not None and not isinstance(int8_as_uint8, bool):
        raise ValueError(f"params.int8_as_uint8 must be true or false, got {int8_as_uint8!r}")
    tables = [url for url in src.urls if _names(url)[0].lower().endswith(".csv")]
    images = [url for url in src.urls if url not in tables]
    if len(tables) > 1 or any(ch in _names(url)[0] for url in tables for ch in GLOB_CHARS):
        raise ValueError(f"the urls name {len(tables)} tables ({', '.join(tables)}); a url whose name ends in .csv "
                         "is the table of the images' sizes, one file and no glob")
    if not images:
        raise ValueError("no urls of images: each is a TIFF file or a glob, e.g. '<zip url>::CLASE_1/*.tif'; a "
                         "url whose name ends in .csv is the table of their sizes")
    table = tables[0] if tables else None

    urls = _expand(images, io)
    files = _Files(io, bool(int8_as_uint8))
    sizes: list[Size | None]
    if table is not None:
        source = f"the table {table}"
        sizes = list(_stated(urls, _table(io, table), table))
    elif canvas is not None:
        source, sizes = "", [None] * len(urls)      # each file is placed when it is read
    elif len(urls) > MEASURED_MAX:
        raise ValueError(
            f"the urls stand for {len(urls)} files, and nothing says which sizes they have: this snippet measures "
            f"a set by fetching every file whole, which it does for up to {MEASURED_MAX} files. Add the url of a "
            "table to the urls, a CSV with a row per image (a 'Name' and a 'Size' column, the size as "
            "<width>x<height>; its name ends in .csv), and the error then lists the sizes; or give params.canvas "
            "[height, width], which needs no sizes: every file centred on a canvas that holds the largest")
    else:
        source, sizes = "the files' own headers", [files.open(url)[1] for url in urls]

    known = [s for s in sizes if s is not None]
    if size is not None:
        keep = [k for k, s in enumerate(sizes) if s == size]
        if not keep:
            raise ValueError(f"params.size {list(size)}: none of the {len(urls)} files has this height and width. "
                             f"By {source} their sizes [height, width] are: {_offer(known)}")
        urls, sizes, plane = [urls[k] for k in keep], [sizes[k] for k in keep], size
    elif canvas is not None:
        over = [k for k, s in enumerate(sizes) if s is not None and (s[0] > canvas[0] or s[1] > canvas[1])]
        if over:
            raise ValueError(f"params.canvas {list(canvas)} does not hold {len(over)} of the {len(urls)} files, "
                             f"e.g. {urls[over[0]]}. By {source} their sizes [height, width] are: {_offer(known)}; "
                             "nothing is cropped, so give a canvas of the largest height and the largest width")
        plane = canvas
    elif len(set(known)) != 1:
        largest = [max(s[0] for s in known), max(s[1] for s in known)]
        raise ValueError(f"the {len(urls)} files are of {len(set(known))} sizes and an array has one shape. By "
                         f"{source} their sizes [height, width] are: {_offer(known)}. Give params.size, one of "
                         "these, for the files of that size as an array without fill (one array per size reads "
                         f"them all), or params.canvas {largest} for every file centred on a canvas, 0 around "
                         "the smaller ones")
    else:
        plane = known[0]
    return _Planes(files, urls, sizes, plane, source, canvas is not None)
