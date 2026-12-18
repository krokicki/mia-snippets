"""The RGB JPEGs of a Hugging Face Hub dataset repository, found through the repository's own file listing, one
file per z plane on a canvas the binding gives; and, with `params.classes`, the class that a folder on each
file's path stands for as a label on the same planes.

The url is the Hub's repo-info document, `https://huggingface.co/api/datasets/<owner>/<repo>` (or
`.../<repo>/revision/<revision>`), best asked for as `...?expand[]=siblings&expand[]=sha`, which leaves out what
changes from day to day (the download count). It is a JSON object whose `siblings` are `{"rfilename": <path in
the repository>}`, one per file of the repository, all in one answer, and whose `sha` is the commit they are of.
A Hub repository has no directory index (a GET of `resolve/<revision>/<folder>/` is 404), so `io.list` and a glob
url cannot stand for its files, and the Hub's other listing, `/api/datasets/<owner>/<repo>/tree/<revision>`, comes
in pages of 1000 entries whose next page is named in a `Link` header that `io` does not hand on.

The files of the array are the paths that `params.glob` matches (fnmatch over the whole path, `*` crosses `/`),
sorted, and file k is plane k. A file's url is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`: the
commit the listing is of, so the listing and the files are of one state of the repository.

Each file is one 8-bit JPEG of 3 components, read as the R, G, B samples its decoder gives. An array has one
shape and the pictures differ in size, so every plane is `params.canvas` (height, width): the file's pixels
unchanged at the top left of its plane, 0 beyond them. Nothing is cropped or resampled: a file larger than the
canvas raises.

- without `classes`: the pictures, `zcyx` uint8, the samples R, G, B as c;
- with `classes` (folder name -> class id): a label, `zyx` uint8 on the same planes and canvas. Plane k holds the
  id of the one folder on file k's path that `classes` names, over the height x width of file k as its header
  states them, and 0 beyond.

`open_array` reads the listing and the header of the first file. `read` fetches the file of each plane it is
asked for, whole (a JPEG is decoded from its start): the raw decodes it, the label reads its header only. Without
`canvas` the header of every file is read, several files at once, and the error states the canvas that holds
them all.
"""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
HEX = frozenset("0123456789abcdef")
PARALLEL = 8        # files fetched at once when every header is read for the canvas
NAMED = 6           # names an error gives
LISTED = 40         # folders an error lists
TAKES = ("this snippet takes one url, the repo-info document of a Hugging Face Hub dataset repository, "
         "https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha (or "
         ".../<repo>/revision/<revision>?...; no '::'; the files are chosen by params.glob)")


class _File(NamedTuple):
    path: str       # in the repository, e.g. images/lurcher/5917/5917_Image_01.jpg
    url: str        # where its bytes are
    class_id: int   # the id of the folder on its path that params.classes names; 0 for a raw


class _Header(NamedTuple):
    height: int
    width: int
    components: int
    bits: int


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _repository(url: str) -> tuple[str, str | None]:
    """(`<origin>/datasets/<owner>/<repo>/resolve/`, the revision the url names or None) of a repo-info url."""
    scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
    host, _, path = rest.partition("/")
    parts = path.rstrip("/").split("/")     # api, datasets, <owner>, <repo>[, revision, <revision>]
    if not (sep and scheme in ("http", "https") and host and all(parts) and parts[:2] == ["api", "datasets"]
            and (len(parts) == 4 or (len(parts) == 6 and parts[4] == "revision"))):
        raise ValueError(f"{TAKES}, got {url}")
    return f"{scheme}://{host}/datasets/{parts[2]}/{parts[3]}/resolve/", parts[5] if len(parts) == 6 else None


def _listing(io: IO, url: str) -> tuple[list[str], str | None]:
    """(every path of the repository, sorted; the commit they are of, when the document states it)."""
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError:      # not JSON, or not text at all
        doc = None
    siblings = doc.get("siblings") if isinstance(doc, dict) else None
    if not isinstance(siblings, list) or not all(
            isinstance(s, dict) and isinstance(s.get("rfilename"), str) and s["rfilename"] for s in siblings):
        raise ValueError(f"{url} is not a Hub repo-info document that lists its files (a JSON object whose "
                         "`siblings` are {\"rfilename\": <path>}, one per file; with expand[] in the url, "
                         f"expand[]=siblings must be there); it starts {data[:80]!r}; {TAKES}")
    sha = doc.get("sha")
    commit = sha if isinstance(sha, str) and len(sha) == 40 and set(sha) <= HEX else None
    return sorted({s["rfilename"] for s in siblings}), commit


def _offer(paths: list[str]) -> str:
    """What the repository offers a glob: its folders, each with the number of files directly in it and their
    name endings."""
    folders: dict[str, Counter[str]] = {}
    for p in paths:
        folder, _, name = p.rpartition("/")
        folders.setdefault(folder + "/" if folder else "(the top folder)", Counter())[
            name.rpartition(".")[2].lower() if "." in name[1:] else "(none)"] += 1
    listed = sorted(folders.items())
    return (f"the repository holds {len(paths)} files in {len(listed)} folders: "
            + "; ".join(f"{f} {sum(c.values())} files ({', '.join(f'{e} x{n}' for e, n in sorted(c.items()))})"
                        for f, c in listed[:LISTED])
            + (f"; ... ({len(listed) - LISTED} more folders)" if len(listed) > LISTED else "")
            + ". A glob is matched against the whole path and its * crosses '/': <folder>/*.jpg takes the "
              "files of a folder and of the folders below it")


def _class_ids(paths: list[str], classes: dict) -> list[int]:
    """The class id of each file: that of the one folder on its path that `classes` names."""
    ids, odd = [], []
    for p in paths:
        named = {f for f in p.split("/")[:-1] if f in classes}
        if len(named) == 1:
            ids.append(classes[named.pop()])
        else:
            odd.append(p)
    if odd:
        raise ValueError(f"params.classes names the folders {sorted(classes)}, and a file's class is the one "
                         f"folder on its path that it names; {len(odd)} of the array's {len(paths)} files have "
                         f"none or several such folders, the first {odd[0]} (its folders: "
                         f"{odd[0].split('/')[:-1]}). Give every "
                         "class folder an id in params.classes, or narrow params.glob to the files that have a "
                         "class")
    return ids


def _choose(paths: list[str], base: str, glob: object, count: int | None, classes: dict | None) -> list[_File]:
    """The array's files in plane order: the paths that the glob matches, sorted."""
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the paths of the repository's files, "
                         f"such as 'images/*.jpg', got {glob!r}; {_offer(paths)}")
    chosen = [p for p in paths if fnmatchcase(p, glob)]
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {_offer(paths)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(chosen)} files "
                         f"({_some(chosen)}); {_offer(paths)}")
    ids = [0] * len(chosen) if classes is None else _class_ids(chosen, classes)
    return [_File(p, base + "/".join(_quote(part) for part in p.split("/")), i) for p, i in zip(chosen, ids)]


def _header(data: bytes, f: _File) -> _Header:
    """A JPEG's frame header (SOFn), found by walking the segments before it; nothing is decoded."""
    if data[:2] != JPEG:
        raise ValueError(f"{f.path} ({f.url}) is not a JPEG: "
                         + (f"{len(data)} bytes that start {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + "; leave it out with a narrower params.glob")
    pos = 2
    while True:
        if len(data) < pos + 10:
            raise ValueError(f"{f.path} ({f.url}): the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{f.path} ({f.url}): no JPEG marker at byte {pos} (found {data[pos:pos + 2]!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{f.path} ({f.url}): the JPEG's frame header gives {h}x{w} (height x width); a "
                                 "height that is defined after the scan (DNL) is not read")
            return _Header(h, w, data[pos + 9], data[pos + 4])
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{f.path} ({f.url}): the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _data(io: IO, f: _File) -> bytes:
    """The file's bytes. It is fetched whole: a JPEG is decoded from its start, these are files of under 1 MiB
    (one block of a range read), and a later job finds the file in the dataset cache."""
    return io.fetch(f.url).read_bytes()


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a canvas: their heights and widths, from every file's header (each file is fetched
    for it, PARALLEL at once), and the smallest canvas that holds them all."""
    def measure(f: _File) -> _Header:
        return _header(_data(io, f), f)

    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(measure, files))
    hs, ws = [h.height for h in heads], [h.width for h in heads]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    sizes = Counter((h.height, h.width) for h in heads).most_common()
    return (f"the {len(files)} files of the array are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} "
            f"wide, in {len(sizes)} different sizes (height x width: "
            + ", ".join(f"{h}x{w} x{n}" for (h, w), n in sizes[:NAMED]) + (", ..." if len(sizes) > NAMED else "")
            + f"); the tallest is {files[kh].path} ({hs[kh]}x{ws[kh]}), the widest {files[kw].path} "
            f"({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Stack:
    """One file per z plane, each at the top left of a canvas of zeros: the picture's samples (R, G, B as c), or
    for a label the file's class id over the picture's height x width. The file of a plane is fetched when the
    plane is read; the last plane is kept, so the three channels and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # a JPEG states no pixel size: its JFIF density is a print density
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[_File], canvas: tuple[int, int], label: bool) -> None:
        self._io, self._files, self._canvas, self._label = io, files, canvas, label
        self.axes = "zyx" if label else "zcyx"
        self._plane_shape = canvas if label else (3, *canvas)
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def header(self, k: int, data: bytes) -> _Header:
        """The header of file k, which must be an 8-bit JPEG of 3 components that fits the canvas."""
        f, (H, W) = self._files[k], self._canvas
        head = _header(data, f)
        if head.components != 3 or head.bits != 8:
            raise ValueError(f"{f.path} ({f.url}) is a JPEG of {head.components} component(s), {head.bits} bits "
                             f"a sample, {head.height}x{head.width} (height x width); this snippet reads 8-bit "
                             "JPEGs of 3 components (R, G, B) only. Leave the file out with a narrower params.glob")
        if head.height > H or head.width > W:
            raise ValueError(f"{f.path} ({f.url}), plane {k}, is {head.height}x{head.width} (height x width), "
                             f"larger than params.canvas {H}x{W}; nothing is cropped. Bind without params.canvas "
                             "once: the error then states the heights and widths of all the array's files and "
                             "the smallest canvas that holds them")
        return head

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            data = _data(self._io, f)
            head = self.header(k, data)
            h, w = head.height, head.width
            plane = np.zeros(self._plane_shape, self.dtype)
            if self._label:
                plane[:h, :w] = f.class_id          # the header is all a label needs of the file
            else:
                tile = np.asarray(imagecodecs.jpeg_decode(data))
                if tile.shape != (h, w, 3) or tile.dtype != self.dtype:
                    raise ValueError(f"{f.path} ({f.url}): a JPEG of {h}x{w} and 3 components by its header, "
                                     f"decoded as {tile.dtype} {tile.shape}, not uint8 ({h}, {w}, 3)")
                plane[:, :h, :w] = np.moveaxis(tile, 2, 0)      # R, G, B as the decoder gives them
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, count, classes = p.get("glob"), p.get("canvas"), p.get("count"), p.get("classes")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the largest height and width among the files")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and k and "/" not in k and _whole(v) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map folder names (one path part each, no '/') to class ids from 1 "
                         f"to 255, such as {{lurcher: 1, wild: 2}}, got {classes!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    url = src.urls[0]
    base, revision = _repository(url)
    paths, commit = _listing(io, url)
    if not paths:
        raise ValueError(f"{url}: the repository's listing (`siblings`) is empty: it holds no file")
    # the revision a url names is one path part as the url writes it, so it is not encoded again
    files = _choose(paths, f"{base}{commit or revision or 'main'}/", glob, count, classes)
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, files)}")
    array = _Stack(io, files, (canvas[0], canvas[1]), classes is not None)
    array.header(0, _data(io, files[0]))        # the first file is a picture this snippet reads, and fits
    return array
