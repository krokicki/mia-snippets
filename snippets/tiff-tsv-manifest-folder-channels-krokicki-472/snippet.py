"""Single-page TIFF files named by the rows of a TSV (or CSV) manifest, one folder per z plane and one file of the
folder per channel: `czyx`.

The one url is the manifest. `params.column` is the column that holds each file's path below the manifest's folder
(`normal/NCL0101/HH.tif`), so no directory is listed. `where`, `pattern` and `exclude` choose rows. Of a selected
path, everything before the last `/` is its folder and the file's name without `.tif` its channel. The folders,
sorted, are the z planes; the channel names, sorted (or as `params.channels` gives them), are c. Every folder must
hold the same names: one that does not raises at open, with what it lacks.

A plane is one file, read whole with `io.fetch`. Files that hold several samples per pixel (RGB, RGBA) give one of
them, `params.sample`, because c is taken by the files. Every file must have the first file's height, width, dtype
and samples, or its read raises naming it. `open_array` stages the manifest and one file, and reads that file's
header only.
"""
import csv
import re
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")       # characters that stand for themselves in a url path
EXTENSION = re.compile(r"\.tiff?", re.IGNORECASE)
DELIMITERS = {"tab": "\t", "comma": ","}
SHOWN = 5                                       # folders, or values, an error spells out before it counts the rest

Layout = tuple[str, tuple[int, ...], str, str, tuple[str, ...]]
Folders = dict[str, dict[str, tuple[str, list[int]]]]   # {folder: {channel: (the file's path, the lines that name it)}}


def _some(items: list[str]) -> str:
    """The first few of `items`, and how many more there are."""
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _table(text: str, url: str, delimiter: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The manifest's column names and its rows as (line number, cells); a row that has not the header's number of
    cells raises."""
    if delimiter == "\t":       # a TSV has no quoting: a cell is what stands between two tabs
        reader = csv.reader(StringIO(text, newline=""), delimiter="\t", quoting=csv.QUOTE_NONE, strict=True)
    else:
        reader = csv.reader(StringIO(text, newline=""), strict=True)
    header = next(reader, None)
    if not header or len(set(header)) != len(header):
        raise ValueError(f"{url}: the first line must name the columns, each once; got {header!r}")
    rows = []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        rows.append((reader.line_num, cells))
    return header, rows


def _split(path: str, url: str, column: str, line: int) -> tuple[str, str]:
    """(folder, channel) of a manifest path: `normal/NCL0101/HH.tif` is channel `HH` of folder `normal/NCL0101`."""
    parts = path.split("/")
    if not all(SEGMENT.fullmatch(part) and part not in (".", "..") for part in parts):
        raise ValueError(f"{url}: line {line}, column {column!r} holds {path!r}; a file's path may hold letters, "
                         "digits, ._~- and '/' between its folders only, and no '..' (this snippet does not "
                         "percent-encode, and reads below the manifest's folder only)")
    stem, dot, extension = parts[-1].rpartition(".")
    if not stem or not EXTENSION.fullmatch(dot + extension):
        raise ValueError(f"{url}: line {line}, column {column!r} holds {path!r}, which is no .tif or .tiff file; "
                         "this snippet reads TIFF files, so leave other rows out with params.where, pattern or "
                         "exclude")
    return "/".join(parts[:-1]), stem


def _select(header: list[str], rows: list[tuple[int, list[str]]], url: str, column: str | None,
            where: dict[str, list[str]], pattern: list[str], exclude: list[str]) -> Folders:
    """The selected rows by folder and channel. A path that several rows name is one file."""
    first = dict(zip(header, rows[0][1])) if rows else {}
    offers = f"the manifest's columns are {header}" + (f", and its first row is {first}" if first else "")
    if column is None:
        raise ValueError(f"{url}: params.column is needed, the column that holds each file's path; {offers}")
    for c in [column, *where]:
        if c not in header:
            hint = ""
            if len(header) == 1 and any(d in header[0] for d in DELIMITERS.values()):
                hint = " (one column: is params.delimiter right? it is 'tab' unless given, 'comma' for a CSV)"
            raise ValueError(f"{url}: no column {c!r}; {offers}{hint}")
    at = {c: header.index(c) for c in [column, *where]}
    folders: Folders = {}
    for line, cells in rows:
        path = cells[at[column]]
        if any(cells[at[c]] not in values for c, values in where.items()):
            continue
        if pattern and not any(fnmatchcase(path, p) for p in pattern):
            continue
        if any(fnmatchcase(path, p) for p in exclude):
            continue
        folder, channel = _split(path, url, column, line)
        known = folders.setdefault(folder, {}).setdefault(channel, (path, []))
        if known[0] != path:
            raise ValueError(f"{url}: lines {known[1][0]} and {line} name two files, {known[0]!r} and {path!r}, "
                             f"that would both be channel {channel!r} of one plane; leave one out with "
                             "params.exclude")
        known[1].append(line)
    if not folders:
        said = []
        for c, values in where.items():
            found = sorted({cells[at[c]] for _, cells in rows})
            said.append(f"column {c!r} holds {_some([repr(v) for v in found])}, params.where asks for {values}")
        raise ValueError(f"{url}: no row is selected by params.where, pattern and exclude; the manifest has "
                         f"{len(rows)} rows" + "".join(f"; {s}" for s in said) + f"; its first path is "
                         f"{first.get(column)!r}")
    return folders


def _channels(folders: Folders, url: str, wanted: list[str] | None) -> list[str]:
    """The channel names in c order: `wanted`, or the names most folders hold, sorted. A folder that holds other
    names raises."""
    if wanted is None:
        sets: dict[tuple[str, ...], int] = {}
        for files in folders.values():
            key = tuple(sorted(files))
            sets[key] = sets.get(key, 0) + 1
        names = list(max(sets, key=lambda key: sets[key]))      # the first of the most frequent
        expected = f"the {len(names)} names the other folders hold ({', '.join(names)})"
    else:
        names = wanted
        expected = f"params.channels ({', '.join(names)})"
    odd = []
    for folder in sorted(folders):
        files = folders[folder]
        lacks, extra = [n for n in names if n not in files], sorted(set(files) - set(names))
        if lacks or extra:
            twice = [f"{path} on lines {', '.join(map(str, lines))}" for path, lines in sorted(files.values())
                     if len(lines) > 1]
            odd.append(f"{folder!r}" + (f" lacks {lacks}" if lacks else "") + (f" has {extra} besides" if extra else "")
                       + (f" (the manifest names {'; '.join(twice)})" if twice else ""))
    if odd:
        raise ValueError(f"{url}: {len(odd)} of the {len(folders)} selected folders do not hold exactly {expected}: "
                         f"{_some(odd)}. An array has one set of channels: leave such a folder out with "
                         "params.exclude ('<folder>/*') and bind it as an array of its own with params.pattern, or "
                         "leave a file that is no channel out of every folder with params.exclude")
    return names


def _page(tif: tifffile.TiffFile, url: str) -> tuple[tifffile.TiffPage, Layout]:
    """The file's one page and what must be the same in every file of the array."""
    page = tif.pages.first
    if len(tif.pages) != 1 or len(tif.series) != 1 or page.axes not in ("YX", "YXS"):
        raise ValueError(f"{url}: tifffile axes {tif.series[0].axes!r} {tuple(tif.series[0].shape)} in "
                         f"{len(tif.series)} series and {len(tif.pages)} pages; this snippet reads single-page files "
                         "with axes YX, or YXS with the samples stored together")
    extra = tuple(e.name for e in page.extrasamples)
    return page, (page.axes, tuple(int(n) for n in page.shape), str(page.dtype), page.photometric.name, extra)


def _said(layout: Layout) -> str:
    axes, shape, dtype, photometric, extra = layout
    return (f"{axes} {shape} {dtype}, photometric {photometric}"
            + (f", extra samples {', '.join(extra)}" if extra else ""))


def _rows(page: tifffile.TiffPage, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of the page as stored, (hi - lo, X) or (hi - lo, X, S). Of a page in strips only the strips of
    those rows are decoded; a tiled page is decoded whole."""
    tail = tuple(int(n) for n in page.shape[1:])
    if lo >= hi:
        return np.empty((0,) + tail, page.dtype)
    if page.is_tiled:
        return np.asarray(page.asarray())[lo:hi]
    fh = page.parent.filehandle
    rps = min(int(page.rowsperstrip), int(page.shape[0]))
    strips = []
    for i in range(lo // rps, (hi - 1) // rps + 1):
        fh.seek(page.dataoffsets[i])
        segment = page.decode(fh.read(page.databytecounts[i]), i)[0]        # (1, rows, X, samples)
        strips.append(np.asarray(segment).reshape((-1,) + tail))
    first = lo // rps * rps
    return np.concatenate(strips)[lo - first:hi - first]


def _span(sel: int | slice, n: int) -> tuple[int, int]:
    """The rows lo..hi-1 that a y index of an axis of length n needs; an int out of range is an IndexError."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1
    picked = range(n)[sel]
    return (min(picked), max(picked) + 1) if len(picked) else (0, 0)


class _Grid:
    axes = "czyx"
    access = "plane"            # one file per (c, z) plane: any region of it costs the whole file
    voxel_size_nm = None        # the manifest has none, and the resolution tags of such files are print sizes

    def __init__(self, io: IO, base: str, files: list[list[str]], sample: int | None):
        """`files[z][c]` is the path, below `base`, of the file of plane z and channel c."""
        self._io, self._base, self._files = io, base, files
        url = self._url(0, 0)
        with tifffile.TiffFile(self._fetch(url)) as tif:       # header only: no pixel is decoded at open
            _, self._layout = _page(tif, url)
        self._first = url
        axes, shape, dtype = self._layout[:3]
        samples = shape[2] if axes == "YXS" else None
        if samples is None and sample is not None:
            raise ValueError(f"params.sample is {sample}, but the files hold one sample per pixel ({url}: "
                             f"{_said(self._layout)}); leave params.sample out")
        if samples is not None and (sample is None or not 0 <= sample < samples):
            raise ValueError(f"params.sample must be one of 0..{samples - 1}, got {sample!r}: the files hold "
                             f"{samples} samples per pixel ({url}: {_said(self._layout)}), and each channel of the "
                             "array is one file, so one sample of it is read. Give the sample that holds the signal")
        self._sample = sample
        self.shape = (len(files[0]), len(files), shape[0], shape[1])
        self.dtype = np.dtype(dtype)
        self._last: tuple[str, int, int, np.ndarray] | None = None     # the last rows decoded: url, lo, hi, rows

    def _url(self, c: int, z: int) -> str:
        return self._base + self._files[z][c]

    def _fetch(self, url: str) -> Path:
        return self._io.fetch(url)

    def _plane_rows(self, c: int, z: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the file of channel c and plane z, (hi - lo, X): the one sample of each pixel."""
        url = self._url(c, z)
        if self._last is not None and self._last[0] == url and self._last[1] <= lo and hi <= self._last[2]:
            return self._last[3][lo - self._last[1]:hi - self._last[1]]
        with tifffile.TiffFile(self._fetch(url)) as tif:
            page, layout = _page(tif, url)
            if layout != self._layout:
                raise ValueError(f"{url}: {_said(layout)} differs from the first file's {_said(self._layout)} "
                                 f"({self._first}); all files of one array must have one height, width, dtype and "
                                 "one set of samples")
            rows = _rows(page, lo, hi)
        if self._sample is not None:
            rows = np.ascontiguousarray(rows[..., self._sample])
        self._last = (url, lo, hi, rows)
        return rows

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        size = dict(zip(self.axes, self.shape))
        picked = {a: range(size[a])[sel[a]] for a in "cz"}      # IndexError when an int is out of range, like numpy
        cs, zs = ([p] if isinstance(p, int) else list(p) for p in (picked["c"], picked["z"]))
        lo, hi = _span(sel["y"], size["y"])
        if isinstance(sel["y"], slice):
            ys: int | np.ndarray = np.arange(size["y"])[sel["y"]] - lo
        else:
            ys = 0
        probe = np.empty((hi - lo, size["x"]), bool)[ys][..., sel["x"]]      # the shape one plane gives; x checked
        out = np.empty((len(cs), len(zs)) + probe.shape, self.dtype)
        for i, c in enumerate(cs):
            for j, z in enumerate(zs):
                out[i, j] = self._plane_rows(c, z, lo, hi)[ys][..., sel["x"]]
        one = tuple(0 if isinstance(picked[a], int) else slice(None) for a in "cz")     # an int drops its axis
        return out[one]


def _names(value: object, what: str, example: str) -> list[str]:
    """A param that is one string or a list of them, as a list."""
    values = [value] if isinstance(value, str) else value
    if not (isinstance(values, list) and values and all(isinstance(v, str) and v for v in values)):
        raise ValueError(f"params.{what} must be a string or a list of strings, e.g. {example}, got {value!r}")
    return list(values)


def _where(value: object) -> dict[str, list[str]]:
    """params.where as {column: the values a row's cell may have}."""
    out: dict[str, list[str]] = {}
    if value is None:
        return out
    if isinstance(value, dict):
        for column, wanted in value.items():
            values = wanted if isinstance(wanted, list) else [wanted]
            if not (isinstance(column, str) and column and values and all(isinstance(v, str) for v in values)):
                break
            out[column] = values
        else:
            return out
    raise ValueError("params.where must map column names to a string or a list of strings (quote numbers: cells "
                     f"are compared as text, so {{Label: \"0\"}}), got {value!r}")


def _whole(value: object, what: str, least: int) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < least:
        raise ValueError(f"params.{what} must be a whole number, at least {least}, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0] or src.urls[0].endswith("/"):
        raise ValueError(f"this snippet takes one plain url, the manifest (a TSV or CSV file); got {list(src.urls)}")
    url = src.urls[0]
    delimiter = p.get("delimiter", "tab")
    if delimiter not in DELIMITERS:
        raise ValueError(f"params.delimiter must be one of {sorted(DELIMITERS)}, got {delimiter!r}")
    column = p.get("column")
    if column is not None and not (isinstance(column, str) and column):
        raise ValueError(f"params.column must be the name of a manifest column, got {column!r}")
    where = _where(p.get("where"))
    pattern = _names(p["pattern"], "pattern", "'normal/*'") if p.get("pattern") is not None else []
    exclude = _names(p["exclude"], "exclude", "'cancer/CLC12007/*'") if p.get("exclude") is not None else []
    wanted = _names(p["channels"], "channels", "[HH, HV, VH, VV]") if p.get("channels") is not None else None
    if wanted is not None and (isinstance(p["channels"], str) or len(set(wanted)) != len(wanted)):
        raise ValueError(f"params.channels must be a list of channel names, each once, got {p['channels']!r}")
    sample, count = _whole(p.get("sample"), "sample", 0), _whole(p.get("count"), "count", 1)

    header, rows = _table(io.fetch(url).read_text(encoding="utf-8-sig"), url, DELIMITERS[delimiter])
    folders = _select(header, rows, url, column, where, pattern, exclude)
    channels = _channels(folders, url, wanted)
    if count is not None and len(folders) != count:
        raise ValueError(f"{url}: {len(folders)} folders are selected ({len(channels)} files each), not "
                         f"params.count {count}: the manifest changed, or the binding is wrong")
    files = [[folders[folder][channel][0] for channel in channels] for folder in sorted(folders)]
    return _Grid(io, url[:url.rindex("/") + 1], files, sample)
