"""Samples that are folders of grey PNGs in one or more zips, and label PNGs in another zip that name the folder
they belong to, where only some folders have a label.

A sample is a folder that holds the same picture several times (here 16 lighting directions,
`<sample folder>/imgray_1.png` to `imgray_16.png`). Its label is a file elsewhere whose name contains the
folder's name (`Labelim_G. Ruber_<sample folder>.png`), and one sample can have a label file of several sets
(`Labelim_...`, `Edge_...`). `params.label_name` is the regular expression that reads the folder's name, and the
set, out of a label file's name.

The planes of every array are the samples that have a label, in the order of their folders: `params.array`
'images' gives the pictures of a sample as channels in the order of the number in their file name (`zcyx`), a
set's name gives that set's label of each sample with its stored values (`zyx`). A folder without a label is no
plane. A label whose folder is in none of the zips raises with the folder names closest to it, until the binding
says which folder it is (`folder_of`) or leaves it out (`leave_out`).

The samples differ in height and width and an array has one shape, so every plane is `params.canvas`: a picture
sits unchanged in the centre of its plane, its label at the same place, and the rest of the plane is 0.

`open_array` reads the zips' directories and the PNG header of the array's first file.
"""
import difflib
import re
import struct
import time
from collections import Counter
from fnmatch import fnmatchcase
from typing import Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                       # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
IMAGES = "images"               # params.array of the raw
LABELS = "labels"               # the one set's name when params.label_name has no group `set`
LISTED = 12                     # names or folders an error lists
WAITS = (5, 15, 45, 90)         # seconds before each further try of a request that failed in transit
NUMBER = re.compile(r"\d+")
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A request that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a timeout, a dropped connection),
    5xx, 429 and 408 answers, and the plain OSError `io` raises for a body of the wrong length. Told by class
    name, since a snippet may not import the client. The byte cap, a host that is not allowed and a 404 are
    final."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit (this host answers some range requests
    with a 503, also after io's own tries); any other error is raised at once."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member pattern or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders, each with its number of files and its first file name, the folders
    with most files first."""
    found: dict[str, list[str]] = {}
    for n in names:
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", []).append(file)
    order = sorted(found, key=lambda d: (-len(found[d]), d))
    shown = [f"{d!r} ({len(found[d])} files, e.g. {found[d][0]!r})" for d in order[:LISTED]]
    return "; ".join(shown) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _matches(url: str, io: IO, what: str) -> tuple[str, list[str]]:
    """(zip url, the members the url's pattern matches, sorted). The pattern is fnmatch's and `*` also crosses
    `/`, as in io.expand; a pattern that matches nothing says what the zip holds."""
    container, pattern = _split(url)
    if pattern is None:
        raise ValueError(f"{url} names a whole zip; every url is '<zip url>::<pattern>', a pattern over the zip's "
                         f"member names for {what}")
    names = sorted(n for n in _retry(lambda: io.list(container), container) if not n.endswith("/"))
    hits = [n for n in names if fnmatchcase(n, pattern)]
    if not hits:
        raise ValueError(f"no member of {container} matches {pattern!r}, the pattern for {what}; the zip holds "
                         f"{_folders(names)}")
    return container, hits


def _bytes(io: IO, url: str, n: int = -1) -> bytes:
    """The first n bytes of a zip member (all of it by default): by range where the member is stored, else from
    the member fetched whole (a deflated one)."""
    def step() -> bytes:
        try:
            with io.open(url) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(io.fetch(url), "rb") as fh:
                return fh.read(n)
    return _retry(step, url)


def _header(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the first HEAD bytes of a PNG, which must be a grey one of 8 or 16 bits."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG cut short or without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 0 or depth not in (8, 16):
        raise ValueError(f"{url} is a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "grey PNGs of 8 or 16 bits, whose pixels are one stored value each")
    return height, width, depth


def _decode(data: bytes, url: str, dtype: np.dtype, first: str) -> np.ndarray:
    """A grey PNG as (Y, X) with its stored values; it must have the bit depth of the array's first file."""
    height, width, depth = _header(data[:HEAD], url)
    if depth != 8 * dtype.itemsize:
        raise ValueError(f"{url} is a {depth} bit PNG, but the array is {dtype}, as its first file {first} is "
                         "stored; the files of one array have one bit depth (params.leave_out leaves a sample out)")
    try:
        a = np.asarray(imagecodecs.png_decode(data))
    except imagecodecs.PngError as e:
        raise ValueError(f"{url}: the PNG does not decode: {e}") from e
    if a.shape != (height, width) or a.dtype != dtype:      # e.g. a transparent grey (tRNS) makes an alpha sample
        raise ValueError(f"{url}: a {depth} bit grey PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                         "is not what its header says (a transparent colour makes an alpha sample, which is not "
                         "read)")
    return a


class _Sample:
    """One labelled sample: its folder, its pictures in channel order and its label file of each set."""

    def __init__(self, name: str, folder: str, images: list[str], labels: dict[str, str]):
        self.name = name            # the folder's name as the label files give it (before params.folder_of)
        self.folder = folder        # '<zip url>::<folder path>'
        self.images = images        # member urls, in the order of the number in the file name
        self.labels = labels        # set -> member url


class _Planes:
    """One labelled sample per z plane on the canvas. The last file decoded is kept, so the regions of one file
    cost one decoding."""
    access = "plane"            # a file per z plane (and per channel): any region of it costs the file
    voxel_size_nm = None        # a PNG states no pixel size of its specimen (pHYs is a print resolution)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, io: IO, samples: list[_Sample], canvas: tuple[int, int], first: str):
        self._io, self._samples, self._canvas, self._first = io, samples, canvas, first
        self.dtype = np.dtype("uint8" if _header(_bytes(io, first, HEAD), first)[2] == 8 else "uint16")
        self._last: tuple[tuple[int, ...], np.ndarray] | None = None

    def _build(self, at: tuple[int, ...]) -> np.ndarray:
        raise NotImplementedError

    def _put(self, picture: np.ndarray, url: str) -> np.ndarray:
        """A plane: `picture` (an image, or a label) in the centre of the canvas, 0 around it."""
        (H, W), (h, w) = self._canvas, picture.shape
        if h > H or w > W:
            raise ValueError(f"{url} is {h}x{w} (height x width), larger than params.canvas {H}x{W}; nothing is "
                             "cropped, so give a canvas that holds the largest sample of the array (leave "
                             "params.canvas out and open measures it), or leave the sample out with "
                             "params.leave_out, on the raw and on its labels")
        plane = np.zeros(self._canvas, self.dtype)
        y, x = (H - h) // 2, (W - w) // 2
        plane[y:y + h, x:x + w] = picture
        return plane

    def _plane(self, at: tuple[int, ...]) -> np.ndarray:
        if self._last is None or self._last[0] != at:
            self._last = (at, self._build(at))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        yx = tuple(region.get(a, slice(None)) for a in "yx")
        picks = [region.get(a, slice(None)) for a in self.axes[:-2]]
        # an index out of range raises IndexError, like numpy
        spans = [range(n)[p] if isinstance(p, slice) else (range(n)[p],) for p, n in zip(picks, self.shape)]
        counts = tuple(len(s) for s in spans)
        box = np.broadcast_to(np.zeros((), self.dtype), self._canvas)[yx].shape
        out = np.empty((*counts, *box), self.dtype)
        for at in np.ndindex(*counts):
            out[at] = self._plane(tuple(s[i] for s, i in zip(spans, at)))[yx]
        return out[tuple(slice(None) if isinstance(p, slice) else 0 for p in picks)]


class _Images(_Planes):
    """zcyx: picture c of sample z as stored, in the centre of the plane. Each picture must have the height and
    width of its sample's label files, which is what puts a label where its pictures are."""
    axes = "zcyx"

    def __init__(self, io: IO, samples: list[_Sample], canvas: tuple[int, int]):
        super().__init__(io, samples, canvas, samples[0].images[0])
        self.shape = (len(samples), len(samples[0].images), *canvas)
        self._sizes: dict[int, dict[str, tuple[int, int]]] = {}     # sample -> label url -> (height, width)

    def _build(self, at: tuple[int, ...]) -> np.ndarray:
        k, c = at
        sample = self._samples[k]
        url = sample.images[c]
        picture = _decode(_bytes(self._io, url), url, self.dtype, self._first)
        if k not in self._sizes:
            self._sizes = {k: {u: _header(_bytes(self._io, u, HEAD), u)[:2] for u in sample.labels.values()}}
        for label, size in self._sizes[k].items():
            if size != picture.shape:
                raise ValueError(f"{url} is {picture.shape[0]}x{picture.shape[1]} (height x width) and its "
                                 f"sample's label {label} is {size[0]}x{size[1]}; a label lies on its pictures "
                                 "pixel for pixel, so both must have one size. If the label is another sample's, "
                                 "params.folder_of or params.leave_out says so")
        return self._put(picture, url)


class _Labels(_Planes):
    """zyx: the label file of one set for sample z, its stored values unchanged, where the sample's pictures are
    on the plane."""
    axes = "zyx"

    def __init__(self, io: IO, samples: list[_Sample], canvas: tuple[int, int], which: str):
        super().__init__(io, samples, canvas, samples[0].labels[which])
        self.shape = (len(samples), *canvas)
        self._set = which

    def _build(self, at: tuple[int, ...]) -> np.ndarray:
        url = self._samples[at[0]].labels[self._set]
        return self._put(_decode(_bytes(self._io, url), url, self.dtype, self._first), url)


def _in_order(folder: str, files: list[str]) -> list[str]:
    """The picture files of one folder in the order of the last whole number in their names (imgray_2.png before
    imgray_10.png)."""
    numbers = [NUMBER.findall(f) for f in files]
    bare = [f for f, found in zip(files, numbers) if not found]
    if bare:
        raise ValueError(f"the pictures of a sample are its channels, in the order of the last whole number in "
                         f"their file names; in {folder!r} there is none in {_some(bare)}. Make the urls' "
                         "patterns choose the numbered pictures only")
    order = sorted(zip((int(found[-1]) for found in numbers), files))
    twice = [f"{a[1]!r} and {b[1]!r}" for a, b in zip(order, order[1:]) if a[0] == b[0]]
    if twice:
        raise ValueError(f"in {folder!r} two pictures have the same number ({'; '.join(twice[:4])}), so the "
                         "number does not order the channels. Make the urls' patterns choose one kind of picture")
    return [f for _, f in order]


def _measured(io: IO, samples: list[_Sample], which: str) -> str:
    """What the samples offer `canvas`: the largest height and the largest width among their label files of one
    set (a picture has its label's size, which each read of a picture checks)."""
    sizes = [_header(_bytes(io, s.labels[which], HEAD), s.labels[which])[:2] for s in samples]
    tall = max(range(len(sizes)), key=lambda k: sizes[k][0])
    wide = max(range(len(sizes)), key=lambda k: sizes[k][1])
    common = ", ".join(f"{n} of {h}x{w}" for (h, w), n in Counter(sizes).most_common(4))
    return (f"the {len(samples)} labelled samples are {min(s[0] for s in sizes)} to {sizes[tall][0]} high and "
            f"{min(s[1] for s in sizes)} to {sizes[wide][1]} wide ({len(set(sizes))} different sizes, the most "
            f"frequent {common}; the highest is {samples[tall].name!r}, {sizes[tall][0]}x{sizes[tall][1]}, the "
            f"widest {samples[wide].name!r}, {sizes[wide][0]}x{sizes[wide][1]}), so params.canvas is "
            f"[{sizes[tall][0]}, {sizes[wide][1]}]")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, rule, canvas = p.get("array"), p.get("label_name"), p.get("canvas")
    folder_of, leave_out = p.get("folder_of", {}), p.get("leave_out", [])
    if array is not None and not (isinstance(array, str) and array):
        raise ValueError(f"params.array is '{IMAGES}' or the name of a set of label files, got {array!r}")
    if rule is not None and not (isinstance(rule, str) and rule):
        raise ValueError(f"params.label_name is a regular expression, got {rule!r}")
    if not (isinstance(folder_of, dict) and all(isinstance(k, str) and isinstance(v, str)
                                                for k, v in folder_of.items())):
        raise ValueError("params.folder_of maps a folder name as a label file gives it to the name of the sample "
                         f"folder it is, both strings; got {folder_of!r}")
    if not (isinstance(leave_out, list) and all(isinstance(n, str) for n in leave_out)):
        raise ValueError(f"params.leave_out is a list of folder names as the label files give them; got "
                         f"{leave_out!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if len(src.urls) < 2:
        raise ValueError("the urls are '<labels zip>::<pattern>' for the label files first, then one "
                         "'<images zip>::<pattern>' for the pictures in each zip of sample folders; got "
                         f"{list(src.urls)}")

    # what the zips hold: the label files, and the sample folders (folders that hold pictures the urls choose)
    labels_zip, label_files = _matches(src.urls[0], io, "the label files")
    folders: dict[tuple[int, str], list[str]] = {}          # (place of the url, folder path) -> picture file names
    zips: list[str] = []
    for i, url in enumerate(src.urls[1:]):
        container, hits = _matches(url, io, "the pictures of the sample folders")
        zips.append(container)
        for member in hits:
            folders.setdefault((i, member.rpartition("/")[0]), []).append(member.rpartition("/")[2])
    by_name: dict[str, list[tuple[int, str]]] = {}          # a folder's own name -> the folders that have it
    for i, path in sorted(folders):
        by_name.setdefault(path.rpartition("/")[2], []).append((i, path))

    def shown(at: tuple[int, str]) -> str:
        return f"{zips[at[0]]}::{at[1]}"

    # the rule that reads a label file's name
    first_folder, last_folder = shown(min(folders)), shown(max(folders))
    offer = (f"the urls choose {len(label_files)} label files (the first {label_files[0]!r}, the last "
             f"{label_files[-1]!r}) and {len(folders)} sample folders (the first {first_folder!r}, the last "
             f"{last_folder!r})")
    form = ("params.label_name is a regular expression that matches the whole file name of every label file (the "
            "name after the last '/') and has a group named `folder` around the name of the sample folder the "
            "file belongs to (the folder's own name, without the folders above it), and, where a sample has "
            "label files of several sets, a group named `set` around what tells them apart, such as "
            "'(?P<set>Labelim|Edge)_[^_]+_(?P<folder>.+)[.]png'")
    if rule is None:
        raise ValueError(f"params.label_name is missing. {form}; {offer}")
    try:
        expression = re.compile(rule)
    except re.error as e:
        raise ValueError(f"params.label_name {rule!r} is not a regular expression ({e}). {form}") from e
    if "folder" not in expression.groupindex:
        raise ValueError(f"params.label_name {rule!r} has no group named `folder`. {form}; {offer}")
    found = [expression.fullmatch(member.rpartition("/")[2]) for member in label_files]
    unread = [member for member, m in zip(label_files, found) if m is None or m.group("folder") is None]
    if unread:
        raise ValueError(f"params.label_name {rule!r} does not match the file name of {len(unread)} of the "
                         f"{len(label_files)} files the first url chooses, or finds no `folder` in it: "
                         f"{_some(unread)}. Make the url's pattern choose the label files only, or the expression "
                         "match them all")
    has_sets = "set" in expression.groupindex
    labelled: dict[str, dict[str, str]] = {}                # folder name in the label -> set -> label member
    for member, m in zip(label_files, found):
        which = (m.group("set") or "") if has_sets else LABELS
        other = labelled.setdefault(m.group("folder"), {}).setdefault(which, member)
        if other != member:
            raise ValueError(f"two label files of the set {which!r} name the folder {m.group('folder')!r}: "
                             f"{other!r} and {member!r}; a sample has one label of a set. If the files are of "
                             "two sets, give params.label_name a group `set` around what tells them apart")
    sets = sorted({which for of in labelled.values() for which in of})
    choices = [IMAGES, *sets]
    if array not in choices:
        raise ValueError(f"params.array says which array this is: '{IMAGES}' for the raw (the pictures of each "
                         f"labelled sample as channels, zcyx), or the name of a set of label files for a label "
                         f"(zyx, stored values), here one of {sets} as params.label_name reads them; got "
                         f"{array!r}. The other params and the urls are the same on the raw and on its labels")

    # the samples: a label's folder, by name
    for key, names in (("folder_of", list(folder_of)), ("leave_out", leave_out)):
        wrong = [n for n in names if n not in labelled] or [n for n in names if names.count(n) > 1]
        if wrong:
            raise ValueError(f"params.{key} names folders as the label files give them (the `folder` of "
                             f"params.label_name), each once; not so: {_some(wrong)}. The label files name "
                             f"{_some(sorted(labelled), 4)}")
    both = sorted(set(folder_of) & set(leave_out))
    if both:
        raise ValueError(f"params.folder_of and params.leave_out both name {_some(both)}; a sample is read or left "
                         "out")
    kept = sorted(set(labelled) - set(leave_out))
    if not kept:
        raise ValueError(f"params.leave_out leaves out every one of the {len(labelled)} labelled samples")
    target = {name: folder_of.get(name, name) for name in kept}
    taken = {target[name] for name in kept if target[name] in by_name}
    spare = sorted(set(by_name) - taken)                    # folder names no label names
    lost = [name for name in kept if target[name] not in by_name]
    if lost:
        lines = []
        for name in lost[:LISTED]:
            near = difflib.get_close_matches(target[name], spare, n=3, cutoff=0.5)
            via = f" (which params.folder_of gives for {name!r})" if target[name] != name else ""
            lines.append(f"{target[name]!r}{via}: the nearest names among the folders without a label are "
                         f"{_some(near) if near else 'none alike'}")
        more = f"; and {len(lost) - LISTED} more" if len(lost) > LISTED else ""
        raise ValueError(f"{len(lost)} of the {len(kept)} folders that the label files name are in none of the "
                         f"zips: {'; '.join(lines)}{more}. {offer}. A label is never given to a folder of another "
                         "name by guessing: where a folder listed is the label's sample under another spelling "
                         "(look at the pictures under the label first), params.folder_of says so, {name in the "
                         "label: folder name}; where the sample is not in the zips, params.leave_out names it; "
                         "where the labels of other zips were chosen, narrow the first url's pattern. The same "
                         "on the raw and on its labels")
    one = Counter(target.values())
    doubled = sorted(n for n, count in one.items() if count > 1)
    if doubled:
        raise ValueError(f"params.folder_of gives one folder to two labels: {_some(doubled)}")
    twice = [name for name in kept if len(by_name[target[name]]) > 1]
    if twice:
        where = "; ".join(f"{target[n]!r} is " + " and ".join(repr(shown(at)) for at in by_name[target[n]])
                          for n in twice[:4])
        raise ValueError(f"{len(twice)} labels name a folder that the urls choose more than once: {where}. A "
                         "label has one sample: make the urls' patterns choose one of them, or leave the label "
                         "out with params.leave_out")
    partial = [f"{name!r} (has {sorted(labelled[name])})" for name in kept if sorted(labelled[name]) != sets]
    if partial:
        raise ValueError(f"the label files are of the sets {sets}, and {len(partial)} samples have not one of "
                         f"each: {', '.join(partial[:LISTED])}. The planes are the same samples in every array, "
                         "so leave these out with params.leave_out, or make the first url's pattern choose the "
                         "sets that every sample has")
    samples: list[tuple[tuple[int, str], _Sample]] = []
    for name in kept:
        at = by_name[target[name]][0]
        files = _in_order(shown(at), folders[at])
        samples.append((at, _Sample(name, shown(at), [f"{shown(at)}/{f}" for f in files],
                                    {which: f"{labels_zip}::{member}" for which, member in labelled[name].items()})))
    samples.sort(key=lambda s: s[0])                        # the order of the folders: url by url, then by path
    ordered = [s for _, s in samples]
    names = [u.rpartition("/")[2] for u in ordered[0].images]
    for s in ordered:
        mine = [u.rpartition("/")[2] for u in s.images]
        if mine != names:
            raise ValueError(f"channel c is the same file name in every sample, and the labelled samples do not "
                             f"hold the same pictures: {ordered[0].folder!r} has {_some(names, 20)} and "
                             f"{s.folder!r} has {_some(mine, 20)}. Make the urls' patterns choose the pictures "
                             "every sample has, or leave a sample out with params.leave_out")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(io, ordered, sets[0])}. Give it to the raw and to "
                         "its labels; open then reads the zips' directories and one PNG header")
    size = (canvas[0], canvas[1])
    if array == IMAGES:
        return _Images(io, ordered, size)
    return _Labels(io, ordered, size, array)
