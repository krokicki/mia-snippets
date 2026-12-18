"""The objects of one 3-D image, stored as one TIFF volume per object among the members of a zip, merged into one
`zyx` array of instance ids.

Each member a pattern selects (`params.members`) is a multi-page TIFF on the whole grid of the image, one page per
z plane, 0 where its object is not. The array is 0 where no member is nonzero and elsewhere the id of the object
there. An object is one nonzero value of one member, so a member that holds two values is two objects. Its id is
the value the member stores when no member before it holds that value; a value that an earlier member holds
already gets a new id, counted on from the largest stored value (`_ids`).

Which values the members share is not known before all of them are read, so the first `read` decodes every
member, a page at a time, and keeps each page's nonzero part as its bounding box (`access` is `file`). Later reads
are put together from the boxes that meet the region asked for. The zip is read by range: its directory at open,
with the first member for the grid, and the members' own bytes at the first read.
"""
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Z_AXES = "ZQI"          # tifffile's letters for a page axis that is depth: Z, Q (unknown) and I (a sequence)
LISTED = 12             # names or folders an error lists

Piece = tuple[int, int, np.ndarray]     # (first row, first column, the ids of a page's nonzero bounding box)


def _natural(name: str) -> tuple[list[int | str], str]:
    """Sort key: the name without its white space, each run of digits as a number, so that `Labels [9].tif` is
    before `Labels [10].tif` and that before `Labels[72].tif`; the name itself decides between equal keys."""
    parts = re.split(r"(\d+)", re.sub(r"\s+", "", name))
    return [int(part) if i % 2 else part for i, part in enumerate(parts)], name


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _ext(file: str) -> str:
    return "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"


def _offers(names: list[str]) -> str:
    """What a zip offers `members`: its folders, each with its number of files by extension and its first and
    last file in number order, the folders with most files first."""
    folders: dict[str, list[str]] = {}
    for n in names:
        folders.setdefault(n.rpartition("/")[0], []).append(n)
    order = sorted(folders, key=lambda f: (f.startswith("__MACOSX"), -len(folders[f]), f))
    lines = []
    for f in order[:LISTED]:
        files = sorted(folders[f], key=_natural)
        kinds = ", ".join(f"{c} {e}" for e, c in Counter(_ext(n.rpartition("/")[2]) for n in files).most_common(4))
        span = repr(files[0]) if len(files) == 1 else f"{files[0]!r} to {files[-1]!r}"
        lines.append(f"{f + '/' if f else '(top level)'} ({kinds}: {span})")
    more = f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else ""
    return f"{len(names)} files. Folders: " + "; ".join(lines) + more


class _Volume:
    """One member's TIFF: a single series of pages that are the z planes of a (Z, Y, X) volume."""

    def __init__(self, data: bytes, name: str):
        self.name = name
        try:
            self.tif = tifffile.TiffFile(BytesIO(data))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{name} is not a TIFF that tifffile reads ({e}); params.members must select the "
                             "object volumes only") from e
        series = self.tif.series
        if len(series) != 1:
            raise ValueError(f"{name}: tifffile finds {len(series)} series; an object volume is one series of "
                             "pages, one per z plane")
        s = series[0]
        has = f"tifffile axes {s.axes!r} {tuple(s.shape)}, {np.dtype(s.dtype).name}, {len(s.pages)} pages"
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        axes = "".join(s.axes[i] for i in keep)
        if len(axes) != 3 or axes[0] not in Z_AXES or axes[1:] != "YX":
            raise ValueError(f"{name}: {has}. An object volume here is a stack of grey pages, one per z plane "
                             f"(axes ZYX, or QYX or IYX where the file does not name its page axis); a single "
                             "plane, samples per pixel, channels or time points are not read")
        self.shape = tuple(int(s.shape[i]) for i in keep)
        if len(s.pages) != self.shape[0] or tuple(s.keyframe.shape) != self.shape[1:]:
            raise ValueError(f"{name}: {has}, pages of {tuple(s.keyframe.shape)}: its planes are not one page "
                             "each (a stack stored behind one page is not read)")
        self.stored = np.dtype(s.dtype)
        self.has = has

    def page(self, k: int) -> np.ndarray:
        """Page k decoded, (Y, X)."""
        a = np.asarray(self.tif.asarray(key=k, series=0))
        if a.shape != self.shape[1:]:
            raise ValueError(f"{self.name}: page {k} decodes to {a.shape}, not the {self.shape[1:]} of its series")
        return a

    def close(self) -> None:
        self.tif.close()


def _ids(values: list[list[int]]) -> tuple[list[dict[int, int]], int]:
    """The ids of the objects, from the nonzero values each member holds (members in order, each one's values
    ascending): per member {stored value: new id} for the values that change, and the largest id given.

    A value keeps itself as its id in the first member that holds it. In every later member that holds it too it
    is another object, which gets the next id after the largest stored value, in the order of the members and
    then of the values."""
    top = max((v for held in values for v in held), default=0)
    owned: set[int] = set()
    changes: list[dict[int, int]] = []
    for held in values:
        change: dict[int, int] = {}
        for v in held:
            if v in owned:
                top += 1
                change[v] = top
            owned.add(v)
        changes.append(change)
    return changes, top


class _Objects:
    """zyx: 0 where no member is nonzero, elsewhere the id of the object there."""
    axes = "zyx"
    access = "file"             # the first read decodes every member: which ids are free is known only then
    voxel_size_nm = None        # the members state none (resolution 1/1 without a unit); see the README

    def __init__(self, zf: ZipFile, url: str, members: list[str], first: _Volume):
        self._zip: ZipFile | None = zf
        self._url = url
        self._members = members
        self._stored = first.stored
        self._first: _Volume | None = first
        self.shape = first.shape
        # ids are at least 32 bits wide, so that the new ids of values held twice fit; a wider type is kept
        self.dtype = np.dtype(np.int32) if first.stored.kind == "b" or first.stored.itemsize < 4 \
            else first.stored.newbyteorder("=")
        self._planes: list[list[Piece]] | None = None       # per z plane, the pieces in the members' order

    def _volume(self, k: int) -> _Volume:
        if k == 0 and self._first is not None:
            vol, self._first = self._first, None
            return vol
        assert self._zip is not None
        name = f"{self._url}::{self._members[k]}"
        vol = _Volume(self._zip.read(self._members[k]), name)       # zipfile checks the member's CRC
        if vol.shape != self.shape or vol.stored != self._stored:
            vol.close()
            raise ValueError(f"{name}: {vol.has}; the first member, {self._members[0]!r}, is {self.shape} "
                             f"{self._stored.name}. The object volumes of one array lie on one grid and have one "
                             "type, so params.members must select them and nothing else (not the image they "
                             "were drawn on)")
        return vol

    def _load(self) -> list[list[Piece]]:
        """Every member decoded once, a page at a time: per z plane the nonzero bounding box of each member's
        page, as ids."""
        found: list[list[tuple[int, Piece]]] = [[] for _ in range(self.shape[0])]      # (member, piece) per plane
        values: list[list[int]] = []
        for k in range(len(self._members)):
            vol = self._volume(k)
            held: set[int] = set()
            try:
                for z in range(self.shape[0]):
                    page = vol.page(z)
                    rows = np.flatnonzero(page.any(axis=1))
                    if not len(rows):
                        continue
                    cols = np.flatnonzero(page.any(axis=0))
                    box = page[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
                    if box.min() < 0:
                        raise ValueError(f"{vol.name}: page {z} holds the value {int(box.min())}; an object "
                                         "volume is 0 outside its object and a positive id inside")
                    held.update(int(v) for v in np.unique(box))
                    found[z].append((k, (int(rows[0]), int(cols[0]), box.astype(self.dtype))))
            finally:
                vol.close()
            values.append(sorted(held - {0}))
        changes, top = _ids(values)
        if top > np.iinfo(self.dtype).max:
            raise ValueError(f"{self._url}: the objects need ids up to {top}, more than {self.dtype.name} holds")
        planes: list[list[Piece]] = []
        for pieces in found:
            plane = []
            for k, (top_row, left, box) in pieces:
                if changes[k]:
                    stored = box.copy()
                    for value, new in changes[k].items():
                        box[stored == value] = new
                plane.append((top_row, left, box))
            planes.append(plane)
        self._zip = None            # the members are not read again
        return planes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self._planes is None:
            self._planes = self._load()
        picked = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]    # IndexError as numpy
        zs, ys, xs = (np.atleast_1d(np.asarray(p, dtype=np.intp)) for p in picked)
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            for i, z in enumerate(zs):
                canvas = np.zeros((y1 - y0, x1 - x0), self.dtype)   # the rows and columns the region spans
                for top_row, left, box in self._planes[int(z)]:     # a later member is drawn over an earlier one
                    r0, r1 = max(top_row, y0), min(top_row + box.shape[0], y1)
                    c0, c1 = max(left, x0), min(left + box.shape[1], x1)
                    if r0 < r1 and c0 < c1:
                        part = box[r0 - top_row:r1 - top_row, c0 - left:c1 - left]
                        np.copyto(canvas[r0 - y0:r1 - y0, c0 - x0:c1 - x0], part, where=part != 0)
                out[i] = canvas[np.ix_(ys - y0, xs - x0)]
        return out[tuple(slice(None) if isinstance(p, range) else 0 for p in picked)]


def open_array(src: Source, io: IO) -> Array:
    pattern = src.params.get("members")
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.members must be a pattern over the zip's member names such as "
                         f"'labels/Labels*.tif', got {pattern!r}")
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url, the zip that holds the object volumes of one image; got "
                         f"{len(src.urls)}. Bind each image's zip as a label of its own")
    url = src.urls[0]
    if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
        raise ValueError(f"{url}: the url names the zip, without '::'; the pattern for the object volumes inside "
                         "it goes in params.members (the zip is then read by range, not one request a member)")
    try:
        fh: BinaryIO = io.open(url)                 # read by range, in io's blocks
        zf = ZipFile(fh)                            # the directory: the first bytes asked of the server
    except NeedsFetch:                              # a server that states no length, or answers no Range
        fh = open(io.fetch(url), "rb")
        zf = ZipFile(fh)
    names = [i.filename for i in zf.infolist() if not i.is_dir()]
    # a pattern that is a member's own name is that member, whatever '[' in it would mean to fnmatch
    members = [pattern] if pattern in names else [n for n in names if fnmatchcase(n, pattern or "")]
    if not members:
        what = f"no member of {url} matches params.members {pattern!r}" if pattern else "params.members is missing"
        raise ValueError(f"{what}; give params.members an fnmatch pattern over the member names (`*` also crosses "
                         "`/`) that fits the object volumes of one image and nothing else, such as "
                         f"'<folder>/*.tif'. The zip holds {_offers(names)}")
    members.sort(key=_natural)
    try:
        first = _Volume(zf.read(members[0]), f"{url}::{members[0]}")
    except ValueError as e:
        raise ValueError(f"{e}. params.members {pattern!r} selects {len(members)} members: {_some(members)}") from e
    if first.stored.kind not in "biu":
        raise ValueError(f"{first.name}: {first.has}; an object volume holds integers (or booleans), and nothing "
                         "is rounded. Is this the image the objects were drawn on?")
    return _Objects(zf, url, members, first)
