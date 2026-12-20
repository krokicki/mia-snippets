"""The time series of the folders that text lists name, one grey PNG per frame, all members of one zip, as ONE
array `tzyx`: `t` the frame, `z` the series (one listed folder each, not depth). And, with `params.classes`, the
class of each folder's list as a label on the same (t, z) planes.

Each url is one list: a text member of the zip with one folder path per line. The list's file name is the class of
every folder it names. A listed folder is one series; its frames are the files directly in it whose name matches
`params.frames`. A file's place is read from its name: the frame number is the last run of digits of the file
name before its extension, compared as a number. Every series of one array must have the same frame numbers, a
run without a gap, so frame `i` is the same frame number in every series: folders that hold other frames are
refused with the numbers each group holds and the lists that name it, never padded and never presented with
later frames moved up. The frames differ in size, so every plane is `params.canvas` (height, width) with the
frame unchanged at its top left and 0 beyond.

`open_array` reads the zip's directory, the lists and, for the pixels, one frame's header; it does not read a
header per frame. A frame is one `io.fetch` of its member (the member's bytes, checked by the harness against the
zip's CRC), made when its plane is read.
"""
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26       # signature, IHDR length and tag, width, height, bit depth, colour type
SAMPLE = 24         # series whose first frame is measured for the error that answers a binding without canvas
SHOWN = 12          # names an error lists before it says how many there are
LAST_NUMBER = re.compile(r"\d+(?=\D*$)")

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
                         "4 grey+alpha, 6 RGBA); this snippet reads 8- and 16-bit grey frames only, one sample "
                         "per pixel as stored")
    return np.dtype("uint8" if bits == 8 else "uint16")


def _head(io: IO, url: str) -> Head:
    with open(io.fetch(url), "rb") as fh:
        return _ihdr(fh.read(PNG_HEAD), url)


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as runs: 0..8, 10, 12..14."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return _some([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _natural(text: str) -> list:
    """A sort key that compares the numbers in a name as numbers (`id-43` before `id-843`), the text between as
    text."""
    return [int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", text))]   # odd: the digits


def _stem_number(base: str) -> re.Match | None:
    """The last run of digits of a file name before its extension."""
    stem = base.rpartition(".")[0] or base          # no extension, or a name that starts with its only dot
    return LAST_NUMBER.search(stem)


def _number(base: str) -> int | None:
    m = _stem_number(base)
    return int(m.group()) if m else None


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


def _offered(here: dict[str, list[str]]) -> str:
    """The file names directly in the listed folders, for the error that answers a missing `frames`: names that
    differ only in their last number as one pattern with `#` and the numbers, any other name as it is, each with
    the number of listed folders that hold it."""
    numbered: dict[str, dict[int, int]] = {}        # name with # for its last number -> number -> folders
    for names in here.values():
        for base in names:
            m = _stem_number(base)
            key = base if m is None else f"{base[:m.start()]}#{base[m.end():]}"
            of = numbered.setdefault(key, {})
            n = -1 if m is None else int(m.group())
            of[n] = of.get(n, 0) + 1
    shown = []
    for key, of in sorted(numbered.items()):
        if len(of) > 2:         # a numbered run of files: what a series looks like
            shown.append(f"{key} (# = {_runs(sorted(of))}; {sum(of.values())} files in listed folders)")
        else:
            shown += [f"{key.replace('#', str(n)) if n >= 0 else key} ({count} folders)"
                      for n, count in sorted(of.items())]
    return _some(shown) or "none: the listed folders hold no file"


def _groups_said(groups: dict[tuple[int, ...], list[str]], named_by: dict[str, set[str]]) -> str:
    """The groups of listed folders that hold the same frame numbers, each with the lists that name its folders:
    what the urls of one array are chosen from."""
    members = sorted({m for of in named_by.values() for m in of})
    parts = [m.split("/")[:-1] for m in members]
    depth = 0
    while all(len(p) > depth and p[depth] == parts[0][depth] for p in parts):
        depth += 1
    prefix = "".join(part + "/" for part in parts[0][:depth])       # the folder all the lists lie under
    said = []
    for numbers, folders in sorted(groups.items()):
        where: Counter[str] = Counter()
        for folder in folders:
            for member in named_by[folder]:
                rel = member[len(prefix):]
                where[rel.split("/")[0] + "/*" if "/" in rel else rel] += 1
        said.append(f"{len(numbers)} frames (numbers {_runs(list(numbers))}): {len(folders)} folders, named by "
                    + _some([f"{rel!r} ({n})" for rel, n in sorted(where.items())]))
    return "; ".join(said) + f". The lists are written here relative to {prefix!r} of the zip"


def _sampled(io: IO, zip_url: str, members: list[list[str]]) -> str:
    """What a canvas is chosen from, without a header per frame: the sizes of the first frame of at most SAMPLE
    series, evenly spaced along z."""
    step = max(1, -(-len(members) // SAMPLE))
    heads = [_head(io, f"{zip_url}::{of[0]}") for of in members[::step]]
    hs, ws = sorted(h[0] for h in heads), sorted(h[1] for h in heads)
    what = (f"the first frame of each of the {len(members)} series" if step == 1 else
            f"the first frame of {len(heads)} of the {len(members)} series (every {step}th along z)")
    return (f"canvas [{hs[-1]}, {ws[-1]}] holds {what}: heights {hs[0]} to {hs[-1]}, widths {ws[0]} to {ws[-1]}. "
            f"The other frames of the {sum(len(of) for of in members)} are not measured: a frame larger than the "
            "canvas raises when its plane is read, and a frame sits at the top left of its plane, so a canvas "
            "with a margin moves no pixel")


class _Series:
    """One PNG per (t, z): frame t of series z, at the top left of a canvas. The last plane built is kept, so the
    patches of one plane cost one decoding."""
    axes = "tzyx"
    access = "plane"            # one file per plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, z is not depth, time has no entry

    def __init__(self, io: IO, zip_url: str, members: list[list[str]], series: list[str], numbers: list[int],
                 ids: list[int] | None, canvas: tuple[int, int], dtype: np.dtype):
        self._io, self._zip, self._members, self._ids, self._canvas = io, zip_url, members, ids, canvas
        self.series, self.numbers = series, numbers     # what z and t index: listed folders, frame numbers
        self.dtype = dtype
        self.shape = (len(numbers), len(series), *canvas)
        self._last: tuple[tuple[int, int], np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"region names {sorted(unknown)}, but the array's axes are {self.axes}")
        t, z = region.get("t", slice(None)), region.get("z", slice(None))
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        frames = range(self.shape[0])[t] if isinstance(t, slice) else [range(self.shape[0])[t]]
        rows = range(self.shape[1])[z] if isinstance(z, slice) else [range(self.shape[1])[z]]
        cut = np.empty(self._canvas, self.dtype)[idx].shape         # the shape (y, x) leave
        out = np.empty((len(frames), len(rows), *cut), self.dtype)
        for i, frame in enumerate(frames):
            for j, row in enumerate(rows):
                out[i, j] = self._plane(frame, row)[idx]
        # an index drops its axis, as numpy: t always arrives as one (SPEC 2), z as an index or a range
        return out[0 if not isinstance(t, slice) else slice(None), 0 if not isinstance(z, slice) else slice(None)]

    def _plane(self, t: int, z: int) -> np.ndarray:
        """Plane (t, z): frame t of series z (its pixels, or the id of the series' list over its extent) at the
        top left of a canvas of zeros."""
        if self._last is None or self._last[0] != (t, z):
            url = f"{self._zip}::{self._members[z][t]}"
            with open(self._io.fetch(url), "rb") as fh:
                data = fh.read(PNG_HEAD if self._ids is not None else -1)   # a label needs the frame's size only
            head = _ihdr(data[:PNG_HEAD], url)
            (h, w), (H, W) = head[:2], self._canvas
            if h > H or w > W:
                raise ValueError(f"params.canvas {H}x{W} is too small: {url} is {h}x{w} (height x width) and "
                                 "nothing is cropped; a frame sits at the top left of its plane, so a larger "
                                 "canvas moves no pixel")
            plane = np.zeros(self._canvas, self.dtype)
            if self._ids is not None:
                plane[:h, :w] = self._ids[z]
            else:
                if _dtype(head, url) != self.dtype:
                    raise ValueError(f"{url}: a grey {_dtype(head, url)} PNG, but the array is grey {self.dtype}, "
                                     "as its first frame is stored; all frames of one array must agree")
                try:
                    img = np.asarray(imagecodecs.png_decode(data))
                except imagecodecs.PngError as e:
                    raise ValueError(f"{url}: the PNG does not decode: {e}") from e
                if img.shape != (h, w) or img.dtype != self.dtype:
                    raise ValueError(f"{url}: decoded as {img.dtype} {img.shape}, not the grey {self.dtype} "
                                     f"{h}x{w} of its header (a tRNS chunk adds an alpha sample); not read")
                plane[:h, :w] = img
            self._last = ((t, z), plane)
        return self._last[1]


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    frames, canvas, classes, root = (p.get(k) for k in ("frames", "canvas", "classes", "root"))
    absent, conflicting = p.get("absent"), p.get("conflicting")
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
    for key, value in (("absent", absent), ("conflicting", conflicting)):
        if value is not None and not _whole(value, 0):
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
    named_by: dict[str, set[str]] = {}          # the same folder -> the members of those lists
    in_list: Counter[str] = Counter()           # list name -> lines
    for url in urls:
        member = url.partition("::")[2]
        cls = member.rpartition("/")[2]
        lines = _lines(io, url)
        in_list[cls] += len(lines)
        for line in lines:
            listed.setdefault(line, set()).add(cls)
            named_by.setdefault(line, set()).add(member)
    if not listed:
        raise ValueError(f"the {len(urls)} lists are empty: no folder is named, so the array has no series")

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

    # the series: a listed folder each, its frames by the number in their names
    here = {f: sorted(folders.get(root + f, ())) for f in listed}
    of_series: dict[str, dict[int, str]] = {}   # listed folder -> frame number -> member name
    none: list[str] = []                        # listed folders without a frame
    clash: list[str] = []                       # folders with frames that lists of different names name
    for folder in sorted(listed, key=_natural):
        found = [b for b in here[folder] if frames is not None and fnmatchcase(b, frames)]
        if not found:
            none.append(folder)
            continue
        if len(listed[folder]) > 1:
            clash.append(folder)
            continue
        of: dict[int, str] = {}
        for base in found:
            number = _number(base)
            if number is None:
                raise ValueError(f"params.frames {frames!r} matches {root + folder + '/' + base!r}, which has no "
                                 "number in its file name: a frame's place in its series is the last number of "
                                 "its name before the extension. A pattern that leaves such files out reads the "
                                 "others")
            if number in of:
                raise ValueError(f"{root + folder + '/' + base!r} and {of[number]!r} are both frame {number} of "
                                 "one folder (the same number, written differently): the names do not give one "
                                 "file per frame")
            of[number] = f"{root}{folder}/{base}"
        of_series[folder] = of
    if frames is None or len(none) == len(listed):
        raise ValueError(f"params.frames {'is missing' if frames is None else repr(frames) + ' matches no file'}: "
                         "a pattern for the file names directly in a listed folder, e.g. 'phase-[0-9][0-9].png'; "
                         "the last number of a matching name is its frame number. The names there: "
                         + _offered(here))
    groups: dict[tuple[int, ...], list[str]] = {}       # the frame numbers a folder holds -> the folders
    for folder, of in of_series.items():
        groups.setdefault(tuple(sorted(of)), []).append(folder)
    if len(groups) > 1:
        raise ValueError("the listed folders do not hold the same frames, so they are not the series of one "
                         "array: frame i of an array is one frame number in every series, and a series is "
                         "neither padded with planes it does not have nor presented with later frames moved up. "
                         f"{_groups_said(groups, named_by)}. Give each array urls that name the lists of one "
                         "group, e.g. a glob over the lists of one folder, and bind one array per group")
    if len(none) != (absent or 0):
        raise ValueError(f"{len(none)} of the {len(listed)} listed folders hold no file that params.frames "
                         f"{frames!r} matches under {root!r} (by list: {_by_class(none, listed)}); the first: "
                         f"{none[:3]}. They have no series: state params.absent: {len(none)} to leave them out"
                         + (f" (the binding says {absent})" if absent is not None else ""))
    if len(clash) != (conflicting or 0):
        raise ValueError(f"lists of different names name the same folder with frames, which then has no one class "
                         f"({len(clash)} such): "
                         + _some([f"{f!r} ({', '.join(sorted(listed[f]))})" for f in clash])
                         + f". State params.conflicting: {len(clash)} to leave such folders out of the array, or "
                         "leave a list out of the urls"
                         + (f" (the binding says {conflicting})" if conflicting is not None else ""))
    if not of_series:
        raise ValueError("every listed folder with frames is named by lists of different names "
                         f"(params.conflicting {conflicting}), so the array has no series")
    numbers = list(next(iter(groups)))
    gaps = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
    if gaps:
        raise ValueError(f"the {len(of_series)} series hold the frame numbers {_runs(numbers)} and none holds "
                         f"{_runs(gaps)}: the frames are not a run without a gap, and the array's t would hide "
                         "the frames that are missing; not presented")
    per_class = Counter(next(iter(listed[folder])) for folder in of_series)
    if classes is not None and (missing := sorted(set(in_list) - set(classes))):
        raise ValueError(f"params.classes gives no id to the list{'s' if len(missing) > 1 else ''} {missing}; a "
                         "class is a list's file name, and the lists among the urls are (lines, series): "
                         + ", ".join(f"{c} ({in_list[c]}, {per_class[c]})" for c in sorted(in_list)))
    series = list(of_series)                    # in the natural order of the listed paths
    members = [[of_series[folder][n] for n in numbers] for folder in series]
    if canvas is None:
        raise ValueError("params.canvas is missing ([height, width] of every plane): "
                         + _sampled(io, zip_url, members))

    box = (canvas[0], canvas[1])
    if classes is not None:
        ids = [classes[next(iter(listed[folder]))] for folder in series]
        return _Series(io, zip_url, members, series, numbers, ids, box, np.dtype("uint8"))
    first = f"{zip_url}::{members[0][0]}"
    head = _head(io, first)
    dtype = _dtype(head, first)
    if head[0] > box[0] or head[1] > box[1]:
        raise ValueError(f"params.canvas {box[0]}x{box[1]} is too small: {first} is {head[0]}x{head[1]} (height x "
                         "width) and nothing is cropped; " + _sampled(io, zip_url, members))
    return _Series(io, zip_url, members, series, numbers, None, box, dtype)
