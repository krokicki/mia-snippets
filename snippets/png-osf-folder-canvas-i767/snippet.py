"""Grey PNG files of differing height and width in the folders of an OSF project (osf.io), found through the OSF
API's listing of a folder, one file per z plane on a canvas the binding gives.

The url is the API's listing of a folder, https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/, or of
a whole storage, .../files/<provider>/: a JSON:API document, not an HTML index, so `io.list` and a glob url cannot
read it. The page of a project's storage in the OSF web app, https://osf.io/<node>/files/<provider>, is taken as
the url too: it lists nothing itself, so the node and the provider are read from it and the API is asked.
`open_array` reads the listing (every page, `links.next`) and those of the subfolders that `params.glob` or the
partners of `params.pair` can lie in, and chooses the files whose path below the folder matches the glob. With
`params.pair` it keeps the files that have a partner (`train/<stem>_masks.png` beside `train/<stem>.png`) and
orders them by `<stem>`, so an image array and its mask array hold the same stems in the same order.

An array has one shape, so every plane is `params.canvas` (height, width): a file's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. Nothing
is cropped, resampled or renumbered: a mask's values are the file's. Without a canvas, or when a file is larger
than it, every file of the array is fetched, its size read from its PNG header, and the error states the heights
and widths and the smallest canvas that holds them all.

Each file is fetched whole from its storage url (`links.upload` of its listing entry, files.osf.io, the address
that https://osf.io/download/<id>/ redirects to) when a plane of it is read.
"""
import json
import re
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 29         # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
DTYPES = {8: np.dtype(np.uint8), 16: np.dtype(np.uint16)}
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder
TAKES = ("this snippet takes the OSF API's listing of a folder or of a storage, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/ or .../files/<provider>/, or the page of "
         "an OSF project's storage, https://osf.io/<node>/files/<provider>")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. train/50_masks.png
    url: str        # where its bytes are


class _Template(NamedTuple):
    """One side of `params.pair`: a path with one `*` for the stem, e.g. train/*_masks.png."""
    head: str
    tail: str

    def stem(self, path: str) -> str | None:
        """What the `*` stands for in `path`, or None when the path is not of this form."""
        if len(path) > len(self.head) + len(self.tail) and path.startswith(self.head) and path.endswith(self.tail):
            return path[len(self.head):len(path) - len(self.tail)]
        return None

    def path(self, stem: str) -> str:
        return f"{self.head}{stem}{self.tail}"


def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _literal(pattern: str) -> str:
    """The text of a pattern before its first wildcard: what every path it matches begins with."""
    return pattern[:min([pattern.find(c) for c in GLOB_CHARS if c in pattern] or [len(pattern)])]


def _sized(url: str) -> str:
    """A subfolder's listing url asking for PAGE entries a page, unless it names a page size itself."""
    if "page[size]" in url or "page%5Bsize%5D" in url:
        return url
    return f"{url}{'&' if '?' in url else '?'}page[size]={PAGE}"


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


def _walk(io: IO, url: str, patterns: list[str] | None) -> tuple[list[_File], list[str]]:
    """The files below the folder whose listing is at `url`, and the subfolders not listed because no path in
    them can match one of `patterns` (a folder that does not begin as a pattern does before its first wildcard).
    Without patterns every subfolder is listed."""
    literals = None if patterns is None else [_literal(p) for p in patterns]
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
                if literals is None or any(sub.startswith(lit) or lit.startswith(sub) for lit in literals):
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
        text += (f"; not listed, as neither params.glob nor a partner of params.pair can lie in them: "
                 f"{', '.join(unlisted[:LISTED])}{', ...' if len(unlisted) > LISTED else ''}")
    return text or "no file"


def _choose(files: list[_File], unlisted: list[str], glob: str, pair: tuple[_Template, _Template] | None,
            count: int | None) -> tuple[list[_File], list[_File | None]]:
    """The array's files in plane order (by path, or with `pair` by stem), and the partner of each (None without
    `pair`)."""
    matched = [f for f in files if fnmatchcase(f.path, glob)]       # `files` are sorted by path
    if not matched:
        raise ValueError(f"no file matches params.glob {glob!r}; the folder has {_offer(files, unlisted)}")
    chosen: list[_File] = matched
    partners: list[_File | None] = [None] * len(matched)
    if pair is not None:
        this, other = pair
        said = [this.path("*"), other.path("*")]
        off = [f.path for f in matched if this.stem(f.path) is None]
        if off:
            raise ValueError(f"params.pair[0] {said[0]!r} must be the form of every file params.glob {glob!r} "
                             f"matches, its `*` standing for the file's stem; {len(off)} of the {len(matched)} "
                             f"are not of that form, e.g. {off[0]}")
        by_path = {f.path: f for f in files}
        stems = sorted(s for s in (this.stem(f.path) for f in matched) if other.path(s) in by_path)
        if not stems:
            raise ValueError(f"none of the {len(matched)} files params.glob {glob!r} matches has a partner: "
                             f"params.pair {said} looks for e.g. {other.path(this.stem(matched[0].path))} for "
                             f"{matched[0].path}; the folder has {_offer(files, unlisted)}")
        chosen, partners = [by_path[this.path(s)] for s in stems], [by_path[other.path(s)] for s in stems]
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(matched)} files"
                         + (f", of which {len(chosen)} have a partner by params.pair {said}" if pair else "")
                         + f"; the folder has {_offer(files, unlisted)}")
    return chosen, partners


def _data(io: IO, f: _File) -> bytes:
    """The file's bytes. It is fetched whole: a PNG is one deflate stream, these are files of a few MB at most, a
    later job finds the file in the dataset cache, and a range read would cost the host as many requests."""
    return io.fetch(f.url).read_bytes()


def _ihdr(data: bytes, f: _File) -> tuple[int, int, int, int]:
    """(height, width, bits a sample, colour type) from a PNG's IHDR; nothing is decoded."""
    if data[:8] != PNG or len(data) < HEADER or data[12:16] != b"IHDR":
        raise ValueError(f"{f.path} ({f.url}) is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + "; give a params.glob that leaves it out")
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if not width or not height:
        raise ValueError(f"{f.path}: a PNG whose header states {height}x{width} (height x width), no image")
    return height, width, data[24], data[25]


def _header(data: bytes, f: _File) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) of a grey PNG of 8 or 16 bits. Any other PNG raises and says what it is: the decoder
    turns a palette's indices into colours and rescales 1-, 2- and 4-bit samples to 0..255, and an array has no
    place for colour or alpha samples."""
    height, width, bits, colour = _ihdr(data, f)
    if colour != 0 or bits not in DTYPES:
        raise ValueError(f"{f.path} is a PNG of {COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         f"sample, {height}x{width} (height x width); this snippet reads grey images of 8 or 16 "
                         "bits only (PNG colour type 0: no colour, no alpha, no palette)")
    return height, width, DTYPES[bits]


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a canvas: their heights and widths, read from every file's header (each file is
    fetched for it), and the smallest canvas that holds them all. One file after another: the host allows a
    number of requests in a time (files.osf.io about 190 in 5 minutes, two a file), so asking for several at
    once only brings its refusals sooner."""
    shapes = [_ihdr(_data(io, f), f)[:2] for f in files]
    hs, ws = [s[0] for s in shapes], [s[1] for s in shapes]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    return (f"the {len(files)} files of the array are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} "
            f"wide, in {len(set(shapes))} different sizes (height x width); the tallest is {files[kh].path} "
            f"({hs[kh]}x{ws[kh]}), the widest {files[kw].path} ({hs[kw]}x{ws[kw]}); the smallest canvas that "
            f"holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Canvas:
    """One file per z plane, each in the centre of a canvas of zeros. The file of a plane is fetched and decoded
    when the plane is read; the last plane is kept, so the patches of one image cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # nothing in such a file states one: a pHYs chunk is a print density

    def __init__(self, io: IO, files: list[_File], partners: list[_File | None], canvas: tuple[int, int],
                 dtype: np.dtype):
        self._io, self._files, self._partners, self._canvas = io, files, partners, canvas
        self.shape = (len(files), *canvas)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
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

    def _plane(self, k: int) -> np.ndarray:
        """File k, decoded whole (a PNG's rows are one deflate stream, each filtered against the row above), in
        the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            f, first, partner = self._files[k], self._files[0], self._partners[k]
            data = _data(self._io, f)
            h, w, dtype = _header(data, f)
            if dtype != self.dtype:
                raise ValueError(f"{f.path} has {dtype.itemsize * 8} bits a sample, the first file of the array "
                                 f"({first.path}) {self.dtype.itemsize * 8}; the files of one array must have one "
                                 "bit depth. Leave the file out with a narrower params.glob")
            self.fits(f, h, w)
            if partner is not None:     # the two are centred each by its own size: they must be one size
                ph, pw = _ihdr(_data(self._io, partner), partner)[:2]
                if (ph, pw) != (h, w):
                    raise ValueError(f"{f.path} is {h}x{w} (height x width) and its partner {partner.path} "
                                     f"{ph}x{pw}: the two are not on one grid, so params.pair cannot pair them; "
                                     "leave the pair out with a narrower params.glob")
            tile = np.asarray(imagecodecs.png_decode(data))
            if tile.shape != (h, w) or tile.dtype != dtype:     # a transparent grey (tRNS) gains an alpha sample
                raise ValueError(f"{f.path}: a grey PNG of {h}x{w}, {dtype} by its header, decoded as "
                                 f"{tile.dtype} {tile.shape}; this snippet reads grey PNGs without transparency "
                                 "only")
            H, W = self._canvas
            plane = np.zeros(self._canvas, self.dtype)
            top, left = (H - h) // 2, (W - w) // 2
            plane[top:top + h, left:left + w] = tile
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _template(text: object) -> _Template | None:
    """A side of `params.pair` as its text before and after the one `*`, or None when it is not such a path."""
    if not isinstance(text, str) or text.count("*") != 1 or any(c in text for c in "?["):
        return None
    head, _, tail = text.partition("*")
    return _Template(head, tail)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, pair, canvas, count = p.get("glob"), p.get("pair"), p.get("canvas"), p.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a pattern over the file paths below the folder, such as "
                         f"'train/*[0-9].png', got {glob!r}")
    sides = None
    if pair is not None:
        made = [_template(v) for v in pair] if isinstance(pair, list) and len(pair) == 2 else []
        if len(made) != 2 or None in made or made[0] == made[1]:
            raise ValueError("params.pair must be [this, other], two different paths with one `*` each for the "
                             "stem that a file and its partner share (no other wildcard), such as "
                             f"['train/*.png', 'train/*_masks.png'], got {pair!r}")
        sides = (made[0], made[1])
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")
    patterns = None if glob is None else [glob] + ([sides[1].path("*")] if sides else [])
    files, unlisted = _walk(io, _listing(io, src.urls[0]), patterns)
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'train/*[0-9].png'; the folder has {_offer(files, unlisted)}")
    chosen, partners = _choose(files, unlisted, glob, sides, count)
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, chosen)}")
    h, w, dtype = _header(_data(io, chosen[0]), chosen[0])      # the first file sets the array's dtype
    array = _Canvas(io, chosen, partners, (canvas[0], canvas[1]), dtype)
    array.fits(chosen[0], h, w)
    return array
