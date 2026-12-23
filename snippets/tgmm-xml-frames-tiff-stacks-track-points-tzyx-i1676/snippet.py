"""A label only: the nuclei of a TGMM tracking result, one document per time point (`GMEMfinalResult_frame####.xml`:
a `<document>` of `<GaussianMixtureModel m="x y z" id parent .../>` elements, one per nucleus), as ONE `tzyx` array
of instance points on the grid of the TIFF stacks that were tracked, one stack per time point.

`urls` name the documents and the stacks, in any order:

- the documents: members of a zip (`<zip url>::GMEMfinalResult_frame*.xml`, or the zip's plain url for every such
  member), a `.tar.gz` at a plain url (every member named `...frame<n>.xml`), or plain `.xml` urls;
- the stacks: the files the raw is bound with (`<dir url>/::t*_s01.tif`).

Frame i of the array is the stack with the i-th smallest number, the number being the one in which the stacks'
names differ (`t00007_s01.tif` is 7: the raw's reader orders its frames the same way), and it holds the document
whose name ends in `frame<that number>.xml`. Documents and stacks must be one to one.

A nucleus marks the voxel nearest its centroid `m`, three numbers in voxels of the stack, counted from 0, whatever
the element's `scale` says (`1 1 4` is the z to x ratio of the voxels, not a unit of m): by default the column,
the row and the plane (TGMM's x y z); `m_order: yxz` reads the first number as the row. The voxel holds the
nucleus's track: tracks are numbered from 1 in the order they begin, a nucleus keeps the number of its `parent`
(the `id` of an element of the previous document) while that parent has no other child, and each daughter of a
division begins a track. Every other voxel is 0.

Opening reads no document: the zip's directory and the first IFD of the first stack (planes, rows, columns and
voxel size, from its ImageJ description). The first read takes every document, parses them and holds the points;
a read then paints the region it is asked for and costs no bytes. See README.md.
"""
import math
import re
import tarfile
import xml.etree.ElementTree as ElementTree
import zipfile
from collections import Counter
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tgmm-xml-frames-tiff-stacks-track-points-tzyx-i1676"
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
ZIP_MAGIC, GZIP_MAGIC = b"PK\x03\x04", b"\x1f\x8b"
ROOT, NUCLEUS = "document", "GaussianMixtureModel"
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}   # tifffile's letters for a stack that is not ImageJ's
ORDERS = {"xyz": (2, 1, 0), "yxz": (2, 0, 1)}               # m_order -> where plane, row and column stand in m
XML_MAX = 256 << 20                     # a nucleus is about 450 bytes; more than this is not one frame's document
SHOWN = 12                              # entries listed in an error at most
FRAME = re.compile(r"frame([0-9]+)\.xml$", re.IGNORECASE)                   # GMEMfinalResult_frame0012.xml
TIME = re.compile(r"(?<![0-9A-Za-z])t([0-9]+)(?![0-9A-Za-z])")              # t00012_s01.tif, ..._t0012_reg.tif
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3, "microns": 1e3,
      "micrometer": 1e3, "mm": 1e6}     # ImageJ's unit -> nanometres
READS = ("this snippet reads TGMM tracking documents, one per time point (<document> holding one "
         "<GaussianMixtureModel m=\"x y z\" dims=\"3\" id parent .../> per nucleus, named ...frame<n>.xml: zip "
         "members, the members of a .tar.gz, or plain urls) and the TIFF stacks they were tracked on, one per "
         "time point")
Index = int | slice
Document = tuple[np.ndarray, np.ndarray, np.ndarray]    # ids, parents (-1: none), m [n, 3], in document order
Frame = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]   # plane, row, column, track of each point


def _split(url: str) -> tuple[str, str | None]:
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    return url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Whole numbers as runs: 0-120, or 0-50, 52, 60-146."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return _cut([str(a) if a == b else f"{a}-{b}" for a, b in runs])


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


# ------------------------------------------------------------------------------------------------- what the urls are

def _sort_urls(io: IO, urls: tuple[str, ...]) -> tuple[list[str], dict[int, tuple[str, str]], list[str]]:
    """The urls as (stacks, documents by frame number, tar archives). A document is (its url, its name); what a
    tar holds is not known until it is read. A file is told by its name, and by its first bytes where the name
    does not say."""
    stacks: list[str] = []
    named: list[str] = []
    tars: list[str] = []
    for given in urls:
        for url in io.expand(given):            # a glob url as its files; any other url as itself
            container, member = _split(url)
            low = _name(url).lower()
            if low.endswith((".tif", ".tiff")):
                stacks.append(url)
            elif low.endswith(".xml"):
                named.append(url)
            elif member is not None:
                raise ValueError(f"{url}: a zip member that is named neither .xml (a document) nor .tif (a stack); "
                                 f"{READS}")
            else:
                if low.endswith(".zip"):
                    kind = "zip"
                elif low.endswith((".tar.gz", ".tgz", ".tar")):
                    kind = "tar"
                else:
                    with _file(io, url) as f:
                        head = f.read(4)
                    kind = ("tiff" if head in TIFF_MAGIC else "zip" if head == ZIP_MAGIC else
                            "tar" if head[:2] == GZIP_MAGIC else "")
                    if not kind:
                        raise ValueError(f"{url} starts {head!r}: not a TIFF, a zip or a gzip, and its name does "
                                         f"not say what it is; {READS}")
                if kind == "tiff":
                    stacks.append(url)
                elif kind == "tar":
                    tars.append(url)
                else:
                    members = [m for m in io.list(url) if FRAME.search(m)]
                    if not members:
                        raise ValueError(f"{url}: none of its {len(io.list(url))} members is named "
                                         f"...frame<n>.xml ({_cut(io.list(url))}); {READS}")
                    named.extend(f"{url}::{m}" for m in members)
    documents: dict[int, tuple[str, str]] = {}
    for url in named:
        name = _name(_split(url)[1] or url)
        _put(documents, name, url)
    return stacks, documents, tars


def _put(documents: dict[int, tuple[str, str]], name: str, url: str) -> int:
    """Enter a document under the frame number its name ends in, and return the number."""
    found = FRAME.search(name)
    if not found:
        raise ValueError(f"{url}: a document's time point is the number its name ends in, ...frame<n>.xml "
                         f"(GMEMfinalResult_frame0012.xml is frame 12), and {name!r} has none; {READS}")
    number = int(found.group(1))
    if number in documents:
        raise ValueError(f"two documents are frame {number}: {documents[number][0]} and {url}. The documents of "
                         "ONE tracking result make an array; name them with a narrower glob")
    documents[number] = (url, name)
    return number


def _numbered(stacks: list[str]) -> list[tuple[int | None, str]]:
    """The stacks in the order they were taken, each with its number: the one number in which their names differ
    (t00007_s01.tif is 7, whatever other numbers the names hold). One stack alone has the number of its t<n>
    field, or None where its name has not exactly one."""
    names = [_name(_split(url)[1] or url) for url in stacks]
    if len(stacks) == 1:
        times = TIME.findall(names[0])
        return [(int(times[0]) if len(times) == 1 else None, stacks[0])]
    parts = [re.split(r"([0-9]+)", name) for name in names]
    if any(part[0::2] != parts[0][0::2] for part in parts):
        raise ValueError(f"the {len(stacks)} stacks are ordered by the one number in which their names differ, and "
                         f"these differ in more than numbers: {_cut(names)}. Name the stacks of ONE series, the "
                         "files the raw is bound with (one channel, one view)")
    varying = [i for i in range(1, len(parts[0]), 2) if len({int(part[i]) for part in parts}) > 1]
    if len(varying) != 1:
        raise ValueError(f"the {len(stacks)} stacks are ordered by the one number in which their names differ, and "
                         f"these differ in {len(varying)} numbers: {_cut(names)}. Name the stacks of ONE series, "
                         "the files the raw is bound with (one channel: t*_s01.tif, not t*.tif)")
    numbers = [int(part[varying[0]]) for part in parts]
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"two stacks have the same number: {_cut(names)}")
    return sorted(zip(numbers, stacks))


def _pair(stacks: list[tuple[int | None, str]], documents: dict[int, object]) -> list[int]:
    """The document of each stack, as frame numbers in the stacks' order. Stacks and documents are one to one."""
    if len(stacks) == 1 and stacks[0][0] is None and len(documents) == 1:
        return list(documents)                  # one stack whose name has no number: the binding pairs the two
    wanted = [n for n, _ in stacks if n is not None]
    lone = sorted(set(wanted) - set(documents))
    spare = sorted(set(documents) - set(wanted))
    if lone or spare or len(wanted) != len(stacks):
        raise ValueError(f"the urls name {len(stacks)} stack(s), numbered {_runs(wanted) or 'by no number'} "
                         f"({_name(stacks[0][1])} ...), and {len(documents)} document(s), frames "
                         f"{_runs(list(documents)) or 'none'}: stacks without a document "
                         f"{_runs(lone) or 'none'}, documents without a stack {_runs(spare) or 'none'}. Frame n "
                         "is the document ...frame<n>.xml on the stack numbered n, and the two must be one to "
                         "one: a time point without a document is not known to be empty. Bind the stacks of the "
                         "frames that have documents, and the raw with the same stacks")
    return wanted


# ------------------------------------------------------------------------------------------------------- the stacks

def _grid(io: IO, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """(planes, rows, columns) of a stack and its voxel size, from its header. An ImageJ stack says both in its
    first IFD (images=280, spacing, unit and the resolution tags), and no more of it is read. Any other TIFF is
    shaped as tifffile's first series without its axes of length 1, which reads the IFD of every page."""
    with _file(io, url) as fh:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF that tifffile can open: {e}") from e
        with tif:
            page = tif.pages[0]
            shape, dtype = tuple(int(n) for n in page.shape), page.dtype
            if page.is_imagej:
                meta = tif.imagej_metadata or {}
                if len(shape) != 2 or dtype is None or int(meta.get("channels", 1)) > 1 \
                        or int(meta.get("frames", 1)) > 1:
                    raise ValueError(f"{url}: an ImageJ file of {dtype} pages {list(shape)} with "
                                     f"{(page.description or '').strip()!r}; a stack is the grey planes of one "
                                     "channel at one time point (zyx): the centroids are 3D")
                planes = int(meta.get("images", 1))
                size: dict[str, float] = {}
                if meta.get("unit") in NM:
                    scale = NM[meta["unit"]]
                    for axis, tag in (("y", "YResolution"), ("x", "XResolution")):
                        num, den = page.tags[tag].value if tag in page.tags else (0, 0)
                        if num and den:
                            size[axis] = den / num * scale
                    if meta.get("spacing"):
                        size["z"] = float(meta["spacing"]) * scale
                return (planes, shape[0], shape[1]), (size or None)
            series = tif.series[0]
            kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
            if "".join(AXIS.get(a, "?") for a, _ in kept) != "zyx":
                raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.pages)} "
                                 "pages; a stack is the grey planes of one channel at one time point, one page "
                                 "per z plane (zyx): the centroids are 3D")
            return (kept[0][1], kept[1][1], kept[2][1]), None


# ---------------------------------------------------------------------------------------------------- the documents

def _parse(data: bytes, url: str) -> Document:
    """One document's nuclei in document order: ids, parents and centroids, each element checked. An element
    whose m is not numbers a voxel can be found from (`-nan -nan -nan`: a mixture TGMM left without a fit) keeps
    its id for the tracks and has a centroid of NaN: it is not marked."""
    if len(data) > XML_MAX:
        raise ValueError(f"{url}: more than {XML_MAX} bytes, not one frame's TGMM document")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: the document declares a DOCTYPE or an entity, which a TGMM document does not; it "
                         "is not parsed")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}): starts {data[:40]!r}; {READS}") from None
    tags = Counter(child.tag for child in root)
    if root.tag != ROOT or set(tags) - {NUCLEUS}:
        found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(tags.items())[:SHOWN]) or "no elements"
        raise ValueError(f"{url}: the root element is <{str(root.tag)[:40]}> and holds {found[:400]}; {READS}")
    ids = np.zeros(len(root), np.int64)
    parents = np.full(len(root), -1, np.int64)
    m = np.zeros((len(root), 3), np.float64)
    for k, e in enumerate(root):
        what = f"{url}: element {k + 1} of {len(root)} (id {str(e.get('id'))[:40]!r})"
        try:
            ids[k] = int(e.get("id", ""))
            parents[k] = int(e.get("parent", "-1"))
        except ValueError:
            raise ValueError(f"{what} has parent {str(e.get('parent'))[:40]!r}; id and parent are whole numbers "
                             "(parent: the id of the nucleus in the previous frame's document, -1 for none): the "
                             "tracks are read from them") from None
        try:
            centre = [float(v) for v in (e.get("m") or "").split()]
            scale = [float(v) for v in (e.get("scale") or "1 1 1").split()]
        except ValueError:
            centre, scale = [], []
        if e.get("dims", "3").strip() != "3" or len(centre) != 3:
            raise ValueError(f"{what} has dims {str(e.get('dims'))[:20]!r} and m {str(e.get('m'))[:80]!r}; a "
                             f"nucleus has dims=\"3\" and a centroid m of three numbers; {READS}")
        if len(scale) != 3 or not all(math.isfinite(v) and v > 0 for v in scale):
            raise ValueError(f"{what} has scale {str(e.get('scale'))[:80]!r}; a scale is three positive numbers, "
                             "the ratio of the voxels' sizes along x, y and z (1 1 4). It is not applied: m "
                             "counts voxels of the stack whatever it says")
        m[k] = centre if all(math.isfinite(v) for v in centre) else math.nan
    if len(set(ids.tolist())) != len(ids):
        twice = [str(i) for i, n in Counter(ids.tolist()).items() if n > 1]
        raise ValueError(f"{url}: {len(twice)} id(s) stand on more than one element ({_cut(twice)}); the next "
                         "frame's parents name a nucleus by its id, so the tracks cannot be read")
    return ids, parents, m


def _zip_documents(io: IO, zip_url: str, members: list[str]) -> dict[str, bytes]:
    """The members' bytes. Where they are most of the zip it is taken whole, in few requests; else each member is
    read by range from it. (A TGMM result of 121 frames is 121 members of 50 kB.)"""
    out: dict[str, bytes] = {}
    try:
        fh, ranged = io.open(zip_url), True
    except NeedsFetch:
        fh, ranged = open(io.fetch(zip_url), "rb"), False
    for attempt in (0, 1):
        with fh, zipfile.ZipFile(fh) as z:
            infos = [z.getinfo(member) for member in members]
            if ranged and 2 * sum(info.compress_size for info in infos) >= fh.seek(0, 2):
                fh, ranged = open(io.fetch(zip_url), "rb"), False     # and once more, from the staged zip
                continue
            for info in infos:
                with z.open(info) as inflated:      # checks the member's CRC at its end
                    out[info.filename] = inflated.read(XML_MAX + 1)
            return out
    return out


def _tar_documents(io: IO, url: str) -> list[tuple[str, bytes]]:
    """(name, bytes) of every member of a tar named ...frame<n>.xml. A tar has no directory and a gzip stream no
    place to start but its beginning, so the archive is staged whole and read through once; nothing is
    extracted to disk."""
    out: list[tuple[str, bytes]] = []
    others: list[str] = []
    try:
        with tarfile.open(io.fetch(url), "r:*") as tar:
            for member in tar:
                if member.isfile() and FRAME.search(member.name):
                    stream = tar.extractfile(member)
                    if stream is not None:
                        out.append((member.name, stream.read(XML_MAX + 1)))
                elif len(others) <= SHOWN:
                    others.append(member.name[:80])
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not a tar archive that can be read ({e}); {READS}") from e
    if not out:
        raise ValueError(f"{url}: no member of the archive is named ...frame<n>.xml ({_cut(others) or 'it is empty'}"
                         f"); {READS}")
    return out


def _tracks(documents: list[tuple[int, Document]]) -> tuple[list[np.ndarray], int]:
    """The track of every nucleus, per document in frame order, and how many tracks there are. Tracks are numbered
    from 1 in the order they begin (frame, then place in the document). A nucleus is on its parent's track when
    its parent, an id of the document one frame before, has no other child; else it begins one: a nucleus without
    a parent, each daughter of a division, and every nucleus of a frame whose previous frame is not bound. An
    element without a centroid is no nucleus: it has no track (0), and is nobody's parent or child."""
    out: list[np.ndarray] = []
    count = 0
    last: tuple[int, dict[int, int], np.ndarray] | None = None
    for number, (ids, parents, m) in documents:
        track = np.zeros(len(ids), np.int64)
        placed = np.isfinite(m).all(1).tolist()
        where: list[int] = [-1] * len(ids)
        if last is not None and last[0] == number - 1:
            where = [last[1].get(p, -1) if ok else -1 for p, ok in zip(parents.tolist(), placed)]
        children = Counter(q for q in where if q >= 0)
        for k, q in enumerate(where):
            if not placed[k]:
                continue
            if q >= 0 and children[q] == 1:
                track[k] = last[2][q]
            else:
                count += 1
                track[k] = count
        out.append(track)
        last = (number, {i: k for k, (i, ok) in enumerate(zip(ids.tolist(), placed)) if ok}, track)
    return out, count


# -------------------------------------------------------------------------------------------------------- the array

class _Points:
    """tzyx instance points: each nucleus's track at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "tzyx"
    access: str = "plane"       # a read costs no bytes once the documents are held: the harness may search a plane
    dtype: np.dtype = np.dtype("uint32")

    def __init__(self, io: IO, stacks: list[tuple[int | None, str]], grid: tuple[int, int, int],
                 voxel_size_nm: dict[str, float] | None, documents: dict[int, tuple[str, str]], tars: list[str],
                 order: str | None, radius: int) -> None:
        self._io, self._stacks, self._documents, self._tars = io, stacks, documents, tars
        self._order, self._radius = order, radius
        self.shape: tuple[int, ...] = (len(stacks), *grid)
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self._frames: list[Frame] | None = None
        self.m_order: str | None = order        # the order read: the binding's, or the one the bounds decide
        self.n_tracks: int | None = None        # known once the documents are read
        self.n_unplaced: int | None = None      # elements without a centroid (m is NaN), which are not marked

    def _load(self) -> list[Frame]:
        """Every document, read once: the points of each frame, sorted by track."""
        if self._frames is not None:
            return self._frames
        parsed: dict[int, Document] = {}
        sources: dict[int, tuple[str, str]] = dict(self._documents)
        by_zip: dict[str, list[tuple[int, str]]] = {}
        for number, (url, _) in self._documents.items():
            container, member = _split(url)
            if member is None:
                with _file(self._io, url) as f:
                    parsed[number] = _parse(f.read(XML_MAX + 1), url)
            else:
                by_zip.setdefault(container, []).append((number, member))
        for zip_url, wanted in by_zip.items():
            held = _zip_documents(self._io, zip_url, [member for _, member in wanted])
            for number, member in wanted:
                parsed[number] = _parse(held.pop(member), f"{zip_url}::{member}")
        for tar_url in self._tars:
            for name, data in _tar_documents(self._io, tar_url):
                number = _put(sources, _name(name), f"{tar_url} member {name}")
                parsed[number] = _parse(data, sources[number][0])
        numbers = _pair(self._stacks, parsed)
        ordered = [(n, parsed[n]) for n in numbers]
        tracks, self.n_tracks = _tracks(ordered)
        order = self.m_order = self._settle(ordered)
        frames: list[Frame] = []
        for (_, (_, _, m)), track in zip(ordered, tracks):
            placed = np.flatnonzero(np.isfinite(m).all(1))
            by_track = placed[np.argsort(track[placed], kind="stable")]
            z, y, x = (np.floor(m[by_track, i] + 0.5).astype(np.int64) for i in ORDERS[order])
            frames.append((z, y, x, track[by_track]))
        self.n_unplaced = sum(len(m) for _, (_, _, m) in ordered) - sum(len(f[0]) for f in frames)
        self._frames = frames
        return frames

    def _settle(self, ordered: list[tuple[int, Document]]) -> str:
        """Which number of m is the row: the order the binding names, or the one order that puts every centroid
        inside the stack. Where both do, the files do not say, and the binding has to."""
        nz, ny, nx = self.shape[1:]
        centres = [m[np.isfinite(m).all(1)] for _, (_, _, m) in ordered]
        total = sum(len(m) for m in centres)
        if not total:
            raise ValueError(f"none of the {len(ordered)} documents holds a <{NUCLEUS}> element with a centroid: "
                             "nothing was tracked in these frames, and there is nothing to mark")
        low = np.min([np.floor(m + 0.5).min(0) for m in centres if len(m)], axis=0).astype(int)
        high = np.max([np.floor(m + 0.5).max(0) for m in centres if len(m)], axis=0).astype(int)
        fits = {name: all(low[i] >= 0 and high[i] < n for i, n in zip(where, (nz, ny, nx)))
                for name, where in ORDERS.items()}
        found = (f"the {total} centroids of the {len(ordered)} documents have a first number of m from {low[0]} "
                 f"to {high[0]}, a second from {low[1]} to {high[1]} and a third from {low[2]} to {high[2]} "
                 f"(rounded to the nearest), and the stack ({_name(self._stacks[0][1])}) has {nz} planes of {ny} "
                 f"rows and {nx} columns")
        means = ("m_order 'xyz' reads m as column, row, plane, counted from 0 (TGMM's x y z on the stacks it "
                 "tracked); 'yxz' reads it as row, column, plane (stacks stored with rows and columns exchanged "
                 "against the tracked ones)")
        if self._order is not None:
            if not fits[self._order]:
                other = next(name for name in ORDERS if name != self._order)
                raise ValueError(f"params.m_order {self._order!r} puts centroids outside the stack: {found}. "
                                 f"{means}. {other!r} " + ("fits" if fits[other] else "does not fit either: the "
                                 "documents are not of these stacks (another view, sample or grid)"))
            return self._order
        fitting = [name for name, ok in fits.items() if ok]
        if len(fitting) == 1:
            return fitting[0]
        if not fitting:
            raise ValueError(f"the centroids do not lie inside the stack in either order of m: {found}. {means}. "
                             "The documents are not of these stacks; bind the stacks that were tracked (the "
                             "same view, sample and grid)")
        raise ValueError(f"both orders of m put every centroid inside the stack, so the files do not say which "
                         f"number is the row: {found}. Set params.m_order to one of {sorted(ORDERS)}: {means}. "
                         "Take it from a series of the same deposit whose stacks decide it (pages that are not "
                         "square, with centroids beyond the shorter side), or from the pixels: the nuclei are "
                         "bright where the order is right")

    def _paint(self, frame: Frame, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Paint plane k of a frame into `out`, which is zeros and stands at row y0 and column x0 of the plane. A
        voxel in reach of several points takes the nearest, measured between voxels, and the lower track of two
        equally near: each voxel is decided alone, so a region reads as the same voxels of the array."""
        pz, py, px, track = frame
        r = self._radius
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        near = np.flatnonzero((np.abs(pz - k) <= r) & (py >= y0 - r) & (py < y1 + r) & (px >= x0 - r) & (px < x1 + r))
        if not near.size or not out.size:
            return
        # the part of `out` that these points reach: the distances are kept for that part only, not for a plane
        top, left = max(int(py[near].min()) - r, y0), max(int(px[near].min()) - r, x0)
        bottom, right = min(int(py[near].max()) + r + 1, y1), min(int(px[near].max()) + r + 1, x1)
        if top >= bottom or left >= right:
            return
        part = out[top - y0:bottom - y0, left - x0:right - x0]
        best = np.full(part.shape, np.iinfo(np.int64).max, np.int64)    # squared distance to the voxel's point
        for i in near.tolist():                                          # tracks ascend: the lower track first
            dz, yc, xc = int(pz[i]) - k, int(py[i]), int(px[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, top), min(yc + reach + 1, bottom)
            xa, xb = max(xc - reach, left), min(xc + reach + 1, right)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - top, yb - top), slice(xa - left, xb - left)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            part[ys, xs][take] = track[i]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise KeyError(f"region names {unknown}, and the array's axes are {self.axes!r}")
        t = region.get("t", 0 if self.shape[0] == 1 else None)
        if isinstance(t, (bool, slice)) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a region names one frame: t takes an index 0..{self.shape[0] - 1}, got {t!r}")
        frame = self._load()[range(self.shape[0])[int(t)]]      # an index out of range raises, like numpy
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip("zyx", self.shape[1:])]
        shape = tuple(len(p) for p in picks if isinstance(p, range))
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for n, k in enumerate(planes):
            if whole:
                self._paint(frame, out[n], k, y0, x0)
            else:                                       # a stepped or reversed region: paint its box, then pick
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                self._paint(frame, box, k, y0, x0)
                out[n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    order = src.params.get("m_order")
    if order is not None and order not in ORDERS:
        raise ValueError(f"params.m_order {order!r}: it takes one of {sorted(ORDERS)} ('xyz': the centroid m is "
                         "column, row, plane; 'yxz': row, column, plane), or is left out where the stack's "
                         "bounds decide it")
    stacks, documents, tars = _sort_urls(io, src.urls)
    if not stacks or not (documents or tars):
        raise ValueError(f"the urls name {len(stacks)} TIFF stack(s), {len(documents)} document(s) and "
                         f"{len(tars)} tar archive(s) ({_cut([_name(u) for u in src.urls])}); {READS}: bind "
                         "both, the documents and the stacks the raw is bound with")
    numbered = _numbered(stacks)
    if not tars:
        _pair(numbered, documents)              # with a tar, once it is read: it has no directory
    grid, voxel_size_nm = _grid(io, numbered[0][1])
    return _Points(io, numbered, grid, voxel_size_nm, documents, tars, order, radius)
