"""Binary masks saved as 8-bit JPEG or PNG pictures, grey or grey kept in three colour samples, one file per
plane, from plain URLs, zip members or globs over either, as one uint8 array of 0 and 1: `yx` for one file, `zyx`
for several (z is the order of the files). JPEG and PNG files may be mixed in one array; a file is told by its
first bytes, not by its name.

A binary mask saved as JPEG no longer holds two values: the compression leaves greys near 0 and near 255, and in
a three-component file it may leave a little colour as well. A pixel is 1 where the value is 128 or more, half
the range, and 0 elsewhere. A file with three samples is read only when all three give the same mask; the samples
need not be equal.

What is not such a mask raises and says what it is: a picture (more than one pixel in twenty from 64 to 191), a
file whose samples fall on different sides of 128 (a mask drawn in colours), a CMYK or 12-bit JPEG, a palette,
16-bit or low bit depth PNG, a PNG with transparent pixels, a JPEG cut short.

`open_array` reads the header of the first file only (its size). Every file must have that size; one that
differs raises when its plane is read. `params.images` has open check, from the names alone, that plane k of the
masks is the mask of plane k of the pictures.
"""
import struct
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8\xff"
PNG = b"\x89PNG\r\n\x1a\n"
ZIP = b"PK\x03\x04"
HEAD = 1 << 16          # bytes of the first file read at open, where only its header is wanted
FOREGROUND = 128        # a pixel is 1 where its value is at least this
MIDDLE = (64, 192)      # values from 64 up to 191: a binary mask has next to none there
MIDDLE_SHARE = 20       # a plane with more than 1 pixel in this many in MIDDLE is not a binary mask
END = b"\xff\xd9"       # a JPEG's end-of-image marker
PNG_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGBA"}
PICTURES = (".jpg", ".jpeg", ".png")
SHOWN = 5               # names an error lists of each kind
READS = ("this snippet reads binary masks saved as 8-bit JPEG (1 or 3 components) or 8-bit PNG (grey or RGB) "
         "files")

Size = tuple[int, int]  # (height, width)


def _frame(data: bytes) -> tuple[int, int, int, int, int] | None:
    """(precision, height, width, components, offset) from the frame header (SOFn) of the JPEG whose first bytes
    are `data`, `offset` being where that header starts, or None when the frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:          # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X, Nf
            if i + 10 > len(data):
                return None
            precision, height, width, components = struct.unpack(">BHHB", data[i + 4:i + 10])
            return precision, height, width, components, i
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:                                                   # a segment (APPn, DQT, DHT, ...): skip its length
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(data: bytes, url: str, whole: bool) -> tuple[str, Size] | None:
    """("JPEG" or "PNG", (height, width)) of the file whose first bytes are `data` (all of them when `whole`), or
    None when a JPEG's frame header lies past them. Raises on a file this snippet does not read, saying what it
    is, and on a whole JPEG that does not reach its end marker."""
    if data[:8] == PNG:
        if len(data) < 26 or data[12:16] != b"IHDR":
            raise ValueError(f"{url}: a PNG without its header chunk ({len(data)} bytes)")
        width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
        if depth != 8 or kind not in (0, 2, 4, 6):
            raise ValueError(f"{url} is a PNG of {depth} bits, {PNG_TYPES.get(kind, f'colour type {kind}')}, "
                             f"{height}x{width} (height x width); {READS}, and does not turn palette indices, "
                             "16-bit values or 1/2/4-bit values into a mask")
        return "PNG", (height, width)
    if data[:3] != JPEG:
        raise ValueError(f"{url} is neither a JPEG nor a PNG (it starts {data[:8]!r}); {READS}")
    try:
        frame = _frame(data)
    except (ValueError, struct.error) as e:
        raise ValueError(f"{url}: not a readable JPEG header ({e})") from None
    if frame is None:
        if whole:
            raise ValueError(f"{url}: a JPEG without a frame header")
        return None
    precision, height, width, components, offset = frame
    if precision != 8 or components not in (1, 3):
        what = {4: " (a CMYK picture)"}.get(components, "")
        raise ValueError(f"{url} is a JPEG of {precision} bits and {components} components{what}, "
                         f"{height}x{width} (height x width); {READS}")
    # Image data never holds the two bytes of END, and the thumbnail of an EXIF block lies before the frame header
    if whole and data.find(END, offset) < 0:
        raise ValueError(f"{url}: the JPEG has no end-of-image marker after its {len(data)} bytes, so it is cut "
                         "short; a decoder fills the missing part with grey, which is not read as a mask")
    return "JPEG", (height, width)


def _mask(data: bytes, url: str) -> np.ndarray:
    """The whole file `data` as a uint8 (Y, X) mask of 0 and 1."""
    kind, size = _header(data, url, whole=True)
    try:
        a = np.asarray(imagecodecs.png_decode(data) if kind == "PNG" else imagecodecs.jpeg_decode(data))
    except Exception as e:      # the decoder's own error types: a cut or damaged file
        raise ValueError(f"{url}: the {kind} could not be decoded ({type(e).__name__}: {e})") from None
    if a.ndim == 2:
        a = a[:, :, None]
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[:2] != size or not 1 <= a.shape[2] <= 4:
        raise ValueError(f"{url} decoded as {a.dtype} {a.shape}, not uint8 values of the {_show(size)} its "
                         "header gave")
    if a.shape[2] in (2, 4):    # a PNG's alpha sample (colour types 4 and 6, or a tRNS chunk)
        clear = int(np.count_nonzero(a[:, :, -1] < 255))
        if clear:
            raise ValueError(f"{url} is a PNG with {clear} pixels that are not opaque (alpha below 255). Whether "
                             "a transparent pixel is mask or background is not something the file says, so "
                             "this snippet does not read it")
        a = a[:, :, :-1]        # opaque everywhere: the alpha says nothing
    pixels = size[0] * size[1]
    middle = int(np.count_nonzero(((a >= MIDDLE[0]) & (a < MIDDLE[1])).any(axis=2)))
    if middle * MIDDLE_SHARE > pixels:
        raise ValueError(f"{url} is not a binary mask: {middle} of its {pixels} pixels "
                         f"({100 * middle / pixels:.1f}%) have a value from {MIDDLE[0]} to {MIDDLE[1] - 1} (its "
                         f"values run from {int(a.min())} to {int(a.max())}). A binary mask saved as a picture "
                         "holds values near 0 and near 255; this snippet does not threshold a picture")
    on = a >= FOREGROUND
    mask = on[:, :, 0]
    if a.shape[2] == 3:         # grey kept as RGB: the samples must give one mask, whatever colour JPEG left
        apart = on.any(axis=2) & ~on.all(axis=2)
        count = int(np.count_nonzero(apart))
        if count:
            y, x = (int(v) for v in np.argwhere(apart)[0])
            raise ValueError(f"{url}: its three samples do not give one mask: at {count} of {pixels} pixels "
                             f"they lie on different sides of {FOREGROUND}, e.g. {a[y, x].tolist()} (red, "
                             f"green, blue) at y={y}, x={x}. This snippet reads a grey mask kept in three "
                             "samples, not a mask drawn in colours")
    return mask.astype(np.uint8)


def _show(size: Size) -> str:
    return f"{size[0]}x{size[1]}"


class _Masks:
    access = "plane"            # one file per plane: any y/x region costs decoding that whole file
    voxel_size_nm = None        # JFIF density, EXIF resolution and a PNG's pHYs are print sizes, not pixel sizes
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, urls: list[str], size: Size):
        self._io, self._urls, self._size = io, urls, size
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + size
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: crops of one plane share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[idx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx]      # IndexError when out of range, as numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._size, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as a uint8 (Y, X) mask of 0 and 1."""
        last = self._last
        if last is not None and last[0] == k:
            return last[1]
        url = self._urls[k]
        mask = _mask(_bytes(self._io, url), url)
        if mask.shape != self._size:
            raise ValueError(f"{url} is {_show(mask.shape)} (height x width), not the {_show(self._size)} of the "
                             f"first file {self._urls[0]}; the files of one array are planes of one size, so "
                             "bind files of another size as another array")
        self._last = (k, mask)
        return mask


def _bytes(io: IO, url: str, head: int | None = None) -> bytes:
    """The file's bytes, or its first `head`: by range where the file can be read so, else staged whole (a
    deflated zip member, a server without Range)."""
    try:
        with io.open(url) as fh:
            return fh.read() if head is None else fh.read(head)
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _expand(io: IO, urls: list[str], what: str) -> list[str]:
    """Each glob url as its files, sorted by name, the urls in the order given; a file named twice raises."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        twice = sorted(u for u, n in Counter(out).items() if n > 1)
        raise ValueError(f"{what} (after glob expansion) name the same file twice: {', '.join(twice[:SHOWN])}")
    return out


def _stem(url: str) -> str:
    """What pairs a mask with its picture: the file's name without its folders and without its extension."""
    name = url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _some(urls: list[str]) -> str:
    return ", ".join(urls[:SHOWN]) + (f" and {len(urls) - SHOWN} more" if len(urls) > SHOWN else "")


def _paired(masks: list[str], pictures: list[str]) -> None:
    """Raises unless mask k and picture k have the same stem for every k."""
    ours, theirs = [_stem(u) for u in masks], [_stem(u) for u in pictures]
    if ours == theirs:
        return
    start = f"params.images: the urls give {len(masks)} masks and params.images {len(pictures)} pictures"
    lone_masks = [u for u, s in zip(masks, ours) if s not in set(theirs)]
    lone_pictures = [u for u, s in zip(pictures, theirs) if s not in set(ours)]
    if lone_masks or lone_pictures:
        parts = []
        if lone_masks:
            parts.append(f"{len(lone_masks)} masks have no picture of their name: {_some(lone_masks)}")
        if lone_pictures:
            parts.append(f"{len(lone_pictures)} pictures have no mask of their name: {_some(lone_pictures)}")
        raise ValueError(f"{start}; {'; '.join(parts)}. A mask belongs to the picture whose file name is the "
                         "same up to its extension; give urls and patterns that leave the others out")
    counts, others = Counter(ours), Counter(theirs)
    several = sorted(s for s in counts if counts[s] != others[s])
    if several:
        raise ValueError(f"{start}; these names (without extension) are not once in each: "
                         f"{', '.join(several[:SHOWN])}, e.g. {several[0]!r} for {counts[several[0]]} masks and "
                         f"{others[several[0]]} pictures")
    k = next(i for i, (a, b) in enumerate(zip(ours, theirs)) if a != b)
    raise ValueError(f"{start} of the same names in another order: plane {k} is the mask {masks[k]} and the "
                     f"picture {pictures[k]}. Give both arrays the same patterns in the same order")


def _zip_folders(io: IO, url: str) -> str:
    """What to say of a url that names a zip where a mask file was due: its folders that hold pictures."""
    start = f"{url} is a zip, not a mask file: name the masks in it as `<zip url>::<fnmatch pattern>`"
    if "::" in url:
        return f"{start} (a zip inside a zip is not read)"
    folders: dict[str, list[str]] = {}
    for name in sorted(io.list(url)):
        if name.lower().endswith(PICTURES):
            folders.setdefault(name[:name.rfind("/") + 1], []).append(name[name.rfind("/") + 1:])
    shown = [f"{folder!r} {len(names)} (e.g. {names[0]!r})" for folder, names in list(folders.items())[:30]]
    more = f" and {len(folders) - 30} more folders" if len(folders) > 30 else ""
    return f"{start}. Its folders that hold .jpg, .jpeg or .png members: {', '.join(shown) or 'none'}{more}"


def open_array(src: Source, io: IO) -> Array:
    urls = _expand(io, list(src.urls), "the urls")      # a glob url as its files, sorted by name
    if not urls:
        raise ValueError("the binding names no url: give the mask files, one per plane")
    images = src.params.get("images")
    if images is not None:
        if isinstance(images, str):
            images = [images]
        if not (isinstance(images, list) and images and all(isinstance(i, str) for i in images)):
            raise ValueError("params.images must be the list of urls the raw array is bound with (plain urls, "
                             f"zip members or globs), got {images!r}")
        _paired(urls, _expand(io, images, "params.images"))
    head = _bytes(io, urls[0], HEAD)
    if head[:4] == ZIP:
        raise ValueError(_zip_folders(io, urls[0]))
    found = _header(head, urls[0], whole=False)
    if found is None:           # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
        found = _header(_bytes(io, urls[0]), urls[0], whole=True)
    return _Masks(io, urls, found[1])
