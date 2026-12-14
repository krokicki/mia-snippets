"""Single-page grey TIFF files of a figshare article, found through the article's JSON: `zyx`, one file per z plane.

figshare serves each file of an article at a url that holds the file's id and not its name
(`https://ndownloader.figshare.com/files/21508974`), and has no directory to list. The names are in the article's
JSON from the figshare API (`https://api.figshare.com/v2/articles/<id>`), whose `files` list gives each file's
`name`, `id` and `download_url`. Each url of the binding is such a document: an article, or a page of its files
listing (`.../articles/<id>/files?page=1&page_size=1000`, a JSON list of the same entries).

`params.pattern` chooses files by name (fnmatch), `params.exclude` leaves names out, `params.count` pins how many
are chosen. The chosen files, ordered by name with the numbers in it compared as numbers (`2-...` before `10-...`),
are the z planes. A plane is one file, read whole with `io.fetch` and checked against the listing's md5. Every file
must have the first file's height, width, dtype and photometric, or its read raises naming it. `params.y_first` and
`params.y_last` present only a run of each page's rows, for micrographs whose page also holds an instrument's
caption strip. `open_array` stages the listing and one file, and reads that file's header only.
"""
import hashlib
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

DIGITS = re.compile(r"([0-9]+)")
EXTENSION = re.compile(r".+\.tiff?", re.IGNORECASE | re.DOTALL)
# a figshare download url: https, a host, plain path segments, and `files/<the file's id>` at its end
DOWNLOAD = re.compile(r"https://[A-Za-z0-9.-]+(?:/(?!\.\.?/)[A-Za-z0-9._~-]+)*/files/([0-9]+)")
MD5 = re.compile(r"[0-9a-f]{32}")
LISTING_MAX = 64 << 20      # a listing longer than this is not read: 754 files are 226 KB
SHOWN = 5                   # names an error spells out before it counts the rest

Entry = dict[str, object]                       # one file of a listing: name, id, download_url, ...
Layout = tuple[tuple[int, ...], str, str]       # what every file of an array shares: shape, dtype, photometric


def _said(name: object) -> str:
    """A name out of a listing, for an error: quoted, and cut."""
    text = repr(name)
    return text if len(text) <= 80 else text[:77] + "..."


def _some(names: list[str]) -> str:
    """The first few of `names`, and how many more there are."""
    more = len(names) - SHOWN
    return ", ".join(_said(n) for n in names[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _order(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key of a file name: its digit runs compare as numbers, the text between them as text."""
    key = []
    for part in DIGITS.split(name):
        if part and part[0] in "0123456789":
            number = part.lstrip("0")
            key.append((0, len(number), number))
        elif part:
            key.append((1, 0, part))
    return key, name


def _offer(names: list[str]) -> str:
    """What a listing holds, for the errors a binding's author chooses from: the file count by extension, and the
    first names in the order planes take."""
    kinds: dict[str, int] = {}
    for name in names:
        dot = name.rfind(".")
        kind = "*" + name[dot:].lower() if dot > 0 else "no extension"
        kinds[kind] = kinds.get(kind, 0) + 1
    ranked = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))      # the most frequent first
    by_kind = ", ".join(f"{n} {_said(kind)[1:-1]}" for kind, n in ranked)
    return f"{len(names)} file{'s'[:len(names) != 1]} ({by_kind}), e.g. {_some(sorted(names, key=_order))}"


def _listing(io: IO, url: str) -> list[Entry]:
    """The file entries of one figshare JSON document: an article's `files`, or a page of its files listing."""
    path = io.fetch(url)
    if path.stat().st_size > LISTING_MAX:
        raise ValueError(f"{url}: {path.stat().st_size} bytes is too long for a figshare file listing")
    try:
        doc = json.loads(path.read_bytes())
    except ValueError as e:     # also a body that is not UTF-8
        raise ValueError(f"{url}: not JSON ({e}); this snippet takes the JSON of a figshare article "
                         "(https://api.figshare.com/v2/articles/<id>) or of its files listing") from None
    if isinstance(doc, dict):
        files = doc.get("files")
        if not isinstance(files, list):
            raise ValueError(f"{url}: a JSON object without a `files` list (its keys: "
                             f"{_some(sorted(map(str, doc)))}); this snippet takes the JSON of a figshare article "
                             "(https://api.figshare.com/v2/articles/<id>) or of its files listing")
    elif isinstance(doc, list):
        files = doc
    else:
        raise ValueError(f"{url}: JSON {type(doc).__name__}; this snippet takes a figshare article (an object with "
                         "a `files` list) or a page of its files listing (a list)")
    for k, entry in enumerate(files):
        if not (isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"]
                and isinstance(entry.get("id"), int) and not isinstance(entry["id"], bool)):
            raise ValueError(f"{url}: entry {k} of the files is {_said(entry)}, not a figshare file with a `name` "
                             "and an `id`")
    if isinstance(doc, dict):
        stated = doc.get("size")
        listed = sum(e["size"] for e in files if isinstance(e.get("size"), int) and not isinstance(e["size"], bool))
        if isinstance(stated, int) and not isinstance(stated, bool) and listed < stated:
            raise ValueError(f"{url}: the article states {stated} bytes of files and its `files` list holds "
                             f"{len(files)} files of {listed} bytes together, so the list is cut short. Bind the "
                             "pages of the article's files listing instead, one url each: "
                             ".../articles/<id>/files?page=1&page_size=1000, ...page=2..., and pin them with "
                             "params.count")
    return files


def _gather(io: IO, urls: list[str]) -> list[Entry]:
    """The files of every listing. A file that several listings hold (the same id) is one file."""
    by_id: dict[int, tuple[Entry, str]] = {}
    for url in urls:
        for entry in _listing(io, url):
            known, first = by_id.setdefault(entry["id"], (entry, url))
            if (known["name"], known.get("download_url")) != (entry["name"], entry.get("download_url")):
                raise ValueError(f"{url}: file id {entry['id']} is {_said(entry['name'])} at "
                                 f"{_said(entry.get('download_url'))} here and {_said(known['name'])} at "
                                 f"{_said(known.get('download_url'))} in {first}")
    return [entry for entry, _ in by_id.values()]


def _download_url(entry: Entry) -> str:
    """The url of a listed file. It comes out of the listing, so it must be what figshare writes: an https url
    that ends in `files/<the entry's id>`, with nothing that `io` or a server would read as more than a path."""
    url = entry.get("download_url")
    if entry.get("is_link_only") is True:
        raise ValueError(f"{_said(entry['name'])} (id {entry['id']}) is a link to another site "
                         f"(`is_link_only`, {_said(url)}), not a file figshare holds; leave it out with "
                         "params.exclude")
    match = DOWNLOAD.fullmatch(url) if isinstance(url, str) else None
    if match is None or match[1] != str(entry["id"]):
        raise ValueError(f"{_said(entry['name'])} (id {entry['id']}): its `download_url` is {_said(url)}, not "
                         f"https://<host>/.../files/{entry['id']} as figshare writes it; this snippet reads no "
                         "other url out of a listing")
    return url


def _tiff(path: Path, what: str) -> tifffile.TiffFile:
    """The staged file, opened; a file that is no TIFF raises with its name."""
    try:
        return tifffile.TiffFile(path)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{what}: {e}; this snippet reads TIFF files, so leave it out with params.exclude") from None


def _page(tif: tifffile.TiffFile, what: str) -> tuple[tifffile.TiffPage, Layout]:
    """The file's one page and what must be the same in every file of the array."""
    page = tif.pages.first
    if len(tif.pages) != 1 or len(tif.series) != 1 or page.axes != "YX":
        raise ValueError(f"{what}: tifffile axes {tif.series[0].axes!r} {tuple(tif.series[0].shape)} in "
                         f"{len(tif.series)} series and {len(tif.pages)} pages; this snippet reads single-page grey "
                         "files (axes YX, one sample per pixel)")
    return page, (tuple(int(n) for n in page.shape), str(page.dtype), page.photometric.name)


def _rows(page: tifffile.TiffPage, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of the page, (hi - lo, X). Of a page in strips only the strips of those rows are read and
    decoded; a tiled page is decoded whole."""
    width = int(page.shape[1])
    if lo >= hi:
        return np.empty((0, width), page.dtype)
    if page.is_tiled:
        return np.asarray(page.asarray())[lo:hi]
    fh = page.parent.filehandle
    rps = min(int(page.rowsperstrip), int(page.shape[0]))
    strips = []
    for i in range(lo // rps, (hi - 1) // rps + 1):
        fh.seek(page.dataoffsets[i])
        segment = page.decode(fh.read(page.databytecounts[i]), i, jpegtables=page.jpegtables)[0]
        strips.append(np.asarray(segment).reshape(-1, width))
    first = lo // rps * rps
    return np.concatenate(strips)[lo - first:hi - first]


def _span(sel: int | slice, n: int) -> tuple[int, int]:
    """The rows lo..hi-1 that a y index of an axis of length n needs; an int out of range is an IndexError."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1
    picked = range(n)[sel]
    return (min(picked), max(picked) + 1) if len(picked) else (0, 0)


class _Planes:
    axes = "zyx"
    access = "plane"            # one file per plane, staged whole: any region of it costs the file
    voxel_size_nm = None        # a listing has none, and the files' resolution tags are not read as a calibration

    def __init__(self, io: IO, files: list[Entry], y_first: int | None, y_last: int | None):
        """`files[z]` is the listing's entry of plane z; rows y_first..y_last of each page are the plane."""
        self._io, self._files = io, files
        self._urls = [_download_url(entry) for entry in files]
        self._checked: set[int] = set()         # planes whose staged file was compared with the listing's md5
        with _tiff(self._fetch(0), self._what(0)) as tif:   # header only: no pixel is decoded at open
            _, self._layout = _page(tif, self._what(0))
        (height, nx), dtype, _ = self._layout
        self._top = 0 if y_first is None else y_first
        bottom = height - 1 if y_last is None else y_last
        if not 0 <= self._top <= bottom < height:
            raise ValueError(f"params.y_first {y_first!r} and params.y_last {y_last!r} must be rows of the page, "
                             f"0 <= y_first <= y_last <= {height - 1}: the files' pages have {height} rows of {nx} "
                             f"pixels ({self._what(0)})")
        self.shape: tuple[int, ...] = (len(files), bottom - self._top + 1, nx)
        self.dtype = np.dtype(dtype)
        self._last: tuple[int, int, int, np.ndarray] | None = None      # the last rows decoded: z, lo, hi, rows

    def _what(self, z: int) -> str:
        return f"{self._urls[z]} ({_said(self._files[z]['name'])}, plane {z})"

    def _fetch(self, z: int) -> Path:
        """The staged file of plane z. Its bytes are the ones the listing names: the md5 the listing gives is
        checked once per plane, or the size where it gives no md5."""
        path = self._io.fetch(self._urls[z])
        if z in self._checked:
            return path
        entry = self._files[z]
        md5, size = entry.get("computed_md5"), entry.get("size")
        if isinstance(md5, str) and MD5.fullmatch(md5.lower()):
            digest = hashlib.md5(usedforsecurity=False)
            with open(path, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(block)
            if digest.hexdigest() != md5.lower():
                raise ValueError(f"{self._what(z)}: the file has md5 {digest.hexdigest()} ({path.stat().st_size} "
                                 f"bytes), the listing says {md5.lower()} ({size} bytes): it is not the file the "
                                 "listing names")
        elif isinstance(size, int) and not isinstance(size, bool) and path.stat().st_size != size:
            raise ValueError(f"{self._what(z)}: the file has {path.stat().st_size} bytes, the listing says {size}: "
                             "it is not the file the listing names")
        self._checked.add(z)
        return path

    def _plane_rows(self, z: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of plane z, (hi - lo, X): rows lo + y_first.. of its file's page."""
        lo, hi = lo + self._top, hi + self._top
        if self._last is not None and self._last[0] == z and self._last[1] <= lo and hi <= self._last[2]:
            return self._last[3][lo - self._last[1]:hi - self._last[1]]
        with _tiff(self._fetch(z), self._what(z)) as tif:
            page, layout = _page(tif, self._what(z))
            if layout != self._layout:
                raise ValueError(f"{self._what(z)}: {layout[1]} {layout[0]}, photometric {layout[2]}, differs from "
                                 f"the first file's {self._layout[1]} {self._layout[0]}, photometric "
                                 f"{self._layout[2]} ({self._what(0)}); all files of one array must have one "
                                 "height, width, dtype and photometric. Bind files of another layout as an array of "
                                 "their own with params.pattern and params.exclude")
            rows = _rows(page, lo, hi)
        self._last = (z, lo, hi, rows)
        return rows

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        nz, ny, nx = self.shape
        picked = range(nz)[sel["z"]]            # IndexError when an int is out of range, like numpy
        zs = [picked] if isinstance(picked, int) else list(picked)
        lo, hi = _span(sel["y"], ny)
        ys: int | np.ndarray = np.arange(ny)[sel["y"]] - lo if isinstance(sel["y"], slice) else 0
        probe = np.empty((hi - lo, nx), bool)[ys][..., sel["x"]]        # the shape one plane gives; x checked
        out = np.empty((len(zs),) + probe.shape, self.dtype)
        for j, z in enumerate(zs):
            out[j] = self._plane_rows(z, lo, hi)[ys][..., sel["x"]]
        return out[0] if isinstance(picked, int) else out               # an int drops its axis


def _names(value: object, what: str, example: str) -> list[str]:
    """A param that is one string or a list of them, as a list."""
    values = [value] if isinstance(value, str) else value
    if not (isinstance(values, list) and values and all(isinstance(v, str) and v for v in values)):
        raise ValueError(f"params.{what} must be a string or a list of strings, e.g. {example}, got {value!r}")
    return list(values)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    urls = list(src.urls)
    if not urls or any("::" in u or u.endswith("/") or "/" not in u for u in urls):
        raise ValueError("this snippet takes plain urls, each the JSON of a figshare article "
                         "(https://api.figshare.com/v2/articles/<id>) or of a page of its files listing; "
                         f"got {urls}")
    pattern = _names(p["pattern"], "pattern", "'*-ordered.tif'") if p.get("pattern") is not None else None
    exclude = _names(p["exclude"], "exclude", "'*_thumb.tif'") if p.get("exclude") is not None else []
    count, y_first, y_last = p.get("count"), p.get("y_first"), p.get("y_last")
    for what, value, least in (("count", count, 1), ("y_first", y_first, 0), ("y_last", y_last, 0)):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < least):
            raise ValueError(f"params.{what} must be a whole number, at least {least}, got {value!r}")

    entries = _gather(io, urls)
    where = urls[0] if len(urls) == 1 else f"the {len(urls)} listings ({urls[0]}, ...)"
    if not entries:
        raise ValueError(f"{where}: no file is listed")
    offer = _offer([e["name"] for e in entries])
    if pattern is None:
        raise ValueError(f"params.pattern is needed: an fnmatch pattern on the file names (or a list of them), "
                         f"e.g. '*.tif', which chooses the files that are this array's planes. {where} lists {offer}")
    by_name: dict[str, Entry] = {}
    for entry in entries:
        name = entry["name"]
        if any(fnmatchcase(name, q) for q in pattern) and not any(fnmatchcase(name, q) for q in exclude):
            known = by_name.setdefault(name, entry)
            if known is not entry:
                raise ValueError(f"{where}: two of the chosen files are named {_said(name)} (ids {known['id']} and "
                                 f"{entry['id']}); planes are ordered by name, so an array takes one of them. "
                                 "Bind each listing as an array of its own")
    chosen = sorted(by_name, key=_order)
    said = f"params.pattern {pattern}" + (f" and params.exclude {exclude}" if exclude else "")
    if not chosen:
        raise ValueError(f"no file is chosen by {said} (fnmatch on the whole name, case matters). "
                         f"{where} lists {offer}")
    other = [n for n in chosen if not EXTENSION.fullmatch(n)]
    if other:
        raise ValueError(f"{said} chooses {len(other)} files that are no .tif or .tiff: {_some(other)}. This "
                         "snippet reads TIFF files: narrow params.pattern, or leave them out with params.exclude. "
                         f"{where} lists {offer}")
    if count is not None and len(chosen) != count:
        raise ValueError(f"{len(chosen)} files are chosen by {said} ({_some(chosen)}), not params.count {count}: "
                         f"the listing changed, or the binding is wrong. {where} lists {offer}")
    return _Planes(io, [by_name[n] for n in chosen], y_first, y_last)
