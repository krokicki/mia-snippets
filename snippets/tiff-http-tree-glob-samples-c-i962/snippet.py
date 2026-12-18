"""Single-page TIFFs that lie in folders below one HTTP folder, chosen by a glob over their paths and stacked
along z, one file per plane, with the samples of a colour file kept as a `c` axis (`zcyx`); files without
samples give `zyx`. Values are the files', unchanged.

The url says where the names of the files come from:

- a folder (a url ending in `/`): its HTTP directory index, walked one folder level per `/` of `params.glob`
  (`*/*.tif`: the folder's index, then the index of each subfolder). Only the folders that the glob's segment
  matches are listed, and each one costs a listing.
- a file list (any other url), one fetch whatever the number of folders, naming the files as paths below the
  folder the list lies in: a text file with one file per line, the path in the first tab-separated cell (a
  BioStudies file list: `Files<TAB>...` as its first line), or a BioStudies JSON file list, an array of
  `{"path": ..., "type": "file", ...}` objects. A path named twice is one file.

A glob url (`<dir url>/::*/*.tif`) is not taken: the harness expands those itself over one folder, where a glob
that crosses a folder level matches nothing.

The planes are ordered by the names on the way to each file, folder names first and then the file name, which
is the order tiff-http-tree-glob-i514 gives: a label array which that snippet reads from the same list, with
one file per folder, has plane k where this array has it. The files are of one height, width, dtype and number
of samples; their sizes in bytes may differ (other metadata, other compression).

`open_array` reads the listing and the first file's header. `read` fetches the file of each plane it is asked
for and reads the rows asked for: their own bytes of an uncompressed strip, the strips that hold them of a
compressed one, the whole page where it is tiled, has JPEG tables or keeps its samples as separate planes.
"""
import json
from fnmatch import fnmatchcase
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAMED = 6           # names an error gives per folder
DEPTH = 4           # folder levels an error describes, following the first folder of each
HEADER = "files"    # first cell of a BioStudies file list's first line
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
JPEG = (6, 7, 33007, 34892)     # compressions whose strips need the page's tables: such a page is decoded whole
PAGE_AXES = ("YX", "YXS", "SYX")
TAKES = ("this snippet takes a folder's url ending in / (its HTTP directory index, walked as params.glob says) or "
         "the url of a file list that names the files as paths below the list's folder (a text file with one path "
         "per line in its first tab-separated cell, or a BioStudies JSON list of {\"path\": ...} objects)")


class _Layout(NamedTuple):
    """What every file of an array must share with the first."""
    axes: str                   # the page's axes as tifffile reads them: YX, YXS or SYX
    shape: tuple[int, ...]
    dtype: np.dtype


def _few(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _quote(path: str) -> str:
    """A path of a file list as it stands in a url: every byte outside the unreserved set percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode())


def _matches(path: tuple[str, ...], parts: list[str]) -> bool:
    return len(path) == len(parts) and all(fnmatchcase(name, part) for name, part in zip(path, parts))


def _walk(io: IO, url: str, parts: list[str]) -> list[tuple[str, ...]]:
    """The files below the folder at `url` that the glob's segments match, as the names on the way to each: one
    index listing for the folder and one for every subfolder that a segment before the last matches."""
    names = io.list(url)
    if not names:       # an index page can arrive without its entries (seen on ftp.ebi.ac.uk, issue 514)
        raise ValueError(f"the index of {url} names nothing: an empty folder, which params.glob has to leave out, "
                         "or a listing that arrived without its entries (ask again with an empty cache)")
    if len(parts) == 1:
        return [(n,) for n in names if not n.endswith("/") and fnmatchcase(n, parts[0])]
    return [(n[:-1], *rest) for n in names if n.endswith("/") and fnmatchcase(n[:-1], parts[0])
            for rest in _walk(io, url + n, parts[1:])]


def _index_offers(io: IO, url: str) -> str:
    """What the folder at `url` holds, and the first folder of each level below it, down to one with files."""
    said, rel = [], ""
    for _ in range(DEPTH):
        names = sorted(io.list(url + rel))
        dirs, files = [n for n in names if n.endswith("/")], [n for n in names if not n.endswith("/")]
        said.append(f"{rel or 'the folder'} holds {len(dirs)} folders ({_few(dirs)}) and {len(files)} files "
                    f"({_few(files)})")
        if files or not dirs:
            break
        rel += dirs[0]
    return "; ".join(said)


def _json_paths(text: str, url: str) -> list[str]:
    """The `path` of every file entry of a BioStudies JSON file list, in list order."""
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise ValueError(f"{url} starts like a JSON file list and is not one ({e}); {TAKES}") from None
    paths = []
    for i, entry in enumerate(doc):
        if isinstance(entry, dict) and entry.get("type", "file") != "file":
            continue            # a directory entry: its files are not named one by one
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str):
            raise ValueError(f"{url}: entry {i} of the JSON list is {str(entry)[:200]!r}; a file entry is an "
                             f"object with a string `path`. {TAKES}")
        paths.append(path)
    return paths


def _listed(io: IO, url: str) -> list[tuple[str, ...]]:
    """The paths a file list names, in the list's order: the `path` of each entry of a JSON list, or the first
    tab-separated cell of each line of a text list, without the header line of a BioStudies file list. A path
    named twice is one file, and so one plane."""
    data = io.fetch(url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        text = data.decode("utf-8-sig")
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r}); {TAKES}") from None
    if text.lstrip().startswith("["):
        cells = [path.strip() for path in _json_paths(text, url)]
    else:
        cells = [line.split("\t")[0].strip() for line in text.splitlines()]
        if cells and cells[0].lower() == HEADER:
            cells = cells[1:]
    paths = list(dict.fromkeys(tuple(c.split("/")) for c in cells if c))
    for p in paths:
        if any(s in ("", ".", "..") for s in p) or "::" in "/".join(p) or ":" in p[0] or "\\" in "/".join(p):
            raise ValueError(f"{url}: the list names {'/'.join(p)[:200]!r}, which is not a path below the list's "
                             f"folder; {TAKES}")
    if not paths:
        raise ValueError(f"{url}: the list names no file ({len(data)} bytes); {TAKES}")
    return paths


def _list_offers(paths: list[tuple[str, ...]]) -> str:
    """The folders a file list's paths lie in: the folders that hold them, each with the number of its folders
    and of their files, and the first folder with the names of its files."""
    folders: dict[str, list[str]] = {}
    for p in paths:
        folders.setdefault("".join(f"{name}/" for name in p[:-1]), []).append(p[-1])
    above: dict[str, list[int]] = {}        # the folder above -> [folders in it that hold files, their files]
    for f, names in folders.items():
        if f:
            n = above.setdefault(f[:f.rfind("/", 0, -1) + 1], [0, 0])
            n[0], n[1] = n[0] + 1, n[1] + len(names)
    tree = [f"{g or 'the folder of the list'} holds {k} folder{'s' if k > 1 else ''} with {n} files"
            for g, (k, n) in sorted(above.items())]
    beside = [f"{len(folders[''])} files lie beside the list ({_few(folders[''])})"] if "" in folders else []
    first = next((f for f in folders if f), None)
    shown = [] if first is None else [f"the first folder, {first}, holds {len(folders[first])} files: "
                                      f"{_few(folders[first])}"]
    return f"the list names {len(paths)} files in {len(folders)} folders: " + "; ".join([_few(tree)] * bool(tree)
                                                                                         + beside + shown)


def _files(io: IO, url: str, glob: str | None) -> list[str]:
    """The urls of the files that `glob` chooses below `url`, ordered by folder names and then file name."""
    if "::" in url[url.find("://") + 3:]:
        raise ValueError(f"{url}: {TAKES}; a glob url is expanded by the harness, over one folder, so give the "
                         "folder's url and the glob as params.glob")
    index = url.endswith("/")
    listed = [] if index else _listed(io, url)
    parts = [] if glob is None else glob.split("/")
    if glob is None or "" in parts:
        offers = _index_offers(io, url) if index else _list_offers(listed)
        raise ValueError(f"params.glob {'is needed' if glob is None else f'{glob!r} has an empty segment'}: an "
                         "fnmatch pattern over the paths of the files below the folder, one segment per folder "
                         f"level (`*` stays inside a name), e.g. '*/*.tif'. {url}: {offers}")
    found = _walk(io, url, parts) if index else [p for p in listed if _matches(p, parts)]
    if not found:
        offers = _index_offers(io, url) if index else _list_offers(listed)
        raise ValueError(f"no file below {url} matches params.glob {glob!r} (one segment per folder level, `*` "
                         f"stays inside a name): {offers}")
    base = url if index else url[:url.rfind("/") + 1]
    return [base + ("/".join(p) if index else _quote("/".join(p))) for p in sorted(found)]


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """The one page's axes, shape and dtype, from the header alone."""
    page = tif.pages[0]
    if len(tif.pages) != 1 or page.axes not in PAGE_AXES:
        raise ValueError(f"{url}: {len(tif.pages)} pages, first page axes {page.axes!r} {tuple(page.shape)}; this "
                         "snippet reads single-page TIFFs of axes YX (grey), YXS (samples stored with each pixel) "
                         "or SYX (samples stored as planes)")
    if page.dtype is None:
        raise ValueError(f"{url}: tifffile has no dtype for {page.bitspersample}-bit samples of format "
                         f"{page.sampleformat}")
    return _Layout(page.axes, tuple(int(n) for n in page.shape), np.dtype(page.dtype))


def _strips(page: tifffile.TiffPage) -> tuple[int, bool] | None:
    """(rows per strip, stored raw) when the page is plain strips in row order, samples together, that can be
    read one by one; None for tiles, JPEG, samples stored as planes and anything unusual, which tifffile decodes
    as a whole page."""
    ny, nx = page.imagelength, page.imagewidth
    if page.is_tiled or page.compression in JPEG or page.axes == "SYX" or ny == 0 or nx == 0:
        return None
    rps = max(1, min(int(page.rowsperstrip), ny)) if page.rowsperstrip else ny
    offsets, counts = page.dataoffsets, page.databytecounts
    if len(offsets) != -(-ny // rps) or len(counts) != len(offsets) or not all(c > 0 for c in counts):
        return None
    row_bytes = nx * max(1, page.samplesperpixel) * np.dtype(page.dtype).itemsize
    raw = (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
           and page.bitspersample == np.dtype(page.dtype).itemsize * 8
           and all(c == (min(ny, (i + 1) * rps) - i * rps) * row_bytes for i, c in enumerate(counts)))
    return rps, raw


def _exact(fh: tifffile.FileHandle, offset: int, n: int, url: str) -> bytes:
    """Bytes [offset, offset + n) of the staged file; a file that ends before them names itself."""
    fh.seek(offset)
    data = fh.read(n)
    if len(data) != n:
        raise ValueError(f"{url}: the file ends {n - len(data)} bytes before the end of the {n} bytes at offset "
                         f"{offset} that its strip table names")
    return data


class _Planes:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, int, int, np.ndarray] | None = None      # (file, first row, end row, rows) last read
        with tifffile.TiffFile(io.fetch(urls[0])) as tif:
            self._first = lay = _layout(tif, urls[0])
        if lay.axes == "YX":
            (self._ny, self._nx), self._ns = lay.shape, 0
        elif lay.axes == "YXS":
            self._ny, self._nx, self._ns = lay.shape
        else:                                           # SYX: one stored plane per sample
            self._ns, self._ny, self._nx = lay.shape
        self._plane_axes = ("c" if self._ns else "") + "yx"
        self._plane_shape: tuple[int, ...] = ((self._ns,) if self._ns else ()) + (self._ny, self._nx)
        self.axes = "z" + self._plane_axes
        self.shape: tuple[int, ...] = (len(urls), *self._plane_shape)
        self.dtype = lay.dtype.newbyteorder("=")
        self.voxel_size_nm = None       # a TIFF's resolution tags give a print size; none or 1 without a unit here
        self.access = "plane"           # one file per plane, fetched whole when a region of it is read

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self._plane_axes)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], idx)        # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self._empty(idx).shape), self.dtype)

    def _empty(self, idx: tuple[int | slice, ...]) -> np.ndarray:
        """What `idx` cuts from a plane, without the plane: for the shape of a read that holds no row or plane."""
        return np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[idx]

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """File k as (y, x) or (c, y, x), cut to `idx`; only the rows `idx` asks for are read."""
        y = idx[-2]
        rows = range(self._ny)[y] if isinstance(y, slice) else range(range(self._ny)[y], range(self._ny)[y] + 1)
        if len(rows) == 0:
            return np.array(self._empty(idx))
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._block(k, lo, hi)                  # (c,) rows lo..hi-1, x
        take = slice(rows.start - lo, rows.stop - lo) if rows.step == 1 else np.arange(
            rows.start, rows.stop, rows.step) - lo
        rest = idx[:-2] + (slice(None) if isinstance(y, slice) else 0, idx[-1])
        return np.array(block[..., take, :][rest], dtype=self.dtype)    # a copy: no caller holds the kept block

    def _block(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k as (rows, x) or (c, rows, x). The last block is kept: the channels of a
        plane are asked for one by one."""
        last = self._last
        if last is None or last[0] != k or lo < last[1] or last[2] < hi:
            self._last = last = (k, *self._file_rows(k, lo, hi))
        return last[3][..., lo - last[1]:hi - last[1], :]

    def _file_rows(self, k: int, lo: int, hi: int) -> tuple[int, int, np.ndarray]:
        """(first row, end row, those rows of file k as (rows, x) or (c, rows, x)) in the file's values and the
        native byte order: rows [lo, hi) where strips can be read one by one, else the whole page."""
        url = self._urls[k]
        with tifffile.TiffFile(self._io.fetch(url)) as tif:
            lay = _layout(tif, url)
            if lay != self._first:
                raise ValueError(f"{url}: {lay.dtype} {lay.axes} {lay.shape} differs from the first file's "
                                 f"{self._first.dtype} {self._first.axes} {self._first.shape} ({self._urls[0]}); "
                                 "all files of one array must agree, and params.glob can keep those of one kind")
            page = tif.pages[0]
            strips = _strips(page)
            if strips is None:
                lo, hi = 0, self._ny                    # nothing smaller than the page can be decoded
                block = np.asarray(page.asarray()).reshape(lay.shape)
            else:
                block = self._rows(tif, page, url, lo, hi, *strips)
        if lay.axes == "YXS":
            block = np.moveaxis(block, 2, 0)
        return lo, hi, np.ascontiguousarray(block, dtype=self.dtype)

    def _rows(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, url: str, lo: int, hi: int, rps: int,
              raw: bool) -> np.ndarray:
        """Rows [lo, hi) of the page, as (rows, x) or (rows, x, s), from the strips that hold them: the rows' own
        bytes of a raw strip, the whole of a compressed one."""
        ny, nx = self._ny, self._nx
        row = (nx, self._ns) if self._ns else (nx,)
        values = nx * max(1, self._ns)                  # values in a row
        stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
        out = np.empty((hi - lo, *row), stored if raw else np.dtype(page.dtype))
        fh = tif.filehandle
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top, bottom = i * rps, min(ny, (i + 1) * rps)
            a, b = max(lo, top), min(hi, bottom)
            offset, count = page.dataoffsets[i], page.databytecounts[i]
            if raw:
                offset, count = offset + (a - top) * values * stored.itemsize, (b - a) * values * stored.itemsize
            data = _exact(fh, offset, count, url)
            if raw:
                out[a - lo:b - lo] = np.frombuffer(data, stored).reshape(b - a, *row)
                continue
            segment = page.decode(data, i)[0]
            if segment is None or segment.size != (bottom - top) * values:
                raise ValueError(f"{url}: strip {i} decodes to {None if segment is None else segment.shape}, not "
                                 f"rows {top}-{bottom - 1} of {values} values each")
            out[a - lo:b - lo] = segment.reshape(bottom - top, *row)[a - top:b - top]
        return out


def open_array(src: Source, io: IO) -> Array:
    glob, count = src.params.get("glob"), src.params.get("count")
    if glob is not None and not isinstance(glob, str):
        raise ValueError(f"params.glob must be a string, got {glob!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
        raise ValueError(f"params.count must be an integer, got {count!r}")
    if not src.urls:
        raise ValueError(f"no url: {TAKES}")
    urls = [u for url in src.urls for u in _files(io, url, glob)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls name the same file twice")
    if count is not None and count != len(urls):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(urls)} files (first "
                         f"{urls[0]}, last {urls[-1]}); the listing has changed, or the count is another glob's")
    return _Planes(io, urls)
