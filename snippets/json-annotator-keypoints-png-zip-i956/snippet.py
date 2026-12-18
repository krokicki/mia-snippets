"""One keypoint file for a whole set of PNG pictures in a zip, with the points of several annotators: a JSON object
keyed by picture (the picture's base name without its extension), each value an object keyed by annotator, each of
those a list of `{"x": ..., "y": ..., "keypointlabels": <class name>}`. Drawn as a class label with one picture
per z plane (RIVA's `annotations/annotations.json` beside `images/*.png`).

The url is the JSON file. `params.glob` picks the pictures in the zip that holds it (or in the zips `params.images`
names), and the planes are ordered and sized as `jpeg-png-zip-rgb-glob` orders and sizes its planes for the same
urls and glob: the matching members of each zip sorted by name as strings, every plane of the first picture's
height and width. Plane k of this label then lies on plane k of that array.

A picture takes the points of ONE annotator, the first of `params.annotators` it has an entry of, so no cell is
marked twice where several people annotated the same picture. A point marks one pixel with the 1-based position of
its class in `params.classes`; every other pixel is 0. `params.unit` says what x and y count (the file does not).

`open_array` reads the JSON file, the zips' directories and the first picture's header; `read` checks the header
of each picture it draws (its first 24 bytes) and draws the points of the region it is asked for. No pixel of a
picture is decoded.
"""
import json
import math
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 24               # a PNG's signature (8 bytes), then its IHDR chunk up to the width and the height
LABEL_KEY = "keypointlabels"            # the key of a point that holds its class name
UNITS = {"percent": 100.0, "fraction": 1.0, "pixel": None}    # the extent of a picture's axis in each unit
SNAP = 1e-6                 # a pixel coordinate this close below a whole number is that whole number
SHOWN = 40                  # how many names or folders an error lists of a longer set
Point = tuple[float, float, str]        # x, y, class name
Member = tuple[ZipFile, ZipInfo, str]   # an open zip, the member's entry, the zip's url


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many there are."""
    return f"{items}" if len(items) <= limit else f"{items[:limit]} and {len(items) - limit} more"


def _counts(counts: dict[str, int]) -> str:
    shown = ", ".join(f"{name!r} {n}" for name, n in sorted(counts.items())[:SHOWN])
    return shown + (f" and {len(counts) - SHOWN} more" if len(counts) > SHOWN else "")


def _bytes(io: IO, url: str) -> bytes:
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        fh = io.fetch(url).open("rb")
    with fh:
        return fh.read()


# ---------------------------------------------------------------------------------------------------------------
# the annotation file

def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object as a dict; a key written twice raises, where json would keep the later and drop the other."""
    out = dict(pairs)
    if len(out) != len(pairs):
        seen: set[str] = set()
        twice = [k for k, _ in pairs if k in seen or seen.add(k)]
        raise ValueError(f"the key {twice[0]!r} is written twice in one object")
    return out


class _File:
    """The annotation file: for each picture key, for each annotator, the points as (x, y, class name)."""

    def __init__(self, io: IO, url: str):
        self.url = url
        data = _bytes(io, url)
        try:
            doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
        except ValueError as e:     # not UTF-8, not JSON, or a key written twice
            raise ValueError(f"{url} is not read as the JSON keypoint file ({e}); its first bytes are "
                             f"{data[:40]!r}. The url of this label is the JSON file, an object keyed by picture; "
                             "the zip of the pictures goes in params.images") from None
        layout = ("an object keyed by picture, each value an object keyed by annotator, each of those a list of "
                  f"points {{\"x\": number, \"y\": number, \"{LABEL_KEY}\": class name}}")
        if not isinstance(doc, dict) or not doc:
            raise ValueError(f"{url}: the JSON is {'an empty ' if isinstance(doc, dict) else 'a '}"
                             f"{type(doc).__name__}; this snippet reads {layout}")
        self.pictures: dict[str, dict[str, list[Point]]] = {}
        self.annotators: dict[str, int] = {}        # annotator -> how many pictures have an entry of theirs
        self.classes: dict[str, int] = {}           # class name -> how many points
        self.together: dict[int, int] = {}          # number of annotators -> how many pictures have that many
        xs: list[float] = []
        ys: list[float] = []
        for key, entry in doc.items():
            if not isinstance(entry, dict) or not all(isinstance(pts, list) for pts in entry.values()):
                raise ValueError(f"{url}: the entry of {key!r} is not an object of lists ({str(entry)[:200]!r}); "
                                 f"this snippet reads {layout}")
            self.together[len(entry)] = self.together.get(len(entry), 0) + 1
            by: dict[str, list[Point]] = {}
            for annotator, pts in entry.items():
                self.annotators[annotator] = self.annotators.get(annotator, 0) + 1
                points: list[Point] = []
                for pt in pts:
                    x, y, name = (pt.get("x"), pt.get("y"), pt.get(LABEL_KEY)) if isinstance(pt, dict) \
                        else (None, None, None)
                    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                               for v in (x, y)) or not isinstance(name, str):
                        raise ValueError(f"{url}: a point of {key!r}, {annotator!r} is {str(pt)[:200]!r}; this "
                                         f"snippet reads {layout}")
                    points.append((float(x), float(y), name))
                    self.classes[name] = self.classes.get(name, 0) + 1
                    xs.append(float(x))
                    ys.append(float(y))
                by[annotator] = points
            self.pictures[key] = by
        self.spans = f"x runs {min(xs):g}..{max(xs):g} and y {min(ys):g}..{max(ys):g}" if xs else "it has no point"

    def offer(self) -> str:
        """What the file holds: the choices for annotators, classes and unit."""
        many = ", ".join(f"{n} with {k}" for k, n in sorted(self.together.items()))
        return (f"{self.url} holds {len(self.pictures)} pictures (keys such as "
                f"{_some(list(self.pictures), 3)}), {sum(self.classes.values())} points. Its annotators, with the "
                f"number of pictures each has an entry of: {_counts(self.annotators)}; pictures by their number of "
                f"annotators: {many}. Its classes, with their points: {_counts(self.classes)}. Over all points "
                f"{self.spans}")


# ---------------------------------------------------------------------------------------------------------------
# the pictures

def _folders(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > SHOWN else []
    return f"it holds {len(infos)} files: " + "; ".join(lines[:SHOWN] + more)


def _name(member: Member) -> str:
    return f"{member[2]}::{member[1].filename}"


def _stem(member: Member) -> str:
    base = member[1].filename.rpartition("/")[2]
    return base.rpartition(".")[0] or base


def _size(member: Member) -> tuple[int, int]:
    """(height, width) of a PNG member from its IHDR chunk, the first 24 bytes of the file. Nothing is decoded."""
    with member[0].open(member[1]) as fh:       # raises for an encrypted member
        head = fh.read(PNG_HEAD)
    if head[:8] != PNG or len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{_name(member)} is not a PNG: its first bytes are {head[:16]!r}. params.glob picks the "
                         "PNG pictures the points are on; this snippet sizes its planes from PNG headers only")
    return int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big")


def _pictures(io: IO, images: list[str], glob: str | None, count: int | None) -> list[Member]:
    """The pictures in plane order, as jpeg-png-zip-rgb-glob orders them: the zips in the order given, the matching
    members of each sorted by name as strings."""
    for url in images:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: an entry of params.images names the zip that holds the pictures (at most one "
                             "'::'); the pattern for the pictures inside it goes in params.glob")
    urls = [u for url in images for u in io.expand(url)]    # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError(f"params.images {images} name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("params.images (after glob expansion) name the same zip twice")
    members: list[Member] = []
    for url in urls:
        try:
            try:
                zf = ZipFile(io.open(url))      # a plain URL or a stored member of an outer zip: read by range
            except NeedsFetch:                  # a deflated member of an outer zip, a server without Range
                zf = ZipFile(io.fetch(url))
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); the pictures are the members of a zip, the one that holds "
                             "the JSON file or those params.images names") from e
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if glob is None:
            raise ValueError("params.glob is needed: a member name pattern such as 'images/*.png' that picks the "
                             f"pictures of {url} the points are on, as the picture array's binding has it; "
                             f"{_folders(infos)}")
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(infos)}")
        members += [(zf, i, url) for i in matched]
    if count is not None and count != len(members):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} picks {len(members)} pictures")
    return members


# ---------------------------------------------------------------------------------------------------------------
# the label

class _Keypoints:
    """One picture per z plane (zyx): each point of the picture's chosen annotator marks one pixel with its class."""

    axes = "zyx"                # z is the picture, also when there is only one
    access = "plane"            # one picture per plane; a region is drawn from the points held in memory
    voxel_size_nm = None        # the file states no pixel size

    def __init__(self, io: IO, url: str, p: dict):
        self._members = _pictures(io, p["images"], p["glob"], p["count"])
        height, width = _size(self._members[0])
        self._checked = {0}     # the planes whose own header was found to be of this size
        self.shape = (len(self._members), height, width)
        file = _File(io, url)
        offer = f"{file.offer()}. The pictures are {width} wide and {height} high"

        missing = [k for k in ("annotators", "classes", "unit") if p[k] is None]
        if missing:
            raise ValueError(
                f"params.{', params.'.join(missing)} {'is' if len(missing) == 1 else 'are'} needed. annotators: "
                "the annotators to take, in order of preference (a picture takes the points of the first listed "
                "one it has an entry of, and every picture must have one). classes: every class of the file "
                "once, in id order (a point's pixel holds the 1-based position of its class). unit: what x and y "
                f"count, one of {list(UNITS)} (percent of the picture's width and height, a fraction of them, "
                f"or pixels). {offer}")
        annotators, classes, unit = p["annotators"], p["classes"], p["unit"]
        unknown = [a for a in annotators if a not in file.annotators]
        if unknown:
            raise ValueError(f"params.annotators names {unknown}, which the file does not have. {offer}")
        absent = [c for c in file.classes if c not in classes]
        unknown = [c for c in classes if c not in file.classes]
        if absent or unknown:
            raise ValueError(
                "params.classes must name every class of the file once: "
                + (f"it lacks {absent} " if absent else "")
                + (f"{'and ' if absent else ''}it names {unknown}, which the file does not have " if unknown else "")
                + f"(names as the file spells them). {offer}")
        self.dtype = np.dtype("uint8" if len(classes) <= 255 else "uint16")
        ids = {name: i for i, name in enumerate(classes, 1)}

        # which annotator each picture takes
        stems: dict[str, Member] = {}
        chosen: list[list[Point]] = []
        strangers: list[str] = []                   # pictures without an entry in the file
        uncovered: list[tuple[str, list[str]]] = []  # pictures none of the listed annotators has an entry of
        for member in self._members:
            stem = _stem(member)
            if stem in stems:
                raise ValueError(f"{_name(stems[stem])} and {_name(member)} have the same name without folders "
                                 f"and extension, {stem!r}, which is the key the file knows a picture by; narrow "
                                 "params.glob to one of them")
            stems[stem] = member
            entry = file.pictures.get(stem)
            first = next((a for a in annotators if a in entry), None) if entry is not None else None
            if entry is None:
                strangers.append(_name(member))
            elif first is None:
                uncovered.append((stem, list(entry)))
            chosen.append(entry[first] if first is not None else [])
        if strangers:
            raise ValueError(f"{len(strangers)} of the {len(self._members)} pictures params.glob picks have no "
                             f"entry in the file: {_some(strangers, 4)}. A picture's key is its base name without "
                             f"the extension (the pictures have {_some(list(stems), 3)}). {offer}")
        if uncovered:
            left: dict[str, int] = {}
            for _, has in uncovered:
                for a in has:
                    left[a] = left.get(a, 0) + 1
            examples = "; ".join(f"{stem!r} has {has}" for stem, has in uncovered[:3])
            raise ValueError(f"params.annotators {annotators} leaves {len(uncovered)} of the {len(self._members)} "
                             f"pictures without an annotator: none of the listed ones has an entry of them, e.g. "
                             f"{examples}. The annotators of those pictures, with their number of them: "
                             f"{_counts(left)}; list them after the others. {offer}")

        # where each point is
        extent = UNITS[unit]
        last = np.array([height - 1, width - 1])
        scale = np.array([height, width]) / extent if extent is not None else np.ones(2)
        limit = np.array([extent, extent]) if extent is not None else np.array([height, width], dtype=float)
        self._points: list[tuple[np.ndarray, np.ndarray]] = []      # per plane: pixels (n, 2) as (row, column), ids
        n_points = n_outside = 0
        outside: list[str] = []
        spans = np.array([[math.inf, math.inf], [-math.inf, -math.inf]])     # of (y, x): smallest, largest
        for member, points in zip(self._members, chosen):
            yx = np.array([[y, x] for x, y, _ in points], dtype=float).reshape(-1, 2)
            values = np.array([ids[name] for _, _, name in points], dtype=self.dtype)
            n_points += len(points)
            if len(points):
                spans = np.array([np.minimum(spans[0], yx.min(axis=0)), np.maximum(spans[1], yx.max(axis=0))])
            out = np.flatnonzero(((yx < 0) | (yx > limit)).any(axis=1))
            n_outside += len(out)
            for j in out[:max(0, 3 - len(outside))].tolist():
                outside.append(f"x {yx[j, 1]:g}, y {yx[j, 0]:g} on {_stem(member)!r}")
            # pixel j covers the coordinates j to j + 1; a point on the far edge is in the last row or column
            rc = np.clip(np.floor(yx * scale + SNAP).astype(np.int64), 0, last)
            # two points in one pixel: the later of the list stays, whatever order an assignment would take them in
            _, first_at = np.unique((rc[:, 0] * width + rc[:, 1])[::-1], return_index=True)
            keep = np.sort(len(rc) - 1 - first_at)
            self._points.append((rc[keep], values[keep]))
        if n_outside:
            raise ValueError(
                f"{url}: with params.unit {unit!r}, {n_outside} of the {n_points} points lie outside their picture "
                f"(x must be 0..{limit[1]:g} and y 0..{limit[0]:g}), e.g. {'; '.join(outside)}. In the points taken "
                f"x runs {spans[0, 1]:g}..{spans[1, 1]:g} and y {spans[0, 0]:g}..{spans[1, 0]:g}, and the pictures "
                f"are {width} wide and {height} high. params.unit is one of {list(UNITS)}: percent of the "
                "picture's width and height (0..100), a fraction of them (0..1), or pixels from the upper left "
                "corner")

    def _check(self, k: int) -> None:
        """Picture k is of the first picture's size, as jpeg-png-zip-rgb-glob requires of the planes of one array."""
        if k not in self._checked:
            size = _size(self._members[k])
            if size != self.shape[1:]:
                raise ValueError(f"{_name(self._members[k])} is {size[0]}x{size[1]} (height x width), but the "
                                 f"first picture {_name(self._members[0])} is {self.shape[1]}x{self.shape[2]}; "
                                 "the planes of one array are of one size, as in the picture array read by "
                                 "jpeg-png-zip-rgb-glob. Bind each size as its own array, with a glob that "
                                 "picks its pictures")
            self._checked.add(k)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        z, y, x = (np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape))
        planes, rows, cols = z.ravel(), y.ravel(), x.ravel()
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        if rows.size and cols.size:
            r0, r1, c0, c1 = int(rows.min()), int(rows.max()), int(cols.min()), int(cols.max())
            for i, k in enumerate(planes.tolist()):
                self._check(k)
                rc, values = self._points[k]
                inside = (rc[:, 0] >= r0) & (rc[:, 0] <= r1) & (rc[:, 1] >= c0) & (rc[:, 1] <= c1)
                if inside.any():        # only the box the region spans is drawn
                    box = np.zeros((r1 - r0 + 1, c1 - c0 + 1), self.dtype)
                    box[rc[inside, 0] - r0, rc[inside, 1] - c0] = values[inside]
                    out[i] = box[np.ix_(rows - r0, cols - c0)]
        return out.reshape(z.shape + y.shape + x.shape)


def _names(p: dict, key: str, what: str) -> list[str] | None:
    """A param that is a list of names, each once."""
    value = p.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value) \
            or len(set(value)) != len(value):
        raise ValueError(f"params.{key} must be a list of {what}, each once, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, count, unit = p.get("glob"), p.get("count"), p.get("unit")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.png', got {glob!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if unit is not None and (not isinstance(unit, str) or unit not in UNITS):
        raise ValueError(f"params.unit must be one of {list(UNITS)}, got {unit!r}: what the file's x and y count, "
                         "percent of the picture's width and height (0..100), a fraction of them (0..1), or "
                         "pixels from the upper left corner")
    files = [u for url in src.urls for u in io.expand(url)]
    if len(files) != 1:
        raise ValueError(f"the urls of this label must be the one JSON keypoint file of the picture set, got "
                         f"{len(files)}: {_some(files, 4)}; the pictures are chosen by params.glob (and "
                         "params.images), and a second file is a second label")
    images = _names(p, "images", "the url(s) of the zip(s) that hold the pictures")
    if images is None:
        zip_url, sep, _ = files[0].rpartition("::")
        if not sep:
            raise ValueError(f"params.images is needed: {files[0]} is not a member of a zip, so the zip(s) that "
                             "hold the pictures must be named, as the picture array's binding lists them under "
                             "urls. Without it the pictures are taken from the zip that holds the JSON file")
        images = [zip_url]
    params = {
        "images": images, "glob": glob, "count": count, "unit": unit,
        "annotators": _names(p, "annotators", "annotator names in order of preference"),
        "classes": _names(p, "classes", "class names in id order"),
    }
    return _Keypoints(io, files[0], params)
