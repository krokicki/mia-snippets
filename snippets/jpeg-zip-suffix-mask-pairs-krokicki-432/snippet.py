"""Colour JPEG pictures and their binary masks from one zip, where a mask lies beside its picture under the
picture's name plus a suffix: `<folder>/7.jpg` and `<folder>/7-mascara.jpg` or `<folder>/7-mascara.png`. One array
is the pictures (`params.read: image`, `zcyx`, uint8, c = red, green, blue) and one the masks (`params.read: mask`,
`zyx`, uint8, 0 or 1), with the same pairs as z planes in the same order.

`params.images` and `params.masks` are member name patterns. A mask's name without its extension, less
`params.mask_suffix` at its end, is the name without extension of its picture; the two extensions are free. A
plane is a pair whose picture and whose mask both have `params.size` (height, width). Pairs of another size are
left out of both arrays, and so are the pairs named in `params.leave_out`, and pictures without a mask and masks
without a picture once `params.unpaired: leave_out` says so. Nothing is padded, cropped or resampled.

A mask is a JPEG of one or of three components, or a grey PNG of 1 or 8 bits. A JPEG mask is lossy: a mask drawn as
0 and 255 comes back with greys between them along its edges, and one saved with three components with a little
colour as well. Its grey is the JPEG's luminance (the one component, or Y of three), and a pixel is 1 where that
is 128 or more.

`open_array` reads the zip's directory and the header of every paired file (kind and size), and decodes nothing.
"""
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
HEAD = 1 << 16          # bytes of a file read first when only its header is wanted
THRESHOLD = 128         # a mask pixel is 1 where its grey is at least this
MID = (64, 192)         # the greys [64, 192) that a 0/255 mask keeps few of through JPEG
MAX_MID = 0.01          # a file with a larger share of them is a picture, not a binary mask
LISTED = 12             # folders, sizes or names an error lists

Size = tuple[int, int]              # (height, width)
Kind = tuple[str, int, int]         # ("JPEG", bits, components) or ("PNG", bits, IHDR colour type)
PICTURES = (("JPEG", 8, 3),)
MASKS = (("JPEG", 8, 1), ("JPEG", 8, 3), ("PNG", 1, 0), ("PNG", 8, 0))


def _say(kind: Kind) -> str:
    if kind[0] == "PNG":
        return f"{PNG_TYPES.get(kind[2], f'colour type {kind[2]}')} PNG of {kind[1]} bit{'s' if kind[1] != 1 else ''}"
    return f"JPEG of {kind[1]} bits and {kind[2]} component{'s' if kind[2] != 1 else ''}"


def _jpeg_frame(data: bytes) -> tuple[int, int, int, int] | None:
    """(bits, height, width, components) from the frame header (SOFn) of the JPEG whose first bytes are `data`,
    or None when the frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, bits, Y, X, Nf
            if i + 10 > len(data):
                return None
            bits, height, width, components = struct.unpack(">BHHB", data[i + 4:i + 10])
            return bits, height, width, components
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(member, what: str) -> tuple[Kind, Size]:
    """What the image file read from the open zip member is and its (height, width), from its header alone."""
    data = member.read(HEAD)
    if data[:8] == PNG:
        if len(data) < 26 or data[12:16] != b"IHDR":
            raise ValueError(f"{what}: a PNG cut short or without an IHDR chunk")
        width, height, bits, colour = struct.unpack(">IIBB", data[16:26])
        return ("PNG", bits, colour), (height, width)
    if data[:3] != JPEG:
        raise ValueError(f"{what} is neither a JPEG nor a PNG (starts {data[:8]!r})")
    try:
        frame = _jpeg_frame(data)
        if frame is None:           # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
            frame = _jpeg_frame(data + member.read())
    except (ValueError, struct.error) as e:
        raise ValueError(f"{what}: not a readable JPEG header ({e})") from None
    if frame is None:
        raise ValueError(f"{what}: a JPEG without a frame header")
    bits, height, width, components = frame
    return ("JPEG", bits, components), (height, width)


def _picture(data: bytes, what: str) -> np.ndarray:
    """The JPEG in `data` as uint8 (3, Y, X): red, green, blue."""
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[2] != 3:
        raise ValueError(f"{what}: the JPEG decoded as {a.dtype} {a.shape}; this snippet reads pictures of 8 bits "
                         "and three components (Y, X, 3)")
    return np.ascontiguousarray(np.moveaxis(a, 2, 0))


def _mask(data: bytes, what: str, kind: Kind) -> np.ndarray:
    """The mask file in `data` as uint8 (Y, X): 1 where its grey is at least THRESHOLD, else 0."""
    if kind[0] == "PNG":
        grey = np.asarray(imagecodecs.png_decode(data))
    elif kind[2] == 3:              # Y of YCbCr as it is stored: the grey of a mask saved with three components
        grey = np.asarray(imagecodecs.jpeg_decode(data, outcolorspace="GRAYSCALE"))
    else:
        grey = np.asarray(imagecodecs.jpeg_decode(data))
    if grey.dtype != np.uint8 or grey.ndim != 2:
        raise ValueError(f"{what}: {_say(kind)}, decoded as {grey.dtype} {grey.shape}; this snippet reads a mask "
                         "of one grey value per pixel (Y, X), of 8 bits or 1")
    if kind[:2] == ("PNG", 1):      # one bit a pixel: set or not, however the decoder scales it
        return (grey != 0).astype(np.uint8)
    mid = int(np.count_nonzero((grey >= MID[0]) & (grey < MID[1])))
    if mid > MAX_MID * grey.size:
        raise ValueError(f"{what}: {mid / grey.size:.1%} of its pixels are greys from {MID[0]} to {MID[1] - 1} "
                         f"(values {int(grey.min())} to {int(grey.max())}); a binary mask has next to none, saved "
                         f"as JPEG too (at most {MAX_MID:.0%} are taken), so this is a picture or a mask of several "
                         "classes, which this snippet does not threshold. Does params.masks name the masks?")
    return (grey >= THRESHOLD).astype(np.uint8)


class _Pairs:
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole file
    voxel_size_nm = None        # a JPEG's JFIF density and a PNG's pHYs are print sizes, not pixel sizes
    dtype = np.dtype(np.uint8)

    def __init__(self, z: ZipFile, url: str, files: list[tuple[str, Kind]], size: Size, image: bool):
        self._zip, self._url, self._files, self._image = z, url, files, image   # one (member, kind) per z plane
        self.axes = "zcyx" if image else "zyx"
        self._plane_shape = (3, *size) if image else size
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: the crops of one plane share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])     # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]            # IndexError when out of range, as numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            member, kind = self._files[k]
            what = f"{self._url}::{member}"
            data = self._zip.read(member)       # zipfile inflates a deflated member and checks the CRC
            plane = _picture(data, what) if self._image else _mask(data, what, kind)
            if plane.shape != self._plane_shape:
                raise ValueError(f"{what} decoded as {plane.shape}, not the {self._plane_shape} its header gave")
            self._last = (k, plane)
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _stem(name: str) -> str:
    """A member name without its extension (what follows the last `.` of its file name)."""
    dot = name.rfind(".")
    return name[:dot] if dot > name.rfind("/") + 1 else name


def _some(names: list[str]) -> str:
    more = f" and {len(names) - LISTED} more" if len(names) > LISTED else ""
    return ", ".join(repr(n) for n in names[:LISTED]) + more


def _folders(members: list[str]) -> str:
    """What a zip offers a pattern: its folders, each with its number of files by extension and its first names."""
    found: dict[str, list[str]] = {}
    for n in members:
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", []).append(file)
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), d))
    rows = []
    for d in order[:LISTED]:
        kinds = Counter("." + f.rpartition(".")[2].lower() if "." in f[1:] else "(no extension)" for f in found[d])
        rows.append(f"{d!r} ({', '.join(f'{c} {e}' for e, c in kinds.most_common(4))}; e.g. "
                    f"{', '.join(repr(f) for f in found[d][:4])})")
    return "; ".join(rows) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _show(size: Size) -> str:
    return f"{size[0]}x{size[1]}"


def _offered(sizes: dict[str, tuple[Size, Size]]) -> str:
    """What the pairs offer `size`: each combination of picture and mask size (height x width) with its count."""
    groups: dict[tuple[Size, Size], list[str]] = {}
    for picture, both in sizes.items():
        groups.setdefault(both, []).append(picture)
    order = sorted(groups, key=lambda both: (-len(groups[both]), both))
    rows = [f"{len(groups[b])} with picture {_show(b[0])} and mask {_show(b[1])} (e.g. {groups[b][0]!r})"
            for b in order[:LISTED]]
    return (f"the {len(sizes)} pairs are, as height x width: " + "; ".join(rows)
            + (f"; and {len(order) - LISTED} more combinations" if len(order) > LISTED else ""))


def _by_key(names: list[str], keys: list[str], url: str, what: str) -> dict[str, str]:
    """Member name by pairing key; two members with one key raise."""
    found: dict[str, str] = {}
    for name, key in zip(names, keys):
        if key in found:
            raise ValueError(f"{url}: {found[key]!r} and {name!r} are both the {what} of {key!r} (their names "
                             "differ in the extension only); give a pattern that matches one of them")
        found[key] = name
    return found


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read, size, suffix, unpaired = p.get("read"), p.get("size"), p.get("mask_suffix"), p.get("unpaired")
    leave_out = p.get("leave_out", [])
    if read not in ("image", "mask"):
        raise ValueError("params.read must be 'image' (the JPEG pictures, zcyx) or 'mask' (their masks as 0/1, "
                         f"zyx), got {read!r}")
    for key in ("images", "masks"):
        if p.get(key) is not None and (not isinstance(p[key], str) or not p[key]):
            raise ValueError(f"params.{key} must be a member name pattern such as '<folder>/*.jpg', got {p[key]!r}")
    if suffix is not None and (not isinstance(suffix, str) or not suffix):
        raise ValueError(f"params.mask_suffix must be the text a mask's name has after its picture's name, before "
                         f"the extension, such as '-mascara' or '_mask', got {suffix!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v) for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if unpaired not in (None, "leave_out"):
        raise ValueError("params.unpaired is either left unset (a picture without a mask or a mask without a "
                         f"picture raises) or 'leave_out' (they are left out of both arrays), got {unpaired!r}")
    if not (isinstance(leave_out, list) and all(isinstance(n, str) and n for n in leave_out)):
        raise ValueError(f"params.leave_out must be a list of pictures' member names, got {leave_out!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError("the urls must be one url, the zip that holds the pictures and the masks; the patterns "
                         f"for its members go in params.images and params.masks. Got {list(src.urls)}")
    url = src.urls[0]
    z = _open_zip(url, io)
    members = sorted(n for n in z.namelist() if not n.endswith("/"))
    for key, example in (("images", "'<folder>/*.jpg'"), ("masks", "'<folder>/*-mascara.*'")):
        if p.get(key) is None:
            raise ValueError(f"params.{key} is missing: the pattern of the member names of the "
                             f"{'pictures' if key == 'images' else 'masks'} (fnmatch; `*` also crosses `/`), such as "
                             f"{example}. {url} holds: {_folders(members)}")
    masks = [n for n in members if fnmatchcase(n, p["masks"])]
    taken_as_mask = set(masks)
    pictures = [n for n in members if fnmatchcase(n, p["images"]) and n not in taken_as_mask]   # in both: a mask
    for key, found in (("images", pictures), ("masks", masks)):
        if not found:
            raise ValueError(f"no member of {url} matches params.{key} {p[key]!r}"
                             + (" that params.masks does not match too" if key == "images" else "")
                             + f". {url} holds: {_folders(members)}")
    if suffix is None:
        raise ValueError("params.mask_suffix is missing: the text a mask's name has after its picture's name, "
                         "before the extension ('-mascara' when '7-mascara.png' is the mask of '7.jpg'). The "
                         f"pictures matched are {_some(pictures)}; the masks {_some(masks)}")
    unnamed = [n for n in masks if not _stem(n).endswith(suffix)]
    if unnamed:
        raise ValueError(f"{url}: params.masks {p['masks']!r} matches {len(unnamed)} members whose name does not "
                         f"end with params.mask_suffix {suffix!r} before the extension: {_some(unnamed)}. A mask "
                         "is paired by that suffix, so the pattern must match such names only")
    picture_of = _by_key(pictures, [_stem(n) for n in pictures], url, "picture")
    mask_of = _by_key(masks, [_stem(n)[:-len(suffix)] for n in masks], url, "mask")
    keys = sorted(picture_of.keys() & mask_of.keys(), key=picture_of.get)       # in the pictures' name order
    lone_pictures = [n for k, n in picture_of.items() if k not in mask_of]
    lone_masks = [n for k, n in mask_of.items() if k not in picture_of]
    alone = (f"pictures without a mask: {len(lone_pictures)}" + (f" ({_some(lone_pictures)})" if lone_pictures else "")
             + f"; masks without a picture: {len(lone_masks)}" + (f" ({_some(lone_masks)})" if lone_masks else ""))
    rule = (f"a mask belongs to the picture whose name without extension is the mask's without extension less "
            f"{suffix!r} at its end")
    if not keys:
        raise ValueError(f"{url}: none of the {len(pictures)} pictures of params.images {p['images']!r} and the "
                         f"{len(masks)} masks of params.masks {p['masks']!r} pair ({rule}). {alone}")
    if (lone_pictures or lone_masks) and unpaired != "leave_out":
        raise ValueError(f"{url}: {len(keys)} pairs ({rule}), and files without a partner. {alone}. Give "
                         "patterns that match the pairs only, or set params.unpaired: leave_out to leave those "
                         "files out of both arrays")
    unknown = sorted(set(leave_out) - {picture_of[k] for k in keys})
    if unknown:
        raise ValueError(f"params.leave_out names {_some(unknown)}, which no pair has. A pair is named by its "
                         f"picture's member name; the {len(keys)} pairs are {_some([picture_of[k] for k in keys])}")
    kinds: dict[str, tuple[Kind, Kind]] = {}
    sizes: dict[str, tuple[Size, Size]] = {}        # by picture member, in plane order
    for k in keys:              # headers only: the first bytes of each member, never a decoded pixel
        both = []
        for name, taken, role in ((picture_of[k], PICTURES, "picture"), (mask_of[k], MASKS, "mask")):
            with z.open(name) as member:
                kind, extent = _header(member, f"{url}::{name}")
            if kind not in taken:
                raise ValueError(f"{url}::{name}: {_say(kind)}; this snippet reads a {role} from: "
                                 f"{'; '.join(_say(t) for t in taken)}")
            both.append((kind, extent))
        kinds[picture_of[k]] = (both[0][0], both[1][0])
        sizes[picture_of[k]] = (both[0][1], both[1][1])
    if size is None:
        raise ValueError(f"params.size is missing: {_offered(sizes)}. Give params.size as the [height, width] "
                         "that the picture and the mask of a pair both have: those pairs are the planes, every "
                         "other pair is left out")
    want = (size[0], size[1])
    left = set(leave_out)
    planes = [k for k in keys if sizes[picture_of[k]] == (want, want) and picture_of[k] not in left]
    if not planes:
        raise ValueError(f"no pair has both its picture and its mask at params.size {_show(want)}"
                         f"{' and is not in params.leave_out' if leave_out else ''}: {_offered(sizes)}")
    if read == "image":
        return _Pairs(z, url, [(picture_of[k], kinds[picture_of[k]][0]) for k in planes], want, True)
    return _Pairs(z, url, [(mask_of[k], kinds[picture_of[k]][1]) for k in planes], want, False)
