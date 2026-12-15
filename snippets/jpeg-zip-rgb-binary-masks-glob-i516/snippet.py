"""Black-and-white masks saved as colour JPEGs (three samples per pixel, each a copy of one grey plane), chosen
by glob from the members of a zip: one mask per z plane, 1 where that grey is 128 or more and 0 elsewhere.

Two things stand between such a file and a label. It has three components, though the mask has one plane: the
red, green and blue of every pixel are equal, and this snippet checks that they are before it takes one. And
JPEG is lossy, so a mask drawn as 0 and 255 comes back with a few greys next to each (0 to 2 and 253 to 255 in
the files this was written for, and 193 to 197 on the rim of the regions of one of them). Read as stored, those
are five to ten "classes"; this snippet gives the two the mask was drawn with.

Each url names one zip (`<zip url>` or `<outer zip url>::<inner zip member>`); `params.glob` picks the masks
inside it, sorted by member name, which is the order `jpeg-zip-glob` gives the pictures. `params.images` names
the pictures' pattern and has open check, from the zip's directory alone, that plane k of the masks belongs to
plane k of the pictures. `open_array` reads each zip's directory and the header of the first mask; `read`
decodes the planes it needs.
"""
import re
import struct
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

THRESHOLD = 128         # a pixel is 1 where the grey is at least this
MID = (64, 192)         # the greys [64, 192) that a 0/255 mask keeps next to none of through JPEG
MAX_MID = 0.05          # a file with a larger share of them is a picture, not a binary mask
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # the markers of a frame header (SOF0 ... SOF15)
BARE = frozenset(range(0xD0, 0xD9)) | {0x01}                # markers with no length after them
SHOWN = 5               # names an error quotes of each kind
ROWS = 30               # rows (a folder and a kind of name) an error lists
KINDS = 12              # a folder with more kinds of name than this is listed as one row


class _Masks:
    def __init__(self, files: list[tuple[ZipFile, str, str]], size: tuple[int, int]):
        self._files = files                             # (open zip, its url, member name), one per z plane
        self._size = size                               # (Y, X) of the first mask; every file must match
        self._last: tuple[int, np.ndarray] | None = None    # the last mask made: the crops of one plane share it
        n = len(files)
        self.axes = "zyx" if n > 1 else "yx"
        self.shape = ((n,) if n > 1 else ()) + size
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, not a pixel size
        self.access = "plane"           # one file per plane: any y/x region costs decoding that whole mask

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._mask(0)[y, x]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._mask(range(len(self._files))[z])[y, x]     # IndexError like numpy
        planes = [self._mask(k)[y, x] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self._size, np.uint8)[y, x]                # an empty z range, as numpy
        return np.empty((0, *blank.shape), np.uint8)

    def _mask(self, k: int) -> np.ndarray:
        """Mask k as 0/1 (Y, X), checked against the first file."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        z, url, name = self._files[k]
        what = f"{url}::{name}"
        data = z.read(name)                 # zipfile inflates the member and checks its CRC
        height, width, parts = _frame(data, what)   # refuses what is neither colour nor grey before it is decoded
        if (height, width) != self._size:
            raise ValueError(f"{what} is {height} x {width} (height x width), the first mask "
                             f"{self._size[0]} x {self._size[1]}; all masks of one array must have one size. "
                             "Does params.glob match files of another kind as well?")
        grey = _grey(np.asarray(imagecodecs.jpeg_decode(data)), (height, width), parts, what)
        mid = int(np.count_nonzero((grey >= MID[0]) & (grey < MID[1])))
        if mid > MAX_MID * grey.size:
            raise ValueError(f"{what}: {mid / grey.size:.1%} of its pixels are greys from {MID[0]} to {MID[1] - 1} "
                             f"(stored values {int(grey.min())} to {int(grey.max())}); a binary mask saved as JPEG "
                             f"has next to none (at most {MAX_MID:.0%} are taken), so this is a picture or a mask "
                             "of several classes, which this snippet does not threshold. Does params.glob name "
                             "the masks?")
        mask = (grey >= THRESHOLD).astype(np.uint8)
        self._last = (k, mask)
        return mask


def _grey(img: np.ndarray, size: tuple[int, int], parts: int, what: str) -> np.ndarray:
    """The one grey plane (Y, X) of a decoded mask: the image itself for a grey JPEG, and for a colour JPEG the
    plane its three samples are copies of. Samples that differ anywhere raise."""
    if img.dtype != np.uint8 or img.shape != (size if parts == 1 else (*size, 3)):
        raise ValueError(f"{what}: decoded as {img.dtype} {img.shape}, its header says uint8 {size} with {parts} "
                         "component(s)")
    if parts == 1:
        return img
    red, green, blue = img[..., 0], img[..., 1], img[..., 2]
    differ = (red != green) | (green != blue)
    n = int(np.count_nonzero(differ))
    if n:
        spread = int((img.max(axis=-1).astype(np.int16) - img.min(axis=-1))[differ].max())
        raise ValueError(f"{what}: the red, green and blue of a pixel differ in {n / differ.size:.2%} of its pixels "
                         f"(by up to {spread} of 255), so it is not one grey plane saved as colour. This snippet "
                         "reads black-and-white masks whose three samples are equal in every pixel; a picture, or "
                         "marks drawn in colour over one, is not thresholded. Does params.glob name the masks, not "
                         "the pictures?")
    return red


def _frame(data: bytes, what: str) -> tuple[int, int, int]:
    """(height, width, components) of an 8-bit JPEG of one or three components, from its frame header; any other
    file raises."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (starts {data[:8]!r}); params.glob names the JPEG masks")
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                  # a fill byte before the marker
            i += 1
        elif marker in BARE:
            i += 2
        elif marker in FRAME and i + 10 <= len(data):
            bits, height, width, parts = struct.unpack_from(">BHHB", data, i + 4)
            if parts not in (1, 3):
                raise ValueError(f"{what} is a JPEG of {parts} components ({height} x {width}); this snippet reads "
                                 "masks saved as colour (3 components, all equal) or as grey (1 component)")
            if bits != 8:
                raise ValueError(f"{what} is a {bits}-bit JPEG; this snippet reads 8-bit masks only")
            return height, width, parts
        elif marker in (0xDA, 0xD9) or marker in FRAME:     # the scan, or the end, before any whole frame header
            break
        else:
            i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    raise ValueError(f"{what}: no JPEG frame header in its {len(data)} bytes (cut short or damaged)")


def _fixed(glob: str) -> tuple[str, str]:
    """The text of a pattern before its first wildcard and after its last one: what every match starts and ends
    with."""
    first = min((glob.index(ch) for ch in "*?[" if ch in glob), default=len(glob))
    if first == len(glob):
        return glob, ""
    return glob[:first], glob[max(first, *(glob.rfind(ch) for ch in "*?]")) + 1:]


def _keys(names: list[str], glob: str) -> list[str]:
    """What is left of each name between the pattern's fixed start and end: the part that pairs a mask with its
    picture."""
    start, end = _fixed(glob)
    return [n[len(start):len(n) - len(end)] for n in names]


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _offers(url: str, members: list[str]) -> str:
    """What a zip holds that is named as a JPEG, for an error: the choices of a pattern. One row per folder and
    kind of name (the name with each run of digits written `#`), since masks, pictures and other images may share
    a folder and differ in their names only."""
    kinds: dict[str, dict[str, list[str]]] = {}
    for n in sorted(members):
        if n.lower().endswith((".jpg", ".jpeg")):
            folder, _, base = n.rpartition("/")
            kinds.setdefault(folder, {}).setdefault(re.sub(r"[0-9]+", "#", base), []).append(base)
    if not kinds:
        return f"{url} has no member named .jpg or .jpeg among its {len(members)}: {_quote(sorted(members))}"
    rows = []
    for folder, by_kind in kinds.items():
        where = repr(folder + "/") if folder else "(top level)"
        if len(by_kind) > KINDS:
            names = sorted(base for bases in by_kind.values() for base in bases)
            rows.append(f"{where} {len(names)} with names of {len(by_kind)} kinds (e.g. {names[0]!r})")
        else:
            rows += [f"{where} {kind!r} {len(bases)} (e.g. {bases[0]!r})" for kind, bases in by_kind.items()]
    more = f"; ... ({len(rows)} rows in all)" if len(rows) > ROWS else ""
    return (f"{url} holds these .jpg/.jpeg members, by folder and kind of name (# stands for a run of digits): "
            + "; ".join(rows[:ROWS]) + more)


def _check_pairs(url: str, glob: str, masks: list[str], images: str, pictures: list[str]) -> None:
    """Raise unless mask k and picture k, each list sorted by member name, are the same name between their
    pattern's fixed start and end."""
    if set(masks) & set(pictures):
        raise ValueError(f"{url}: params.glob {glob!r} and params.images {images!r} match the same members "
                         f"({_quote(sorted(set(masks) & set(pictures)))}); images names the pictures the masks "
                         "were drawn on, glob the masks")
    mask_keys, picture_keys = _keys(masks, glob), _keys(pictures, images)
    if mask_keys == picture_keys:
        return
    how = (f"{url}: the {len(masks)} masks of params.glob {glob!r} and the {len(pictures)} pictures of "
           f"params.images {images!r} do not pair. A mask belongs to the picture whose name is the same between "
           f"its pattern's fixed start and end ({_fixed(glob)[0]!r} ... {_fixed(glob)[1]!r} for the masks, "
           f"{_fixed(images)[0]!r} ... {_fixed(images)[1]!r} for the pictures)")
    lone_masks = [n for n, k in zip(masks, mask_keys) if k not in set(picture_keys)]
    lone_pictures = [n for n, k in zip(pictures, picture_keys) if k not in set(mask_keys)]
    if lone_masks or lone_pictures:
        raise ValueError(f"{how}: {len(lone_masks)} masks have no picture"
                         + (f" ({_quote(lone_masks)})" if lone_masks else "")
                         + f" and {len(lone_pictures)} pictures no mask"
                         + (f" ({_quote(lone_pictures)})" if lone_pictures else "")
                         + f". What is left of the names to pair them by: {_quote(mask_keys)} of the masks, "
                         f"{_quote(picture_keys)} of the pictures; when the same text is left on one side only "
                         "(a prefix such as '00'), write it into both patterns or neither")
    k = next(i for i, (a, b) in enumerate(zip(mask_keys, picture_keys)) if a != b)
    raise ValueError(f"{how}; every mask has its picture, but sorted by member name they come in another order: "
                     f"plane {k} is the mask {masks[k]!r} and the picture {pictures[k]!r}")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def open_array(src: Source, io: IO) -> Array:
    glob, images = src.params.get("glob"), src.params.get("images")
    for key, value in (("glob", glob), ("images", images)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as 'masks/*.jpg', got {value!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the masks (at most one '::'); the pattern "
                             "for the masks inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[ZipFile, str, str]] = []
    for url in urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        if glob is None:
            raise ValueError("params.glob is needed: the pattern of the masks' member names (fnmatch; `*` also "
                             f"crosses `/`), e.g. 'masks/*.jpg'. {_offers(url, members)}")
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member matches params.glob {glob!r}. {_offers(url, members)}")
        if images is not None:
            pictures = sorted(n for n in members if fnmatchcase(n, images))
            if not pictures:
                raise ValueError(f"no member matches params.images {images!r}. {_offers(url, members)}")
            _check_pairs(url, glob, names, images, pictures)
        files += [(z, url, n) for n in names]
    z, url, name = files[0]
    height, width, _ = _frame(z.read(name), f"{url}::{name}")
    return _Masks(files, (height, width))
