"""A set of independent grey z stacks of one shape, one multi-page TIFF per stack (pages = z), that lie in a
folder of an OSF project (osf.io), found through the OSF API's listing of the folder and presented as one zyx
array: the stacks follow each other along z in the order of the number in their names.

The url is the OSF API's listing of a project's storage or of a folder in it,
https://api.osf.io/v2/nodes/<node>/files/<provider>/, or the page of that storage in the OSF web app,
https://osf.io/<node>/files/<provider>, for a record whose hosts are `osf.io` alone. The listing is a JSON:API
document and not an HTML index, so `io.list` and a glob url cannot read it: `open_array` reads it (every page,
`links.next`) and the listings of the subfolders `params.glob` can match, and takes the files whose path below
the bound folder matches the glob.

A file's number is the last run of digits in its name before the extension (synthetic_CTCCE_17.tif: 17). The
listing gives the files in no order and names sorted as text are not the order of the numbers (_10 before _2),
so the stacks are ordered by number, whatever else their names are: images/synthetic_CTCCE_<n>.tif and
masks/simulated_CTCCE_<n>.tif bound as two arrays hold the same <n> at the same place. `params.pair`, the other
array's glob, keeps the files whose number the other array has too; `params.count` pins the number of files.

Every stack has one shape, [depth, height, width]: `params.shape`, or the first file's. Stack k (the file with
the k-th smallest number) is the planes k * depth onwards; nothing is padded, cropped or resampled, and a file of
another shape or sample type raises when it is read. Open reads the listing and the first file's header.

A file is read by range from its storage url (`links.upload` of its listing entry). A stack whose planes lie
uncompressed one after another (what tifffile and ImageJ write) is read by byte offset, only the rows asked
for; any other is decoded page by page through tifffile.
"""
import json
import re
from fnmatch import fnmatchcase
from operator import index
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zstacks-osf-folder-numbered-i1199"
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives
Z_AXES = "ZQI"      # tifffile page axes read as z: named Z, or not named by the file (Q, I)
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9}        # an ImageJ description's `unit=`, in nm; µ as U+00B5 and as the Greek letter
PIXEL_TOLERANCE = 1e-3      # relative difference in voxel size that counts as another voxel size
TAKES = ("this snippet takes the OSF API's listing of a project's storage or of a folder in it, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/ (<provider> is "
         "osfstorage for the files kept on OSF itself), or the page of that storage, "
         "https://osf.io/<node>/files/<provider>")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"
NUMBER = re.compile(r"\d+(?=\D*$)")     # the last run of digits of a name


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. images/synthetic_CTCCE_17.tif
    url: str        # where its bytes are


class _Head(NamedTuple):
    """What one file is, from its header."""
    shape: tuple[int, int, int]             # depth, height, width
    dtype: np.dtype                         # in native byte order
    voxel: dict[str, float] | None          # nm along y and x (and z), when an ImageJ header states a unit of length
    stored: np.dtype | None                 # planes one after another from `start` in this dtype; None: by `tif`
    start: int
    tif: tifffile.TiffFile


# ---- the listing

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
    """The text a glob begins with before its first wildcard."""
    return glob[:min([glob.find(c) for c in GLOB_CHARS if c in glob] or [len(glob)])]


def _walk(io: IO, url: str, globs: list[str]) -> tuple[list[_File], list[str]]:
    """The files below the folder whose listing is at `url`, and the subfolders not listed because no path in
    them can match one of `globs` (their path does not begin as a glob's text before its first wildcard does).
    Without globs every subfolder is listed."""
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
                # redirects to. Read there, a read costs osf.io no request
                target = _at(e, "links", "upload") or _at(e, "links", "download")
                if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                    raise ValueError(f"{page}: the file {folder}{name} has no links.upload or links.download url")
                files.append(_File(f"{folder}{name}", target))
    return sorted(files), sorted(unlisted)


def _offer(files: list[_File], unlisted: list[str]) -> str:
    """What a listing offers a glob, for an error: its folders, the number of files in each and the first names."""
    names: dict[str, list[str]] = {}
    for f in files:
        folder, _, name = f.path.rpartition("/")
        names.setdefault(folder, []).append(name)
    shown = [f"{folder + '/' if folder else '(the folder itself)'} ({len(ns)} files: {', '.join(ns[:NAMED])}"
             f"{', ...' if len(ns) > NAMED else ''})" for folder, ns in sorted(names.items())]
    text = ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")
    if unlisted:
        text += (f"; not listed, as no glob of the binding can match in them: {', '.join(unlisted[:LISTED])}"
                 f"{', ...' if len(unlisted) > LISTED else ''}")
    return text or "no file"


def _number(path: str) -> int | None:
    """The number of a file: the last run of digits in its name before the extension, None when it has none."""
    name = path.rpartition("/")[2]
    found = NUMBER.search(name.rpartition(".")[0] or name)
    return int(found[0]) if found else None


def _numbered(files: list[_File], unlisted: list[str], glob: str, param: str) -> dict[int, _File]:
    """The files `glob` matches, by their number. Raises when it matches none, a file has no number or two files
    have one number: the number is the place of a stack in the array."""
    matched = [f for f in files if fnmatchcase(f.path, glob)]
    if not matched:
        raise ValueError(f"no file matches params.{param} {glob!r}; the folder has {_offer(files, unlisted)}")
    bare = [f.path for f in matched if _number(f.path) is None]
    if bare:
        raise ValueError(f"params.{param} {glob!r} matches {len(bare)} files with no number in their name (e.g. "
                         f"{', '.join(bare[:NAMED])}); {NAME} orders the stacks by the last number in the file "
                         "name before the extension, so give a glob that matches numbered files only")
    by_number: dict[int, _File] = {}
    for f in matched:
        other = by_number.setdefault(_number(f.path), f)
        if other is not f:
            raise ValueError(f"params.{param} {glob!r} matches two files with the number {_number(f.path)}: "
                             f"{other.path} and {f.path}. The number (the last run of digits in the name before "
                             "the extension) is the place of a stack in the array, so each may occur once; give "
                             "a glob that takes one folder and one kind of file")
    return by_number


def _span(numbers: list[int]) -> str:
    """A set of numbers for an error: its ends, and whether it is every number between them."""
    lo, hi = min(numbers), max(numbers)
    return f"{lo} to {hi}" + ("" if hi - lo + 1 == len(numbers) else f", {hi - lo + 1 - len(numbers)} of them missing")


def _choose(files: list[_File], unlisted: list[str], glob: str, pair: str | None, count: int | None) -> list[_File]:
    """The array's files in z order: by number."""
    mine = _numbered(files, unlisted, glob, "glob")
    kept = mine
    if pair is not None:
        both = [f.path for f in files if fnmatchcase(f.path, glob) and fnmatchcase(f.path, pair)]
        if both:
            raise ValueError(f"params.pair {pair!r} matches {len(both)} of the files params.glob {glob!r} matches "
                             f"(e.g. {both[0]}); `pair` is the glob of the other array's files (the masks of "
                             "these images, the images of these masks), a file of which has the number of its "
                             "partner here")
        theirs = _numbered(files, unlisted, pair, "pair")
        kept = {n: f for n, f in mine.items() if n in theirs}
        if not kept:
            raise ValueError(f"none of the {len(mine)} files params.glob {glob!r} matches (numbers "
                             f"{_span(list(mine))}) has the number of a file params.pair {pair!r} matches "
                             f"({len(theirs)} files, numbers {_span(list(theirs))})")
    if count is not None and count != len(kept):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(mine)} files (numbers "
                         f"{_span(list(mine))})"
                         + (f", of which {len(kept)} have the number of a file params.pair {pair!r} matches"
                            if pair is not None else "")
                         + f"; the folder has {_offer(files, unlisted)}")
    return [kept[n] for n in sorted(kept)]


# ---- one file

def _voxel(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x in nm (and z, when the description gives `spacing`), for an ImageJ TIFF whose description names a
    unit of length: ImageJ writes the calibration as X/YResolution in pixels per that unit. Any other file's
    resolution tags describe a print size: None."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta:
        return None
    unit = str(meta.get("unit", "")).strip().replace("\\u00B5", "µ").replace("\\u00b5", "µ")
    nm = UNIT_NM.get(unit) or UNIT_NM.get(unit.lower())
    tags = tif.pages.first.tags
    y, x = (tags[name].value if name in tags else (0, 0) for name in ("YResolution", "XResolution"))
    if not nm or len(y) != 2 or len(x) != 2 or not all(y) or not all(x):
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


def _head(fh: BinaryIO, f: _File) -> _Head:
    """The header of one file: one series of single-sample pages along z, or one page."""
    size = fh.seek(0, 2)
    fh.seek(0)
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{f.path} ({f.url}) is not a TIFF file ({e}); give a params.glob that leaves it "
                         "out") from None
    try:
        if len(tif.series) != 1:
            raise ValueError(f"{f.path}: {len(tif.series)} series ("
                             + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:NAMED])
                             + f"); {NAME} reads files of one series, so that no image of a file is passed over")
        s = tif.series[0]
        axes, shape = s.axes, tuple(int(n) for n in s.shape)
        if axes == "YX":
            shape = (1,) + shape
        elif len(axes) != 3 or axes[1:] != "YX" or axes[0] not in Z_AXES:
            raise ValueError(f"{f.path}: tifffile axes {axes!r} {shape}; {NAME} reads one grey z stack per file "
                             "(axes YX, ZYX, or pages the file gives no axis), not channels, time points or "
                             "colour samples")
        first = tif.pages.first
        dtype = np.dtype(s.dtype)
        # tifffile's dataoffset: the pages hold their planes one after another, as they are, from that offset
        start = s.dataoffset
        stored = None
        if (start is not None and first.compression == 1 and dtype.kind in "biuf" and dtype.itemsize in (1, 2, 4, 8)
                and first.bitspersample == 8 * dtype.itemsize
                and start + shape[0] * shape[1] * shape[2] * dtype.itemsize <= size):
            stored = dtype.newbyteorder(tif.byteorder)
        return _Head(shape, dtype.newbyteorder("="), _voxel(tif), stored, start or 0, tif)
    except BaseException:
        tif.close()
        raise


def _opened(io: IO, f: _File) -> tuple[BinaryIO, _Head, bool]:
    """The file open for reading by range and its header; where the host serves no ranges (which the first read
    tells), the file staged whole. The last item says which it was."""
    for staged in (False, True):
        try:
            fh = open(io.fetch(f.url), "rb") if staged else io.open(f.url)
            try:
                return fh, _head(fh, f), staged
            except BaseException:
                fh.close()
                raise
        except NeedsFetch:
            if staged:
                raise
    raise AssertionError("unreachable")


def _close(fh: BinaryIO, head: _Head) -> None:
    head.tif.close()
    fh.close()


# ---- the array

def _indices(pick: int | slice, n: int) -> range:
    """The indices along an axis of length n that a region names; an integer out of range raises IndexError."""
    if isinstance(pick, slice):
        return range(n)[pick]
    i = range(n)[index(pick)]
    return range(i, i + 1)


class _Stacks:
    """Files of one shape, one after another along z. The last file read stays open, and of a file decoded page
    by page the last page is kept, so the patches of one plane cost one decoding."""
    axes = "zyx"

    def __init__(self, io: IO, files: list[_File], shape: tuple[int, int, int] | None):
        self._io, self._files, self._pinned = io, files, shape
        self._open: tuple[int, BinaryIO, _Head] | None = None     # the last file opened
        self._page: tuple[int, int, np.ndarray] | None = None     # the last page decoded: file, plane, pixels
        self._staged = False
        self._stack: tuple[int, int, int] | None = shape
        self.dtype: np.dtype = np.dtype("u1")
        self.voxel_size_nm: dict[str, float] | None = None
        self._file(0)           # sets the stack's shape (without params.shape), dtype and voxel_size_nm: file 0's
        depth, height, width = self._stack
        self.shape: tuple[int, ...] = (len(files) * depth, height, width)
        # a region costs the 1 MiB blocks its rows lie in, which hold a plane or more: no unit below the plane
        # is cheaper. A file staged with io.fetch (a host that serves no ranges) has been paid for whole
        self.access = "file" if self._staged else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        if getattr(self, "_open", None) is not None:
            _close(self._open[1], self._open[2])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks = [region.get(a, slice(None)) for a in self.axes]
        zs, ys, xs = (_indices(p, n) for p, n in zip(picks, self.shape))
        out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            depth = self._stack[0]
            rows, cols = np.asarray(ys), np.asarray(xs)
            for i, z in enumerate(zs):
                out[i] = self._rows(z // depth, z % depth, rows, cols)
        return out[tuple(slice(None) if isinstance(p, slice) else 0 for p in picks)]

    def _rows(self, k: int, plane: int, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """The pixels (rows, cols) of plane `plane` of file k."""
        fh, head = self._file(k)
        _, height, width = head.shape
        lo, hi = int(rows.min()), int(rows.max()) + 1
        if head.stored is not None:     # only the rows asked for, by their place in the file
            size = (hi - lo) * width * head.stored.itemsize
            fh.seek(head.start + (plane * height + lo) * width * head.stored.itemsize)
            data = fh.read(size)
            if len(data) != size:
                raise ValueError(f"{self._files[k].path}: the file ends inside plane {plane} (rows {lo}..{hi - 1})")
            band = np.frombuffer(data, head.stored).reshape(hi - lo, width)
        else:
            if self._page is None or self._page[:2] != (k, plane):
                whole = np.asarray(head.tif.asarray(key=plane, series=0))
                if whole.shape != (height, width):
                    raise ValueError(f"{self._files[k].path}: page {plane} decodes to {whole.shape}, not "
                                     f"{(height, width)}")
                self._page = (k, plane, whole)
            band = self._page[2][lo:hi]
        return band[np.ix_(rows - lo, cols)]

    def _file(self, k: int) -> tuple[BinaryIO, _Head]:
        """File k open, its header checked against the stack's shape and against file 0. The file stays open
        until another is asked for."""
        if self._open is not None and self._open[0] == k:
            return self._open[1], self._open[2]
        if self._open is not None:
            _close(self._open[1], self._open[2])
            self._open = None
        fh, head, staged = _opened(self._io, self._files[k])
        try:
            self._check(k, head)
        except BaseException:
            _close(fh, head)
            raise
        self._staged = self._staged or staged
        self._open = (k, fh, head)
        return fh, head

    def _check(self, k: int, head: _Head) -> None:
        f = self._files[k]
        if self._stack is not None and head.shape != self._stack:
            said = ("params.shape" if self._pinned is not None else
                    f"the shape of the first file, {self._files[0].path}")
            raise ValueError(f"{f.path}: the file is {list(head.shape)} (depth, height, width) and every stack "
                             f"of the array is {list(self._stack)} ({said}). {NAME} joins stacks of one shape "
                             "along z and pads or crops nothing: give a params.glob that takes the files of one "
                             "shape, with their shape as params.shape")
        if k == 0:
            self._stack, self.dtype, self.voxel_size_nm = head.shape, head.dtype, head.voxel
            return
        if head.dtype != self.dtype:
            raise ValueError(f"{f.path}: dtype {head.dtype} differs from the first file's {self.dtype} "
                             f"({self._files[0].path}); the files of one array have one dtype: bind the files of "
                             "each dtype as their own array (another glob)")
        if not _same_voxel(head.voxel, self.voxel_size_nm):
            raise ValueError(f"{f.path}: voxel size {head.voxel} nm differs from the first file's "
                             f"{self.voxel_size_nm} ({self._files[0].path}); an array states one voxel size: bind "
                             "the files of each as their own array (another glob)")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, pair, shape, count = p.get("glob"), p.get("pair"), p.get("shape"), p.get("count")
    for name, value in (("glob", glob), ("pair", pair)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} must be a pattern over the file paths below the folder, such as "
                             f"'images/synthetic_CTCCE_*.tif', got {value!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 3 and all(map(_whole, shape))):
        raise ValueError("params.shape must be [depth, height, width] of every file, three positive whole "
                         f"numbers, got {shape!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")

    files, unlisted = _walk(io, _listing(io, src.urls[0]), [g for g in (glob, pair) if g is not None] if glob else [])
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'images/synthetic_CTCCE_*.tif'; the folder has {_offer(files, unlisted)}")
    chosen = _choose(files, unlisted, glob, pair, count)
    return _Stacks(io, chosen, (shape[0], shape[1], shape[2]) if shape else None)
