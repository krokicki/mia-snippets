"""Picture tiles and their binary masks, paired by file name inside one zip: the pictures are 8-bit RGB PNGs with
or without an alpha sample, the masks grey 8-bit JPEGs that hold a binary mask. One array is the pictures
(`params.read: image`, `zcyx`, uint8, c = red, green, blue) and one the masks (`params.read: mask`, `zyx`, uint8,
0 or 1), with the same pairs as z planes in the same order.

`params.images` and `params.masks` are member name patterns with one `*` each. A picture and a mask are a pair
when the `*` parts of their names are the same, compared without regard to case. A plane is a pair whose
picture and whose mask both have `params.size` (height, width); every other pair is left out of both arrays, and
so is a pair named in `params.leave_out`. Nothing is padded, cropped or resampled.

A PNG's alpha must be 0 or 255 at every pixel. Where it is 0 the picture shows nothing, and the pixel is given
as 0 in red, green and blue whatever colour is stored under it. A mask pixel is 1 where the JPEG's grey value is
128 or more: a binary mask saved as JPEG holds values near 0 and near 255, not only those two.

`open_array` reads the zip's directory and the header of every paired file (their sizes), and decodes nothing.
"""
import struct
from collections import Counter
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}   # IHDR colour types
HEAD = 1 << 16      # bytes of a JPEG read first when only its header is wanted
LISTED = 12         # folders, sizes or names an error lists
FOREGROUND = 128    # a mask pixel is 1 where its grey value is at least this

Size = tuple[int, int]              # (height, width)
Pair = tuple[str, str, str]         # (key: the `*` part of the picture's name, picture member, mask member)


def _png_size(data: bytes, name: str) -> Size:
    """(height, width) of the PNG whose first bytes are `data`; raises on a PNG this snippet does not read."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r}); params.images names the PNG pictures")
    if len(data) < 26 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in (2, 6):
        raise ValueError(f"{name} is a PNG of {depth} bits, {PNG_KINDS.get(kind, f'colour type {kind}')}; this "
                         "snippet reads 8-bit RGB PNGs with or without alpha")
    return height, width


def _jpeg_frame(data: bytes) -> tuple[int, int, int, int] | None:
    """(precision, height, width, components) from the frame header (SOFn) of the JPEG whose first bytes are
    `data`, or None when the frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X, Nf
            if i + 10 > len(data):
                return None
            precision, height, width, components = struct.unpack(">BHHB", data[i + 4:i + 10])
            return precision, height, width, components
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _jpeg_size(member, name: str) -> Size:
    """(height, width) of the JPEG mask read from the open zip member; raises on one that is not grey 8-bit."""
    data = member.read(HEAD)
    if data[:3] != JPEG:
        raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r}); params.masks names the JPEG masks")
    try:
        frame = _jpeg_frame(data)
        if frame is None:           # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
            frame = _jpeg_frame(data + member.read())
    except ValueError as e:
        raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if frame is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    precision, height, width, components = frame
    if precision != 8 or components != 1:
        raise ValueError(f"{name} is a JPEG of {precision} bits and {components} components; this snippet reads "
                         "a mask from a grey 8-bit JPEG (one component)")
    return height, width


def _picture(data: bytes, name: str) -> np.ndarray:
    """The PNG in `data` as uint8 (3, Y, X): red, green, blue, with 0 where the PNG is fully transparent."""
    _png_size(data, name)
    a = np.asarray(imagecodecs.png_decode(data))
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[2] not in (3, 4):
        raise ValueError(f"{name}: the PNG decoded as {a.dtype} {a.shape}; this snippet reads 8-bit RGB PNGs with "
                         "or without alpha")
    out = np.ascontiguousarray(np.moveaxis(a[:, :, :3], 2, 0))
    if a.shape[2] == 4:             # an alpha sample, or a transparent colour (tRNS) decoded as one
        alpha = a[:, :, 3]
        hidden = alpha == 0
        if not np.all(hidden | (alpha == 255)):
            partial = alpha[~hidden & (alpha != 255)]
            raise ValueError(f"{name}: the PNG's alpha is neither 0 nor 255 at {partial.size} pixels (values "
                             f"{int(partial.min())} to {int(partial.max())}); this snippet reads an alpha that "
                             "shows a pixel or hides it, and blends nothing")
        out[:, hidden] = 0
    return out


def _mask(data: bytes, name: str) -> np.ndarray:
    """The JPEG in `data` as a uint8 (Y, X) mask: 1 where its grey value is at least FOREGROUND, else 0."""
    if data[:3] != JPEG:
        raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r}); params.masks names the JPEG masks")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or a.ndim != 2:
        raise ValueError(f"{name}: the JPEG decoded as {a.dtype} {a.shape}; this snippet reads a mask from a grey "
                         "8-bit JPEG (Y, X)")
    return (a >= FOREGROUND).astype(np.uint8)


class _Pairs:
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole file
    voxel_size_nm = None        # a PNG's pHYs and a JPEG's JFIF density are print sizes, not pixel sizes
    dtype = np.dtype(np.uint8)

    def __init__(self, z: ZipFile, url: str, members: list[str], size: Size, image: bool):
        self._zip, self._url, self._members, self._size, self._image = z, url, members, size, image
        self.axes = "zcyx" if image else "zyx"
        self._plane_shape = (3, *size) if image else size
        self.shape = (len(members), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: a picture's c planes share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])     # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[idx]          # IndexError when out of range, as numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            name = f"{self._url}::{self._members[k]}"
            data = self._zip.read(self._members[k])     # zipfile inflates a deflated member and checks the CRC
            plane = _picture(data, name) if self._image else _mask(data, name)
            if plane.shape != self._plane_shape:
                raise ValueError(f"{name} decoded as {plane.shape}, not the {self._plane_shape} its header gave")
            self._last = (k, plane)
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range, a zip that is
    a deflated member of another)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a pattern: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            found.setdefault(folder + "/" if folder else "(top level)", Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f" and {len(names) - LISTED} more" if len(names) > LISTED else "")


def _matches(z: ZipFile, url: str, param: str, pattern: object) -> dict[str, str]:
    """The members `pattern` matches, by the lower-cased text its `*` stands for (the key that pairs them)."""
    example = "'<folder>/*.png'" if param == "images" else "'<folder>/Binary_*.jpg'"
    if pattern is None:
        raise ValueError(f"params.{param} is missing: a member name pattern with one `*`, such as {example}. "
                         f"{url} holds: {_folders(z)}")
    if not isinstance(pattern, str) or pattern.count("*") != 1 or "?" in pattern or "[" in pattern:
        raise ValueError(f"params.{param} must be a member name pattern with exactly one `*` and no other "
                         f"wildcard, such as {example}, got {pattern!r}: the text the `*` stands for is what pairs "
                         "a picture with its mask")
    head, tail = pattern.split("*")
    found: dict[str, str] = {}
    for n in sorted(z.namelist()):
        if n.endswith("/") or len(n) < len(head) + len(tail) or not (n.startswith(head) and n.endswith(tail)):
            continue
        key = n[len(head):len(n) - len(tail)]
        if "/" in key:              # the `*` stays inside one folder
            continue
        if key.lower() in found:
            raise ValueError(f"{url}: {found[key.lower()]} and {n} match params.{param} {pattern!r} with names "
                             "that differ only in case, and names are paired without regard to case")
        found[key.lower()] = n
    if not found:
        raise ValueError(f"no member of {url} matches params.{param} {pattern!r} (its `*` does not cross `/`). "
                         f"{url} holds: {_folders(z)}")
    return found


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _show(size: Size) -> str:
    return f"{size[0]}x{size[1]}"


def _offered(sizes: dict[Pair, tuple[Size, Size]]) -> str:
    """What the pairs offer `size`: each combination of picture and mask size (height x width) with its count."""
    groups: dict[tuple[Size, Size], list[str]] = {}
    for pair, both in sizes.items():
        groups.setdefault(both, []).append(pair[0])
    order = sorted(groups, key=lambda both: (-len(groups[both]), both))
    lines = [f"{len(groups[b])} with picture {_show(b[0])} and mask {_show(b[1])} (e.g. {groups[b][0]})"
             for b in order[:LISTED]]
    return (f"the {len(sizes)} pairs are, as height x width: " + "; ".join(lines)
            + (f"; and {len(order) - LISTED} more combinations" if len(order) > LISTED else ""))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read, size, leave_out = p.get("read"), p.get("size"), p.get("leave_out", [])
    if read not in ("image", "mask"):
        raise ValueError(f"params.read must be 'image' (the PNG pictures, zcyx) or 'mask' (their JPEG masks as "
                         f"0/1, zyx), got {read!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v) for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if not (isinstance(leave_out, list) and all(isinstance(k, str) and k for k in leave_out)):
        raise ValueError(f"params.leave_out must be a list of names (the `*` part of a picture's member name), "
                         f"got {leave_out!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"the urls must be one url, the zip that holds the pictures and the masks; the patterns "
                         f"for its members go in params.images and params.masks. Got {list(src.urls)}")
    url = src.urls[0]
    z = _open_zip(url, io)
    images, masks = _matches(z, url, "images", p.get("images")), _matches(z, url, "masks", p.get("masks"))
    alone = sorted(images[k] for k in images.keys() - masks.keys()) + sorted(masks[k] for k in masks.keys() - images.keys())
    if alone:
        raise ValueError(f"{url}: {len(alone)} of the {len(images)} pictures and {len(masks)} masks matched have "
                         f"no partner whose `*` part is the same without regard to case: {_some(alone)}. Give "
                         "patterns that match the pairs only")
    head = p["images"].index("*")
    pairs: list[Pair] = [(images[k][head:head + len(k)], images[k], masks[k]) for k in sorted(images, key=images.get)]
    unknown = sorted(set(k.lower() for k in leave_out) - images.keys())
    if unknown:
        raise ValueError(f"params.leave_out names {_some(unknown)}, which no pair has (without regard to case). A "
                         f"pair's name is the `*` part of its picture's member name; the {len(pairs)} pairs are "
                         f"{_some([pair[0] for pair in pairs])}")
    sizes: dict[Pair, tuple[Size, Size]] = {}
    for pair in pairs:              # headers only: the first bytes of each member, never a decoded pixel
        with z.open(pair[1]) as member:
            picture = _png_size(member.read(32), f"{url}::{pair[1]}")
        with z.open(pair[2]) as member:
            sizes[pair] = (picture, _jpeg_size(member, f"{url}::{pair[2]}"))
    if size is None:
        raise ValueError(f"params.size is missing: {_offered(sizes)}. Give params.size as the [height, width] "
                         "that the picture and the mask of a pair both have: those pairs are the planes, every "
                         "other pair is left out")
    want = (size[0], size[1])
    left = {k.lower() for k in leave_out}
    planes = [pair for pair in pairs if sizes[pair] == (want, want) and pair[0].lower() not in left]
    if not planes:
        raise ValueError(f"no pair has both its picture and its mask at params.size {_show(want)}"
                         f"{' and is not in params.leave_out' if left else ''}: {_offered(sizes)}")
    return _Pairs(z, url, [pair[1] if read == "image" else pair[2] for pair in planes], want, read == "image")
