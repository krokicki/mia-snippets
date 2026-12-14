"""8-bit PNG images of one size in a folder of an OSF project (osf.io), or the YOLO box tables that belong to
them in a sibling folder, found through the OSF API's listing of the folder, one image per z plane.

The url is the page of the project's storage in the OSF web app, https://osf.io/<node>/files/<provider> (a
record's download_url), whose folder is the storage root, or the API's listing of a folder,
https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/ (without a folder id, the storage root). The
page is the web app's shell and names no file; the files of its project are listed by the API at
https://api.<the page's host>/v2/nodes/<node>/files/<provider>/, a JSON:API document, not an HTML index, so
`io.list` and a glob url cannot read it. `params.folder` names the folder of the images below the url's
(`dataset_full/smear-slices/train/images`) and `params.tables`, on a label array, the folder of the box tables
(`dataset_full/smear-slices/train/labels`). Only these two folders are listed, and the folders on the way to them
(their subfolders alone): the project may hold a hundred thousand files, and the API hands out 100 names a request.

The array is the folder's `.png` files that `params.glob` matches, in name order, or the first `params.count` of
them: the listing is asked for sorted by name, and read no further than the count needs. A label array is given
the same `folder`, `glob` and `count` as its raw, so it holds the same images in the same order, and plane k is
the table with the file name stem of image k (`<stem>.txt` in the tables' folder for `<stem>.png` in the images'):
rows `class x_center y_center width height`, the four numbers as fractions of the image's width and height,
filled as boxes on the image's pixel grid. A table without rows is an all-background plane.

`open_array` reads the listings and the first image's PNG header; `read` fetches the file of each plane whole
from its storage url (`links.upload` of its listing entry).
"""
import json
import math
import re
from fnmatch import fnmatchcase
from typing import Iterator, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
IMAGE_EXT = ".png"      # the files of the images' folder that are images
TABLE_EXT = ".txt"      # the box table of <stem>.png is <stem>.txt
PAGE = 100              # entries per listing page: the API's largest (it sends 10 unasked)
PAGES = 20              # pages one listing is read for at most: the API limits the requests of a client
SHOWN = 12              # names an error lists
SAMPLED = 8             # box tables an error reads to say which class ids the tables use
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SAMPLES = {0: 1, 2: 3, 6: 4}    # PNG colour type -> samples per pixel: grey, RGB, RGB + alpha
# the page of a project's storage in the OSF web app, and the API's listing of a folder of it
PAGE_URL = re.compile(r"(https?)://(?!api\.)([^/?#]+)/([A-Za-z0-9]+)/files/([A-Za-z0-9_]+)/?")
API_URL = re.compile(r"https?://[^/?#]+/v2/nodes/[A-Za-z0-9]+/files/[A-Za-z0-9_]+/(?:[^/?#]+/)?")
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider> (its "
         "folder is the storage root), or the OSF API url of a folder's listing, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/ (no folder id: the storage root)")

Row = tuple[int, float, float, float, float]    # class id, x_center, y_center, width, height (fractions)
Header = tuple[int, int, int]                   # height, width, samples per pixel


class _File(NamedTuple):
    name: str           # its name in its folder, e.g. 21123_17_216000_40000.png
    url: str            # where its bytes are
    size: int | None    # its length in bytes as the listing gives it


def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _listing(href: str, kind: str, text: str | None) -> str:
    """The url that lists the entries of one kind (file, folder) of the folder at `href`, sorted by name, whose
    names contain `text`."""
    query = f"filter[kind]={kind}" + (f"&filter[name]={text}" if text else "") + f"&page[size]={PAGE}&sort=name"
    return f"{href}{'&' if '?' in href else '?'}{query}"


def _pages(io: IO, url: str) -> Iterator[tuple[list[dict], int, bool]]:
    """(entries, the listing's total, whether a page follows) for each page of the listing at `url`, as long as
    the caller goes on asking. The API answers no range request, so each page is taken whole."""
    seen: set[str] = set()
    while url is not None:
        if url in seen:
            raise ValueError(f"{url}: the listing's links.next leads back to a page already read")
        seen.add(url)
        data = io.fetch(url).read_bytes()
        try:
            doc = json.loads(data)
        except ValueError:
            doc = None
        if not isinstance(_at(doc, "data"), list):
            raise ValueError(f"{url} is not an OSF file listing (a JSON document with a `data` list; it starts "
                             f"{data[:60]!r}); {TAKES}")
        entries = [e for e in doc["data"] if isinstance(e, dict)]
        nxt, total = _at(doc, "links", "next"), _at(doc, "links", "meta", "total")
        url = nxt if isinstance(nxt, str) and nxt else None
        yield entries, total if isinstance(total, int) else len(entries), url is not None


def _name(entry: dict, url: str) -> str:
    name = _at(entry, "attributes", "name")
    if not isinstance(name, str) or not name or "/" in name:
        raise ValueError(f"{url}: an entry of the listing has no usable attributes.name ({name!r})")
    return name


def _subfolders(io: IO, href: str) -> dict[str, str]:
    """The subfolders of the folder at `href`: name -> the url of its listing. The folder's files are not
    listed."""
    url, out = _listing(href, "folder", None), {}
    for n, (entries, total, more) in enumerate(_pages(io, url), 1):
        for e in entries:
            sub = _at(e, "relationships", "files", "links", "related", "href")
            if _at(e, "attributes", "kind") != "folder" or not isinstance(sub, str):
                raise ValueError(f"{url}: the entry {_name(e, url)!r} of a listing of folders is no folder with a "
                                 "relationships.files link to its listing")
            out[_name(e, url)] = sub
        if more and n == PAGES:
            raise ValueError(f"{url}: the folder has {total} subfolders, more than the {PAGES * PAGE} this "
                             "snippet lists; bind the url of a folder further down")
    return out


def _root(io: IO, url: str) -> tuple[str, dict[str, str]]:
    """(the API's listing url of the url's folder, the subfolders of it that are known already: name -> the url
    of its listing). The url is read as the binding gives it, so that the harness holds the validators of the
    source it records for a crop.

    A page of the web app, https://<host>/<node>/files/<provider>, is its shell: the same bytes at every address,
    which the browser fills from the API. So nothing is read from it, and the project and its storage are taken
    from the address: its listing is https://api.<host>/v2/nodes/<node>/files/<provider>/, the storage root. An
    API url is the listing itself, and its first page (10 entries of any kind) names subfolders."""
    if page := PAGE_URL.fullmatch(url):
        io.fetch(url)
        scheme, host, node, provider = page.groups()
        return f"{scheme}://api.{host}/v2/nodes/{node}/files/{provider}/", {}
    if not API_URL.fullmatch(url):
        raise ValueError(f"{TAKES}, with no '::' and no query (the folder of the images below it goes in "
                         f"params.folder, the pattern of their names in params.glob), got {url!r}")
    entries, _, _ = next(_pages(io, url))
    subs = {}
    for e in entries:
        sub = _at(e, "relationships", "files", "links", "related", "href")
        if _at(e, "attributes", "kind") == "folder" and isinstance(sub, str):
            subs[_name(e, url)] = sub
    return url, subs


def _resolve(io: IO, href: str, path: str, param: str, given: dict[str, str]) -> str:
    """The listing url of the folder at `path` below the folder at `href`; '' is that folder itself. `given` are
    subfolders of the first already known, which spare a request when the path begins with one. A name that is
    not there raises with the folders that are."""
    walked = ""
    for name in path.split("/") if path else []:
        subs = given if name in given else _subfolders(io, href)
        if name not in subs:
            above = walked or "the url's folder"
            raise ValueError(f"params.{param} {path!r}: {above} has no folder "
                             f"{name!r}; its folders are {_shown(sorted(subs), '/') if subs else 'none'}")
        href, walked, given = subs[name], f"{walked}{name}/", {}
    return href


def _shown(names: list[str], suffix: str = "") -> str:
    return ", ".join(f"{n}{suffix}" for n in names[:SHOWN]) + (f", ... ({len(names)})" if len(names) > SHOWN else "")


def _stem(name: str) -> str:
    """A file's name without its last extension: what pairs a box table with its image."""
    return name.rpartition(".")[0] or name


def _text(glob: str | None) -> str | None:
    """A text that the stem of every name matching `glob` contains, for the API to filter the listing by (it
    keeps the names that contain it, whatever their case), or None: the longest run of plain characters in the
    glob before its last literal dot. Images and tables are both listed with it, since they share their stems."""
    if glob is None:
        return None
    runs, run, i = [], "", 0
    while i < len(glob):
        ch = glob[i]
        if ch in "*?[":
            if ch == "[":               # a character set when it is closed, as fnmatch reads it; else a plain [
                closed = glob.find("]", i + (3 if glob[i + 1:i + 2] == "!" else 2))
                i = closed if closed > 0 else i
            runs, run = runs + [run], ""
        else:
            run += ch
        i += 1
    runs.append(run)
    last = max((k for k, r in enumerate(runs) if "." in r), default=None)
    if last is None:
        return None                     # no dot is certain, so no text is certain to lie in the stem
    plain = re.findall(r"[A-Za-z0-9_.-]+", "\n".join(runs[:last] + [runs[last].rpartition(".")[0]]))
    return max(plain, key=len, default=None)


def _file(entry: dict, url: str) -> _File:
    name = _name(entry, url)
    # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/, redirects to.
    # Read there, a file costs osf.io no request
    target = _at(entry, "links", "upload") or _at(entry, "links", "download")
    if not isinstance(target, str) or not target.startswith(("https://", "http://")):
        raise ValueError(f"{url}: the file {name} has no links.upload or links.download url")
    size = _at(entry, "attributes", "size")
    return _File(name, target, size if isinstance(size, int) and not isinstance(size, bool) else None)


def _images(io: IO, href: str, folder: str, glob: str | None, count: int | None) -> list[_File]:
    """The array's image files in plane order: the `.png` files of the folder at `href` that match `glob`, by
    name, or the first `count` of them."""
    text = _text(glob)
    url = _listing(href, "file", text)
    where = f"the folder {folder!r}" if folder else "the url's folder"
    narrowed = f" whose names contain {text!r} (the text of params.glob that the listing is asked for)" if text \
        else ""
    found: list[_File] = []
    other: list[str] = []
    total, more = 0, False
    for n, (entries, total, more) in enumerate(_pages(io, url), 1):
        for e in entries:
            f = _file(e, url)
            if f.name.lower().endswith(IMAGE_EXT) and (glob is None or fnmatchcase(f.name, glob)):
                found.append(f)
            else:
                other.append(f.name)
        if count is not None and len(found) >= count:
            break
        if more and count is None and total > PAGES * PAGE:
            raise ValueError(f"{where} holds {total} files{narrowed}, more than the {PAGES * PAGE} that one array "
                             f"lists ({PAGES} requests of {PAGE} names): give params.count, and the array is the "
                             "first so many in name order, and/or a params.glob with more text before its "
                             f"extension, such as {_example(entries)!r}. Its first files by name are "
                             f"{', '.join(_name(e, url) for e in entries[:SHOWN])}, ...")
        if more and n == PAGES:
            raise ValueError(f"{len(found)} of the first {PAGES * PAGE} of the {total} files of {where}{narrowed} "
                             f"are {IMAGE_EXT} files that params.glob {glob!r} matches, fewer than params.count "
                             f"{count}, and this snippet lists no further: give a glob with more text before its "
                             "extension, or a smaller count")
    if not found:
        raise ValueError(f"no {IMAGE_EXT} file of {where}{f' matches params.glob {glob!r}' if glob else ''}: "
                         f"{_offer(io, href)}"
                         + ("" if folder else "; params.folder names the folder of the images below the url's"))
    if count is not None and len(found) < count:
        raise ValueError(f"params.count is {count}, but {where} has {len(found)} {IMAGE_EXT} files"
                         + (f" that match params.glob {glob!r}" if glob else "")
                         + f", e.g. {_shown([f.name for f in found])}")
    return sorted(found[:count])


def _example(entries: list[dict]) -> str:
    """A glob that takes the files beginning as the first of `entries` does: up to its first `_`, or the first
    half of its stem."""
    name = next((n for e in entries if isinstance(n := _at(e, "attributes", "name"), str)), "name")
    head, sep, _ = name.partition("_")
    return f"{head}{sep}*{IMAGE_EXT}" if sep else f"{_stem(name)[:max(1, len(_stem(name)) // 2)]}*{IMAGE_EXT}"


def _offer(io: IO, href: str) -> str:
    """What the folder at `href` offers, for an error: the number of its files, the first names and its
    folders."""
    url = _listing(href, "file", None)
    entries, total, _ = next(_pages(io, url))
    subs = _subfolders(io, href)
    names = ", ".join(_name(e, url) for e in entries[:SHOWN]) + (", ..." if total > SHOWN else "")
    return (f"it has {total} files{f', by name: {names}' if entries else ''}; its folders are "
            f"{_shown(sorted(subs), '/') if subs else 'none'}")


def _tables(io: IO, href: str, folder: str, glob: str | None, images: list[_File]) -> list[_File]:
    """The box table of each image, in the images' order: the file `<stem>.txt` of the folder at `href`. The
    listing is read until every image has its table."""
    wanted = {_stem(f.name) for f in images}
    url = _listing(href, "file", _text(glob))
    found: dict[str, _File] = {}
    other: list[str] = []
    listed, total = 0, 0
    for n, (entries, total, more) in enumerate(_pages(io, url), 1):
        listed += len(entries)
        for e in entries:
            f = _file(e, url)
            if f.name.lower().endswith(TABLE_EXT) and _stem(f.name) in wanted:
                found[_stem(f.name)] = f
            else:
                other.append(f.name)
        if len(found) == len(wanted) or n == PAGES:
            break
    if missing := [f.name for f in images if _stem(f.name) not in found]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no box table <stem>{TABLE_EXT} among "
                         f"the {'first ' if listed < total else ''}{listed} of the {total} files of the folder "
                         f"params.tables {folder!r}, e.g. {_shown(missing)}"
                         + (f"; it has {_shown(other)}" if other else "")
                         + ". A table is paired with its image by file name stem; give a params.glob (and count) "
                         "that takes the images that have tables")
    return [found[_stem(f.name)] for f in images]


def _header(io: IO, f: _File) -> Header:
    """(height, width, samples) of an image, from its PNG header; nothing is decoded. The file is fetched whole
    for it: reading its plane needs all of it, and a range read would cost the host further requests."""
    with open(io.fetch(f.url), "rb") as fh:
        return _ihdr(fh.read(29), f)


def _ihdr(head: bytes, f: _File) -> Header:
    if head[:8] != PNG_SIGNATURE or head[12:16] != b"IHDR" or len(head) < 29:
        raise ValueError(f"{f.name} ({f.url}) is not a PNG file: it starts {head[:8]!r}; give a params.glob that "
                         "leaves it out")
    nx, ny = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if depth != 8 or colour not in SAMPLES:
        kind = {0: "grey", 2: "RGB", 3: "palette", 4: "grey + alpha", 6: "RGB + alpha"}.get(colour, "unknown")
        raise ValueError(f"{f.name}: a {depth}-bit PNG of colour type {colour} ({kind}); this snippet reads 8-bit "
                         "PNGs of grey, RGB or RGB + alpha samples only")
    return ny, nx, SAMPLES[colour]


def _rows(data: bytes, name: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for a file without rows (an image without boxes)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not a text file, so not a YOLO box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{name} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             "height' (a row with more numbers is a polygon, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{name} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w < 0 or h < 0:
            raise ValueError(f"{name} line {n}: {line[:80]!r} has a field that is not finite, or a negative size")
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows


def _table(io: IO, f: _File) -> list[Row]:
    """The rows of a box table; one that the listing gives as 0 bytes long has none, and is not asked for."""
    return [] if f.size == 0 else _rows(io.fetch(f.url).read_bytes(), f.name)


def _edge(v: float) -> int:
    """The pixel boundary nearest to an edge given in pixels (halfway goes up, so a box keeps its width)."""
    return math.floor(v + 0.5)


def _paint(size: tuple[int, int], rows: list[Row], mode: str, classes: list[str] | None, name: str) -> np.ndarray:
    """A plane of `size` (height, width) with the boxes of one table filled. A box's edges, (centre -+ size / 2)
    * image size, are moved to the nearest pixel boundaries and then to the image's border where they pass it.
    instance: the box's 1-based number among the rows of its table; semantic: class id + 1. 0 is background. The
    largest box is painted first, so the smaller of two overlapping boxes is on top (of two with one area, the
    later row). A box that keeps no pixel of the image raises."""
    ny, nx = size
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows, 1):
        if classes is not None and cls >= len(classes):
            used = sorted({r[0] for r in rows})
            raise ValueError(f"{name}: box {i} has class id {cls}, but params.classes names the ids "
                             f"0..{len(classes) - 1} only ({classes}); this table uses the class ids {used}")
        value = i if mode == "instance" else cls + 1
        if value > 65535:
            raise ValueError(f"{name}: box {i} would get the id {value}, which exceeds uint16")
        x0, x1 = max(_edge((xc - w / 2) * nx), 0), min(_edge((xc + w / 2) * nx), nx)
        y0, y1 = max(_edge((yc - h / 2) * ny), 0), min(_edge((yc + h / 2) * ny), ny)
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{name}: box {i} (class {cls}: centre {xc}, {yc}, size {w} x {h}) keeps no pixel of "
                             f"its {nx}x{ny} (width x height) image: x {x0}..{x1}, y {y0}..{y1}; the rows must be "
                             "fractions of the image's width and height")
        boxes.append((-(x1 - x0) * (y1 - y0), i, value, x0, y0, x1, y1))
    out = np.zeros(size, np.uint16)
    for _, _, value, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = value
    return out


class _Planes:
    """One image per z plane. Images: axes zyx (grey) or zcyx (c = the PNG's samples: R, G, B and alpha when it
    has one), uint8. Box tables (`tables` given): axes zyx, uint16, `tables[k]` the table of image k. The file of
    a plane is fetched and decoded when the plane is read; the last plane is kept, so the channels and patches
    of one image cost one decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file, inflated whole
    voxel_size_nm = None        # neither a box table nor these PNGs (no pHYs chunk) state a pixel size

    def __init__(self, io: IO, images: list[_File], header: Header, tables: list[_File] | None,
                 mode: str | None, classes: list[str] | None):
        self._io, self._images, self._header = io, images, header
        self._tables, self._mode, self._classes = tables, mode, classes
        self._last: tuple[int, np.ndarray] | None = None
        c = (header[2],) if tables is None and header[2] > 1 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + header[:2]
        self.dtype = np.dtype("uint8" if tables is None else "uint16")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return np.array(self._plane(range(len(self._images))[z])[inner])    # IndexError out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (C, Y, X)."""
        if self._last is None or self._last[0] != k:
            self._last = (k, self._image(k) if self._tables is None else self._boxes(k))
        return self._last[1]

    def _same(self, header: Header, f: _File) -> None:
        """Raise for an image that is not on the grid of the first: an array has one shape."""
        first = self._images[0].name
        if header[:2] != self._header[:2]:
            raise ValueError(f"{f.name} is {header[0]}x{header[1]} (height x width), the first image {first} "
                             f"{self._header[0]}x{self._header[1]}: the images of one array must have one size; "
                             "give a params.glob that takes the images of one size")
        if self._tables is None and header[2] != self._header[2]:
            raise ValueError(f"{f.name} has {header[2]} samples per pixel, the first image {first} "
                             f"{self._header[2]}: the images of one array must have the same samples; give a "
                             "params.glob that takes the images of one kind")

    def _image(self, k: int) -> np.ndarray:
        f = self._images[k]
        data = self._io.fetch(f.url).read_bytes()
        header = ny, nx, ns = _ihdr(data[:29], f)
        self._same(header, f)
        a = np.asarray(imagecodecs.png_decode(data))
        if a.shape != ((ny, nx) if ns == 1 else (ny, nx, ns)) or a.dtype != self.dtype:
            raise ValueError(f"{f.name}: decoded as {a.dtype} {a.shape}, its header says {ny} x {nx}, {ns} "
                             "samples of 8 bits")
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if ns > 1 else a

    def _boxes(self, k: int) -> np.ndarray:
        table = self._tables[k]
        rows = _table(self._io, table)
        if not rows:        # nothing to draw: the image, whose size only the boxes need, is not read
            return np.zeros(self._header[:2], self.dtype)
        image = self._images[k]
        self._same(_header(self._io, image), image)     # the fractions are of this image's width and height
        return _paint(self._header[:2], rows, self._mode, self._classes, table.name)


def _class_ids(io: IO, tables: list[_File]) -> str:
    """Which class ids the tables use, for an error, from the first tables that have rows. One table after
    another: the host allows a number of requests in a time."""
    boxes: dict[int, int] = {}
    read = 0
    for f in tables:
        if read == SAMPLED:
            break
        if rows := _table(io, f):
            read += 1
            for row in rows:
                boxes[row[0]] = boxes.get(row[0], 0) + 1
    if not boxes:
        return f"None of the {len(tables)} tables of the array has a row"
    used = ", ".join(f"{cls} ({n} box{'es' if n > 1 else ''})" for cls, n in sorted(boxes.items()))
    return (f"The first {read} of the array's {len(tables)} tables that have rows use the class ids {used}; no "
            "file beside the tables names the classes, so the names of a class list come from the dataset's "
            "description, in class id order from 0")


def _path(value: object, param: str, example: str) -> str:
    """A folder path param as its names joined by '/', '' when it is left out."""
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip("/") or "//" in value or "::" in value:
        raise ValueError(f"params.{param} must be the path of a folder below the url's folder, its names "
                         f"joined by '/', such as {example!r}, got {value!r}")
    return value.strip("/")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, count, boxes, classes = p.get("glob"), p.get("count"), p.get("boxes"), p.get("classes")
    folder = _path(p.get("folder"), "folder", "images")
    tables = _path(p.get("tables"), "tables", "labels") if p.get("tables") is not None else None
    if glob is not None and (not isinstance(glob, str) or not glob or "/" in glob):
        raise ValueError("params.glob must be a pattern over the file names of the images' folder (fnmatch "
                         f"syntax, no '/'), such as '21123_17_*.png', got {glob!r}")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if tables is None and (boxes is not None or classes is not None):
        raise ValueError("params.boxes and params.classes belong to a label array, which params.tables makes: the "
                         "folder of the box tables below the url's folder, such as 'labels'")
    if len(src.urls) != 1:
        raise ValueError(f"{TAKES}: one url, got {list(src.urls)}")

    root, given = _root(io, src.urls[0])
    images = _images(io, _resolve(io, root, folder, "folder", given), folder, glob, count)
    if tables is None:
        return _Planes(io, images, _header(io, images[0]), None, None, None)
    paired = _tables(io, _resolve(io, root, tables, "tables", given), tables, glob, images)
    if boxes is None:
        raise ValueError("params.tables makes this a label array: set params.boxes, 'instance' (each box filled "
                         "with its 1-based number among the rows of its table, which needs no class names) or "
                         "'semantic' (with its class id + 1, and params.classes the class names). "
                         f"{_class_ids(io, paired)}")
    if boxes == "instance" and classes is not None:
        raise ValueError("params.classes belongs to boxes: semantic; boxes: instance fills a box with its row "
                         "number, whatever its class")
    if boxes == "semantic" and classes is None:
        raise ValueError("boxes: semantic needs params.classes, the class names in class id order from 0 (a box "
                         f"is filled with its class id + 1). {_class_ids(io, paired)}")
    return _Planes(io, images, _header(io, images[0]), paired, boxes, classes)
