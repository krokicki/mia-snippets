"""The binary masks of an OSF project (osf.io) that keeps them as PNG and JPEG files in a folder, one file per z
plane: a pixel is 1 where its grey sample is at least `params.threshold` of full scale (half by default), else 0,
uint8.

The url is the page of a project's storage, https://osf.io/<node>/files/<provider> (what a record gives as its
download_url). The page lists nothing: it is the OSF web app, the same bytes for every project, which asks the OSF
API for the files in the browser. So the project and its storage are read from the url, and the listing is asked
of the API at https://api.osf.io/v2/nodes/<node>/files/<provider>/: a JSON:API document, not an HTML index, so
`io.list` and a glob url cannot read it. That API address is taken as the url too, and so is the API's listing of
one folder, .../<provider>/<folder id>/. `open_array` reads the listing (every page, `links.next`) and those of
the subfolders that `params.glob` or the partners of `params.pair` can lie in, and chooses the files whose path
below the folder matches the glob. With `params.pair` it keeps the files that have a partner
(`Masks/<stem>.jpg` beside `Images/<stem>.jpg`) and orders them by `<stem>`, so a mask array holds the stems of
its pictures in the pictures' order.

What a file is, is told by its first bytes and never by its name, for each file by itself: the folder this was
written for holds grey PNG files named `.jpg` beside real JPEGs, both masks. One array may hold both kinds:

- a PNG of 8 or 16 bits, grey or RGB with the same grey in R, G and B, with or without an opaque alpha;
- a JPEG of one component (grey) and 8 bits a sample. A JPEG is lossy, so a mask drawn as 0 and 255 comes back
  with greys beside both, and the threshold gives the two values it was drawn with.

Every file of an array has the height and width of the first, whose header `open_array` reads. A file that
differs raises when its plane is read: nothing is padded, cropped or resampled. Each file is fetched whole from
its storage url (`links.upload` of its listing entry, files.osf.io, the address that
https://osf.io/download/<id>/ redirects to) when a plane of it is read.
"""
import json
import math
import re
import struct
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"      # the start of image marker and the first byte of the marker after it
OTHERS = {b"II*\x00": "a TIFF", b"MM\x00*": "a TIFF", b"II+\x00": "a BigTIFF", b"MM\x00+": "a BigTIFF",
          b"GIF8": "a GIF", b"BM": "a BMP", b"RIFF": "a RIFF file (WebP)", b"PK\x03\x04": "a zip",
          b"\x00\x00\x00\x0cjP": "a JPEG 2000 file", b"\xff\x4f\xff\x51": "a JPEG 2000 codestream"}
HEADER = 29         # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
READ = {0: 1, 2: 3, 4: 2, 6: 4}     # the PNG colour types that are read, and the samples a pixel of each has
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # the markers of a JPEG frame header (SOF0 ... SOF15)
BARE = frozenset(range(0xD0, 0xD8)) | {0x01}                # JPEG markers with no length after them (RSTn, TEM)
PROCESS = {0xC0: "baseline", 0xC1: "extended sequential", 0xC2: "progressive", 0xC3: "lossless"}
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder
SHOWN = 8           # values an error gives
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider>, or the "
         "OSF API's listing of that storage or of a folder in it, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/")
READS = ("this snippet reads binary masks: a PNG (grey, or RGB holding a grey; 8 or 16 bits) or a JPEG of one "
         "component and 8 bits, told apart by their first bytes, each 1 where the grey is at least "
         "params.threshold of full scale")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. Masks/1100Al_s060_98RH03_29Jn20_2g_190.jpg
    url: str        # where its bytes are


class _Template(NamedTuple):
    """One side of `params.pair`: a path with one `*` for the stem, e.g. Masks/*.jpg."""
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


def _kind(data: bytes, f: _File) -> str:
    """'png' or 'jpeg', by the file's first bytes; a file's name does not say what it is."""
    if data[:8] == PNG:
        return "png"
    if data[:3] == JPEG:
        return "jpeg"
    known = next((name for magic, name in OTHERS.items() if data.startswith(magic)), None)
    raise ValueError(f"{f.path} ({f.url}) is neither a PNG nor a JPEG file: "
                     + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                     + (f", which is {known}" if known else "")
                     + f"; {READS}. Give a params.glob that leaves it out")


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


def _jpeg(data: bytes, f: _File) -> tuple[int, int]:
    """(height, width) from a JPEG's frame header, for the one kind a mask is read from: one component (grey),
    8 bits a sample. Nothing is decoded. Any other raises and says what it is."""
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                  # a fill byte before the marker
            i += 1
        elif marker in BARE:
            i += 2
        elif marker in FRAME and i + 10 <= len(data):
            bits, height, width, parts = struct.unpack_from(">BHHB", data, i + 4)
            process = PROCESS.get(marker, f"SOF{marker - 0xC0}")
            if parts != 1 or bits != 8 or not height or not width:
                raise ValueError(f"{f.path} is a JPEG of {parts} component(s), {bits} bits a sample, "
                                 f"{height}x{width} (height x width, {process}); this snippet reads a JPEG mask of "
                                 "one component (grey) and 8 bits only. A colour JPEG is a picture, or a mask "
                                 "whose colours its compression did not keep: do params.glob and params.pair[0] "
                                 "name the masks, not the pictures?")
            return height, width
        elif marker in (0xDA, 0xD9) or marker in FRAME:     # the scan, or the end, before any whole frame header
            break
        else:
            i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    raise ValueError(f"{f.path} ({f.url}) has a JPEG's first bytes and no frame header in its {len(data)} bytes: a "
                     "cut or damaged file")


def _size(data: bytes, f: _File) -> tuple[int, int]:
    """(height, width) of a mask file of either kind, from its header."""
    return _png(data, f)[:2] if _kind(data, f) == "png" else _jpeg(data, f)


def _values(a: np.ndarray) -> str:
    """The distinct values of `a` with their pixel counts, the most frequent first, for an error."""
    values, counts = np.unique(a, return_counts=True)
    order = np.argsort(-counts, kind="stable")[:SHOWN]
    return (", ".join(f"{int(values[k])} on {int(counts[k])} pixels" for k in order)
            + (f", ... ({len(values)} values)" if len(values) > SHOWN else ""))


def _cut(grey: np.ndarray, threshold: float, full: int) -> np.ndarray:
    """1 where the sample is at least threshold x full scale, else 0, uint8. The cut is the smallest sample that
    is at least that; never 0, which would take the background."""
    return (grey >= max(1, math.ceil(threshold * full - 1e-9))).astype(np.uint8)


def _png_mask(data: bytes, f: _File, threshold: float) -> np.ndarray:
    """The PNG as a binary mask."""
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
    return _cut(grey, threshold, full)


def _jpeg_mask(data: bytes, f: _File, threshold: float) -> np.ndarray:
    """The one-component 8-bit JPEG as a binary mask."""
    h, w = _jpeg(data, f)
    try:
        grey = np.asarray(imagecodecs.jpeg_decode(data))
    except Exception as error:      # the codec's own error types: a cut scan, a process libjpeg does not decode
        raise ValueError(f"{f.path} ({f.url}): a JPEG of one component, 8 bits, {h}x{w} by its frame header, "
                         f"which did not decode ({type(error).__name__}: {error})") from error
    if grey.shape != (h, w) or grey.dtype != np.uint8:
        raise ValueError(f"{f.path}: a JPEG of one component, 8 bits, {h}x{w} by its frame header, decoded as "
                         f"{grey.dtype} {grey.shape}")
    return _cut(grey, threshold, 255)


class _Masks:
    """One file per z plane. The file of a plane is fetched and decoded when the plane is read; the last plane is
    kept, so the patches of one mask cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # nothing in such a file states one: a PNG's pHYs and a JPEG's JFIF density are
    #                             print densities (the JPEGs this was written for say 1:1 with no unit)
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[_File], plane: tuple[int, int], threshold: float):
        self._io, self._files, self._plane_shape, self._threshold = io, files, plane, threshold
        self.shape = (len(files), *plane)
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
        """File k as a mask, decoded whole: these are files of a few kB, fetched whole (a later job finds them
        in the dataset cache, and a range read would cost the host as many requests). A PNG's rows are one
        deflate stream, each filtered against the row above, and a JPEG's blocks one entropy-coded stream, each
        block's mean coded against the one before: neither can be entered at a row."""
        if self._last is None or self._last[0] != k:
            f, first = self._files[k], self._files[0]
            data = self._io.fetch(f.url).read_bytes()
            kind = _kind(data, f)       # each file by its own first bytes: PNG and JPEG masks lie in one folder
            (h, w), (H, W) = (_png(data, f)[:2] if kind == "png" else _jpeg(data, f)), self._plane_shape
            if (h, w) != (H, W):
                raise ValueError(f"{f.path} (a {kind.upper()}) is {h}x{w} (height x width), the first file of the "
                                 f"array ({first.path}) {H}x{W}; this snippet reads files of one height and "
                                 "width, and nothing is padded or cropped. Bind the files of each size as an "
                                 "array of their own, with a params.glob that takes only them")
            mask = _png_mask(data, f, self._threshold) if kind == "png" else _jpeg_mask(data, f, self._threshold)
            self._last = (k, np.ascontiguousarray(mask))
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
                         f"'Masks/*.jpg', got {glob!r}")
    sides = None
    if pair is not None:
        made = [_template(v) for v in pair] if isinstance(pair, list) and len(pair) == 2 else []
        if len(made) != 2 or None in made or made[0] == made[1]:
            raise ValueError("params.pair must be [this, other], two different paths with one `*` each for the "
                             "stem that a file and its partner share (no other wildcard), such as "
                             f"['Masks/*.jpg', 'Images/*.jpg'], got {pair!r}")
        sides = (made[0], made[1])
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if threshold is not None and (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                                  or not 0 < threshold <= 1):
        raise ValueError("params.threshold must be a number above 0 and at most 1, the share of full scale (255, "
                         "or 65535 in a 16-bit PNG) from which a mask's pixel is 1 (0.5 when it is left out), got "
                         f"{threshold!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")
    patterns = None if glob is None else [glob] + ([sides[1].path("*")] if sides else [])
    listing = _listing(io, src.urls[0])
    files, unlisted = _walk(io, listing, patterns)
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'Masks/*.jpg'; the folder has {_offer(files, unlisted)}")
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
    first = chosen[0]           # the first file gives the array's height and width; its header only is parsed
    return _Masks(io, chosen, _size(io.fetch(first.url).read_bytes(), first),
                  0.5 if threshold is None else float(threshold))
