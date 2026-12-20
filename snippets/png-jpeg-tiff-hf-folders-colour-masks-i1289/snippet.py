"""The grey micrographs of one folder of a Hugging Face dataset repository, or the masks of another, one file per z
plane (`zyx`), each file a PNG, a JPEG or a TIFF by its first bytes whatever its name says.

huggingface.co serves no directory index, so no glob url can name the files of a folder there. The array's url is
the repository's file list, a JSON document of the Hub's API that names every file of the repository at a revision
in one request, `https://huggingface.co/api/datasets/<owner>/<name>/revision/<revision>?expand%5B%5D=siblings`, and
`params.files` is a glob over the repository paths. The planes are its matches in natural order (`2.png` before
`10.png`), so `image/<n>.png` and `label/<n>.png` of two folders are the same plane of two arrays. Each file is
read from `<host>/datasets/<owner>/<name>/resolve/<revision>/<path>`, a request of its own.

Without `params.ids` a plane is its file's values, uint8: a file with one sample a pixel as it is, a file with
colour samples (an RGB PNG, a three-component JPEG, an RGB TIFF) where R, G and B are equal on every pixel, as that
one value. With `params.ids` the array is a label: every pixel is the id that the mapping gives its grey value or
its colour, and a value or colour the mapping does not name raises with the colours the file holds and those of a
sample of the array's files.

The array's shape is the first file's; a file of another height or width raises when its plane is read. With
`params.size` the array is the files of exactly that height and width (one array per size): open then reads the
header of every file the glob matches.

`open_array` reads the file list and the first file's header (with `size`, every file's). A plane fetches its file
whole and decodes it whole: a PNG's rows are one deflate stream and a JPEG's one entropy-coded scan.
"""
import json
import math
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

LISTING = re.compile(r"(https?://[^/?#]+)/api/datasets/([^/?#]+/[^/?#]+)/revision/([^/?#]+)(\?[^#]*)?")
LISTING_FORM = "https://huggingface.co/api/datasets/<owner>/<name>/revision/<revision>?expand%5B%5D=siblings"
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
PNG, JPEG, TIFF = "PNG", "JPEG", "TIFF"
# what a file's first bytes say it is; a TIFF is classic or BigTIFF, of either byte order
MAGIC = ((b"\x89PNG\r\n\x1a\n", PNG), (b"\xff\xd8", JPEG), (b"II*\x00", TIFF), (b"MM\x00*", TIFF),
         (b"II+\x00", TIFF), (b"MM\x00+", TIFF))
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
# the JPEG frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # JPEG markers with no length field: TEM, RSTn, SOI
HEAD = 1 << 16          # bytes of a PNG or a JPEG read for its header; a JPEG that has it later is read whole
SHOWN = 5               # files an error names before its list is cut
FOLDERS = 80            # folders an error lists
COLOURS = 16            # colours of one file an error lists
MANY = 64               # a file with more colours than this is a picture or a lossy mask, not a mask of classes
SURVEY = 25             # files an error about colours reads to say what the array's files hold
ID_MAX = 65535          # the largest id (uint16)
FULL = 255              # an opaque alpha
GREY = 0x010101         # a grey value times this is its colour code: R, G and B in one number

Size = tuple[int, int]                  # (height, width)
Head = tuple[str, int, int]             # format by the first bytes, height, width


class _NotRead(ValueError):
    """A file that is not a picture or a mask this snippet reads; the message says what the file is."""


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _ext(path: str) -> str:
    name = path.rpartition("/")[2]
    return "." + name.rpartition(".")[2] if "." in name.strip(".") else "(no extension)"


def _quote(path: str) -> str:
    """A repository path as the path of a url: every byte but letters, digits, `-._~` and `/` percent-encoded
    (`Au@C` is `Au%40C`)."""
    return "".join(ch if ch in UNRESERVED else "".join(f"%{b:02X}" for b in ch.encode()) for ch in path)


def _natural(path: str) -> tuple[list[list[tuple[int, int, str]]], str]:
    """Sort key of a path: folder by folder, digit runs comparing as numbers (9.png before 10.png) and before any
    other text; paths that differ only in how a number is written keep the order of their strings."""
    return [[(0, int(t), "") if "0" <= t[0] <= "9" else (1, 0, t) for t in re.split(r"([0-9]+)", part) if t]
            for part in path.split("/")], path


# -- the repository's file list


def _listing(io: IO, url: str) -> list[str]:
    """The path of every file of the repository at the revision, from the Hub's API in one request."""
    try:
        doc = json.loads(io.fetch(url).read_bytes().decode("utf-8"))
        return [str(s["rfilename"]) for s in doc["siblings"]]
    except (ValueError, KeyError, TypeError) as e:      # no JSON, or not the object the API documents
        raise ValueError(f"{url}: not a Hugging Face repository file list (a JSON object with `siblings`, each "
                         f"with an `rfilename`; the url is {LISTING_FORM}): {type(e).__name__}: {e}") from None


def _offers(paths: list[str]) -> str:
    """The folders of the repository with the files each holds, counted by extension: what a glob chooses from."""
    dirs: dict[str, Counter] = {}
    for p in paths:
        dirs.setdefault(p.rpartition("/")[0] + "/" if "/" in p else "(the root)", Counter())[_ext(p)] += 1
    return _cut([f"{d} ({', '.join(f'{n} {e}' for e, n in sorted(k.items()))})" for d, k in sorted(dirs.items())],
                FOLDERS)


def _files(src: Source, io: IO) -> tuple[list[str], str]:
    """The urls of the array's files in plane order, and what chose them (for messages). The array's url is either
    one repository file list, from which params.files chooses (natural order), or plain file urls in binding
    order."""
    glob = src.params.get("files")
    if not src.urls:
        raise ValueError(f"no urls: the array's url is a repository's file list ({LISTING_FORM}), from which "
                         "params.files chooses the files, or the files' own urls")
    lists = [u for u in src.urls if LISTING.fullmatch(u)]
    if not lists:
        if glob is not None:
            raise ValueError(f"params.files chooses files from a repository's file list, but no url is one "
                             f"({LISTING_FORM}); with plain file urls, leave it out")
        if len(set(src.urls)) != len(src.urls):
            twice = sorted(u for u, n in Counter(src.urls).items() if n > 1)
            raise ValueError(f"the urls name the same file twice: {_cut(twice)}")
        return list(src.urls), "the urls"
    if len(src.urls) != 1:
        raise ValueError(f"a repository file list ({lists[0]}) is the one url of its array: its files are chosen "
                         f"by params.files, not by further urls ({len(src.urls)} given)")
    url = lists[0]
    m = LISTING.fullmatch(url)
    paths = _listing(io, url)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.files is needed with a repository file list: a glob over the repository's file "
                         "paths that chooses the files of one folder, e.g. <folder>/image/[0-9]*.png (fnmatch "
                         f"syntax, case-sensitive, * also crosses /), got {glob!r}. The folders of {url} and their "
                         f"files: {_offers(paths)}")
    found = sorted((p for p in paths if fnmatchcase(p, glob)), key=_natural)
    if not found:
        raise ValueError(f"params.files {glob!r} matches none of the {len(paths)} files of {url}. Its folders and "
                         f"their files: {_offers(paths)}")
    return [f"{m[1]}/datasets/{m[2]}/resolve/{m[3]}/{_quote(p)}" for p in found], f"params.files {glob!r}"


# -- one file: its header and its pixels


def _kind(head: bytes) -> str | None:
    return next((kind for magic, kind in MAGIC if head.startswith(magic)), None)


def _png_size(head: bytes) -> Size:
    """(height, width) from a PNG's IHDR: grey or RGB, with alpha or without, 8 bits a sample."""
    if len(head) < 29 or head[12:16] != b"IHDR":
        raise _NotRead("is a PNG that does not start with an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if bits != 8 or colour not in (0, 2, 4, 6) or not height or not width:
        raise _NotRead(f"is a PNG of {PNG_KINDS.get(colour, f'colour type {colour}')}, {bits} bits a sample, "
                       f"{height}x{width} (height x width); this snippet reads grey and RGB PNGs of 8 bits a "
                       "sample, with alpha or without: no palette, no 16 bit, no 1, 2 or 4 bit")
    return height, width


def _jpeg_size(head: bytes) -> Size | None:
    """(height, width) from a JPEG's frame header (SOFn), walking the segments before it; None when `head`, the
    start of the file, ends before the header does. Nothing is decoded."""
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise _NotRead(f"starts like a JPEG but has no marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise _NotRead(f"is a JPEG whose frame header gives {h}x{w} (height x width); a height that is "
                               "defined after the scan (DNL) is not read")
            if bits != 8 or n not in (1, 3):
                raise _NotRead(f"is a {bits} bit JPEG with {n} components; this snippet reads 8 bit JPEGs with "
                               "one component (grey) or three")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise _NotRead("is a JPEG with no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _tiff(path: Path) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(path)
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise _NotRead(f"starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_size(tif: tifffile.TiffFile) -> Size:
    """(height, width) of a TIFF that holds one picture of 8 bits a sample: grey (min-is-black, 1 sample a pixel,
    or 2 with alpha) or RGB (3 samples, or 4 with alpha); any other TIFF raises and says what the file holds."""
    if not len(tif.pages):
        raise _NotRead("starts like a TIFF but holds no image")
    page = tif.pages[0]
    samples, photometric = int(page.samplesperpixel), int(page.photometric)
    what = (f"is a TIFF of {len(tif.pages)} page(s), the first {tuple(page.shape)} with axes {page.axes!r}, "
            f"{np.dtype(page.dtype).name} samples, {samples} a pixel, photometric "
            f"{getattr(page.photometric, 'name', page.photometric)}")
    if len(tif.pages) != 1 or sorted(page.axes) != sorted("YXS" if samples > 1 else "YX"):
        raise _NotRead(f"{what}; this snippet reads one picture per file, a single page with axes YX or YXS")
    if np.dtype(page.dtype) != np.uint8 or (photometric, samples) not in ((1, 1), (1, 2), (2, 3), (2, 4)):
        raise _NotRead(f"{what}; this snippet reads TIFFs of 8 bits a sample that are grey (photometric "
                       "MINISBLACK, 1 sample a pixel, or 2 with alpha) or RGB (3 samples a pixel, or 4 with alpha)")
    return int(page.imagelength), int(page.imagewidth)


def _head(path: Path, url: str) -> Head:
    """What the fetched file at `path` is by its first bytes, and the height and width its header states; nothing
    is decoded."""
    with open(path, "rb") as fh:
        data = fh.read(HEAD)
    kind = _kind(data)
    try:
        if kind is None:
            raise _NotRead("is not a PNG, a JPEG or a TIFF: " + (f"its first bytes are {data[:8]!r}" if data else
                                                                  "it is empty (0 bytes)"))
        if kind == PNG:
            return kind, *_png_size(data)
        if kind == JPEG:
            size = _jpeg_size(data)
            if size is None and len(data) == HEAD:      # the frame header lies behind an EXIF block or a profile
                size = _jpeg_size(path.read_bytes())
            if size is None:
                raise _NotRead("is a JPEG that ends before a frame header (SOF)")
            return kind, *size
        with _tiff(path) as tif:
            return kind, *_tiff_size(tif)
    except _NotRead as e:
        raise ValueError(f"{url} {e}. A file is a PNG, a JPEG or a TIFF by its first bytes, whatever its name; "
                         "choose a params.files that does not match a file that is none (a macOS sidecar "
                         "._<name> is avoided by a pattern for the first character, [0-9]*.png)") from None


def _decoded(path: Path, url: str, head: Head) -> np.ndarray:
    """The fetched file decoded whole by the decoder of its format: uint8 (height, width) for one sample a pixel,
    (height, width, 3) for colour samples. A file with alpha is read where it is opaque on every pixel."""
    kind, h, w = head
    try:
        if kind == PNG:         # a PNG that names a transparent colour (tRNS) is decoded with an alpha sample
            img = np.asarray(imagecodecs.png_decode(path.read_bytes()))
        elif kind == JPEG:
            img = np.asarray(imagecodecs.jpeg_decode(path.read_bytes()))
        else:
            with _tiff(path) as tif:
                page = tif.pages[0]
                img = np.asarray(page.asarray())
                if img.ndim == 3 and page.axes == "SYX":    # the samples in separate planes
                    img = np.moveaxis(img, 0, 2)
    except MemoryError:
        raise
    except Exception as e:      # whatever a decoder raises for a file that is cut short or damaged
        raise ValueError(f"{url}: a {kind} by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    if img.dtype != np.uint8 or img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] not in (2, 3, 4)):
        raise ValueError(f"{url}: a {kind} decoded as {img.dtype} {img.shape}; this snippet reads 8 bit samples, "
                         "1 to 4 a pixel")
    if img.shape[:2] != (h, w):
        raise ValueError(f"{url}: decoded as {img.shape[0]}x{img.shape[1]} (height x width), but its header "
                         f"states {h}x{w}")
    if img.ndim == 3 and img.shape[2] in (2, 4):        # grey with alpha, RGB with alpha
        alpha = img[:, :, -1]
        clear = alpha != FULL
        if clear.any():
            raise ValueError(f"{url}: {int(clear.sum())} of its {alpha.size} pixels are not opaque (alpha "
                             f"{int(alpha.min())}..{int(alpha.max())}). This snippet reads a file with alpha only "
                             "where it is 255 on every pixel: the file does not say what a transparent pixel is")
        img = img[:, :, 0] if img.shape[2] == 2 else img[:, :, :3]
    return img


# -- colours


def _codes(img: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The colours of a decoded file: (codes, pixels of each, the file as indices into codes). A code is R, G and B
    in one number, R * 65536 + G * 256 + B; a file with one sample a pixel holds the greys (v, v, v)."""
    if img.ndim == 2:
        counts = np.bincount(img.ravel(), minlength=256)
        values = np.flatnonzero(counts)
        index = np.zeros(256, np.intp)
        index[values] = np.arange(len(values))
        return values * GREY, counts[values], index[img]
    code = (img[:, :, 0].astype(np.uint32) << 16) | (img[:, :, 1].astype(np.uint32) << 8) | img[:, :, 2]
    codes, inverse, counts = np.unique(code, return_inverse=True, return_counts=True)
    return codes.astype(np.int64), counts, inverse.reshape(code.shape)


def _key(code: int) -> str:
    """A colour as params.ids names it: the grey value for a grey, else 'R,G,B'."""
    r, g, b = code >> 16, (code >> 8) & 255, code & 255
    return str(r) if r == g == b else f"'{r},{g},{b}'"


def _held(codes: np.ndarray, counts: np.ndarray) -> str:
    """The colours of one file with their pixels, the most frequent first."""
    order = np.argsort(-counts, kind="stable")
    return _cut([f"{_key(int(codes[i]))} ({int(counts[i])} px)" for i in order], COLOURS)


def _ids(value: object) -> dict[int, int]:
    """params.ids as colour code -> id. A key is a grey value (85, or '85') or a colour 'R,G,B'; a grey value
    stands for the colour (v, v, v) too, so one mapping reads a mask stored grey and one stored as RGB."""
    form = ("params.ids must be a mapping of the masks' values to label ids, e.g. {255: 1} or {85: 1, 170: 2, "
            "255: 3} for grey values and {'255,0,0': 1, '0,255,0': 2} for colours 'R,G,B' (each of R, G, B "
            f"0..255; an id is a whole number 0..{ID_MAX}; several keys may share an id)")
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{form}, got {value!r}")
    out: dict[int, int] = {}
    for key, label in value.items():
        parts = [key] if isinstance(key, int) else [p.strip() for p in key.split(",")] if isinstance(key, str) else []
        if isinstance(key, bool) or len(parts) not in (1, 3) or not all(
                isinstance(p, int) or re.fullmatch(r"[0-9]{1,3}", p) for p in parts) or not all(
                0 <= int(p) <= 255 for p in parts):
            raise ValueError(f"{form}; the key {key!r} is neither a grey value nor a colour 'R,G,B'")
        if isinstance(label, bool) or not isinstance(label, int) or not 0 <= label <= ID_MAX:
            raise ValueError(f"{form}; the id of {key!r} is {label!r}")
        r, g, b = (int(p) for p in (parts * 3 if len(parts) == 1 else parts))
        code = (r << 16) | (g << 8) | b
        if out.setdefault(code, label) != label:
            raise ValueError(f"{form}; the colour {_key(code)} is named twice, with the ids {out[code]} and {label}")
    return out


class _Stack:
    """One file per z plane, zyx. Without `ids` the files' grey values (uint8); with `ids` the label ids that the
    mapping gives the files' values or colours (uint8 when every id fits, else uint16)."""
    axes = "zyx"
    access = "plane"            # one file per plane, decoded whole: any y/x region costs that file
    voxel_size_nm = None        # the files of one folder need not share a pixel size, and most state none

    def __init__(self, io: IO, files: list[str], heads: dict[int, Head], size: Size,
                 ids: dict[int, int] | None) -> None:
        self._io, self._files, self._heads, self._size, self._ids = io, files, heads, size, ids
        self.shape = (len(files), *size)
        self.dtype = np.dtype("uint16" if ids and max(ids.values()) > 255 else "uint8")
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: a plane's crops cost one decoding

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        inner = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[inner].copy()    # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0, *np.zeros(self._size, bool)[inner].shape), self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None                   # the plane kept is let go before the next is decoded
            self._last = (k, self._made(k))
        return self._last[1]

    def _image(self, k: int) -> np.ndarray:
        """File k decoded, its header read first where open did not."""
        url = self._files[k]
        path = self._io.fetch(url)
        if k not in self._heads:
            self._heads[k] = _head(path, url)
        return _decoded(path, url, self._heads[k])

    def _made(self, k: int) -> np.ndarray:
        url = self._files[k]
        img = self._image(k)
        if img.shape[:2] != self._size:
            h, w = self._size
            raise ValueError(f"{url} is {img.shape[0]}x{img.shape[1]} (height x width) and the first file of the "
                             f"array ({self._files[0]}) {h}x{w}: an array has one shape, and nothing is padded, "
                             "cropped or resampled. Bind one array per size with params.size: [height, width], "
                             "which keeps the files of exactly that size (open then reads every file's header; a "
                             "size that no file has raises with the sizes that are there and their counts); a raw "
                             "and its label take the same size")
        if self._ids is None:
            if img.ndim == 2:
                return img
            r, g, b = img[:, :, 0], img[:, :, 1], img[:, :, 2]
            if (r == g).all() and (g == b).all():
                return np.ascontiguousarray(r)
            codes, counts, _ = _codes(img)
            raise ValueError(f"{url} has colour samples, and R, G and B differ on some of its pixels: it holds "
                             f"{len(codes)} colour(s), {_held(codes, counts)}. Without params.ids this snippet "
                             "reads grey values, and a file with colour samples only where the three are equal on "
                             "every pixel. For a mask whose colours stand for classes, bind params.ids, a mapping "
                             "of every colour but black to a label id, e.g. {'255,0,0': 1, '0,255,0': 2}"
                             f"{self._survey(len(codes))}")
        codes, counts, index = _codes(img)
        # black is background, id 0, unless the mapping names it
        unknown = [i for i, c in enumerate(codes.tolist()) if c not in self._ids and c != 0]
        if unknown:
            raise ValueError(f"{url} holds {len(unknown)} value(s) or colour(s) that params.ids does not name: "
                             f"{_held(codes[unknown], counts[unknown])}. The file holds {_held(codes, counts)}; "
                             f"params.ids names {_cut([_key(c) for c in self._ids], COLOURS)}. Every value but 0 "
                             "(black, the background, id 0 unless named) must be named, so no annotation is read "
                             f"as background unseen{self._survey(len(codes))}")
        return np.array([self._ids.get(c, 0) for c in codes.tolist()], self.dtype)[index]

    def _survey(self, colours: int) -> str:
        """For an error: the values and colours that a sample of the array's files hold, with the number of files
        each is in. Each file is a request of its own, so at most SURVEY are read, evenly spaced; none when the
        file at hand holds more colours than a mask of classes does."""
        if colours > MANY:
            return (f". A file with more than {MANY} colours is a colour picture, or a mask that was smoothed or "
                    "stored lossy, and this snippet reads neither")
        step = max(1, math.ceil(len(self._files) / SURVEY))
        chosen = range(0, len(self._files), step)
        found: Counter = Counter()
        other = 0
        for k in chosen:
            try:
                codes = _codes(self._image(k))[0].tolist()
            except ValueError:
                other += 1
                continue
            if len(codes) > MANY:
                other += 1
            else:
                found.update(codes)
        which = f"the {len(self._files)} file(s) of the array" if step == 1 else (
            f"{len(chosen)} of the {len(self._files)} files of the array (every {step}th in plane order; the "
            "others were not read)")
        held = _cut([f"{_key(c)} (in {n})" for c, n in sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))], MANY)
        return (f". Across {which}, the values and colours and the number of files that hold each: {held}"
                + (f"; {other} of them could not be read or hold more than {MANY} colours" if other else ""))


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    count, size = src.params.get("count"), src.params.get("size")
    ids = _ids(src.params["ids"]) if "ids" in src.params else None
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of files (z planes), a whole number above 0, got "
                         f"{count!r}")
    if size is not None and not _pair(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    files, chosen = _files(src, io)
    heads: dict[int, Head] = {}
    if size is None:
        heads[0] = _head(io.fetch(files[0]), files[0])      # the array's shape is its first file's
        shape = heads[0][1:]
    else:
        measured = [_head(io.fetch(url), url) for url in files]
        shape = (size[0], size[1])
        kept = [k for k, head in enumerate(measured) if head[1:] == shape]
        if not kept:
            sizes = Counter(head[1:] for head in measured)
            first = {head[1:]: url for url, head in reversed(list(zip(files, measured)))}
            raise ValueError(f"params.size {size} is the size of none of the {len(files)} files that {chosen} "
                             "chooses. Their sizes [height, width], with the number of files of each and a first "
                             "file: " + _cut([f"[{h}, {w}] {n} (e.g. {first[h, w]})"
                                              for (h, w), n in sorted(sizes.items())], 20))
        chosen += f" and params.size {size} (of {len(files)} files that the glob or the urls name)"
        heads = {n: measured[k] for n, k in enumerate(kept)}
        files = [files[k] for k in kept]
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but {chosen} chooses {len(files)} files")
    return _Stack(io, files, heads, shape, ids)
