"""8-bit RGB PNG pictures of many sizes and their colour-coded class labels, RGB PNGs too, in two folders of a
zip that lies inside another zip. The outer zip is staged whole with `io.fetch(<outer zip url>)` and everything
else is read from that local file. Two forms, for the raw array and the label array of one binding:

- without `params.mask`: the pictures, one per z plane, red, green and blue as the c axis (`zcyx`, uint8);
- with `params.mask: true`: the labels as class ids, one plane per picture (`zyx`, uint8). A pixel holds the
  position, counted from 1, of the colour in `params.colours` that its own colour is NEAREST to, or 0 where it is
  nearest to `params.background`. The colours of such labels are soft (a resampled or "enhanced" picture has
  blends along every edge and noise on the flat areas), so no pixel has to be a listed colour exactly.

The planes of both forms are the PAIRS: the pictures that have a label. A picture and its label have the same
key, which `params.key` takes from each file name (the names differ: `DZT_dj_037-71-new.png` and
`DZT_dj_037-88-new.png`), and the planes are ordered by key. Every label must have a picture; pictures without
a label are left out.

An array has one shape, so every plane is `params.canvas` (height, width): pixel (y, x) of a file is pixel
(y, x) of its plane, and the rest of the plane is 0. A label must have the height and width of its picture,
since that is what puts the two on the same pixels. `open_array` checks it on the headers of every pair and
raises with the pairs that differ; `params.skip` names the pairs to leave out. Nothing is turned or resampled.
"""
import re
import struct
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "png-soft-colour-class-labels-nested-zip-staged-canvas-i1324"
GLOB_CHARS = "*?["
PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29            # signature, IHDR length and type, and the 13 IHDR bytes
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
READ_KINDS = (2, 6)      # the files read: RGB, and RGB with an alpha that is opaque everywhere
MAX_CLASSES = 255        # ids are uint8 and 0 is the background
OFFER_MAX = 40           # folders listed in an error
NAMES_MAX = 6            # names listed in an error
# A label pixel is off the palette when it is farther than FAR from every listed colour (Euclidean distance in
# R, G, B). The blend along an edge between two listed colours is: it is up to half their distance from both
# (127 between [0, 0, 0] and [255, 0, 0], 220 between [255, 255, 0] and [0, 0, 255]). Such pixels lie in lines a
# few pixels wide. A square of PATCH x PATCH of them is an area, not an edge: a colour the binding does not list.
FAR = 96
PATCH = 17
SAMPLED = 6              # label files decoded for the error that offers params.colours
LEVELS = np.array([0, 64, 128, 191, 255])       # the grid that error rounds samples to

# The inner zip taken out of the outer one last, by (staged outer zip, member, CRC, size): the arrays of one job
# are members of the same inner zip, and each would otherwise inflate it again and hold its own copy.
_INNER: dict[tuple[str, str, int, int], bytes] = {}


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, inner zip member or None) of `<zip url>` or `<zip url>::<inner zip member>`; the "::" is looked
    for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0:
        return url, None
    inner = url[i + 2:]
    if not inner or "::" in inner or any(ch in inner for ch in GLOB_CHARS):
        raise ValueError(f"expected <zip url> or <outer zip url>::<inner zip member>, got {url!r}: the part after "
                         "'::' names one zip inside the outer zip, and the files inside it are chosen by "
                         "params.glob and params.partner, not by the url")
    return url[:i], inner


def _natural(key: str) -> list[int | str]:
    """Sort key under which digit runs compare as numbers: x_9 before x_10."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", key)]


def _some(names: list[str], limit: int = NAMES_MAX) -> str:
    """The first few of `names`, and how many there are when that is not all."""
    shown = ", ".join(repr(n) for n in names[:limit])
    return shown if len(names) <= limit else f"{shown}, ... ({len(names)} in all)"


def _rgb(colour: tuple[int, ...] | list[int]) -> str:
    return "[" + ", ".join(str(int(v)) for v in colour) + "]"


def _offer(files: list[str]) -> str:
    """What a zip holds, folder by folder: file counts by extension and the first names. An error's reader
    chooses a glob from it, since no tool can list a zip that is reached only by staging the one around it."""
    folders: dict[str, list[str]] = {}
    for name in files:
        folder, _, base = name.rpartition("/")
        folders.setdefault(folder + "/" if folder else "(top level)", []).append(base)
    lines = []
    for folder, bases in sorted(folders.items()):
        counts: dict[str, int] = {}
        for base in bases:
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            counts[ext] = counts.get(ext, 0) + 1
        some = ", ".join(repr(b) for b in sorted(bases, key=_natural)[:3])
        lines.append(f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(counts.items()))
                     + f" ({some}{', ...' if len(bases) > 3 else ''})")
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"it holds {len(files)} files:\n  " + "\n  ".join(lines[:OFFER_MAX] + more)


def _select(files: list[str], pattern: str, what: str, where: str) -> list[str]:
    """The zip's files that `pattern` names: a member name, or an fnmatch glob whose `*` also crosses `/`."""
    if any(ch in pattern for ch in GLOB_CHARS):
        matched = [n for n in files if fnmatchcase(n, pattern)]
    else:
        matched = [pattern] if pattern in files else []
    if not matched:
        hint = ""
        if any(n.lower().endswith(".zip") for n in files):
            hint = ("\nA zip inside this one is named in the url, <outer zip url>::<its member name>, and "
                    "params.glob then chooses among that zip's members")
        raise ValueError(f"{what} {pattern!r} matches no member of {where}; {_offer(files)}{hint}")
    return sorted(matched)


def _by_key(members: list[str], rx: re.Pattern[str] | None, what: str) -> dict[str, str]:
    """The members by their key: the capture groups of params.key matched against the whole base name (joined by
    "_" when there are several), or the base name without its extension. A name the key does not match raises,
    and so do two members with one key."""
    out: dict[str, str] = {}
    for name in members:
        base = name.rpartition("/")[2]
        if rx is None:
            key = base.rpartition(".")[0] or base
        else:
            m = rx.fullmatch(base)
            if m is None:
                raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of {what} "
                                 f"{name!r}; it is matched against the whole base name of every file that "
                                 "params.glob and params.partner name")
            key = "_".join(g or "" for g in m.groups())
        if key in out:
            raise ValueError(f"{what}s {out[key]!r} and {name!r} have the same key {key!r}; "
                             + ("params.key must tell the files of one folder apart" if rx is not None else
                                "without params.key the key is the base name without its extension, so a glob "
                                "over several folders needs a key"))
        out[key] = name
    return out


def _likest(name: str, others: list[str]) -> str:
    """The one of `others` whose base name shares the longest start with the base name of `name`: what an error
    shows beside a label without a picture, so that its reader sees how the two folders name one field."""
    base = name.rpartition("/")[2]

    def shared(other: str) -> int:
        n = 0
        for a, b in zip(base, other.rpartition("/")[2]):
            if a != b:
                break
            n += 1
        return n

    return max(sorted(others), key=shared)


def _open_zip(url: str, io: IO) -> tuple[zipfile.ZipFile, str]:
    """The zip the url names, and what an error calls it. The outer zip is staged whole (once per job, cached);
    an inner zip is read out of it into memory, since a deflated member cannot be opened in place."""
    outer_url, inner = _split(url)
    path = io.fetch(outer_url)
    outer = zipfile.ZipFile(path)
    if inner is None:
        return outer, f"the zip {outer_url}"
    try:
        files = [n for n in outer.namelist() if not n.endswith("/")]
        if inner not in files:
            raise ValueError(f"the url's member {inner!r} is not in the zip {outer_url}; {_offer(files)}")
        info = outer.getinfo(inner)
        key = (str(path), inner, info.CRC, info.file_size)
        data = _INNER.get(key)
        if data is None:
            _INNER.clear()                     # let go of another inner zip before this one is inflated
            data = outer.read(info)            # zipfile checks the member's CRC32
            _INNER[key] = data
    finally:
        outer.close()
    try:
        return zipfile.ZipFile(BytesIO(data)), f"the zip {inner!r} inside {outer_url}"
    except zipfile.BadZipFile:
        raise ValueError(f"the url's member {inner!r} of {outer_url} is not a zip: its first bytes are "
                         f"{data[:8]!r}; {_offer(files)}") from None


def _size(archive: zipfile.ZipFile, name: str) -> tuple[int, int]:
    """(height, width) of a member from its IHDR: the first bytes are inflated, no pixel is decoded. Raises on a
    file that is not an 8-bit RGB PNG."""
    with archive.open(name) as fh:
        head = fh.read(PNG_HEAD)
    if head[:8] != PNG:
        raise ValueError(f"{name!r} is not a PNG file: its first bytes are {head[:8]!r}; params.glob and "
                         "params.partner should name the PNG pictures and the PNG labels only")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name!r}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if depth != 8 or kind not in READ_KINDS:
        raise ValueError(f"{name!r}: a {depth}-bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "pictures and labels stored as 8-bit RGB (or RGB with an opaque alpha). A palette PNG's "
                         "ids are its stored indices and a grey PNG's are its values: other snippets read those")
    return height, width


def _decode(archive: zipfile.ZipFile, name: str, size: tuple[int, int]) -> np.ndarray:
    """A member decoded: (Y, X, 3) uint8, of the size its header gave. An alpha sample is left out where it is 255
    on every pixel, and raises otherwise."""
    data = archive.read(name)               # zipfile inflates the member and checks its CRC32
    try:
        a = np.asarray(imagecodecs.png_decode(data))
    except imagecodecs.PngError as e:
        raise ValueError(f"{name!r}: the PNG does not decode: {e}") from e
    # a fourth sample is the file's own alpha, or one the decoder makes for an RGB file that names a transparent
    # colour in a tRNS chunk
    if a.ndim != 3 or a.shape[:2] != size or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
        raise ValueError(f"{name!r}: an 8-bit RGB PNG of {size[0]} x {size[1]} decoded to {a.dtype} {a.shape}, "
                         "which is not what its header says")
    if a.shape[2] == 4:
        clear = a[..., 3] != 255
        if clear.any():
            raise ValueError(f"{name!r}: {int(clear.sum())} of its {clear.size} pixels are not opaque (alpha "
                             f"{int(a[..., 3][clear].min())}..{int(a[..., 3][clear].max())}). An alpha sample is "
                             "left out only where it is 255 on every pixel; this snippet does not read a "
                             "picture or a label kept as transparency")
        a = a[..., :3]
    return a


def _distances(a: np.ndarray, palette: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For (Y, X, 3) uint8 colours: (the row of `palette` nearest to each pixel, the squared distance to it).
    The nearest is by Euclidean distance in R, G, B; of two rows equally near, the earlier one."""
    best = np.full(a.shape[:2], np.iinfo(np.int32).max, np.int32)
    which = np.zeros(a.shape[:2], np.uint8)
    samples = [a[..., c].astype(np.int32) for c in range(3)]
    for k, colour in enumerate(palette):
        d = np.zeros(a.shape[:2], np.int32)
        for c in range(3):
            diff = samples[c] - int(colour[c])
            d += diff * diff
        nearer = d < best
        best[nearer] = d[nearer]
        which[nearer] = k
    return which, best


def _patch(far: np.ndarray) -> tuple[int, int] | None:
    """The top left corner of the first PATCH x PATCH square in which every pixel of the mask `far` is set, or
    None: whether pixels off the palette cover an area and not only lines."""
    if far.shape[0] < PATCH or far.shape[1] < PATCH or not far.any():
        return None
    total = np.zeros((far.shape[0] + 1, far.shape[1] + 1), np.int32)
    total[1:, 1:] = far.cumsum(axis=0, dtype=np.int32).cumsum(axis=1, dtype=np.int32)
    inside = total[PATCH:, PATCH:] - total[:-PATCH, PATCH:] - total[PATCH:, :-PATCH] + total[:-PATCH, :-PATCH]
    found = np.argwhere(inside == PATCH * PATCH)
    return (int(found[0][0]), int(found[0][1])) if len(found) else None


def _rounded(pixels: np.ndarray, most: int = 12) -> str:
    """The colours of (N, 3) pixels with each sample rounded to 0, 64, 128, 191 or 255, by their share, the most
    frequent first."""
    step = np.abs(np.arange(256)[:, None] - LEVELS).argmin(axis=1)       # a sample's nearest level
    codes = step[pixels[:, 0]] * 25 + step[pixels[:, 1]] * 5 + step[pixels[:, 2]]
    counts = np.bincount(codes, minlength=125)
    order = [int(k) for k in np.argsort(-counts, kind="stable") if counts[k]]
    named = ", ".join(f"{_rgb([LEVELS[k // 25], LEVELS[k // 5 % 5], LEVELS[k % 5]])} {counts[k] / len(codes):.2%}"
                      for k in order[:most])
    return named + (f", ... ({len(order)} such colours)" if len(order) > most else "")


class _Planes:
    """One pair per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one member is one plane: any region of it costs the member's inflate and decode
    voxel_size_nm = None        # the files state none (no pHYs chunk), and a PNG's pHYs is a print size
    dtype = np.dtype(np.uint8)
    axes: str
    shape: tuple[int, ...]

    def __init__(self, archive: zipfile.ZipFile, members: list[str], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int]):
        self._zip, self._members, self._sizes, self._canvas = archive, members, sizes, canvas
        self._last: tuple[int, np.ndarray] | None = None

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        self._zip.close()

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # let go of the plane held before the next one is built
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[idx].copy()    # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx uint8: picture k as R, G and B from the first row and column of plane k, and 0 beside it."""
    axes = "zcyx"

    def __init__(self, archive: zipfile.ZipFile, members: list[str], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int]):
        super().__init__(archive, members, sizes, canvas)
        self.shape = (len(members), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        a = _decode(self._zip, self._members[k], self._sizes[k])
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, :a.shape[0], :a.shape[1]] = np.moveaxis(a, 2, 0)
        return plane


class _Classes(_Planes):
    """zyx uint8: the class ids of label k from the first row and column of plane k, where its picture is."""
    axes = "zyx"

    def __init__(self, archive: zipfile.ZipFile, members: list[str], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int], palette: np.ndarray, ids: np.ndarray):
        super().__init__(archive, members, sizes, canvas)
        self.shape = (len(members), *canvas)
        self._palette, self._ids = palette, ids

    def _build(self, k: int) -> np.ndarray:
        name = self._members[k]
        a = _decode(self._zip, name, self._sizes[k])
        which, best = _distances(a, self._palette)
        far = best > FAR * FAR
        corner = _patch(far)
        if corner is not None:
            y, x = corner
            there = a[y:y + PATCH, x:x + PATCH].reshape(-1, 3)
            listed = ", ".join(_rgb(c) for c in self._palette)
            raise ValueError(
                f"{name!r}: the {PATCH} x {PATCH} pixels from row {y}, column {x} are all farther than {FAR} from "
                f"every colour the binding lists ({listed}); their median colour is "
                f"{_rgb(np.median(there, axis=0))}. {int(far.sum())} of the file's {far.size} pixels "
                f"({far.mean():.2%}) are that far, with these colours (samples rounded to 0, 64, 128, 191, 255): "
                f"{_rounded(a[far])}. An edge between two listed colours makes such pixels in a line a few "
                "pixels wide, not over an area: this is a colour the binding does not list. A colour that is a "
                "class is appended to params.colours (the ids already given keep their meaning); the colour of "
                "pixels that belong to no class is params.background, read as 0")
        plane = np.zeros(self._canvas, self.dtype)
        plane[:a.shape[0], :a.shape[1]] = self._ids[which]
        return plane


def _colour(colour: object, what: str) -> tuple[int, int, int]:
    if not (isinstance(colour, (list, tuple)) and len(colour) == 3
            and all(type(v) is int and 0 <= v <= 255 for v in colour)):
        raise ValueError(f"{what} must be [r, g, b] with integers 0..255, got {colour!r}")
    return colour[0], colour[1], colour[2]


def _palette(colours: object, background: object) -> tuple[np.ndarray, np.ndarray]:
    """(the listed colours as rows, the background first when there is one; the id of each row)."""
    if not isinstance(colours, (list, tuple)) or not 1 <= len(colours) <= MAX_CLASSES:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_CLASSES} [r, g, b] colours, the colour of "
                         f"class id 1 first, got {colours!r}")
    rows = [_colour(c, f"params.colours[{k}]") for k, c in enumerate(colours)]
    ids = list(range(1, len(rows) + 1))
    if len(set(rows)) != len(rows):
        twice = sorted({c for c in rows if rows.count(c) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(c) for c in twice))
    if background is not None:
        ground = _colour(background, "params.background")
        if ground in rows:
            raise ValueError(f"params.background {_rgb(ground)} is also params.colours[{rows.index(ground)}]; a "
                             "colour is a class or the background, not both")
        rows, ids = [ground] + rows, [0] + ids
    return np.array(rows, np.int32), np.array(ids, np.uint8)


def _colours_offer(archive: zipfile.ZipFile, members: list[str], sizes: list[tuple[int, int]]) -> str:
    """What a label binding without params.colours is told: the colours of a few label files, which are decoded
    for it, with their samples rounded so that soft colours gather."""
    step = max(1, len(members) // SAMPLED)
    chosen = list(range(0, len(members), step))[:SAMPLED]
    pixels = np.concatenate([_decode(archive, members[k], sizes[k]).reshape(-1, 3) for k in chosen])
    exact = len(np.unique(pixels[:, 0].astype(np.uint32) << 16 | pixels[:, 1].astype(np.uint32) << 8
                          | pixels[:, 2]))
    return ("params.colours is missing: the colours of the classes, a list of [r, g, b] of which the first is read "
            "as class id 1, the next as 2, and so on; params.background is the colour of the pixels that belong "
            "to no class, read as 0. A pixel takes the id of the listed colour it is nearest to, so the colours "
            "need not occur exactly. Which class a colour is, the record or the dataset's documents say. "
            f"{len(chosen)} of the {len(members)} labels ({_some([members[k] for k in chosen], 3)}) hold "
            f"{exact} different colours; with each sample rounded to 0, 64, 128, 191 or 255 their pixels are: "
            f"{_rounded(pixels, 16)}. The colours with a large share are the classes and the background; small "
            "shares between them are the blends along edges. A read raises on a label in which a colour that "
            f"is not listed covers an area ({PATCH} x {PATCH} pixels farther than {FAR} from every listed colour)")


def _measured(sizes: list[tuple[int, int]], names: list[str]) -> str:
    """What the pairs offer `canvas`: the largest height and the largest width, the sizes with their number of
    files, and the share that would be fill."""
    counts: dict[tuple[int, int], int] = {}
    for size in sizes:
        counts[size] = counts.get(size, 0) + 1
    tall, wide = max(range(len(sizes)), key=lambda k: sizes[k][0]), max(range(len(sizes)), key=lambda k: sizes[k][1])
    height, width = sizes[tall][0], sizes[wide][1]
    most = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    listed = ", ".join(f"[{h}, {w}]: {n}" for (h, w), n in most[:12])
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * height * width)
    return (f"the {len(sizes)} pairs are {min(s[0] for s in sizes)} to {height} high and "
            f"{min(s[1] for s in sizes)} to {width} wide, in {len(counts)} sizes ([height, width] with the number "
            f"of pairs: {listed}{', ...' if len(counts) > 12 else ''}); the highest is {names[tall]!r}, the widest "
            f"{names[wide]!r}, so the canvas that holds them all is [{height}, {width}], of which {fill:.0%} would "
            "be fill")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _params(params: dict) -> tuple[str, str, re.Pattern[str] | None, bool, tuple[int, int] | None, list[str]]:
    """The params that both forms take, checked: (glob, partner, key, mask, canvas, skip)."""
    glob, partner, key = (params.get(k) for k in ("glob", "partner", "key"))
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the member names of the zip the url "
                         "names, for the files of THIS array: the pictures' folder in the raw array "
                         "('data_aug/*.png'), the labels' folder in the label array ('label_aug/*.png'); got "
                         f"{glob!r}. A glob that matches nothing raises with the zip's folders, file counts and "
                         "first names")
    if not isinstance(partner, str) or not partner:
        raise ValueError("params.partner is required: the pattern of the files this array is paired with, in the "
                         "same zip: the labels' folder in the raw array, the pictures' folder in the label "
                         f"array (with mask: true); got {partner!r}. The planes of both arrays are the pictures "
                         "that have a label")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a non-empty string, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    mask = params.get("mask")
    if mask is not None and not isinstance(mask, bool):
        raise ValueError(f"params.mask must be true or false, got {mask!r}")
    canvas = params.get("canvas")
    if canvas is not None:
        if not (isinstance(canvas, (list, tuple)) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
            raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
        canvas = (canvas[0], canvas[1])
    skip = params.get("skip")
    if skip is None:
        skip = []
    if not isinstance(skip, (list, tuple)) or not all(isinstance(s, str) and s for s in skip) \
            or len(set(skip)) != len(skip):
        raise ValueError(f"params.skip must be a list of different keys (strings), the pairs to leave out, got "
                         f"{skip!r}")
    return glob, partner, rx, bool(mask), canvas, list(skip)


def open_array(src: Source, io: IO) -> Array:
    glob, partner, rx, mask, canvas, skip = _params(src.params)
    colours, background = src.params.get("colours"), src.params.get("background")
    if not mask and (colours is not None or background is not None):
        raise ValueError("params.colours and params.background belong to the label form, which mask: true "
                         "selects (params.glob then names the label files and params.partner the pictures). "
                         "Without mask the array is the pictures, zcyx")
    palette, ids = _palette(colours, background) if colours else (None, None)
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, <outer zip url>::<inner zip member> or <zip url>, and chooses the "
                         f"files in that zip with params.glob and params.partner; got {len(src.urls)} urls")
    archive, where = _open_zip(src.urls[0], io)
    try:
        files = [n for n in archive.namelist() if not n.endswith("/")]
        mine = _by_key(_select(files, glob, "params.glob", where), rx, "member")
        theirs = _by_key(_select(files, partner, "params.partner", where), rx, "params.partner file")
        both = sorted(set(mine.values()) & set(theirs.values()))
        if both:
            raise ValueError(f"params.glob {glob!r} and params.partner {partner!r} name the same files "
                             f"({_some(both)}); one names the pictures and the other their labels, each "
                             "anchored at its folder")
        pictures, labels = (theirs, mine) if mask else (mine, theirs)
        alone = [labels[k] for k in sorted(set(labels) - set(pictures), key=_natural)]
        if alone:
            raise ValueError(
                f"{len(alone)} of the {len(labels)} labels params.{'glob' if mask else 'partner'} names have no "
                f"picture with their key: {_some(alone)}; of the {len(pictures)} pictures, the one whose name "
                f"starts most like the first of these is {_likest(alone[0], list(pictures.values()))!r}. Keys are "
                + (f"the groups of params.key {rx.pattern!r}" if rx is not None else
                   "base names without extension; params.key pairs names that differ")
                + ". If the two folders are the other way round, mask: true goes with the labels' glob")
        keys = sorted(labels, key=_natural)             # every label has a picture, and there is at least one
        unknown = [k for k in skip if k not in labels]
        if unknown:
            raise ValueError(f"params.skip names {_some(unknown)}, which is the key of no pair; the {len(keys)} "
                             f"pairs have the keys {_some(keys, 8)}"
                             + (f" (the groups of params.key {rx.pattern!r})" if rx is not None else
                                " (base names without extension)"))
        size_of = {k: (_size(archive, pictures[k]), _size(archive, labels[k])) for k in keys}   # headers only
        differ = [k for k in keys if size_of[k][0] != size_of[k][1]]
        unnamed = [k for k in differ if k not in skip]
        if unnamed:
            lines = "\n  ".join(
                f"{k!r}: picture {pictures[k]!r} {list(size_of[k][0])}, label {labels[k]!r} {list(size_of[k][1])}"
                + (" (height and width swapped: one of the two is turned by 90 degrees)"
                   if size_of[k][0] == size_of[k][1][::-1] else "") for k in unnamed)
            raise ValueError(
                f"{len(unnamed)} of the {len(keys)} pairs have a label whose [height, width] is not its "
                f"picture's:\n  {lines}\nA label is put where its picture is, pixel for pixel, and this snippet "
                "turns and resamples nothing (the files do not say which way one is turned). Leave these pairs "
                f"out with params.skip: {sorted(set(skip) | set(differ), key=_natural)!r}, the same in the raw "
                "array and in the label array")
        keys = [k for k in keys if k not in skip]
        if not keys:
            raise ValueError(f"params.skip leaves out every one of the {len(labels)} pairs")
        members = [mine[k] for k in keys]
        sizes = [size_of[k][0] for k in keys]
        if mask and palette is None:
            raise ValueError(_colours_offer(archive, members, sizes))
        if canvas is None:
            raise ValueError(f"params.canvas is missing: {_measured(sizes, members)}. Give that as params.canvas, "
                             "the same to the raw array and to the label array")
        large = [f"{name!r} {list(size)}" for name, size in zip(members, sizes)
                 if size[0] > canvas[0] or size[1] > canvas[1]]
        if large:
            raise ValueError(f"params.canvas {list(canvas)} is smaller than {len(large)} of the {len(members)} "
                             f"files: {', '.join(large[:NAMES_MAX])}{', ...' if len(large) > NAMES_MAX else ''}. "
                             f"Nothing is cropped: {_measured(sizes, members)}")
        if mask:
            return _Classes(archive, members, sizes, canvas, palette, ids)
        return _Pictures(archive, members, sizes, canvas)
    except BaseException:
        archive.close()
        raise
