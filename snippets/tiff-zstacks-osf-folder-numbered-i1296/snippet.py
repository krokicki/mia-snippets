"""Numbered grey z stacks, one multi-page TIFF per stack, in the folders of an OSF project (osf.io), found through
the OSF API's listing of the project's storage and presented one after another along z as one zyx array.

The url is the page of a project's storage, https://osf.io/<node>/files/<provider> (a binding's urls are on the
record's hosts, and a record of an OSF project has `osf.io`). The page lists nothing: it is the OSF web app, the
same bytes for every project, which asks the OSF API for the files in the browser. So the project and its storage
are read from the url, and the listing is asked of the API at https://api.osf.io/v2/nodes/<node>/files/<provider>/:
a JSON:API document, not an HTML index, so `io.list` and a glob url cannot read it. The API's listing of one
folder, .../<provider>/<folder id>/, is taken as the url too, for a record whose hosts include `api.osf.io`.
`open_array` reads the listing (every page, `links.next`) and those of the subfolders `params.glob` or
`params.partner` can match, and chooses the files whose path below the bound folder matches the glob.

The files are ordered by the number that ends each name before its extension, as a whole number
(`synthetic_CTCTRIC_2.tif` before `synthetic_CTCTRIC_10.tif`): not by name as text, and not in the listing's
order, which is neither. `params.partner` is the glob of the array this one pairs with (the masks of the images,
the images of the masks), whose names may differ in everything but that number, in another folder too: only the
numbers that both globs have are kept, so stack k of an image array and stack k of its mask array are the files
of one number.

Every file is one stack of the same depth, height and width (the first file's: a file that differs raises when
it is read), so stack k is the z planes k * depth to (k + 1) * depth - 1. A file whose pages are each one
uncompressed run of bytes is read by range, only the rows a region asks for; any other page is decoded whole by
tifffile. Each file is read from its storage url (`links.upload` of its listing entry, files.osf.io or a
regional files.<region>.osf.io: the address that https://osf.io/download/<id>/ redirects to).
"""
import json
import re
from fnmatch import fnmatchcase
from operator import index
from typing import BinaryIO, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zstacks-osf-folder-numbered-i1296"
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder
RUNS = 8            # runs of numbers an error spells out
BATCH = 64 << 20    # bytes of row bands asked of the host in one call
Z_AXES = "ZQI"      # tifffile page axes read as z: named Z, or not named by the file (Q, I)
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9, "inch": 25.4e6}        # ImageJ's `unit=`, in nm; µ as U+00B5 and as the Greek letter
PIXEL_TOLERANCE = 1e-3                      # relative difference in voxel size that counts as another voxel size
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider> "
         "(<provider> is osfstorage for the files kept on OSF itself), or the OSF API's listing of that storage "
         "or of a folder in it, https://api.osf.io/v2/nodes/<node>/files/<provider>/ or "
         ".../<provider>/<folder id>/")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"
# the number that ends a file's name before its extension(s): 12 of stack_12.tif and of stack_12.ome.tif
NUMBER = re.compile(r"(\d+)(?:\.[A-Za-z][A-Za-z0-9]*)*$")


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. images/synthetic_CTCTRIC_0.tif
    url: str        # where its bytes are


class _Head(NamedTuple):
    """What one file is, from its IFDs."""
    shape: tuple[int, int, int]             # depth, height, width
    dtype: np.dtype                         # in native byte order
    voxel: dict[str, float] | None          # nm along y and x (and z), when the file states a unit of length
    stored: np.dtype | None                 # the type a plane's bytes are stored in, when `starts` says where
    starts: tuple[int, ...]                 # the byte each plane starts at, when every plane is one run of rows


class _Opened(NamedTuple):
    k: int
    fh: BinaryIO
    tif: tifffile.TiffFile
    pages: list[tifffile.TiffPage]
    head: _Head
    staged: bool                            # the host serves no ranges: the file was taken whole


# ---------------------------------------------------------------------------------------------- the listing


def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _entries(io: IO, url: str, left: list[int]) -> list[dict]:
    """The entries of the folder listing at `url`, all its pages. The API answers no range request, so each page
    is taken whole."""
    entries: list[dict] = []
    seen: set[str] = set()
    while url is not None:
        if url in seen:
            raise ValueError(f"{url}: the listing's links.next leads back to a page already read")
        if left[0] == 0:
            raise ValueError(f"the listing takes more than {PAGES} pages; bind a folder further down, or give a "
                             "params.glob that starts with the folder's path")
        seen.add(url)
        left[0] -= 1
        data = io.fetch(url).read_bytes()
        try:
            doc = json.loads(data)
        except ValueError:
            doc = None
        if not isinstance(_at(doc, "data"), list):
            raise ValueError(f"{url} is not an OSF file listing (a JSON document with a `data` list; it starts "
                             f"{data[:60]!r}); {TAKES}")
        entries += [e for e in doc["data"] if isinstance(e, dict)]
        nxt = _at(doc, "links", "next")
        url = nxt if isinstance(nxt, str) and nxt else None
    return entries


def _sized(url: str) -> str:
    """A listing url asking for PAGE entries a page."""
    return f"{url}{'&' if '?' in url else '?'}page[size]={PAGE}"


def _listing(io: IO, url: str) -> str:
    """The address of the listing that the bound `url` stands for: the url itself, or for the page of a project's
    storage in the OSF web app (https://osf.io/<node>/files/<provider>) the API's listing of that storage."""
    page = WEB_PAGE.fullmatch(url)
    if page is None:
        return url          # the API's listing, as it is given
    # The page is fetched although it lists nothing (the web app's shell, the same for every project): the
    # harness records the validators of a bound url as the array's source, and keeps the page in the dataset
    # cache with the listing, where a job without the hosts finds both. It costs osf.io one small file an open.
    io.fetch(url)
    return _sized(f"{API}/{page[1]}/files/{page[2]}/")


def _literal(glob: str) -> str:
    """The text a glob begins with, before its first wildcard."""
    return glob[:min([glob.find(c) for c in GLOB_CHARS if c in glob] or [len(glob)])]


def _walk(io: IO, url: str, globs: list[str]) -> tuple[list[_File], list[str]]:
    """The files below the folder whose listing is at `url`, and the subfolders not listed because no path in
    them can match one of `globs` (a folder whose path does not begin as any of them does before its first
    wildcard). Without globs every folder is listed."""
    literals = [_literal(g) for g in globs] or [""]
    files: list[_File] = []
    unlisted: list[str] = []
    left = [PAGES]
    todo = [(url, "")]
    while todo:
        page, folder = todo.pop()
        for e in _entries(io, page, left):
            name, kind = _at(e, "attributes", "name"), _at(e, "attributes", "kind")
            if not isinstance(name, str) or not name or "/" in name:
                raise ValueError(f"{page}: an entry of the listing has no usable attributes.name ({name!r})")
            if kind == "folder":
                sub, href = f"{folder}{name}/", _at(e, "relationships", "files", "links", "related", "href")
                if not isinstance(href, str):
                    raise ValueError(f"{page}: the folder {sub} has no relationships.files link to its listing")
                if any(sub.startswith(lit) or lit.startswith(sub) for lit in literals):
                    todo.append((_sized(href), sub))
                else:
                    unlisted.append(sub)
            else:
                # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/,
                # redirects to. Read there, a file costs osf.io no request
                target = _at(e, "links", "upload") or _at(e, "links", "download")
                if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                    raise ValueError(f"{page}: the file {folder}{name} has no links.upload or links.download url")
                files.append(_File(f"{folder}{name}", target))
    return sorted(files), sorted(unlisted)


def _offer(files: list[_File], unlisted: list[str]) -> str:
    """What a listing offers a glob, for an error: its folders, the number of files in each and the first
    names."""
    names: dict[str, list[str]] = {}
    for f in files:
        folder, _, name = f.path.rpartition("/")
        names.setdefault(folder, []).append(name)
    shown = [f"{folder + '/' if folder else '(the folder itself)'} ({len(ns)} files: {', '.join(ns[:NAMED])}"
             f"{', ...' if len(ns) > NAMED else ''})" for folder, ns in sorted(names.items())]
    text = ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")
    text = text or "no file in the folders listed"
    if unlisted:
        text += (f"; not listed, as neither params.glob nor params.partner can match in them: "
                 f"{', '.join(unlisted[:LISTED])}{', ...' if len(unlisted) > LISTED else ''}")
    return text


# ------------------------------------------------------------------------------------ the files of the array


def _number(path: str) -> int | None:
    """The number that ends the file's name before its extension, None when the name has none there."""
    found = NUMBER.search(path.rsplit("/", 1)[-1])
    return int(found[1]) if found else None


def _spans(numbers: list[int]) -> str:
    """Sorted numbers as their runs: 0..57, 59, 61..199."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    text = ", ".join(str(a) if a == b else f"{a}..{b}" for a, b in runs[:RUNS])
    return text + (f", ... ({len(runs)} runs, the last number {runs[-1][1]})" if len(runs) > RUNS else "")


def _numbered(files: list[_File], unlisted: list[str], glob: str, param: str) -> dict[int, _File]:
    """The files `glob` matches, by the number that ends each name."""
    matched = [f for f in files if fnmatchcase(f.path, glob)]
    if not matched:
        raise ValueError(f"no file matches params.{param} {glob!r}; the folder has {_offer(files, unlisted)}")
    bare = [f.path for f in matched if _number(f.path) is None]
    if bare:
        raise ValueError(f"{len(bare)} of the {len(matched)} files params.{param} {glob!r} matches have no number "
                         f"at the end of their name, before the extension (e.g. {bare[0]}). {NAME} orders the "
                         "stacks, and pairs an array with its partner, by that number (<text><n>.tif); give a "
                         "glob that matches numbered files only")
    by: dict[int, _File] = {}
    for f in matched:
        n = _number(f.path)
        if n in by:
            raise ValueError(f"params.{param} {glob!r} matches two files of the number {n}: {by[n].path} and "
                             f"{f.path}. A number names one stack of the array; give a glob that matches one "
                             "file per number (one folder, one name prefix)")
        by[n] = f
    return by


def _choose(files: list[_File], unlisted: list[str], glob: str, partner: str | None,
            count: int | None) -> list[_File]:
    """The array's files in stack order: by number, those whose number the partner has too."""
    mine = _numbered(files, unlisted, glob, "glob")
    numbers = sorted(mine)
    said = f"params.glob {glob!r} matches {len(mine)} files, numbered {_spans(numbers)}"
    if partner is not None:
        theirs = _numbered(files, unlisted, partner, "partner")
        numbers = [n for n in numbers if n in theirs]
        said += (f"; params.partner {partner!r} matches {len(theirs)}, numbered {_spans(sorted(theirs))}; "
                 f"{len(numbers)} numbers are in both" + (f" ({_spans(numbers)})" if numbers else ""))
        if not numbers:
            raise ValueError(f"no file of the array has a partner: {said}. A file pairs with the partner's file "
                             f"of the same number, e.g. {mine[min(mine)].path} (number {min(mine)}) with a file "
                             f"that ends in {min(mine)} before its extension")
    if count is not None and count != len(numbers):
        raise ValueError(f"params.count is {count}, but the array has {len(numbers)} files: {said}")
    return [mine[n] for n in numbers]


# ------------------------------------------------------------------------------------------------ one file


def _voxel(tif: tifffile.TiffFile, first: tifffile.TiffPage) -> dict[str, float] | None:
    """y and x in nm (and z, when the description gives `spacing`), for an ImageJ TIFF whose description names a
    unit of length: ImageJ writes the calibration as X/YResolution in pixels per that unit. Without such a unit
    the resolution tags describe a print size, or nothing (1/1, no unit): None."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta:
        return None
    unit = str(meta.get("unit", "")).strip().replace("\\u00B5", "µ").replace("\\u00b5", "µ")
    nm = UNIT_NM.get(unit) or UNIT_NM.get(unit.lower())
    y, x = (first.tags[name].value if name in first.tags else (0, 0) for name in ("YResolution", "XResolution"))
    if not nm or not all(y) or not all(x):
        return None
    out = {"y": nm * y[1] / y[0], "x": nm * x[1] / x[0]}
    spacing = meta.get("spacing")
    if isinstance(spacing, (int, float)) and not isinstance(spacing, bool) and spacing > 0:
        out = {"z": nm * float(spacing)} | out
    return out


def _same_voxel(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return a.keys() == b.keys() and all(abs(a[k] - b[k]) <= PIXEL_TOLERANCE * b[k] for k in b)


def _run(page: tifffile.TiffPage, plane: int, size: int) -> int | None:
    """Where the page's rows start, when they are one run of `plane` bytes, row after row, inside the file:
    uncompressed samples of whole bytes in strips that follow each other. None for any other page."""
    offsets, counts = list(page.dataoffsets), list(page.databytecounts)
    if (int(page.compression) != 1 or page.is_tiled or int(page.predictor) != 1 or int(page.fillorder) != 1
            or page.samplesperpixel != 1 or page.dtype is None or page.bitspersample != 8 * page.dtype.itemsize
            or not offsets or len(offsets) != len(counts) or sum(counts) != plane
            or any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1))
            or offsets[0] < 8 or offsets[0] + plane > size):
        return None
    return int(offsets[0])


def _head(tif: tifffile.TiffFile, size: int, path: str) -> tuple[_Head, list[tifffile.TiffPage]]:
    """What the file is and its pages, one per plane: one series of single-sample pages along z, or one page."""
    if len(tif.series) != 1:
        raise ValueError(f"{path}: {len(tif.series)} series ("
                         + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:NAMED])
                         + f"); {NAME} reads files of one series, so that no image of a file is passed over")
    s = tif.series[0]
    axes, shape = s.axes, tuple(int(n) for n in s.shape)
    if axes == "YX":
        shape = (1,) + shape
    elif len(axes) != 3 or axes[1:] != "YX" or axes[0] not in Z_AXES:
        raise ValueError(f"{path}: tifffile axes {axes!r} {shape}; {NAME} reads one grey z stack per file (axes "
                         "YX, ZYX, or pages the file gives no axis), not channels, time points or colour samples")
    if len(s.pages) != shape[0] or any(p is None for p in s.pages):
        raise ValueError(f"{path}: series[0] {axes} {shape} is not stored as one YX page per plane "
                         f"({len(s.pages)} pages)")
    pages = [p.aspage() for p in s.pages]       # each page's own IFD, not the first page's taken for all
    dtype = np.dtype(pages[0].dtype)
    for i, p in enumerate(pages):
        if tuple(p.shape) != shape[1:] or p.dtype is None or np.dtype(p.dtype) != dtype:
            raise ValueError(f"{path}: page {i} is {tuple(p.shape)} {p.dtype} and page 0 {shape[1:]} {dtype}; "
                             "the planes of a stack have one height, width and dtype")
    plane = shape[1] * shape[2] * dtype.itemsize
    starts = [_run(p, plane, size) for p in pages]
    direct = all(start is not None for start in starts)
    head = _Head(shape, dtype.newbyteorder("="), _voxel(tif, pages[0]),
                 dtype.newbyteorder(tif.byteorder) if direct else None, tuple(starts) if direct else ())
    return head, pages


def _open(io: IO, f: _File, k: int) -> _Opened:
    """The file open for reading by range, with what its IFDs say; where the host serves no ranges (which the
    first read tells), the file staged whole."""
    for staged in (False, True):
        try:
            fh = open(io.fetch(f.url), "rb") if staged else io.open(f.url)
            try:
                size = fh.seek(0, 2)
                fh.seek(0)
                try:
                    tif = tifffile.TiffFile(fh)
                except tifffile.TiffFileError as e:
                    raise ValueError(f"{f.path} ({f.url}) is not read as a TIFF ({e}); give a params.glob "
                                     "that leaves it out") from None
                try:
                    head, pages = _head(tif, size, f.path)
                except BaseException:
                    tif.close()
                    raise
                return _Opened(k, fh, tif, pages, head, staged)
            except BaseException:
                fh.close()
                raise
        except NeedsFetch:
            if staged:
                raise
    raise AssertionError("unreachable")


def _close(opened: _Opened) -> None:
    opened.tif.close()
    opened.fh.close()


# ------------------------------------------------------------------------------------------------ the array


def _indices(pick: int | slice, n: int) -> range:
    """The indices along an axis of length n that a region names; an integer out of range raises IndexError."""
    if isinstance(pick, slice):
        return range(n)[pick]
    i = range(n)[index(pick)]
    return range(i, i + 1)


class _Stacks:
    """The files one after another along z, each a stack of the first file's shape. The file last read stays
    open."""
    axes = "zyx"

    def __init__(self, io: IO, files: list[_File]):
        self._io, self._files = io, files
        self._opened: _Opened | None = None
        head = self._file(0).head
        self._first = head
        self.dtype: np.dtype = head.dtype
        self.voxel_size_nm: dict[str, float] | None = head.voxel
        self.shape: tuple[int, ...] = (len(files) * head.shape[0], head.shape[1], head.shape[2])
        # by range, a region costs the rows it lies in (in the harness's 1 MiB blocks), not its plane; a page
        # that has to be decoded costs the plane; a file staged with io.fetch (a host that serves no ranges)
        # has been paid for whole
        self.access = "file" if self._opened.staged else "chunk" if head.stored is not None else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        if getattr(self, "_opened", None) is not None:
            _close(self._opened)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks = [region.get(a, slice(None)) for a in self.axes]
        zs, ys, xs = (_indices(p, n) for p, n in zip(picks, self.shape))
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if len(zs) and len(ys) and len(xs):
            rows, cols = np.asarray(ys), np.asarray(xs)
            lo, hi = int(rows.min()), int(rows.max()) + 1
            depth = self._first.shape[0]
            of_file: dict[int, list[int]] = {}      # file -> the places in `out` of its planes
            for i, z in enumerate(zs):
                of_file.setdefault(z // depth, []).append(i)
            for k, places in of_file.items():
                bands = self._bands(k, [zs[i] % depth for i in places], lo, hi)
                for i, band in zip(places, bands):
                    out[i] = band[np.ix_(rows - lo, cols)]
        return out[tuple(slice(None) if isinstance(p, slice) else 0 for p in picks)]

    def _bands(self, k: int, planes: list[int], lo: int, hi: int) -> Iterator[np.ndarray]:
        """Rows lo..hi-1 of each of `planes` of file k, at the file's width."""
        opened = self._file(k)
        f, head = self._files[k], opened.head
        _, height, width = head.shape
        if head.stored is None:         # compressed, tiled or packed: tifffile decodes the page
            for p in planes:
                whole = np.asarray(opened.pages[p].asarray())
                if whole.shape != (height, width):
                    raise ValueError(f"{f.path}: page {p} decodes to {whole.shape}, not {(height, width)}")
                yield whole[lo:hi]
            return
        row = width * head.stored.itemsize
        spans = [(head.starts[p] + lo * row, head.starts[p] + hi * row) for p in planes]
        many = None if opened.staged else getattr(self._io, "read_many", None)
        step = max(1, BATCH // ((hi - lo) * row))       # planes asked for at once
        for at in range(0, len(spans), step):
            batch = spans[at:at + step]
            if many is not None and len(batch) > 1:     # the bands of several planes side by side
                bodies = many([(f.url, start, end) for start, end in batch])
            else:
                bodies = []
                for start, end in batch:
                    opened.fh.seek(start)
                    bodies.append(opened.fh.read(end - start))
            for p, body in zip(planes[at:at + step], bodies):
                if body is None or len(body) != (hi - lo) * row:
                    raise ValueError(f"{f.path} ({f.url}): rows {lo}..{hi - 1} of plane {p} are "
                                     f"{'not there' if body is None else f'{len(body)} bytes'}, not "
                                     f"{(hi - lo) * row} bytes")
                yield np.frombuffer(body, head.stored).reshape(hi - lo, width)

    def _file(self, k: int) -> _Opened:
        """File k open, its header checked against the first file's."""
        if self._opened is not None and self._opened.k == k:
            return self._opened
        if self._opened is not None:
            _close(self._opened)
            self._opened = None
        opened = _open(self._io, self._files[k], k)
        if k:
            try:
                self._check(k, opened.head)
            except BaseException:
                _close(opened)
                raise
        self._opened = opened
        return opened

    def _check(self, k: int, head: _Head) -> None:
        f, first = self._files[k], self._files[0]
        if head.shape != self._first.shape:
            raise ValueError(f"{f.path}: the file is {list(head.shape)} (depth, height, width) and the first "
                             f"file, {first.path}, {list(self._first.shape)}. {NAME} presents stacks of one "
                             "shape, each at its own z planes; give a params.glob that takes the files of one "
                             "shape (and the same numbers by params.partner on the array that pairs with it)")
        if head.dtype != self.dtype:
            raise ValueError(f"{f.path}: dtype {head.dtype} differs from the first file's {self.dtype} "
                             f"({first.path}); the files of one array have one dtype: bind the files of each "
                             "dtype as their own array (another glob)")
        if not _same_voxel(head.voxel, self.voxel_size_nm):
            raise ValueError(f"{f.path}: voxel size {head.voxel} nm differs from the first file's "
                             f"{self.voxel_size_nm} ({first.path}); an array states one voxel size: bind the "
                             "files of each as their own array (another glob)")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, partner, count = p.get("glob"), p.get("partner"), p.get("count")
    for param, value in (("glob", glob), ("partner", partner)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{param} must be a pattern over the file paths below the folder, such as "
                             f"'images/synthetic_CTCTRIC_*.tif', got {value!r}")
    if partner is not None and partner == glob:
        raise ValueError(f"params.partner {partner!r} is params.glob itself; it is the glob of the other array, "
                         "the one this array pairs with (the masks' glob on the images, the images' on the masks)")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, the number of files (stacks) of the "
                         f"array, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")

    globs = [g for g in (glob, partner) if g is not None]
    files, unlisted = _walk(io, _listing(io, src.urls[0]), globs if glob is not None else [])
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'images/synthetic_CTCTRIC_*.tif'; the folder has {_offer(files, unlisted)}")
    return _Stacks(io, _choose(files, unlisted, glob, partner, count))
