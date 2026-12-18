"""The class of each JPEG that a glob picks from the members of a zip, as a label: one member per z plane, the
plane filled with the id that `params.classes` gives the folder the member lies in.

Written for deposits that keep one picture per object in a folder per class (`cedar/cedar_..._0003.jpg`,
`dust/dust_..._0001.jpg`), where the folder's name is the only annotation of a picture. The pictures themselves
are read by `jpeg-zip-glob`; this snippet makes the label that pairs with them, and chooses and orders the
members as that snippet does: each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>`),
`params.glob` is an fnmatch pattern over the member names of each, and the matches of a zip are its planes in
the order of their sorted names, zip after zip in binding order.

A member's folder is the last folder of its path (`cedar` for `cedar/a.jpg` and for `set1/cedar/a.jpg`).
`params.classes` maps folder names to ids from 1 to 255; a matched member in a folder it does not name raises,
with the folders the matches lie in.

The array is `zyx` uint8 (`yx` when the glob matches one member, as jpeg-zip-glob has no z then), each plane the
height x width that the JPEG's frame header states. `open_array` reads each zip's directory and the frame
header of the first member. `read` reads the frame header of each plane it is asked for (once) and raises on a
member that is no JPEG or of another size than the first; no picture is decoded.
"""
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
HEAD = 1 << 16      # the bytes of a member read first for its frame header; the rest only when it lies further in
LISTED = 40         # folders an error lists


def _folder(name: str) -> str:
    """The folder a member lies in, the last one of its path; '' for a member at the zip's root."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _frame(data: bytes, whole: bool, where: str) -> tuple[int, int] | None:
    """(height, width) from a JPEG's frame header (SOFn), found by walking the segments before it; nothing is
    decoded. None when `data` is only the start of the member (`whole` false) and ends before the header."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{where} is not a JPEG: " + (f"it starts {data[:4]!r}" if data else "it is empty")
                         + "; leave it out with a narrower params.glob (anchor the pattern at the folder, "
                         "'cedar/*.jpg': a bare '*.jpg' also matches macOS sidecars such as '__MACOSX/cedar/._a.jpg')")
    pos = 2
    while True:
        if len(data) < pos + 10:
            if not whole:
                return None
            raise ValueError(f"{where}: the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{where}: no JPEG marker at byte {pos} (found {data[pos:pos + 2]!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{where}: the JPEG's frame header gives {h}x{w} (height x width); a height "
                                 "that is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{where}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


class _Classes:
    """One member per z plane, the plane filled with its folder's class id. Nothing of a member is read but its
    frame header, once, when its plane is first asked for: it says that the plane is a picture of the size the
    array states."""
    access = "plane"            # the cost of a region is one header, whatever its y and x
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[tuple[ZipFile, str, str]], ids: list[int]):
        self._files = files                         # (open zip, its url, member name), one per z plane
        self._ids = np.array(ids, self.dtype)       # the class id of each plane
        self._size = self._header(0)                # (height, width) of every plane
        self._checked = {0}                         # the planes whose header was read and agrees
        n = len(files)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + self._size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the shape that y and x cut out of a plane, by numpy's own rules (an IndexError when out of range)
        cut = np.broadcast_to(self.dtype.type(0), self._size)[region.get("y", slice(None)),
                                                              region.get("x", slice(None))].shape
        z = region.get("z", slice(None)) if "z" in self.axes else 0
        if not isinstance(z, slice):
            k = range(len(self._files))[z]          # IndexError when out of range, like numpy
            self._check(k)
            return np.full(cut, self._ids[k], self.dtype)
        planes = range(len(self._files))[z]
        for k in planes:
            self._check(k)
        out = np.empty((len(planes), *cut), self.dtype)
        out[...] = self._ids[z].reshape(-1, *(1,) * len(cut))
        return out

    def _where(self, k: int) -> str:
        return f"{self._files[k][1]}::{self._files[k][2]}"

    def _header(self, k: int) -> tuple[int, int]:
        """(height, width) of member k from its frame header: the member's first HEAD bytes, or all of it when
        the header lies further in (after a large EXIF or ICC segment)."""
        z, _, name = self._files[k]
        with z.open(name) as f:
            data = f.read(HEAD)
        size = _frame(data, len(data) >= z.getinfo(name).file_size, self._where(k))
        if size is None:
            size = _frame(z.read(name), True, self._where(k))
        assert size is not None
        return size

    def _check(self, k: int) -> None:
        if k not in self._checked:
            size = self._header(k)
            if size != self._size:
                raise ValueError(f"{self._where(k)}, plane {k}, is {size[0]}x{size[1]} (height x width) by its "
                                 f"frame header and the first member, {self._where(0)}, {self._size[0]}x"
                                 f"{self._size[1]}; all members of one array must agree. Bind the members of "
                                 "each size as an array of their own with a narrower params.glob")
            self._checked.add(k)


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(names: list[str], path: bool) -> str:
    """The folders the members lie in, each with the number of members and what their names end in. `path`: the
    whole path of a folder, as a glob is anchored at it; otherwise its last part, which is the class."""
    held: dict[str, Counter[str]] = {}
    for n in names:
        folder = n.rpartition("/")[0] + "/" if path else _folder(n)
        base = n.rpartition("/")[2]
        held.setdefault(folder, Counter())["." + base.rpartition(".")[2] if "." in base else "no ending"] += 1
    shown = [f"{folder or '(the root of the zip)'!r} ({sum(ends.values())} member(s): "
             + ", ".join(f"{e} x{c}" for e, c in sorted(ends.items())) + ")"
             for folder, ends in sorted(held.items())[:LISTED]]
    return ", ".join(shown) + (f", ... ({len(held)} folders)" if len(held) > LISTED else "")


def _classes(value: object) -> dict[str, int]:
    """params.classes as folder name -> id. YAML reads a folder named 0 or 12 as a number: it is taken as the
    name '0' or '12'."""
    def whole(v: object) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    if not (isinstance(value, dict) and value and all(
            (isinstance(k, str) or whole(k)) and whole(v) and 1 <= v <= 255 for k, v in value.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255, such as "
                         f"{{cedar: 1, cedar_brst: 2, dust: 3}}, got {value!r}")
    classes = {str(k): v for k, v in value.items()}
    if len(classes) != len(value):
        raise ValueError(f"params.classes names a folder twice, as a number and as text: {value!r}")
    return classes


def open_array(src: Source, io: IO) -> Array:
    glob = src.params.get("glob")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'cedar/*.jpg', got {glob!r}")
    classes = _classes(src.params.get("classes"))
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError(f"the urls name no zip: {list(src.urls)}")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[ZipFile, str, str]] = []
    for url in urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; its {len(members)} members lie "
                             f"in the folders {_folders(members, True)}")
        files += [(z, url, n) for n in names]
    missing = sorted({_folder(n) for _, _, n in files} - set(classes))
    if missing:
        raise ValueError(f"params.classes gives no id to {missing}: the {len(files)} members that params.glob "
                         f"{glob!r} matches lie in the folders {_folders([n for _, _, n in files], False)}, and "
                         f"params.classes names {sorted(classes)}. The folder a member lies in (the last of its "
                         "path) is its class: give each of these folders an id from 1 to 255, or narrow "
                         "params.glob to the folders that are classes")
    return _Classes(files, [classes[_folder(n)] for _, _, n in files])
