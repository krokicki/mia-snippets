"""The single-page 8-bit RGB TIFFs of a Hugging Face Hub dataset repository, found through the repository's own
file listing, one file per z plane with red, green and blue as the c axis (`zcyx`, uint8), where the files differ
in height and width.

The url is the Hub's repo-info document, `https://huggingface.co/api/datasets/<owner>/<repo>` (or
`.../<repo>/revision/<revision>`), best asked for as `...?expand[]=siblings&expand[]=sha`, which leaves out what
changes from day to day (the download count). It is a JSON object whose `siblings` are `{"rfilename": <path in
the repository>}`, one per file of the repository, all in one answer, and whose `sha` is the commit they are of.
A Hub repository has no directory index (a GET of `resolve/<revision>/<folder>/` is 404), so `io.list` and a glob
url cannot stand for its files.

The files of the array are the paths that `params.glob` matches (fnmatch over the whole path, `*` crosses `/`),
sorted, and file k is plane k. A file's url is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`: the
commit the listing is of, so the listing and the files are of one state of the repository.

An array has one shape and a file's height and width are in its TIFF header only, so the binding says how the
array gets its shape:

- `params.canvas` [height, width]: every file, unchanged at the top left of a plane of that size, 0 beyond it.
  Open reads the listing and the first file's header, nothing else; a file larger than the canvas raises when
  its plane is read. Nothing is cropped or resampled.
- `params.size` [height, width]: the files of exactly that size, each plane its file and nothing added (one
  array per size). Open measures: it reads the header of every file the glob matches.
- `params.within` and `params.larger_than` divide the files by measured size into several canvases, each close
  to its files. They measure too.
- neither `canvas` nor `size`: open measures and raises with what the files offer: their heights and widths, the
  most frequent sizes, the canvas that holds them all and boxes that hold most of them.

`read` decodes the rows it is asked for: of an uncompressed file those rows, of a compressed one the strips that
hold them. A file of at most 8 MiB is staged whole for that (and stays in the dataset cache); a longer one is
read by range.
"""
import json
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
BLOCK = 1 << 20      # a header read by range costs the file's first block: a file up to this long is staged whole
PIECE = 8 * BLOCK    # a file up to this long is one request when staged whole: `read` stages it
PARALLEL = 4         # headers measured at once
NAMED = 6            # names or sizes an error gives
LISTED = 40          # folders an error lists
SHARES = (0.5, 0.75, 0.9)   # the shares of the files' heights and widths whose boxes an error offers `within`
TAKES = ("this snippet takes one url, the repo-info document of a Hugging Face Hub dataset repository, "
         "https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha (or "
         ".../<repo>/revision/<revision>?...; no '::'; the files are chosen by params.glob)")
T = TypeVar("T")
Size = tuple[int, int]      # (height, width)


class _File(NamedTuple):
    path: str       # in the repository, e.g. cell_40x/cancer/type4_40x_1_cell_10.tif
    url: str        # where its bytes are


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _repository(url: str) -> tuple[str, str | None]:
    """(`<origin>/datasets/<owner>/<repo>/resolve/`, the revision the url names or None) of a repo-info url."""
    scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
    host, _, path = rest.partition("/")
    parts = path.rstrip("/").split("/")     # api, datasets, <owner>, <repo>[, revision, <revision>]
    if not (sep and scheme in ("http", "https") and host and all(parts) and parts[:2] == ["api", "datasets"]
            and (len(parts) == 4 or (len(parts) == 6 and parts[4] == "revision"))):
        raise ValueError(f"{TAKES}, got {url}")
    return f"{scheme}://{host}/datasets/{parts[2]}/{parts[3]}/resolve/", parts[5] if len(parts) == 6 else None


def _listing(io: IO, url: str) -> tuple[list[str], str | None]:
    """(every path of the repository, sorted; the commit they are of, when the document states it)."""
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
    """What the repository offers a glob: its folders, each with the number of files directly in it and their
    name endings."""
    folders: dict[str, Counter[str]] = {}
    for p in paths:
        folder, _, name = p.rpartition("/")
        folders.setdefault(folder + "/" if folder else "(the top folder)", Counter())[
            name.rpartition(".")[2].lower() if "." in name[1:] else "(none)"] += 1
    listed = sorted(folders.items())
    return (f"the repository holds {len(paths)} files in {len(listed)} folders: "
            + "; ".join(f"{f} {sum(c.values())} files ({', '.join(f'{e} x{n}' for e, n in sorted(c.items()))})"
                        for f, c in listed[:LISTED])
            + (f"; ... ({len(listed) - LISTED} more folders)" if len(listed) > LISTED else "")
            + ". A glob is matched against the whole path and its * crosses '/': <folder>/*.tif takes the "
              "files of a folder and of the folders below it")


def _choose(paths: list[str], base: str, glob: object) -> list[_File]:
    """The files the glob matches, sorted by path."""
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the paths of the repository's files, "
                         f"such as 'images/*.tif', got {glob!r}; {_offer(paths)}")
    chosen = [p for p in paths if fnmatchcase(p, glob)]
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {_offer(paths)}")
    return [_File(p, base + "/".join(_quote(part) for part in p.split("/"))) for p in chosen]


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
        raise ValueError(f"{f.path} ({f.url}) is not a TIFF file ({e}); leave it out with a narrower "
                         "params.glob") from None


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
    """The one page of a single-page 8-bit RGB TIFF; any other file raises, saying what it holds."""
    pages = len(tif.pages)
    page = tif.pages[0]
    if (pages != 1 or page.axes not in ("YXS", "SYX") or page.samplesperpixel != 3 or page.dtype != np.uint8
            or page.photometric != tifffile.PHOTOMETRIC.RGB):
        raise ValueError(f"{f.path} ({f.url}): a TIFF of {pages} page{'s' if pages != 1 else ''}, the first "
                         f"{page.dtype} {page.axes} {tuple(page.shape)}, photometric {page.photometric.name}; this "
                         "snippet reads single-page 8-bit RGB TIFFs (three samples per pixel) only. Leave the "
                         "file out with a narrower params.glob")
    return page


def _size(tif: tifffile.TiffFile, f: _File) -> Size:
    page = _page(tif, f)
    return int(page.imagelength), int(page.imagewidth)


def _measure(io: IO, files: list[_File]) -> list[Size]:
    """The height and width of every file, from its TIFF header, several files at once."""
    def measure(f: _File) -> Size:
        return _use(io, f, lambda tif: _size(tif, f), BLOCK)

    if len(files) < 2:
        return [measure(f) for f in files]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(measure, files))


def _fits(hw: Size, box: Size) -> bool:
    return hw[0] <= box[0] and hw[1] <= box[1]


def _fill(sizes: list[Size], box: Size) -> str:
    """The share of planes of `box` that is not a file's pixels, for an error: `37%`."""
    return f"{1 - sum(h * w for h, w in sizes) / (len(sizes) * box[0] * box[1]):.0%}"


def _offered(files: list[_File], sizes: list[Size]) -> str:
    """What measured files offer `canvas`, `size`, `within` and `larger_than`."""
    n = len(sizes)
    hs, ws = sorted(h for h, _ in sizes), sorted(w for _, w in sizes)
    box = (hs[-1], ws[-1])
    counts = sorted(Counter(sizes).items(), key=lambda item: (-item[1], item[0]))
    tall = max(range(n), key=lambda i: sizes[i][0])
    wide = max(range(n), key=lambda i: sizes[i][1])
    text = (f"the {n} files are {hs[0]} to {hs[-1]} pixels high (median {hs[n // 2]}) and {ws[0]} to {ws[-1]} wide "
            f"(median {ws[n // 2]}), in {len(counts)} different sizes (height x width, the most frequent first: "
            + ", ".join(f"{h}x{w} x{k}" for (h, w), k in counts[:NAMED]) + (", ..." if len(counts) > NAMED else "")
            + f"); the tallest is {files[tall].path} ({sizes[tall][0]}x{sizes[tall][1]}), the widest "
            f"{files[wide].path} ({sizes[wide][0]}x{sizes[wide][1]}). The smallest canvas that holds them all is "
            f"canvas: [{box[0]}, {box[1]}], of which {_fill(sizes, box)} would be fill")
    parts = []
    for share in SHARES:
        k = min(n - 1, int(share * n))
        inner = (hs[k], ws[k])
        held = [hw for hw in sizes if _fits(hw, inner)]
        if inner != box and held and not any(p.startswith(f"[{inner[0]}, {inner[1]}]") for p in parts):
            parts.append(f"[{inner[0]}, {inner[1]}] holds {len(held)} of them ({_fill(held, inner)} fill)")
    if parts:
        text += ("; smaller boxes, for params.within with that canvas and params.larger_than for the rest: "
                 + ", ".join(parts))
    return text


class _Planes:
    """One file per z plane, each at the top left of its plane and 0 beyond it; R, G, B as c."""
    axes = "zcyx"
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None        # the resolution tags of such files are the writer's default or a print density

    def __init__(self, io: IO, files: list[_File], sizes: list[Size] | None, plane: Size) -> None:
        self._io, self._files, self._sizes, self._plane = io, files, sizes, plane
        self.shape = (len(files), 3, *plane)
        # the first file is checked now: it is a picture this snippet reads and fits its plane
        pieces = _use(io, files[0], lambda tif: self._in_pieces(self._checked(0, tif)), BLOCK)
        # the first file's: a region costs the whole file when it is staged whole or is one compressed strip, and
        # the strips or rows that hold it when the file is read by range
        self.access = "chunk" if pieces and _ranged(io, files[0], PIECE) else "plane"
        self._strips: tuple[int, dict[int, np.ndarray]] = (-1, {})   # decoded strips of the last file read
        self._whole: tuple[int, np.ndarray] | None = None            # the last file decoded whole, as (Y, X, 3)

    @staticmethod
    def _striped(page: tifffile.TiffPage) -> bool:
        """Whether the page can be decoded strip by strip: pixel-interleaved samples in strips."""
        return not page.is_tiled and page.axes == "YXS"

    @staticmethod
    def _plain(page: tifffile.TiffPage) -> bool:
        """Whether the strips hold the samples as they are, so that single rows can be asked for."""
        return page.compression == 1 and page.predictor == 1 and page.fillorder == 1

    @classmethod
    def _in_pieces(cls, page: tifffile.TiffPage) -> bool:
        return cls._striped(page) and (cls._plain(page) or len(page.dataoffsets) > 1)

    def _checked(self, k: int, tif: tifffile.TiffFile) -> tifffile.TiffPage:
        """The page of file k, which must be an 8-bit RGB picture of the size its plane expects."""
        f, (H, W) = self._files[k], self._plane
        page = _page(tif, f)
        h, w = int(page.imagelength), int(page.imagewidth)
        if self._sizes is not None and (h, w) != self._sizes[k]:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {h}x{w} (height x width), but open measured "
                             f"{self._sizes[k][0]}x{self._sizes[k][1]}: the file changed while it was read")
        if h > H or w > W:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. Bind without params.canvas once: the "
                             "error then states the heights and widths of all the array's files and the "
                             "smallest canvas that holds them")
        return page

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = tuple(region.get(a, slice(None)) for a in "cyx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(len(self._files))[z], *sel)     # IndexError when out of range, like numpy
        parts = [self._part(k, *sel) for k in range(len(self._files))[z]]
        if not parts:       # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), bool), (3, *self._plane))[sel].shape), self.dtype)
        return np.stack(parts)

    def _part(self, k: int, csel: int | slice, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane k at (csel, ysel, xsel): the file where it lies, 0 beyond its height and width."""
        height, width = self._plane
        ys = np.arange(height)[ysel]        # IndexError when out of range, like numpy
        lo, hi = (int(ys.min()), int(ys.max()) + 1) if ys.size else (0, 0)
        band = np.zeros((3, hi - lo, width), self.dtype)
        if ys.size:
            rows = self._file_rows(k, lo, hi)       # (the rows of [lo, hi) that the file has, its width, 3)
            band[:, :rows.shape[0], :rows.shape[1]] = np.moveaxis(rows, 2, 0)
        return band[:, ys - lo][csel][..., xsel]

    def _file_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k, as many of them as the file has, as (rows, X, 3)."""
        f = self._files[k]

        def rows(tif: tifffile.TiffFile) -> np.ndarray:
            page = self._checked(k, tif)
            h, w = int(page.imagelength), int(page.imagewidth)
            top = min(hi, h)
            if lo >= top:
                return np.empty((0, w, 3), self.dtype)
            if not self._striped(page):     # tiles, or one plane per sample: the page is decoded whole
                if self._whole is None or self._whole[0] != k:
                    a = np.asarray(page.asarray())
                    a = np.moveaxis(a, 0, 2) if page.axes == "SYX" else a
                    if a.shape != (h, w, 3) or a.dtype != self.dtype:
                        raise ValueError(f"{f.path} ({f.url}): the page decodes as {a.dtype} {a.shape} where its "
                                         f"header states {h}x{w} (height x width) of three 8-bit samples")
                    self._whole = (k, a)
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
        """Rows [a, b) of strip s, which holds `rows` rows, as (b - a, w, 3): their bytes alone when the strip is
        plain, else the decoded strip, kept while its file is the one being read."""
        offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
        fh = tif.filehandle
        if self._plain(page):
            if count < rows * w * 3:
                raise ValueError(f"{f.path} ({f.url}): strip {s} is {count} bytes, {rows} rows of {w} RGB pixels "
                                 f"need {rows * w * 3}")
            fh.seek(offset + a * w * 3)
            data = fh.read((b - a) * w * 3)
            if len(data) != (b - a) * w * 3:
                raise ValueError(f"{f.path} ({f.url}): strip {s} ends early")
            return np.frombuffer(data, self.dtype).reshape(b - a, w, 3)
        kept = self._strips[1]
        if s not in kept:
            fh.seek(offset)
            decoded = page.decode(fh.read(count), s)[0] if count else None
            if decoded is None:     # an empty segment: tifffile reads it as 0
                decoded = np.zeros((rows, w, 3), self.dtype)
            if decoded.size != rows * w * 3 or decoded.dtype != self.dtype:
                raise ValueError(f"{f.path} ({f.url}): strip {s} decodes to {decoded.size} {decoded.dtype} "
                                 f"samples, not {rows} rows of {w} RGB pixels")
            kept[s] = decoded.reshape(rows, w, 3)
        return kept[s][a:b]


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
    within, larger_than = _box(p, "within"), _box(p, "larger_than")
    glob, count = p.get("glob"), p.get("count")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if canvas is not None and size is not None:
        raise ValueError("params.canvas and params.size are given together; an array is either every file on "
                         "planes of one canvas (canvas) or the files of one size as they are (size)")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    url = src.urls[0]
    base, revision = _repository(url)
    paths, commit = _listing(io, url)
    if not paths:
        raise ValueError(f"{url}: the repository's listing (`siblings`) is empty: it holds no file")
    # the revision a url names is one path part as the url writes it, so it is not encoded again
    files = _choose(paths, f"{base}{commit or revision or 'main'}/", glob)

    def counted(chosen: list[_File], offered: str) -> list[_File]:
        if count is not None and len(chosen) != count:
            raise ValueError(f"{url}: {len(chosen)} files are selected ({_some([f.path for f in chosen])}), not "
                             f"params.count {count}: the repository changed, or the binding is wrong; {offered}")
        return chosen

    if canvas is not None and within is None and larger_than is None:       # nothing to measure
        return _Planes(io, counted(files, _offer(paths)), None, canvas)

    sizes = _measure(io, files)
    kept = [i for i, hw in enumerate(sizes) if (within is None or _fits(hw, within))
            and (larger_than is None or not _fits(hw, larger_than))]
    if not kept:
        raise ValueError(f"{url}: no file is within params.within {within} and larger than params.larger_than "
                         f"{larger_than}; of the files that params.glob {glob!r} matches, {_offered(files, sizes)}")
    left, left_sizes = [files[i] for i in kept], [sizes[i] for i in kept]
    if canvas is None and size is None:
        raise ValueError(f"{url}: the array needs its one shape. Give params.canvas [height, width] for every "
                         "file on planes of that size, each unchanged at the top left with 0 beyond it (open "
                         "then reads no header but the first file's), or params.size [height, width] for the "
                         "files of exactly that size as they are (one array per size; open measures every file). "
                         f"Of the files selected, {_offered(left, left_sizes)}")
    if size is not None:
        kept = [i for i in kept if sizes[i] == size]
        if not kept:
            raise ValueError(f"{url}: no file measures params.size {size[0]}x{size[1]} (height x width); "
                             f"{_offered(left, left_sizes)}")
    elif large := [i for i in kept if not _fits(sizes[i], canvas)]:
        raise ValueError(f"{url}: {len(large)} of the files selected are larger than params.canvas {canvas[0]}x"
                         f"{canvas[1]} (height x width), e.g. {files[large[0]].path} ({sizes[large[0]][0]}x"
                         f"{sizes[large[0]][1]}); nothing is cropped. {_offered(left, left_sizes)}")
    chosen = counted([files[i] for i in kept], _offered(left, left_sizes))
    return _Planes(io, chosen, [sizes[i] for i in kept], size if size is not None else canvas)
