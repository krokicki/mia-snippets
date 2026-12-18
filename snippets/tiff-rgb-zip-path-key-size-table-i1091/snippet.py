"""True-colour TIFF files of 8 bits a sample, 3 samples a pixel or 4, one picture per file, chosen by member globs
from one large zip in which the same file name recurs in many folders: one file per z plane, red, green and blue
kept as c (`zcyx`, uint8).

A plane's key is its member path, never its base name: `FOV001_40X_BF.tif` of one folder and of the next are two
planes. `params.key`, a regular expression over the whole member path, takes the key from the parts of the path
that name a field of view and leaves out those that name its channel, so that an array of one channel folder and
an array of another are in the same order.

The files of a set may be of several sizes, and an array has one shape: `params.size` makes an array of the files
of one size, each plane exactly its file. Which file has which size comes from a table, a url among the urls whose
name ends in `.csv`: a CSV with a row per image and the columns `path` (the member's path in the zip), `height` and
`width`, which may be a member of the same zip. Without a table `params.size` is taken for every file.

`open_array` reads the zip's directory and the table; no image. `read` fetches the one member a plane needs
(`io.fetch` of `<zip>::<member>`, never the zip), checks it against what open assumed (one RGB page of 8 bits, of
the array's height and width) and decodes the strips or tiles the region meets. A fourth sample (alpha) is never
returned: it is left out where it is 255 on every pixel of a picture, and raises otherwise until the binding says
`alpha: ignore`.
"""
import csv
import re
from fnmatch import fnmatchcase
from io import StringIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TABLE_MAX = 64 << 20        # bytes of the longest table that is read: a table is text, not an archive
LISTED = 8                  # sizes, names or columns an error lists
FOLDERS = 40                # folders an error lists
COLUMNS = ("path", "height", "width")
EXTRA = {0: "unspecified", 1: "associated (premultiplied) alpha", 2: "unassociated alpha"}  # TIFF ExtraSamples
DTYPE = np.dtype("uint8")

Size = tuple[int, int]      # (height, width)
Key = tuple[str, ...]


def _cut(value: object, length: int = 120) -> str:
    """What a file states, for an error: untrusted text, shown as a literal and cut."""
    text = repr(value)
    return text if len(text) <= length else text[:length] + "..."


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob), the member None for a plain url."""
    at = url.find("::", max(url.find("/", url.find("://") + 3), 0))
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _is_table(url: str) -> bool:
    container, member = _split(url)
    return (member if member is not None else container.split("?", 1)[0]).lower().endswith(".csv")


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (FOV9 before FOV10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _sizes_offer(sizes: list[Size]) -> str:
    """The sizes of a set with the number of files of each, the most frequent first, as params.size takes them."""
    counts: dict[Size, int] = {}
    for size in sizes:
        counts[size] = counts.get(size, 0) + 1
    order = sorted(counts, key=lambda s: (-counts[s], s))
    shown = [f"[{h}, {w}] ({counts[(h, w)]} file{'s' if counts[(h, w)] != 1 else ''})" for h, w in order[:LISTED]]
    return ", ".join(shown) + (f", ... ({len(order)} sizes)" if len(order) > LISTED else "")


def _folders_offer(names: list[str]) -> str:
    """The folders of a zip that hold TIFF files, with the number in each: a glob is chosen from them."""
    counts: dict[str, int] = {}
    for name in names:
        if name.lower().endswith((".tif", ".tiff")):
            folder = name.rpartition("/")[0]
            counts[folder] = counts.get(folder, 0) + 1
    if not counts:
        return f"none of its {len(names)} members is named .tif or .tiff"
    shown = [f"{folder + '/' if folder else '(top level)'!r}: {n}" for folder, n in sorted(counts.items())[:FOLDERS]]
    more = f"; ... ({len(counts)} folders in all)" if len(counts) > FOLDERS else ""
    return (f"it holds {sum(counts.values())} .tif/.tiff members in {len(counts)} folder"
            f"{'s' if len(counts) != 1 else ''}: " + "; ".join(shown) + more)


# -- the table

def _table(io: IO, url: str) -> dict[str, Size]:
    """The size (height, width) of each image the table at url names: a CSV (UTF-8, with a byte order mark or
    without) whose first row names its columns, `path`, `height` and `width` among them, and whose every other
    row states one image, by its member path in the zip."""
    try:
        with io.open(url) as fh:
            length = fh.seek(0, 2)
            if length > TABLE_MAX:
                raise ValueError(f"the table {url} is {length} bytes; a table of image sizes is a CSV text of at "
                                 f"most {TABLE_MAX} bytes, with a row per image")
            fh.seek(0)
            data = fh.read()
    except NeedsFetch:          # a deflated zip member, or a server without Range
        data = io.fetch(url).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    try:
        rows = list(csv.reader(StringIO(text, newline="")))
    except csv.Error as e:
        raise ValueError(f"the table {url} is not read as CSV: {e}") from None
    head = [cell.strip().lower() for cell in rows[0]] if rows else []
    if not all(column in head for column in COLUMNS):
        shown = ", ".join(_cut(cell, 40) for cell in rows[0][:FOLDERS]) if rows else "none (the file is empty)"
        raise ValueError(f"the table {url} has no columns named {', '.join(COLUMNS)} in its first row: this "
                         "snippet reads a table with a row per image that states the image's member path in the "
                         f"zip, its height and its width in pixels under those names. Its first row is: {shown}")
    path_at, height_at, width_at = (head.index(column) for column in COLUMNS)
    sizes: dict[str, Size] = {}
    for i, row in enumerate(rows[1:], 2):
        if not any(cell.strip() for cell in row):
            continue
        cells = [row[at].strip() if at < len(row) else "" for at in (path_at, height_at, width_at)]
        if not cells[0] or not (cells[1].isdecimal() and cells[2].isdecimal() and int(cells[1]) and int(cells[2])):
            raise ValueError(f"the table {url}, row {i}: {_cut(row)} does not state a path and a height and width "
                             "as positive whole numbers")
        size = (int(cells[1]), int(cells[2]))
        if sizes.setdefault(cells[0], size) != size:
            raise ValueError(f"the table {url}, row {i}: {_cut(cells[0])} is stated twice, with the sizes (height, "
                             f"width) {list(sizes[cells[0]])} and {list(size)}")
    if not sizes:
        raise ValueError(f"the table {url} has no row after its header")
    return sizes


# -- the files

def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page as (rows, columns, samples): only the strips or tiles that meet the
    box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0, page.samplesperpixel), DTYPE)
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
    regions of a plane cost one fetch."""

    def __init__(self, io: IO, ignore_alpha: bool):
        self._io, self._ignore_alpha = io, ignore_alpha
        # the last file: its url, the file, its size, and its picture whole where the fourth sample was checked
        self._last: tuple[str, tifffile.TiffFile, Size, np.ndarray | None] | None = None

    def open(self, url: str) -> tuple[tifffile.TiffPage, Size, np.ndarray | None]:
        if self._last is None or self._last[0] != url:
            if self._last is not None:
                self._last[1].close()
                self._last = None
            try:    # the page's own tags say what the file holds: the OME-XML of some of these files does not
                tif = tifffile.TiffFile(self._io.fetch(url), is_ome=False)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files only "
                                 "(macOS sidecars such as __MACOSX/._x.tif match a bare '*.tif')") from None
            try:
                size, whole = self._check(tif, url)
            except BaseException:
                tif.close()
                raise
            self._last = (url, tif, size, whole)
        return self._last[1].pages[0], self._last[2], self._last[3]

    def _check(self, tif: tifffile.TiffFile, url: str) -> tuple[Size, np.ndarray | None]:
        """The height and width of a file this snippet reads: one page of 8-bit RGB, 3 samples a pixel or 4. A
        picture of 4 samples is decoded whole and its fourth sample checked, unless the binding ignores it."""
        page = tif.pages[0]
        samples, bits = int(page.samplesperpixel), page.bitspersample
        said = (f"{len(tif.pages)} page{'s' if len(tif.pages) != 1 else ''}, the first of {page.imagelength}x"
                f"{page.imagewidth} (height x width) with {samples} sample{'s' if samples != 1 else ''} per pixel "
                f"of {bits} bits, {page.dtype}, photometric {getattr(page.photometric, 'name', page.photometric)}")
        if (len(tif.pages) != 1 or samples not in (3, 4) or int(page.photometric) != 2 or bits != 8
                or page.dtype is None or np.dtype(page.dtype) != DTYPE):
            raise ValueError(f"{url} holds {said}; this snippet reads files of one true-colour picture: one page "
                             "of 8-bit unsigned samples, photometric RGB, 3 samples per pixel or 4 (the fourth "
                             "alpha). Give urls that match such files")
        size = (int(page.imagelength), int(page.imagewidth))
        if samples == 3 or self._ignore_alpha:
            return size, None
        whole = _box(page, 0, size[0], 0, size[1])
        alpha = whole[:, :, 3]
        clear = alpha != 255
        if clear.any():
            extra = [int(e) for e in page.extrasamples]
            rows, cols = np.flatnonzero(clear.any(axis=1)), np.flatnonzero(clear.any(axis=0))
            raise ValueError(
                f"{url}: {int(clear.sum())} of the picture's {alpha.size} pixels ({clear.mean():.2%}) are not "
                f"opaque: its fourth sample (ExtraSamples: {EXTRA.get(extra[0], extra[0]) if extra else 'not stated'}"
                f") is {int(alpha[clear].min())}..{int(alpha[clear].max())} there ({int((alpha == 0).sum())} pixels "
                f"are 0), in rows {int(rows[0])}..{int(rows[-1])} and columns {int(cols[0])}..{int(cols[-1])} of "
                f"{size[0]}x{size[1]}, over stored colour samples {int(whole[:, :, :3][clear].min())}.."
                f"{int(whole[:, :, :3][clear].max())}. The fourth sample is left out only where it is 255 on every "
                "pixel of a picture: this snippet returns red, green and blue and has no way to say which pixels a "
                "file does not show. params.alpha: ignore reads the stored red, green and blue of every pixel as "
                "they are, whatever the fourth sample says")
        return size, whole


class _Planes:
    axes = "zcyx"               # z is there for one file too; c is red, green, blue
    dtype = DTYPE
    access = "plane"            # a region of a plane costs fetching its file, a deflated zip member, whole
    voxel_size_nm = None        # no file is read at open, and the files of one array need not share a pixel size

    def __init__(self, files: _Files, urls: list[str], size: Size, source: str):
        self._files, self._urls, self._source = files, urls, source
        self.shape: tuple[int, ...] = (len(urls), 3, *size)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        zs, cs, rows, cols = (np.atleast_1d(asked[a]) for a in self.axes)
        out = np.zeros((len(zs), len(cs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(zs.tolist()):
                page, size, whole = self._files.open(self._urls[k])
                if size != self.shape[2:]:
                    raise ValueError(
                        f"{self._urls[k]} is {size[0]}x{size[1]} (height x width), but {self._source} states "
                        f"{self.shape[2]}x{self.shape[3]} for it; an array has one shape and nothing is cropped or "
                        "filled. Give urls that leave the file out"
                        + ("" if self._source == "params.size" else ", or a table that states its size"))
                box = whole[y0:y1, x0:x1] if whole is not None else _box(page, y0, y1, x0, x1)
                out[i] = box[np.ix_(rows - y0, cols - x0, cs)].transpose(2, 0, 1)   # (samples, rows, columns)
        return out[tuple(0 if np.ndim(asked[a]) == 0 else slice(None) for a in self.axes)]


# -- open

def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _key_of(key: object) -> re.Pattern[str] | None:
    if key is None:
        return None
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
    try:
        rx = re.compile(key)
    except re.error as e:
        raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
    if not rx.groups:
        raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    return rx


def _members(urls: list[str], io: IO) -> list[tuple[str, str]]:
    """The files that the urls stand for, as (zip url, member path); a url that names or matches no member raises
    with the folders of the zip that hold TIFF files."""
    files: list[tuple[str, str]] = []
    for url in urls:
        zip_url, member = _split(url)
        if not member:
            raise ValueError(f"{url} names no zip member; an image url is `<zip url>::<member path or glob>`, e.g. "
                             "`<zip url>::raw_data/*/Bright_Field/*.tif` (fnmatch syntax, `*` also crosses `/`)")
        names = [name for name in io.list(zip_url) if not name.endswith("/")]
        matched = sorted(name for name in names if name == member or fnmatchcase(name, member))
        if not matched:
            raise ValueError(f"no member of {zip_url} matches {member!r}; {_folders_offer(names)}")
        files += [(zip_url, name) for name in matched]
    if len(set(files)) != len(files):
        twice = next(f for i, f in enumerate(files) if f in files[:i])
        raise ValueError(f"the urls name {twice[0]}::{twice[1]} twice; every file is one plane")
    return files


def _ordered(files: list[tuple[str, str]], rx: re.Pattern[str] | None) -> list[tuple[str, str]]:
    """The files in the order of their keys, digit runs comparing as numbers. A key is the member path, or what
    the groups of params.key capture from it; two files with one key raise."""
    by_key: dict[Key, tuple[str, str]] = {}
    for file in files:
        if rx is None:
            key: Key = (file[1],)
        else:
            m = rx.fullmatch(file[1])
            if m is None:
                paths = sorted({member for _, member in files})
                more = f", ... ({len(paths)} in all)" if len(paths) > LISTED else ""
                raise ValueError(f"params.key {rx.pattern!r} does not match the member path {file[1]!r}; it is "
                                 "matched against the whole path of every file, folders and extension included. "
                                 f"The paths the urls stand for: {', '.join(paths[:LISTED])}{more}")
            key = tuple(g or "" for g in m.groups())
        if key in by_key:
            other = by_key[key]
            raise ValueError(f"{other[0]}::{other[1]} and {file[0]}::{file[1]} have the same key {key}; "
                             + ("params.key must tell the files of one array apart: capture every part of the "
                                "path that names a picture, and leave out only what names its channel"
                                if rx is not None else "the key is the member path, the same in both zips: give "
                                "params.key, or one zip per array"))
        by_key[key] = file
    return [by_key[key] for key in sorted(by_key, key=_natural)]


def open_array(src: Source, io: IO) -> Array:
    size, alpha = src.params.get("size"), src.params.get("alpha")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v) for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if alpha is not None and alpha != "ignore":
        raise ValueError(f"params.alpha is 'ignore' or absent, got {alpha!r}: without it a fourth sample is left "
                         "out where it is 255 on every pixel of a picture and raises otherwise; with 'ignore' it is "
                         "left out whatever it holds")
    rx = _key_of(src.params.get("key"))
    tables = [url for url in src.urls if _is_table(url)]
    images = [url for url in src.urls if not _is_table(url)]
    if len(tables) > 1:
        raise ValueError(f"the urls name {len(tables)} tables ({', '.join(tables)}); one url whose name ends in "
                         ".csv states the sizes of the files")
    if not images:
        raise ValueError("no image urls: an image url is `<zip url>::<member path or glob>`; a url whose name ends "
                         "in .csv is the table of the files' sizes")
    files = _ordered(_members(images, io), rx)
    if not tables:
        if size is None:
            raise ValueError(
                "the height and width of the files are needed, and open reads no image: add the url of a table "
                "that states them (a CSV with the columns path, height and width, a row per image, e.g. `<zip "
                "url>::preprocessing_reports/raw_inventory.csv`), or give params.size [height, width], which is "
                f"then taken for all {len(files)} files and checked against each when it is read")
        plane, source = (size[0], size[1]), "params.size"
    else:
        table = _table(io, tables[0])
        lone = [f"{zip_url}::{member}" for zip_url, member in files if member not in table]
        if lone:
            raise ValueError(
                f"{len(lone)} of the {len(files)} files that the urls stand for have no row in the table "
                f"{tables[0]}, e.g. {', '.join(lone[:3])}. A row's path is a file's member path in the zip; the "
                f"table names {len(table)} images, e.g. {', '.join(_cut(n, 100) for n in list(table)[:3])}. Give "
                "urls that match the files it lists, or leave the table's url out and give params.size")
        stated = [table[member] for _, member in files]
        if size is None:
            if len(set(stated)) > 1:
                raise ValueError(
                    f"the {len(files)} files that the urls stand for are of {len(set(stated))} sizes, and an array "
                    f"has one shape: by the table {tables[0]} they are, as [height, width], "
                    f"{_sizes_offer(stated)}. Give params.size, one array per size")
            plane = stated[0]
        else:
            plane = (size[0], size[1])
            files = [file for file, s in zip(files, stated) if s == plane]
            if not files:
                raise ValueError(f"no file that the urls stand for is of params.size {list(plane)}: by the table "
                                 f"{tables[0]} they are, as [height, width], {_sizes_offer(stated)}")
        source = f"the table {tables[0]}"
    return _Planes(_Files(io, alpha == "ignore"), [f"{zip_url}::{member}" for zip_url, member in files], plane,
                   source)
