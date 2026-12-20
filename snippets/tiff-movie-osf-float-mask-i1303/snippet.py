"""One plain multi-page TIFF of uncompressed grey pages, a movie whose pages are its frames, as one array with a
t axis (tyx), every frame in it; the file is a direct http URL or a file of an OSF project's storage, found by
its path through the OSF API's listing. A mask movie stored as floats 0.0 and 1.0 is presented as uint8 0 and 1
(`params.binary`).

Frame i is page i of the file: the order the pages have in the IFD chain. Nothing is sorted and nothing is taken
from a name.

The number of frames is what the file states: the shape of tifffile's shaped description (`{"shape": [90, 96,
96]}`), which costs the file's first block, or, for a file without one, the number of its pages, which costs a
walk of its IFDs at open. A read asks for the rows it covers, by range, at the offsets each page's own IFD
gives; the IFDs are read, and the pages counted against the stated shape, before the first pixel is returned.
"""
import json
import re
from typing import Callable

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-movie-osf-float-mask-i1303"
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 40          # listing pages one open reads at most: the API allows a client without a token 100 requests an hour
FEW = 6             # the names of a folder an error gives where they follow no pattern
IDS = 400           # the names of a folder an error gives where they differ in one part only
VALUES = 8          # the values an error about a mask names
ONE = 8 << 20       # the longest run of bytes `io` asks a host for in one request
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API_PAGE = re.compile(r"https?://api\.osf\.io/v2/nodes/[a-z0-9]+/files/[a-z0-9]+/(?:[a-z0-9]+/)?(?:\?.*)?")
API = "https://api.osf.io/v2/nodes"
TAKES = ("the url of one TIFF file (https://osf.io/download/<id>/), or, with params.path, the page of an OSF "
         "project's storage, https://osf.io/<node>/files/<provider> (<provider> is osfstorage for the files kept "
         "on OSF itself), or the OSF API's listing of that storage or of a folder in it, "
         "https://api.osf.io/v2/nodes/<node>/files/<provider>/ or .../<provider>/<folder id>/")
TIME = "TQI"        # what a shaped description may name the axis of the pages for them to be frames: time, or nothing


# -- the file of an OSF storage

def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _sized(url: str) -> str:
    """A listing url asking for PAGE entries a page."""
    return url if "page[size]=" in url else f"{url}{'&' if '?' in url else '?'}page[size]={PAGE}"


def _entries(io: IO, url: str, left: list[int]) -> list[tuple[str, bool, dict]]:
    """(name, is a folder, entry) of each entry of the folder listing at `url`, all its pages, sorted by name. The
    API answers no range request, so each page is taken whole."""
    entries: list[tuple[str, bool, dict]] = []
    seen: set[str] = set()
    page: str | None = url
    while page is not None:
        if page in seen:
            raise ValueError(f"{page}: the listing's links.next leads back to a page already read")
        if left[0] == 0:
            raise ValueError(f"{url}: the listing takes more than {PAGES} pages of {PAGE} entries; bind the "
                             "API's listing of a folder further down")
        seen.add(page)
        left[0] -= 1
        data = io.fetch(page).read_bytes()
        try:
            doc = json.loads(data)
        except ValueError:
            doc = None
        if not isinstance(_at(doc, "data"), list):
            raise ValueError(f"{page} is not an OSF file listing (a JSON document with a `data` list; it starts "
                             f"{data[:60]!r}); {NAME} takes {TAKES}")
        for e in doc["data"]:
            name = _at(e, "attributes", "name")
            if not isinstance(name, str) or not name or "/" in name:
                raise ValueError(f"{page}: an entry of the listing has no usable attributes.name ({name!r})")
            entries.append((name, _at(e, "attributes", "kind") == "folder", e))
        nxt = _at(doc, "links", "next")
        page = nxt if isinstance(nxt, str) and nxt else None
    return sorted(entries, key=lambda entry: entry[0])


def _below(page: str, folder: str, entry: dict) -> str:
    """The listing of a folder, from its entry in its parent's."""
    href = _at(entry, "relationships", "files", "links", "related", "href")
    if not isinstance(href, str) or not href.startswith(("https://", "http://")):
        raise ValueError(f"{page}: the folder {folder} has no relationships.files link to its listing")
    return _sized(href)


def _names(names: list[str]) -> str:
    """The file names of one folder, for an error: all of them where they differ in one part only (a number),
    as that part's values, else the first few."""
    if len(names) <= FEW:
        return ", ".join(names)
    first, last = min(names), max(names)          # the common beginning of all is that of these two
    head = next((i for i, (a, b) in enumerate(zip(first, last)) if a != b), min(len(first), len(last)))
    backwards = [n[head:][::-1] for n in names]
    first, last = min(backwards), max(backwards)
    tail = next((i for i, (a, b) in enumerate(zip(first, last)) if a != b), min(len(first), len(last)))
    while head and names[0][head - 1].isdigit():                   # 00002 and 01606 share a 0 that is the id's
        head -= 1
    while tail and names[0][len(names[0]) - tail].isdigit():
        tail -= 1
    if head + tail == 0 or len(names) > IDS:
        return f"{', '.join(names[:FEW])}, ..."
    prefix, suffix = names[0][:head], names[0][len(names[0]) - tail:]
    return f"{prefix}<n>{suffix} with <n> one of {', '.join(n[head:len(n) - tail] for n in names)}"


def _offer(folder: str, entries: list[tuple[str, bool, dict]]) -> str:
    """What one folder offers params.path."""
    files = [name for name, is_folder, _ in entries if not is_folder]
    folders = [f"{folder}{name}/" for name, is_folder, _ in entries if is_folder]
    said = [f"{len(files)} file(s): {_names(files)}"] if files else []
    if folders:
        said.append(f"the folder(s) {', '.join(folders[:IDS])}{', ...' if len(folders) > IDS else ''}")
    return f"{folder or 'the bound folder'} has {' and '.join(said) if said else 'nothing'}"


def _tree(io: IO, listing: str) -> str:
    """What the storage below `listing` offers params.path: every folder with its files, as far as PAGES pages
    of listings go."""
    left = [PAGES]
    said: list[str] = []
    todo = [("", listing)]
    while todo:
        folder, page = todo.pop(0)
        if left[0] == 0:
            said.append(f"{folder} and {len(todo)} more folder(s) were not listed ({PAGES} pages read)")
            break
        try:
            entries = _entries(io, page, left)
        except ValueError:
            if left[0]:
                raise
            said.append(f"{folder} was not listed to its end ({PAGES} pages read)")
            break
        said.append(_offer(folder, entries))
        todo += [(f"{folder}{name}/", _below(page, f"{folder}{name}/", e)) for name, is_folder, e in entries
                 if is_folder]
    return "; ".join(said)


def _locate(io: IO, url: str, path: object) -> tuple[str, str]:
    """(the url of the movie's bytes, what an error calls the file) for a bound url and params.path."""
    web = WEB_PAGE.fullmatch(url)
    if web is None and API_PAGE.fullmatch(url) is None:
        if path is not None:
            raise ValueError(f"{url}: params.path {path!r} names a file below an OSF storage, and this url is not "
                             f"one: {NAME} takes {TAKES}. A file's own url is bound without params.path")
        return url, url
    if web is not None:
        # The page is fetched although it lists nothing (the web app's shell, the same for every project): the
        # harness records the validators of a bound url as the array's source, and keeps the page in the dataset
        # cache with the listing, where a job without the hosts finds both. It costs osf.io one small file a job.
        io.fetch(url)
        listing = _sized(f"{API}/{web[1]}/files/{web[2]}/")
    else:
        listing = _sized(url)
    if path is None:
        raise ValueError(f"{url}: params.path is needed, the path of the movie's file below this storage, such "
                         f"as 'images/synthetic_cell_id=00002_stack.tif': {_tree(io, listing)}")
    if not isinstance(path, str) or not path.strip("/") or "//" in path.strip("/"):
        raise ValueError(f"{url}: params.path is {path!r}, not the path of a file below this storage, such as "
                         "'images/synthetic_cell_id=00002_stack.tif'")
    parts = path.strip("/").split("/")
    left = [PAGES]
    folder, page = "", listing
    for i, part in enumerate(parts):
        entries = _entries(io, page, left)
        last = i == len(parts) - 1
        found = [e for name, is_folder, e in entries if name == part and is_folder != last]
        if len(found) != 1:
            what = "file" if last else "folder"
            other = any(name == part for name, _, _ in entries)
            raise ValueError(f"{url}: params.path {path!r} does not fit: {folder or 'the bound folder'} has "
                             + (f"{len(found)} {what}s named {part!r}" if found else
                                f"no {what} {part!r}" + (f" ({part!r} is a {'folder' if last else 'file'})"
                                                         if other else ""))
                             + f". {_offer(folder, entries)}")
        if last:
            # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/, redirects
            # to. Read there, a file costs osf.io no request; osf.io refuses requests (429) after a few hundred
            target = _at(found[0], "links", "upload") or _at(found[0], "links", "download")
            if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                raise ValueError(f"{page}: the file {path} has no links.upload or links.download url")
            return target, f"{url} {path.strip('/')}"
        folder = f"{folder}{part}/"
        page = _below(page, folder, found[0])
    raise AssertionError("unreachable: a path has a last part")


# -- the movie

class _Movie:
    axes = "tyx"
    voxel_size_nm = None        # such a file states none: tifffile's resolution tags (1/1, no unit) are a print size

    def __init__(self, io: IO, url: str, name: str, binary: bool):
        self._io, self._url, self._name, self._binary = io, url, name, binary
        self._many: Callable | None = getattr(io, "read_many", None)
        self._local = None                          # the whole file, for a host that cannot be read by range
        self._held = False                          # a short file was asked for whole
        self.access = "chunk"                       # a read costs the rows it covers; a short file, the file (below)
        self._table: list[tuple[int, np.ndarray]] | None = None    # per page: rows a strip, each strip's offset
        self._frames: int = self._with_file(self._head)
        # A file that one request brings is taken in one, when it is first read, and not as the rows of each read:
        # by range it costs its host a request for its start, one for its IFDs and one for each further part a
        # frame lies in, and the hosts these files are on refuse a client after few requests (429)
        if self._size <= ONE:
            self.access = "file"
        self.shape: tuple[int, ...] = (self._frames, *self._kind[:2])
        self.dtype = np.dtype(np.uint8) if binary else self._stored.newbyteorder("=")

    # -- bytes

    def _with_file(self, work: Callable):
        """`work` of the file, seekable: read by range, or whole where its host gives no size or ignores Range."""
        if self._local is None:
            try:
                with self._io.open(self._url) as fh:
                    return work(fh)
            except NeedsFetch:
                self._stage()
        with open(self._local, "rb") as fh:
            return work(fh)

    def _stage(self) -> None:
        """Take the file whole: its host gives no size or ignores Range."""
        self._local = self._io.fetch(self._url)
        self.access = "file"

    def _get(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes [start, end) of each span, all at once where `io` can."""
        bodies = None
        try:
            if self._local is None and self._many is not None:
                bodies = self._many([(self._url, start, end) for start, end in spans])
            elif self._local is None:
                with self._io.open(self._url) as fh:
                    bodies = [_span(fh, start, end) for start, end in spans]
        except NeedsFetch:      # a host that ignores Range
            self._stage()
        if bodies is None:
            with open(self._local, "rb") as fh:
                bodies = [_span(fh, start, end) for start, end in spans]
        for (start, end), body in zip(spans, bodies):
            if body is None or len(body) != end - start:
                raise ValueError(f"{self._name}: {0 if body is None else len(body)} of the {end - start} bytes at "
                                 f"offset {start} came, of a file of {self._size} bytes")
        return bodies

    # -- structure

    def _head(self, fh) -> int:
        """What the file's first IFD says: sets the page's kind and returns the number of frames."""
        name = self._name
        self._size = fh.seek(0, 2)
        fh.seek(0)
        magic = fh.read(4)
        if magic not in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
            raise ValueError(f"{name}: not a TIFF: it starts with {magic!r}")
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]
            self._kind = self._what(page, 0)
            self._stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)     # as the file holds it
            has = f"page 0 is {page.shape[0]} x {page.shape[1]} {page.dtype}, stored raw"
            if tif.is_imagej or tif.is_ome:
                raise ValueError(f"{name}: an {'ImageJ' if tif.is_imagej else 'OME'} TIFF ({has}): it states "
                                 f"its axes itself and is another reader's. {NAME} reads a plain file whose "
                                 "pages are the frames of a movie")
            frames = self._stated(page, has)
            if frames is None:      # no shaped description: the frames are the pages, which only a walk counts
                self._table = self._walk(tif, None)
                frames = len(self._table)
        return frames

    def _what(self, page: tifffile.TiffPage, k: int) -> tuple[int, int, str]:
        """(rows, columns, dtype) of a page of grey pixels stored raw in strips, top row first. Raises ValueError,
        with what the page is, for any other."""
        name = self._name
        is_ = (f"page {k} is {page.axes} {tuple(page.shape)} {page.dtype}, {page.samplesperpixel} sample(s) a "
               f"pixel, compression {page.compression.name if hasattr(page.compression, 'name') else page.compression}"
               f"{', in tiles' if page.is_tiled else ''}")
        if page.dtype is None or len(page.shape) != 2 or page.samplesperpixel != 1 or page.imagedepth != 1:
            raise ValueError(f"{name}: {is_}: {NAME} reads grey pages of y x pixels, one sample each")
        if np.dtype(page.dtype).kind not in "iuf" or np.dtype(page.dtype).itemsize * 8 != page.bitspersample:
            raise ValueError(f"{name}: {is_}, {page.bitspersample} bits a sample: {NAME} reads whole numbers of 8 "
                             "to 64 bits and floats of 16 to 64")
        if int(page.compression) != 1 or int(page.predictor) != 1 or int(page.fillorder) != 1 or page.is_tiled:
            raise ValueError(f"{name}: {is_}, predictor {int(page.predictor)}: {NAME} reads pages stored raw in "
                             "strips, whose rows are byte ranges; a compressed page is not read by range")
        orientation = page.tags.get(274)
        if orientation is not None and int(orientation.value) != 1:
            raise ValueError(f"{name}: {is_}, with Orientation {int(orientation.value)}: {NAME} gives the rows as "
                             "stored, top row first")
        return int(page.shape[0]), int(page.shape[1]), str(np.dtype(page.dtype))

    def _stated(self, page: tifffile.TiffPage, has: str) -> int | None:
        """The number of frames tifffile's shaped description states; None for a file without one. Raises
        ValueError for a stated shape that is not frames of y x pixels."""
        ny, nx = self._kind[:2]
        for tag in page.tags.values():
            text = tag.value if tag.code == 270 and isinstance(tag.value, str) else ""
            if not (text.startswith("{") and '"shape"' in text):
                continue
            try:
                meta = json.loads(text)
            except ValueError:
                continue
            shape = meta.get("shape") if isinstance(meta, dict) else None
            if not (isinstance(shape, list) and shape
                    and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
                continue
            named = meta.get("axes")
            lead = shape[:-2]
            if shape[-2:] != [ny, nx] or len(lead) > 1:
                raise ValueError(f"{self._name}: the shaped description states shape {shape}"
                                 + (f" with axes {named!r}" if named else "") + f" and {has}: {NAME} reads "
                                 "[frames, y, x], the pages of a movie, or [y, x], a movie of one frame; "
                                 "tiff-shaped-movie-i1219 names the axes of any other stated shape")
            if lead and isinstance(named, str) and len(named) == 3 and named[0].upper() not in TIME:
                raise ValueError(f"{self._name}: the shaped description states shape {shape} with axes {named!r}: "
                                 f"its pages are {named[0]!r}, not the frames of a movie, which {NAME} presents "
                                 "them as")
            return lead[0] if lead else 1
        return None

    def _walk(self, tif: tifffile.TiffFile, frames: int | None) -> list[tuple[int, np.ndarray]]:
        """The strips of every page, each of which must be a page like page 0, and as many as stated."""
        pages = len(tif.pages)          # walks the IFD chain
        if frames is not None and pages != frames:
            raise ValueError(f"{self._name}: the shaped description states {frames} frame(s) and the file has "
                             f"{pages} page(s) in its {self._size} bytes: "
                             + ("it is cut short" if pages < frames else
                                "another series, or a description that is not the file's"))
        table = []
        for k in range(pages):
            page = tif.pages[k]
            what = self._what(page, k)
            if what != self._kind:
                raise ValueError(f"{self._name}: page {k} is {what[0]} x {what[1]} {what[2]}, page 0 "
                                 f"{self._kind[0]} x {self._kind[1]} {self._kind[2]}: the pages are not frames of "
                                 "one movie")
            table.append(self._strips(page, k))
        return table

    def _strips(self, page: tifffile.TiffPage, k: int) -> tuple[int, np.ndarray]:
        """(rows per strip, each strip's offset) of a page whose strips hold whole rows as they are: a row is then
        a byte range. Raises ValueError for any other."""
        ny, nx = self._kind[:2]
        rps = max(1, min(int(page.rowsperstrip or ny), ny))
        offsets = np.asarray(page.dataoffsets, np.int64)
        want = [(min(ny, top + rps) - top) * nx * self._stored.itemsize for top in range(0, ny, rps)]
        if len(offsets) != len(want) or [int(n) for n in page.databytecounts] != want:
            raise ValueError(f"{self._name}: page {k}'s strips are not whole rows stored raw: {len(offsets)} "
                             f"strip(s) of {list(page.databytecounts)[:4]}... bytes, where {ny} rows in strips of "
                             f"{rps} are {len(want)} of {want[0]}")
        last = int(offsets.max()) + want[int(offsets.argmax())]
        if int(offsets.min()) < 8 or last > self._size:
            raise ValueError(f"{self._name}: page {k}'s strips lie at bytes {int(offsets.min())} to {last} of a "
                             f"file of {self._size} bytes: it is cut short")
        return rps, offsets

    def _pages(self) -> list[tuple[int, np.ndarray]]:
        if self.access == "file" and self._local is None and not self._held:
            self._get([(0, self._size)])        # what the open left of it, in one request; `io` holds it from here
            self._held = True
        if self._table is None:
            self._table = self._with_file(self._walked)
        return self._table

    def _walked(self, fh) -> list[tuple[int, np.ndarray]]:
        with tifffile.TiffFile(fh) as tif:
            return self._walk(tif, self._frames)

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._name}: region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        frames, ny, nx = self.shape
        t, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        ts = range(frames)[t] if isinstance(t, slice) else [range(frames)[t]]      # IndexError as numpy's
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(ts) == 0 or len(rows) == 0:
            block = np.empty((len(ts), len(rows), nx), self.dtype)
        else:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            block = self._rows(list(ts), lo, hi)
            if rows.step != 1:
                block = block[:, np.arange(rows.start, rows.stop, rows.step) - lo]
        block = block[:, :, x]
        if not isinstance(y, slice):
            block = block[:, 0]
        return block if isinstance(t, slice) else block[0]

    def _rows(self, frames: list[int], lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of each frame, full width, as (frames, rows, columns): the rows' own bytes, asked for
        together, bytes that follow each other in the file as one span."""
        table = self._pages()           # every IFD, and the count of the pages, before the first pixel
        nx, row = self.shape[-1], self.shape[-1] * self._stored.itemsize
        spans: list[list[int]] = []
        for k in frames:
            rps, offsets = table[k]
            for i in range(lo // rps, (hi - 1) // rps + 1):
                top = i * rps
                a, b = max(lo, top), min(hi, top + rps)
                start, end = int(offsets[i]) + (a - top) * row, int(offsets[i]) + (b - top) * row
                if spans and spans[-1][1] == start:
                    spans[-1][1] = end
                else:
                    spans.append([start, end])
        data = b"".join(self._get([(start, end) for start, end in spans]))
        block = np.frombuffer(data, self._stored).reshape(len(frames), hi - lo, nx)
        if not self._binary:
            return block.astype(self.dtype)
        mask = block == 1
        if not (mask | (block == 0)).all():     # NaN is neither
            for k, frame in zip(frames, block):
                other = frame[(frame != 0) & (frame != 1)]
                if other.size:
                    values = np.unique(other)   # NaN sorts last
                    raise ValueError(
                        f"{self._name}: params.binary presents a mask of the values 0 and 1 as uint8, and frame "
                        f"{k} (rows {lo} to {hi - 1}) holds {other.size} pixel(s) of other values, {values.size} "
                        f"different: {', '.join(repr(v.item()) for v in values[:VALUES])}"
                        f"{', ...' if values.size > VALUES else ''}. Nothing is rounded or thresholded; without "
                        f"params.binary the array is the file's {self._kind[2]}")
        return mask.astype(np.uint8)


def _span(fh, start: int, end: int) -> bytes:
    fh.seek(start)
    data = b""
    while len(data) < end - start:
        more = fh.read(end - start - len(data))
        if not more:
            break
        data += more
    return data


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME} reads one file, one movie, and got the urls {list(src.urls)}: each movie is its "
                         f"own array, and a label is given its own file. It takes {TAKES}")
    binary = src.params.get("binary", False)
    if not isinstance(binary, bool):
        raise ValueError(f"{src.urls[0]}: params.binary is {binary!r}, not true or false")
    url, name = _locate(io, src.urls[0], src.params.get("path"))
    return _Movie(io, url, name, binary)
