"""A time-lapse kept as one grey image file per frame and channel in a zip, each file named with the time elapsed
since the first scan (`VID193_A5_4_01d06h00m.png`: 1 day 6 hours 0 minutes, as an IncuCyte exports its scans) and
lying in a folder per channel (`phase_contrast/`, `GFP_calibrated/`, `mCherry_calibrated/`, the same file names in
each), as ONE array with a t and a c axis (tcyx), and the Pascal VOC boxes of its frames (one XML per frame, named
like its image) rasterised on the same frames (tyx).

The one url names the zip. `params.images` is a member pattern for the frames of one video, with `{channel}` in
place of the folder that names the channel; `params.channels` lists the folders in c order. `params.annotations`
is the pattern for the video's XMLs. Frame i is the file with the i-th shortest elapsed time, read from the name
as a time (days, hours and minutes), never from the zip's member order or the names as text; channel j of frame i
is the file of that time in the j-th folder. A pattern without `{channel}` is one channel, read as tyx. Without
`params.boxes` the array is the images (PNG, or the first page of a TIFF); with it the array is the boxes, filled
with an object number (`instance`) or a class id (`semantic`).

`open_array` reads the zip's directory and, for images, the first frame's file of each channel (its header is
parsed, no pixel is decoded); for boxes, every matched XML. `read` takes the files of the frame and the channels
it is asked for.
"""
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, BytesIO, RawIOBase
from typing import NamedTuple
from xml.etree import ElementTree
from zipfile import ZipFile

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 40              # series, names or times listed in an error before it is cut
SHOWN_CLASSES = 300     # class names: the binding copies them from the error, so they are not cut early
# the time since the first scan, as the names give it: <days>d<hours>h<minutes>m, set off from the rest of the name
STAMP = re.compile(r"(?<![0-9A-Za-z])([0-9]+)d([0-9]+)h([0-9]+)m(?![0-9A-Za-z])")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26           # the signature, the IHDR chunk's length and type, and its fields up to the colour type
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

Region = dict[str, int | slice]
# class name; xmin, ymin, xmax, ymax cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, int]


class _Kind(NamedTuple):
    """What a frame's file holds."""
    form: str                   # PNG or TIFF
    height: int
    width: int
    dtype: np.dtype             # native byte order

    def offer(self) -> str:
        return f"a {self.dtype.name} {self.height}x{self.width} (height x width) {self.form}"


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    deflated inner zip, a server without Range)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url))
    # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
    return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _stem(name: str) -> str:
    """A member's file name without its folder and extension."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _stamp(name: str) -> tuple[int, str] | None:
    """(minutes since the first scan, the member's name with that time written `*`), from the last
    <days>d<hours>h<minutes>m of the file name; None for a name without one. The second is the pattern that
    matches the frames of the file's video and no other."""
    folder, slash, base = name.rpartition("/")
    found = list(STAMP.finditer(base))
    if not found:
        return None
    last = found[-1]
    days, hours, minutes = (int(g) for g in last.groups())
    literal = re.compile(r"([*?\[])")       # a glob character of the name itself, matched as itself
    series = (literal.sub(r"[\1]", folder + slash + base[:last.start()]) + "*"
              + literal.sub(r"[\1]", base[last.end():]))
    return (days * 24 + hours) * 60 + minutes, series


def _time(minutes: int) -> str:
    """Elapsed minutes as the names write them: 01d06h00m."""
    return f"{minutes // 1440:02d}d{minutes // 60 % 24:02d}h{minutes % 60:02d}m"


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


PLACEHOLDER = "{channel}"   # in params.images, where the folder names of a video's channels differ
GLOB = re.compile(r"([*?\[])")
UNGLOB = re.compile(r"\[([*?\[])\]")


def _literal(text: str) -> str:
    """`text` as a pattern that matches itself and nothing else."""
    return GLOB.sub(r"[\1]", text)


def _span(times: list[int]) -> str:
    return f"{len(times)} frames, {_time(min(times))}..{_time(max(times))}"


def _offers(names: list[str]) -> str:
    """What the zip holds, as params a binding can use: one pattern per video (the files that differ in their
    elapsed time only), with its frame count and the times it spans. Videos whose patterns differ in one folder
    name only are the channels of one video: they are offered as one pattern, with `{channel}` in that folder's
    place, and the folder names it stands for."""
    series: dict[str, list[int]] = {}
    plain = 0
    for name in names:
        stamp = _stamp(name)
        if stamp is None:
            plain += 1
        else:
            series.setdefault(stamp[1], []).append(stamp[0])
    # each way to leave one folder out of a pattern, and the patterns that are alike but for that folder
    alike: dict[tuple[int, str], list[str]] = {}
    for pattern in series:
        parts = pattern.split("/")
        for i in range(len(parts) - 1):
            alike.setdefault((i, "/".join(parts[:i] + [PLACEHOLDER] + parts[i + 1:])), []).append(pattern)
    shown: list[str] = []
    joined: set[str] = set()
    # the largest sets first, and of equal ones that of the folder nearest the files
    for (i, pattern), group in sorted(alike.items(), key=lambda kv: (-len(kv[1]), -kv[0][0], kv[0][1])):
        if len(group) < 2 or joined.intersection(group):
            continue
        joined.update(group)
        folders = [(UNGLOB.sub(r"\1", p.split("/")[i]), _span(series[p])) for p in sorted(group)]
        spans = {span for _, span in folders}
        shown.append(f"'{pattern}' with channels {[folder for folder, _ in folders]} ("
                     + (f"{folders[0][1]} each" if len(spans) == 1
                        else ", ".join(f"{folder}: {span}" for folder, span in folders)) + ")")
    shown += [f"'{pattern}' ({_span(times)})" for pattern, times in series.items() if pattern not in joined]
    return ((_cut(sorted(shown)) or "no file named with an elapsed time (<days>d<hours>h<minutes>m)")
            + (f"; and {plain} files without an elapsed time in their name" if plain else ""))


def _pick(names: list[str], pattern: str, param: str, url: str) -> dict[int, str]:
    """{elapsed minutes: member} of the files `pattern` matches, in time order. `param` says in an error which
    param the pattern is. A pattern that matches nothing, a file without an elapsed time, files of several videos
    and two files of one time raise, naming what the zip holds."""
    matched = sorted(n for n in names if fnmatchcase(n, pattern))
    if not matched:
        raise ValueError(f"{param} matches no member of {url}, which holds: {_offers(names)}")
    stamps = [_stamp(n) for n in matched]
    plain = [n for n, s in zip(matched, stamps) if s is None]
    if plain:
        raise ValueError(f"{param} matches {len(plain)} files whose name holds no elapsed time "
                         f"(<days>d<hours>h<minutes>m, e.g. 01d06h00m): {_cut(plain, 8)}. The frames are ordered "
                         f"by that time and by nothing else. {url} holds: {_offers(names)}")
    videos = Counter(s[1] for s in stamps if s is not None)
    if len(videos) > 1:
        raise ValueError(f"{param} matches the files of {len(videos)} videos: "
                         + _cut([f"'{v}' ({n} frames)" for v, n in sorted(videos.items())])
                         + ". One array is one video: files that differ in their elapsed time only (and, with "
                         f"{PLACEHOLDER}, in their channel's folder). {url} holds: {_offers(names)}")
    frames: dict[int, str] = {}
    for name, stamp in zip(matched, stamps):
        other = frames.setdefault(stamp[0], name)
        if other != name:
            raise ValueError(f"{param}: {other} and {name} are both the frame at {_time(stamp[0])}; a frame is "
                             "one file")
    return dict(sorted(frames.items()))


def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {text!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Box]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order. A box is cut
    to the image: its part beyond an edge is no pixel of the file. One that keeps no pixel raises. <filename>,
    <folder> and <depth> are not read."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{name}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    ny, nx = _whole(size, "height", name), _whole(size, "width", name)
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{name}: <size> {nx}x{ny} (width x height) is not an image size")
    boxes: list[Box] = []
    for obj in root.findall("object"):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(boxes) + 1} has no <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_whole(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        cut = (max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny))
        if cut[0] >= cut[2] or cut[1] >= cut[3]:
            raise ValueError(f"{name}: box {len(boxes) + 1} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) is empty or "
                             f"lies outside the {nx}x{ny} (width x height) image")
        boxes.append((label, *cut, (x1 - x0) * (y1 - y0)))
    return (ny, nx), boxes


def _png_kind(data: bytes, name: str) -> _Kind:
    """What a PNG's IHDR, its first chunk, says; nothing is decoded. Anything but 8- or 16-bit grey raises,
    saying what the file is."""
    if len(data) < PNG_HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    nx, ny = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    depth, colour = data[24], data[25]
    if colour != 0 or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth}-bit {COLOUR_TYPES.get(colour, f'colour type {colour}')} PNG; this "
                         "snippet reads 8- and 16-bit grey PNG frames (no RGB, palette or alpha, no 1-, 2- or "
                         "4-bit samples)")
    return _Kind("PNG", ny, nx, np.dtype("uint8" if depth == 8 else "uint16"))


def _tiff_kind(tif: tifffile.TiffFile, name: str) -> _Kind:
    """What the first page of a TIFF frame holds. The frame is that page; the pages after it must hold one pixel
    each (an IncuCyte TIFF ends in a 1x1 page), so a file that is a stack raises."""
    page = tif.pages[0]
    dtype = np.dtype(page.dtype).newbyteorder("=") if page.dtype is not None else None
    if (dtype is None or dtype.kind not in "uif" or page.samplesperpixel != 1 or int(page.photometric) != 1
            or len(page.shape) != 2):
        raise ValueError(f"{name}: page 0 is {page.dtype} {tuple(page.shape)}, {page.samplesperpixel} samples per "
                         f"pixel, photometric {page.photometric!r}; this snippet reads grey frames of whole or "
                         "real numbers whose 0 is black (MINISBLACK), as stored")
    extra = [tuple(p.shape) for p in tif.pages[1:]]
    if any(int(np.prod(shape)) != 1 for shape in extra):
        raise ValueError(f"{name}: a TIFF of {len(extra) + 1} pages, {tuple(page.shape)} and then "
                         f"{_cut([str(s) for s in extra], 8)}; this snippet reads a frame per file, its first "
                         "page, and passes over 1x1 pages after it (an IncuCyte TIFF ends in one). A file that "
                         "is a stack is another snippet's")
    return _Kind("TIFF", page.imagelength, page.imagewidth, dtype)


def _tiff_box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a grey page: only the strips or tiles that meet the box are decoded."""
    out = np.zeros((y1 - y0, x1 - x0), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, 1)
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
    return out


class _Series:
    """One (Y, X) plane per frame (tyx), or per frame and channel (tcyx)."""
    access = "plane"            # any y/x region of a plane costs its whole file (a deflated member, a PNG)
    voxel_size_nm = None        # the files state none: no PNG chunk, a TIFF's 72 dpi print density, no XML field

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def _box(self, k: int, c: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        *lead, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((*(len(a) for a in lead), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for at in np.ndindex(*out.shape[:-2]):
                k = int(lead[0][at[0]])
                c = int(lead[1][at[1]]) if len(lead) > 1 else 0
                out[at] = self._box(k, c, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


class _Images(_Series):
    """The frames' image files, in time order; `members[c][k]` is the file of channel c at frame k."""

    def __init__(self, zf: ZipFile, url: str, members: list[list[str]], channels: list[str] | None):
        self._zip, self._url, self._members = zf, url, members
        # per channel, the last frame read: a PNG decoded, a TIFF open on its bytes
        self._held: dict[int, tuple[int, np.ndarray | tifffile.TiffFile]] = {}
        self._first: _Kind | None = None
        kinds = [self._load(0, c, decode=False) for c in range(len(members))]
        if len(set(kinds)) > 1:
            raise ValueError(f"the channels of {url} hold files of different kinds: "
                             + ", ".join(f"{name!r} {kind.offer()}" for name, kind in zip(channels or [], kinds))
                             + ". The channels of one array are of one format, size and dtype, read as stored. "
                             "Read channels that differ as arrays of their own: params.channels with those "
                             f"that agree, or params.images with the folder written out, without {PLACEHOLDER}")
        self._first = kinds[0]
        plane = (self._first.height, self._first.width)
        self.axes = "tyx" if channels is None else "tcyx"
        self.shape = (len(members[0]), *plane) if channels is None else (len(members[0]), len(members), *plane)
        self.dtype = self._first.dtype

    def _name(self, k: int, c: int) -> str:
        return f"{self._url}::{self._members[c][k]}"

    def _load(self, k: int, c: int, decode: bool = True) -> _Kind:
        """Read the file of frame k in channel c, check it against the first frame's and keep it as that
        channel's last frame read (a PNG is decoded only when `decode`)."""
        name = self._name(k, c)
        data = self._zip.read(self._members[c][k])  # zipfile inflates the member and checks its CRC
        held: np.ndarray | tifffile.TiffFile | None = None
        if data[:8] == PNG_MAGIC:
            kind = _png_kind(data, name)
        elif data[:4] in TIFF_MAGIC:
            try:
                held = tifffile.TiffFile(BytesIO(data))
            except tifffile.TiffFileError as e:
                raise ValueError(f"{name} is not a TIFF file ({e})") from None
            kind = _tiff_kind(held, name)
        else:
            raise ValueError(f"{name} is neither a PNG nor a TIFF (it starts {data[:8]!r}); params.images must "
                             "match the frames' image files only")
        first = self._first
        if first is not None and kind != first:
            raise ValueError(f"{name} is {kind.offer()} and the first frame {self._name(0, 0)} is "
                             f"{first.offer()}: the frames of one video are of one format, size and dtype")
        if held is None and decode:
            held = np.asarray(imagecodecs.png_decode(data))
            if held.dtype != kind.dtype or held.shape != (kind.height, kind.width):
                # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
                raise ValueError(f"{name}: decoded as {held.dtype} {held.shape}, not the {kind.dtype} "
                                 f"{(kind.height, kind.width)} its header announces (a transparency chunk?); "
                                 "this snippet reads plain grey PNGs only")
        # the channels of one frame are kept together; another frame's are let go
        self._held = {ch: kept for ch, kept in self._held.items() if kept[0] == k and ch != c}
        if held is not None:
            self._held[c] = (k, held)
        return kind

    def _box(self, k: int, c: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        if c not in self._held or self._held[c][0] != k:
            self._load(k, c)
        held = self._held[c][1]
        if isinstance(held, np.ndarray):
            return held[y0:y1, x0:x1]
        return _tiff_box(held.pages[0], y0, y1, x0, x1)


class _Boxes(_Series):
    """The boxes of each frame's XML painted on its plane: tyx, uint16, 0 where no box is."""
    axes = "tyx"                # also for one frame; the boxes of a frame are those of all its channels

    def __init__(self, boxes: list[list[Box]], size: tuple[int, int], mode: str, classes: list[str]):
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self._last: tuple[int, np.ndarray] | None = None
        self.shape = (len(boxes), *size)
        self.dtype = np.dtype("uint16")

    def _box(self, k: int, c: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the area the XML gives, before
        the cut to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the
        later box on top. instance: 1-based object number in the frame's file; semantic: 1-based index of the
        object's name in `classes`."""
        if self._last is None or self._last[0] != k:
            plane = np.zeros(self.shape[1:], self.dtype)
            boxes = self._boxes[k]
            for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][5]):
                label, bx0, by0, bx1, by1, _ = boxes[i]
                plane[by0:by1, bx0:bx1] = i + 1 if self._mode == "instance" else self._ids[label]
            self._last = (k, plane)
        return self._last[1][y0:y1, x0:x1]


def _names(value: object) -> bool:
    """Whether a param is a list of distinct, non-empty strings."""
    return (isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)
            and len(set(value)) == len(value))


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, count, gaps = params.get("boxes"), params.get("classes"), params.get("count"), params.get("gaps")
    pattern, channels = params.get("images"), params.get("channels")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the frames and their XMLs (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.annotations")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of frames, a positive whole number, got {count!r}")
    if gaps not in (None, False, True):
        raise ValueError(f"params.gaps must be true or false, got {gaps!r}")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/") and not _sidecar(n)]
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.images is required: an fnmatch pattern over the zip's member names for the image "
                         "files (PNG or TIFF, one per frame) of ONE video, e.g. 'folder/VID1_A1_1_*.png'; where "
                         f"the video has a folder per channel, with {PLACEHOLDER} in place of that folder's name "
                         f"and params.channels, the folders in c order. {url} holds: {_offers(names)}")
    if PLACEHOLDER in pattern:
        if pattern.count(PLACEHOLDER) > 1 or PLACEHOLDER in pattern.rpartition("/")[2]:
            raise ValueError(f"params.images {pattern!r}: {PLACEHOLDER} stands once, for a folder name or a part "
                             "of one, never in the file name: the files of a frame's channels have one name. "
                             f"{url} holds: {_offers(names)}")
        if not _names(channels) or any("/" in c for c in channels):
            raise ValueError(f"params.channels is required with {PLACEHOLDER} in params.images: what it stands "
                             "for in each channel's folder, a list of distinct names in c order, got "
                             f"{channels!r}. {url} holds: {_offers(names)}")
        per = [_pick(names, pattern.replace(PLACEHOLDER, _literal(c)),
                     f"params.images {pattern!r} with {PLACEHOLDER} = {c!r}", url) for c in channels]
    elif channels is not None:
        raise ValueError(f"params.channels {channels!r} is given, but params.images {pattern!r} has no "
                         f"{PLACEHOLDER} for them to stand in; write it in place of the channel's folder name, "
                         f"or drop channels for an array of one channel (tyx). {url} holds: {_offers(names)}")
    else:
        per = [_pick(names, pattern, f"params.images {pattern!r}", url)]
    # a frame is the files of one time and one name, one in each channel's folder
    images = per[0]
    for channel, frames in zip((channels or [])[1:], per[1:]):
        here, there = sorted(set(images) - set(frames)), sorted(set(frames) - set(images))
        if here or there:
            raise ValueError(f"{url}: channels {channels[0]!r} and {channel!r} do not hold the same frames: "
                             f"{len(here)} of the {len(images)} times of {channels[0]!r} are not in {channel!r} "
                             f"(at {_cut([_time(t) for t in here]) or 'no time'}) and {len(there)} of the "
                             f"{len(frames)} of {channel!r} are not in {channels[0]!r} (at "
                             f"{_cut([_time(t) for t in there]) or 'no time'}). Channel j of frame i is the file "
                             "of frame i's time in the j-th folder, so every channel must hold every frame. The "
                             f"zip holds: {_offers(names)}")
        unlike = [f"{images[t]} / {frames[t]}" for t in images if _stem(images[t]) != _stem(frames[t])]
        if unlike:
            raise ValueError(f"{url}: {len(unlike)} of the {len(images)} frames have another file name in "
                             f"channel {channel!r} than in {channels[0]!r}: {_cut(unlike, 4)}. The channels of a "
                             f"video hold the same file names; the folders name different videos. The zip "
                             f"holds: {_offers(names)}")
    xmls: dict[int, str] | None = None
    if mode is not None or params.get("annotations") is not None:
        wanted = params.get("annotations")
        if not isinstance(wanted, str) or not wanted:
            raise ValueError("params.annotations is required with params.boxes: an fnmatch pattern over the "
                             "zip's member names for the Pascal VOC XMLs of the video (one per frame and named "
                             f"like its image, e.g. 'folder/VID1_A1_1_*.xml'). {url} holds: {_offers(names)}")
        xmls = _pick(names, wanted, f"params.annotations {wanted!r}", url)
        # an XML belongs to the image of its time and its name: the same times on both sides, and the same names
        lone_images, lone_xmls = sorted(set(images) - set(xmls)), sorted(set(xmls) - set(images))
        if lone_images or lone_xmls:
            raise ValueError(f"{url}: params.images and params.annotations do not hold the same frames: "
                             f"{len(lone_images)} of {len(images)} images have no XML (at "
                             f"{_cut([_time(t) for t in lone_images]) or 'no time'}) and {len(lone_xmls)} of "
                             f"{len(xmls)} XMLs have no image (at {_cut([_time(t) for t in lone_xmls]) or 'no time'}"
                             "). Frame i of the boxes is frame i of the images, so both patterns must match the "
                             f"same frames. The zip holds: {_offers(names)}")
        unlike = [f"{images[t]} / {xmls[t]}" for t in images if _stem(images[t]) != _stem(xmls[t])]
        if unlike:
            raise ValueError(f"{url}: {len(unlike)} of the {len(images)} frames pair an image with an XML of "
                             f"another name: {_cut(unlike, 4)}. An XML belongs to the image of its file name "
                             "(without folder and extension); the two patterns name different videos. The zip "
                             f"holds: {_offers(names)}")
    times = list(images)
    if count is not None and len(times) != count:
        raise ValueError(f"params.images {pattern!r} matches {len(times)} frames "
                         f"({_time(times[0])}..{_time(times[-1])}), not params.count {count}: the zip changed, or "
                         "the binding is wrong")
    steps = {b - a for a, b in zip(times, times[1:])}
    if len(steps) > 1 and not gaps:
        step = min(steps)
        after = [_time(a) for a, b in zip(times, times[1:]) if b - a != step]
        raise ValueError(f"the {len(times)} frames ({_time(times[0])}..{_time(times[-1])}) are not evenly spaced: "
                         f"the shortest interval is {step} minutes, but the frame after {_cut(after, 8)} comes "
                         "later than that, so a frame is missing there. Set params.gaps true (in every array of "
                         "this video) to present the frames there are, in time order")
    if mode is None:
        return _Images(zf, url, [list(frames.values()) for frames in per], channels)
    # every XML, in the order the zip stores them (a run of small members is a few blocks read once)
    parsed: dict[int, tuple[tuple[int, int], list[Box]]] = {}
    for t in sorted(times, key=lambda t: zf.getinfo(xmls[t]).header_offset):
        parsed[t] = _voc(zf.read(xmls[t]), f"{url}::{xmls[t]}")
    sizes = Counter(parsed[t][0] for t in times)
    if len(sizes) > 1:
        raise ValueError(f"the XMLs matched by {params.get('annotations')!r} state {len(sizes)} image sizes "
                         "(<size> height x width, with their file counts): "
                         + _cut([f"{ny}x{nx} ({n})" for (ny, nx), n in sorted(sizes.items())])
                         + "; the frames of one video have one size")
    boxes = [parsed[t][1] for t in times]
    every = Counter(label for file in boxes for label, *_ in file)
    offer = (f"The XMLs matched by {params.get('annotations')!r} use, with their object counts: "
             + (_cut([f"{label!r} ({n})" for label, n in sorted(every.items())], SHOWN_CLASSES) or "no object"))
    if not _names(classes):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. {offer}")
    unknown = [label for label in sorted(every) if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs of this array use. {offer}")
    most = max(range(len(boxes)), key=lambda k: len(boxes[k]))
    if len(boxes[most]) > 65535 or len(classes) > 65535:
        raise ValueError(f"{url}::{xmls[times[most]]}: {len(boxes[most])} objects in one file, or {len(classes)} "
                         "classes, exceed uint16 ids")
    return _Boxes(boxes, next(iter(sizes)), mode, classes)
