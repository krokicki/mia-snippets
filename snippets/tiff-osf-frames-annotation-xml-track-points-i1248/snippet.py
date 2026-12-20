"""One time-lapse sequence kept as a file per frame in a folder of an OSF project (osf.io), and the cell tracks
of an AnnotationDocument XML marked on its frames. The urls decide what is read.

The frames (one url): the page of the storage of the OSF component that holds them,
https://osf.io/<node>/files/<provider> (a binding's urls are on the record's hosts, and a record that gives a
project's page as its download_url has `osf.io` alone). The page lists nothing: it is the OSF web app, the same
bytes for every project, which asks the OSF API for the files in the browser. So the node and its storage are read
from the url, and the listing is asked of the API at https://api.osf.io/v2/nodes/<node>/files/<provider>/: a
JSON:API document, not an HTML index, so `io.list` and a glob url cannot read it. That listing is taken as the
url too, for a record whose hosts include `api.osf.io`. The folder holds single-page grey TIFFs named
<sequence><number>.tif, and the number is the frame's place in time: the API lists the files in no useful order
and names sorted as text are not that order either, so the frames are put in the order of the numbers, read as
numbers, which have to run on without a gap. The array is t,y,x; a frame is fetched whole from its storage url
when it is read.

The tracks (two urls: the document and the page of its sequence): <AnnotationDocument Version="2.1"> holds
fs > f name=... > as > a id=... > ss > s i=... x=... y=... s=... [f="I"], and an `a` holds, in a nested `as`, the
cells it divides into. `i` is the frame, counted from 0 as t is; x and y are pixels of the frame. The array is the
frames' t,y,x grid with each cell's id at the pixel (floor(y), floor(x)) of its position in that frame.
"""
import json
import math
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")    # a node's storage as a browser sees it
LISTING = re.compile(r"https://api\.osf\.io/v2/nodes/[^/?#]+/files/[^/?#]+/", re.I)
API = "https://api.osf.io/v2/nodes"
NUMBERED = re.compile(r"(.*?)(\d+)\.tiff?", re.I | re.S)    # <sequence><number>.tif: the last digits of the name
PAGE = 100          # entries asked for per listing page: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
NAMED = 6           # names, numbers or features an error gives
HEAD = 1 << 16      # bytes of a document in which its root element must start
ROOT = "AnnotationDocument"
TAKES = ("this snippet takes the page of the storage of the OSF component that holds the frames, "
         "https://osf.io/<node>/files/<provider> (<provider> is osfstorage for the files kept on OSF itself), or "
         "the OSF API's listing of that storage, https://api.osf.io/v2/nodes/<node>/files/<provider>/, and for a "
         f"label the url of the {ROOT} XML before or after it")
LABEL_ONLY = ("feature", "interpolated", "radius")


class _File(NamedTuple):
    name: str
    url: str        # where its bytes are


class _Feature(NamedTuple):
    """The points of one `f` of a document, one entry per `s` that has a position."""
    cells: int              # its `a` elements
    frame: np.ndarray       # i
    x: np.ndarray
    y: np.ndarray
    ident: np.ndarray       # the id of the `a` the point is in
    made: np.ndarray        # f="I": the point was interpolated, not set by hand
    unplaced: int           # `s` elements whose x or y is NaN


def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _few(items: list, shown: int = NAMED) -> str:
    return ", ".join(map(str, items[:shown])) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _is_folder(url: str) -> bool:
    """Whether a bound url names the frames' folder (its page or its listing) rather than a document."""
    return WEB_PAGE.fullmatch(url) is not None or LISTING.match(url) is not None


def _listing(io: IO, url: str) -> str:
    """The address of the listing that the bound `url` stands for: the url itself, or for the page of a node's
    storage in the OSF web app (https://osf.io/<node>/files/<provider>) the API's listing of that storage."""
    page = WEB_PAGE.fullmatch(url)
    if page is None:
        return url          # the API's listing, as it is given
    # The page is fetched although it lists nothing (the web app's shell, the same for every node): the harness
    # records the validators of a bound url as the array's source, and keeps the page in the dataset cache with
    # the listing, where a job without the hosts finds both. It costs osf.io one small file an open.
    io.fetch(url)
    return f"{API}/{page[1]}/files/{page[2]}/"


def _listed(io: IO, url: str) -> tuple[list[_File], list[str]]:
    """The files of the folder whose listing is at `url`, and the names of its subfolders. Every page is read
    (`links.next`), 100 entries a page unless the url asks otherwise: api.osf.io refuses requests (429) after a
    couple of hundred in a few minutes, and the 10 entries it sends unasked make a page per 10 frames."""
    if "page[size]" not in url and "page%5Bsize%5D" not in url:
        url += f"{'&' if '?' in url else '?'}page[size]={PAGE}"
    files: list[_File] = []
    folders: list[str] = []
    seen: set[str] = set()
    page: str | None = url
    while page is not None:
        if page in seen:
            raise ValueError(f"{page}: the listing's links.next leads back to a page already read")
        if len(seen) == PAGES:
            raise ValueError(f"{url}: the listing takes more than {PAGES} pages of {PAGE} entries; this snippet "
                             "reads one sequence's folder")
        seen.add(page)
        data = io.fetch(page).read_bytes()      # the API answers no range request: a page is taken whole
        try:
            doc = json.loads(data)
        except ValueError:
            doc = None
        if not isinstance(_at(doc, "data"), list):
            raise ValueError(f"{page} is not an OSF file listing (a JSON document with a `data` list; it starts "
                             f"{data[:60]!r}); {TAKES}")
        for e in doc["data"]:
            name = _at(e, "attributes", "name")
            if not isinstance(name, str) or not name:
                raise ValueError(f"{page}: an entry of the listing has no usable attributes.name ({name!r})")
            if _at(e, "attributes", "kind") == "folder":
                folders.append(name + "/")
                continue
            # the file's storage url (WaterButler), which links.download, https://osf.io/download/<id>/,
            # redirects to: read there, a frame costs osf.io no request (it limits them too)
            target = _at(e, "links", "upload") or _at(e, "links", "download")
            if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                raise ValueError(f"{page}: the file {name} has no links.upload or links.download url")
            files.append(_File(name, target))
        nxt = _at(doc, "links", "next")
        page = nxt if isinstance(nxt, str) and nxt else None
    return sorted(files), sorted(folders)


def _offer(files: list[_File], folders: list[str]) -> str:
    """What a folder offers a glob and a count, for an error: its sequences (the numbered TIFFs that share the
    text before the number) with their numbers, then its other files and its subfolders."""
    groups: dict[str, list[int]] = {}
    other: list[str] = []
    for f in files:
        m = NUMBERED.fullmatch(f.name)
        if m:
            groups.setdefault(m[1], []).append(int(m[2]))
        else:
            other.append(f.name)
    parts = [f"{len(ns)} frame files {prefix}<number>.tif numbered {min(ns)}..{max(ns)} (glob '{prefix}*', "
             f"count: {len(ns)})" for prefix, ns in sorted(groups.items())]
    if other:
        parts.append(f"{len(other)} files that are no numbered TIFF ({_few(other)})")
    if folders:
        parts.append(f"{len(folders)} subfolders, which this snippet does not read ({_few(folders)})")
    return "; ".join(parts) or "no file"


def _frames(io: IO, url: str, glob: str | None, count: int | None) -> list[_File]:
    """The frame files of the sequence in the folder listed at `url`, in the order of their numbers."""
    files, folders = _listed(io, _listing(io, url))
    if glob is None:
        chosen = [f for f in files if NUMBERED.fullmatch(f.name)]
        how = "the folder's numbered TIFFs"
    else:
        chosen = [f for f in files if fnmatchcase(f.name, glob)]
        how = f"the files params.glob {glob!r} matches"
        off = [f.name for f in chosen if not NUMBERED.fullmatch(f.name)]
        if off:
            raise ValueError(f"params.glob {glob!r} matches {len(off)} files that are not named "
                             f"<sequence><number>.tif ({_few(off)}): a frame's place in time is the number its "
                             f"name ends with. The folder has {_offer(files, folders)}")
    if not chosen:
        raise ValueError((f"no file matches params.glob {glob!r}" if glob is not None else
                          "the folder has no file named <sequence><number>.tif")
                         + f"; it has {_offer(files, folders)}")
    prefixes = sorted({NUMBERED.fullmatch(f.name)[1] for f in chosen})
    if len(prefixes) > 1:
        raise ValueError(f"{how} belong to {len(prefixes)} sequences ({_few([p + '<number>' for p in prefixes])}); "
                         "one array is one sequence: give params.glob the pattern of one, as the names in the "
                         f"folder are. The folder has {_offer(files, folders)}")
    numbered = sorted((int(NUMBERED.fullmatch(f.name)[2]), f) for f in chosen)
    numbers = [n for n, _ in numbered]
    twice = sorted({n for n, m in zip(numbers, numbers[1:]) if n == m})
    if twice:
        raise ValueError(f"{how} hold the frame numbers {_few(twice)} twice (as 1 and 01 would): the order of the "
                         f"frames cannot be told. The folder has {_offer(files, folders)}")
    missing = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
    if missing:
        raise ValueError(f"{how} are numbered {numbers[0]}..{numbers[-1]} without the numbers {_few(missing)}: "
                         f"{len(missing)} frames of the sequence are not in the folder, and frame t of the array "
                         "would not be frame t of the sequence. Nothing is stacked over a gap")
    if count is None:
        raise ValueError("params.count is required: the number of frames of the sequence, so that a folder that "
                         f"changes is noticed. The folder has {_offer(files, folders)}")
    if count != len(numbered):
        raise ValueError(f"params.count is {count}, but {how} are {len(numbered)} frames, numbered "
                         f"{numbers[0]}..{numbers[-1]}. The folder has {_offer(files, folders)}")
    return [f for _, f in numbered]


def _open(io: IO, f: _File) -> tifffile.TiffFile:
    """The file as a TIFF of one grey page. It is fetched whole: a frame is 3 MB, a range read would cost its
    host as many requests, and a later job finds the file in the dataset cache."""
    path = io.fetch(f.url)
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic not in TIFF:
        raise ValueError(f"{f.name} ({f.url}) is not a TIFF file: "
                         + (f"it starts {magic!r}" if magic else "it is empty (0 bytes)"))
    tif = tifffile.TiffFile(path)
    try:
        page = tif.pages[0]
        if len(tif.pages) != 1 or page.ndim != 2 or page.dtype is None:
            raise ValueError(f"{f.name}: a TIFF of {len(tif.pages)} pages, the first {page.axes} {page.shape} "
                             f"{page.dtype}; this snippet reads frames of one grey page (YX) only")
    except BaseException:
        tif.close()
        raise
    return tif


def _header(io: IO, f: _File) -> tuple[tuple[int, int], np.dtype]:
    """((height, width), dtype) of a frame file, from its TIFF header; nothing is decoded."""
    with _open(io, f) as tif:
        page = tif.pages[0]
        return (page.shape[0], page.shape[1]), np.dtype(page.dtype)


class _Series:
    """A t,y,x array whose frames are made one at a time; the last is kept, so the patches of one frame cost one
    making."""
    axes = "tyx"
    voxel_size_nm = None        # the frames' resolution tags are 1/1 without a unit; the annotation states none
    shape: tuple[int, int, int]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None

    def _frame(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _kept(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._frame(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        t = region.get("t", slice(None))
        if not isinstance(t, slice):
            return self._kept(range(self.shape[0])[t])[idx]         # IndexError when out of range, like numpy
        frames = [self._kept(k)[idx] for k in range(self.shape[0])[t]]      # the harness asks for one frame
        if not frames:          # an empty t range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(frames)


class _Frames(_Series):
    """One file per frame, in the order of the numbers in the names."""
    access = "plane"            # a file per frame of a movie: any region of a frame costs its file

    def __init__(self, io: IO, files: list[_File], size: tuple[int, int], dtype: np.dtype) -> None:
        super().__init__()
        self._io, self._files = io, files
        self.shape = (len(files), *size)
        self.dtype = dtype

    def _frame(self, k: int) -> np.ndarray:
        f = self._files[k]
        with _open(self._io, f) as tif:
            page = tif.pages[0]
            if tuple(page.shape) != self.shape[1:] or page.dtype != self.dtype:
                raise ValueError(f"{f.name} is {page.shape[0]}x{page.shape[1]} (height x width) {page.dtype}, the "
                                 f"sequence's first frame {self._files[0].name} {self.shape[1]}x{self.shape[2]} "
                                 f"{self.dtype}: the frames of one array have one size and dtype")
            return page.asarray()


class _Points(_Series):
    """The cells of a document's feature on the frames' grid: each cell's id at its pixel in each frame."""
    access = "plane"            # the points are in memory after open: a whole frame costs no more than a part

    def __init__(self, shape: tuple[int, int, int], frame: np.ndarray, row: np.ndarray, col: np.ndarray,
                 ident: np.ndarray, radius: int) -> None:
        super().__init__()
        self.shape = shape
        self.dtype = np.dtype(np.uint16 if ident.max(initial=0) <= np.iinfo(np.uint16).max else np.uint32)
        order = np.lexsort((ident, frame))          # by frame, the cells of a frame by id
        self._frame_of, self._row, self._col, self._id = frame[order], row[order], col[order], ident[order]
        self._radius = radius
        span = np.arange(-radius, radius + 1)
        self._far = span[:, None] ** 2 + span[None, :] ** 2         # squared distance to the centre of the disc

    def _frame(self, k: int) -> np.ndarray:
        lo, hi = np.searchsorted(self._frame_of, [k, k + 1])
        rows, cols, ids = self._row[lo:hi], self._col[lo:hi], self._id[lo:hi]
        plane = np.zeros(self.shape[1:], self.dtype)
        H, W = self.shape[1:]
        if self._radius == 0:
            pixel = rows * W + cols
            _, first = np.unique(pixel, return_index=True)      # two cells in one pixel: the first, the lower id
            plane.reshape(-1)[pixel[first]] = ids[first]
            return plane
        R = self._radius
        near = np.full((H, W), R * R + 1, np.int64)         # squared distance to the nearest cell so far
        for r, c, i in zip(rows.tolist(), cols.tolist(), ids.tolist()):
            ys, xs = slice(max(r - R, 0), min(r + R + 1, H)), slice(max(c - R, 0), min(c + R + 1, W))
            far = self._far[ys.start - r + R:ys.stop - r + R, xs.start - c + R:xs.stop - c + R]
            mine = far < near[ys, xs]       # in the disc, and nearer than every cell before: of two as near, the
            near[ys, xs][mine] = far[mine]  # lower id, which comes first
            plane[ys, xs][mine] = i
        return plane


def _document(path: Path, url: str) -> dict[str, _Feature]:
    """The features of an AnnotationDocument, by name, in file order. The file is read as a stream and every
    element dropped once it is read: a Computer document is 10 to 23 MB of `s` elements."""
    with open(path, "rb") as fh:
        head = fh.read(HEAD)
    at = head.find(f"<{ROOT}".encode())
    if at < 0:
        raise ValueError(f"{url} is not an {ROOT} XML (no <{ROOT} in its first {HEAD} bytes; it starts "
                         f"{head[:60]!r}); {TAKES}")
    if b"<!DOCTYPE" in head[:at]:
        raise ValueError(f"{url}: the document declares a DOCTYPE, which an {ROOT} does not; it is not read")
    features: dict[str, tuple[list, list, list, list, list, list[int]]] = {}
    cells: dict[str, set[int]] = {}
    name: str | None = None
    inside: list[int] = []      # the ids of the `a` elements that are open: a cell and the cells it came from

    def number(e: ElementTree.Element, key: str, kind: type) -> float | int:
        try:
            return kind(e.attrib[key])
        except (KeyError, ValueError):
            where = f"cell {inside[-1]} of feature {name!r}" if inside else f"feature {name!r}"
            raise ValueError(f"{url}: {where} has a <{e.tag}> whose attribute {key} is {e.get(key)!r}, not a "
                             f"number; its attributes are {dict(e.attrib)}") from None

    try:
        for event, e in ElementTree.iterparse(path, events=("start", "end")):
            if event == "start":
                if e.tag == "f":
                    name = e.get("name") or ""
                    if name in features:
                        raise ValueError(f"{url}: the document has two features named {name!r}")
                    features[name], cells[name] = ([], [], [], [], [], [0]), set()
                elif e.tag == "a":
                    if name is None:
                        raise ValueError(f"{url}: an <a> outside any <f>; this is not an {ROOT} as written here")
                    ident = number(e, "id", int)
                    if ident < 1 or ident in cells[name]:
                        raise ValueError(f"{url}: feature {name!r} has the cell id {ident} "
                                         + ("twice" if ident >= 1 else "(0 and below cannot be a label id)")
                                         + ": the ids do not name its cells")
                    cells[name].add(ident)
                    inside.append(ident)
                continue
            if e.tag == "s":
                if not inside:
                    raise ValueError(f"{url}: an <s> outside any <a>; this is not an {ROOT} as written here")
                frames, xs, ys, ids, made, unplaced = features[name]
                i, x, y = number(e, "i", int), number(e, "x", float), number(e, "y", float)
                if math.isfinite(x) and math.isfinite(y):
                    frames.append(i), xs.append(x), ys.append(y), ids.append(inside[-1])
                    made.append(e.get("f") == "I")
                else:
                    unplaced[0] += 1        # x="NaN" y="NaN": the cell has no position in this frame
                e.clear()
            elif e.tag == "ss":
                e.clear()
            elif e.tag == "a":
                inside.pop()
                e.clear()
            elif e.tag == "f":
                name = None
    except ElementTree.ParseError as error:
        raise ValueError(f"{url} is not well-formed XML: {error}") from None
    return {n: _Feature(len(cells[n]), np.array(frames, np.int64), np.array(xs, np.float64),
                        np.array(ys, np.float64), np.array(ids, np.int64), np.array(made, bool), unplaced[0])
            for n, (frames, xs, ys, ids, made, unplaced) in features.items()}


def _features(doc: dict[str, _Feature]) -> str:
    """What a document offers params.feature, for an error."""
    return "; ".join(f"{n!r} ({f.cells} cells, {len(f.frame)} points"
                     + (f" at frames {f.frame.min()}..{f.frame.max()}" if len(f.frame) else "")
                     + (f", {int(f.made.sum())} of them interpolated" if f.made.any() else "")
                     + (f", and {f.unplaced} entries without a position" if f.unplaced else "") + ")"
                     for n, f in doc.items()) or "no feature"


def _points(io: IO, url: str, shape: tuple[int, int, int], feature: str | None, interpolated: bool,
            radius: int) -> _Points:
    doc = _document(io.fetch(url), url)
    if feature is None:
        filled = [n for n, f in doc.items() if len(f.frame)]
        if len(filled) != 1:
            raise ValueError(f"{url} has " + (f"{len(filled)} features with points, and a label is one of them: "
                                              "give params.feature its name" if filled else "no point to mark")
                             + f". The document has {_features(doc)}")
        feature = filled[0]
    if feature not in doc:
        raise ValueError(f"{url} has no feature named params.feature {feature!r}; it has {_features(doc)}")
    f = doc[feature]
    keep = slice(None) if interpolated else ~f.made
    frame, x, y, ident = f.frame[keep], f.x[keep], f.y[keep], f.ident[keep]
    if not len(frame):
        raise ValueError(f"{url}: feature {feature!r} has no point to mark"
                         + ("" if interpolated else " that is not interpolated") + f"; it has {_features(doc)}")
    T, H, W = shape
    if frame.min() < 0 or frame.max() >= T:
        raise ValueError(f"{url}: feature {feature!r} has points at the frames i = {frame.min()}..{frame.max()}, "
                         f"and the sequence bound with it has the {T} frames 0..{T - 1}: this is not the "
                         "annotation of these frames, or frames are missing from the folder")
    # x and y run from 0 at the frame's left and top edge to its width and height: pixel (row, column) =
    # (floor(y), floor(x)), and a point on the far edge itself is in the last pixel
    off = (x < 0) | (x > W) | (y < 0) | (y > H)
    if off.any():
        k = int(np.flatnonzero(off)[0])
        raise ValueError(f"{url}: {int(off.sum())} points of feature {feature!r} lie outside the frames, which "
                         f"are {W} wide and {H} high, e.g. cell {ident[k]} at frame {frame[k]}: x {x[k]}, y {y[k]} "
                         f"(the feature's x are {x.min()}..{x.max()}, its y {y.min()}..{y.max()}): this is not "
                         "the annotation of these frames")
    order = np.lexsort((ident, frame))
    same = (frame[order][1:] == frame[order][:-1]) & (ident[order][1:] == ident[order][:-1])
    if same.any():
        k = order[1:][same][0]
        raise ValueError(f"{url}: cell {ident[k]} of feature {feature!r} has two positions at frame {frame[k]} "
                         f"({int(same.sum())} such pairs): a cell is one point a frame")
    return _Points(shape, frame, np.minimum(y.astype(np.int64), H - 1), np.minimum(x.astype(np.int64), W - 1),
                   ident, radius)


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, count, feature = p.get("glob"), p.get("count"), p.get("feature")
    interpolated, radius = p.get("interpolated", True), p.get("radius", 0)
    if glob is not None and (not isinstance(glob, str) or not glob or "/" in glob):
        raise ValueError("params.glob must be a pattern over the names of the files in the folder, such as "
                         f"'exp1_F0011-*.tif', got {glob!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if feature is not None and not isinstance(feature, str):
        raise ValueError(f"params.feature must be the name of a feature of the document, got {feature!r}")
    if not isinstance(interpolated, bool):
        raise ValueError(f"params.interpolated must be true or false, got {interpolated!r}")
    if not _whole(radius, 0):
        raise ValueError(f"params.radius must be a whole number of pixels, 0 or more, got {radius!r}")
    urls = list(src.urls)
    listings = [u for u in urls if _is_folder(u)]
    documents = [u for u in urls if not _is_folder(u)]
    if len(listings) != 1 or len(documents) > 1 or any("::" in u for u in urls):
        raise ValueError(f"{TAKES}: one url of the folder, and at most one other url, without '::' (the pattern "
                         f"for the frame files goes in params.glob), got {urls}")
    if not documents and any(k in p for k in LABEL_ONLY):
        raise ValueError(f"params {[k for k in LABEL_ONLY if k in p]} are a label's: with the folder alone the "
                         f"array is the frames. For the tracks give the url of the {ROOT} XML beside the "
                         "folder's")

    files = _frames(io, listings[0], glob, count)
    size, dtype = _header(io, files[0])
    if not documents:
        return _Frames(io, files, size, dtype)
    return _points(io, documents[0], (len(files), *size), feature, interpolated, radius)
