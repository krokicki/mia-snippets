"""Grey pictures stored as PNG or JPEG files in the folders of an OSF project (osf.io), and their colour-coded
class masks (PNG, one colour per class), found through the OSF API's listing of a folder: one pair per z plane.

The url is the page of a project's storage, https://osf.io/<node>/files/<provider> (what a record gives as its
download_url). The page lists nothing: it is the OSF web app, the same bytes for every project, which asks the OSF
API for the files in the browser. So the project and its storage are read from the url, and the listing is asked
of the API at https://api.osf.io/v2/nodes/<node>/files/<provider>/: a JSON:API document, not an HTML index, so
`io.list` and a glob url cannot read it. That API address is taken as the url too, and so is the API's listing of
one folder, .../<provider>/<folder id>/.

`params.images` and `params.masks` are patterns over the paths of the files below that folder. A picture and a
mask are a pair when they have one stem: the path below the pattern's folder without the name's ending, so
`Images/a.1.jpg` and `Images/b.png` pair with `Masks/a.1.png` and `Masks/b.png` whatever the picture's ending.
The planes are the pairs ordered by stem, the same for `read: image` and `read: mask`.

- A picture is read as one grey sample of 8 bits per pixel, whatever way its file stores that grey: a grey PNG or
  a JPEG of one component as it is; a palette PNG as the colours its palette gives the pixels, and an RGB PNG or
  a JPEG of three components as its samples, where the three are equal in every pixel (the first is then the
  grey). A pixel whose three samples differ is colour, and a pixel that is not opaque is not the grey stored
  under it: both raise.
- A mask is an 8-bit RGB PNG (with alpha when that is 255 throughout, or a palette PNG), read as class ids:
  each pixel's colour becomes its position in `params.colours`. A colour the table does not list raises.
- The pictures of a folder may differ in height and width, and an array has one shape: `params.size` chooses the
  pictures of one height and width, so that there is one array per size and nothing is padded. `open_array`
  reads every paired picture's header for it.
- A mask may be stored smaller than its picture. Where the picture is a whole number k of times the mask in
  height and in width alike, the mask is put on the picture's grid by repeating each of its pixels k x k times
  (picture pixel (y, x) takes mask pixel (y // k, x // k)); ids are never mixed. Any other pair of sizes raises.

Each file is fetched whole from its storage url (`links.upload` of its listing entry, files.osf.io, the address
that https://osf.io/download/<id>/ redirects to).
"""
import json
import re
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

READS = ("image", "mask")
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
IHDR = 29           # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
PALETTE = 3
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # the markers of a JPEG frame header (SOF0 ... SOF15)
BARE = frozenset(range(0xD0, 0xD8)) | {0x01}                # JPEG markers with no length after them
SCAN = 0xDA         # a JPEG's first scan: the frame header comes before it
MAX_COLOURS = 256   # ids are uint8
SHOWN = 16          # colours named in an error; a mask with more unlisted ones is not a colour-coded mask
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder or per size
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider>, or the "
         "OSF API's listing of that storage or of a folder in it, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"
GREY = ("this snippet reads grey pictures of 8 bits a sample: a grey PNG, a palette PNG, an RGB PNG (each also "
        "with an alpha that is 255 throughout) or a JPEG of 1 or 3 components, 8 bits each, where colour samples "
        "are equal in every pixel")


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. Images/SLTE.C17BB11.w1.1.jpg
    url: str        # where its bytes are


class _Pair(NamedTuple):
    stem: str
    image: _File
    mask: _File | None      # None only for an image array bound without params.masks


class _Head(NamedTuple):
    """What a file's header says, before anything is decoded."""
    png: bool       # a PNG, else a JPEG
    height: int
    width: int
    bits: int       # per sample
    kind: int       # a PNG's colour type, a JPEG's number of components

    def what(self) -> str:
        if self.png:
            return (f"a PNG of {KINDS.get(self.kind, f'colour type {self.kind}')}, {self.bits} bits a sample, "
                    f"{self.height}x{self.width} (height x width)")
        return f"a JPEG of {self.kind} component(s), {self.bits} bits a sample, {self.height}x{self.width} (height x width)"


# -- the listing

def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _literal(pattern: str) -> str:
    """The text of a pattern before its first wildcard: what every path it matches begins with."""
    return pattern[:min([pattern.find(c) for c in GLOB_CHARS if c in pattern] or [len(pattern)])]


def _sized(url: str) -> str:
    """A listing url asking for PAGE entries a page, unless it names a page size itself."""
    if "page[size]" in url or "page%5Bsize%5D" in url:
        return url
    return f"{url}{'&' if '?' in url else '?'}page[size]={PAGE}"


def _entries(io: IO, url: str | None, left: list[int]) -> list[dict]:
    """The entries of the folder listing at `url`, all its pages. The API answers no range request, so each page
    is taken whole."""
    entries: list[dict] = []
    seen: set[str] = set()
    while url is not None:
        if url in seen:
            raise ValueError(f"{url}: the listing's links.next leads back to a page already read")
        if left[0] == 0:
            raise ValueError(f"the listing takes more than {PAGES} pages; bind a folder further down, or give "
                             "params.images and params.masks that start with their folders' paths")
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


def _walk(io: IO, url: str, patterns: list[str]) -> tuple[list[_File], list[str]]:
    """The files below the folder whose listing is at `url`, and the subfolders not listed because no path in
    them can match one of `patterns` (a folder that does not begin as a pattern does before its first wildcard).
    Without patterns every subfolder is listed."""
    literals = [_literal(p) for p in patterns]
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
                if not literals or any(sub.startswith(lit) or lit.startswith(sub) for lit in literals):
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
    """What a listing offers the two patterns, for an error: its folders, the number of files in each, how their
    names end and the first names."""
    names: dict[str, list[str]] = {}
    for f in files:
        folder, _, name = f.path.rpartition("/")
        names.setdefault(folder, []).append(name)
    shown = []
    for folder, ns in sorted(names.items()):
        ends: dict[str, int] = {}
        for n in ns:
            end = n[n.rfind("."):] if n.rfind(".") > 0 else "(no ending)"
            ends[end] = ends.get(end, 0) + 1
        shown.append(f"{folder + '/' if folder else '(the folder itself)'} ({len(ns)} files: "
                     + ", ".join(f"{k} {end}" for end, k in sorted(ends.items())) + f"; {', '.join(ns[:NAMED])}"
                     + (", ..." if len(ns) > NAMED else "") + ")")
    text = ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")
    if unlisted:
        text += (f"; not listed, as neither params.images nor params.masks can match in them: "
                 f"{', '.join(unlisted[:LISTED])}{', ...' if len(unlisted) > LISTED else ''}")
    return text or "no file"


# -- pairs

def _stems(files: list[_File], pattern: str, param: str) -> dict[str, _File]:
    """The files `pattern` matches by stem: the path below the pattern's folder (its text up to the last `/`
    before its first wildcard) without the ending of the file's name."""
    lit = _literal(pattern)
    folder = lit[:lit.rfind("/") + 1]
    out: dict[str, _File] = {}
    for f in files:                                    # sorted by path
        if not fnmatchcase(f.path, pattern):
            continue
        head, sep, name = f.path[len(folder):].rpartition("/")
        stem = head + sep + (name[:name.rfind(".")] if name.rfind(".") > 0 else name)
        if stem in out:
            raise ValueError(f"params.{param} {pattern!r} matches two files of one stem, {out[stem].path} and "
                             f"{f.path} (stem {stem!r}: the path below {folder or 'the bound folder'!r} without "
                             "the name's ending), so a partner cannot tell them apart; give a pattern that "
                             "matches one of them")
        out[stem] = f
    return out


def _pairs(files: list[_File], unlisted: list[str], images: str, masks: str | None) -> list[_Pair]:
    """The array's planes before `size` chooses among them: the pictures that have a mask, ordered by stem; every
    picture where no masks are bound."""
    pictures = _stems(files, images, "images")
    if not pictures:
        raise ValueError(f"no file matches params.images {images!r}; the folder has {_offer(files, unlisted)}")
    if masks is None:
        return [_Pair(s, pictures[s], None) for s in sorted(pictures)]
    drawn = _stems(files, masks, "masks")
    if not drawn:
        raise ValueError(f"no file matches params.masks {masks!r}; the folder has {_offer(files, unlisted)}")
    both = sorted({f.path for f in pictures.values()} & {f.path for f in drawn.values()})
    if both:
        raise ValueError(f"params.images {images!r} and params.masks {masks!r} both match {len(both)} file(s), "
                         f"e.g. {both[0]}; give patterns that tell pictures from masks (`*` also crosses `/`). "
                         f"The folder has {_offer(files, unlisted)}")
    stems = sorted(set(pictures) & set(drawn))
    if not stems:
        s = sorted(pictures)[0]
        raise ValueError(f"none of the {len(pictures)} files params.images {images!r} matches has a mask among "
                         f"the {len(drawn)} that params.masks {masks!r} matches: a pair has one stem (the path "
                         f"below the pattern's folder, without the name's ending), which is {s!r} for "
                         f"{pictures[s].path} and {sorted(drawn)[0]!r} for {drawn[sorted(drawn)[0]].path}; the "
                         f"folder has {_offer(files, unlisted)}")
    return [_Pair(s, pictures[s], drawn[s]) for s in stems]


# -- headers

def _jpeg_frame(data: bytes) -> tuple[int, int, int, int] | None:
    """(height, width, bits, components) from a JPEG's frame header, found by walking its marker segments; None
    when there is none before the first scan."""
    p = 2
    while p + 4 <= len(data):
        if data[p] != 0xFF:
            return None
        marker = data[p + 1]
        if marker == 0xFF:              # a fill byte before a marker
            p += 1
        elif marker in BARE:
            p += 2
        elif marker in FRAME:
            if p + 10 > len(data):
                return None
            return (int.from_bytes(data[p + 5:p + 7], "big"), int.from_bytes(data[p + 7:p + 9], "big"),
                    data[p + 4], data[p + 9])
        elif marker == SCAN:
            return None
        else:
            p += 2 + int.from_bytes(data[p + 2:p + 4], "big")
    return None


def _head(data: bytes, f: _File, param: str) -> _Head:
    """The header of a PNG or JPEG file; any other file raises, naming what it is."""
    if data[:8] == PNG and len(data) >= IHDR and data[12:16] == b"IHDR":
        return _Head(True, int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big"), data[24], data[25])
    frame = _jpeg_frame(data) if data[:2] == JPEG else None
    if frame is None:
        raise ValueError(f"{f.path} ({f.url}) is neither a PNG nor a JPEG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + f"; give a params.{param} that leaves it out")
    return _Head(False, *frame)


def _image_head(data: bytes, f: _File) -> _Head:
    """The header of a picture this snippet can read as grey. Whether its colour samples are equal and its alpha
    opaque is seen when it is decoded."""
    h = _head(data, f, "images")
    if h.png:
        fits = h.kind in KINDS and (h.bits == 8 or (h.kind == PALETTE and h.bits in (1, 2, 4)))
    else:
        fits = h.bits == 8 and h.kind in (1, 3)
    if not fits or not h.height or not h.width:
        # grey of 1, 2 or 4 bits is left out because the decoder rescales it to 0..255; 16 bits because the
        # array is uint8 and nothing is converted
        raise ValueError(f"{f.path} is {h.what()}; {GREY}. Give a params.images that leaves it out")
    return h


def _mask_head(data: bytes, f: _File) -> _Head:
    h = _head(data, f, "masks")
    if not h.png or not (h.kind in (2, 6) and h.bits == 8 or h.kind == PALETTE and h.bits in (1, 2, 4, 8)) \
            or not h.height or not h.width:
        raise ValueError(f"{f.path} is {h.what()}; a mask here is a PNG with a colour for each class: 8-bit RGB, "
                         "8-bit RGB with alpha, or palette. A JPEG does not keep a colour exact, and a grey PNG's "
                         "values are ids already (png-osf-folder-glob-i470 reads those)")
    return h


def _decoded(data: bytes, f: _File, h: _Head) -> np.ndarray:
    """The file's samples as the decoder gives them, (Y, X) or (Y, X, samples) uint8, with an alpha sample left
    out where it is 255 on every pixel; a pixel that is not opaque raises."""
    try:
        a = np.asarray(imagecodecs.png_decode(data) if h.png else imagecodecs.jpeg8_decode(data))
    except (imagecodecs.PngError, imagecodecs.Jpeg8Error) as e:
        raise ValueError(f"{f.path}: the {'PNG' if h.png else 'JPEG'} does not decode: {e}") from e
    if a.ndim == 2:
        a = a[..., None]
    if a.ndim != 3 or a.shape[:2] != (h.height, h.width) or a.shape[2] not in (1, 2, 3, 4) or a.dtype != np.uint8:
        raise ValueError(f"{f.path}: {h.what()} by its header, decoded to {a.dtype} {a.shape}")
    if a.shape[2] in (2, 4):
        # the file's own alpha (colour types 4 and 6), or one the decoder makes from a tRNS chunk
        clear = a[..., -1] != 255
        if clear.any():
            raise ValueError(f"{f.path}: {int(clear.sum())} of its {clear.size} pixels are not opaque (alpha "
                             f"{int(a[..., -1][clear].min())}..{int(a[..., -1][clear].max())}). An alpha sample "
                             "is left out only where it is 255 on every pixel: a pixel that is not opaque is not "
                             "the value stored under it, and no param reads it")
        a = a[..., :-1]
    return a


def _grey(data: bytes, f: _File) -> np.ndarray:
    """A picture as (Y, X) uint8 grey."""
    a = _decoded(data, f, _image_head(data, f))
    if a.shape[2] == 3:
        differ = (a[..., 0] != a[..., 1]) | (a[..., 1] != a[..., 2])
        if differ.any():
            spread = a[differ].max(axis=1).astype(int) - a[differ].min(axis=1)
            raise ValueError(f"{f.path} is a colour picture: {int(differ.sum())} of its {differ.size} pixels have "
                             f"red, green and blue samples that differ (by up to {int(spread.max())}). This "
                             "snippet reads a file of three samples only where they are equal in every pixel, "
                             "as one grey; nothing is converted. Give a params.images that leaves it out")
    return np.ascontiguousarray(a[..., 0])


# -- colours

def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _keys(colours: object) -> list[int]:
    """params.colours as one 24-bit number per colour (r << 16 | g << 8 | b), in id order."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_COLOURS:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_COLOURS} [r, g, b] colours, id 0 first, "
                         f"got {colours!r}")
    keys = []
    for k, c in enumerate(colours):
        if not (isinstance(c, list) and len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c)):
            raise ValueError(f"params.colours[{k}] must be [r, g, b] with integers 0..255, got {c!r}")
        keys.append(c[0] << 16 | c[1] << 8 | c[2])
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice))
    return keys


def _packed(data: bytes, f: _File) -> np.ndarray:
    """A mask's colours as one 24-bit number per pixel, (Y, X)."""
    a = _decoded(data, f, _mask_head(data, f))
    if a.shape[2] != 3:
        raise ValueError(f"{f.path}: a mask of {a.shape[2]} sample(s) a pixel where a colour has three")
    return a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]


def _counted(packed: np.ndarray, most: int) -> str:
    """The colours of some pixels with their pixel counts, the most frequent first."""
    keys, counts = np.unique(packed, return_counts=True)
    order = np.lexsort((keys, -counts))
    named = ", ".join(f"{_rgb(int(keys[k]))} ({int(counts[k])} px)" for k in order[:most])
    return named + (f", ... ({len(keys)} colours)" if len(keys) > most else "")


def _ids(packed: np.ndarray, keys: list[int], f: _File) -> np.ndarray:
    """Colours as class ids, uint8: each colour's position in `keys`. A colour that is not among them raises."""
    order = np.argsort(keys)
    ordered = np.asarray(keys, np.uint32)[order]
    at = np.minimum(np.searchsorted(ordered, packed), len(ordered) - 1)
    unlisted = ordered[at] != packed
    if unlisted.any():
        n = len(np.unique(packed[unlisted]))
        if n > SHOWN:
            raise ValueError(f"{f.path}: {n} colours that params.colours does not list, e.g. "
                             f"{_counted(packed[unlisted], 4)}; this does not look like a mask with one colour "
                             "per class (a mask whose class borders were smoothed has many)")
        raise ValueError(f"{f.path}: {int(unlisted.sum())} of its {packed.size} pixels have a colour that "
                         f"params.colours does not list: {_counted(packed[unlisted], SHOWN)}. Append each to the "
                         "table (the ids already given keep their meaning)")
    return order.astype(np.uint8)[at]


# -- the arrays

class _Planes:
    """One pair per z plane: its picture, or its mask as class ids on the picture's grid. The file of a plane is
    fetched and decoded when the plane is read; the last plane is kept, so the patches of one picture cost one
    decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # nothing in such a file states one: a pHYs chunk or a JFIF density is for print
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, pairs: list[_Pair], size: tuple[int, int], keys: list[int] | None):
        self._io, self._pairs, self._size, self._keys = io, pairs, size, keys
        self.shape = (len(pairs), *size)
        self._last: tuple[int, np.ndarray, int] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cut(range(len(self._pairs))[z], region)    # IndexError when out of range, like numpy
        planes = [self._cut(k, region) for k in range(len(self._pairs))[z]]
        if not planes:          # an empty z range, as numpy
            idx = (region.get("y", slice(None)), region.get("x", slice(None)))
            return np.empty((0, *np.empty(self._size, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _cut(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region's rows and columns of plane k."""
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        stored, factor = self._plane(k)
        if factor == 1:
            return stored[y, x].copy()
        # a mask stored smaller than its picture: picture pixel (y, x) is mask pixel (y // factor, x // factor)
        return stored[np.arange(self._size[0])[y] // factor][..., np.arange(self._size[1])[x] // factor]

    def _plane(self, k: int) -> tuple[np.ndarray, int]:
        """Plane k as it is stored, and the whole number of times the array's plane is larger (1 for a picture)."""
        if self._last is None or self._last[0] != k:
            pair = self._pairs[k]
            if self._keys is None:
                stored = _grey(self._io.fetch(pair.image.url).read_bytes(), pair.image)
            else:
                stored = _ids(_packed(self._io.fetch(pair.mask.url).read_bytes(), pair.mask), self._keys, pair.mask)
            (h, w), (H, W) = stored.shape, self._size
            factor = 1 if self._keys is None else H // h
            if self._keys is None and (h, w) != (H, W):
                raise ValueError(f"{pair.image.path} is {h}x{w} (height x width) now, {H}x{W} when the array "
                                 "was opened")
            if factor < 1 or (h * factor, w * factor) != (H, W):
                raise ValueError(f"{pair.mask.path} is {h}x{w} (height x width) and its picture {pair.image.path} "
                                 f"{H}x{W}. A mask is put on its picture's grid only where the picture is a whole "
                                 "number of times the mask in height and in width alike (the mask then shows the "
                                 "whole picture, each of its pixels covering k x k of the picture's); nothing is "
                                 "cropped, padded or interpolated")
            self._last = (k, stored, factor)
        return self._last[1], self._last[2]


def _whole(value: object) -> bool:
    return type(value) is int and value > 0


def _pattern(p: dict, name: str, example: str) -> str | None:
    value = p.get(name)
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError(f"params.{name} must be a pattern over the file paths below the folder, such as "
                         f"{example!r}, got {value!r}")
    return value


def _sizes(io: IO, pairs: list[_Pair]) -> dict[tuple[int, int], list[_Pair]]:
    """The pairs by the height and width of their picture, read from every picture's header. Each picture is
    fetched whole for it, one after another (the host allows a number of requests in a time): the dataset cache
    then holds what a read needs, and a job without the hosts opens the array from there."""
    by_size: dict[tuple[int, int], list[_Pair]] = {}
    for pair in pairs:
        h = _image_head(io.fetch(pair.image.url).read_bytes(), pair.image)
        by_size.setdefault((h.height, h.width), []).append(pair)
    return by_size


def _sizes_said(by_size: dict[tuple[int, int], list[_Pair]]) -> str:
    return ", ".join(f"[{h}, {w}] ({len(ps)} pictures: {', '.join(p.image.path for p in ps[:NAMED])}"
                     f"{', ...' if len(ps) > NAMED else ''})" for (h, w), ps in sorted(by_size.items()))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read, size, count, colours = p.get("read"), p.get("size"), p.get("count"), p.get("colours")
    images = _pattern(p, "images", "Images/*")
    masks = _pattern(p, "masks", "Masks/*.png")
    if read not in READS:
        raise ValueError(f"params.read must be one of {list(READS)}, got {read!r}: 'image' for the pictures "
                         "(the raw array), 'mask' for their colour-coded masks as class ids on the pictures' "
                         "grid (the label array). Both take the same images, masks, size and count")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(map(_whole, size))):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if read == "image" and colours is not None:
        raise ValueError("params.colours is the colour table of the masks: it goes with read: mask, not with "
                         "read: image")
    keys = _keys(colours) if colours is not None else None
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the patterns for the files below it go in "
                         f"params.images and params.masks), got {list(src.urls)}")
    need = [name for name, value in (("images", images), ("masks", masks))
            if value is None and (name == "images" or read == "mask")]
    # with a pattern missing every folder is listed, so that the error can say what there is to choose from
    files, unlisted = _walk(io, _listing(io, src.urls[0]), [] if need else [v for v in (images, masks) if v])
    if need:
        raise ValueError(f"{' and '.join(f'params.{name}' for name in need)} {'is' if len(need) == 1 else 'are'} "
                         "required: params.images is the pattern of the pictures and params.masks that of their "
                         "masks, over the file paths below the folder (`*` also crosses `/`), such as 'Images/*' "
                         f"and 'Masks/*.png'; the folder has {_offer(files, unlisted)}")
    pairs = _pairs(files, unlisted, images, masks)
    by_size = _sizes(io, pairs)
    paired = f"the {len(pairs)} pictures" + (" that have a mask" if masks is not None else "")
    if size is None and len(by_size) > 1:
        raise ValueError(f"params.size is required: {paired} are of {len(by_size)} heights and widths, "
                         f"{_sizes_said(by_size)}. An array holds the pictures of one size: bind one raw array "
                         "for each size, with size: [height, width], and its label array with the same size")
    chosen = by_size.get((size[0], size[1])) if size is not None else next(iter(by_size.values()))
    if chosen is None:
        raise ValueError(f"params.size {size} is the height and width of none of {paired}, which are "
                         f"{_sizes_said(by_size)}")
    plane = next(s for s, ps in by_size.items() if ps is chosen)
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but {len(chosen)} of {paired} are {plane[0]}x{plane[1]} "
                         f"(height x width); they are {_sizes_said(by_size)}")
    if read == "mask" and keys is None:
        first = chosen[0].mask
        packed = _packed(io.fetch(first.url).read_bytes(), first)
        n = len(np.unique(packed))
        if n > MAX_COLOURS:
            raise ValueError(f"params.colours is missing, and {first.path} holds {n} colours, e.g. "
                             f"{_counted(packed, 4)}; this does not look like a mask with one colour per class")
        raise ValueError("params.colours is missing: the colour table, a list of [r, g, b] colours of which the "
                         "first is class id 0 (the background or unlabelled colour), the next id 1, and so on. "
                         f"The first of the {len(chosen)} masks, {first.path}, holds {n} colour(s): "
                         f"{_counted(packed, MAX_COLOURS)}. Other masks may hold more; a read names every colour "
                         "the table lacks")
    return _Planes(io, chosen, plane, keys)
