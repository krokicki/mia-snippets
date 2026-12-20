"""Single-page grey TIFF files of one size in the folders of an OSF project (osf.io), one file per z plane, and
the class of the folder each file lies in, read from a text table, as a label on the same planes.

The url is the page of a project's storage, https://osf.io/<node>/files/<provider>. The page lists nothing (it is
the OSF web app, the same bytes for every project), so the project and its storage are read from the url and the
listing is asked of the OSF API at https://api.osf.io/v2/nodes/<node>/files/<provider>/, a JSON:API document with
one request per folder (and per 100 entries of it).

`params.glob` has one part per level of the folder tree, separated by `/`, and `*` does not cross `/`:
'*/*/[BF]SHG/*_[BF]SHG_p*.tif' names files four levels down. A folder is listed only when its name matches the
part of its level and the pattern goes deeper, so the folders the pattern cannot reach (here the 98 computed maps
of every [BF]SHG/Results/) cost no request, and one pattern over a whole project opens. The folders of one level
are listed four at a time. The planes are in the order of the paths with runs of digits read as numbers
(breast_HE_2 before breast_HE_10, p20 before p100), the same for the files and for their label.

Without `params.classes` the array is the files: zyx, the height, width and sample type of the first file, which
alone is looked into at open. A file is fetched whole when a plane of it is read, and one of another size or type
raises then.

With `params.classes` (class string -> id) the array is a uint8 label on the same planes: plane k holds the id of
the class of the folder two levels below the bound folder that file k lies in or under (<A>/<B>/... : the class
of <B>). The class is looked up in the text table <A>/<A>.txt, a file named as its folder and lying in it, whose
lines are '<B> - <class>'. No file but the first is asked for: the label is made of the listing and the tables.
"""
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PAGE = 100          # entries asked for per page of a listing: the API's largest (it sends 10 unasked)
PAGES = 3000        # listing pages one open reads at most
PARALLEL = 4        # folders listed at once: the requests a job may have in flight
NAMED = 6           # names an error gives per kind
TABLE_MAX = 1 << 22  # bytes of a class table at most: it is a short text
TAKES = ("this snippet takes the page of an OSF project's storage, https://osf.io/<node>/files/<provider> "
         "(<provider> is osfstorage for the files kept on OSF itself), or the OSF API's listing of that storage "
         "or of a folder in it, https://api.osf.io/v2/nodes/<node>/files/<provider>/ or "
         ".../<provider>/<folder id>/")
WEB_PAGE = re.compile(r"https?://osf\.io/([a-z0-9]+)/files/([a-z0-9]+)/?")     # a project's storage as a browser sees it
API = "https://api.osf.io/v2/nodes"
LINE = re.compile(r"(.+?)\s+-\s+(.+)")      # '<folder> - <class>': the first hyphen that stands between spaces
DIGITS = re.compile(r"([0-9]+)")


class _File(NamedTuple):
    path: str       # below the bound folder, e.g. 'breast tissue H&E-stained/breast_HE_1/BSHG/breast_HE_1_BSHG_p0.tif'
    url: str        # where its bytes are
    size: int | None    # its length, as the listing states it


class _Folder(NamedTuple):
    folders: list[str]      # the names of its subfolders
    files: list[_File]


def _natural(path: str) -> tuple:
    """A sort key: the path's names in turn, runs of digits as numbers (p20 before p100). The split alternates
    text and digits, so equal positions of two keys hold the same kind."""
    return tuple(tuple(int(run) if k % 2 else run for k, run in enumerate(DIGITS.split(name)))
                 for name in path.split("/"))


def _at(doc: object, *keys: str) -> object:
    """doc[k0][k1]..., or None where a level is missing or is no mapping: the listing is a server's answer."""
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _sized(url: str) -> str:
    """A listing url asking for PAGE entries a page."""
    return f"{url}{'&' if '?' in url else '?'}page[size]={PAGE}"


def _listing(io: IO, url: str) -> str:
    """The address of the listing that the bound `url` stands for: the url itself, or for the page of a project's
    storage in the OSF web app (https://osf.io/<node>/files/<provider>) the API's listing of that storage."""
    page = WEB_PAGE.fullmatch(url)
    if page is None:
        return _sized(url) if "page[size]" not in url and "page%5Bsize%5D" not in url else url
    # The page is fetched although it lists nothing (the web app's shell, the same for every project): the
    # harness records the validators of a bound url as the array's source, and keeps the page in the dataset
    # cache with the listing, where a job without the hosts finds both. It costs osf.io one small file an open.
    io.fetch(url)
    return _sized(f"{API}/{page[1]}/files/{page[2]}/")


def _entries(io: IO, url: str) -> tuple[list[dict], int]:
    """The entries of the folder listing at `url`, all its pages, and the number of pages. The API answers no
    range request, so each page is taken whole."""
    entries: list[dict] = []
    seen: set[str] = set()
    while url is not None:
        if url in seen:
            raise ValueError(f"{url}: the listing's links.next leads back to a page already read")
        if len(seen) == PAGES:
            raise ValueError(f"{url}: one folder's listing takes more than {PAGES} pages")
        seen.add(url)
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
    return entries, len(seen)


def _walk(io: IO, url: str, parts: list[str]) -> dict[str, _Folder]:
    """The folders the pattern reaches, by path ('' the bound folder, else ending in '/'), each with what its
    listing holds. Level by level: a folder of level d is listed when its name matches parts[d] and the pattern
    names a deeper level, so nothing below the level of the pattern's files is asked for. The folders of a level
    are listed PARALLEL at a time: a project of a few hundred folders is as many requests, twice (io asks for a
    page's length before the page)."""
    seen: dict[str, _Folder] = {}
    level, pages = [(url, "")], 0
    for depth in range(max(len(parts), 1)):
        pool = ThreadPoolExecutor(PARALLEL)
        try:
            listed = list(pool.map(lambda at: _entries(io, at[0]), level))
        finally:
            pool.shutdown(wait=True, cancel_futures=True)       # after a failure, the folders not yet asked are not
        pages += sum(n for _, n in listed)
        if pages > PAGES:
            raise ValueError(f"the listing takes more than {PAGES} pages ({pages} down to level {depth + 1} of "
                             f"params.glob {'/'.join(parts)!r}); begin the pattern with the names of the folders "
                             "it is to read, so that fewer are listed")
        deeper: list[tuple[str, str]] = []
        for (page, folder), (entries, _) in zip(level, listed):
            here = _Folder([], [])
            for e in entries:
                name, kind = _at(e, "attributes", "name"), _at(e, "attributes", "kind")
                if not isinstance(name, str) or not name or "/" in name:
                    raise ValueError(f"{page}: an entry of the listing has no usable attributes.name ({name!r})")
                if kind == "folder":
                    here.folders.append(name)
                    href = _at(e, "relationships", "files", "links", "related", "href")
                    if not isinstance(href, str):
                        raise ValueError(f"{page}: the folder {folder}{name}/ has no relationships.files link to "
                                         "its listing")
                    if depth + 1 < len(parts) and fnmatchcase(name, parts[depth]):
                        deeper.append((_sized(href), f"{folder}{name}/"))
                else:
                    # the file's storage url (WaterButler): what links.download, https://osf.io/download/<id>/,
                    # redirects to. Read there, a file costs osf.io no request
                    target = _at(e, "links", "upload") or _at(e, "links", "download")
                    if not isinstance(target, str) or not target.startswith(("https://", "http://")):
                        raise ValueError(f"{page}: the file {folder}{name} has no links.upload or links.download "
                                         "url")
                    size = _at(e, "attributes", "size")
                    here.files.append(_File(f"{folder}{name}", target, size if isinstance(size, int) else None))
            seen[folder] = here
        level = deeper
        if not level:
            break
    return seen


def _names(names: list[str], what: str) -> str:
    """'241 folders (breast_1, breast_2, ...)': how many, and the first different names."""
    if not names:
        return f"no {what}"
    first = sorted(set(names), key=_natural)
    return (f"{len(names)} {what}{'s' if len(names) > 1 else ''} ({', '.join(first[:NAMED])}"
            f"{', ...' if len(first) > NAMED else ''})")


def _offer(seen: dict[str, _Folder], parts: list[str]) -> str:
    """What the listing offers a glob, for an error: level by level, the folders and files that the listed
    folders hold and how many of them the pattern's part for that level matches."""
    levels = []
    for depth in range(max(len(parts), 1)):
        listed = [f for path, f in seen.items() if path.count("/") == depth]
        if not listed:
            break
        folders = [n for f in listed for n in f.folders]
        files = [f.path.rpartition("/")[2] for at in listed for f in at.files]
        text = (f"level {depth + 1} ("
                + ("the bound folder" if depth == 0 else f"the {len(listed)} folders listed of level {depth}")
                + f") holds {_names(folders, 'folder')} and {_names(files, 'file')}")
        if parts:
            last = depth == len(parts) - 1
            hit = sum(fnmatchcase(n, parts[depth]) for n in (files if last else folders))
            text += f"; the part {parts[depth]!r} matches {hit} of the {'files' if last else 'folders'}"
        levels.append(text)
    return "; ".join(levels)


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


def _header(io: IO, f: _File) -> tuple[int, int, np.dtype]:
    """(height, width, sample type in this machine's byte order) of a file, from its TIFF header."""
    with _open(io, f) as tif:
        page = tif.pages[0]
        return page.shape[0], page.shape[1], np.dtype(page.dtype).newbyteorder("=")


def _table(io: IO, f: _File) -> dict[str, str]:
    """The lines '<folder> - <class>' of a class table as folder -> class. Blank lines part the groups and are
    skipped; spaces, tabs and the CR of a CRLF line end are stripped from both ends of a line and around the
    hyphen."""
    if f.size is not None and f.size > TABLE_MAX:
        raise ValueError(f"{f.path} is {f.size} bytes long: not a class table of lines '<folder> - <class>'")
    data = io.fetch(f.url).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    table: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), 1):
        line = line.strip()
        if not line:
            continue
        m = LINE.fullmatch(line)
        if m is None:
            raise ValueError(f"{f.path}, line {number}: {line[:80]!r} is not '<folder> - <class>' (a folder name, "
                             "a hyphen between spaces, the class)")
        name, cls = m[1].strip(), m[2].strip()
        if table.setdefault(name, cls) != cls:
            raise ValueError(f"{f.path}, line {number}: {name} is given the class {cls!r}, and {table[name]!r} "
                             "on a line before it")
    return table


def _classes(io: IO, seen: dict[str, _Folder], chosen: list[_File]) -> list[str]:
    """The class string of each chosen file <A>/<B>/...: that of <B> in the table <A>/<A>.txt."""
    shallow = [f.path for f in chosen if f.path.count("/") < 2]
    if shallow:
        raise ValueError(f"params.classes gives a file <A>/<B>/... the class of its folder <B>, looked up in the "
                         f"table <A>/<A>.txt; {len(shallow)} of the {len(chosen)} files params.glob matches lie "
                         f"less than two folders below the bound folder, e.g. {shallow[0]}")
    tables: dict[str, dict[str, str]] = {}
    for top in sorted({f.path.split("/", 1)[0] for f in chosen}, key=_natural):
        wanted = f"{top}/{top}.txt"
        found = [f for f in seen[f"{top}/"].files if f.path == wanted]
        if not found:
            raise ValueError(f"no class table {wanted}: the class of a file below {top}/ is looked up in a text "
                             f"file named as that folder and lying in it; {top}/ holds "
                             f"{_names([f.path.rpartition('/')[2] for f in seen[f'{top}/'].files], 'file')}")
        tables[top] = _table(io, found[0])
    out, lost = [], []
    for f in chosen:
        top, roi = f.path.split("/")[:2]
        cls = tables[top].get(roi)
        if cls is None:
            lost.append(f"{top}/{roi}/")
        out.append(cls)
    if lost:
        folders = sorted(set(lost), key=_natural)
        top = folders[0].split("/")[0]
        raise ValueError(f"{len(folders)} folders with files that params.glob matches have no line in the class "
                         f"table of their folder (<A>/<A>.txt, lines '<folder> - <class>', the name as the "
                         f"folder's, letter for letter): {', '.join(folders[:NAMED])}"
                         f"{', ...' if len(folders) > NAMED else ''}; {top}/{top}.txt names "
                         f"{_names(list(tables[top]), 'folder')}. Leave these folders out with a narrower "
                         "params.glob")
    return out


def _ids(classes: object, found: list[str], chosen: list[_File]) -> np.ndarray:
    """The class id of each plane, by the binding's mapping. An error lists the class strings of the matched
    files, each with the number of its folders and files."""
    folders: dict[str, set[str]] = {}
    for cls, f in zip(found, chosen):
        folders.setdefault(cls, set()).add("/".join(f.path.split("/")[:2]))
    files = Counter(found)
    offer = ("the tables give the files that params.glob matches these classes: "
             + ", ".join(f"{cls!r} ({len(folders[cls])} folders, {files[cls]} files)" for cls in folders))
    if not isinstance(classes, dict) or not classes:
        raise ValueError("params.classes must be a mapping of class strings, as the class tables spell them, to "
                         f"ids from 1 to 255, e.g. {{{next(iter(folders))!r}: 1}}, got {classes!r}; {offer}")
    ids = {str(k): v for k, v in classes.items()}
    bad = {k: v for k, v in ids.items() if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 255}
    if bad:
        raise ValueError(f"params.classes: an id is a whole number from 1 to 255 (the label is uint8, and 0 is "
                         f"'no class'), got {bad}; {offer}")
    unnamed = [cls for cls in folders if cls not in ids]
    if unnamed:
        raise ValueError(f"params.classes names no id for {', '.join(repr(c) for c in unnamed)} (it names "
                         f"{', '.join(repr(k) for k in ids)}); {offer}")
    return np.array([ids[cls] for cls in found], np.uint8)


class _Planes:
    """One file per z plane. The file of a plane is fetched and decoded when the plane is read; the last plane is
    kept, so the boxes of one image cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the files state none: 1 pixel per cm is what ImageJ writes for no calibration

    def __init__(self, io: IO, files: list[_File], size: tuple[int, int], dtype: np.dtype):
        self._io, self._files = io, files
        self.shape = (len(files), *size)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            with _open(self._io, f) as tif:
                page = tif.pages[0]
                dtype = np.dtype(page.dtype).newbyteorder("=")
                if tuple(page.shape) != self.shape[1:] or dtype != self.dtype:
                    raise ValueError(f"{f.path} is {page.shape[0]}x{page.shape[1]} (height x width) {dtype}, not "
                                     f"the {self.shape[1]}x{self.shape[2]} {self.dtype} of the array's first "
                                     f"file, {self._files[0].path}; this snippet presents files of one size and "
                                     "sample type and changes none. Leave the file out with a narrower "
                                     "params.glob")
                plane = page.asarray()
            self._last = (k, np.ascontiguousarray(plane, self.dtype))
        return self._last[1]


class _Classes:
    """The class id of each file's folder as a plane of that id. A read asks for no file: the ids come from the
    listing and the class tables, which open has read."""
    axes = "zyx"
    access = "chunk"            # a box costs nothing, whatever it covers
    voxel_size_nm = None
    dtype = np.dtype(np.uint8)

    def __init__(self, ids: np.ndarray, size: tuple[int, int]):
        self._ids = ids
        self.shape = (len(ids), *size)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        box = np.empty(self.shape[1:], bool)[idx].shape         # the shape of the box within a plane
        ids = self._ids[region.get("z", slice(None))]           # one id, or those of a range of planes
        out = np.empty(ids.shape + box, np.uint8)
        out[...] = ids.reshape(ids.shape + (1,) * len(box))
        return out


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, count = p.get("glob"), p.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob or glob.startswith("/") or glob.endswith("/")
                             or "//" in glob):
        raise ValueError("params.glob must be a pattern over the file paths below the bound folder, one part per "
                         f"level, such as '*/*/[BF]SHG/*_[BF]SHG_p*.tif', got {glob!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}: one url, with no '::' (the pattern for the files below it goes in "
                         f"params.glob), got {list(src.urls)}")

    parts = glob.split("/") if glob else []
    seen = _walk(io, _listing(io, src.urls[0]), parts)
    how = ("one fnmatch part per level of the folder tree, separated by '/'; `*` does not cross '/', and a "
           "folder is listed only when its name matches the part of its level")
    if glob is None:
        raise ValueError("params.glob is required: the pattern of the array's files, over their paths below the "
                         f"bound folder, such as '*/*/[BF]SHG/*_[BF]SHG_p*.tif' ({how}). Only the bound folder "
                         f"was listed: {_offer(seen, parts)}. Bind with a pattern of more parts ('*/*', "
                         "'*/*/*') to have this error list the next levels")
    last = len(parts) - 1
    chosen = sorted((f for path, at in seen.items() if path.count("/") == last
                     for f in at.files if fnmatchcase(f.path.rpartition("/")[2], parts[last])),
                    key=lambda f: _natural(f.path))
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r} ({how}): {_offer(seen, parts)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(chosen)} files: "
                         f"{_offer(seen, parts)}")
    if "classes" not in p:
        h, w, dtype = _header(io, chosen[0])
        return _Planes(io, chosen, (h, w), dtype)
    ids = _ids(p["classes"], _classes(io, seen, chosen), chosen)
    h, w, _ = _header(io, chosen[0])        # the label's planes are those of its files: the first states the size
    return _Classes(ids, (h, w))
