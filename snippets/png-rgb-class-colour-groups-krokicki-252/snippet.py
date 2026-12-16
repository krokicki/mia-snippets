"""One colour-coded mask PNG per file (8-bit RGB, flat colours), from plain URLs, zip members or files chosen by
glob, stacked along z. Every pixel's colour is replaced by its class id, and several colours may be one class:
the binding's `classes` lists, for each id in turn, the exact colours painted for it. It is for masks in which
one class has a different exact colour from file to file (each annotator or session with its own red and green),
so that a table of one colour per id would split a class.

The table is the binding's, not collected from the files: a colour has the same id in every file. A pixel whose
colour no entry lists raises at `read`, and the error lists every colour of that file with its pixel count and
its id, so the table is completed from it; without `classes` the open raises with the colours of a few files.
Nothing is mapped to a nearest colour. `open_array` reads the first file's header only; `read` fetches and
decodes the files it needs, one file per z plane.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33             # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
RGB = 2                 # IHDR colour type of a truecolour PNG without alpha
MAX_IDS = 255           # ids are uint8 and NO_ID is kept free
NO_ID = 255             # the lookup table's value for a colour no entry of params.classes lists
STRIP = 1 << 22         # pixels mapped at a time, so a large mask costs its decoded samples and little more
SHOWN = 16              # colours of one file named in an error; a file with more is not a flat-colour mask
SURVEYED = 5            # files whose colours the error for a missing params.classes counts
NAMED = 6               # file names listed in an error about pairing


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _table(classes: object) -> np.ndarray:
    """params.classes as a lookup table: 24-bit colour (r << 16 | g << 8 | b) -> id, NO_ID where unlisted."""
    how = ("params.classes must be a list with one entry per class id, id 0 (the background) first, each entry "
           "the list of the [r, g, b] colours painted for that id, e.g. [[[0, 0, 0]], [[255, 0, 0], "
           "[214, 24, 24]], [[0, 255, 9]]]")
    if not isinstance(classes, list) or not 1 <= len(classes) <= MAX_IDS:
        raise ValueError(f"{how}; got {classes!r}")
    table = np.full(1 << 24, NO_ID, np.uint8)
    seen: dict[int, int] = {}       # colour -> id
    for k, entry in enumerate(classes):
        if not isinstance(entry, list) or not entry:
            raise ValueError(f"{how}; entry {k} is {entry!r}")
        for c in entry:
            if not (isinstance(c, list) and len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c)):
                raise ValueError(f"{how}; entry {k} holds {c!r}, which is not [r, g, b] with integers 0..255")
            key = c[0] << 16 | c[1] << 8 | c[2]
            if key in seen:
                raise ValueError(f"params.classes lists the colour {_rgb(key)} twice (ids {seen[key]} and {k}); "
                                 "a colour has one id")
            seen[key] = k
            table[key] = k
    return table


def _plane_shape(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEADER bytes of an 8-bit RGB PNG; any other file raises."""
    if head[:8] != PNG:
        raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
    if len(head) < HEADER or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{url}: PNG does not start with a 13-byte IHDR chunk")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour != RGB or depth != 8:
        raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}; this snippet reads 8-bit RGB "
                         "masks (colour type 2) only. A palette PNG's ids are its stored indices "
                         "(png-palette-index-glob); a greyscale PNG's are its values "
                         "(image-tiles-glob-krokicki-9)")
    return height, width


def _packed(a: np.ndarray) -> np.ndarray:
    """(Y, X, 3) uint8 samples as (Y, X) 24-bit colours."""
    p = a[:, :, 0].astype(np.uint32) << 16
    p |= a[:, :, 1].astype(np.uint32) << 8
    p |= a[:, :, 2]
    return p


def _colours(a: np.ndarray) -> list[tuple[int, int]]:
    """Every colour of a decoded file as (colour, pixels), most pixels first."""
    count: dict[int, int] = {}
    rows = max(1, STRIP // max(1, a.shape[1]))
    for y in range(0, a.shape[0], rows):
        for key, n in zip(*np.unique(_packed(a[y:y + rows]), return_counts=True)):
            count[int(key)] = count.get(int(key), 0) + int(n)
    return sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))


def _name(url: str) -> str:
    """The file's name without its folders and its extension: what pairs a mask with its image."""
    name = url.rsplit("::", 1)[-1].rstrip("/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


class _ClassPlanes:
    def __init__(self, io: IO, urls: list[str], table: np.ndarray | None):
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None        # the last file decoded, as ids
        self._plane_shape = _plane_shape(self._head(urls[0]), urls[0])     # every file must match
        self.dtype = np.dtype(np.uint8)
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, read by
        self.voxel_size_nm = None       # range (stored member, plain url) or staged (deflated member)
        if table is None:
            raise ValueError(self._survey())
        self._table = table

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) class ids."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        ids = self._ids(self._decode(k), self._urls[k])
        self._last = (k, ids)
        return ids

    def _decode(self, k: int) -> np.ndarray:
        """File k as (Y, X, 3) uint8 samples."""
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        shape = _plane_shape(data[:HEADER], url)
        if shape != self._plane_shape:
            raise ValueError(f"{url}: {shape} differs from the first file's {self._plane_shape} (y, x); all "
                             "files of one array must agree")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.shape != shape + (3,) or a.dtype != np.uint8:
            raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not uint8 {shape + (3,)} as its header "
                             "says (a tRNS chunk adds an alpha sample, which this snippet does not read)")
        return a

    def _head(self, url: str) -> bytes:
        try:
            with self._io.open(url) as fh:
                return fh.read(HEADER)
        except NeedsFetch:
            with self._io.fetch(url).open("rb") as fh:
                return fh.read(HEADER)

    def _ids(self, a: np.ndarray, url: str) -> np.ndarray:
        """(Y, X, 3) colours as (Y, X) ids; raises when a colour has no id."""
        out = np.empty(a.shape[:2], np.uint8)
        rows = max(1, STRIP // max(1, a.shape[1]))
        for y in range(0, a.shape[0], rows):
            out[y:y + rows] = self._table[_packed(a[y:y + rows])]
        if (out == NO_ID).any():
            raise ValueError(self._unlisted(a, url))
        return out

    def _unlisted(self, a: np.ndarray, url: str) -> str:
        """The error for a file with a colour that params.classes does not list: every colour of the file."""
        colours = _colours(a)
        missing = [(key, n) for key, n in colours if self._table[key] == NO_ID]
        if len(colours) > SHOWN:
            return (f"{url}: {len(colours)} colours, {len(missing)} of them not listed in params.classes (e.g. "
                    f"{', '.join(_rgb(key) for key, _ in missing[:4])}); this does not look like a mask of flat "
                    "colours (anti-aliased or JPEG-blurred borders, a photograph), which is all this snippet "
                    "reads")
        named = ", ".join(f"{_rgb(key)} {n} px ({self._id(key)})" for key, n in colours)
        return (f"{url}: {sum(n for _, n in missing)} of {a.shape[0] * a.shape[1]} pixels have a colour that no "
                f"entry of params.classes lists: {', '.join(f'{_rgb(key)} ({n} px)' for key, n in missing)}. "
                f"The file's colours: {named}. Add each unlisted colour to the entry of the class it is painted "
                "for, or as a new entry at the end (the ids already given keep their meaning)")

    def _id(self, key: int) -> str:
        return "no id" if self._table[key] == NO_ID else f"id {int(self._table[key])}"

    def _survey(self) -> str:
        """The error for a missing params.classes: the colours of SURVEYED files spread through the stack."""
        n = len(self._urls)
        picks = sorted({round(i * (n - 1) / (SURVEYED - 1)) for i in range(SURVEYED)}) if n > SURVEYED else range(n)
        lines = []
        for k in picks:
            colours = _colours(self._decode(k))
            more = f", and {len(colours) - SHOWN} more colours" if len(colours) > SHOWN else ""
            lines.append(f"plane {k} ({self._urls[k].rsplit('::', 1)[-1]!r}): "
                         + ", ".join(f"{_rgb(key)} {px} px" for key, px in colours[:SHOWN]) + more)
        return ("params.classes is missing: it lists, for each class id in turn (id 0, the background, first), "
                "the [r, g, b] colours painted for that id, e.g. [[[0, 0, 0]], [[255, 0, 0], [214, 24, 24]], "
                f"[[0, 255, 9]]]. The colours of {len(lines)} of the {n} files: " + "; ".join(lines)
                + ". Other files may hold further colours: a read of a file with a colour that no entry lists "
                "raises and names that file's colours")


def _expand(urls: tuple[str, ...] | list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _check_pairs(urls: list[str], pair_urls: object, io: IO) -> None:
    """Raises unless the files of `pair_urls` are as many as `urls` and have the same names plane for plane."""
    if not isinstance(pair_urls, list) or not pair_urls or not all(isinstance(u, str) for u in pair_urls):
        raise ValueError(f"params.pair_urls must be the list of the paired array's urls, got {pair_urls!r}")
    mine = [_name(u) for u in urls]
    theirs = [_name(u) for u in _expand(pair_urls, io, "params.pair_urls")]
    if mine == theirs:
        return
    only_mine = sorted(set(mine) - set(theirs))
    only_theirs = sorted(set(theirs) - set(mine))
    first = next((k for k, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
    at = (f"plane {first} is {mine[first]!r} here and {theirs[first]!r} there" if first < min(len(mine), len(theirs))
          else f"the first {first} planes agree")
    raise ValueError(f"the urls name {len(mine)} files and params.pair_urls {len(theirs)}, and their names "
                     f"(without folders and extension) do not pair plane for plane: {at}; only in the urls: "
                     f"{only_mine[:NAMED]}{' ...' if len(only_mine) > NAMED else ''}; only in params.pair_urls: "
                     f"{only_theirs[:NAMED]}{' ...' if len(only_theirs) > NAMED else ''}")


def open_array(src: Source, io: IO) -> Array:
    classes = src.params.get("classes")
    table = None if classes is None else _table(classes)       # a wrong table raises before any request
    urls = _expand(src.urls, io, "the urls")
    if src.params.get("pair_urls") is not None:
        _check_pairs(urls, src.params["pair_urls"], io)
    return _ClassPlanes(io, urls, table)
