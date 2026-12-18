"""The class of each picture of a zip of class folders, as a label: one z plane per picture file (JPEG or PNG),
filled with the id that the binding gives the name of the folder the file lies in (`zyx`, uint8).

It is the label of a raw that `jpeg-png-zip-rgb-glob` reads from the same zip with the same glob: the planes are
chosen and ordered exactly as that snippet does it (the members `params.glob` matches, folder entries left out,
sorted by name as strings within a zip, the zips in binding order), so plane k of the label is the class of
picture k of the raw. A file's class is the name of its parent folder (`9` for `images/dataset_train/9/a.png`),
which `params.classes` maps to an id from 1 to 255. A plane holds that id at every pixel: the class is of the
whole picture.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another). An
array has one shape, so every picture must have the first one's height and width. `open_array` reads each zip's
directory and the header of the first picture. `read` reads the header of the picture of each plane it is asked
for (a PNG's IHDR, a JPEG's frame header: its first bytes, nothing is decoded) and checks its size.
"""
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
HEAD = 24           # a PNG's signature (8), the IHDR chunk's length and type (8), its width and height (8)
CHUNK = 4096        # what a JPEG is read in while its frame header is looked for
NAMED = 6           # names an error gives
LISTED = 40         # folders an error lists


class _File(NamedTuple):
    zip: ZipFile    # the open zip that holds it
    url: str        # that zip's url
    name: str       # the member's name
    class_id: int   # the id params.classes gives its folder's name


def _some(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _counted(counts: Counter) -> str:
    """Names with the number of files of each, sorted by name, at most LISTED of them."""
    items = sorted(counts.items())
    return (", ".join(f"{name!r} ({n} file{'s' if n != 1 else ''})" for name, n in items[:LISTED])
            + (f", ... ({len(items)} in all)" if len(items) > LISTED else ""))


def _sidecar(name: str) -> bool:
    """A file that macOS adds to a zip beside the real ones: the `__MACOSX/` copies and `._name` files that hold
    Finder attributes, and `.DS_Store`. None is a picture, whatever its name ends in."""
    base = name.rpartition("/")[2]
    return name.startswith("__MACOSX/") or "/__MACOSX/" in name or base.startswith("._") or base == ".DS_Store"


def _offer(url: str, members: list[str]) -> str:
    """What a zip offers a glob: its files by folder path and by name ending, the macOS sidecars counted apart."""
    real = [n for n in members if not _sidecar(n)]
    folders = Counter(n.rpartition("/")[0] + "/" if "/" in n else "(the zip's root)" for n in real)
    endings = Counter(n.rpartition(".")[2].lower() if "." in n.rpartition("/")[2] else "(none)" for n in real)
    side = len(members) - len(real)
    return (f"{url} holds {len(real)} files"
            + (f" (and {side} macOS sidecar files, __MACOSX/... , ._* and .DS_Store, which are no pictures)"
               if side else "")
            + f", in the folders {_counted(folders)}; name endings: "
            + ", ".join(f"{e} x{n}" for e, n in sorted(endings.items()))
            + f"; e.g. {_some(sorted(real))}. Write params.glob as an fnmatch pattern over these member names, "
              "anchored at the pictures' top folder ('*' also crosses '/'), the same as the paired raw's")


def _jpeg_size(f: BinaryIO, start: bytes, name: str) -> tuple[int, int]:
    """(height, width) from a JPEG's frame header (SOFn), found by walking the segments before it; the file is
    read up to that header and nothing is decoded."""
    data = bytearray(start)

    def have(n: int) -> bool:
        while len(data) < n:
            more = f.read(max(n - len(data), CHUNK))
            if not more:
                return False
            data.extend(more)
        return True

    pos = 2
    while True:
        if not have(pos + 4):
            raise ValueError(f"{name}: the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {bytes(data[pos:pos + 2])!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2)
            if not have(pos + 9):
                raise ValueError(f"{name}: the JPEG ends after {len(data)} bytes, inside its frame header")
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _size(f: BinaryIO, name: str) -> tuple[int, int]:
    """(height, width) of the picture `f` starts, told to be a PNG or a JPEG by its first bytes, not its name."""
    start = f.read(HEAD)
    if start[:8] == PNG:
        if len(start) < HEAD or start[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG signature and no IHDR chunk after it (starts {start!r})")
        w, h = int.from_bytes(start[16:20], "big"), int.from_bytes(start[20:24], "big")
        if h == 0 or w == 0:
            raise ValueError(f"{name}: a PNG whose header states {h}x{w} (height x width), no image")
        return h, w
    if start[:3] == JPEG:
        return _jpeg_size(f, start, name)
    raise ValueError(f"{name} is neither a JPEG nor a PNG: "
                     + (f"it starts {start[:8]!r}" if start else "it is empty (0 bytes)")
                     + "; it is no picture, so leave it out with a narrower params.glob (on the paired raw too)")


class _ClassPlanes:
    """One picture file per z plane, each plane filled with the class id of the file's folder. A plane is
    returned once its file's header was read and states the first file's height and width."""
    access = "plane"            # one file per z plane; any region of a plane costs that file's header
    voxel_size_nm = None        # a JPEG's JFIF density and a PNG's pHYs are print sizes, not pixel sizes
    axes = "zyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[_File]):
        self._files = files
        self._plane_shape = self._header(0)             # (Y, X); every file must match it
        self.shape = (len(files), *self._plane_shape)
        self._checked = {0}                             # the planes whose file's header was read and fits

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")       # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z], idx)     # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(self.dtype.type(0), self._plane_shape)[idx].shape), self.dtype)
        return np.stack(planes)

    def _name(self, k: int) -> str:
        return f"{self._files[k].url}::{self._files[k].name}"

    def _header(self, k: int) -> tuple[int, int]:
        """(height, width) of file k, from its first bytes: a deflated member is inflated that far only."""
        with self._files[k].zip.open(self._files[k].name) as f:
            return _size(f, self._name(k))

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region `idx` of plane k: the class id of file k, wherever file k is a picture of the array's
        height and width."""
        if k not in self._checked:
            size = self._header(k)
            if size != self._plane_shape:
                raise ValueError(f"{self._name(k)}: a picture of {size[0]}x{size[1]} (height x width), but the "
                                 f"first file {self._name(0)} is {self._plane_shape[0]}x{self._plane_shape[1]}; "
                                 "all files of one array must agree, as they must for the paired raw "
                                 "(jpeg-png-zip-rgb-glob), so bind each size as its own array with a glob that "
                                 "matches its files only")
            self._checked.add(k)
        # only the region asked for is made, not the plane
        return np.array(np.broadcast_to(self.dtype.type(self._files[k].class_id), self._plane_shape)[idx])


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folder(url: str, name: str) -> str:
    """The name of the folder that holds the member directly: where a deposit of class folders keeps the class."""
    parts = name.split("/")
    if len(parts) < 2 or not parts[-2]:
        raise ValueError(f"{url}::{name} lies at the zip's root, in no folder, so no folder name gives its class; "
                         "this snippet reads the class of a file from the folder it lies in. Narrow params.glob "
                         "to the files in class folders")
    return parts[-2]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, classes, count = src.params.get("glob"), src.params.get("classes"), src.params.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError("params.glob must be a member name pattern such as 'images/*/*.png', the paired raw's, "
                         f"got {glob!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and _whole(v) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map folder names (as text: a folder named 0 is written '0', in "
                         "quotes) to class ids from 1 to 255 (0 is 'no class'), such as {'0': 1, '1': 2} or "
                         f"{{healthy: 1, infected: 2}}, got {classes!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("no url: this snippet takes the url of each zip that holds the pictures, the paired "
                         "raw's urls")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    chosen: list[tuple[ZipFile, str, str]] = []                 # (open zip, its url, member name) per z plane
    for url in urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]      # folder entries are never planes
        if glob is None:
            raise ValueError("params.glob is needed: the pattern that chooses the picture files among the zip's "
                             f"members, each one z plane; {_offer(url, members)}")
        # the planes of jpeg-png-zip-rgb-glob, in its order: the matches sorted by name as strings, zip by zip
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(url, members)}")
        if side := [n for n in names if _sidecar(n)]:
            raise ValueError(f"params.glob {glob!r} matches {len(side)} macOS sidecar files of {url} (e.g. "
                             f"{_some(side)}): __MACOSX/ copies, ._* files and .DS_Store hold Finder attributes "
                             "and are no pictures, though a sidecar is named as its picture is and lies in a "
                             "folder of the same name. They must not become planes, here or in the paired raw: "
                             f"anchor the glob at the pictures' top folder; {_offer(url, members)}")
        chosen += [(z, url, n) for n in names]

    folders = Counter(_folder(url, n) for _, url, n in chosen)
    lie = (f"the {len(chosen)} files that params.glob {glob!r} matches lie in folders named "
           f"{_counted(folders)} (the folder that holds a file directly, e.g. {chosen[0][2]!r})")
    if classes is None:
        raise ValueError("params.classes is needed: a mapping of folder name -> class id from 1 to 255 (0 is 'no "
                         f"class'), e.g. {{{', '.join(f'{f!r}: {i}' for i, f in enumerate(sorted(folders)[:3], 1))}"
                         f"}}; {lie}")
    if missing := sorted(set(folders) - set(classes)):
        raise ValueError(f"params.classes gives no id to the folder name(s) {_some(missing)}: it names "
                         f"{sorted(classes)}; {lie}. A folder's name is the class of its files: give every one "
                         "an id, or narrow params.glob (on the paired raw too) to the folders that have one")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls and params.glob {glob!r} choose {len(chosen)} "
                         f"files; {lie}")
    return _ClassPlanes([_File(z, url, n, classes[_folder(url, n)]) for z, url, n in chosen])
