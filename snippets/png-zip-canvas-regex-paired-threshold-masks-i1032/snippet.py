"""Grey images in one zip, stored as PNGs of mixed layouts and bit depths, and their binary masks, paired by a
rule on the member name, where not every image has a mask.

The images are the members `params.glob` matches. The mask of an image is the member `params.masks` names: a
regular expression that matches the image's whole member name, and the replacement that makes the mask's name of
it (`['SEM/([^_(]+)(.*)', 'MASK/\\1M\\2']` turns SEM/Z4_4(40).png into MASK/Z4M_4(40).png). The planes of both
arrays are the images that have a mask, in member name order: `params.array` 'images' gives them as one grey
sample (`zyx`), 'masks' gives their masks, 1 inside and 0 outside (`zyx`, uint8). An image without a mask is no
plane and a mask without an image is not read; the binding states how many of each there are, and open raises
with their names when the numbers differ.

A file is an 8 or 16 bit PNG that is grey, grey with alpha, RGB or RGB with alpha. Alpha must be opaque
everywhere and is dropped. RGB must be grey stored as RGB, its three samples equal at every pixel, and is read as
one; an image named in `params.colour_marks` may differ where a mark is drawn on it and is the rounded mean of the
three there.

An array has one dtype and the files have two bit depths, which are two intensity scales: a PNG sample is a
share of its full scale, 255 or 65535. `params.bits` is the images' array's depth, the largest among its files.
In a 16-bit array an 8-bit file's samples are given times 257, which is the same share of 65535 exactly
(v / 255 = 257 v / 65535); a 16-bit file is given as stored. A mask is 1 where its sample is at least
`params.threshold` (default 0.5) of its own file's full scale.

An array has one shape, so every plane is `params.canvas` (height, width): an image sits unchanged in the centre
of its plane, at row (height - h) // 2 and column (width - w) // 2, its mask at the same place, and the rest of
the plane is 0.

`open_array` reads the zip's directory and nothing else when `canvas` and `bits` are given.
"""
import math
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
# a PNG's colour types: what they are called and how many samples a pixel has. Palette files are not read.
KINDS = {0: ("grey", 1), 2: ("RGB", 3), 3: ("palette", 1), 4: ("grey with alpha", 2), 6: ("RGB with alpha", 4)}
READ = (0, 2, 4, 6)
DEPTHS = (8, 16)
ARRAYS = ("images", "masks")    # params.array
HEAD = 64                       # bytes of a member that hold a PNG's signature and IHDR chunk
LISTED = 12                     # names or folders an error lists


class _Zip:
    """One zip read by range: its directory, and members inflated and CRC-checked by `zipfile`."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._zip = ZipFile(io.open(url))               # read by range, in io's cached blocks
        except NeedsFetch:                                  # a server without Range, a deflated zip in a zip
            self._zip = ZipFile(io.fetch(url))
        self.names = sorted(i.filename for i in self._zip.infolist() if not i.is_dir())

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def read(self, member: str) -> bytes:
        return self._zip.read(member)

    def head(self, member: str) -> bytes:
        """The first HEAD bytes of a member; of a deflated one no more is inflated than that takes."""
        with self._zip.open(member) as f:
            return f.read(HEAD)


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(z: _Zip) -> str:
    """What a zip offers a glob and a masks rule: its folders, each with its number of files by extension and two
    file names, the folders with most files first."""
    found: dict[str, tuple[Counter, list[str]]] = {}
    for n in z.names:
        folder, _, file = n.rpartition("/")
        counts, files = found.setdefault(folder + "/" if folder else "(top level)", (Counter(), []))
        counts["." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
        files.append(file)
    # macOS sidecar folders last: their files have the images' names and are not images
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d][0].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d][0].most_common(4))}, e.g. "
             f"{_some([found[d][1][0], found[d][1][-1]][:len(found[d][1])])})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _header(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) of the PNG whose first bytes are `data`, which must be one of the
    layouts read: 8 or 16 bits; grey or RGB, with or without alpha."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth not in DEPTHS or kind not in READ:
        raise ValueError(f"{name} is a PNG of {depth} bits, {KINDS.get(kind, (f'colour type {kind}',))[0]}; the "
                         "files read are PNGs of 8 or 16 bits that are grey, grey with alpha, RGB or RGB with "
                         "alpha")
    return height, width, depth, kind


def _layout(depth: int, kind: int) -> str:
    return f"{depth}-bit {KINDS[kind][0]}"


def _colour(data: bytes, name: str) -> np.ndarray:
    """The PNG in `data` as (Y, X, 1) for a grey file or (Y, X, 3) for an RGB one, uint8 or uint16 as stored. An
    alpha sample must be opaque everywhere and is dropped."""
    h, w, depth, kind = _header(data, name)
    a = np.asarray(imagecodecs.png_decode(data))
    n = KINDS[kind][1]
    if a.dtype != np.dtype(f"uint{depth}") or a.shape != ((h, w) if n == 1 else (h, w, n)):   # e.g. a tRNS chunk
        raise ValueError(f"{name}: its header says {h}x{w} {_layout(depth, kind)} and it decoded as {a.dtype} "
                         f"{a.shape} (a transparent colour makes an alpha sample, which is not read)")
    a = a.reshape(h, w, n)
    if n in (2, 4):
        full = np.iinfo(a.dtype).max
        clear = a[:, :, -1] != full
        if clear.any():
            y, x = (int(v[0]) for v in np.nonzero(clear))
            raise ValueError(f"{name} ({_layout(depth, kind)}): its alpha is not {full} (opaque) at "
                             f"{int(clear.sum())} of {clear.size} pixels (row {y}, column {x} holds "
                             f"{a[y, x].tolist()}); alpha is dropped only where it says nothing, and what a "
                             "transparent pixel shows is not this snippet's to decide")
        a = a[:, :, :-1]
    return a


def _grey(a: np.ndarray, name: str, marks: bool, remedy: str) -> np.ndarray:
    """One sample per pixel of a decoded file: a grey file's sample, or an RGB file's when the three are equal.
    Where they differ the file raises, or, with `marks`, the pixel is the rounded mean of the three."""
    if a.shape[2] == 1:
        return a[:, :, 0]
    differ = (a[:, :, 0] != a[:, :, 1]) | (a[:, :, 1] != a[:, :, 2])
    if not differ.any():
        return a[:, :, 0]
    if not marks:
        ys, xs = np.nonzero(differ)
        y, x = int(ys[0]), int(xs[0])
        raise ValueError(f"{name}: an RGB PNG whose three samples differ at {int(differ.sum())} of {differ.size} "
                         f"pixels, within rows {int(ys.min())} to {int(ys.max())} and columns {int(xs.min())} to "
                         f"{int(xs.max())} (row {y}, column {x} holds {a[y, x].tolist()}); a file read as one "
                         f"grey sample is grey stored as RGB, the samples equal. {remedy}")
    total = a.sum(axis=2, dtype=np.uint32)
    return ((total + 1) // 3).astype(a.dtype)       # the mean of three whole numbers, rounded (never a half)


class _Planes:
    """One paired image per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the
    patches of one image cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that file whole
    voxel_size_nm = None        # a PNG states no pixel size of its specimen (pHYs is a print resolution)
    axes = "zyx"
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, z: _Zip, pairs: list[tuple[str, str]], canvas: tuple[int, int]):
        self._zip = z
        self._pairs = pairs     # (image member, mask member) of each plane
        self._canvas = canvas
        self.shape = (len(pairs), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _put(self, k: int, picture: np.ndarray) -> np.ndarray:
        """Plane k: `picture` (the image, or its mask) in the centre of the canvas, 0 around it."""
        H, W = self._canvas
        h, w = picture.shape
        if h > H or w > W:
            raise ValueError(f"{self._zip.name(self._pairs[k][0])}: the image is {h}x{w} (height x width), "
                             f"larger than params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds "
                             "the largest image of the array (leave params.canvas out and open reads every "
                             "image's header and names it)")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = picture
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Planes):
    """zyx at `bits`: image k as one grey sample in the centre of plane k and 0 around it. A file of the array's
    depth is given as stored; an 8-bit file in a 16-bit array times 257, the same share of full scale."""

    def __init__(self, z: _Zip, pairs: list[tuple[str, str]], canvas: tuple[int, int], bits: int, marks: set[str]):
        super().__init__(z, pairs, canvas)
        self.dtype = np.dtype(f"uint{bits}")
        self._marks = marks

    def _build(self, k: int) -> np.ndarray:
        member = self._pairs[k][0]
        name = self._zip.name(member)
        grey = _grey(_colour(self._zip.read(member), name), name, member in self._marks,
                     "If the picture is grey and something is drawn on it in colour (a panel letter, a scale "
                     f"bar), add {member!r} to params.colour_marks: those pixels are then the rounded mean of the "
                     "three samples. A colour picture is not read as grey: leave the pair out with "
                     "params.leave_out, on the raw and on the label")
        if grey.dtype.itemsize > self.dtype.itemsize:
            raise ValueError(f"{name} is a 16-bit PNG and params.bits is 8; no sample is cut down, so give "
                             "params.bits 16, the largest bit depth among the array's images (8-bit files are "
                             "then given times 257)")
        if grey.dtype != self.dtype:
            grey = grey.astype(self.dtype) * 257        # v / 255 of full scale = 257 v / 65535
        return self._put(k, grey)


class _Masks(_Planes):
    """zyx uint8: the mask of image k where the image is on plane k, 1 where the mask's sample is at least
    `threshold` of its file's full scale, 0 elsewhere and around."""
    dtype = np.dtype(np.uint8)

    def __init__(self, z: _Zip, pairs: list[tuple[str, str]], canvas: tuple[int, int], threshold: float):
        super().__init__(z, pairs, canvas)
        self._threshold = threshold

    def _build(self, k: int) -> np.ndarray:
        image, member = self._pairs[k]
        z = self._zip
        h, w = _header(z.head(image), z.name(image))[:2]
        name = z.name(member)
        grey = _grey(_colour(z.read(member), name), name, False,
                     "A mask is not read from colours. Is this a picture, or a mask of several classes?")
        if grey.shape != (h, w):
            raise ValueError(f"{name}: the mask is {grey.shape[0]}x{grey.shape[1]} (height x width), its image "
                             f"{z.name(image)} is {h}x{w}; a mask is put where its image is, pixel for pixel, so "
                             "it must have the image's size")
        cut = math.ceil(self._threshold * np.iinfo(grey.dtype).max)     # 128 of 255, 32768 of 65535 at 0.5
        return self._put(k, grey >= cut)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _names(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(n, str) for n in value)


def _measured(z: _Zip, images: list[str]) -> str:
    """What the images offer `canvas` and `bits`: the largest height and width among their headers, and their
    bit depths."""
    heads = [_header(z.head(n), z.name(n)) for n in images]
    sizes = [h[:2] for h in heads]
    tall = max(range(len(sizes)), key=lambda k: sizes[k][0])
    wide = max(range(len(sizes)), key=lambda k: sizes[k][1])
    layouts = Counter(_layout(h[2], h[3]) for h in heads)
    depths = sorted({h[2] for h in heads})
    first = {d: next(n for n, h in zip(images, heads) if h[2] == d) for d in depths}
    mixed = (f"two bit depths (the first 8-bit file is {first[8]!r}, the first 16-bit one {first[16]!r}), so "
             "params.bits is 16 and the 8-bit files are given times 257, the same share of full scale"
             if len(depths) > 1 else f"one bit depth, so params.bits is {depths[0]}")
    return (f"the {len(images)} images of the array are {min(s[0] for s in sizes)} to {sizes[tall][0]} high and "
            f"{min(s[1] for s in sizes)} to {sizes[wide][1]} wide ({len(set(sizes))} different sizes; the highest "
            f"is {images[tall]!r}, {sizes[tall][0]}x{sizes[tall][1]}, the widest {images[wide]!r}, "
            f"{sizes[wide][0]}x{sizes[wide][1]}), so params.canvas is [{sizes[tall][0]}, {sizes[wide][1]}]. They "
            f"are {', '.join(f'{c} {what}' for what, c in layouts.most_common())}: {mixed}")


def _mask_names(z: _Zip, images: list[str], rule: list[str]) -> dict[str, str]:
    """image member -> the member `rule` (a regular expression and a replacement) names as its mask."""
    pattern, replacement = rule
    try:
        found = [re.fullmatch(pattern, n) for n in images]
        unmatched = [n for n, m in zip(images, found) if m is None]
        if unmatched:
            raise ValueError(f"the expression of params.masks, {pattern!r}, must match the whole member name of "
                             f"every image params.glob chooses; it does not match {len(unmatched)} of "
                             f"{len(images)}: {_some(unmatched)}")
        return {n: m.expand(replacement) for n, m in zip(images, found)}
    except (re.error, IndexError) as e:
        raise ValueError(f"params.masks {rule!r} is not a regular expression and a replacement for it "
                         f"({e}); the replacement names the expression's groups as \\1, \\2 or \\g<name>") from e


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, glob, rule, canvas, bits = p.get("array"), p.get("glob"), p.get("masks"), p.get("canvas"), p.get("bits")
    no_mask, no_image = p.get("unpaired_images"), p.get("unpaired_masks")
    leave_out, marks, threshold = p.get("leave_out", []), p.get("colour_marks", []), p.get("threshold", 0.5)
    if array not in ARRAYS:
        raise ValueError(f"params.array says which array this is: 'images' (the raw: the images that have a "
                         f"mask, one grey sample) or 'masks' (the label: their masks, 1 and 0); got {array!r}")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.png', got {glob!r}")
    if rule is not None and not (_names(rule) and len(rule) == 2 and rule[0]):
        raise ValueError("params.masks must be [expression, replacement], two strings: a regular expression that "
                         "matches an image's whole member name and the replacement that makes its mask's member "
                         f"name, such as ['images/(.*)[.]png', 'masks/\\\\1_mask.png']; got {rule!r}")
    for key, value in (("unpaired_images", no_mask), ("unpaired_masks", no_image)):
        if value is not None and not _whole(value):
            raise ValueError(f"params.{key} is a number of files, a whole number; got {value!r}")
    for key, value in (("leave_out", leave_out), ("colour_marks", marks)):
        if not _names(value):
            raise ValueError(f"params.{key} is a list of images' member names; got {value!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if bits is not None and not (_whole(bits) and bits in DEPTHS):
        raise ValueError(f"params.bits is the bit depth of the images' array, 8 or 16; got {bits!r}")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
        raise ValueError("params.threshold must be a number above 0 and at most 1, the share of a mask file's "
                         f"full scale (255 or 65535) from which a pixel is 1; got {threshold!r}")
    if len(src.urls) != 1 or set(src.urls[0].partition("::")[2]) & set("*?["):
        raise ValueError(f"the urls name one zip, which holds the images and the masks; the patterns for the "
                         f"files inside it go in params.glob and params.masks. Got {list(src.urls)}")
    z = _Zip(src.urls[0], io)
    images = [n for n in z.names if fnmatchcase(n, glob or "")]
    if not images or rule is None:
        if not glob:
            what = "params.glob is missing"
        elif not images:
            what = f"no member of {z.url} matches params.glob {glob!r}"
        else:
            what = (f"params.masks is missing (params.glob matches {len(images)} files, the first "
                    f"{images[0]!r}, the last {images[-1]!r})")
        raise ValueError(f"{what}. params.glob is a pattern over the member names for the images (fnmatch; `*` "
                         "also crosses `/`), such as '<folder>/*.png'; params.masks is [expression, replacement], "
                         "a regular expression that matches an image's whole member name and the replacement "
                         "that makes its mask's member name of it, such as ['<folder>/(.*)[.]png', "
                         f"'<mask folder>/\\\\1_mask.png']. {z.url} holds: {_folders(z)}")

    # pairing by rule: image -> the member its mask would be
    mask_of = _mask_names(z, images, rule)
    owner: dict[str, str] = {}
    for n in images:
        if owner.setdefault(mask_of[n], n) != n:
            raise ValueError(f"params.masks {rule!r} names one mask, {mask_of[n]!r}, for two images, "
                             f"{owner[mask_of[n]]!r} and {n!r}; an image has its own mask")
    members, chosen = set(z.names), set(images)
    both = sorted(chosen & set(mask_of.values()))
    if both:
        raise ValueError(f"params.glob {glob!r} also matches {len(both)} files that params.masks {rule!r} names "
                         f"as the masks of other matches ({_some(both, 4)}); make the glob choose the images "
                         "only")
    pairs = [(n, mask_of[n]) for n in images if mask_of[n] in members]
    bare = [n for n in images if mask_of[n] not in members]
    folders = sorted({m.rpartition("/")[0] for m in mask_of.values()})
    spare = [n for n in z.names if n.rpartition("/")[0] in folders and n not in owner and n not in chosen]
    where = " and ".join(f"{f}/" if f else "the zip's top level" for f in folders[:4])
    if not pairs:
        raise ValueError(f"params.masks {rule!r} finds no mask for any of the {len(images)} images params.glob "
                         f"{glob!r} chooses: the first image is {images[0]!r}, so its mask would be "
                         f"{mask_of[images[0]]!r}. {where} holds {len(spare)} other files"
                         f"{': ' + _some(spare) if spare else ''}. {z.url} holds: {_folders(z)}")
    if len(bare) != (no_mask or 0) or len(spare) != (no_image or 0):
        said = ", ".join(f"params.{key} is {'not given' if value is None else value}"
                         for key, value in (("unpaired_images", no_mask), ("unpaired_masks", no_image)))
        none = f" ({_some(bare)}, whose masks would be {_some([mask_of[n] for n in bare], 3)})" if bare else ""
        raise ValueError(f"of the {len(images)} images params.glob {glob!r} chooses, {len(pairs)} have the mask "
                         f"params.masks {rule!r} names and {len(bare)} have none{none}; {len(spare)} other files "
                         f"in {where} are the mask of none of them"
                         f"{' (' + _some(spare) + ')' if spare else ''}; and {said}. The planes of this array are "
                         f"the {len(pairs)} images that have a mask: an image without one is left out, not given "
                         "a plane of zeros, and a mask without an image is not read. If the files listed are "
                         "masks of the images listed under names the rule does not make, params.masks is wrong. "
                         f"If they are not, state what is left out: set params.unpaired_images to {len(bare)} "
                         f"and params.unpaired_masks to {len(spare)}, on the raw and on the label")
    paired = [n for n, _ in pairs]
    for key, value in (("leave_out", leave_out), ("colour_marks", marks)):
        wrong = [n for n in value if n not in paired] or [n for n in value if value.count(n) > 1]
        if wrong:
            raise ValueError(f"params.{key} names images that have a mask, by member name, each once; not so: "
                             f"{_some(wrong)}. An image without a mask is left out already. The {len(pairs)} "
                             f"paired images params.glob chooses are {_some(paired, 4)}")
    pairs = [pair for pair in pairs if pair[0] not in set(leave_out)]
    if not pairs:
        raise ValueError("params.leave_out leaves out every paired image; no plane remains")
    if canvas is None or (bits is None and array == "images"):
        missing = " and ".join(f"params.{key}" for key, value in (("canvas", canvas), ("bits", bits)) if value is None)
        raise ValueError(f"{missing} missing: {_measured(z, [n for n, _ in pairs])}. Give params.canvas and "
                         "params.bits as named, the same to the raw and to its label; open then reads no image")
    size = (canvas[0], canvas[1])
    if array == "images":
        return _Images(z, pairs, size, bits, set(marks))
    return _Masks(z, pairs, size, float(threshold))
