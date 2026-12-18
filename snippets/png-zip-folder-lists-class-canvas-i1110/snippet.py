"""Grey PNG frames of the folders that text lists name, all members of one zip, one frame per z plane, and the
class of each folder's list as a label on the same planes.

Each url is one list: a text member of the zip with one folder path per line. The list's file name is the class of
every folder it names. The planes are the files directly in the listed folders whose name matches `params.frames`,
sorted by member name; a folder that no list names is left out. Without `params.classes` the array is the frames'
pixels; with it (list file name -> id) plane k holds the id of the list that names frame k's folder over the height
x width of frame k and 0 beyond. The frames differ in size, so every plane is `params.canvas` (height, width) with
the frame unchanged at its top left and 0 beyond.

`open_array` reads the zip's directory, the lists and, for the pixels, the first frame; it does not read a header
per frame. A frame is one `io.fetch` of its member (the member's bytes, checked by the harness against the zip's
CRC), made when its plane is read.
"""
import struct
from collections import Counter
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26       # signature, IHDR length and tag, width, height, bit depth, colour type
SAMPLE = 48         # folders whose first frame is measured for the error that answers a binding without canvas
SHOWN = 40          # names an error lists before it says how many more there are

Head = tuple[int, int, int, int]        # height, width, bit depth, colour type


def _ihdr(png: bytes, name: str) -> Head:
    """Height, width, bit depth and colour type from the first PNG_HEAD bytes of a file."""
    if len(png) < PNG_HEAD or png[:8] != PNG_MAGIC or png[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (starts {png[:8]!r})")
    w, h, bits, colour = struct.unpack(">IIBB", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    return h, w, bits, colour


def _dtype(head: Head, name: str) -> np.dtype:
    """The dtype of a frame this snippet reads; any PNG but an 8- or 16-bit grey one raises."""
    bits, colour = head[2:]
    if colour != 0 or bits not in (8, 16):
        raise ValueError(f"{name}: a PNG of bit depth {bits} and colour type {colour} (0 grey, 2 RGB, 3 palette, "
                         "4 grey+alpha, 6 RGBA); this snippet reads 8- and 16-bit grey frames only")
    return np.dtype("uint8" if bits == 8 else "uint16")


def _head(io: IO, url: str) -> Head:
    with open(io.fetch(url), "rb") as fh:
        return _ihdr(fh.read(PNG_HEAD), url)


def _some(names: list[str]) -> str:
    more = len(names) - SHOWN
    return ", ".join(names[:SHOWN]) + (f", ... and {more} more" if more > 0 else "")


def _lines(io: IO, url: str) -> list[str]:
    """The folder paths of one list: its lines without the space around them and a closing slash, blank ones
    left out."""
    data = io.fetch(url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("a NUL byte")
        text = data.decode("utf-8")
    except ValueError:
        raise ValueError(f"{url} is not a text list of folder paths, one per line (it starts {data[:16]!r})") from None
    return [line for line in (raw.strip().rstrip("/") for raw in text.splitlines()) if line]


def _roots(folders: dict[str, list[str]], listed: dict[str, set[str]]) -> Counter[str]:
    """The member prefixes under which listed folders lie -> how many of the zip's folders each one places."""
    found: Counter[str] = Counter()
    for folder in folders:
        at = 0
        while True:
            if folder[at:] in listed:
                found[folder[:at]] += 1
            at = folder.find("/", at) + 1
            if not at:
                break
    return found


def _by_class(folders: list[str], listed: dict[str, set[str]]) -> str:
    n = Counter(c for f in folders for c in listed[f])
    return ", ".join(f"{c} {n[c]}" for c in sorted(n))


def _sampled(io: IO, zip_url: str, files: list[tuple[str, str]]) -> str:
    """What a canvas is chosen from, without a header per frame: the sizes of the first frame of at most SAMPLE
    folders, evenly spaced through the folders in plane order."""
    first: dict[str, str] = {}
    for name, _ in files:
        first.setdefault(name.rpartition("/")[0], name)
    folders = list(first)
    step = max(1, -(-len(folders) // SAMPLE))
    heads = [_head(io, f"{zip_url}::{first[f]}") for f in folders[::step]]
    hs, ws = sorted(h[0] for h in heads), sorted(h[1] for h in heads)
    what = (f"the first frame of each of the {len(folders)} folders" if step == 1 else
            f"the first frame of {len(heads)} of the {len(folders)} folders (every {step}th in plane order)")
    return (f"canvas [{hs[-1]}, {ws[-1]}] holds {what}: heights {hs[0]} to {hs[-1]}, widths {ws[0]} to {ws[-1]}. "
            f"The other frames of the {len(files)} are not measured: a frame larger than the canvas raises when "
            "its plane is read, and a frame sits at the top left of its plane, so a canvas with a margin moves no "
            "pixel")


class _Planes:
    access = "plane"            # one file per z plane: any y/x region costs that file
    voxel_size_nm = None        # a PNG's pHYs chunk is not read
    axes = "zyx"

    def __init__(self, io: IO, zip_url: str, names: list[str], ids: list[int] | None, canvas: tuple[int, int],
                 dtype: np.dtype):
        self._io, self._zip, self._names, self._ids, self._canvas = io, zip_url, names, ids, canvas
        self.dtype = dtype
        self.shape = (len(names), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._names))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: frame k (its pixels, or the id of its folder's list over its extent) at the top left of a
        canvas of zeros."""
        if self._last is None or self._last[0] != k:
            url = f"{self._zip}::{self._names[k]}"
            path = self._io.fetch(url)
            with open(path, "rb") as fh:
                data = fh.read(PNG_HEAD if self._ids is not None else -1)   # a label needs the frame's size only
            head = _ihdr(data[:PNG_HEAD], url)
            (h, w), (H, W) = head[:2], self._canvas
            if h > H or w > W:
                raise ValueError(f"params.canvas {H}x{W} is too small: {url} is {h}x{w} (height x width) and "
                                 "nothing is cropped; a frame sits at the top left of its plane, so a larger "
                                 "canvas moves no pixel")
            plane = np.zeros(self._canvas, self.dtype)
            if self._ids is not None:
                plane[:h, :w] = self._ids[k]
            else:
                if _dtype(head, url) != self.dtype:
                    raise ValueError(f"{url}: a grey {_dtype(head, url)} PNG, but the first frame is grey "
                                     f"{self.dtype}; all frames of one array must agree")
                img = np.asarray(imagecodecs.png_decode(data))
                if img.shape != (h, w) or img.dtype != self.dtype:
                    raise ValueError(f"{url}: decoded as {img.dtype} {img.shape}, not the grey {self.dtype} "
                                     f"{h}x{w} of its header (a tRNS chunk adds an alpha sample); not read")
                plane[:h, :w] = img
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    frames, canvas, classes, root = (p.get(k) for k in ("frames", "canvas", "classes", "root"))
    count, absent, conflicting = (p.get(k) for k in ("count", "absent", "conflicting"))
    if frames is not None and (not isinstance(frames, str) or not frames or "/" in frames):
        raise ValueError("params.frames must be a pattern for the file names directly in a listed folder, such as "
                         f"'phase-[0-9][0-9].png' (no '/'), got {frames!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if root is not None and not isinstance(root, str):
        raise ValueError(f"params.root must be the member prefix the listed paths are relative to, got {root!r}")
    if classes is not None and not (isinstance(classes, dict) and classes
                                    and all(isinstance(k, str) and _whole(v, 1) and v <= 255
                                            for k, v in classes.items())):
        raise ValueError("params.classes must map the file name of each list to its class id, a whole number from "
                         f"1 to 255 (0 is the plane beyond a frame), got {classes!r}")
    for key, value in (("count", count), ("absent", absent), ("conflicting", conflicting)):
        if value is not None and not _whole(value, 1 if key == "count" else 0):
            raise ValueError(f"params.{key} must be a whole number, got {value!r}")

    # the lists
    urls = [u for url in src.urls for u in io.expand(url)]      # a `<zip>::<glob>` url stands for the lists it matches
    if not urls or any("::" not in u for u in urls):
        raise ValueError("each url names one list of folders inside the zip, `<zip url>::<member>`, or a glob over "
                         f"such members; got {[u for u in urls if '::' not in u][:3] or urls}")
    if len(set(urls)) != len(urls):
        raise ValueError(f"the urls name a list twice: {[u for u, n in Counter(urls).items() if n > 1][:3]}")
    zips = sorted({u.partition("::")[0] for u in urls})
    if len(zips) > 1:
        raise ValueError(f"the lists of one array are members of one zip, whose folders they name; got {zips}")
    zip_url = zips[0]
    listed: dict[str, set[str]] = {}            # folder as a list writes it -> the names of the lists that name it
    in_list: Counter[str] = Counter()           # list name -> lines
    for url in urls:
        cls = url.rpartition("/")[2].rpartition("::")[2]
        lines = _lines(io, url)
        in_list[cls] += len(lines)
        for line in lines:
            listed.setdefault(line, set()).add(cls)
    if not listed:
        raise ValueError(f"the {len(urls)} lists are empty: no folder is named, so the array has no plane")

    # the zip's folders, and where the listed paths lie in it
    folders: dict[str, list[str]] = {}          # folder (member name up to its last '/') -> the files directly in it
    for name in io.list(zip_url):
        if not name.endswith("/"):
            folder, _, base = name.rpartition("/")
            folders.setdefault(folder, []).append(base)
    roots = _roots(folders, listed)
    said = ", ".join(f"{r!r} ({n} listed folders)" for r, n in sorted(roots.items())) or "none"
    if root is None:
        if len(roots) != 1:
            raise ValueError("params.root is needed, the member prefix the listed paths are relative to: the "
                             f"prefixes under which listed folders with files lie in {zip_url} are: {said}; a list "
                             f"starts {sorted(listed)[0]!r} and the zip's folders start {sorted(folders)[:3]}")
        root = next(iter(roots))
    elif root not in roots:
        raise ValueError(f"no listed folder with files lies under params.root {root!r} (written as the member "
                         f"names start, with its closing '/'); the prefixes under which they lie are: {said}")

    # the planes
    here = {f: sorted(folders.get(root + f, ())) for f in listed}
    offered = Counter(b for names in here.values() for b in names)
    files: list[tuple[str, str]] = []           # (member name, list name), one per plane
    none: list[str] = []                        # listed folders without a frame
    clash: list[str] = []                       # folders with frames that lists of different names name
    for folder in sorted(listed):
        found = [b for b in here[folder] if frames is not None and fnmatchcase(b, frames)]
        if not found:
            none.append(folder)
        elif len(listed[folder]) > 1:
            clash.append(folder)
        else:
            files += [(f"{root}{folder}/{b}", next(iter(listed[folder]))) for b in found]
    files.sort()
    if frames is None or len(none) == len(listed):
        raise ValueError(f"params.frames {'is missing' if frames is None else repr(frames) + ' matches no file'}: "
                         "a pattern for the file names directly in a listed folder. The names there (and the "
                         "number of listed folders that hold each): "
                         + _some([f"{b} ({n})" for b, n in sorted(offered.items())]))
    if len(none) != (absent or 0):
        raise ValueError(f"{len(none)} of the {len(listed)} listed folders hold no file that params.frames "
                         f"{frames!r} matches under {root!r} (by list: {_by_class(none, listed)}); the first: "
                         f"{none[:3]}. They have no plane: state params.absent: {len(none)} to leave them out"
                         + (f" (the binding says {absent})" if absent is not None else ""))
    if len(clash) != (conflicting or 0):
        raise ValueError(f"lists of different names name the same folder with frames, which then has no one class "
                         f"({len(clash)} such): "
                         + _some([f"{f!r} ({', '.join(sorted(listed[f]))})" for f in clash])
                         + f". State params.conflicting: {len(clash)} to leave such folders out of the array, or leave a "
                         "list out of the urls" + (f" (the binding says {conflicting})" if conflicting is not None else ""))
    if not files:
        raise ValueError("every listed folder with frames is named by lists of different names "
                         f"(params.conflicting {conflicting}), so the array has no plane")
    per_class = Counter(cls for _, cls in files)
    if classes is not None and (missing := sorted(set(in_list) - set(classes))):
        raise ValueError(f"params.classes gives no id to the list{'s' if len(missing) > 1 else ''} {missing}; a "
                         "class is a list's file name, and the lists among the urls are (lines, planes): "
                         + ", ".join(f"{c} ({in_list[c]}, {per_class[c]})" for c in sorted(in_list)))
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but the listed folders hold {len(files)} files that "
                         f"params.frames {frames!r} matches (by list: "
                         + ", ".join(f"{c} {per_class[c]}" for c in sorted(per_class)) + ")")
    if canvas is None:
        raise ValueError("params.canvas is missing ([height, width] of every plane): "
                         + _sampled(io, zip_url, files))

    names = [name for name, _ in files]
    box = (canvas[0], canvas[1])
    if classes is not None:
        return _Planes(io, zip_url, names, [classes[cls] for _, cls in files], box, np.dtype("uint8"))
    first = f"{zip_url}::{names[0]}"
    head = _head(io, first)
    dtype = _dtype(head, first)
    if head[0] > box[0] or head[1] > box[1]:
        raise ValueError(f"params.canvas {box[0]}x{box[1]} is too small: {first} is {head[0]}x{head[1]} (height x "
                         "width) and nothing is cropped; " + _sampled(io, zip_url, files))
    return _Planes(io, zip_url, names, None, box, dtype)
