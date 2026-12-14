"""Masks published as pictures on a flat ground, as 8 bit grey or RGB PNG members of a zip chosen by glob: one
file per z plane (`zyx`, uint8), 0 on the ground and 1 on the objects, which are darker than it.

Some segmentations are published as pictures: the ground painted in one flat value (white, 255, in most files; a
mid grey in others of the same folder) and the objects left in a dark or coloured rendering of the image, so the
file holds no 0 = background value and its R, G and B need not be equal. Each file is read by one rule:

- a pixel's value is its darkest colour sample (the grey sample, or the least of R, G and B);
- the file's ground level is the most frequent such value: the flat paint, 255 in a file with a white ground;
- a pixel is ground (0) where its value is the ground level or lighter, and object (1) where it is darker by any
  amount, the soft rim of an object included.

A file in which no value is frequent enough to be a painted ground (FLAT), or in which much of the picture is
lighter than the most frequent value (LIGHTER), is not such a mask and raises at `read` with the numbers.

`open_array` expands the urls, checks from the zip's directory that mask k belongs to image k (`params.images`)
and reads the first file's PNG header; `read` fetches and decodes the files of the planes it is asked for and
checks each against the first (height, width). A 16 bit or palette file raises at `read` of its plane; so does a
pixel that is not opaque, unless `params.alpha` is ignore.
"""
import struct
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
SHOWN = 5                   # names an error lists before it says how many there are
FLAT = 0.2                  # the ground level must be the value of at least this share of a file's pixels ...
LIGHTER = 0.05              # ... and at most this share of them may be lighter than it


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member name or pattern, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _members(url: str, io: IO) -> tuple[str, str, list[str], list[str], list[str]]:
    """(zip url, pattern, the member urls the url stands for as io.expand orders them, their member names, all
    member names of the zip)."""
    container, pattern = _split(url)
    if pattern is None or not pattern or container.endswith("/"):
        raise ValueError(f"{url}: a url names the masks inside a zip, '<zip url>::<member name or pattern>' "
                         "(fnmatch syntax; `*` also crosses `/`), e.g. 'https://host/data.zip::data/masks/*.png'")
    listing = io.list(container)
    try:
        urls = io.expand(url)
    except ValueError as e:     # a pattern that matches nothing
        raise ValueError(f"{e}; the zip has {_folders(listing)}") from e
    names = [_split(u)[1] or "" for u in urls]
    absent = [n for n in names if n not in set(listing)]        # io.expand hands on a name without wildcards
    if absent:
        raise ValueError(f"{container} has no member {absent[0]!r}; the zip has {_folders(listing)}")
    return container, pattern, urls, names, listing


def _paired(container: str, pattern: str, masks: list[str], listing: list[str], images: list[str]) -> None:
    """Raise unless the images of the zip, sorted by member name as a glob orders them, are the masks' images
    plane by plane: an image's name is its mask's with images[0] replaced by images[1], and the images are the
    members that match the masks' pattern with the same replacement."""
    old, new = images
    if pattern.count(old) != 1:
        raise ValueError(f"params.images' first text {old!r} occurs {pattern.count(old)} times in the url's member "
                         f"pattern {pattern!r}; it must occur there once, as written (not under a wildcard), because "
                         "the same replacement makes the images' pattern from the masks'. The zip has "
                         f"{_folders(listing)}")
    often = [m for m in masks if m.count(old) != 1]
    if often:
        raise ValueError(f"params.images' first text {old!r} must occur once in every mask's member name to be "
                         f"replaced; it occurs {often[0].count(old)} times in {often[0]!r}")
    theirs = pattern.replace(old, new)
    pictures = sorted(n for n in listing if not n.endswith("/") and fnmatchcase(n, theirs))
    if not pictures:
        raise ValueError(f"params.images {images} makes the images' pattern {theirs!r}, which matches no member of "
                         f"{container}; the zip has {_folders(listing)}")
    expected = [m.replace(old, new) for m in masks]
    if expected == pictures:
        return
    lone = [m for m, e in zip(masks, expected) if e not in set(pictures)]
    bare = [p for p in pictures if p not in set(expected)]
    if lone or bare:
        raise ValueError(
            f"the {len(masks)} masks that {pattern!r} matches and the {len(pictures)} images that {theirs!r} "
            f"matches in {container} do not pair one to one: "
            + "; ".join(text for text in (f"{len(lone)} masks have no image ({_some(lone)})" if lone else "",
                                          f"{len(bare)} images have no mask ({_some(bare)})" if bare else "") if text)
            + ". The planes of a label must be the planes of its raw; narrow both patterns to the files that pair")
    k = next(i for i, (e, p) in enumerate(zip(expected, pictures)) if e != p)
    raise ValueError(f"the masks sorted by name and their images sorted by name are not in the same order: plane {k} "
                     f"is the mask {masks[k]!r}, whose image is {expected[k]!r}, but the image of plane {k} is "
                     f"{pictures[k]!r}. Bind the folders whose names sort differently as separate arrays")


def _header(head: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the first HEAD bytes of a PNG that this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (0, 2, 4, 6) or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads 8 "
                         "bit grey and RGB PNGs (a palette file's pixels are indices into a colour table, and 1, 2, "
                         "4 and 16 bit files have other value scales: they belong to other readers)")
    return height, width, depth, kind


class _Masks:
    """One PNG per z plane, read as 0 on its flat ground and 1 on what is darker. The last file decoded is kept, so
    the patches of one plane cost one decoding."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], alpha: bool):
        self._io, self._urls, self._alpha = io, urls, alpha
        height, width, _, _ = _header(self._bytes(0, HEAD), urls[0])
        self.shape = (len(urls), height, width)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of file k (all of it by default): by range where the member is stored, else from the
        staged file (a deflated member is one request for the member)."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(self._io.fetch(self._urls[k]), "rb") as fh:
                return fh.read(n)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._mask(k))
        return self._last[1]

    def _mask(self, k: int) -> np.ndarray:
        """File k as its mask (Y, X): 0 where the darkest colour sample is at the file's ground level (the most
        frequent such value) or above, 1 where it is below."""
        url, first = self._urls[k], self._urls[0]
        data = self._bytes(k)
        height, width, depth, kind = _header(data[:HEAD], url)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {first}; an array has "
                             "one shape, so files of another size go into another array (a narrower pattern, here "
                             "and for the images)")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        colours = 3 if kind in (2, 6) else 1
        samples = a.shape[2] if a.ndim == 3 else 1
        # an alpha sample follows the colours when the file stores one (colour types 4 and 6), and when it names a
        # transparent colour in a tRNS chunk: the decoder then makes the sample, 0 on the pixels of that colour
        if a.ndim not in (2, 3) or a.shape[:2] != (height, width) or a.dtype != self.dtype \
                or samples not in (colours, colours + 1):
            raise ValueError(f"{url}: a {depth} bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        a = a.reshape(height, width, samples)
        lowest = a[..., :colours].min(axis=2)       # a pixel's value: its darkest colour sample
        counts = np.bincount(lowest.ravel(), minlength=256)
        level = int(counts.argmax())                # the ground level: the value most pixels have
        ground = lowest >= level
        if samples > colours and not self._alpha:
            clear = a[..., -1] != 255
            if clear.any():
                alphas = a[..., -1][clear]
                raise ValueError(
                    f"{url}: {int(clear.sum())} of the {height * width} pixels are not opaque (alpha "
                    f"{int(alphas.min())}..{int(alphas.max())}; the colours under them are ground on "
                    f"{int((clear & ground).sum())} and darker than it on {int((clear & ~ground).sum())}), so the "
                    "picture is not its colour samples alone. params.alpha 'ignore' reads the colour samples as "
                    "stored and leaves the alpha out whatever it holds: right where the colours under these pixels "
                    "still show the mask, wrong where the ground is transparent instead of painted")
        flat, lighter = counts[level] / lowest.size, counts[level + 1:].sum() / lowest.size
        if flat < FLAT or lighter > LIGHTER:
            most = np.argsort(-counts, kind="stable")[:3]
            top = ", ".join(f"{int(v)} on {counts[v] / lowest.size:.1%}" for v in most)
            raise ValueError(
                f"{url}: not a mask on a flat ground. The most frequent value of a pixel's darkest colour sample "
                f"is {level}, on {flat:.1%} of the pixels, and {lighter:.1%} of them are lighter than it (the most "
                f"frequent values: {top}). This snippet reads a file whose ground is one painted value that at "
                f"least {FLAT:.0%} of the pixels have and at most {LIGHTER:.0%} exceed, with the objects darker: "
                "an image, a mask whose objects are lighter than its ground (a black ground), or a mask of plain "
                "0 and 255 that is mostly object belongs to another reader")
        return (~ground).astype(np.uint8)


def open_array(src: Source, io: IO) -> Array:
    images, alpha = src.params.get("images"), src.params.get("alpha")
    if images is not None and not (isinstance(images, list) and len(images) == 2 and images[0] != images[1]
                                   and all(isinstance(t, str) and t for t in images)):
        raise ValueError("params.images must be [mask text, image text], two different pieces of text: a mask's "
                         "member name with the first replaced by the second is its image's, e.g. ['/masks/', "
                         f"'/images/'] for data/masks/007.png and data/images/007.png; got {images!r}")
    if alpha not in (None, "ignore"):
        raise ValueError("params.alpha must be 'ignore' (a file's alpha sample is left out whatever it holds) or "
                         f"absent (a file with a pixel that is not opaque raises), got {alpha!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls: list[str] = []
    for url in src.urls:
        container, pattern, members, names, listing = _members(url, io)
        if images is not None:
            _paired(container, pattern, names, listing, images)
        urls += members
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Masks(io, urls, alpha == "ignore")
