"""A YOLO segmentation set of grey PNG images in a zip: the images chosen by glob, one per z plane (`zyx`), or
(with `params.polygons`) the polygons of each image's label .txt rasterised on that image's grid.

A set can hold images of more than one size under names that no glob separates, while a CSV table in the same
zip says which image is which. `params.table` names that table, and with `name_column`, `column` and `value` the
array keeps only the images whose row holds `value` in `column`: the choice costs the table, not the images. A
raw array and its label array given the same urls and table params hold the same images in the same order.

The label file of `<dir>/images/<sub>/<stem>.png` is `<dir>/labels/<sub>/<stem>.txt` (the YOLO layout): one
polygon per line, `<class id> x1 y1 x2 y2 ...` with x and y as fractions of the image width and height.

Each image is one grey plane whatever PNG colour type it was saved with: a grey sample as stored, an RGB file's
samples as the one value they share (samples that differ raise, or `params.rgb` names the sample to read), a
fully opaque alpha sample left out.

`open_array` reads the zip's directory, the table and the first kept image's PNG header; `read` fetches and
decodes the files of the planes it is asked for and checks each against the first (height, width, bit depth).
"""
import csv
import struct
from pathlib import Path

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
RGB = {"red": 0, "green": 1, "blue": 2}
MODES = ("instance", "semantic")
TABLE_PARAMS = ("table", "name_column", "column", "value")
SHOWN = 30                  # entries of a list an error message shows before it is cut


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _some(items: list[str]) -> str:
    """The first SHOWN items for an error message, and how many there are when that cuts them."""
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    return _some([f"{folder} ({n} files)" for folder, n in sorted(count.items())])


def _header(head: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the first HEAD bytes of a PNG that this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind == 3:
        raise ValueError(f"{url}: a palette PNG ({depth} bit). Its pixels are indices into a colour table, not grey "
                         "values; this snippet reads grey and RGB PNGs, with or without alpha")
    if kind not in KINDS or depth not in (8, 16) or 0 in (height, width):
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG of {height}x{width}; "
                         "this snippet reads 8 and 16 bit files (the decoder rescales 1, 2 and 4 bit values to "
                         "0..255, so the stored values would be lost)")
    return height, width, depth, kind


def _start(io: IO, url: str) -> bytes:
    """The first HEAD bytes of the PNG at `url`. A PNG is one deflate stream that a region cannot be cut from, so
    the file is fetched whole: one request, and the dataset cache then holds it for the read of its plane."""
    with open(io.fetch(url), "rb") as fh:
        return fh.read(HEAD)


def _label_name(image: str) -> str:
    """`<dir>/labels/<sub>/<stem>.txt` for `<dir>/images/<sub>/<stem>.<ext>`: the last `images` folder of the path
    becomes `labels` (the rule Ultralytics uses), whether the split folder is above it or below it."""
    parts = image.split("/")
    if "images" not in parts[:-1]:
        raise ValueError(f"{image!r} is not under an images/ folder, so it has no labels/.../<stem>.txt beside it; "
                         "params.polygons reads the YOLO layout <dir>/images/<sub>/<stem>.png with "
                         "<dir>/labels/<sub>/<stem>.txt")
    parts[len(parts) - 2 - parts[-2::-1].index("images")] = "labels"
    parts[-1] = parts[-1].rpartition(".")[0] + ".txt"
    return "/".join(parts)


def _fill(xs: np.ndarray, ys: np.ndarray, shape: tuple[int, int]) -> tuple[int, int, np.ndarray]:
    """(y0, x0, mask) of the pixels whose centre the closed polygon encloses (even-odd rule); xs, ys in pixels,
    pixel (r, c) spanning [c, c + 1) x [r, r + 1). Each edge marks, in every row whose centre line it crosses, the
    first pixel whose centre is at or right of the crossing; a pixel is inside when an odd number of marks lie at
    or left of it. The work is the edges' rows plus the polygon's bounding box."""
    x0, y0 = min(int(np.floor(xs.min())), shape[1]), min(int(np.floor(ys.min())), shape[0])
    x1, y1 = min(int(np.ceil(xs.max())), shape[1]), min(int(np.ceil(ys.max())), shape[0])
    marks = np.zeros((y1 - y0, x1 - x0 + 1), np.int32)
    for xa, ya, xb, yb in zip(xs.tolist(), ys.tolist(), np.roll(xs, -1).tolist(), np.roll(ys, -1).tolist()):
        if ya == yb:
            continue
        low, high = min(ya, yb), max(ya, yb)
        rows = np.arange(max(int(np.ceil(low - 0.5)), y0), min(int(np.ceil(high - 0.5)), y1))  # low <= r + .5 < high
        if len(rows):
            cross = xa + (xb - xa) * (rows + 0.5 - ya) / (yb - ya)
            cols = np.clip(np.ceil(cross - 0.5).astype(np.int64), x0, x1) - x0
            marks[rows - y0, cols] += 1         # the rows of one edge are distinct, so no mark is lost
    return y0, x0, (np.cumsum(marks, axis=1)[:, :-1] & 1).astype(bool)


def _polygons(text: str, where: str, classes: list[str]) -> list[tuple[int, int, np.ndarray, np.ndarray]]:
    """The polygons of a YOLO label file as (line number, class id, x fractions, y fractions); blank lines are
    left out. A line that is not a polygon of a known class raises."""
    out: list[tuple[int, int, np.ndarray, np.ndarray]] = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if not fields[0].isdecimal() or int(fields[0]) >= len(classes):
            raise ValueError(f"{where} line {number}: class id {fields[0]!r} is not one of the ids 0.."
                             f"{len(classes) - 1} of params.classes {classes}")
        try:
            v = np.array([float(t) for t in fields[1:]])
        except ValueError:
            raise ValueError(f"{where} line {number}: not numbers after the class id: {line[:80]!r}") from None
        if len(v) < 6 or len(v) % 2:
            raise ValueError(f"{where} line {number}: {len(v)} numbers after the class id; a polygon is three or "
                             "more x y pairs (four numbers are a YOLO box, which this snippet does not read)")
        if not (np.isfinite(v).all() and v.min() >= 0 and v.max() <= 1):
            raise ValueError(f"{where} line {number}: coordinates outside [0, 1] ({v.min()}..{v.max()}); they must "
                             "be fractions of the image width and height")
        if number > 65535:
            raise ValueError(f"{where}: more than 65535 lines do not fit uint16 ids")
        out.append((number, int(fields[0]), v[0::2], v[1::2]))
    return out


class _Set:
    """One PNG, or the polygons of its label file, per z plane. The last plane made is kept, so the patches of one
    plane cost one decoding or one rasterisation."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution; YOLO label files carry no pixel size

    def __init__(self, io: IO, urls: list[str], labels: list[str | None] | None, rgb: str | None,
                 polygons: str | None, classes: list[str] | None, chosen: str):
        self._io, self._urls, self._labels, self._rgb = io, urls, labels, rgb
        self._polygons, self._classes, self._chosen = polygons, classes, chosen
        height, width, depth, _ = _header(_start(io, urls[0]), urls[0])
        self._depth = depth
        self.shape = (len(urls), height, width)
        self.dtype = np.dtype("uint16" if polygons or depth == 16 else "uint8")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._ids(k) if self._polygons else self._grey(k))
        return self._last[1]

    def _head(self, k: int, data: bytes | None = None) -> tuple[int, int, int, int]:
        """The PNG header of image k (from `data`, its bytes, when the caller holds them), which must have the
        height, width and bit depth of the array's first image."""
        url = self._urls[k]
        height, width, depth, kind = _header(_start(self._io, url) if data is None else data[:HEAD], url)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {self._urls[0]}; an "
                             f"array has one shape. {self._chosen}")
        if depth != self._depth:
            raise ValueError(f"{url} is a {depth} bit PNG, but the array's first file {self._urls[0]} is "
                             f"{self._depth} bit; the files of one array must have one bit depth. {self._chosen}")
        return height, width, depth, kind

    def _grey(self, k: int) -> np.ndarray:
        """Image k as its one grey plane (Y, X), checked against the first image and params.rgb."""
        url = self._urls[k]
        data = Path(self._io.fetch(url)).read_bytes()       # io checks a zip member's length and CRC
        height, width, depth, kind = self._head(k, data)
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        colours = 3 if kind in (2, 6) else 1
        samples = a.shape[2] if a.ndim == 3 else 1
        # an alpha sample follows the colours when the file stores one (colour types 4 and 6), and when it names a
        # transparent colour in a tRNS chunk: the decoder then makes the sample, 0 on the pixels of that colour
        if a.ndim not in (2, 3) or a.shape[:2] != (height, width) or a.dtype != self.dtype \
                or samples not in (colours, colours + 1):
            raise ValueError(f"{url}: a {depth} bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        a = a.reshape(height, width, samples)
        if samples > colours:
            clear = a[..., -1] != np.iinfo(self.dtype).max
            if clear.any():
                raise ValueError(f"{url}: {int(clear.sum())} of the {height * width} pixels are not opaque (alpha "
                                 f"{int(a[..., -1][clear].min())}..{int(a[..., -1][clear].max())}), so the picture "
                                 "is not its colour samples alone; this snippet leaves out an alpha sample only "
                                 f"when it is fully opaque. {self._chosen}")
        if colours == 3 and self._rgb is None:
            differ = (a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])
            if differ.any():
                y, x = (int(v[0]) for v in np.nonzero(differ))
                raise ValueError(
                    f"{url}: R, G and B differ on {int(differ.sum())} of the {height * width} pixels (first at y "
                    f"{y}, x {x}: {', '.join(str(int(v)) for v in a[y, x, :3])}), so this is not a grey picture "
                    f"saved as RGB. params.rgb {list(RGB)} reads that one sample of every RGB file. {self._chosen}")
        return np.ascontiguousarray(a[..., RGB[self._rgb] if colours == 3 and self._rgb else 0])

    def _ids(self, k: int) -> np.ndarray:
        """The polygons of image k's label file on its grid, uint16 (Y, X); 0 where there is none."""
        yx = self.shape[1:]
        out = np.zeros(yx, np.uint16)
        label = (self._labels or [])[k]
        if label is None:                                   # YOLO: an image without a label file is background
            return out
        polygons = _polygons(Path(self._io.fetch(label)).read_text("utf-8"), label, self._classes or [])
        if not polygons:                                    # an empty label file: background, whatever the grid
            return out
        self._head(k)       # the fractions are of THIS image's width and height: it must have the array's shape
        masks: list[tuple[int, int, int, int, np.ndarray]] = []     # (-pixels, value, y0, x0, mask)
        for number, class_id, xs, ys in polygons:
            y0, x0, mask = _fill(xs * yx[1], ys * yx[0], yx)
            masks.append((-int(mask.sum()), number if self._polygons == "instance" else class_id + 1, y0, x0, mask))
        for _, value, y0, x0, mask in sorted(masks, key=lambda m: m[:2]):   # largest first: the smaller is on top
            out[y0:y0 + mask.shape[0], x0:x0 + mask.shape[1]][mask] = value
        return out


def _rows(io: IO, container: str, table: str, name_column: str, column: str) -> dict[str, str]:
    """`column`'s cell by `name_column`'s cell, from the CSV member `table` of the zip `container`."""
    members = io.list(container)
    if table not in members:
        tables = sorted(n for n in members if n.lower().endswith((".csv", ".tsv", ".tab")))
        raise ValueError(f"params.table {table!r} is not a member of {container}; its CSV and TSV members are "
                         f"[{_some(tables)}] and its folders {_folders(members)}")
    text = Path(io.fetch(f"{container}::{table}")).read_text("utf-8-sig")
    rows = list(csv.reader(text.splitlines(), delimiter="\t" if table.lower().endswith((".tsv", ".tab")) else ","))
    columns = [c.strip() for c in rows[0]] if rows else []
    for param, wanted in (("name_column", name_column), ("column", column)):
        if columns.count(wanted) != 1:
            raise ValueError(f"params.{param} {wanted!r} is not one column of {container}::{table}; its columns "
                             f"are {columns}")
    i, j = columns.index(name_column), columns.index(column)
    cells: dict[str, str] = {}
    for row in rows[1:]:
        if len(row) <= max(i, j) or not row[i].strip():
            continue                                        # a short or nameless line names no image
        name, cell = row[i].strip(), row[j].strip()
        if cells.setdefault(name, cell) != cell:
            raise ValueError(f"{container}::{table} has two rows for {name!r} with different {column!r} cells "
                             f"({cells[name]!r} and {cell!r})")
    return cells


def _select(io: IO, urls: list[str], table: str, name_column: str, column: str, value: str) -> list[str]:
    """The urls whose image has `value` in `column` of its row in `table`. A row names an image by its member
    name, or by its file name alone."""
    cells: dict[str, dict[str, str]] = {}                   # per zip
    held: list[str | None] = []
    for url in urls:
        container, member = _split(url)
        if container not in cells:
            cells[container] = _rows(io, container, table, name_column, column)
        rows = cells[container]
        held.append(rows.get(member or "", rows.get((member or "").rpartition("/")[2])))
    missing = [u for u, cell in zip(urls, held) if cell is None]
    if missing:
        some = list(next(iter(cells.values())))[:3]
        raise ValueError(f"{len(missing)} of the {len(urls)} images the urls name have no row in {table!r} (column "
                         f"{name_column!r} holds neither their member name nor their file name; it holds e.g. "
                         f"{some}): {_some([_split(u)[1] or u for u in missing])}. Narrow the glob to the "
                         "images the table lists, or name the column that holds the file names")
    kept = [u for u, cell in zip(urls, held) if cell == value]
    if not kept:
        count: dict[str, int] = {}
        for cell in held:
            count[cell or ""] = count.get(cell or "", 0) + 1
        offered = [f"{cell!r} ({n} images)" for cell, n in sorted(count.items())]
        raise ValueError(f"params.value {value!r} is in column {column!r} of {table!r} for none of the {len(urls)} "
                         f"images the urls name; the column holds {_some(offered)}")
    return kept


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    rgb, polygons, classes = p.get("rgb"), p.get("polygons"), p.get("classes")
    given = [k for k in TABLE_PARAMS if p.get(k) is not None]
    if given and len(given) != len(TABLE_PARAMS):
        raise ValueError(f"params {list(TABLE_PARAMS)} go together (the CSV member, its column of image file names, "
                         f"the column to test and the value to keep); got only {given}")
    value = p.get("value")
    if given and not (all(isinstance(p[k], str) and p[k] for k in TABLE_PARAMS[:3])
                      and type(value) in (str, int)):
        raise ValueError("params.table, name_column and column must be strings and params.value a string or an "
                         f"integer, got {[p[k] for k in TABLE_PARAMS]!r}")
    if rgb not in (None, *RGB):
        raise ValueError(f"params.rgb must be one of {list(RGB)} (that sample of every RGB file is its plane) or "
                         f"absent (an RGB file whose samples differ raises), got {rgb!r}")
    if polygons is not None and polygons not in MODES:
        raise ValueError(f"params.polygons must be one of {MODES}, got {polygons!r}")
    if (polygons is None) != (classes is None) or (classes is not None and not (
            isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes))):
        raise ValueError("params.classes (the class names in YOLO id order, e.g. ['wound']) goes with "
                         f"params.polygons and only with it; got polygons {polygons!r}, classes {classes!r}")
    if polygons and rgb:
        raise ValueError("params.rgb is for the images; a label array (params.polygons) decodes none")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls: list[str] = []
    for url in src.urls:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise ValueError(f"{url}: a url names the PNG images inside a zip, '<zip url>::<member or glob>' such "
                             "as '<zip url>::set/images/*/*.png'")
        try:
            urls += io.expand(url)
        except ValueError as e:
            raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    others = [_split(u)[1] or u for u in urls if not u.lower().endswith(".png")]
    if others:
        raise ValueError(f"{len(others)} of the {len(urls)} files the urls name are not .png files: "
                         f"{_some(others)}; the urls name the images, also for a label array")
    chosen = "params.table, name_column, column and value keep the images that a CSV table in the zip marks " \
             "(e.g. the images of one size); give them to the array this one pairs with too"
    if given:
        urls = _select(io, urls, p["table"], p["name_column"], p["column"], str(value).strip())
        chosen = f"The planes are the images with {str(value).strip()!r} in column {p['column']!r} of " \
                 f"{p['table']!r}; that column does not separate this file from them"
    labels: list[str | None] | None = None
    if polygons:
        members = {c: set(io.list(c)) for c in {_split(u)[0] for u in urls}}
        names = [(_split(u)[0], _label_name(_split(u)[1] or "")) for u in urls]
        labels = [f"{c}::{n}" if n in members[c] else None for c, n in names]
        if not any(labels):
            raise ValueError(f"none of the {len(urls)} images has a label file (the first would be "
                             f"{names[0][1]!r}); the zip has {_folders(io.list(names[0][0]))}")
    return _Set(io, urls, labels, rgb, polygons, classes, chosen)
