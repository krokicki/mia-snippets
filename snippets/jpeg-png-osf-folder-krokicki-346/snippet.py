"""Greyscale 8-bit JPEG and PNG files of one height and width in a folder of an OSF project (osf.io), found
through the OSF API's listing of the folder, one file per z plane. `threshold` reads a mask whose edges hold
values between its two as 0 and 1.

An array has one shape, and nothing is padded or cropped: every file is `params.size` (height, width). Without a
size, or when a file has another, every file of the array is fetched, its size read from its header, and the
error states each size found with the number of files and the first names, so that a glob can take the files of
one size (a folder that holds two scans of different width is bound as two arrays).

The url is the page of a project's storage, https://osf.io/<node>/files/<provider> (a record's download_url), or
the API's listing of a folder, https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder
id>/. The page is the same document for every project (the web app fills it in the browser), so it is fetched,
seen to be an HTML document, and the listing asked of the API of its host: https://<host>/<node>/files/<provider>
is https://api.<host>/v2/nodes/<node>/files/<provider>/. A binding's urls are on its record's hosts, which are
the page's and seldom the API's. The listing is a JSON:API document, not an HTML index, so `io.list` and a glob
url cannot read it. `open_array` reads the listing (every page, `links.next`) and those of the subfolders
`params.glob` or `params.partner` can match, and chooses the files whose path below the folder matches the glob.
With `params.partner`, the glob of the other array of a raw and its labels (`Images/*.jpg` beside
`Masks/*.jpg`), it keeps the files whose name the partner glob matches too and orders them by name, so both
arrays hold the same names in the same order.

Each file is fetched whole from its storage url (`links.upload` of its listing entry, files.osf.io, the address
that https://osf.io/download/<id>/ redirects to) when a plane of it is read. What a file is its first bytes say,
not its name (57 of the masks this was written for are PNG files named .jpg): a JPEG of one 8-bit component or a
greyscale 8-bit PNG, decoded to (height, width) uint8. With `params.threshold` a pixel is 1 where the decoded
value is at least the threshold and 0 elsewhere: a mask of 0 and 255 that was smoothed or saved as JPEG holds
values between the two along its edges.
"""
import json
import re
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8\xff"
PNG = b"\x89PNG\r\n\x1a\n"
PNG_COLOURS = {0: "greyscale", 2: "RGB", 3: "palette", 4: "greyscale with alpha", 6: "RGB with alpha"}
GREY = "this snippet reads greyscale 8-bit files only: a JPEG of one component, a PNG of colour type 0"
FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}  # SOF0..SOF15; C4 (DHT), C8 (JPG), CC (DAC) are none
BARE = frozenset(range(0xD0, 0xD9)) | {0x01}                # markers without a length: RST0..7, SOI, TEM
GLOB_CHARS = "*?["
PAGE = 100          # entries asked for per page of a subfolder's listing: the API's largest (it sends 10 unasked)
PAGES = 200         # listing pages one open reads at most
LISTED = 30         # folders an error lists
NAMED = 4           # file names an error gives per folder
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider> (the "
         "record's download_url, e.g. https://osf.io/<node>/files/osfstorage; its files are listed through "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/), or the OSF API url of a folder's listing, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ for all files of a project's storage or "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/ for one folder")
# the address of the page of a project's storage in the OSF web app: scheme, host, node, provider
STORAGE = re.compile(r"(https?)://([^/?#]+)/([A-Za-z0-9]+)/files/([A-Za-z0-9_-]+)/?")
HTML = re.compile(rb"\s*<(!doctype\s+html|html)[\s>]", re.IGNORECASE)


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. Images/1100Al_s060_98RH03_02Jy20_1f_165.jpg
    url: str        # where its bytes are

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]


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


def _listing(io: IO, url: str) -> str:
    """The API url of the listing that `url` stands for: itself, or, when it is the address of the page of a
    project's storage, the API's listing of that storage. The page is fetched, so that the validators the harness
    records for the bound url are the page's, and must be an HTML document; it is the same for every project (the
    web app fills it in the browser), so the node and the provider are read from the url, and whether there is
    such a project the API says."""
    page = STORAGE.fullmatch(url)
    if not page or page[2].lower().startswith("api."):
        return url
    data = io.fetch(url).read_bytes()
    if not HTML.match(data):
        raise ValueError(f"{url} has the address of the page of an OSF project's storage, but is no HTML page (it "
                         f"starts {data[:60]!r}); {TAKES}")
    scheme, host, node, provider = page.groups()
    return f"{scheme}://api.{host}/v2/nodes/{node}/files/{provider}/"


def _literal(glob: str) -> str:
    """The glob's text before its first wildcard: what every path it matches begins with."""
    return glob[:min([glob.find(c) for c in GLOB_CHARS if c in glob] or [len(glob)])]


def _walk(io: IO, url: str, globs: list[str]) -> tuple[list[_File], list[str]]:
    """The files below the folder whose listing is at `url`, and the subfolders not listed because no path in
    them can match one of `globs` (those that do not begin as a glob's text before its first wildcard does).
    Without a glob every subfolder is listed. `url` is fetched as it is (an API url is the binding's own, so
    the validators the harness records for a crop's source are those of the bound url); a subfolder's listing is
    asked for PAGE entries a page."""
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
                    todo.append((f"{href}{'&' if '?' in href else '?'}page[size]={PAGE}", sub))
                else:
                    unlisted.append(sub)
            else:
                # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/,
                # redirects to. Read there, a file costs osf.io no request: each of the two hosts has a limit
                # of requests of its own
                target = _at(e, "links", "upload") or _at(e, "links", "download")
                if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                    raise ValueError(f"{page}: the file {folder}{name} has no links.upload or links.download url")
                files.append(_File(f"{folder}{name}", target))
    return sorted(files), sorted(unlisted)


def _offer(files: list[_File], unlisted: list[str]) -> str:
    """What a listing offers a glob and a partner, for an error: its folders, the number of files in each and
    the first names."""
    names: dict[str, list[str]] = {}
    for f in files:
        names.setdefault(f.path.rpartition("/")[0], []).append(f.name)
    shown = [f"{folder + '/' if folder else '(the folder itself)'} ({len(ns)} files: {', '.join(ns[:NAMED])}"
             f"{', ...' if len(ns) > NAMED else ''})" for folder, ns in sorted(names.items())]
    text = ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")
    if unlisted:
        text += (f"; not listed, as params.glob and params.partner cannot match in them: "
                 f"{', '.join(unlisted[:LISTED])}{', ...' if len(unlisted) > LISTED else ''}")
    return text or "no file"


def _by_name(matched: list[_File], param: str, glob: str) -> dict[str, _File]:
    """The files by name; two of one name (in different folders) cannot be told apart by a partner."""
    by_name: dict[str, _File] = {}
    for f in matched:
        if f.name in by_name:
            raise ValueError(f"params.{param} {glob!r} matches two files of one name, {by_name[f.name].path} and "
                             f"{f.path}; params.partner pairs files by name, so give globs that take one folder "
                             "each")
        by_name[f.name] = f
    return by_name


def _choose(files: list[_File], unlisted: list[str], glob: str, partner: str | None,
            count: int | None) -> list[_File]:
    """The array's files in plane order."""
    matched = [f for f in files if fnmatchcase(f.path, glob)]
    if not matched:
        raise ValueError(f"no file matches params.glob {glob!r}; the folder has {_offer(files, unlisted)}")
    chosen = matched                                            # `files` are sorted by path
    if partner is not None:
        others = [f for f in files if fnmatchcase(f.path, partner)]
        if not others:
            raise ValueError(f"no file matches params.partner {partner!r}; the folder has "
                             f"{_offer(files, unlisted)}")
        both = sorted(set(matched) & set(others))
        if both:
            raise ValueError(f"params.glob {glob!r} and params.partner {partner!r} match the same file, e.g. "
                             f"{both[0].path} ({len(both)} such files); the partner is the glob of the other "
                             f"array's files. The folder has {_offer(files, unlisted)}")
        mine, theirs = _by_name(matched, "glob", glob), _by_name(others, "partner", partner)
        chosen = [mine[n] for n in sorted(mine) if n in theirs]
        if not chosen:
            raise ValueError(f"none of the {len(matched)} files params.glob {glob!r} matches has a file of its "
                             f"name among the {len(others)} that params.partner {partner!r} matches (e.g. "
                             f"{matched[0].path} and {others[0].path}); the folder has {_offer(files, unlisted)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(matched)} files"
                         + (f", of which {len(chosen)} have a file of their name among those params.partner "
                            f"{partner!r} matches" if partner is not None else "")
                         + f"; the folder has {_offer(files, unlisted)}")
    return chosen


def _header(data: bytes, f: _File) -> tuple[str, int, int]:
    """(format, height, width) of a greyscale 8-bit file, 'jpeg' or 'png' by its first bytes (the name is not
    trusted), from its header; nothing is decoded."""
    if data[:8] == PNG:
        if len(data) < 26 or data[12:16] != b"IHDR":
            raise ValueError(f"{f.path} ({f.url}): a PNG without its header (IHDR); the file is cut short or "
                             "damaged")
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        bits, colour = data[24], data[25]
        if colour != 0 or bits != 8 or not height or not width:
            raise ValueError(f"{f.path}: a PNG of {height}x{width} (height x width), {bits} bits, colour type "
                             f"{colour} ({PNG_COLOURS.get(colour, 'unknown')}); {GREY}")
        return "png", height, width
    if data[:3] != JPEG:
        raise ValueError(f"{f.path} ({f.url}) is not a JPEG or PNG file: "
                         + (f"it starts {data[:4]!r}" if data else "it is empty (0 bytes)")
                         + "; give a params.glob that leaves it out")
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                      # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in FRAMES:
            if pos + 10 > len(data):
                break
            bits, parts = data[pos + 4], data[pos + 9]
            height, width = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if parts != 1 or bits != 8 or not height or not width:
                raise ValueError(f"{f.path}: a JPEG of {height}x{width} (height x width) with {parts} components "
                                 f"of {bits} bits; {GREY}")
            return "jpeg", height, width
        elif marker in (0xD9, 0xDA):            # end of image, or its data begin: no frame header came
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{f.path} ({f.url}): a JPEG without a frame header (SOF) before its image data; the file "
                     "is cut short or damaged")


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a size: each height and width found among them, read from every file's header (each
    file is fetched for it), with the number of its files and their first names. One file after another: the
    host allows a number of requests in a time (two are made a file), so asking for several at once only brings
    its refusals sooner."""
    found: dict[tuple[int, int], list[str]] = {}
    for f in files:
        _, height, width = _header(io.fetch(f.url).read_bytes(), f)
        found.setdefault((height, width), []).append(f.path)
    if len(found) == 1:
        (height, width), = found
        return f"all {len(files)} files of the array are {height}x{width} (height x width): size: [{height}, {width}]"
    parts = [f"{h}x{w} ({len(paths)} files: {', '.join(paths[:NAMED])}{', ...' if len(paths) > NAMED else ''})"
             for (h, w), paths in sorted(found.items(), key=lambda item: (-len(item[1]), item[0]))]
    return (f"the {len(files)} files of the array have {len(found)} sizes (height x width): {'; '.join(parts)}. "
            "An array has one size and nothing is padded or cropped: bind one array for each size, with a "
            "params.glob that takes the files of that size, and that size")


class _Planes:
    """One file per z plane. The file of a plane is fetched and decoded when the plane is read; the last plane
    is kept, so the patches of one image cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # a JFIF density is a print size (dots per inch), not the sample's

    def __init__(self, io: IO, files: list[_File], size: tuple[int, int], threshold: int | None):
        self._io, self._files, self._size, self._threshold = io, files, size, threshold
        self.shape = (len(files), *size)
        self.dtype = np.dtype(np.uint8)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._size, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def fits(self, f: _File, height: int, width: int) -> None:
        """Raise when a file of height x width is not the array's size, stating the sizes of the array's files."""
        if (height, width) != self._size:
            raise ValueError(f"{f.path} is {height}x{width} (height x width), not params.size {self._size[0]}x"
                             f"{self._size[1]}; {_sizes(self._io, self._files)}")

    def _plane(self, k: int) -> np.ndarray:
        """File k as (height, width) uint8: its decoded values, or 0 and 1 by the threshold."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            data = self._io.fetch(f.url).read_bytes()
            kind, height, width = _header(data, f)
            self.fits(f, height, width)
            plane = np.asarray(imagecodecs.png_decode(data) if kind == "png" else imagecodecs.jpeg_decode(data))
            if plane.shape != self._size or plane.dtype != self.dtype:
                raise ValueError(f"{f.path}: decoded to {plane.dtype} {plane.shape}, its header says uint8 "
                                 f"{self._size}")
            if self._threshold is not None:
                plane = (plane >= self._threshold).astype(np.uint8)
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, partner, threshold, count = p.get("glob"), p.get("partner"), p.get("threshold"), p.get("count")
    size = p.get("size")
    for key, value in (("glob", glob), ("partner", partner)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a pattern over the file paths below the folder, such as "
                             f"'Images/*.jpg', got {value!r}")
    if threshold is not None and not (_whole(threshold) and threshold <= 255):
        raise ValueError("params.threshold must be a whole number from 1 to 255: a pixel is read as 1 where the "
                         "file's value is at least the threshold and as 0 elsewhere (128 for a mask of 0 and 255 "
                         f"with values between the two along its edges), got {threshold!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(map(_whole, size))):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")

    files, unlisted = _walk(io, _listing(io, src.urls[0]), [g for g in (glob, partner) if g is not None] if glob else [])
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"folder, such as 'Images/*.jpg'; the folder has {_offer(files, unlisted)}")
    chosen = _choose(files, unlisted, glob, partner, count)
    if size is None:
        raise ValueError(f"params.size is required: [height, width] of every file of the array; {_sizes(io, chosen)}")
    array = _Planes(io, chosen, (size[0], size[1]), threshold)
    _, height, width = _header(io.fetch(chosen[0].url).read_bytes(), chosen[0])
    array.fits(chosen[0], height, width)
    return array
