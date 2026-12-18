"""The RGB PNG pictures of one folder of a Hugging Face dataset repository, one file per z plane; and, with
`params.classes`, the class that the folder's name stands for as a label on the same planes.

The Hub serves no directory index for a folder (a GET of `.../resolve/main/<folder>/` is 404), so `io.list` and a
glob url cannot stand for the files. Their names come from the Hub API instead. The one url is the repository's
file listing,

    https://huggingface.co/api/datasets/<namespace>/<name>/revision/<revision>?expand%5B%5D=siblings

a JSON document `{"siblings": [{"rfilename": "<path from the repository's root>"}, ...]}` that names every file
of the repository at that revision in one answer, with a Content-Length, read whole with `io.fetch`. (The Hub's
other listing, `/api/datasets/<repo>/tree/<revision>/<folder>`, comes in pages of at most 1000 entries and names
the next page in a `Link` response header only; `io` hands a snippet a file's bytes and no header, so that
listing cannot be followed past its first page.)

The files of the array are the files directly in `params.folder` (none in a folder below it) whose names
`params.glob` matches, sorted by name as strings; file k is plane k, at
`https://huggingface.co/datasets/<namespace>/<name>/resolve/<revision>/<folder>/<file name>`. Every file is an
8-bit RGB PNG of the height and width of the folder's first file:

- without `classes`: the pictures, `zcyx` uint8, the samples R, G, B as c;
- with `classes` (folder name -> class id): a label, `zyx` uint8 on the same planes, plane k filled with the id
  of the folder's name (the last part of `params.folder`).

`open_array` reads the listing and the first file (for its header). `read` fetches the file of each plane it is
asked for, whole (a patch of a few tens of kB) and decodes it; a label reads no file at all.
"""
import json
import re
from collections import Counter
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
NAMED = 6           # file names an error gives
LISTED = 40         # folders an error lists
# origin, repository id (one or two path parts), revision (a branch, a tag or a commit, percent-encoded)
LISTING = re.compile(r"(https?://[^/?#]+)/api/datasets/([^/?#]+(?:/[^/?#]+)?)/revision/([^/?#]+)(?:\?[^#]*)?")
TAKES = ("this snippet takes one url, the file listing of a Hugging Face dataset repository from the Hub API, "
         "https://huggingface.co/api/datasets/<namespace>/<name>/revision/<revision>?expand%5B%5D=siblings "
         "(<revision> is a branch such as main, a tag or a commit; no '::'; the folder is params.folder and the "
         "files are chosen by params.glob)")


class _File(NamedTuple):
    name: str       # in its folder, e.g. 1020130_row_2240_col_12768.png
    url: str        # where its bytes are


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _some(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _endings(names: list[str]) -> str:
    """The name endings of some files with their numbers, e.g. `png x4569`."""
    endings = Counter(n.rpartition(".")[2].lower() if "." in n else "(none)" for n in names)
    return ", ".join(f"{e} x{n}" for e, n in sorted(endings.items()))


def _listing(io: IO, url: str) -> dict[str, list[str]]:
    """The repository's files by folder: folder path from the root ('' for the root itself) -> the names of the
    files directly in it, sorted as strings."""
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError:
        doc = None
    siblings = doc.get("siblings") if isinstance(doc, dict) else None
    if not isinstance(siblings, list):
        raise ValueError(f"{url} is not a repository's file listing (a JSON object with a list `siblings`; it "
                         f"starts {data[:80]!r}); {TAKES}")
    folders: dict[str, list[str]] = {}
    for entry in siblings:
        path = entry.get("rfilename") if isinstance(entry, dict) else None
        if not isinstance(path, str) or not path or path.endswith("/"):
            raise ValueError(f"{url}: an entry of `siblings` names no file ({str(entry)[:80]!r}); {TAKES}")
        folder, _, name = path.rpartition("/")
        folders.setdefault(folder, []).append(name)
    for names in folders.values():
        names.sort()
    return folders


def _offer(folders: dict[str, list[str]]) -> str:
    """What the repository offers params.folder: every folder that holds files itself, with their number."""
    if not folders:
        return "the repository holds no file"
    listed = sorted(folders.items())
    return (f"the repository holds {sum(map(len, folders.values()))} files in {len(folders)} folder(s): "
            + ", ".join(f"{f or '/ (the root)'!r} ({len(names)} files: {_endings(names)})"
                        for f, names in listed[:LISTED])
            + (", ..." if len(listed) > LISTED else ""))


def _choose(folders: dict[str, list[str]], folder: str | None, glob: str, count: int | None) -> list[str]:
    """The array's file names in plane order: the files directly in the folder that the glob matches, sorted."""
    if folder is None:
        raise ValueError("params.folder is required: the folder whose files are the planes, as its path from the "
                         f"repository's root; {_offer(folders)}")
    names = folders.get(folder)
    where = f"the folder {folder!r}" if folder else "the repository's root"
    if not names:
        below = sorted(f for f in folders if f.startswith(folder + "/")) if folder else []
        raise ValueError(f"params.folder: {where} holds no file itself"
                         + (f" (it holds the folders {_some(below)}, each bound as an array of its own)"
                            if below else "") + f"; {_offer(folders)}")
    offer = f"{where} holds {len(names)} file(s) itself ({_some(names)}; name endings: {_endings(names)})"
    chosen = [n for n in names if fnmatchcase(n, glob)]
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {offer}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(chosen)} files; {offer}")
    return chosen


def _class_id(classes: dict[str, int], folder: str) -> int:
    """The id that `classes` gives the folder's name, the last part of its path."""
    name = folder.rpartition("/")[2]
    if not name:
        raise ValueError("params.classes takes the class from the folder's name, and params.folder is the "
                         "repository's root, which has none; bind a class folder, or leave params.classes out")
    if name not in classes:
        raise ValueError(f"the folder is named {name!r} (the last part of params.folder {folder!r}), which "
                         f"params.classes does not name: it names {sorted(classes)}. The folder's name is the "
                         "class of its files; give it an id in params.classes, or bind the folder without a label")
    return classes[name]


def _size(data: bytes, f: _File) -> tuple[int, int]:
    """(height, width) of an 8-bit RGB PNG, from its IHDR chunk; anything else raises and says what the file is."""
    if data[:8] != PNG:
        raise ValueError(f"{f.name!r} ({f.url}) is not a PNG: "
                         + (f"{len(data)} bytes that start {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + "; leave it out with a narrower params.glob")
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{f.name!r} ({f.url}): a PNG signature and no IHDR chunk after it ({len(data)} bytes)")
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    bits, colour = data[24], data[25]
    if (bits, colour) != (8, 2) or h == 0 or w == 0:
        raise ValueError(f"{f.name!r} ({f.url}) is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, "
                         f"{bits} bits a sample, {h}x{w} (height x width); this snippet reads RGB PNGs of 8 bits "
                         "a sample only. Leave the file out with a narrower params.glob")
    return h, w


class _Folder:
    """One file per z plane: the picture's samples (R, G, B as c), or with a class id that id at every pixel.
    The file of a raw plane is fetched when the plane is read; the last plane is kept, so the three channels and
    the patches of one picture cost one decoding. A label plane costs nothing."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # a PNG states no pixel size (pHYs is a print density), nor does the listing
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[_File], size: tuple[int, int], class_id: int | None):
        self._io, self._files, self._size, self._class = io, files, size, class_id
        self.axes = "zcyx" if class_id is None else "zyx"
        self._plane_shape = size if class_id is not None else (3, *size)
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if self._class is not None:     # the same id on every plane: nothing is read
            planes = np.broadcast_to(np.uint8(self._class), self.shape)
            return np.array(planes[(z, *idx)], dtype=self.dtype)    # IndexError when out of range, like numpy
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Raw plane k as (3, height, width): file k, fetched whole and decoded."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            data = self._io.fetch(f.url).read_bytes()
            if (size := _size(data, f)) != self._size:
                raise ValueError(f"{f.name!r} ({f.url}), plane {k}, is {size[0]}x{size[1]} (height x width), not "
                                 f"the {self._size[0]}x{self._size[1]} of the folder's first file "
                                 f"{self._files[0].name!r}; this snippet reads a folder whose pictures share one "
                                 "size and neither crops nor pads. Leave the file out with a narrower params.glob")
            tile = np.asarray(imagecodecs.png_decode(data))
            if tile.shape != (*size, 3) or tile.dtype != self.dtype:    # e.g. an RGB PNG with a tRNS chunk
                raise ValueError(f"{f.name!r} ({f.url}), plane {k}: an RGB PNG of {size[0]}x{size[1]} by its "
                                 f"header, decoded as {tile.dtype} {tile.shape}, not uint8 {(*size, 3)}")
            self._last = (k, np.ascontiguousarray(np.moveaxis(tile, 2, 0)))     # R, G, B as they are stored
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    folder, glob, count, classes = p.get("folder"), p.get("glob", "*.png"), p.get("count"), p.get("classes")
    if folder is not None and not isinstance(folder, str):
        raise ValueError("params.folder must be a folder's path from the repository's root, such as "
                         f"'dataset_final_6/1' (in quotes where the name is a number), got {folder!r}")
    if not isinstance(glob, str) or not glob or "/" in glob:
        raise ValueError("params.glob must be a pattern over the names of the files directly in the folder (no "
                         f"'/'), such as '*.png', got {glob!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, (str, int)) and not isinstance(k, bool) and _whole(v) and v <= 255
            for k, v in classes.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255, such as "
                         f"{{'1': 1, '2': 2}} or {{benign: 1, malignant: 2}}, got {classes!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    url = src.urls[0]
    m = LISTING.fullmatch(url)
    if m is None:
        raise ValueError(f"{TAKES}, got {url}")
    origin, repo, revision = m.groups()
    folders = _listing(io, url)
    folder = None if folder is None else folder.strip("/")     # '/' and '' are the repository's root
    names = _choose(folders, folder, glob, count)
    # a folder named by a number may be written as one ({1: 1}): names are compared as text
    class_id = None if classes is None else _class_id({str(k): v for k, v in classes.items()}, folder)
    base = f"{origin}/datasets/{repo}/resolve/{revision}/"
    base += "".join(_quote(part) + "/" for part in folder.split("/") if part)
    files = [_File(n, base + _quote(n)) for n in names]
    size = _size(io.fetch(files[0].url).read_bytes(), files[0])     # the first file's header gives the planes' size
    return _Folder(io, files, size, class_id)
