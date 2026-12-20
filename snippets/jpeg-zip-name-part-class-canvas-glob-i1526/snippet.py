"""The class that each picture's member name states, as a label on the canvas planes of
jpeg-zip-grey-canvas-glob-krokicki-91: plane k holds the class id of picture k on the pixels picture k occupies,
and 0 around them.

Such a dataset is a zip of JPEG crops, one per object and not all of one size, whose only annotation is a class
written into each picture's path: at the start of its file name, or in the name of a folder somewhere above it
(Zenodo 20950985: `IMAGES.zip` with `IMAGES/Dataset_grapevine_1pollen1image/<class>_N<id>/<class>_VASSAL_N<id>_
..._bbox_<x>_<y>_<w>_<h>.jpg` and `IMAGES/Dataset_grapevine_1pollen4images/<class>_N<id>/<grain>/<grain>_z<k>.jpg`,
<class> being `wild` or `domesticated`). The pictures are read by jpeg-zip-grey-canvas-glob-krokicki-91, one per z
plane, each unchanged in the centre of a canvas (height, width) with fill around it. This snippet presents the
class on those planes, zyx uint8: the same members (`params.glob`, sorted by name as strings within a zip, the
zips in url order), kept by the same size params (`canvas`, `skip_larger`, `skip_fitting`, `count`), and the
rectangle picture k occupies, rows (H - h) // 2 to + h and columns (W - w) // 2 to + w, filled with the id
`params.classes` gives the picture's class. The fill around a picture is 0: it is no picture, so it has no class.

A picture's class is one part of its member name, `params.level`: 0 the file name without its ending, 1 the
folder that holds the picture, 2 the folder that holds that one, and so on up. With `params.separator` the part is
cut at that text and the class is one of the pieces, `params.field` (0, the first, unless given; -1 the last).

Open reads each zip's directory and the JPEG frame header (SOF) of every picture the glob matches, as the raw's
snippet does and over the same byte ranges. No pixel is decoded, and a read touches no file.
"""
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-zip-name-part-class-canvas-glob-i1526"
RAW = "jpeg-zip-grey-canvas-glob-krokicki-91"   # the snippet that reads the pictures on the same planes
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
MAX_ID = 255                # ids are uint8, and 0 is the fill around a picture
FEW = 20                    # a part or a piece with at most this many distinct values is listed with all of them
LISTED = 40                 # folders or classes listed in an error
EXAMPLES = 3                # pictures named in an error
CUT = 200                   # characters of a name shown in an error
SEPARATORS = ("_", "-", " ", ".")   # the separators an error tries, to offer the pieces of a part
FIELDS = 8                  # the pieces of a part, from its start, that an error looks at
OFFERED = 6                 # the pieces of one level that an error lists

Found = tuple[str, str, int, int]       # (the zip's url, member, height, width)


# ---- the pictures: the members of the zips, their order and their sizes (as jpeg-zip-grey-canvas-glob-krokicki-91)

class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the thousands of small reads that the headers of a zip's members take are answered from
    one read of the run they lie in; a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO) -> None:
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
        self._f.seek(start)
        self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


def _open_zip(url: str, io: IO) -> tuple[ZipFile, _Held]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        try:                    # a server that ignores Range says so at the first read, of the zip's directory
            f = _Held(io.open(url))
            return ZipFile(f), f    # zipfile needs seek, tell and read of its file, no more
        except NeedsFetch:
            f = _Held(open(io.fetch(url), "rb"))
            return ZipFile(f), f
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the urls are the zip that holds the pictures, as the paired "
                         f"raw ({RAW}) is bound with it") from e


def _show(text: str) -> str:
    """`text` as an error shows it: quoted, and cut when it is long."""
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _counts(values: list[str], limit: int = LISTED) -> str:
    """The distinct values with how often each occurs, as an error names them."""
    counts = Counter(values)
    return _more([f"{_show(v)} (x{counts[v]})" for v in sorted(counts)], limit)


def _holds(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files in each, by ending, and a first file. Where
    there are more than LISTED folders, the deepest are counted into their parents until the list is that short."""
    counts: dict[tuple[str, ...], tuple[Counter[str], str]] = {}    # folder -> (files by ending, the first file)
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            *folder, base = n.split("/")
            ext = "." + base.rpartition(".")[2] if "." in base else "(no ending)"
            counts.setdefault(tuple(folder), (Counter(), n))[0][ext] += 1
    merged: set[tuple[str, ...]] = set()
    while len(counts) > LISTED and max(map(len, counts)) > 1:
        depth = max(map(len, counts))
        for folder in sorted(f for f in counts if len(f) == depth):
            by_ext, first = counts.pop(folder)
            up = counts.setdefault(folder[:-1], (Counter(), first))
            up[0].update(by_ext)
            counts[folder[:-1]] = (up[0], min(up[1], first))
            merged.add(folder[:-1])
    lines = [f"{_show('/'.join(f) + '/') if f else '(top level)'} ("
             + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             + f"{', subfolders included' * (f in merged)}, e.g. {_show(first)})"
             for f, (by_ext, first) in sorted(counts.items())]
    return f"it holds {_more(lines, LISTED)}"


def _frame(head: bytes, name: str) -> tuple[int, int] | None:
    """(height, width) from a JPEG's frame header (SOFn), walking the segments before it; None when `head`, the
    start of the file, ends before the header does. Nothing is decoded. Its bit depth and its components are the
    raw's snippet's to judge."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:8]!r}); params.glob must match the pictures only, "
                         "as the paired raw's glob does")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[tuple[int, int]]:
    """(height, width) of each member, from the first HEAD bytes of its data (the whole member where the frame
    header lies later, behind an EXIF block or a colour profile). Members that lie close together in the zip are
    read in one piece: the runs the raw's snippet reads for the same members, so the two share what io has
    cached."""
    span = {id(i): 30 + len(i.filename.encode()) + SLACK + HEAD for i in infos}
    frames: dict[int, tuple[int, int]] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.hold(start, end)
        for info in order[k:j]:
            name = f"{url}::{info.filename}"
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                frame = _frame(member.read(HEAD), name)
            if frame is None and info.file_size > HEAD:
                frame = _frame(z.read(info), name)
            if frame is None:
                raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header (SOF)")
            frames[id(info)] = frame
        k = j
    f.drop()
    return [frames[id(i)] for i in infos]


def _sizes(found: list[Found]) -> str:
    """What the pictures offer a canvas: the range of their heights and widths."""
    hs, ws = [f[2] for f in found], [f[3] for f in found]
    return (f"the {len(found)} pictures are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide, so "
            f"the smallest canvas that holds them all is canvas: [{max(hs)}, {max(ws)}]")


# ---- the class of a picture: a part of its member name, or a piece of that part ----

def _part(member: str, level: int) -> str | None:
    """The part of a member name at `level`: 0 its file name without the ending (what follows the last '.'), 1 the
    folder that holds it, 2 the folder that holds that one; None where the name has no such part."""
    parts = member.split("/")
    if level >= len(parts):
        return None
    name = parts[-1 - level]
    return (name.rpartition(".")[0] or name) if level == 0 else name


def _piece(part: str | None, separator: str | None, field: int) -> str | None:
    """The class a part states: the part itself, or with a separator the piece `field` of the part cut at it
    (a part without the separator is one piece); None where there is no such piece or it is empty."""
    if part is None or separator is None:
        return part or None
    pieces = part.split(separator)
    return (pieces[field] or None) if -len(pieces) <= field < len(pieces) else None


def _level(level: int) -> str:
    return ("the file name without its ending" if level == 0 else "the folder that holds the picture" if level == 1
            else "the folder that holds that folder" if level == 2 else f"the folder {level - 1} above the "
            "picture's own")


def _offer(members: list[str]) -> str:
    """What the member names offer the class params: each level that every picture has with its distinct names
    (all of them where they are few), and the pieces of its names, cut at a usual separator, that take few
    values."""
    depth = min(m.count("/") for m in members) + 1
    lines: list[str] = []
    for level in range(depth):
        names = [_part(m, level) or "" for m in members]
        distinct = set(names)
        line = f"level {level} ({_level(level)}): {len(distinct)} distinct"
        line += f", {_counts(names, FEW)}" if len(distinct) <= FEW else f", e.g. {_show(min(distinct))}"
        cuts: list[str] = []
        for separator in SEPARATORS:
            if not any(separator in n for n in names):
                continue
            pieces = [n.split(separator) for n in names]
            for field in range(min(min(map(len, pieces)), FIELDS)):
                values = [p[field] for p in pieces]
                if 2 <= len(set(values)) <= FEW and len(set(values)) < len(distinct) and all(values):
                    cuts.append(f"separator {separator!r} field {field}: {_counts(values, FEW)}")
        if cuts:
            line += f"; its pieces of at most {FEW} values: {_more(cuts, OFFERED)}"
        lines.append(line)
    return (f"the {len(members)} pictures' member names (e.g. {_show(members[0])}) offer, as params.level: "
            + ". ".join(lines) + ". A level is a part of the member name; params.separator cuts it into pieces and "
            "params.field (0 unless given, -1 the last) chooses the piece that is the class")


def _class_names(members: list[str], level: object, separator: str | None, field: int) -> list[str]:
    """Each picture's class as its member name states it. Refused: a level that is none or that a picture's name
    does not have, and a picture whose part has no such piece or an empty one."""
    if not _whole(level, 0):
        raise ValueError(f"params.level is needed: which part of a picture's member name states its class, a "
                         f"whole number from 0 (got {level!r}); {_offer(members)}")
    assert isinstance(level, int)
    values = [_piece(_part(m, level), separator, field) for m in members]
    without = [m for m, v in zip(members, values) if v is None]
    if without:
        asked = f"level {level}" + (f", separator {separator!r}, field {field}" if separator is not None else "")
        raise ValueError(f"{len(without)} of the {len(members)} pictures have no class at params {asked}: their "
                         f"member names have no such part, or it is empty, e.g. "
                         f"{_more([_show(m) for m in without], EXAMPLES)}; {_offer(members)}")
    return [v for v in values if v is not None]


# ---- the label ----

def _whole(value: object, least: int = 1) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _ids(classes: object, values: list[str], members: list[str]) -> tuple[np.ndarray, dict[str, int]]:
    """Each picture's class id, and the mapping as it was read: what `classes` (class -> id) gives the picture's
    class. Refused: a mapping that is none of names to ids from 1 to MAX_ID, and one that leaves out a class."""
    counts = Counter(values)
    holds = f"the classes the pictures' names state are, each with its pictures: {_counts(values)}"
    if len(counts) > FEW:       # so many classes are more likely the wrong part of the name
        holds += f". If these are not classes, another part of the name is: {_offer(members)}"
    asked = (f"params.classes is needed: a mapping of each of these to its class id, a whole number from 1 to "
             f"{MAX_ID} (0 is the fill around a picture), e.g. {{wild: 1, domesticated: 2}}; quote a name that "
             "YAML would read as a number or as true or false")
    if not isinstance(classes, dict) or not classes:
        raise ValueError(f"{asked} (got {classes!r}); {holds}")
    ids: dict[str, int] = {}
    for name, number in classes.items():
        if not isinstance(name, (str, int)) or isinstance(name, bool) or not _whole(number) or number > MAX_ID:
            raise ValueError(f"params.classes: {name!r}: {number!r} is not a name with an id from 1 to {MAX_ID}; "
                             f"{asked}; {holds}")
        if str(name).strip() in ids:
            raise ValueError(f"params.classes names {str(name).strip()!r} twice (as text and as a number)")
        ids[str(name).strip()] = number
    unnamed = [f"{_show(v)} (x{counts[v]})" for v in sorted(counts) if v not in ids]
    if unnamed:
        raise ValueError(f"params.classes {ids} leaves out {len(unnamed)} of the classes: {_more(unnamed, LISTED)}. "
                         f"A picture whose class has no id would be 0, which says it is no picture; {holds}. Name "
                         "every one of these (a name no picture has is allowed and keeps its id)")
    return np.array([ids[v] for v in values], dtype=np.uint8), ids


class _ClassCanvas:
    """zyx uint8, one plane per picture: the class id of picture k on the pixels picture k occupies in the centre
    of its plane, 0 on the rest."""

    def __init__(self, pictures: list[Found], ids: np.ndarray, classes: dict[str, int],
                 canvas: tuple[int, int]) -> None:
        self.classes = classes                          # class name -> id, as the binding gives it
        self.members = [f"{url}::{member}" for url, member, _, _ in pictures]   # the picture of each z plane
        self.ids = ids                                  # the class id of each z plane's picture
        self._canvas = canvas
        self._h = np.array([p[2] for p in pictures])
        self._w = np.array([p[3] for p in pictures])
        self._top = (canvas[0] - self._h) // 2          # where the raw's snippet puts the picture: in the centre
        self._left = (canvas[1] - self._w) // 2
        self.axes: str = "zyx"                          # z is there for one picture too
        self.shape: tuple[int, ...] = (len(pictures), *canvas)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None      # a class has none, and the raw's snippet states none
        self.access: str = "chunk"                      # every size was read at open: a read touches no file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        ks, ys, xs = np.arange(self.shape[0])[z], np.arange(self._canvas[0])[y], np.arange(self._canvas[1])[x]
        k, rows, cols = np.atleast_1d(ks), np.atleast_1d(ys), np.atleast_1d(xs)     # IndexError as numpy raises it
        top, left = self._top[k][:, None], self._left[k][:, None]
        on_y = (rows[None, :] >= top) & (rows[None, :] < top + self._h[k][:, None])     # (planes, rows)
        on_x = (cols[None, :] >= left) & (cols[None, :] < left + self._w[k][:, None])   # (planes, columns)
        out = (on_y[:, :, None] & on_x[:, None, :]) * self.ids[k][:, None, None]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in (ks, ys, xs))]


def _size(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_whole(v) for v in value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, count = p.get("glob"), p.get("canvas"), p.get("count")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    separator, field = p.get("separator"), p.get("field", 0)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'IMAGES/set1/*/*.jpg', got {glob!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if separator is not None and (not isinstance(separator, str) or not separator):
        raise ValueError(f"params.separator must be the text that cuts a part of the member name into pieces, such "
                         f"as '_', got {separator!r}")
    if not isinstance(field, int) or isinstance(field, bool):
        raise ValueError(f"params.field must be a whole number (0 the first piece, -1 the last), got {field!r}")
    if "field" in p and separator is None:
        raise ValueError(f"params.field {field!r} chooses a piece of a part that params.separator cuts, and there "
                         "is no params.separator; without one the class is the whole part")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError(f"the urls match no zip; {NAME} takes the zip that holds the pictures, as the paired raw "
                         f"({RAW}) is bound with it")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    # the pictures, chosen and ordered as the raw's snippet does it
    found: list[Found] = []
    for url in urls:
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError(f"params.glob is needed: the member name pattern of the pictures, the glob the paired "
                             f"raw ({RAW}) is bound with, e.g. 'IMAGES/set1/*/*.jpg'; {url}: {_holds(z)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_holds(z)}")
        names = sorted(infos)
        frames = _frames(z, f, [infos[n] for n in names], url)
        found += [(url, n, h, w) for n, (h, w) in zip(names, frames)]

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [f for f in found if f[2] > skip_fitting[0] or f[3] > skip_fitting[1]]
        left = (f"; of the {len(found)} pictures the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is needed: [height, width] of every plane, the canvas the paired raw "
                         f"({RAW}) is bound with; {_sizes(rest)}{left}")
    H, W = canvas
    larger = [f for f in rest if f[2] > H or f[3] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. {larger[0][0]}::"
                         f"{larger[0][1]} ({larger[0][2]}x{larger[0][3]}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give the canvas the paired raw is bound with, and skip_larger: true if the raw "
                         "has it")
    chosen = [f for f in rest if f[2] <= H and f[3] <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} pictures (of {len(found)} the glob matches)")

    # the class of each picture of the array, from its member name
    members = [f[1] for f in chosen]
    ids, classes = _ids(p.get("classes"), _class_names(members, p.get("level"), separator, field), members)
    return _ClassCanvas(chosen, ids, classes, (H, W))
