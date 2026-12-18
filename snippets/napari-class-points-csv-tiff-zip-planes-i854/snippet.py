"""The points of one napari points table (CSV with the header `index,axis-0,axis-1,axis-2,<feature columns>`) that
annotates a stack of single-page TIFF members of a zip, one member per plane, drawn as a class label on that
stack's grid: 0 background and, at each point's pixel, the 1-based position of the point's class in
`params.classes`.

The url is the table. `params.images` are the urls of the picture array as its binding lists them
(`<zip url>::<member or glob>`) and `params.key` the regular expression that takes each member's number from its
name; the planes are ordered by that number, as tiff-zip-staged-glob-krokicki-53 orders them with the same key,
so plane k of the label lies on plane k of that array.

axis-0 of the table is the NUMBER of the picture (`12.0` is the member whose key is 12), axis-1 the row (y) and
axis-2 the column (x) of the point in napari data coordinates, where a whole number is the centre of a pixel: a
point marks the pixel floor(coordinate + 0.5). How that was settled on the pixels is in the README.

`open_array` reads the table, the zip's directory and one picture (the first in plane order, for the height and
width every plane has: its IFD lies behind its pixels in a deflated member, so the header costs the member). No
pixel is decoded. `read` draws the points of the region it is asked for from the table held in memory.
"""
import csv
import re
from fnmatch import fnmatchcase
from io import BytesIO
from zipfile import BadZipFile, ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

DTYPE = np.dtype("uint8")       # a class id: 1 .. len(classes), 0 background
MAX_CLASSES = 255
GLOB_CHARS = "*?["
AXIS = re.compile(r"axis-(\d+)$")
SHOWN = 12                      # names, values or numbers an error quotes of a longer list
Region = dict[str, int | slice]


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many more there are."""
    return f"{items}" if len(items) <= limit else f"{items[:limit]} and {len(items) - limit} more"


def _whole(io: IO, url: str) -> bytes:
    """The bytes of a plain url or of a zip member: by range, or staged whole where ranges will not do (a deflated
    member)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        fh = io.fetch(url).open("rb")
    with fh:
        return fh.read()


# ---------------------------------------------------------------------------------------------------------------
# the pictures: which members, in which order, and the size of a plane

def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob) of `<zip url>::<member or glob>`; the "::" is looked for in the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"params.images: expected <zip url>::<member or glob>, got {url!r}; give the urls of the "
                         "picture array exactly as its binding lists them, e.g. <zip url>::Replicate 1/IMG_20x_*.tif")
    return url[:i], url[i + 2:]


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _offer(files: list[str]) -> str:
    """What a zip holds, for an error: per folder the number of file members and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(files):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(map(repr, v[:4])) + (", ..." if len(v) > 4 else "")
             for k, v in sorted(folders.items())[:SHOWN]]
    return f"its {len(files)} file members: " + "; ".join(parts) + \
        (f"; and {len(folders) - SHOWN} more folders" if len(folders) > SHOWN else "")


def _members(io: IO, zip_url: str) -> list[str]:
    """The file members of the zip, from its directory: a tail read by range, or, from a server that ignores Range,
    the zip staged whole (the file the picture array's reader stages)."""
    try:
        try:
            names = list(io.list(zip_url))
        except NeedsFetch:
            with ZipFile(io.fetch(zip_url)) as zf:
                names = zf.namelist()
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not a zip file ({e}); params.images names the zip that holds the pictures "
                         "the table's points are on") from None
    return [n for n in dict.fromkeys(names) if not n.endswith("/")]


def _pictures(io: IO, images: list[str], key: str | None) -> tuple[str, list[tuple[int, str]]]:
    """(zip url, [(number, member name)] in plane order) of the members `images` name: chosen as
    tiff-zip-staged-glob-krokicki-53 chooses them (a plain member name, or an fnmatch glob whose `*` crosses `/`,
    AppleDouble copies passed over) and ordered by the number `key` captures from each name."""
    wanted: dict[str, list[str]] = {}
    for url in images:
        zip_url, member = _split(url)
        wanted.setdefault(zip_url, []).append(member)
    if len(wanted) != 1:
        raise ValueError(f"params.images name {len(wanted)} zips ({_some(list(wanted), 4)}); the table counts the "
                         "pictures of one stack, so the pictures are the members of one zip. A second zip is "
                         "another array, with a table of its own")
    (zip_url, patterns), = wanted.items()
    files = _members(io, zip_url)
    present = set(files)
    names: dict[str, None] = {}
    for pattern in patterns:
        if any(ch in pattern for ch in GLOB_CHARS):
            matched = [n for n in files if fnmatchcase(n, pattern) and not _sidecar(n)]
        else:
            matched = [pattern] if pattern in present else []
        if not matched:
            raise ValueError(f"{zip_url}: no member matches {pattern!r} (params.images); {_offer(files)}")
        names.update(dict.fromkeys(matched))
    chosen = sorted(names)
    if key is None:
        raise ValueError("params.key is needed: a regular expression (Python re) searched in each picture's member "
                         "name whose one group captures the picture's number, the number the table's axis-0 column "
                         r"holds, e.g. IMG_20x_(\d+)\.tif$ for 'Replicate 1/IMG_20x_12.tif'. Give the picture "
                         f"array's key. params.images choose {len(chosen)} members of {zip_url}: {_some(chosen)}")
    try:
        expression = re.compile(key)
    except re.error as e:
        raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
    if expression.groups > 1:
        raise ValueError(f"params.key {key!r} has {expression.groups} groups; a picture's number is what its one "
                         "group matches (the whole match without a group), write the others as (?:...)")
    numbered: dict[int, str] = {}
    for name in chosen:
        m = expression.search(name)
        k = m.group(1 if expression.groups else 0) if m is not None else None
        if not (k and k.isascii() and k.isdigit()):
            got = "no key" if not k else f"the key {k!r}, which is not a whole number"
            raise ValueError(f"{zip_url}: params.key {key!r} gives the member {name!r} {got}. The table names a "
                             "picture by its number (axis-0), so the key must capture the digits of that number "
                             f"from every chosen member's name; params.images choose {_some(chosen)}")
        if int(k) in numbered:
            raise ValueError(f"{zip_url}: {numbered[int(k)]!r} and {name!r} both have the number {int(k)} "
                             f"(params.key {key!r}); a number names one picture. Narrow the glob of params.images "
                             "to one folder, or set params.key to an expression that tells them apart")
        numbered[int(k)] = name
    return zip_url, sorted(numbered.items())


def _plane_size(io: IO, zip_url: str, name: str) -> tuple[int, int]:
    """(height, width) of one picture, from its TIFF tags; its pixels are not decoded."""
    where = f"{zip_url}::{name}"
    try:
        data = _whole(io, where)
    except NeedsFetch:                  # a server that ignores Range: the member from the zip staged whole
        with ZipFile(io.fetch(zip_url)) as zf:
            data = zf.read(name)
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            pages = len(tif.pages)
            page = tif.pages[0]
            height, width = int(page.imagelength), int(page.imagewidth)
    except (tifffile.TiffFileError, IndexError) as e:
        raise ValueError(f"{where} is not a TIFF file ({e}); params.images choose the pictures the table's points "
                         f"are on. Its first bytes: {data[:8]!r}") from None
    if pages != 1:
        raise ValueError(f"{where} has {pages} pages; a picture is a TIFF of one page, one member per plane (the "
                         "table's axis-0 is the member's number, not a page)")
    return height, width


# ---------------------------------------------------------------------------------------------------------------
# the table

def _table(io: IO, url: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The table's column names and its rows as (line number in the file, fields); blank lines are passed over."""
    data = _whole(io, url)
    if b"\0" in data[:4096] or data[:4] in (b"PK\x03\x04", b"II*\x00", b"MM\x00*", b"\x89PNG"):
        raise ValueError(f"{url}: binary data (first bytes {data[:8]!r}), not a text table; the url of this label "
                         "is the napari points table (CSV), and the zip of the pictures goes in params.images")
    reader = csv.reader(data.decode("utf-8-sig", errors="replace").splitlines())
    rows = [(n, [f.strip() for f in fields]) for n, fields in enumerate(reader, 1) if any(f.strip() for f in fields)]
    if not rows:
        raise ValueError(f"{url}: the table is empty, without the header line that names its columns")
    (line, columns), rows = rows[0], rows[1:]
    axes = sorted(int(m.group(1)) for c in columns if (m := AXIS.match(c)))
    if axes != [0, 1, 2] or len(set(columns)) != len(columns):
        raise ValueError(f"{url}: line {line} names the columns {_some(columns)}; a napari points table of a stack "
                         "of pictures has exactly the coordinate columns axis-0 (the picture), axis-1 (the row, y) "
                         "and axis-2 (the column, x), comma-separated, each name once. A table of two axes "
                         "annotates one picture and one of four a stack of volumes; neither is read here")
    short = next(((n, f) for n, f in rows if len(f) != len(columns)), None)
    if short is not None:
        raise ValueError(f"{url}: line {short[0]} has {len(short[1])} fields and the header {len(columns)} "
                         f"({_some(columns)}): {_some(short[1])}")
    return columns, rows


def _numbers(cells: list[str]) -> np.ndarray:
    """The cells of a column as numbers, nan where a cell is none."""
    out = np.full(len(cells), np.nan)
    for i, cell in enumerate(cells):
        try:
            out[i] = float(cell)
        except ValueError:
            pass
    return out


def _counts(values: list[str]) -> str:
    """The different values of a column with their row counts, in the order the table first has them."""
    counts: dict[str, int] = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    shown = [f"{v[:60]!r} ({n} rows)" for v, n in list(counts.items())[:SHOWN]]
    return ", ".join(shown) + (f" and {len(counts) - SHOWN} more values" if len(counts) > SHOWN else "")


def _features(columns: list[str], rows: list[tuple[int, list[str]]]) -> str:
    """The columns a class can be read from (every one but index and the axes) with what each holds."""
    names = [c for c in columns if c != "index" and not AXIS.match(c)]
    if not names:
        return f"the table has no column but {columns}: its points carry no class, and this snippet paints classes"
    return "the table's feature columns: " + "; ".join(
        f"{c!r} holds {_counts([f[columns.index(c)] for _, f in rows])}" for c in names[:SHOWN])


# ---------------------------------------------------------------------------------------------------------------
# the label

class _Points:
    """One picture per z plane: each point of the table marks one pixel of its picture's plane with its class."""

    access = "plane"            # one picture per plane; any region is drawn from the table held in memory
    voxel_size_nm = None        # the table states no pixel size
    dtype = DTYPE

    def __init__(self, io: IO, table: str, p: dict):
        zip_url, pictures = _pictures(io, p["images"], p["key"])
        columns, rows = _table(io, table)
        offer = _features(columns, rows)
        if p["class_column"] is None:
            raise ValueError(f"{table}: params.class_column is needed, the name of the column that holds a point's "
                             f"class as text; {offer}")
        if p["class_column"] not in columns or p["class_column"] == "index" or AXIS.match(p["class_column"]):
            raise ValueError(f"{table}: params.class_column {p['class_column']!r} is not a feature column of the "
                             f"table; {offer}")
        names = [f[columns.index(p["class_column"])] for _, f in rows]
        found = list(dict.fromkeys(names))
        lacking = [c for c in found if c not in (p["classes"] or [])]
        if p["classes"] is None or lacking:
            said = "is needed" if p["classes"] is None else f"is {p['classes']}, which lacks {_some(lacking)}"
            raise ValueError(f"{table}: params.classes {said}. It lists the values of the column "
                             f"{p['class_column']!r}, each once, in the order of their ids: a point's pixel holds "
                             "the 1-based position of its class in the list. The column holds "
                             f"{_counts(names)}; a table with a value the list lacks is refused, so that no row is "
                             "dropped or given another class unseen (a class the list has and the table lacks "
                             "keeps its id, and no pixel holds it)")
        class_id = {c: i for i, c in enumerate(p["classes"], 1)}

        lines = np.array([n for n, _ in rows], dtype=np.int64)
        coords = np.stack([_numbers([f[columns.index(f"axis-{a}")] for _, f in rows]) for a in range(3)], axis=1) \
            if rows else np.zeros((0, 3))
        bad = np.flatnonzero(~np.isfinite(coords).all(axis=1) | (coords[:, 0] != np.floor(coords[:, 0])))
        if len(bad):
            n, f = rows[int(bad[0])]
            raise ValueError(f"{table}: line {n} is {_some(f)}; axis-0 must be a whole number (the picture's "
                             f"number) and axis-1 and axis-2 numbers ({len(bad)} of the {len(rows)} rows are not)")

        # axis-0 is the picture's number: the plane is the position of that number among the pictures' numbers
        numbers = np.array([n for n, _ in pictures], dtype=np.int64)
        which = coords[:, 0].astype(np.int64)
        plane = np.searchsorted(numbers, which).clip(0, len(numbers) - 1)
        in_table, have = sorted(set(which.tolist())), set(numbers.tolist())
        unknown = [v for v in in_table if v not in have]
        bare = [n for n in numbers.tolist() if n not in set(in_table)]
        if unknown or bare:
            raise ValueError(
                f"{table}: the table's axis-0 and the pictures' numbers do not name the same pictures. axis-0 takes "
                f"{len(in_table)} values, {_some(in_table)}; params.images and params.key give {len(pictures)} "
                f"pictures of {zip_url} with the numbers {_some(numbers.tolist())} (e.g. {pictures[0][1]!r} is "
                f"{pictures[0][0]}). {len(unknown)} values of axis-0 have no picture: {_some(unknown)}; "
                f"{len(bare)} pictures have no row: {_some(bare)}. A row is the picture's whose "
                "number, as params.key captures it from the member's name, its axis-0 holds. Bind the pictures the "
                "table annotates (all of them, and the same ones as the picture array), with the key that "
                "captures their number")

        height, width = _plane_size(io, zip_url, pictures[0][1])
        last = np.array([height - 1, width - 1])
        rc = np.floor(coords[:, 1:] + 0.5).astype(np.int64)     # a whole coordinate is the centre of a pixel
        beyond = np.maximum(np.maximum(-rc, rc - last), 0).max(axis=1) if len(rc) else np.zeros(0, np.int64)
        outside = np.flatnonzero(beyond > 0)
        if len(outside):
            far = int(beyond.max())
            j = int(outside[np.argmax(beyond[outside])])
            hist = ", ".join(f"{int((beyond == d).sum())} by {d}" for d in sorted(set(beyond[outside].tolist())))
            seen = (f"{len(outside)} of the {len(rows)} points lie outside their {height} x {width} picture (rows "
                    f"by columns), in pixels past the nearest edge pixel: {hist}; the farthest is line "
                    f"{int(lines[j])} (axis-0 {int(which[j])}, axis-1 {coords[j, 1]:g}, axis-2 {coords[j, 2]:g}). "
                    f"axis-1 (y) runs {coords[:, 1].min():g}..{coords[:, 1].max():g} and axis-2 (x) "
                    f"{coords[:, 2].min():g}..{coords[:, 2].max():g}, and a point is at the pixel (row, column) = "
                    "(floor(axis-1 + 0.5), floor(axis-2 + 0.5))")
            if p["outside"] == "error":
                raise ValueError(f"{table}: {seen}. params.outside says what becomes of them: 'clip' marks such a "
                                 "point on the edge pixel nearest to it (an object cut by the edge, clicked just "
                                 "off the picture), 'drop' leaves it out. Both take params.margin, the largest "
                                 f"number of pixels past an edge that is accepted ({far} takes all of these); a "
                                 "table whose points lie far outside is on another grid, and is not read")
            if far > p["margin"]:
                within = int((beyond[outside] <= p["margin"]).sum())
                raise ValueError(f"{table}: {seen}. params.margin {p['margin']} accepts {within} of them; {far} "
                                 "takes all. A table whose points lie far outside is on another grid, and is not "
                                 "read")
            if p["outside"] == "clip":
                rc = np.clip(rc, 0, last)
        keep = np.ones(len(rows), bool) if p["outside"] != "drop" else beyond == 0
        ids = np.array([class_id[c] for c in names], dtype=np.int64)

        self._points: list[tuple[np.ndarray, np.ndarray]] = []      # per plane: pixels (n, 2) as (row, column), ids
        for k in range(len(pictures)):
            rows_k = np.flatnonzero((plane == k) & keep)
            pixel = rc[rows_k, 0] * width + rc[rows_k, 1]
            order = np.argsort(pixel, kind="stable")
            pixel, rows_k = pixel[order], rows_k[order]
            first = np.flatnonzero(np.diff(pixel, prepend=-1) != 0)          # the first row of each marked pixel
            clash = np.flatnonzero((np.diff(pixel) == 0) & (np.diff(ids[rows_k]) != 0))
            if len(clash):
                a, b = int(rows_k[clash[0]]), int(rows_k[clash[0] + 1])
                raise ValueError(f"{table}: lines {int(lines[a])} and {int(lines[b])} mark the same pixel (row "
                                 f"{int(rc[a, 0])}, column {int(rc[a, 1])}) of picture {pictures[k][0]} with the "
                                 f"classes {names[a]!r} and {names[b]!r}; a pixel holds one class, and this snippet "
                                 f"does not choose between two ({len(clash)} such pairs on this picture)")
            self._points.append((rc[rows_k[first]], ids[rows_k[first]].astype(DTYPE)))
        # one picture has no z axis, as the picture array's reader has it
        self.axes = ("z" if len(pictures) > 1 else "") + "yx"
        self.shape = ((len(pictures),) if len(pictures) > 1 else ()) + (height, width)

    def read(self, region: Region) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        sel = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        z, y, x = sel.get("z", np.array(0)), sel["y"], sel["x"]
        planes, rows, cols = z.ravel(), y.ravel(), x.ravel()
        out = np.zeros((planes.size, rows.size, cols.size), DTYPE)
        if rows.size and cols.size:
            r0, r1, c0, c1 = int(rows.min()), int(rows.max()), int(cols.min()), int(cols.max())
            for i, k in enumerate(planes.tolist()):
                rc, ids = self._points[k]
                inside = (rc[:, 0] >= r0) & (rc[:, 0] <= r1) & (rc[:, 1] >= c0) & (rc[:, 1] <= c1)
                if inside.any():        # only the box the region spans is drawn
                    box = np.zeros((r1 - r0 + 1, c1 - c0 + 1), DTYPE)
                    box[rc[inside, 0] - r0, rc[inside, 1] - c0] = ids[inside]
                    out[i] = box[np.ix_(rows - r0, cols - c0)]
        return out.reshape(z.shape + y.shape + x.shape)


def _text(p: dict, name: str, what: str) -> str | None:
    value = p.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"params.{name} must be {what}, got {value!r}")
    return value.strip()


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images, classes, outside, margin = p.get("images"), p.get("classes"), p.get("outside"), p.get("margin")
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images is needed: the list of the urls of the pictures the table's points are on, "
                         "exactly as the picture array's binding lists them under urls (<zip url>::<member or "
                         f"glob>, e.g. <zip url>::Replicate 1/IMG_20x_*.tif); the url of this label is the table. "
                         f"Got {images!r}")
    if classes is not None:
        if not isinstance(classes, list) or not classes or not all(
                isinstance(c, (str, int)) and not isinstance(c, bool) and str(c).strip() for c in classes):
            raise ValueError("params.classes must be a list of the class column's values (text or whole numbers), "
                             f"in the order of their ids, got {classes!r}")
        classes = [str(c).strip() for c in classes]
        if len(set(classes)) != len(classes) or len(classes) > MAX_CLASSES:
            raise ValueError(f"params.classes must name each class once, and at most {MAX_CLASSES} of them (the "
                             f"label is {DTYPE.name}), got {_some(classes)}")
    if outside is None:
        outside = "error"
    if not isinstance(outside, str) or outside not in ("error", "clip", "drop"):
        raise ValueError(f"params.outside must be one of ['error', 'clip', 'drop'] (default 'error'), got "
                         f"{outside!r}: a point outside its picture raises, is marked on the edge pixel nearest "
                         "to it, or is left out")
    if outside == "error" and margin is not None:
        raise ValueError(f"params.margin {margin!r} is set without params.outside: it is the reach of 'clip' and "
                         "'drop'; say which of the two is meant")
    if outside != "error" and (isinstance(margin, bool) or not isinstance(margin, int) or margin < 1):
        raise ValueError(f"params.outside {outside!r} needs params.margin, a whole number of pixels from 1: the "
                         f"farthest past an edge of its picture that a point may lie and still be "
                         f"{'clipped' if outside == 'clip' else 'dropped'}; a point farther out raises. Got "
                         f"{margin!r}. Without outside and margin the error counts the points outside by distance")
    params = {
        "images": images, "classes": classes, "outside": outside, "margin": margin,
        "key": _text(p, "key", "a regular expression whose one group captures a picture's number"),
        "class_column": _text(p, "class_column", "the name of a column"),
    }
    tables = [u for url in src.urls for u in io.expand(url)]
    if len(tables) != 1:
        raise ValueError(f"the urls of this label must be the one napari points table of the stack, got "
                         f"{len(tables)}: {_some(tables, 4)}; the pictures go in params.images, and a second table "
                         "is a second label")
    return _Points(io, tables[0], params)
