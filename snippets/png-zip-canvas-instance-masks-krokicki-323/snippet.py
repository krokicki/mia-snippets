"""8 bit RGB images of differing height and width (PNG, or JPEG whatever the name: the first bytes say which),
members of one zip, one image per z plane (zcyx, R, G, B as c); or, with `params.images`, the instance masks of those images: one binary grey PNG per object, of ITS
IMAGE's height and width, named `<image stem>_<n>.png` (or `<image stem>_<n>_.png`) in a folder beside the
image's folder, merged into one uint16 plane of instance ids per image (zyx).

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (H - h) // 2 and column (W - w) // 2, with 0 around them, and the ids of its masks are
placed the same way. The planes of both forms are the images sorted by member name; an image without a mask file
is a background plane, so a label has as many planes as its raw.

Every url is `<zip url>::<member name or glob>`, all of one zip. `open_array` reads the zip's directory and no
file (unless `canvas` is missing: the error then states the images' sizes from their headers). The zip is read
by range, a plane's files in one request.
"""
import re
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
HEAD = 1 << 18                      # bytes of an image read for its height and width: a JPEG's Exif block precedes them
SPAN = 8 << 20                      # the masks of one image are read in one request when they lie within this
MASK = re.compile(r"(.*)_(\d+)_?")  # a mask's file name without `.png`: <image stem>_<n>, or <image stem>_<n>_
MAX_ID = 65535                      # label planes are uint16
SHOWN = 12                          # names or sizes listed in an error


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    name = member.rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _beside(member: str) -> str:
    """The folder that holds the member's folder: an image and its masks lie in two folders of one such folder."""
    return member.rpartition("/")[0].rpartition("/")[0]


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
        count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} folders)" if len(shown) > 40 else "")


class _Zip:
    """The zip at `url`, read by range through io's block cache (staged whole where the server has no Range)."""

    def __init__(self, io: IO, url: str):
        self.url = url
        try:
            self._zip = ZipFile(io.open(url))
        except NeedsFetch:
            self._zip = ZipFile(io.fetch(url))
        self.names = sorted(n for n in self._zip.namelist() if not n.endswith("/"))

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def read(self, members: list[str]) -> list[bytes]:
        """The members' bytes, inflated and CRC-checked by zipfile. Each member's stored bytes are asked of io in
        one read, and those of all the members together when they lie within SPAN, so that io makes one request
        where zipfile's own reads (4 KiB at a time) would make one per 1 MiB block."""
        infos = [self._zip.getinfo(m) for m in members]
        spans = [(i.header_offset, i.header_offset + 30 + len(i.filename.encode()) + len(i.extra) + i.compress_size)
                 for i in infos]
        if max(e for _, e in spans) - min(s for s, _ in spans) <= SPAN:
            spans = [(min(s for s, _ in spans), max(e for _, e in spans))]
        fp = self._zip.fp           # zipfile seeks before each of its own reads, so moving fp here is safe
        for start, end in spans:
            fp.seek(start)
            fp.read(end - start)
        return [self._zip.read(i) for i in infos]

    def size(self, member: str) -> tuple[int, int]:
        """(height, width) an image member's header states, from the first block of the member."""
        with self._zip.open(member) as f:
            size = _size(f.read(HEAD), self.name(member))
        return size or _size(self.read([member])[0] + bytes(9), self.name(member)) or (0, 0)


def _ihdr(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) of a PNG from its first 26 bytes."""
    if data[:8] != PNG or len(data) < 26:
        raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r})")
    return int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big"), data[24], data[25]


def _size(data: bytes, name: str) -> tuple[int, int] | None:
    """(height, width) from the start of a PNG or JPEG file, told apart by the first bytes; None when a JPEG's
    frame header lies beyond `data`."""
    if data[:2] != JPEG:
        return _ihdr(data, name)[:2]
    at = 2
    while at + 9 <= len(data) and data[at] == 0xFF:
        marker, length = data[at + 1], int.from_bytes(data[at + 2:at + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):     # a start of frame: its lines, samples
            return int.from_bytes(data[at + 5:at + 7], "big"), int.from_bytes(data[at + 7:at + 9], "big")
        at += 1 if marker == 0xFF else 2 + length                           # a fill byte, or a whole segment
    return None


def _rgb(data: bytes, name: str) -> np.ndarray:
    """An 8 bit RGB image as (3, Y, X): a PNG or a JPEG, told apart by the first bytes and not by the name. A PNG's
    alpha sample that is 255 in every pixel is dropped; any other alpha, a grey or palette file, or another bit
    depth raises."""
    if data[:2] == JPEG:
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.ndim != 3 or a.shape[2] != 3 or a.dtype != np.uint8:
            raise ValueError(f"{name}: the JPEG decoded as {a.dtype} {a.shape}, not uint8 (Y, X, 3); this snippet "
                             "reads 8 bit RGB images")
        return np.ascontiguousarray(np.moveaxis(a, 2, 0))
    _, _, depth, colour = _ihdr(data, name)
    if depth != 8 or colour not in (2, 6):
        raise ValueError(f"{name}: a PNG of colour type {colour}, {depth} bit; this snippet reads 8 bit RGB images "
                         "(colour type 2, or 6 with an alpha that is 255 everywhere; 0 is grey, 3 a palette, 4 "
                         "grey with alpha)")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim == 3 and a.shape[2] == 4:
        if int(a[:, :, 3].min()) != 255:
            raise ValueError(f"{name}: an RGBA PNG whose alpha is not 255 everywhere (it goes down to "
                             f"{int(a[:, :, 3].min())}); transparency is not a channel of the image, and nothing "
                             "says what a transparent pixel shows")
        a = a[:, :, :3]
    if a.ndim != 3 or a.shape[2] != 3 or a.dtype != np.uint8:
        raise ValueError(f"{name}: the PNG decoded as {a.dtype} {a.shape}, not uint8 (Y, X, 3)")
    return np.ascontiguousarray(np.moveaxis(a, 2, 0))


def _mask(data: bytes, name: str) -> np.ndarray:
    """One object's mask as a boolean (Y, X), from a grey PNG that is 0 outside the object and one value inside:
    True where the value is more than half the file's largest. A file may hold a few other values (the soft edge
    of a resampled mask), on at most 1% of its pixels."""
    _, _, depth, colour = _ihdr(data, name)
    if colour != 0:
        raise ValueError(f"{name}: a PNG of colour type {colour}, {depth} bit; a mask file is a grey PNG (colour "
                         "type 0), 0 outside its object and one value inside. Colour type 2 or 6 is a colour "
                         "image: is this a copy of the image and not a mask?")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim != 2:
        raise ValueError(f"{name}: the PNG decoded as {a.dtype} {a.shape}; a mask file has one sample per pixel")
    top = int(a.max())
    between = int(np.count_nonzero(a)) - int(np.count_nonzero(a == top))
    if between * 100 > a.size:
        raise ValueError(f"{name}: {between} of its {a.size} pixels are neither 0 nor the largest value {top}; a "
                         "mask file is one object, 0 outside it and one value inside (other values on at most 1% "
                         "of the pixels, a soft edge). Is this a label image of several ids, or a grey image?")
    return a > top // 2


def _rows(sel: int | slice, size: int) -> tuple[range, bool]:
    """The plane rows (or columns) a region names along an axis of `size`, and whether it named a single one."""
    if isinstance(sel, slice):
        return range(size)[sel], False
    i = range(size)[sel]            # IndexError when out of range, like numpy
    return range(i, i + 1), True


class _Planes:
    """One image per z plane, in the centre of a canvas. A subclass decodes plane k at its image's own height and
    width; the last one decoded is kept, so the patches (and the c planes) of one image cost one decoding."""
    access = "plane"            # any y/x region of a plane costs decoding that image's files whole
    voxel_size_nm = None        # nothing in a PNG is read as a pixel size (pHYs is a print size)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, zf: _Zip, images: list[str], canvas: tuple[int, int]):
        self._zip, self._images, self._canvas = zf, images, canvas
        self._sizes: dict[int, tuple[int, int]] = {}
        self._last: tuple[int, np.ndarray] | None = None

    def _decode(self, k: int) -> np.ndarray:
        """Plane k without its fill: ([c,] h, w)."""
        raise NotImplementedError

    def _size(self, k: int) -> tuple[int, int] | None:
        """(h, w) of image k, or None for a plane that is fill everywhere."""
        raise NotImplementedError

    def _own(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decode(k))
        return self._last[1]

    def _fits(self, k: int, h: int, w: int) -> tuple[int, int]:
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._zip.name(self._images[k])}: the image is {h}x{w} (height x width), larger "
                             f"than params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the "
                             "largest image of the array (open without params.canvas states the sizes)")
        return h, w

    def _cut(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region of plane k: 0 where the canvas is fill, the image's own pixels (or ids) where it lies."""
        (H, W), size = self._canvas, self._size(k)
        lead = tuple(region.get(a, slice(None)) for a in self.axes[1:-2])           # (c,) of a raw
        (ys, one_y), (xs, one_x) = _rows(region.get("y", slice(None)), H), _rows(region.get("x", slice(None)), W)
        out = np.zeros((*np.empty(self.shape[1:-2], bool)[lead].shape, len(ys), len(xs)), self.dtype)
        if size is not None and len(ys) and len(xs):
            # the rows and columns of the image that the region's rows and columns are
            iy, ix = np.asarray(ys) - (H - size[0]) // 2, np.asarray(xs) - (W - size[1]) // 2
            on_y, on_x = np.flatnonzero((iy >= 0) & (iy < size[0])), np.flatnonzero((ix >= 0) & (ix < size[1]))
            if len(on_y) and len(on_x):
                own = self._own(k)[lead]
                (a, b), (c, d) = (on_y[0], on_y[-1] + 1), (on_x[0], on_x[-1] + 1)   # an arithmetic run: no gaps
                if ys.step == 1 and xs.step == 1:
                    out[..., a:b, c:d] = own[..., iy[a]:iy[a] + b - a, ix[c]:ix[c] + d - c]
                else:
                    out[..., a:b, c:d] = own[..., iy[a:b, None], ix[None, c:d]]
        if one_y:
            out = out[..., 0, :]
        return out[..., 0] if one_x else out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cut(range(len(self._images))[z], region)       # IndexError when out of range
        planes = [self._cut(k, region) for k in range(len(self._images))[z]]
        if not planes:              # an empty z range, as numpy
            idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])
            return np.empty((0, *np.empty(self.shape[1:], bool)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Planes):
    """zcyx uint8: image k, R, G, B as c."""
    axes = "zcyx"
    dtype = np.dtype("uint8")

    def __init__(self, zf: _Zip, images: list[str], canvas: tuple[int, int]):
        super().__init__(zf, images, canvas)
        self.shape = (len(images), 3, *canvas)

    def _decode(self, k: int) -> np.ndarray:
        member = self._images[k]
        img = _rgb(self._zip.read([member])[0], self._zip.name(member))
        self._sizes[k] = self._fits(k, *img.shape[1:])
        return img

    def _size(self, k: int) -> tuple[int, int]:
        if k not in self._sizes:    # the whole file in one request; its header alone would be a request more
            self._own(k)
        return self._sizes[k]


class _Masks(_Planes):
    """zyx uint16: the masks of image k merged. A pixel holds the number <n> of the mask that covers it, 0 where
    none does; where masks overlap, the one covering fewer pixels is on top."""
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, zf: _Zip, images: list[str], canvas: tuple[int, int], masks: list[list[tuple[int, str]]]):
        super().__init__(zf, images, canvas)
        self._masks = masks
        self.shape = (len(images), *canvas)

    def _size(self, k: int) -> tuple[int, int] | None:
        """The height and width the image's own header states, so its masks are placed as the image is."""
        if not self._masks[k]:
            return None             # an image without a mask file: a background plane, nothing is read
        if k not in self._sizes:
            self._sizes[k] = self._fits(k, *self._zip.size(self._images[k]))
        return self._sizes[k]

    def _decode(self, k: int) -> np.ndarray:
        size = self._size(k)
        found = []
        for (number, member), data in zip(self._masks[k], self._zip.read([m for _, m in self._masks[k]])):
            mask = _mask(data, self._zip.name(member))
            if mask.shape != size:
                raise ValueError(f"{self._zip.name(member)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height "
                                 f"x width), its image {self._images[k]} is {size[0]}x{size[1]}; a mask is on "
                                 "its image's pixel grid, so this one cannot be placed")
            found.append((int(mask.sum()), number, mask))
        own = np.zeros(size, self.dtype)
        # the masks covering more pixels first, so a smaller one stays whole on top of a larger one it overlaps;
        # of two that cover as many, the higher number is on top
        for _, number, mask in sorted(found, key=lambda m: (-m[0], m[1])):
            own[mask] = number
        return own


def _masks_of(zf: _Zip, images: list[str], members: list[str], unpaired: int) -> list[list[tuple[int, str]]]:
    """(number, member) of each image's masks. A mask belongs to the image named `<stem>.<ext>` when its own name
    is `<stem>_<n>.<ext>` or `<stem>_<n>_.<ext>` and the two files' folders lie in the same folder."""
    plane: dict[tuple[str, str], int] = {}
    for k, member in enumerate(images):
        if plane.setdefault((_beside(member), _stem(member)), k) != k:
            raise ValueError(f"{zf.url}: {images[plane[_beside(member), _stem(member)]]} and {member} have the "
                             "same file name without extension in folders of one folder, so their masks cannot "
                             "be told apart")
    out: list[list[tuple[int, str]]] = [[] for _ in images]
    stray: list[str] = []
    for member in members:
        named = MASK.fullmatch(_stem(member))
        k = plane.get((_beside(member), named.group(1))) if named else None
        if k is None or member == images[k]:
            why = "no image of that name" if named else "no _<n> before the extension"
            stray.append(f"{member!r} ({why})")
            continue
        number = int(named.group(2))
        if not 1 <= number <= MAX_ID:
            raise ValueError(f"{zf.name(member)}: mask number {number}; an instance id is 1 to {MAX_ID} (uint16)")
        if any(n == number for n, _ in out[k]):
            other = next(m for n, m in out[k] if n == number)
            raise ValueError(f"{zf.name(member)} and {other} are both mask {number} of {images[k]}; a number is "
                             "one object's id")
        out[k].append((number, member))
    if len(stray) != unpaired:
        raise ValueError(f"{len(stray)} of the {len(members)} files the urls name are the mask of none of the "
                         f"{len(images)} images of params.images, and params.unpaired is {unpaired}: "
                         f"{'; '.join(stray[:SHOWN])}{' ...' if len(stray) > SHOWN else ''}. A mask is "
                         "<image stem>_<n>.png or <image stem>_<n>_.png in a folder beside its image's folder "
                         "(.../Images/a.png and .../Annotation/a_1.png). Files without an image have no plane: "
                         "give their number as params.unpaired to leave them out knowingly, or change the urls "
                         "or params.images if they should have been paired")
    return out


def _sizes_error(zf: _Zip, images: list[str]) -> ValueError:
    """The error for a missing canvas: what the images' headers say their heights and widths are."""
    sizes = [zf.size(m) for m in images]
    tall, wide = max(range(len(sizes)), key=lambda k: sizes[k][0]), max(range(len(sizes)), key=lambda k: sizes[k][1])
    count: dict[tuple[int, int], int] = {}
    for s in sizes:
        count[s] = count.get(s, 0) + 1
    common = sorted(count.items(), key=lambda item: (-item[1], item[0]))
    shown = ", ".join(f"{h}x{w} ({n})" for (h, w), n in common[:SHOWN])
    return ValueError(f"params.canvas is required: [height, width] of every plane, at least the largest height and "
                      f"the largest width among the images, the same for a raw and its labels. The {len(images)} "
                      f"images have {len(count)} sizes (height x width): {shown}"
                      f"{', ...' if len(common) > SHOWN else ''}; the tallest is {sizes[tall][0]}x{sizes[tall][1]} "
                      f"({images[tall]}), the widest {sizes[wide][0]}x{sizes[wide][1]} ({images[wide]}), so "
                      f"[{sizes[tall][0]}, {sizes[wide][1]}] holds them all. Images much smaller than the canvas "
                      "are mostly fill: urls that choose images of like size (by name) make one array each")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def open_array(src: Source, io: IO) -> Array:
    canvas, patterns = src.params.get("canvas"), src.params.get("images")
    count, unpaired = src.params.get("count"), src.params.get("unpaired")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not (_whole(count) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if patterns is not None and not (isinstance(patterns, list) and patterns
                                     and all(isinstance(p, str) and p and "::" not in p for p in patterns)):
        raise ValueError("params.images must be a list of member names or globs inside the zip, the part after "
                         f"'::' of each url of the raw this label pairs with, got {patterns!r}")
    if unpaired is not None and (patterns is None or not _whole(unpaired)):
        raise ValueError("params.unpaired is the number of mask files without an image (label form, with "
                         f"params.images), a whole number, got {unpaired!r}")
    split = [url.partition("::") for url in src.urls]
    zips = sorted({z for z, _, _ in split})
    if len(zips) != 1 or not all(member for _, _, member in split):
        raise ValueError("every url must be `<zip url>::<member name or glob>` and all must name one zip, got "
                         f"{list(src.urls)!r}. The raw's urls choose the images; a label's urls choose the mask "
                         "files and its params.images the images")
    zf = _Zip(io, zips[0])

    def chosen(globs: list[str], what: str) -> list[str]:
        for g in globs:
            if not any(fnmatchcase(n, g) for n in zf.names):
                raise ValueError(f"no member of {zf.url} matches {what} {g!r} (fnmatch syntax, case-sensitive, * "
                                 f"also crosses /); the zip has {_folders(zf.names)}")
        return [n for n in zf.names if any(fnmatchcase(n, g) for g in globs)]       # sorted by name, each once

    members = chosen([member for _, _, member in split], "the url's pattern")
    images = members if patterns is None else chosen(patterns, "params.images")
    masks = None if patterns is None else _masks_of(zf, images, members, unpaired or 0)
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but {'the urls' if patterns is None else 'params.images'} "
                         f"choose {len(images)} images")
    if canvas is None:
        raise _sizes_error(zf, images)
    if masks is None:
        return _Images(zf, images, (canvas[0], canvas[1]))
    return _Masks(zf, images, (canvas[0], canvas[1]), masks)
