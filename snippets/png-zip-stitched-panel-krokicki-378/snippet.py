"""One panel of stitched PNGs: 8-bit RGB files that hold several pictures of one field of view side by side,
all of one width (an input image, its target images and its mask in one file), from zip members chosen by glob
(or plain PNG urls), one file per z plane. `params.panels` says how many panels a file holds and `params.panel`
which of them the array is, counted from the left from 0; the other panels are not part of the array.

The panel is presented in one of two forms:

- without `params.colours`, as a picture: its R, G, B samples on a c axis (`zcyx`, uint8);
- with `params.colours`, as a mask of class ids (`zyx`, uint8): a pixel of `colours[k]` is read as id k, and an
  entry may list several colours that are one class. A colour the table does not list raises at `read`, naming
  the panel's unlisted colours with their pixel counts, so the table is chosen from that error. `unlisted:
  nearest` reads the stray pixels of a mask (at most 1% of a panel) as the listed colour nearest to them.

Two arrays bound over the same files with the same `panels` have the same planes and the same grid, so a picture
panel and the mask panel pair plane for plane and pixel for pixel. `open_array` expands the urls and reads the
first file's PNG header; `read` fetches and decodes the files of the planes it is asked for.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
MAX_COLOURS = 256       # ids are uint8
UNLISTED = ("nearest",)     # params.unlisted
STRAY = 0.01            # the share of a panel's pixels that `unlisted: nearest` reads as their nearest colour
SHOWN = 16              # unlisted colours that an error names, the most frequent first


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e


def _header(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEAD bytes of an 8-bit RGB PNG; any other file raises, saying what it is."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 2 or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "panels of 8 bit RGB PNGs only")
    return height, width


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _keys(colours: object) -> tuple[list[int], list[int]]:
    """params.colours as (colours, ids): one 24-bit number per listed colour (r << 16 | g << 8 | b) and the id
    each is read as, its entry's position in the table. An entry is one colour or a list of colours."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_COLOURS:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_COLOURS} entries, id 0 first, each an "
                         f"[r, g, b] colour or a list of colours that are one class, got {colours!r}. To see a "
                         "panel's colours, bind it with colours [[0, 0, 0]]: the read then raises, naming them")
    keys, ids = [], []
    for k, entry in enumerate(colours):
        group = entry if isinstance(entry, list) and entry and all(isinstance(c, list) for c in entry) else [entry]
        for c in group:
            if not (isinstance(c, list) and len(c) == 3 and all(_whole(v) and 0 <= v <= 255 for v in c)):
                raise ValueError(f"params.colours[{k}] must be [r, g, b] with integers 0..255, or a list of such "
                                 f"colours that are all read as id {k}, got {entry!r}")
            keys.append(c[0] << 16 | c[1] << 8 | c[2])
            ids.append(k)
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice))
    return keys, ids


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _packed(a: np.ndarray) -> np.ndarray:
    """(Y, X, 3) uint8 samples as (Y, X) 24-bit colours."""
    return a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]


def _layout(height: int, width: int, url: str) -> str:
    """What a file offers params.panels and params.panel, for an error message."""
    counts = [n for n in range(1, 33) if width % n == 0]
    square = (f"; panels as wide as they are high would be {width // height} (panels: {width // height})"
              if width % height == 0 and width > height else "")
    return (f"the first file {url} is {height} rows by {width} columns{square}. The width divides evenly into "
            f"{', '.join(str(n) for n in counts)} panels; panel k of n is the columns k * {width} / n to "
            f"(k + 1) * {width} / n - 1, k from 0 at the left. How many pictures a file holds and what each "
            "is comes from the dataset's own description")


class _Panels:
    """One panel of one stitched PNG per z plane. The last file read is kept as the array's planes hold it."""
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], params: dict):
        self._io, self._urls = io, urls
        self._size = _header(self._bytes(0, HEAD), urls[0])         # (height, width) of every file
        height, width = self._size
        panels, panel = params.get("panels"), params.get("panel")
        if not _whole(panels) or panels < 1 or width % panels:
            raise ValueError(f"params.panels must be the number of equally wide panels a file holds side by side, "
                             f"got {panels!r}: {_layout(height, width, urls[0])}")
        if not _whole(panel) or not 0 <= panel < panels:
            raise ValueError(f"params.panel must be the panel to present, 0 to {panels - 1} from the left "
                             f"(panels: {panels}), got {panel!r}: {_layout(height, width, urls[0])}")
        self._panels, self._panel, self._width = panels, panel, width // panels
        self._nearest = params.get("unlisted") == "nearest"
        self._keys: np.ndarray | None = None        # the listed colours in table order, and the id of each
        if params.get("colours") is not None:       # a mask: class ids
            keys, ids = _keys(params["colours"])
            self._keys, self._key_ids = np.asarray(keys, np.int64), np.asarray(ids, np.uint8)
            self._order = np.argsort(self._keys)    # to look a colour up in the sorted table
            self.axes, self._plane_shape = "zyx", (height, self._width)
        else:                                       # a picture: its samples
            self.axes, self._plane_shape = "zcyx", (3, height, self._width)
        self.dtype = np.dtype("uint8")
        self.shape = (len(urls), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[idx].shape),
                            self.dtype)
        return np.stack(planes)

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of file k (all of it by default): by range where the file can be read so (a stored
        member, a plain url), else from the staged file (a deflated member, a server without Range)."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(self._io.fetch(self._urls[k]), "rb") as fh:
                return fh.read(n)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._load(k))
        return self._last[1]

    def _load(self, k: int) -> np.ndarray:
        """The panel of file k: (3, Y, X) samples, or (Y, X) class ids when the binding gives a colour table."""
        url = self._urls[k]
        data = self._bytes(k)
        size = _header(data[:HEAD], url)
        if size != self._size:
            raise ValueError(f"{url} is {size[0]}x{size[1]} (height x width), but the first file {self._urls[0]} "
                             f"is {self._size[0]}x{self._size[1]}; an array has one shape, and a panel is a "
                             "share of the width. Name the files of one size as urls of their own, in every "
                             "array bound over them")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        if a.shape != (*size, 3) or a.dtype != np.uint8:
            raise ValueError(f"{url}: an 8 bit RGB PNG of {size[0]}x{size[1]} decoded to {a.dtype} {a.shape}, "
                             "which is not what its header says (a tRNS chunk, which names a transparent colour, "
                             "adds an alpha sample that this snippet does not read)")
        panel = a[:, self._panel * self._width:(self._panel + 1) * self._width]
        if self._keys is None:
            return np.ascontiguousarray(np.moveaxis(panel, 2, 0))
        return self._ids(panel, a, url)

    def _ids(self, panel: np.ndarray, image: np.ndarray, url: str) -> np.ndarray:
        """A (Y, X, 3) panel as (Y, X) class ids. A colour that is not in the table raises, or with `unlisted:
        nearest` and on at most STRAY of the pixels becomes the id of the listed colour nearest to it."""
        packed = _packed(panel)
        found, inverse, count = np.unique(packed, return_inverse=True, return_counts=True)
        at = np.minimum(np.searchsorted(self._keys[self._order], found), len(self._keys) - 1)
        listed = self._keys[self._order][at] == found
        ids = np.where(listed, self._key_ids[self._order][at], 0).astype(np.uint8)      # of each colour found
        if not listed.all():
            bad = ~listed
            n_bad = int(count[bad].sum())
            if not self._nearest or n_bad > STRAY * packed.size:
                raise ValueError(self._unlisted(url, image, packed.size, found[bad], count[bad]))
            # squared distance in R, G, B from every unlisted colour found to every listed one; of two equally
            # near, the one listed first (the lower id)
            d = sum((((found[bad].astype(np.int64)[:, None] >> s) & 255) - ((self._keys[None, :] >> s) & 255)) ** 2
                    for s in (16, 8, 0))
            ids[bad] = self._key_ids[np.argmin(d, axis=1)]
        return ids[inverse.reshape(packed.shape)]

    def _unlisted(self, url: str, image: np.ndarray, size: int, found: np.ndarray, count: np.ndarray) -> str:
        """The error for a panel with colours the table lacks: what the table and the panel are chosen by."""
        n_bad = int(count.sum())
        order = np.argsort(-count, kind="stable")[:SHOWN]      # most pixels first, then by colour
        named = ", ".join(f"{_rgb(int(found[i]))} ({int(count[i])} px)" for i in order)
        more = (f", and {len(found) - SHOWN} more colours ({n_bad - int(count[order].sum())} px)"
                if len(found) > SHOWN else "")
        each = []       # every panel's number of colours: a mask has a few, a photograph thousands
        for p in range(self._panels):
            n = len(np.unique(_packed(image[:, p * self._width:(p + 1) * self._width])))
            each.append(f"panel {p}: {n}")
        if not self._nearest:
            advice = ("Append each colour that is a class to the table (the ids already given keep their "
                      "meaning); a colour that is another shade of a listed class goes into that class's entry, "
                      "which then is a list of colours ([[255, 0, 0], [236, 0, 0]]). If what is left are stray "
                      "pixels of a mask (a few pixels of in-between shades), params.unlisted: nearest reads them "
                      f"as the listed colour nearest to them, on at most {STRAY:.0%} of a panel's pixels")
        else:
            advice = (f"params.unlisted: nearest reads at most {STRAY:.0%} of a panel's pixels as their nearest "
                      "listed colour, and this is more: append the colours that are classes to the table, a "
                      "second shade of a class in that class's entry ([[255, 0, 0], [236, 0, 0]])")
        # the colours come first: a report may keep only the start of an error
        return (f"{url}, panel {self._panel} of {self._panels}: {n_bad} of {size} pixels ({n_bad / size:.3%}) "
                f"have a colour that params.colours does not list, {len(found)} such colours: {named}{more}. "
                f"{advice}. A panel with thousands of colours is a photograph, not a mask; the colours in each "
                f"panel of this file: {', '.join(each)}")


def open_array(src: Source, io: IO) -> Array:
    unlisted = src.params.get("unlisted")
    if unlisted not in (None, *UNLISTED):
        raise ValueError(f"params.unlisted must be 'nearest' (a pixel whose colour params.colours does not list is "
                         "read as the listed colour nearest to it, on at most "
                         f"{STRAY:.0%} of a panel's pixels) or absent (such a pixel raises), got {unlisted!r}")
    if unlisted is not None and src.params.get("colours") is None:
        raise ValueError("params.unlisted goes with params.colours (the mask form); without a colour table the "
                         "panel is presented as its R, G, B samples")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Panels(io, urls, dict(src.params))
