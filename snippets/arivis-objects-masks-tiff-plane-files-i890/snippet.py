"""The drawn segments of an arivis Vision4D objects file (`<name>.objects`, an SQLite database) as a class label
on the grid of the single-page TIFF files, one per plane, that the arivis document was imported from.

Vision4D keeps what an annotator drew beside its image file (`<name>.sis`) in `<name>.objects`. A manual outline
is stored filled: one segment per drawn plane, its pixels as runs along x for each row, and the segments of one
structure collected in a group the annotator named (`Latright`, `3rd`, `Brain`). The file states no image size, so
the grid comes from the picture array the label is paired with: `images` and `key` are that array's urls and key,
and the label is `zyx` with one plane per plane key, in the same order. A segment's plane number counts those
planes from 0 and its x and y are their pixel columns and rows.

`objects` names what is drawn, in the order of the ids: the pixels of each name's segments hold its 1-based
position, 0 elsewhere (uint8). `open_array` stages the objects file (it is small), decodes the segments of the
named objects and reads one plane file's TIFF tags for the height and width; `read` paints the runs under the
region it is asked for and reads no bytes.
"""
import re
import sqlite3
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SQLITE_MAGIC = b"SQLite format 3\0"
GLOB_CHARS = "*?["
SHOWN = 8                   # file names or keys quoted in an error
OFFERED = 40                # objects of the file listed in an error
CUT = 80                    # characters of a name of the file quoted in an error
RUNS = 7                    # Geometries.Type_Id of the one geometry read: the runs of one plane
KINDS = {20: "region", 30: "segment", 60: "group"}      # Objects.Type_Id, as Vision4D's feature tables name them
TABLES = {"Objects": ("Id", "Name", "Bounds_Z1", "Bounds_Z2", "Bounds_T1", "Bounds_T2", "Type_Id", "IsDeleted"),
          "Geometries": ("Id", "Bounds_X1", "Bounds_X2", "Bounds_Y1", "Bounds_Y2", "Bounds_Z1", "Bounds_Z2", "Data",
                         "Object_Id", "Type_Id"),
          "Parent2Children": ("Parent_Id", "Child_Id")}
Region = dict[str, int | slice]


class _Object(NamedTuple):
    name: str | None
    kind: int               # Objects.Type_Id
    z: tuple[int, int]      # Bounds_Z1, Bounds_Z2
    t: tuple[int, int]      # Bounds_T1, Bounds_T2


class _Geometry(NamedTuple):
    id: int
    kind: int               # Geometries.Type_Id
    box: tuple[int, int, int, int, int, int]    # Bounds X1, X2, Y1, Y2, Z1, Z2, all inclusive
    data: bytes | None


class _Runs(NamedTuple):
    """The pixels of one segment on one plane: run i is row y[i], columns first[i]..last[i] inclusive."""
    box: tuple[int, int, int, int]              # X1, X2, Y1, Y2 inclusive
    y: np.ndarray
    first: np.ndarray
    last: np.ndarray


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a key is searched in: a zip member's name, folders included, or a plain file's whole url."""
    return _split(url)[1] or url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (z=2 before z=10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _some(items: list[str], shown: int = SHOWN) -> str:
    """The first of a list, for an error."""
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _quote(name: str | None) -> str:
    """A name of the file, quoted and cut, for an error."""
    if name is None:
        return "(no name)"
    return repr(name if len(name) <= CUT else name[:CUT] + "...")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/") and not _sidecar(n):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder!r} ({n} files)" for folder, n in sorted(count.items(), key=lambda kv: _natural(kv[0]))]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _named(urls: list[str]) -> str:
    """What the chosen files are called, for an error: their names without folders, each run of digits written
    N, with how many files have that form and one of them."""
    forms: dict[str, list[str]] = {}
    for u in urls:
        forms.setdefault(re.sub(r"\d+", "N", _name(u).rsplit("/", 1)[-1]), []).append(_name(u))
    shown = [f"{form!r} ({len(v)} files, e.g. {min(v, key=_natural)!r})"
             for form, v in sorted(forms.items(), key=lambda kv: -len(kv[1]))]
    return "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more forms" if len(shown) > SHOWN else "")


def _expand(urls: object, io: IO) -> list[str]:
    """The files params.images stands for (`io.expand`), once each, without the macOS sidecars a glob also
    matches. A zip glob that matches nothing says what the zip holds."""
    how = ("the urls of the picture array this label is paired with, exactly as its binding lists them under urls "
           "(<zip url>::<member or glob>, or plain file urls): one single-page TIFF per plane (and channel)")
    if urls is None:
        raise ValueError(f"params.images is not set. It is {how}. The url of this label is the .objects file, "
                         "which states no image size: the planes of the label are those files")
    if not (isinstance(urls, list) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"params.images must be a list of urls, got {urls!r}. It is {how}")
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob or container.endswith("/"):
                raise
            raise ValueError(f"params.images: {e}; the zip has {_folders(io.list(container))}") from e
        kept = [u for u in found if not (glob and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"params.images: {url} matches only macOS sidecar files (__MACOSX/, ._name), which "
                             f"are not images; the zip has {_folders(io.list(container))}")
        out.update(dict.fromkeys(kept))
    return list(out)


def _planes(files: list[str], value: object) -> list[str]:
    """One file of each plane, the planes in the order of their keys (digits compared as numbers): the z axis of
    the picture array whose key this is."""
    how = ("a regular expression (Python re) searched in each file's name, with the group (?P<z>...) around the "
           "part that names the plane, e.g. zproj_max_c(?P<c>\\d+)_z(?P<z>\\d+)\\.tif$: the key of the picture "
           "array, copied (its (?P<c>...) group may stay; the files of one plane then stand for one plane)")
    offer = f"The {len(files)} files params.images names are called (digits written N): {_named(files)}"
    if value is None:
        raise ValueError(f"params.key is not set. It is {how}. {offer}")
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.key must be {how}; got {value!r}. {offer}")
    try:
        key = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.key {value!r} is not a regular expression: {e}. It is {how}") from None
    if "z" not in key.groupindex:
        raise ValueError(f"params.key {value!r} has no group named z. It is {how}. {offer}")
    planes: dict[str, list[str]] = {}
    for url in files:
        m = key.search(_name(url))
        if m is None or not m.group("z"):
            raise ValueError(f"params.key {value!r} reads no plane key from {_name(url)!r}, which params.images "
                             f"names. Narrow the glob of images to the planes, or widen the expression. {offer}")
        planes.setdefault(m.group("z"), []).append(url)
    return [min(planes[z], key=lambda u: _natural(_name(u))) for z in sorted(planes, key=_natural)]


def _plane_shape(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of one plane file, from its TIFF tags: a stored zip member or a plain file by range, a
    deflated member staged whole."""
    fh: BinaryIO
    try:
        fh = io.open(url)
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    try:
        try:
            tif = tifffile.TiffFile(fh, name=_name(url).rsplit("/", 1)[-1])
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url}, which params.images names, is not a TIFF file ({e}); narrow the glob to the "
                             "planes") from None
        with tif:
            page = tif.pages[0]
            if len(tif.pages) != 1 or page.axes != "YX":
                raise ValueError(f"{url}: {len(tif.pages)} pages, the first of axes {page.axes!r} and shape "
                                 f"{tuple(page.shape)}; the planes this label is drawn on are single-page grey "
                                 "TIFF files, one per plane")
            return int(page.shape[0]), int(page.shape[1])
    finally:
        fh.close()


def _load(db: Path, url: str) -> tuple[dict[int, _Object], dict[int, list[int]], dict[int, list[_Geometry]]]:
    """(the objects that are not deleted by Id, the Ids of each object's children, the geometries of each object)
    of one objects file."""
    with open(db, "rb") as fh:
        magic = fh.read(len(SQLITE_MAGIC))
    if magic != SQLITE_MAGIC:
        raise ValueError(f"{url} is not an SQLite file (it starts with {magic!r}); the url of this label is the "
                         "arivis Vision4D objects file, <name>.objects")
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        for table, needed in TABLES.items():
            has = [r[1] for r in con.execute(f"PRAGMA table_info([{table}])")] if table in tables else []
            if not set(needed) <= set(has):
                raise ValueError(
                    f"{url} is not an arivis objects file: " + (f"its table {table} has the columns {_some(has, 20)}"
                                                                if has else f"it has no table {table}")
                    + f", and {table}({', '.join(needed)}) is read. Its tables: {_some(tables, 20) or 'none'}")
        objects = {int(r[0]): _Object(r[1], int(r[2]), (int(r[3]), int(r[4])), (int(r[5]), int(r[6])))
                   for r in con.execute("SELECT Id, Name, Type_Id, Bounds_Z1, Bounds_Z2, Bounds_T1, Bounds_T2 "
                                        "FROM Objects WHERE IsDeleted = 0 ORDER BY Id")}
        children: dict[int, list[int]] = {}
        for parent, child in con.execute("SELECT Parent_Id, Child_Id FROM Parent2Children ORDER BY rowid"):
            if parent in objects and child in objects:
                children.setdefault(int(parent), []).append(int(child))
        geometries: dict[int, list[_Geometry]] = {}
        for row in con.execute("SELECT Id, Type_Id, Bounds_X1, Bounds_X2, Bounds_Y1, Bounds_Y2, Bounds_Z1, "
                               "Bounds_Z2, Data, Object_Id FROM Geometries ORDER BY Id"):
            if row[9] in objects:
                data = None if row[8] is None else bytes(row[8])
                box = (int(row[2]), int(row[3]), int(row[4]), int(row[5]), int(row[6]), int(row[7]))
                geometries.setdefault(int(row[9]), []).append(_Geometry(int(row[0]), int(row[1]), box, data))
    except sqlite3.DatabaseError as e:
        raise ValueError(f"{url} could not be read as an arivis objects file (SQLite: {e})") from None
    finally:
        con.close()
    return objects, children, geometries


def _within(start: int, children: dict[int, list[int]]) -> list[int]:
    """An object and every object under it (its children, theirs, ...), each once."""
    seen, todo = {start: None}, [start]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in seen:
                seen[child] = None
                todo.append(child)
    return list(seen)


def _offer(objects: dict[int, _Object], children: dict[int, list[int]],
           geometries: dict[int, list[_Geometry]]) -> str:
    """What the file offers params.objects: its objects that lie in no other, each with its kind, the number of
    segments drawn under its name and the planes they are on."""
    inside = {c for cs in children.values() for c in cs}
    top = [i for i in objects if i not in inside]
    shown = []
    for i in top:
        o = objects[i]
        own = [g for j in _within(i, children) for g in geometries.get(j, [])]
        kind = KINDS.get(o.kind, f"type {o.kind}")
        if own:
            zs = [z for g in own for z in g.box[4:]]
            what = f"{kind}, {len(own)} segments on planes {min(zs)}..{max(zs)}"
        else:
            what = f"{kind} on planes {o.z[0]}..{o.z[1]} without a stored geometry: not drawn"
        shown.append(f"{_quote(o.name)} ({what})")
    if not shown:
        return "The file holds no object"
    lower = [objects[i].name for i in objects if i in inside]
    rest = (f". {len(lower)} more objects lie inside those (e.g. {_some([_quote(n) for n in lower], 3)}); one can "
            "be named too, and is then drawn alone") if lower else ""
    return ("The file's objects (planes count from 0, the first plane of the label): " + _some(shown, OFFERED)
            + rest)


def _entries(params: dict, offer: str) -> tuple[list[list[str]], set[str]]:
    """(the names of each id, in the order of the ids; the names the binding says this file lacks)."""
    how = ("the names of the objects to draw, in the order of their ids: the pixels of the first name's segments "
           "hold 1, of the second 2, ...; an entry that is itself a list of names draws them as one id, e.g. "
           "['3rd', '4th', ['Latright', 'Latleft']]. A name is an object's Name in the file, written exactly; a "
           "group stands for every segment under it")
    value = params.get("objects")
    if value is None:
        raise ValueError(f"params.objects is not set. It is {how}. {offer}")
    entries = [[e] if isinstance(e, str) else e for e in value] if isinstance(value, list) else None
    if not entries or not all(isinstance(e, list) and e and all(isinstance(n, str) and n for n in e)
                              for e in entries):
        raise ValueError(f"params.objects must be a list of names (or of lists of names), got {value!r}. It is "
                         f"{how}. {offer}")
    if len(entries) > 255:
        raise ValueError(f"params.objects has {len(entries)} entries; the label is uint8 and holds at most 255 ids")
    names = [n for e in entries for n in e]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise ValueError(f"params.objects names {_some([repr(n) for n in twice])} more than once; a name has one id")
    absent = params.get("absent")
    if absent is None:
        return entries, set()
    if not (isinstance(absent, list) and absent and all(isinstance(n, str) and n for n in absent)):
        raise ValueError("params.absent must be a list of names of params.objects that this file lacks, got "
                         f"{absent!r}; leave it out when the file has every name")
    other = [repr(n) for n in absent if n not in names]
    if other:
        raise ValueError(f"params.absent names {_some(other)}, which params.objects {value!r} does not name; "
                         "absent only says which of the objects this file lacks")
    return entries, set(absent)


def _runs(g: _Geometry, owner: _Object, url: str) -> _Runs:
    """The runs of one stored geometry, checked against everything the file says about it twice."""
    where = f"{url}: geometry {g.id} of object {_quote(owner.name)}"
    x1, x2, y1, y2, z1, z2 = g.box
    if g.kind != RUNS:
        raise ValueError(f"{where} is of Type_Id {g.kind}; this snippet reads Type_Id {RUNS} only (the pixels of a "
                         "segment on one plane as runs along x), the one kind in the files it was written for")
    if z1 != z2:
        raise ValueError(f"{where} spans the planes {z1}..{z2}; this snippet reads geometries of one plane only, "
                         "the one kind in the files it was written for")
    data = g.data or b""
    if len(data) < 20 or len(data) % 4:
        raise ValueError(f"{where} holds {len(data)} bytes, not a whole number of int32 with the five of its "
                         "header")
    v = np.frombuffer(data, "<i4")
    if int(v[0]) != 1 or tuple(int(n) for n in v[1:5]) != (x1, x2, y1, y2) or x2 < x1 or y2 < y1:
        raise ValueError(f"{where} starts with {[int(n) for n in v[:5]]}; a geometry read here starts with 1 and its "
                         f"bounds X1, X2, Y1, Y2, which its row gives as {[x1, x2, y1, y2]}")
    rows, at = y2 - y1 + 1, 5
    counts = np.empty(rows, np.int64)
    pieces = []
    for row in range(rows):
        n = int(v[at]) if at < v.size else -1
        if n < 0 or at + 1 + 2 * n > v.size:
            raise ValueError(f"{where}: row {row} of its {rows} rows (Y {y1}..{y2}) "
                             + ("lies past the end of its data" if at >= v.size else f"states {n} runs, more than "
                                                                                   "its data holds"))
        counts[row] = n
        pieces.append(v[at + 1:at + 1 + 2 * n])
        at += 1 + 2 * n
    if at != v.size:
        raise ValueError(f"{where}: {v.size - at} int32 are left after its {rows} rows (Y {y1}..{y2})")
    pairs = np.concatenate(pieces).reshape(-1, 2).astype(np.int64) if pieces else np.empty((0, 2), np.int64)
    first, last = pairs[:, 0], pairs[:, 1]
    if first.size == 0 or (first > last).any() or int(first.min()) != x1 or int(last.max()) != x2:
        found = "no run" if first.size == 0 else f"runs from x {int(first.min())} to {int(last.max())}"
        raise ValueError(f"{where} holds {found}, {int((first > last).sum())} of them ending before they start; "
                         f"its bounds say X {x1}..{x2}. A run is (first x, last x), both inclusive")
    return _Runs((x1, x2, y1, y2), np.repeat(np.arange(y1, y2 + 1, dtype=np.int64), counts), first, last)


class _Painted:
    """The named objects as ids on the grid of the plane files. Nothing is read after open."""
    axes = "zyx"
    voxel_size_nm = None        # an objects file states no pixel size
    access = "plane"            # a read costs no bytes: the runs under the region are painted for each read

    def __init__(self, shape: tuple[int, int, int], planes: dict[int, list[tuple[int, _Runs]]]):
        self.shape = shape
        self.dtype = np.dtype(np.uint8)
        self._planes = planes   # z -> (id, runs), in the order they are painted: a later id covers an earlier one

    def _paint(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (inclusive) of plane z."""
        out = np.zeros((y1 - y0 + 1, x1 - x0 + 1), self.dtype)
        for value, runs in self._planes.get(z, []):
            bx1, bx2, by1, by2 = runs.box
            top, bottom, left, right = max(by1, y0), min(by2, y1), max(bx1, x0), min(bx2, x1)
            if top > bottom or left > right:
                continue
            keep = (runs.y >= top) & (runs.y <= bottom) & (runs.last >= left) & (runs.first <= right)
            width = right - left + 1
            # +1 where a run starts and -1 behind its end: a pixel is covered where the running sum is positive
            edges = np.zeros((bottom - top + 1, width + 1), np.int32)
            rows = runs.y[keep] - top
            np.add.at(edges, (rows, np.clip(runs.first[keep] - left, 0, width)), 1)
            np.add.at(edges, (rows, np.clip(runs.last[keep] + 1 - left, 0, width)), -1)
            covered = np.cumsum(edges, axis=1)[:, :width] > 0
            out[top - y0:bottom - y0 + 1, left - x0:right - x0 + 1][covered] = value
        return out

    def read(self, region: Region) -> np.ndarray:
        picks = [region.get(a, slice(None)) for a in self.axes]
        # the indices asked for, as numpy selects them: an index out of range is an IndexError
        zi, yi, xi = (np.arange(n)[pick] for n, pick in zip(self.shape, picks))
        shape = tuple(i.size for i, pick in zip((zi, yi, xi), picks) if isinstance(pick, slice))
        zi, yi, xi = zi.ravel(), yi.ravel(), xi.ravel()
        out = np.zeros((zi.size, yi.size, xi.size), self.dtype)
        if out.size:
            y0, x0 = int(yi.min()), int(xi.min())
            for i, z in enumerate(zi):
                if int(z) in self._planes:
                    box = self._paint(int(z), y0, int(yi.max()), x0, int(xi.max()))
                    out[i] = box[np.ix_(yi - y0, xi - x0)]
        return out.reshape(shape)


def open_array(src: Source, io: IO) -> Array:
    """`src.urls` is the one objects file; `params.images` and `params.key` name the plane files of the picture
    array, and `params.objects` the objects that are drawn."""
    if len(src.urls) != 1 or any(ch in (_split(src.urls[0])[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the urls of this label are one file, the arivis objects file (<name>.objects, as a zip "
                         f"member or a plain url), got {list(src.urls)!r}; the plane files go in params.images")
    url = src.urls[0]
    objects, children, geometries = _load(io.fetch(url), url)
    offer = _offer(objects, children, geometries)
    entries, absent = _entries(src.params, offer)

    by_name: dict[str, list[int]] = {}
    for i, o in objects.items():
        if o.name is not None:
            by_name.setdefault(o.name, []).append(i)
    names = [n for e in entries for n in e]
    missing = [repr(n) for n in names if n not in by_name and n not in absent]
    if missing:
        raise ValueError(f"params.objects names {_some(missing)}, which {url} does not hold. {offer}. A name the "
                         "list keeps for the sake of its id, though this file lacks it, goes in params.absent too")
    present = [repr(n) for n in names if n in by_name and n in absent]
    if present:
        raise ValueError(f"params.absent names {_some(present)}, which {url} does hold. {offer}")

    planes: dict[int, list[tuple[int, _Runs]]] = {}
    for value, entry in enumerate(entries, start=1):
        for name in entry:
            drawn: dict[int, None] = {}
            for i in by_name.get(name, []):
                drawn.update(dict.fromkeys(_within(i, children)))
            if name in by_name and not any(geometries.get(i) for i in drawn):
                raise ValueError(f"params.objects names {name!r}, which {url} holds without a stored geometry "
                                 f"(neither its own nor of an object under it), so nothing of it can be drawn. "
                                 f"{offer}")
            for i in drawn:
                o = objects[i]
                if geometries.get(i) and o.t != (0, 0):
                    raise ValueError(f"{url}: object {_quote(o.name)} lies at the time points {o.t[0]}..{o.t[1]}; "
                                     "this snippet draws a document of one time point (0) on a zyx grid")
                for g in geometries.get(i, []):
                    planes.setdefault(g.box[4], []).append((value, _runs(g, o, url)))
    if not planes:
        raise ValueError(f"every name of params.objects is in params.absent, so nothing of {url} would be drawn. "
                         f"{offer}")

    files = _planes(_expand(src.params.get("images"), io), src.params.get("key"))
    height, width = _plane_shape(io, files[0])
    depth = len(files)
    if min(planes) < 0 or max(planes) >= depth:
        raise ValueError(f"{url}: the named objects have segments on the planes {min(planes)}..{max(planes)} "
                         f"(counted from 0), but params.images and params.key give {depth} planes (0..{depth - 1}, "
                         f"{_name(files[0])!r} to {_name(files[-1])!r}). The planes must be the ones the arivis "
                         "document was imported from, all of them")
    for z, painted in planes.items():
        for _, runs in painted:
            x1, x2, y1, y2 = runs.box
            if x2 < 0 or y2 < 0 or x1 >= width or y1 >= height:
                raise ValueError(f"{url}: a segment on plane {z} covers x {x1}..{x2}, y {y1}..{y2}, wholly outside "
                                 f"the {height}x{width} (height x width) planes of {_name(files[0])!r}. The planes "
                                 "must be the ones the arivis document was imported from")
    for painted in planes.values():
        painted.sort(key=lambda p: p[0])        # stable: a later id covers an earlier one where both are drawn
    return _Painted((depth, height, width), planes)
