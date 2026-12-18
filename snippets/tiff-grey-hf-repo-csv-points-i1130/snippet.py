"""The single-page grey TIFFs of a Hugging Face Hub dataset repository, one file per z plane (`zyx`, the files'
own type: uint8, uint16, float32, ...), found through the repository's own file listing; or, with `params.points`,
the points each of those images has in a headerless two-column CSV of its own (`np.savetxt` floats, one point per
line, in pixels of that image), marked on the image's grid as a `zyx` uint16 label: a point's pixel holds the
1-based number of its line (a points table, not masks).

The url is the Hub's repo-info document, `https://huggingface.co/api/datasets/<owner>/<repo>` (or
`.../<repo>/revision/<revision>`), best asked for as `...?expand[]=siblings&expand[]=sha`, which leaves out what
changes from day to day (the download count). It is a JSON object whose `siblings` are `{"rfilename": <path in
the repository>}`, one per file of the repository, all in one answer, and whose `sha` is the commit they are of.
A Hub repository has no directory index (a GET of `resolve/<revision>/<folder>/` is 404), so `io.list` and a glob
url cannot stand for its files. The images are the paths that `params.glob` matches (fnmatch over the whole path,
`*` crosses `/`), in natural order, and a file's url is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`.
Plain urls of TIFF files are taken instead of a listing, in the order the binding gives them.

The files of one folder differ in height and width (edge tiles) and those of different folders in type. An array
has one shape and one type:

- `params.size` [height, width]: the files of exactly that size, each plane its file and nothing added (one
  array per size). Open measures: it reads the header of every file chosen.
- `params.canvas` [height, width]: every file, unchanged at the top left of a plane of that size, 0 beyond it.
  Open reads the listing and the first file's header, nothing else.
- neither: open measures; files of one size are the array as they are, files of several sizes raise with the
  sizes and types that are there.

A label names the images of its raw (the same urls, `glob`, `size`, `canvas`) and `params.points`, the place of
an image's CSV relative to the image's folder with `{name}` for the image's file name without its extension
(`../y/{name}.csv`). `params.columns` says whether a line is `row,column` (yx) or `column,row` (xy); a whole
coordinate is the centre of a pixel (`params.origin`), so a point marks the pixel nearest to it.
"""
import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
HEX = frozenset("0123456789abcdef")
TIFF_ENDS = (".tif", ".tiff")
BLOCK = 1 << 20      # a header read by range costs the file's first block: a file up to this long is staged whole
PIECE = 8 * BLOCK    # a file up to this long is one request when staged whole: `read` stages it
PARALLEL = 4         # headers measured at once
NAMED = 6            # names an error gives
LISTED = 60          # folders an error lists
MAX_RADIUS = 64
MAX_POINTS = 65535   # the label is uint16
COLUMNS = ("yx", "xy")
ORIGINS = ("centre", "corner")
LABEL_ONLY = ("columns", "origin", "radius")
DIGITS = re.compile(r"(\d+)")
TAKES = ("this snippet takes either one url, the repo-info document of a Hugging Face Hub dataset repository, "
         "https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha (or "
         ".../<repo>/revision/<revision>?...), whose files params.glob chooses, or plain urls of TIFF files (no "
         "'::', no params.glob)")
T = TypeVar("T")
Size = tuple[int, int]      # (height, width)


class _File(NamedTuple):
    path: str               # in the repository (20251212/A3_GFP1_A594/train/x/00.tif), or the url of a plain file
    url: str                # where its bytes are
    points: str | None      # the url of its CSV, for a label


class _Head(NamedTuple):
    h: int
    w: int
    dtype: str              # the name of a native numpy type: uint16


class _Marks(NamedTuple):
    """How the points of a CSV are put on their image."""
    yx: bool                # a line is row,column
    half: float             # added before the floor: 0.5 where a whole coordinate is a pixel's centre
    radius: int


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (f", ... ({len(names)} in all)" if len(names) > NAMED else "")


def _natural(path: str) -> tuple[list[str | int], str]:
    """Sort key: runs of digits by their value, so that 2.tif is before 10.tif."""
    return [int(part) if n % 2 else part for n, part in enumerate(DIGITS.split(path))], path


def _stem(name: str) -> str:
    return name.rpartition(".")[0] or name


# -- the files of the array


def _repository(url: str) -> tuple[str, str | None] | None:
    """(`<origin>/datasets/<owner>/<repo>/resolve/`, the revision the url names or None) of a repo-info url;
    None for any other url."""
    scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
    host, _, path = rest.partition("/")
    parts = path.rstrip("/").split("/")     # api, datasets, <owner>, <repo>[, revision, <revision>]
    if not (sep and scheme in ("http", "https") and host and all(parts) and parts[:2] == ["api", "datasets"]
            and (len(parts) == 4 or (len(parts) == 6 and parts[4] == "revision"))):
        return None
    return f"{scheme}://{host}/datasets/{parts[2]}/{parts[3]}/resolve/", parts[5] if len(parts) == 6 else None


def _listing(io: IO, url: str) -> tuple[list[str], str | None]:
    """(every path of the repository; the commit they are of, when the document states it)."""
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError:      # not JSON, or not text at all
        doc = None
    siblings = doc.get("siblings") if isinstance(doc, dict) else None
    if not isinstance(siblings, list) or not all(
            isinstance(s, dict) and isinstance(s.get("rfilename"), str) and s["rfilename"] for s in siblings):
        raise ValueError(f"{url} is not a Hub repo-info document that lists its files (a JSON object whose "
                         "`siblings` are {\"rfilename\": <path>}, one per file; with expand[] in the url, "
                         f"expand[]=siblings must be there); it starts {data[:80]!r}; {TAKES}")
    sha = doc.get("sha")
    commit = sha if isinstance(sha, str) and len(sha) == 40 and set(sha) <= HEX else None
    return sorted({s["rfilename"] for s in siblings}), commit


def _offer(paths: list[str]) -> str:
    """What the repository offers a glob: its folders that hold TIFF files, each with the number of them."""
    folders: Counter[str] = Counter()
    for p in paths:
        if p.lower().endswith(TIFF_ENDS):
            folders[p.rpartition("/")[0] + "/" if "/" in p else "(the top folder)"] += 1
    listed = sorted(folders.items(), key=lambda item: _natural(item[0]))
    others = len({p.rpartition("/")[0] for p in paths}) - len(listed)
    return (f"the repository holds {len(paths)} files, {sum(folders.values())} of them .tif or .tiff, in "
            f"{len(listed)} folders: " + "; ".join(f"{f} {n}" for f, n in listed[:LISTED])
            + (f"; ... ({len(listed) - LISTED} more such folders)" if len(listed) > LISTED else "")
            + f" ({others} other folders hold none). A glob is matched against the whole path and its * crosses "
              "'/': <folder>/*.tif takes the files of a folder and of the folders below it")


def _beside(folder: list[str], template: str, name: str) -> list[str] | None:
    """The parts of the path that `template` names from `folder` (`..` is the folder above, {name} the image's
    file name without its extension); None when it leaves the top folder."""
    parts = list(folder)
    for part in template.split("/"):
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part not in ("", "."):
            parts.append(part.replace("{name}", name))
    return parts


def _from_listing(io: IO, url: str, base: str, revision: str | None, glob: object,
                  template: str | None) -> tuple[list[_File], str]:
    """(the files `glob` matches in the repository's listing, in natural order; what the repository offers)."""
    paths, commit = _listing(io, url)
    if not paths:
        raise ValueError(f"{url}: the repository's listing (`siblings`) is empty: it holds no file")
    offer = _offer(paths)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required with a repo-info url: an fnmatch pattern over the paths of the "
                         f"repository's files, such as '<folder>/*.tif', got {glob!r}; {offer}")
    chosen = sorted((p for p in paths if fnmatchcase(p, glob)), key=_natural)
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {offer}")
    # the revision a url names is one path part as the url writes it, so it is not encoded again
    root = f"{base}{commit or revision or 'main'}/"

    def at(path: str) -> str:
        return root + "/".join(_quote(part) for part in path.split("/"))

    if template is None:
        return [_File(p, at(p), None) for p in chosen], offer
    held, files, missing = set(paths), [], []
    for p in chosen:
        folder, name = p.split("/")[:-1], p.rpartition("/")[2]
        parts = _beside(folder, template, _stem(name))
        table = "/".join(parts) if parts is not None else None
        if table is None or table not in held or table == p:
            missing.append(f"{p} (its CSV would be {table or 'above the top folder'})")
        files.append(_File(p, at(p), at(table) if table else None))
    if missing:
        first = chosen[0]
        above = first.rpartition("/")[0].rpartition("/")[0]
        near = [q for q in paths if q != first and q.startswith(above + "/" if above else "")
                and _stem(q.rpartition("/")[2]) == _stem(first.rpartition("/")[2])]
        raise ValueError(f"params.points {template!r} names no file of the repository for {len(missing)} of the "
                         f"{len(chosen)} images: {_some(missing)}. It is the place of an image's CSV relative to "
                         "the image's folder, with {name} for the image's file name without its extension, e.g. "
                         f"'../y/{{name}}.csv'. Beside {first}, the repository holds under "
                         f"{above + '/' if above else 'its top folder'} these other files of the same name: "
                         f"{_some(near) or 'none'}")
    return files, offer


def _given(urls: list[str], template: str | None) -> list[_File]:
    """Plain file urls, in the order given, each with the url its CSV has."""
    files = []
    for url in urls:
        scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
        host, _, path = rest.partition("/")
        if "::" in url or not (sep and scheme in ("http", "https") and host and path and not path.endswith("/")):
            raise ValueError(f"{TAKES}, got {url}")
        table = None
        if template is not None:
            *folder, name = path.split("/")
            parts = _beside(folder, "/".join(_quote(part).replace("%7Bname%7D", "{name}")
                                             for part in template.split("/")), _stem(name))
            if parts is None:
                raise ValueError(f"params.points {template!r} leaves the host of {url}: it is the place of the "
                                 "image's CSV relative to the image's folder, e.g. '../y/{name}.csv'")
            table = f"{scheme}://{host}/" + "/".join(parts)
        files.append(_File(url, url, table))
    if len(set(urls)) != len(urls):
        raise ValueError(f"the urls name a file twice: {_some(sorted(u for u, n in Counter(urls).items() if n > 1))}")
    return files


# -- TIFF files


def _use(io: IO, f: _File, work: Callable[[tifffile.TiffFile], T], whole: int) -> T:
    """`work` on the TIFF of `f`, read by range; a file up to `whole` long, or one whose host serves no ranges,
    is staged whole (into the dataset cache) and read from there."""
    try:
        try:
            fh = io.open(f.url)
            try:
                if fh.seek(0, 2) > whole:
                    fh.seek(0)
                    with tifffile.TiffFile(fh) as tif:
                        return work(tif)
            finally:
                fh.close()
        except NeedsFetch:
            pass
        with tifffile.TiffFile(io.fetch(f.url)) as tif:
            return work(tif)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{f.path} ({f.url}) is not a TIFF file ({e}); leave it out of the array's files") from None


def _ranged(io: IO, f: _File, whole: int) -> bool:
    """Whether the file is read by range: it is longer than `whole` and its host says how long it is."""
    try:
        fh = io.open(f.url)
    except NeedsFetch:
        return False
    try:
        return fh.seek(0, 2) > whole
    finally:
        fh.close()


def _page(tif: tifffile.TiffFile, f: _File) -> tifffile.TiffPage:
    """The one page of a single-page grey TIFF; any other file raises, saying what it holds."""
    pages = len(tif.pages)
    page = tif.pages[0]
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    if (pages != 1 or page.axes != "YX" or page.samplesperpixel != 1 or dtype is None or dtype.kind not in "uif"
            or page.photometric != tifffile.PHOTOMETRIC.MINISBLACK):
        raise ValueError(f"{f.path} ({f.url}): a TIFF of {pages} page{'s' if pages != 1 else ''}, the first "
                         f"{page.dtype} {page.axes} {tuple(page.shape)}, photometric {page.photometric.name}; this "
                         "snippet reads single-page grey TIFFs (one sample per pixel, an integer or float type, "
                         "min-is-black) only. Leave the file out of the array's files")
    return page


def _head(tif: tifffile.TiffFile, f: _File) -> _Head:
    page = _page(tif, f)
    return _Head(int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype).newbyteorder("=").name)


def _measure(io: IO, files: list[_File]) -> list[_Head]:
    """The height, width and type of every file, from its TIFF header, several files at once."""
    def measure(f: _File) -> _Head:
        return _use(io, f, lambda tif: _head(tif, f), BLOCK)

    if len(files) < 2:
        return [measure(f) for f in files]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(measure, files))


def _offered(files: list[_File], heads: list[_Head]) -> str:
    """What measured files offer `size` and `canvas`: their sizes and types."""
    kinds: dict[_Head, list[str]] = {}
    for f, head in zip(files, heads):
        kinds.setdefault(head, []).append(f.path)
    listed = sorted(kinds.items(), key=lambda item: (-len(item[1]), item[0]))
    return (f"the {len(files)} files are, as height x width and type, the most frequent first: "
            + "; ".join(f"{k.h}x{k.w} {k.dtype} x{len(v)} (e.g. {v[0]})" for k, v in listed[:LISTED])
            + (f"; ... ({len(listed) - LISTED} more)" if len(listed) > LISTED else "")
            + f". The smallest canvas that holds them all is canvas: [{max(k.h for k in kinds)}, "
              f"{max(k.w for k in kinds)}]")


# -- point tables


def _table(data: bytes, where: str) -> np.ndarray:
    """The lines of a headerless two-column CSV as (points, 2) floats, in file order; blank lines are not
    points, and an empty file is an image without points."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a table of points") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split(",")
        try:
            a, b = (float(v) for v in fields)       # ValueError too when there are not two fields
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a point, two numbers separated by a comma "
                             f"({len(fields)} comma-separated fields); this snippet reads headerless tables of two "
                             "columns, one point per line") from None
        if not (math.isfinite(a) and math.isfinite(b)):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a point on an image")
        rows.append((a, b))
    if len(rows) > MAX_POINTS:
        raise ValueError(f"{where}: {len(rows)} points do not fit the uint16 ids of this label")
    return np.array(rows, np.float64).reshape(-1, 2)


def _pixels(table: np.ndarray, yx: bool, half: float) -> np.ndarray:
    """(points, 2) whole (y, x): the pixel that holds each point."""
    return np.floor((table if yx else table[:, ::-1]) + half).astype(np.int64)


def _on(pixels: np.ndarray, head: _Head) -> np.ndarray:
    return (pixels >= 0).all(axis=1) & (pixels[:, 0] < head.h) & (pixels[:, 1] < head.w)


def _fit(table: np.ndarray, head: _Head, half: float, image: np.ndarray | None = None) -> str:
    """What a table offers `columns` (and `origin`): how its points lie on its image read either way."""
    if not len(table):
        return "the table holds no point"
    said = []
    for yx in (True, False):
        pixels = _pixels(table, yx, half)
        on = _on(pixels, head)
        text = f"read as {'yx (row,column)' if yx else 'xy (column,row)'} {int(on.sum())} of them lie on the image"
        if image is not None and on.any():
            text += f", where its mean is {float(image[pixels[on, 0], pixels[on, 1]].mean()):.6g}"
        said.append(text)
    lo, hi = table.min(axis=0), table.max(axis=0)
    return (f"the table holds {len(table)} points, its first column running {lo[0]:.6g} to {hi[0]:.6g} and its "
            f"second {lo[1]:.6g} to {hi[1]:.6g}; the image is {head.h}x{head.w} (height x width)"
            + (f" with a mean of {float(image.mean()):.6g}" if image is not None else "") + "; " + "; ".join(said)
            + f" (a point marks pixel floor(coordinate + {half:g}): origin "
              f"{'centre' if half else 'corner'}; with origin {'corner' if half else 'centre'} it is floor("
              f"coordinate + {0.5 - half:g}))")


def _mark(pixels: np.ndarray, head: _Head, radius: int) -> np.ndarray:
    """A (height, width) plane of point ids: point n of the table (from 1) at its pixel. With a radius every
    pixel whose centre is within it of a point's pixel is marked too, a pixel in reach of several points taking
    the nearest. Two points in one pixel: the later line is kept."""
    out = np.zeros((head.h, head.w), np.uint16)
    if not len(pixels):
        return out
    ids = np.arange(1, len(pixels) + 1, dtype=np.uint16)
    ys, xs = pixels[:, 0], pixels[:, 1]
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):     # farthest first: the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < head.h) & (xx >= 0) & (xx < head.w)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


class _Planes:
    """One file per z plane, each at the top left of its plane and 0 beyond it: the images as they are stored,
    or (with `marks`) the points of each image's CSV as ids."""
    axes = "zyx"
    voxel_size_nm = None        # the resolution tags of such files are the writer's default (1/1, no unit)

    def __init__(self, io: IO, files: list[_File], heads: list[_Head] | None, plane: Size,
                 marks: _Marks | None, columns: object) -> None:
        self._io, self._files, self._plane, self._marks = io, files, plane, marks
        self._heads: dict[int, _Head] = dict(enumerate(heads)) if heads is not None else {}
        self._measured = heads is not None
        self.shape = (len(files), *plane)
        # the first file is checked now: it is a picture this snippet reads and fits its plane
        first, pieces = _use(io, files[0], lambda tif: self._first(tif), BLOCK)
        self._heads.setdefault(0, first)
        self._type = np.dtype(first.dtype)      # of the images; a label's own type is uint16
        self.dtype = self._type if marks is None else np.dtype(np.uint16)
        # the first file's: a region costs the whole file when it is staged whole or is one compressed strip, and
        # the strips or rows that hold it when the file is read by range. A label plane costs its CSV
        self.access = "chunk" if marks is None and pieces and _ranged(io, files[0], PIECE) else "plane"
        self._strips: tuple[int, dict[int, np.ndarray]] = (-1, {})   # decoded strips of the last file read
        self._whole: tuple[int, np.ndarray] | None = None            # the last file decoded whole
        self._last: tuple[int, np.ndarray] | None = None             # the last label plane made
        if marks is not None:
            if columns is None:
                self._undecided()
            self._last = (0, self._label(0))    # a first CSV that is no such table fails at open

    def _first(self, tif: tifffile.TiffFile) -> tuple[_Head, bool]:
        page = self._checked(0, tif)
        return _head(tif, self._files[0]), self._striped(page) and (self._plain(page) or len(page.dataoffsets) > 1)

    @staticmethod
    def _striped(page: tifffile.TiffPage) -> bool:
        return not page.is_tiled

    @staticmethod
    def _plain(page: tifffile.TiffPage) -> bool:
        """Whether the strips hold the samples as they are, so that single rows can be asked for."""
        return page.compression == 1 and page.predictor == 1 and page.fillorder == 1

    def _checked(self, k: int, tif: tifffile.TiffFile) -> tifffile.TiffPage:
        """The page of file k, which must be a grey picture of the size and type its plane expects."""
        f, (H, W) = self._files[k], self._plane
        page = _page(tif, f)
        head = _head(tif, f)
        if self._measured and head != self._heads[k]:
            was = self._heads[k]
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.h}x{head.w} {head.dtype} (height x width), "
                             f"but open measured {was.h}x{was.w} {was.dtype}: the file changed while it was read")
        if head.h > H or head.w > W:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.h}x{head.w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. Bind without params.canvas and "
                             "params.size once: the error then states the sizes of all the array's files and the "
                             "smallest canvas that holds them")
        if k and head.dtype != self._type.name:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.dtype} and the first file of the array "
                             f"({self._files[0].path}) {self._type.name}: an array has one type, and no value is "
                             "converted. Narrow the array's files to those of one type")
        self._heads.setdefault(k, head)
        return page

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(len(self._files))[z], ysel, xsel)      # IndexError when out of range, like numpy
        parts = [self._part(k, ysel, xsel) for k in range(len(self._files))[z]]
        if not parts:       # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane, bool)[ysel, xsel].shape), self.dtype)
        return np.stack(parts)

    def _part(self, k: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane k at (ysel, xsel): the file (or its points) where it lies, 0 beyond its height and width."""
        height, width = self._plane
        if self._marks is not None:
            if self._last is None or self._last[0] != k:
                self._last = (k, self._label(k))
            return self._last[1][ysel, xsel].copy()
        ys = np.arange(height)[ysel]        # IndexError when out of range, like numpy
        lo, hi = (int(ys.min()), int(ys.max()) + 1) if ys.size else (0, 0)
        band = np.zeros((hi - lo, width), self.dtype)
        if ys.size:
            rows = self._file_rows(k, lo, hi)       # (the rows of [lo, hi) that the file has, its width)
            band[:rows.shape[0], :rows.shape[1]] = rows
        return band[ys - lo][..., xsel]

    # -- images

    def _file_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k, as many of them as the file has, as (rows, its width)."""
        f = self._files[k]

        def rows(tif: tifffile.TiffFile) -> np.ndarray:
            page = self._checked(k, tif)
            h, w = int(page.imagelength), int(page.imagewidth)
            top = min(hi, h)
            if lo >= top:
                return np.empty((0, w), self.dtype)
            if not self._striped(page):     # tiles: the page is decoded whole
                if self._whole is None or self._whole[0] != k:
                    a = np.asarray(page.asarray())
                    if a.shape != (h, w):
                        raise ValueError(f"{f.path} ({f.url}): the page decodes as {a.dtype} {a.shape} where its "
                                         f"header states {h}x{w} (height x width)")
                    self._whole = (k, a.astype(self.dtype, copy=False))
                return self._whole[1][lo:top]
            per = min(int(page.rowsperstrip), h)
            if len(page.dataoffsets) != -(-h // per) or len(page.databytecounts) != len(page.dataoffsets):
                raise ValueError(f"{f.path} ({f.url}): {len(page.dataoffsets)} strips of {per} rows do not make "
                                 f"{h} rows")
            if self._strips[0] != k:
                self._strips = (k, {})
            parts = []
            for s in range(lo // per, (top - 1) // per + 1):
                first, a, b = s * per, max(lo, s * per), min(top, s * per + per)
                parts.append(self._strip(tif, page, f, s, min(per, h - first), w, a - first, b - first))
            return np.concatenate(parts)

        return _use(self._io, f, rows, PIECE)

    def _strip(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, f: _File, s: int, rows: int, w: int,
               a: int, b: int) -> np.ndarray:
        """Rows [a, b) of strip s, which holds `rows` rows, as (b - a, w): their bytes alone when the strip is
        plain, else the decoded strip, kept while its file is the one being read."""
        offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
        fh = tif.filehandle
        if self._plain(page):
            stored = self._type.newbyteorder(tif.byteorder)
            row = w * stored.itemsize
            if count < rows * row:
                raise ValueError(f"{f.path} ({f.url}): strip {s} is {count} bytes, {rows} rows of {w} "
                                 f"{self._type.name} pixels need {rows * row}")
            fh.seek(offset + a * row)
            data = fh.read((b - a) * row)
            if len(data) != (b - a) * row:
                raise ValueError(f"{f.path} ({f.url}): strip {s} ends early")
            return np.frombuffer(data, stored).reshape(b - a, w).astype(self.dtype, copy=False)
        kept = self._strips[1]
        if s not in kept:
            fh.seek(offset)
            decoded = page.decode(fh.read(count), s)[0] if count else None
            if decoded is None:     # an empty segment: tifffile reads it as 0
                decoded = np.zeros((rows, w), self.dtype)
            if decoded.size < rows * w or decoded.size % w:
                raise ValueError(f"{f.path} ({f.url}): strip {s} decodes to {decoded.size} {decoded.dtype} "
                                 f"samples, not {rows} rows of {w} pixels")
            kept[s] = decoded.reshape(-1, w)[:rows].astype(self.dtype, copy=False)
        return kept[s][a:b]

    # -- points

    def _size_of(self, k: int) -> _Head:
        """Image k's height, width and type, from its header (the image is not decoded)."""
        if k not in self._heads:
            _use(self._io, self._files[k], lambda tif: self._checked(k, tif), BLOCK)
        return self._heads[k]

    def _table_of(self, k: int) -> tuple[np.ndarray, str]:
        f = self._files[k]
        where = f"{f.points} (the points of {f.path})"
        return _table(self._io.fetch(f.points).read_bytes(), where), where

    def _label(self, k: int) -> np.ndarray:
        """The points of image k on its plane: ids on the image's own grid, 0 beyond it."""
        head, marks = self._size_of(k), self._marks
        table, where = self._table_of(k)
        pixels = _pixels(table, marks.yx, marks.half)
        on = _on(pixels, head)
        if not on.all():
            n = int(np.flatnonzero(~on)[0])
            raise ValueError(f"{where}: {int((~on).sum())} of its points are not on the image, the first on line "
                             f"{n + 1} of its points ({table[n, 0]:.9g},{table[n, 1]:.9g}); a point off its image "
                             f"is not moved onto it. {_fit(table, head, marks.half)}. Check params.columns and "
                             "params.origin against that")
        out = np.zeros(self._plane, np.uint16)
        out[:head.h, :head.w] = _mark(pixels, head, marks.radius)
        return out

    def _undecided(self) -> None:
        """The error of a label bound without `columns`: how the first table lies on its image either way."""
        f = self._files[0]
        head = self._size_of(0)
        image = _use(self._io, f, lambda tif: np.asarray(_page(tif, f).asarray()), PIECE)
        table, where = self._table_of(0)
        raise ValueError("params.columns is required with params.points: 'yx' when a line of the CSV is "
                         "row,column of the image, 'xy' when it is column,row; the files do not say. Of the "
                         f"array's first image, {where}: {_fit(table, head, self._marks.half, image)}. Points lie "
                         "on what they mark (for spots, where the image is brighter than its mean), and a table "
                         "of an image that is not square fits one way only when its points reach past the "
                         "shorter side")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _box(params: dict, key: str) -> Size | None:
    value = params.get(key)
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 2 and all(map(_whole, value))):
        raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, size = _box(p, "canvas"), _box(p, "size")
    glob, count, template = p.get("glob"), p.get("count"), p.get("points")
    columns, origin, radius = p.get("columns"), p.get("origin", "centre"), p.get("radius", 0)
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if canvas is not None and size is not None:
        raise ValueError("params.canvas and params.size are given together; an array is either every file on "
                         "planes of one canvas (canvas) or the files of one size as they are (size)")
    if template is None:
        if given := [k for k in LABEL_ONLY if k in p]:
            raise ValueError(f"params {given} belong to a label, which params.points makes of the array (the "
                             "place of an image's CSV relative to the image's folder, e.g. '../y/{name}.csv'); "
                             "leave them out for the images")
    elif not isinstance(template, str) or "{name}" not in template:
        raise ValueError("params.points must be the place of an image's CSV relative to the image's folder, with "
                         "{name} for the image's file name without its extension, such as '../y/{name}.csv', "
                         f"got {template!r}")
    if columns is not None and columns not in COLUMNS:
        raise ValueError(f"params.columns must be one of {COLUMNS}, got {columns!r}")
    if origin not in ORIGINS:
        raise ValueError(f"params.origin must be one of {ORIGINS}, got {origin!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels, 0 to {MAX_RADIUS}, got {radius!r}")
    marks = None if template is None else _Marks(columns != "xy", 0.5 if origin == "centre" else 0.0, radius)

    if not src.urls:
        raise ValueError(f"{TAKES}, got no url")
    repository = [_repository(u) for u in src.urls]
    if any(repository):
        if len(src.urls) != 1:
            raise ValueError(f"{TAKES}, got {list(src.urls)}")
        files, offer = _from_listing(io, src.urls[0], *repository[0], glob, template)
    else:
        if glob is not None:
            raise ValueError("params.glob chooses the files of a repository's listing, and the urls are plain "
                             f"files; {TAKES}")
        files, offer = _given(list(src.urls), template), ""

    def counted(chosen: list[_File], offered: str) -> list[_File]:
        if count is not None and len(chosen) != count:
            raise ValueError(f"{len(chosen)} files are selected ({_some([f.path for f in chosen])}), not "
                             f"params.count {count}: the repository changed, or the binding is wrong; {offered}")
        return chosen

    if canvas is not None:      # nothing to measure
        return _Planes(io, counted(files, offer), None, canvas, marks, columns)

    heads = _measure(io, files)
    offered = _offered(files, heads)
    if size is None:
        sizes = {(head.h, head.w) for head in heads}
        if len(sizes) > 1:
            raise ValueError("the array's files are of several sizes, and an array has one shape. Give "
                             "params.size [height, width] for the files of exactly that size as they are (one "
                             "array per size), or params.canvas [height, width] for every file on planes of that "
                             "size, each unchanged at the top left with 0 beyond it (open then reads no header "
                             f"but the first file's). Of the files chosen, {offered}")
        size = sizes.pop()
    kept = [i for i, head in enumerate(heads) if (head.h, head.w) == size]
    if not kept:
        raise ValueError(f"no file measures params.size {size[0]}x{size[1]} (height x width); {offered}")
    if len({heads[i].dtype for i in kept}) > 1:
        raise ValueError(f"the files of {size[0]}x{size[1]} (height x width) are of several types, and an array "
                         f"has one: choose the files of one type (a narrower params.glob); {offered}")
    return _Planes(io, counted([files[i] for i in kept], offered), [heads[i] for i in kept], size, marks, columns)
