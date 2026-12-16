"""Single-page grey TIFF files named by the rows of a CSV manifest, one file per z plane (`zyx`), divided into
arrays by the height and width the files' own headers give.

The one url is the manifest. `params.column` is the CSV column that holds each file's name and `params.files` the
file's path beside the manifest with `{name}` in it (`images/{name}.tif`), so no directory listing is needed. A
name is percent-encoded into the url, so it may hold `+`, spaces or any other character. `pattern` and `exclude`
choose rows by fnmatch pattern on the name. The selected rows are ordered by name.

An array has one shape and the files of such a folder differ in height and width, without a column that says so.
The snippet reads the header of every selected file at open (`params.measure` names smaller files of the same
size to read instead: a raw's masks) and then
- `size: [h, w]` takes the files of exactly that size: a plane is its file, nothing is added;
- `canvas: [H, W]` takes files that fit in it: a file's pixels sit unchanged at the top left of its plane, pixel
  (y, x) of the file at (y, x) of the plane, and the rest of the plane is 0. `larger_than: [h, w]` leaves out the
  files that fit in a smaller box and `oversize: skip` those that do not fit the canvas, so nested boxes divide
  the files into arrays with little fill;
- neither: the files must have one size, else the error lists the sizes there are.
Nothing is cropped or resampled.

`dtype` names the one integer dtype of the array when its files store different ones (label files saved partly
as uint16 and partly as int32): each file is converted with its values unchanged, and a value that dtype cannot
hold raises.

A header is read by range (`io.open`). A plane's file is staged whole with `io.fetch` and only the strips or
tiles that hold the rows asked for are decoded.
"""
import csv
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase, StringIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PLACEHOLDER = "{name}"
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
INTEGERS = ("int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64")
MEASURE_MAX = 5000      # the most files whose headers are read at open (a HEAD and a range request each)
HEADER_BUFFER = 1 << 16   # bytes read ahead in a file whose header is measured
SIZES_SHOWN = 60        # the most sizes an error lists


def _names(text: str, url: str, column: object) -> list[str]:
    """The cells of `column`, one per row, in the manifest's order."""
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    header = next(reader, None)
    if not header or len(set(header)) != len(header):
        raise ValueError(f"{url}: the first line must name the columns, each once; got {header!r}")
    if not isinstance(column, str) or column not in header:
        raise ValueError(f"params.column must be the manifest column that holds the file names, got {column!r}; "
                         f"the columns of {url} are {header}")
    at, names = header.index(column), []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        names.append(cells[at])
    return names


def _examples(names: list[str]) -> str:
    """How many names there are and a few of them, spread through their order, for an error."""
    ordered = sorted(set(names))
    shown = sorted({ordered[i * (len(ordered) - 1) // 5] for i in range(6)}) if ordered else []
    return f"{len(names)} rows, e.g. {shown}"


def _select(names: list[str], url: str, column: str, pattern: list[str], exclude: list[str]) -> list[str]:
    """The names that match a pattern and no exclude, ordered as strings."""
    chosen = [n for n in names if any(fnmatchcase(n, p) for p in pattern)]
    if not chosen:
        raise ValueError(f"{url}: no name in column {column!r} matches params.pattern {pattern}; it has "
                         f"{_examples(names)}")
    chosen = sorted(n for n in chosen if not any(fnmatchcase(n, p) for p in exclude))
    if not chosen:
        raise ValueError(f"{url}: params.exclude {exclude} leaves none of the rows params.pattern selects")
    if len(set(chosen)) != len(chosen):
        twice = [n for n, k in Counter(chosen).items() if k > 1]
        raise ValueError(f"{url}: column {column!r} names {len(twice)} selected files twice, e.g. {twice[:3]}")
    return chosen


def _file_url(folder: str, template: str, name: str, url: str, column: str) -> str:
    """The url of a row's file: the template with the name in it, below the manifest's folder, percent-encoded."""
    path = template.replace(PLACEHOLDER, name)
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts) or "\\" in path or any(ord(ch) < 32 or ord(ch) == 127
                                                                             for ch in path):
        raise ValueError(f"{url}: column {column!r} holds {name!r}, which gives the file path {path!r}; that is "
                         "not a path below the manifest's folder (no empty, '.' or '..' part, no backslash, no "
                         "control character)")
    return folder + "/".join("".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in part.encode("utf-8"))
                             for part in parts)


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The file's one grey page."""
    s = tif.series[0]
    if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX":
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series and "
                         f"{len(tif.pages)} pages; this snippet reads single-page grey (YX) files only")
    return tif.pages[0]


def _measure(io: IO, url: str) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) from the file's header, read by range: no pixel is decoded."""
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:      # a server without Content-Length: stage the whole file
        fh = open(io.fetch(url), "rb")
    if isinstance(fh, RawIOBase):
        fh = BufferedReader(fh, HEADER_BUFFER)      # tifffile reads a header in many small pieces
    with fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        return int(page.shape[0]), int(page.shape[1]), np.dtype(page.dtype)


def _rows(page: tifffile.TiffPage, fh: BinaryIO, lo: int, hi: int) -> np.ndarray:
    """Rows [lo, hi) of the page, decoding only the strips or tiles that hold them."""
    h, w = int(page.shape[0]), int(page.shape[1])
    if page.is_tiled:
        length, width = int(page.tilelength), int(page.tilewidth)
    else:
        length, width = min(int(page.rowsperstrip), h), w
    if length < 1 or width < 1:
        return np.asarray(page.asarray())[lo:hi]
    across = -(-w // width)
    if len(page.dataoffsets) != -(-h // length) * across or len(page.databytecounts) != len(page.dataoffsets):
        return np.asarray(page.asarray())[lo:hi]        # a layout this does not know: the whole page
    out = np.zeros((hi - lo, w), page.dtype)
    for i in range((lo // length) * across, ((hi - 1) // length + 1) * across):
        if not page.databytecounts[i]:
            continue                                    # a segment the file does not store reads as 0
        fh.seek(page.dataoffsets[i])
        segment, index, _ = page.decode(fh.read(page.databytecounts[i]), i, jpegtables=page.jpegtables)
        if segment is None:
            continue
        segment = np.asarray(segment).reshape(segment.shape[1], segment.shape[2])   # (depth 1, rows, columns, 1)
        y0, x0 = int(index[2]), int(index[3])
        top, bottom, right = max(y0, lo), min(y0 + segment.shape[0], hi, h), min(x0 + segment.shape[1], w)
        out[top - lo:bottom - lo, x0:right] = segment[top - y0:bottom - y0, :right - x0]
    return out


class _Planes:
    axes = "zyx"
    access = "plane"            # one file per z plane, staged whole
    voxel_size_nm = None        # the manifest has none, and the resolution tags of such files describe print size

    def __init__(self, io: IO, urls: list[str], plane: tuple[int, int], sizes: list[tuple[int, int]] | None,
                 dtype: np.dtype, convert: bool):
        self._io, self._urls, self._plane_shape, self._sizes = io, urls, plane, sizes
        self.dtype, self._convert = dtype, convert
        self.shape = (len(urls), *plane)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel], y, x)   # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0, *self._plane_shape), self.dtype)[:, y, x]
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region of plane k: file k at the top left of a plane of zeros."""
        H, W = self._plane_shape
        wanted = np.arange(H)[y]                    # the plane's rows asked for, as numpy indexes them
        if wanted.size == 0:
            return np.empty((0, W), self.dtype)[:, x]
        lo, hi = int(wanted.min()), int(wanted.max()) + 1
        url = self._urls[k]
        with tifffile.TiffFile(self._io.fetch(url)) as tif:
            page = _page(tif, url)
            h, w = int(page.shape[0]), int(page.shape[1])
            if self._sizes is not None and self._sizes[k] != (h, w):
                raise ValueError(f"{url}: the file is {h}x{w} (height x width), but {self._sizes[k][0]}x"
                                 f"{self._sizes[k][1]} was measured for its row at open (from params.measure's "
                                 "file, when that is given: the two files of a row must have one size)")
            if h > H or w > W:
                raise ValueError(f"{url}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                                 f"nothing is cropped, so the canvas must hold the largest file of the array (at "
                                 f"least [{max(h, H)}, {max(w, W)}] for this one), or oversize: skip leaves this "
                                 "file to another array")
            block = np.zeros((hi - lo, W), self.dtype)
            if lo < h:
                block[:min(hi, h) - lo, :w] = self._cast(_rows(page, tif.filehandle, lo, min(hi, h)), url)
        if not isinstance(y, slice):
            return block[0, x]
        return (block if y.step in (None, 1) else block[wanted - lo])[:, x]

    def _cast(self, a: np.ndarray, url: str) -> np.ndarray:
        """`a` in the array's dtype. With params.dtype every value is kept: one outside that dtype raises."""
        if a.dtype == self.dtype:
            return a
        if not self._convert:
            raise ValueError(f"{url}: dtype {a.dtype} differs from the array's {self.dtype}, the dtype of its "
                             f"first file ({self._urls[0]}); give params.dtype, one of {list(INTEGERS)}, to read "
                             "integer files of different dtypes as one, values unchanged")
        if a.dtype.kind not in "biu":
            raise ValueError(f"{url}: the file's dtype is {a.dtype}; params.dtype converts integer files only")
        if not np.can_cast(a.dtype, self.dtype) and a.size:     # the file's dtype reaches beyond the array's: look
            low, high, info = int(a.min()), int(a.max()), np.iinfo(self.dtype)
            if low < info.min or high > info.max:
                raise ValueError(f"{url}: {a.dtype} values {low}..{high} do not fit params.dtype {self.dtype.name} "
                                 f"({info.min}..{info.max}); name a dtype that holds every file's values")
        return a.astype(self.dtype)


def _sizes_text(shapes: list[tuple[int, int]]) -> str:
    """The sizes there are and how many files have each, most frequent first."""
    common = sorted(Counter(shapes).items(), key=lambda item: (-item[1], item[0]))
    text = ", ".join(f"{h}x{w} ({n})" for (h, w), n in common[:SIZES_SHOWN])
    if len(common) > SIZES_SHOWN:
        rest = [shape for shape, _ in common[SIZES_SHOWN:]]
        text += (f" and {len(rest)} more sizes ({sum(n for _, n in common[SIZES_SHOWN:])} files) of height "
                 f"{min(h for h, _ in rest)}..{max(h for h, _ in rest)} and width "
                 f"{min(w for _, w in rest)}..{max(w for _, w in rest)}")
    return text


def _patterns(value: object, what: str) -> list[str]:
    values = value if isinstance(value, list) else [value]
    if not values or not all(isinstance(v, str) and v for v in values):
        raise ValueError(f"params.{what} must be a file name pattern (fnmatch: * ? [seq]) or a list of them, e.g. "
                         f"'plate*', got {value!r}")
    return values


def _box(params: dict, key: str) -> tuple[int, int] | None:
    value = params.get(key)
    if value is None:
        return None
    ok = isinstance(value, list) and len(value) == 2 and all(
        isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)
    if not ok:
        raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def _template(value: object, key: str) -> str:
    """A path beside the manifest with one {name} in it."""
    if not (isinstance(value, str) and value.count(PLACEHOLDER) == 1 and not value.startswith("/")
            and "://" not in value):
        raise ValueError(f"params.{key} must be a file's path beside the manifest with {PLACEHOLDER} once in it, "
                         f"e.g. 'images/{PLACEHOLDER}.tif' (spelled as the path is, not percent-encoded; no "
                         f"leading '/', no scheme), got {value!r}")
    return value


def _fits(shape: tuple[int, int], box: tuple[int, int]) -> bool:
    return shape[0] <= box[0] and shape[1] <= box[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0]:
        raise ValueError(f"this snippet takes one plain url, the CSV manifest; got {list(src.urls)}")
    url = src.urls[0]
    template = _template(p.get("files", PLACEHOLDER), "files")
    measure = _template(p["measure"], "measure") if p.get("measure") is not None else template
    pattern = _patterns(p["pattern"], "pattern") if p.get("pattern") is not None else ["*"]
    exclude = _patterns(p["exclude"], "exclude") if p.get("exclude") is not None else []
    size, canvas, larger = _box(p, "size"), _box(p, "canvas"), _box(p, "larger_than")
    if p.get("oversize") not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' when given, got {p['oversize']!r}")
    skip = p.get("oversize") == "skip"
    if size is not None and (canvas is not None or larger is not None or skip):
        raise ValueError("params.size takes the files of exactly one size; canvas, larger_than and oversize "
                         "belong to an array of files of differing size and cannot be given with it")
    if skip and canvas is None:
        raise ValueError("params.oversize: skip leaves out the files that do not fit params.canvas, which is "
                         "not given")
    if canvas is not None and larger is not None and _fits(canvas, larger):
        raise ValueError(f"params.canvas {list(canvas)} fits in params.larger_than {list(larger)}, so no file "
                         "can be selected; larger_than is the smaller box")
    want = p.get("dtype")
    if want is not None and want not in INTEGERS:
        raise ValueError(f"params.dtype must be one of {list(INTEGERS)}, got {want!r}")
    count = p.get("count")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")

    names = _names(io.fetch(url).read_text(encoding="utf-8-sig"), url, p.get("column"))
    column = p["column"]
    chosen = _select(names, url, column, pattern, exclude)
    folder = url[:url.rindex("/") + 1]
    urls = [_file_url(folder, template, n, url, column) for n in chosen]

    # canvas alone trusts the binding: nothing is measured, and a file that does not fit raises when it is read
    sizes: list[tuple[int, int]] | None = None
    dtypes: list[np.dtype] | None = None
    if size is not None or canvas is None or larger is not None or skip or p.get("measure") is not None:
        if len(chosen) > MEASURE_MAX:
            raise ValueError(f"{url}: {len(chosen)} rows are selected and the header of each file would be read "
                             f"to find its size, which is done for at most {MEASURE_MAX} files. Select fewer "
                             "rows with params.pattern and params.exclude, or give params.canvas [height, width] "
                             "alone (no size, larger_than, oversize or measure): then nothing is measured and a "
                             "file that does not fit raises with its size when it is read")
        heads = [_measure(io, _file_url(folder, measure, n, url, column)) for n in chosen]
        sizes = [(h, w) for h, w, _ in heads]
        keep = [True] * len(chosen)
        if larger is not None:
            keep = [not _fits(s, larger) for s in sizes]
            if not any(keep):
                raise ValueError(f"{url}: every selected file fits in params.larger_than {list(larger)}; the "
                                 f"{len(sizes)} selected files have the sizes (height x width (files)) "
                                 f"{_sizes_text(sizes)}")
        left = [s for s, k in zip(sizes, keep) if k]
        if size is not None:
            keep = [s == size for s in sizes]
            if not any(keep):
                raise ValueError(f"{url}: no selected file is {size[0]}x{size[1]} (params.size, height x width); "
                                 f"the {len(sizes)} selected files have the sizes (height x width (files)) "
                                 f"{_sizes_text(sizes)}")
        elif canvas is not None:
            over = [s for s in left if not _fits(s, canvas)]
            if over and not skip:
                raise ValueError(f"{url}: {len(over)} of the {len(left)} selected files do not fit params.canvas "
                                 f"{canvas[0]}x{canvas[1]} (height x width): {_sizes_text(over)}. Nothing is "
                                 f"cropped: give a canvas that holds them ([{max(h for h, _ in left)}, "
                                 f"{max(w for _, w in left)}] holds all), or oversize: skip to leave them to "
                                 "another array (with larger_than this canvas)")
            keep = [k and _fits(s, canvas) for s, k in zip(sizes, keep)]
            if not any(keep):
                raise ValueError(f"{url}: no selected file fits params.canvas {canvas[0]}x{canvas[1]} (height x "
                                 f"width); the {len(left)} selected files have the sizes (height x width "
                                 f"(files)) {_sizes_text(left)}")
        elif len(set(left)) > 1:
            H, W = max(h for h, _ in left), max(w for _, w in left)
            fill = 1 - sum(h * w for h, w in left) / (len(left) * H * W)
            raise ValueError(f"{url}: the {len(left)} selected files have {len(set(left))} sizes (height x width "
                             f"(files)): {_sizes_text(left)}. An array has one shape. Give params.size [height, "
                             "width] for the files of one size (a plane is its file, nothing added), one array "
                             "per size; or params.canvas [height, width] for files of differing size (each at "
                             f"the top left of its plane, 0 beyond it): [{H}, {W}] holds them all and {fill:.0%} "
                             "of it would be fill, which larger_than and oversize: skip keep small by dividing "
                             "the files between nested canvases")
        else:
            size = left[0]
        urls = [u for u, k in zip(urls, keep) if k]
        sizes = [s for s, k in zip(sizes, keep) if k]
        if measure == template:
            dtypes = [d for (_, _, d), k in zip(heads, keep) if k]
    if count is not None and len(urls) != count:
        raise ValueError(f"{url}: {len(urls)} rows are selected, not params.count {count}: the manifest or its "
                         "files changed, or the binding is wrong")

    if dtypes is None:      # the array's own files were not measured
        dtype = np.dtype(want) if want is not None else _measure(io, urls[0])[2]
    elif want is not None:
        odd = [(u, d) for u, d in zip(urls, dtypes) if d.kind not in "biu"]
        if odd:
            raise ValueError(f"{odd[0][0]}: the file's dtype is {odd[0][1]} (as {len(odd)} of the {len(urls)} "
                             "selected files); params.dtype converts integer files only")
        dtype = np.dtype(want)
    else:
        found = Counter(str(d) for d in dtypes).most_common()
        if len(found) > 1:
            rare = next(u for u, d in zip(urls, dtypes) if str(d) == found[-1][0])
            raise ValueError(f"{url}: the {len(urls)} selected files store {len(found)} dtypes: "
                             + ", ".join(f"{d} ({n} file{'s' * (n != 1)})" for d, n in found)
                             + f", e.g. {rare} is {found[-1][0]}"
                             f". Give params.dtype, one of {list(INTEGERS)}, to read integer files as one dtype "
                             "with their values unchanged (a value it cannot hold raises when read)")
        dtype = dtypes[0]
    plane = size if size is not None else canvas
    assert plane is not None    # size, canvas, or the one size measured
    return _Planes(io, urls, plane, sizes, dtype, want is not None)
