"""The images and the masks of an OSF project (osf.io) that keeps them in two folders, one file per z plane: the
images as single-page grey TIFFs, read as stored, and their masks as PNGs drawn with smooth edges, read as a binary
mask.

The url is the page of a project's storage, https://osf.io/<node>/files/<provider> (what a record gives as its
download_url). The page lists nothing: it is the OSF web app, the same bytes for every project, which asks the OSF
API for the files in the browser. So the project and its storage are read from the url, and the listing is asked
of the API at https://api.osf.io/v2/nodes/<node>/files/<provider>/: a JSON:API document, not an HTML index, so
`io.list` and a glob url cannot read it. That API address is taken as the url too, and so is the API's listing of
one folder, .../<provider>/<folder id>/. `open_array` reads the listing (every page, `links.next`) and those of
the subfolders that `params.glob` or the partners of `params.pair` can lie in, and chooses the files whose path
below the folder matches the glob. With `params.pair` it keeps the files that have a partner
(`Masks/<stem>.png` beside `Images/<stem>.tiff`) and orders them by `<stem>`, so an image array and its mask
array hold the same stems in the same order.

What a file is decides how it is read, and the first file decides it for the array:

- a TIFF is an image: one grey page (one sample per pixel, black is 0), its values and dtype unchanged;
- a PNG is a mask: a pixel is 1 where its grey sample is at least `params.threshold` of full scale (half by
  default), else 0, uint8. The masks this was written for are white shapes on black whose edges hold greys in
  between, and they are not of one PNG kind: most are grey, some are RGB with the same grey in R, G and B. Both
  are read, and so is an opaque alpha; an RGB file whose three samples differ on any pixel raises, since a colour
  is not a share of a shape.

Every file of an array has the height and width of the first, whose header `open_array` reads. A file that
differs raises when its plane is read: nothing is padded, cropped or resampled. Each file is fetched whole from
its storage url (`links.upload` of its listing entry, files.osf.io, the address that
https://osf.io/download/<id>/ redirects to) when a plane of it is read.
"""
import json
import math
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
HEADER = 29         # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
READ = {0: 1, 2: 3, 4: 2, 6: 4}     # the colour types that are read, and the samples a pixel of each has
MINISBLACK = 1      # TIFF PhotometricInterpretation: one grey sample, 0 is black
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder
SHOWN = 8           # values an error gives
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider>, or the "
         "OSF API's listing of that storage or of a folder in it, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/")
READS = ("this snippet reads a TIFF as an image (one grey page, as stored) and a PNG as a mask (1 where the grey "
         "is at least params.threshold of full scale)")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. Masks/FKAA_001_50C_0650A.png
    url: str        # where its bytes are


class _Template(NamedTuple):
    """One side of `params.pair`: a path with one `*` for the stem, e.g. Masks/*.png."""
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
            count: int | None) -> list[_File]:
    """The array's files in plane order: by path, or with `pair` by stem."""
    matched = [f for f in files if fnmatchcase(f.path, glob)]       # `files` are sorted by path
    if not matched:
        raise ValueError(f"no file matches params.glob {glob!r}; the folder has {_offer(files, unlisted)}")
    chosen = matched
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
        chosen = [by_path[this.path(s)] for s in stems]
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(matched)} files"
                         + (f", of which {len(chosen)} have a partner by params.pair {said}" if pair else "")
                         + f"; the folder has {_offer(files, unlisted)}")
    return chosen


def _kind(path: Path, f: _File) -> str:
    """'tiff' or 'png', by the file's first bytes; a file's name does not say what it is."""
    with open(path, "rb") as fh:
        magic = fh.read(8)
    if magic == PNG:
        return "png"
    if magic[:4] in TIFF:
        return "tiff"
    raise ValueError(f"{f.path} ({f.url}) is neither a TIFF nor a PNG file: "
                     + (f"it starts {magic!r}" if magic else "it is empty (0 bytes)")
                     + f"; {READS}. Give a params.glob that leaves it out")


def _tiff(path: Path, f: _File) -> tifffile.TiffFile:
    """The file as a TIFF of one grey page, opened; the caller closes it. Nothing is decoded."""
    tif = tifffile.TiffFile(path)
    try:
        page = tif.pages[0]
        if len(tif.pages) != 1 or page.ndim != 2 or page.dtype is None or int(page.photometric) != MINISBLACK:
            raise ValueError(f"{f.path}: a TIFF of {len(tif.pages)} pages, the first {page.axes} {page.shape} "
                             f"{page.dtype}, photometric {page.photometric.name}; this snippet reads images of "
                             "one grey page only (one sample per pixel, MINISBLACK: no colour, no palette, no "
                             "inverted grey)")
    except BaseException:
        tif.close()
        raise
    return tif


def _png(data: bytes, f: _File) -> tuple[int, int, int, int]:
    """(height, width, full scale, samples per pixel) from a PNG's IHDR, for the kinds a mask is read from;
    nothing is decoded. Any other raises and says what it is: the decoder turns a palette's indices into colours
    and rescales 1-, 2- and 4-bit samples to 0..255."""
    if len(data) < HEADER or data[12:16] != b"IHDR":
        raise ValueError(f"{f.path} ({f.url}) has a PNG's first bytes and no IHDR chunk after them ({len(data)} "
                         "bytes): a cut or damaged file")
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    bits, colour = data[24], data[25]
    if colour not in READ or bits not in (8, 16) or not width or not height:
        raise ValueError(f"{f.path} is a PNG of {COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         f"sample, {height}x{width} (height x width); this snippet reads masks of 8 or 16 bits "
                         "that are grey or RGB, with or without alpha (PNG colour types 0, 2, 4, 6): no palette")
    return height, width, 2 ** bits - 1, READ[colour]


def _values(a: np.ndarray) -> str:
    """The distinct values of `a` with their pixel counts, the most frequent first, for an error."""
    values, counts = np.unique(a, return_counts=True)
    order = np.argsort(-counts, kind="stable")[:SHOWN]
    return (", ".join(f"{int(values[k])} on {int(counts[k])} pixels" for k in order)
            + (f", ... ({len(values)} values)" if len(values) > SHOWN else ""))


def _mask(data: bytes, f: _File, threshold: float) -> np.ndarray:
    """The PNG as a binary mask, uint8: 1 where the grey sample is at least `threshold` of full scale, else 0."""
    h, w, full, samples = _png(data, f)
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim == 2:
        a = a[..., None]
    if a.shape[:2] != (h, w) or a.dtype != (np.uint8 if full == 255 else np.uint16) or a.shape[2] not in (1, 2, 3, 4):
        raise ValueError(f"{f.path}: a PNG of {h}x{w}, {samples} samples a pixel of 0..{full} by its header, "
                         f"decoded as {a.dtype} {a.shape}")
    if a.shape[2] in (2, 4):        # an alpha sample; a tRNS chunk (a transparent grey or colour) decodes as one
        alpha, a = a[..., -1], a[..., :-1]
        if (alpha != full).any():
            raise ValueError(f"{f.path} has pixels that are not opaque (alpha {_values(alpha)}; opaque is {full}): "
                             "a mask whose shapes or background are marked by transparency is not read, only an "
                             "alpha that is opaque everywhere is left out")
    grey = a[..., 0]
    if a.shape[2] == 3:             # RGB: a grey mask saved as colour has one value in R, G and B
        differ = (a[..., 1] != grey) | (a[..., 2] != grey)
        if differ.any():
            y, x = (int(v[0]) for v in np.nonzero(differ))
            raise ValueError(f"{f.path} is an RGB PNG whose R, G and B differ on {int(differ.sum())} of its "
                             f"{h * w} pixels, first at y {y}, x {x}: {tuple(int(v) for v in a[y, x])}; this "
                             "snippet reads a colour file only as the grey it holds (R = G = B on every pixel). "
                             "A mask of coloured objects needs a snippet for colour masks")
    # the smallest sample that is at least threshold x full scale; never 0, which would take the background
    return (grey >= max(1, math.ceil(threshold * full - 1e-9))).astype(np.uint8)


class _Stack:
    """One file per z plane. The file of a plane is fetched and decoded when the plane is read; the last plane is
    kept, so the patches of one image cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # nothing in such a file states one: a PNG's pHYs and a TIFF's resolution tags
    #                             (72 dpi) are print densities

    def __init__(self, io: IO, files: list[_File], kind: str, plane: tuple[int, int], dtype: np.dtype,
                 threshold: float):
        self._io, self._files, self._kind, self._plane_shape, self._threshold = io, files, kind, plane, threshold
        self.shape = (len(files), *plane)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k, decoded whole: these are files of a few hundred kB, fetched whole (a later job finds them in
        the dataset cache, and a range read would cost the host as many requests), and a PNG's rows are one
        deflate stream, each filtered against the row above."""
        if self._last is None or self._last[0] != k:
            f, first = self._files[k], self._files[0]
            path = self._io.fetch(f.url)
            kind = _kind(path, f)
            if kind != self._kind:
                raise ValueError(f"{f.path} is a {kind.upper()} file, the first file of the array ({first.path}) a "
                                 f"{self._kind.upper()}; {READS}, so the files of one array are of one kind. "
                                 "Leave the file out with a narrower params.glob")
            if kind == "tiff":
                with _tiff(path, f) as tif:
                    page = tif.pages[0]
                    (h, w), dtype = page.shape, np.dtype(page.dtype)
                    plane = page.asarray() if ((h, w), dtype) == (self._plane_shape, self.dtype) else None
            else:
                data = path.read_bytes()
                (h, w), dtype = _png(data, f)[:2], self.dtype       # a mask is uint8 whatever its file's bit depth
                plane = _mask(data, f, self._threshold) if (h, w) == self._plane_shape else None
            (H, W) = self._plane_shape
            if (h, w) != (H, W):
                raise ValueError(f"{f.path} is {h}x{w} (height x width), the first file of the array "
                                 f"({first.path}) {H}x{W}; this snippet reads files of one height and width, and "
                                 "nothing is padded or cropped. Leave the file out with a narrower params.glob")
            if dtype != self.dtype:
                raise ValueError(f"{f.path} is an image of {dtype}, the first file of the array ({first.path}) of "
                                 f"{self.dtype}; the images of one array must have one dtype, and nothing is "
                                 "converted. Leave the file out with a narrower params.glob")
            self._last = (k, np.ascontiguousarray(plane))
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
    glob, pair, count, threshold = p.get("glob"), p.get("pair"), p.get("count"), p.get("threshold")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a pattern over the file paths below the folder, such as "
                         f"'Masks/*.png', got {glob!r}")
    sides = None
    if pair is not None:
        made = [_template(v) for v in pair] if isinstance(pair, list) and len(pair) == 2 else []
        if len(made) != 2 or None in made or made[0] == made[1]:
            raise ValueError("params.pair must be [this, other], two different paths with one `*` each for the "
                             "stem that a file and its partner share (no other wildcard), such as "
                             f"['Masks/*.png', 'Images/*.tiff'], got {pair!r}")
        sides = (made[0], made[1])
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if threshold is not None and (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                                  or not 0 < threshold <= 1):
        raise ValueError("params.threshold must be a number above 0 and at most 1, the share of full scale (255 "
                         f"or 65535) from which a mask's pixel is 1 (0.5 when it is left out), got {threshold!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")
    patterns = None if glob is None else [glob] + ([sides[1].path("*")] if sides else [])
    listing = _listing(io, src.urls[0])
    files, unlisted = _walk(io, listing, patterns)
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'Masks/*.png'; the folder has {_offer(files, unlisted)}")
    try:
        chosen = _choose(files, unlisted, glob, sides, count)
    except ValueError as error:
        if not unlisted:
            raise
        # The params fit no file, and some folders were left out as the params cannot mean them: list those too
        # and fail again, so that the error says what every folder holds (a glob that misspells a folder). The
        # first error stands when the whole tree cannot be listed.
        try:
            files, _ = _walk(io, listing, None)
        except ValueError:
            raise error from None
        chosen = _choose(files, [], glob, sides, count)
    first = chosen[0]           # the first file says what the array is: its kind, height and width, and dtype
    path = io.fetch(first.url)
    kind = _kind(path, first)
    if kind == "tiff":
        if threshold is not None:
            raise ValueError(f"params.threshold is given, but the files params.glob {glob!r} matches are images "
                             f"({first.path} is a TIFF), which are read as stored; it is for the masks (PNG). "
                             "Leave it out here")
        with _tiff(path, first) as tif:
            page = tif.pages[0]
            return _Stack(io, chosen, kind, (page.shape[0], page.shape[1]), np.dtype(page.dtype), 0.5)
    h, w, _, _ = _png(path.read_bytes(), first)
    return _Stack(io, chosen, kind, (h, w), np.dtype(np.uint8), 0.5 if threshold is None else float(threshold))
