"""Single-page TIFFs that lie in folders below one HTTP folder, chosen by a glob over their paths and stacked
along z, one file per plane, with one sample of an RGB(A) file returned.

The url says where the names of the files come from:

- a folder (a url ending in `/`): its HTTP directory index, walked one folder level per `/` of `params.glob`
  (`*/*.tif`: the folder's index, then the index of each subfolder). Only the folders that the glob's segment
  matches are listed, and each one costs a listing.
- a file list (any other url): a text file that names one file per line, as a path below the folder the list lies
  in, in the first tab-separated cell (a BioStudies file list: `Files<TAB>...` as its first line). One file to
  fetch, whatever the number of folders. A path named on two lines is one file.

A glob url (`<dir url>/::*/*.tif`) is not taken: the harness expands those itself (`io.expand`, `harness fetch`)
over one folder, where a glob that crosses a folder level matches nothing.

`open_array` reads the listing and the first file's header. `read` fetches the file of each plane it is asked for
and decodes the strips that hold the rows asked for. The values are the file's, unchanged.
"""
from fnmatch import fnmatchcase
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
NAMED = 6           # names an error gives per folder
DEPTH = 4           # folder levels an error describes, following the first folder of each
HEADER = "files"    # first cell of a BioStudies file list's first line
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
RGB = ("red", "green", "blue")
JPEG = (6, 7)       # TIFF compression tags whose strips need the page's JPEG tables: such a page is decoded whole
EXTRA = {0: "unspecified extra sample", 1: "associated alpha", 2: "unassociated alpha"}
TAKES = ("this snippet takes a folder's url ending in / (its HTTP directory index, walked as params.glob says) or "
         "the url of a text file list (one path per line below the list's folder, e.g. a BioStudies file list)")


class _Layout(NamedTuple):
    """What every file of an array must share with the first."""
    shape: tuple[int, ...]      # (Y, X) or (Y, X, S)
    dtype: np.dtype
    samples: tuple[str, ...]    # what each sample of a pixel is, () for a file without a sample axis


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
    if not names:       # seen on a folder of 36 files: an index page that arrived without its entries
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


def _listed(io: IO, url: str) -> list[tuple[str, ...]]:
    """The paths a file list names, in the list's order: the first tab-separated cell of each line, without the
    header line of a BioStudies file list. A path named on two lines is one file, and so one plane."""
    data = io.fetch(url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = data.decode("utf-8-sig").splitlines()
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r}); {TAKES}") from None
    cells = [line.split("\t")[0].strip() for line in lines]
    if cells and cells[0].lower() == HEADER:
        cells = cells[1:]
    paths = list(dict.fromkeys(tuple(c.split("/")) for c in cells if c))
    for p in paths:
        if any(s in ("", ".", "..") for s in p) or "::" in "/".join(p) or ":" in p[0]:
            raise ValueError(f"{url}: the line {'/'.join(p)!r} is not a path below the list's folder; {TAKES}")
    return paths


def _list_offers(paths: list[tuple[str, ...]]) -> str:
    """The folders a file list's paths lie in, with the number of files and the first names of each."""
    folders: dict[str, list[str]] = {}
    for p in paths:
        folders.setdefault("".join(f"{name}/" for name in p[:-1]), []).append(p[-1])
    tops = sorted({f.split("/")[0] + "/" for f in folders if f})
    shown = [f"{f or 'beside the list'} ({len(names)} files: {_few(names)})"
             for f, names in list(folders.items())[:NAMED]]
    return (f"the list names {len(paths)} files in {len(folders)} folders (at its top: {_few(tops)}), "
            f"{'the first of them' if len(folders) > NAMED else 'which are'} {'; '.join(shown)}")


def _files(io: IO, url: str, glob: str | None) -> list[str]:
    """The urls of the files that `glob` chooses below `url`, ordered by folder names and then file name."""
    if "::" in url[url.find("://") + 3:]:
        raise ValueError(f"{url}: {TAKES}; a glob url is expanded by the harness, over one folder, so give the "
                         "folder's url and the glob as params.glob")
    index = url.endswith("/")
    listed = None if index else _listed(io, url)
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


def _layout(page: tifffile.TiffPage, tif: tifffile.TiffFile, url: str) -> _Layout:
    """The page's shape, dtype and samples, from the header alone."""
    if len(tif.pages) != 1 or page.axes not in ("YX", "YXS"):
        raise ValueError(f"{url}: {len(tif.pages)} pages, first page axes {page.axes!r} {tuple(page.shape)}; this "
                         "snippet reads single-page TIFFs of axes YX or YXS (samples stored with each pixel)")
    if page.axes == "YX":
        return _Layout(tuple(page.shape), np.dtype(page.dtype), ())
    n = page.shape[2]
    extra = [EXTRA.get(int(e), "extra sample") for e in page.extrasamples]
    colour = list(RGB) if page.photometric == tifffile.PHOTOMETRIC.RGB and n - len(extra) == 3 else \
        [f"{page.photometric.name.lower()} sample"] * (n - len(extra))
    return _Layout(tuple(page.shape), np.dtype(page.dtype), tuple(colour + extra))


class _Planes:
    def __init__(self, io: IO, urls: list[str], sample: int | None):
        self._io, self._urls, self._sample = io, urls, sample
        with tifffile.TiffFile(io.fetch(urls[0])) as tif:
            self._first = lay = _layout(tif.pages[0], tif, urls[0])
        offers = ", ".join(f"{i} ({name})" for i, name in enumerate(lay.samples))
        if lay.samples and sample is None:
            raise ValueError(f"params.sample is needed: {urls[0]} has {len(lay.samples)} samples per pixel, and "
                             f"one of them makes the plane: {offers}")
        if sample is not None and not 0 <= sample < len(lay.samples):
            raise ValueError(f"params.sample {sample} does not fit {urls[0]}: " + (
                f"its samples are {offers}" if lay.samples else "it has one sample per pixel; drop params.sample"))
        self.axes = "zyx"
        self.shape = (len(urls), lay.shape[0], lay.shape[1])
        self.dtype = lay.dtype
        self.voxel_size_nm = None       # a TIFF's resolution tags give a print size, 96 dpi in these files
        self.access = "plane"           # one file per plane, fetched whole when a region of it is read

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], y, x)       # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[:, y, x]

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        rows = np.arange(self.shape[1])[y]      # the rows asked for; IndexError for an int out of range
        if rows.size == 0:
            return np.empty((0, self.shape[2]), self.dtype)[:, x]
        lo = int(rows.min())
        return self._rows(k, lo, int(rows.max()) + 1)[rows - lo][..., x]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k as (hi - lo, X): the chosen sample, from the strips that hold those rows."""
        url = self._urls[k]
        with tifffile.TiffFile(self._io.fetch(url)) as tif:
            page = tif.pages[0]
            lay = _layout(page, tif, url)
            if lay != self._first:
                raise ValueError(f"{url}: {lay.dtype} {lay.shape} with samples {list(lay.samples)} differs from "
                                 f"the first file's {self._first.dtype} {self._first.shape} with samples "
                                 f"{list(self._first.samples)}; all files of one array must agree")
            per = min(page.rowsperstrip, lay.shape[0]) if page.rowsperstrip else 0
            if (page.is_tiled or page.compression in JPEG or per < 1
                    or len(page.dataoffsets) != -(-lay.shape[0] // per)):
                block = page.asarray()[lo:hi]       # tiles, JPEG tables or other strips: the whole page
            else:
                first = lo // per
                block = np.concatenate([self._strip(tif, page, i, min(per, lay.shape[0] - i * per))
                                        for i in range(first, (hi - 1) // per + 1)])[lo - first * per:hi - first * per]
        return block if self._sample is None else block[:, :, self._sample]

    def _strip(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, i: int, rows: int) -> np.ndarray:
        """Strip i of a page decoded, (rows, X) or (rows, X, S); a strip the file holds no bytes for is zeros."""
        shape = (rows, *self._first.shape[1:])
        tif.filehandle.seek(page.dataoffsets[i])
        strip = page.decode(tif.filehandle.read(page.databytecounts[i]), i)[0]
        return np.zeros(shape, self.dtype) if strip is None else strip.reshape(shape)


def open_array(src: Source, io: IO) -> Array:
    glob, sample, count = (src.params.get(k) for k in ("glob", "sample", "count"))
    if glob is not None and not isinstance(glob, str):
        raise ValueError(f"params.glob must be a string, got {glob!r}")
    for name, value in (("sample", sample), ("count", count)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise ValueError(f"params.{name} must be an integer, got {value!r}")
    if not src.urls:
        raise ValueError(f"no url: {TAKES}")
    urls = [u for url in src.urls for u in _files(io, url, glob)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls name the same file twice")
    if count is not None and count != len(urls):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(urls)} files (first "
                         f"{urls[0]}, last {urls[-1]}); the listing has changed, or the count is another glob's")
    return _Planes(io, urls, sample)
