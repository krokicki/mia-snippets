"""Single-page grey TIFF files of differing height and width in a folder of an OSF project (osf.io), found through
the OSF API's listing of the folder, one file per z plane.

The url is the page of a project's storage, https://osf.io/<node>/files/<provider> (a binding's urls are on the
record's hosts, and a record that gives the project's page as its download_url has `osf.io` alone). The page
lists nothing: it is the OSF web app, the same bytes for every project, which asks the OSF API for the files in
the browser. So the project and its storage are read from the url, and the listing is asked of the API at
https://api.osf.io/v2/nodes/<node>/files/<provider>/: a JSON:API document, not an HTML index, so `io.list` and a
glob url cannot read it. The API's listing of one folder, .../<provider>/<folder id>/, is taken as the url too,
for a record whose hosts include `api.osf.io`. `open_array` reads the listing (every page, `links.next`) and those
of the subfolders `params.glob` can match, chooses the files whose path below the bound folder matches the glob,
and with `params.pair` keeps the files that have a partner (`<stem>_masks.tif` beside `<stem>.tif`) and orders
them by `<stem>`, so an image array and its mask array hold the same stems in the same order.

An array has one shape, so every plane is `params.canvas` (height, width): a file's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. Nothing
is cropped or resampled. Without a canvas, or when a file is larger than it, every file of the array is fetched,
its size read from its TIFF header, and the error states the heights and widths and the smallest canvas that
holds them all.

The files of one array may differ in sample type (masks written as uint16, int16 and int8 in one folder). An
array has one dtype, so `params.dtype` states it, an integer type: a file whose type it holds whatever the values
(uint8 in uint16, int16 in int32) is read as it is, a file of any other integer type (int16 or int8 in uint16) is
checked when its plane is read and raises on a value the dtype does not hold. No value is changed, clipped or
wrapped. Without `params.dtype` the array has the first file's type and a file of another type raises when read,
naming the type that holds both. No header but the first file's is read at open.

Each file is fetched whole from its storage url (`links.upload` of its listing entry, files.osf.io, the address
that https://osf.io/download/<id>/ redirects to) when a plane of it is read.
"""
import json
import re
from fnmatch import fnmatchcase
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder
DTYPES = ("uint8", "int8", "uint16", "int16", "uint32", "int32")    # what params.dtype may be, narrowest first
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider> "
         "(<provider> is osfstorage for the files kept on OSF itself), or the OSF API's listing of that storage "
         "or of a folder in it, https://api.osf.io/v2/nodes/<node>/files/<provider>/ or "
         ".../<provider>/<folder id>/")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. datasets/bact_phase/test_sorted/cex/cex_xy1c1.tif
    url: str        # where its bytes are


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


def _walk(io: IO, url: str, glob: str | None) -> tuple[list[_File], list[str]]:
    """The files below the folder whose listing is at `url`, and the subfolders not listed because no path in
    them can match `glob` (one that does not begin as the glob's text before its first wildcard does)."""
    literal = "" if glob is None else glob[:min([glob.find(c) for c in GLOB_CHARS if c in glob] or [len(glob)])]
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
                if sub.startswith(literal) or literal.startswith(sub):
                    todo.append((_sized(href), sub))
                else:
                    unlisted.append(sub)
            else:
                # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/,
                # redirects to. Read there, a file costs osf.io no request; osf.io and files.osf.io each refuse
                # requests (429) after a few hundred
                target = _at(e, "links", "upload") or _at(e, "links", "download")
                if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                    raise ValueError(f"{page}: the file {folder}{name} has no links.upload or links.download url")
                files.append(_File(f"{folder}{name}", target))
    return sorted(files), sorted(unlisted)


def _offer(files: list[_File], unlisted: list[str]) -> str:
    """What a listing offers a glob and a pair, for an error: its folders, the number of files in each and the
    first names."""
    names: dict[str, list[str]] = {}
    for f in files:
        folder, _, name = f.path.rpartition("/")
        names.setdefault(folder, []).append(name)
    shown = [f"{folder + '/' if folder else '(the folder itself)'} ({len(ns)} files: {', '.join(ns[:NAMED])}"
             f"{', ...' if len(ns) > NAMED else ''})" for folder, ns in sorted(names.items())]
    text = ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")
    if unlisted:
        text += (f"; not listed, as params.glob cannot match in them: {', '.join(unlisted[:LISTED])}"
                 f"{', ...' if len(unlisted) > LISTED else ''}")
    return text or "no file"


def _choose(files: list[_File], unlisted: list[str], glob: str, pair: tuple[str, str] | None,
            count: int | None) -> tuple[list[_File], list[_File | None]]:
    """The array's files in plane order, and the partner of each (None without `pair`)."""
    matched = [f for f in files if fnmatchcase(f.path, glob)]
    if not matched:
        raise ValueError(f"no file matches params.glob {glob!r}; the folder has {_offer(files, unlisted)}")
    if pair is None:
        chosen, partners = matched, [None] * len(matched)        # `files` are sorted by path
    else:
        this, other = pair
        off = [f.path for f in matched if not f.path.endswith(this) or len(f.path) == len(this)]
        if off:
            raise ValueError(f"params.pair[0] {this!r} must be the ending of every file params.glob {glob!r} "
                             f"matches, after a stem; {len(off)} of the {len(matched)} do not end so, e.g. "
                             f"{off[0]}")
        by_path = {f.path: f for f in files}
        stems = sorted(f.path[:-len(this)] for f in matched if f.path[:-len(this)] + other in by_path)
        if not stems:
            raise ValueError(f"none of the {len(matched)} files params.glob {glob!r} matches has a partner: "
                             f"params.pair {list(pair)} looks for e.g. {matched[0].path[:-len(this)] + other} "
                             f"beside {matched[0].path}; the folder has {_offer(files, unlisted)}")
        chosen, partners = [by_path[s + this] for s in stems], [by_path[s + other] for s in stems]
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(matched)} files"
                         + (f", of which {len(chosen)} have a partner by params.pair {list(pair)}" if pair else "")
                         + f"; the folder has {_offer(files, unlisted)}")
    return chosen, partners


def _dtype(page: tifffile.TiffPage) -> np.dtype:
    """The page's sample type in this machine's byte order: uint16 is one type whichever way a file stores it."""
    return np.dtype(page.dtype).newbyteorder("=")


def _header(io: IO, f: _File) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) of a file, from its TIFF header; nothing is decoded."""
    with _open(io, f) as tif:
        page = tif.pages[0]
        return page.shape[0], page.shape[1], _dtype(page)


def _open(io: IO, f: _File) -> tifffile.TiffFile:
    """The file as a TIFF of one grey page. It is fetched whole: these are small files, a later job finds the
    file in the dataset cache, and a range read would cost the host as many requests."""
    path = io.fetch(f.url)
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic not in TIFF:
        raise ValueError(f"{f.path} ({f.url}) is not a TIFF file: "
                         + (f"it starts {magic!r}" if magic else "it is empty (0 bytes)")
                         + "; give a params.glob that leaves it out")
    tif = tifffile.TiffFile(path)
    try:
        page = tif.pages[0]
        if len(tif.pages) != 1 or page.ndim != 2 or page.dtype is None:
            raise ValueError(f"{f.path}: a TIFF of {len(tif.pages)} pages, the first {page.axes} {page.shape} "
                             f"{page.dtype}; this snippet reads files of one grey page (YX) only")
    except BaseException:
        tif.close()
        raise
    return tif


def _holding(dtypes: list[np.dtype]) -> str | None:
    """The narrowest type of DTYPES that holds every value of each of `dtypes`, None when there is none (a float
    type, or uint32 beside a signed type)."""
    return next((d for d in DTYPES if all(np.can_cast(t, d, "safe") for t in dtypes)), None)


def _choice(dtypes: list[np.dtype]) -> str:
    """What several sample types leave to choose for params.dtype."""
    whole = [t for t in dtypes if t.kind in "biu"]
    if len(whole) < len(dtypes):
        return ("not all are integer types, and files of several sample types are one array (params.dtype) only "
                "when all are; narrow params.glob to the files of one type")
    held = _holding(dtypes)
    return ((f"params.dtype: {held} holds every value of each" if held else
             f"none of {', '.join(DTYPES)} holds every value of each")
            + f"; another of {', '.join(DTYPES)} holds a file of a type it does not cover as far as that file's "
              "values allow (non-negative ids of an int16 file under uint16), which is checked when the file's "
              "plane is read")


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a canvas and a dtype: their heights and widths and their sample types, read from
    every file's header (each file is fetched for it), the smallest canvas that holds them all and the type
    that holds every type. One file after another: the host allows a number of requests in a time (files.osf.io
    about 190 in 5 minutes, two a file), so asking for several at once only brings its refusals sooner."""
    headers = [_header(io, f) for f in files]
    shapes = [s[:2] for s in headers]
    hs, ws = [s[0] for s in shapes], [s[1] for s in shapes]
    first: dict[str, str] = {}
    number: dict[str, int] = {}
    for f, (_, _, dtype) in zip(files, headers):
        first.setdefault(dtype.name, f.path)
        number[dtype.name] = number.get(dtype.name, 0) + 1
    types = ", ".join(f"{name} ({n} files, the first {first[name]})"
                      for name, n in sorted(number.items(), key=lambda kv: (-kv[1], kv[0])))
    types = (f"their sample type is {types}" if len(number) == 1 else
             f"they are of {len(number)} sample types: {types}; {_choice([np.dtype(n) for n in number])}")
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    return (f"the {len(files)} files of the array are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} "
            f"wide, in {len(set(shapes))} different sizes (height x width); the tallest is {files[kh].path} "
            f"({hs[kh]}x{ws[kh]}), the widest {files[kw].path} ({hs[kw]}x{ws[kw]}); the smallest canvas that "
            f"holds them all is canvas: [{hs[kh]}, {ws[kw]}]. {types[0].upper()}{types[1:]}")


class _Canvas:
    """One file per z plane, each in the centre of a canvas of zeros. The file of a plane is fetched and decoded
    when the plane is read; the last plane is kept, so the patches of one image cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the resolution tags of such files (72 dpi) are a print size

    def __init__(self, io: IO, files: list[_File], partners: list[_File | None], canvas: tuple[int, int],
                 dtype: np.dtype, stated: bool):
        self._io, self._files, self._partners, self._canvas = io, files, partners, canvas
        self.shape = (len(files), *canvas)
        self.dtype = dtype
        self._stated = stated   # the dtype is params.dtype; else it is the first file's
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def fits(self, f: _File, h: int, w: int) -> None:
        """Raise when a file of h x w does not fit the canvas, stating what the array's files need."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{f.path} is {h}x{w} (height x width), larger than params.canvas {H}x{W}; nothing "
                             f"is cropped. {_sizes(self._io, self._files)}")

    def holds(self, f: _File, dtype: np.dtype) -> bool:
        """Whether the array's dtype holds every value of a file of `dtype`. False: the file's values decide,
        and `held` checks them. Raises where the file cannot be part of the array at all."""
        if dtype == self.dtype:
            return True
        if not self._stated:
            both = [self.dtype, dtype]
            raise ValueError(f"{f.path}: sample type {dtype} differs from the first file's {self.dtype} "
                             f"({self._files[0].path}) and the binding gives no params.dtype, the one type the "
                             f"array presents its files in. Of these two, {_choice(both)}. Bound without "
                             "params.canvas, open reads every header and lists the sample types of all files")
        if dtype.kind not in "biu":
            raise ValueError(f"{f.path}: sample type {dtype} is not an integer type; params.dtype "
                             f"({self.dtype}) presents integer files only, and no value is rounded. Leave the "
                             "file out with a narrower params.glob, or bind without params.dtype where all "
                             "files are of this type")
        return np.can_cast(dtype, self.dtype, "safe")

    def held(self, f: _File, tile: np.ndarray) -> None:
        """Raise when a value of the file is not one the array's dtype holds: nothing is clipped or wrapped."""
        lo, hi, info = int(tile.min()), int(tile.max()), np.iinfo(self.dtype)
        if lo < info.min or hi > info.max:
            fits = next((d for d in DTYPES if np.iinfo(d).min <= lo and hi <= np.iinfo(d).max), None)
            both = _holding([self.dtype, tile.dtype])
            raise ValueError(f"{f.path}: its {tile.dtype.name} values are {lo} to {hi}, which params.dtype "
                             f"{self.dtype} ({info.min} to {info.max}) does not hold; no value is clipped or "
                             "wrapped. "
                             + (f"These values fit {fits}" if fits else f"No type of {', '.join(DTYPES)} holds "
                                                                         "these values")
                             + (f"; {both} holds every value of {tile.dtype.name} and of {self.dtype} files"
                                if both and both != fits else ""))

    def _plane(self, k: int) -> np.ndarray:
        """File k in the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            f, partner = self._files[k], self._partners[k]
            with _open(self._io, f) as tif:
                page = tif.pages[0]
                h, w = page.shape
                sure = self.holds(f, _dtype(page))
                self.fits(f, h, w)
                if partner is not None:     # the two are centred each by its own size: they must be one size
                    ph, pw, _ = _header(self._io, partner)
                    if (ph, pw) != (h, w):
                        raise ValueError(f"{f.path} is {h}x{w} (height x width) and its partner {partner.path} "
                                         f"{ph}x{pw}: the two are not on one grid, so params.pair cannot pair "
                                         "them; leave the pair out with a narrower params.glob")
                tile = page.asarray()
            if not sure:
                self.held(f, tile)
            H, W = self._canvas
            plane = np.zeros(self._canvas, self.dtype)
            top, left = (H - h) // 2, (W - w) // 2
            plane[top:top + h, left:left + w] = tile
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, pair, canvas, count = p.get("glob"), p.get("pair"), p.get("canvas"), p.get("count")
    stated = p.get("dtype")
    if stated is not None and stated not in DTYPES:
        raise ValueError(f"params.dtype must be the integer type the array presents its files in, one of "
                         f"{', '.join(DTYPES)}, got {stated!r}")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a pattern over the file paths below the folder, such as "
                         f"'datasets/bact_phase/*_masks.tif', got {glob!r}")
    if pair is not None and not (isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                                 and all(isinstance(v, str) and v and "/" not in v for v in pair)):
        raise ValueError("params.pair must be [this, other], two different file name endings such as "
                         f"['.tif', '_masks.tif'], got {pair!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")

    files, unlisted = _walk(io, _listing(io, src.urls[0]), glob)
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'datasets/bact_phase/*_masks.tif'; the folder has {_offer(files, unlisted)}")
    chosen, partners = _choose(files, unlisted, glob, (pair[0], pair[1]) if pair else None, count)
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, chosen)}")
    h, w, dtype = _header(io, chosen[0])
    array = _Canvas(io, chosen, partners, (canvas[0], canvas[1]), dtype if stated is None else np.dtype(stated),
                    stated is not None)
    array.holds(chosen[0], dtype)       # a first file that is no integer file raises here, not at the first read
    array.fits(chosen[0], h, w)
    return array
