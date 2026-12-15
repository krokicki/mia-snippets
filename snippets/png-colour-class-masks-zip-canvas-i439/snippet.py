"""Pictures that differ in height and width and their colour-coded class masks, members of one zip: a picture
is an 8-bit PNG or a JPEG (`Images/<n>.png`), its mask an 8-bit RGB PNG named after it (`Masks/<n>_Mask.png`) in
which each class is painted in one colour. Two forms, for the raw array and the label array of one binding:

- without `params.masks`: the pictures, one per z plane with red, green and blue as the c axis (`zcyx`, uint8);
- with `params.masks`: the masks as class ids, one plane per picture (`zyx`, uint8): a pixel holds the position
  of its colour in the binding's `colours` table, counted from 1, and never the R, G, B samples.

In both forms the planes are the PICTURES `params.glob` chooses, sorted by member name as strings; the mask of
each is the member `params.masks` names for it. The masks are not sorted by their own names: `1_Mask.png` sorts
after `10_Mask.png`, `1.png` before `10.png`. Raw and labels take the same urls, `glob` and `canvas`, so plane k
of each is the k-th picture.

An array has one shape, so every plane is `params.canvas` (height, width): a picture sits unchanged in the centre
of its plane, at row (height - h) // 2 and column (width - w) // 2, its mask the same, and the rest of the plane
is 0. A mask must have the height and width of its picture, which `read` checks on the picture's header, since
that is what puts the two on the same pixels. Label id 0 is what no class covers: the plane around the mask, and
the pixels of `params.background` when the binding names such a colour. A pixel of any other colour raises at
`read`, naming the colours with their pixel counts.

A picture's alpha sample is left out where it is 255 on every pixel. A picture with pixels that are not opaque
(the edge of a picture that was rotated when it was registered to others, say) raises with their number, alpha
values and place, until the binding says `alpha: ignore`, which reads the stored colour samples as they are.

Each url names one zip. `open_array` reads the zips' directories only, once the params are given.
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
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
PICTURE_KINDS = (0, 2, 4, 6)    # the PNG pictures read, at 8 bits
MASK_KINDS = (2, 6)     # the mask files read: RGB, and RGB with an alpha that is opaque everywhere
STEM = "{stem}"         # in params.masks: a picture's file name without its extension
MAX_CLASSES = 255       # ids are uint8 and 0 is no class
UNLISTED = 0xFFFF       # the table's value for a colour the binding does not list
STRIP = 1 << 22         # pixels mapped at a time, so a large mask costs its decoded samples and little more
SHOWN = 16              # colours named in an error; a file with more unlisted ones is not a colour-coded mask
LISTED = 12             # names or folders an error lists
HEAD = 1 << 16          # bytes of a JPEG picture read first when only its header is wanted
TEXTS = (".txt", ".json", ".csv", ".yaml", ".yml", ".md")       # files that may say what the colours mean

Pair = tuple[ZipFile, str, str, str]    # (open zip, its url, picture member, mask member or ""): one z plane


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _key(colour: object, what: str) -> int:
    """One [r, g, b] colour as a 24-bit number (r << 16 | g << 8 | b)."""
    if not (isinstance(colour, list) and len(colour) == 3 and all(type(v) is int and 0 <= v <= 255 for v in colour)):
        raise ValueError(f"{what} must be [r, g, b] with integers 0..255, got {colour!r}")
    return colour[0] << 16 | colour[1] << 8 | colour[2]


def _keys(colours: object, background: object) -> tuple[list[int], int | None]:
    """(params.colours as 24-bit numbers, in id order from 1; params.background as one, or None)."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_CLASSES:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_CLASSES} [r, g, b] colours, the colour of "
                         f"class id 1 first, got {colours!r}")
    keys = [_key(c, f"params.colours[{k}]") for k, c in enumerate(colours)]
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice))
    ground = None if background is None else _key(background, "params.background")
    if ground in keys:
        raise ValueError(f"params.background {_rgb(ground)} is also params.colours[{keys.index(ground)}]; a "
                         "colour is a class or the background, not both")
    return keys, ground


def _pack(a: np.ndarray) -> np.ndarray:
    """(..., >= 3) uint8 samples as one 24-bit number per pixel, from the first three."""
    packed = a[..., 0].astype(np.uint32) << 16
    packed |= a[..., 1].astype(np.uint32) << 8
    packed |= a[..., 2]
    return packed


def _counted(packed: np.ndarray, most: int = SHOWN) -> str:
    """The colours of some pixels (24-bit numbers) with their pixel counts, the most frequent first."""
    keys, counts = np.unique(packed, return_counts=True)
    order = np.lexsort((keys, -counts))
    named = ", ".join(f"{_rgb(int(keys[k]))} ({int(counts[k])} px)" for k in order[:most])
    return named + (f", ... ({len(keys)} colours)" if len(keys) > most else "")


def _png_header(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) of the PNG whose first bytes are `data`."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    return height, width, depth, kind


def _jpeg_header(data: bytes) -> tuple[int, int] | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _picture_size(z: ZipFile, name: str, member: str) -> tuple[int, int]:
    """(height, width) of a picture, a PNG or a JPEG by its first bytes, from its header: the start of the member
    is inflated, not the member."""
    with z.open(member) as fh:
        data = fh.read(32)          # a PNG's signature and IHDR
        if data[:8] == PNG:
            return _png_header(data, name)[:2]
        if data[:3] != JPEG:
            raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r}); params.glob chooses the "
                             "pictures the masks were drawn on, whose headers give the size a mask must have")
        data += fh.read(HEAD)       # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_header(data)
            if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_header(data + fh.read())
        except ValueError as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _mask_size(z: ZipFile, name: str, member: str) -> tuple[int, int]:
    """(height, width) of a mask file from its header; raises on a file that is not a mask this snippet reads."""
    with z.open(member) as fh:
        data = fh.read(32)
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r}); a mask file is an 8-bit RGB PNG")
    height, width, depth, kind = _png_header(data, name)
    if depth != 8 or kind not in MASK_KINDS:
        raise ValueError(f"{name}: a {depth}-bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "masks stored as 8-bit RGB (or RGB with an opaque alpha), one colour per class. A palette "
                         "PNG's ids are its stored indices and a grey PNG's are its values: other snippets read "
                         "those")
    return height, width


def _colours(z: ZipFile, name: str, member: str) -> np.ndarray:
    """A mask file decoded: (Y, X, 3 or 4) uint8, of which the first three samples are the colour. A fourth
    sample is 255 on every pixel, or this raises."""
    height, width = _mask_size(z, name, member)
    data = z.read(member)           # zipfile inflates the member and checks its CRC
    try:
        a = np.asarray(imagecodecs.png_decode(data))
    except imagecodecs.PngError as e:
        raise ValueError(f"{name}: the PNG does not decode: {e}") from e
    # a fourth sample is the file's own alpha, or one the decoder makes for an RGB file that names a transparent
    # colour in a tRNS chunk: 0 on the pixels of that colour, 255 elsewhere
    if a.ndim != 3 or a.shape[:2] != (height, width) or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
        raise ValueError(f"{name}: an 8-bit PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which is not "
                         "what its header says")
    if a.shape[2] == 4:
        clear = a[..., 3] != 255
        if clear.any():
            raise ValueError(f"{name}: {int(clear.sum())} of the {height * width} pixels are not opaque (alpha "
                             f"{int(a[..., 3][clear].min())}..{int(a[..., 3][clear].max())}), over the stored "
                             f"colours {_counted(_pack(a[clear]))}. An alpha sample is left out only where it is "
                             "255 on every pixel: a pixel that is not opaque is not the colour stored under it, "
                             "and no param reads it as a class")
    return a


def _picture(data: bytes, name: str, ignore_alpha: bool) -> np.ndarray:
    """The picture in `data` as uint8 (Y, X, 3) RGB, a PNG or a JPEG by its first bytes. A grey picture is given
    as R = G = B. A PNG's alpha is left out when it is opaque everywhere, or when the binding says to ignore it."""
    if data[:8] == PNG:
        _, _, depth, kind = _png_header(data, name)
        if depth != 8 or kind not in PICTURE_KINDS:
            raise ValueError(f"{name}: a {depth}-bit {KINDS.get(kind, f'colour type {kind}')} PNG; the pictures "
                             "read are 8-bit grey, grey with alpha, RGB and RGB with alpha PNGs, and JPEGs")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{name}: the PNG does not decode: {e}") from e
        if a.ndim == 3 and a.shape[2] in (2, 4):    # grey with alpha, RGB with alpha, or a transparent colour (tRNS)
            alpha = a[:, :, -1]
            clear = alpha != 255
            if not ignore_alpha and clear.any():
                rows, cols = np.flatnonzero(clear.any(axis=1)), np.flatnonzero(clear.any(axis=0))
                raise ValueError(
                    f"{name}: {int(clear.sum())} of the picture's {alpha.size} pixels ({clear.mean():.2%}) are not "
                    f"opaque: alpha {int(alpha[clear].min())}..{int(alpha[clear].max())}, {int((alpha == 0).sum())} "
                    f"of them 0, in rows {int(rows[0])}..{int(rows[-1])} and columns {int(cols[0])}..{int(cols[-1])} "
                    f"of {alpha.shape[0]}x{alpha.shape[1]}, over stored samples "
                    f"{int(a[:, :, :-1][clear].min())}..{int(a[:, :, :-1][clear].max())}. An alpha sample is left "
                    "out only where it is 255 on every pixel. Where these pixels are few and the stored samples "
                    "under them are the picture (a sliver at the edge of a picture that was rotated or shifted), "
                    "params.alpha: ignore reads the stored samples as they are; where alpha cuts a shape out of "
                    "the picture, the stored samples under it are not the picture and this snippet does not "
                    "read it")
            a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
        what = "PNG"
    elif data[:3] == JPEG:
        a = np.asarray(imagecodecs.jpeg_decode(data))
        what = "JPEG"
    else:
        raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r})")
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the {what} decoded as {a.dtype} {a.shape}; the pictures read are 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3)")
    return np.repeat(a[:, :, None], 3, axis=2) if a.ndim == 2 else a


class _Planes:
    """One picture per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole file
    voxel_size_nm = None        # a PNG's pHYs and a JPEG's density are print sizes, and the masks state none
    dtype = np.dtype(np.uint8)
    axes: str
    shape: tuple[int, ...]

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int]):
        self._pairs = pairs
        self._canvas = canvas
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _corner(self, name: str, h: int, w: int) -> tuple[int, int]:
        """Row and column on the canvas of the first pixel of a file of h x w: it is centred."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{name}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                             "nothing is cropped, so give the canvas that holds the largest picture of the "
                             "array, the same to the raw and to its labels (leave params.canvas out and open "
                             "reads every header and names it)")
        return (H - h) // 2, (W - w) // 2

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # let go of the plane held before the next one is built
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx uint8: picture k, as R, G and B, in the centre of plane k and 0 around it."""
    axes = "zcyx"

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int], ignore_alpha: bool):
        super().__init__(pairs, canvas)
        self._ignore_alpha = ignore_alpha
        self.shape = (len(pairs), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        z, url, picture, _ = self._pairs[k]
        name = f"{url}::{picture}"
        img = _picture(z.read(picture), name, self._ignore_alpha)   # zipfile inflates the member, checks its CRC
        h, w = img.shape[:2]
        y, x = self._corner(name, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane


class _ClassPlanes(_Planes):
    """zyx uint8: the class ids of the mask of picture k in the centre of plane k, where the picture is."""
    axes = "zyx"

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int], keys: list[int], ground: int | None):
        super().__init__(pairs, canvas)
        self.shape = (len(pairs), *canvas)
        self._table = np.full(1 << 24, UNLISTED, np.uint16)     # 24-bit colour -> id
        self._table[keys] = np.arange(1, len(keys) + 1, dtype=np.uint16)
        if ground is not None:
            self._table[ground] = 0

    def _build(self, k: int) -> np.ndarray:
        z, url, picture, mask = self._pairs[k]
        a = _colours(z, f"{url}::{mask}", mask)
        h, w = a.shape[:2]
        size = _picture_size(z, f"{url}::{picture}", picture)
        if size != (h, w):
            raise ValueError(f"{url}::{mask}: the mask is {h}x{w} (height x width), its picture "
                             f"{url}::{picture} is {size[0]}x{size[1]}; a mask is put where its picture is, "
                             "pixel for pixel, so it must have the picture's size")
        y, x = self._corner(f"{url}::{mask}", h, w)
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = self._ids(a, f"{url}::{mask}")
        return plane

    def _ids(self, a: np.ndarray, name: str) -> np.ndarray:
        """(Y, X, 3 or 4) colours as (Y, X) ids; raises when a colour is not in the table."""
        out = np.empty(a.shape[:2], np.uint8)
        unlisted: dict[int, int] = {}       # colour -> pixels
        rows = max(1, STRIP // max(1, a.shape[1]))
        for y in range(0, a.shape[0], rows):
            packed = _pack(a[y:y + rows])
            ids = self._table[packed]
            bad = ids == UNLISTED
            if bad.any():
                for key, n in zip(*np.unique(packed[bad], return_counts=True)):
                    unlisted[int(key)] = unlisted.get(int(key), 0) + int(n)
                if len(unlisted) > SHOWN:
                    break
            out[y:y + rows] = ids.astype(np.uint8)
        if len(unlisted) > SHOWN:
            raise ValueError(f"{name}: more than {SHOWN} colours that the binding does not list (so far "
                             f"{len(unlisted)}, e.g. {', '.join(_rgb(k) for k in sorted(unlisted)[:4])}); this "
                             "does not look like a colour-coded mask with one colour per class (edges smoothed "
                             "between two classes make such colours)")
        if unlisted:
            named = ", ".join(f"{_rgb(k)} ({n} px)" for k, n in sorted(unlisted.items()))
            raise ValueError(f"{name}: {sum(unlisted.values())} of {out.size} pixels have a colour that the "
                             f"binding does not list: {named}. A colour that is a class is appended to "
                             "params.colours (the ids already given keep their meaning); the one colour of "
                             "pixels that belong to no class is params.background, read as 0")
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _files(z: ZipFile) -> list[str]:
    return sorted(n for n in z.namelist() if not n.endswith("/"))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in _files(z):
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] or file


def _fits(template: object) -> bool:
    """Whether `template` is a params.masks: folders, `../` only leading, then a file name with {stem} once, and
    no wildcard anywhere (a picture has one mask)."""
    if not isinstance(template, str) or set(template) & set("*?["):
        return False
    *steps, file = template.split("/")
    while steps and steps[0] == "..":
        steps = steps[1:]
    return file.count(STEM) == 1 and not any(s in ("", ".", "..") or STEM in s for s in steps)


def _mask_of(picture: str, template: str) -> str:
    """The member `template` names for the picture `picture`: the template's folders, from the picture's own
    folder, each leading `../` one folder up, then its file name with the picture's stem for {stem}."""
    parts = picture.split("/")[:-1]
    *steps, file = template.split("/")
    while steps and steps[0] == "..":
        if not parts:
            raise ValueError(f"params.masks {template!r} leads out of the zip from the picture {picture!r}: it has "
                             "more '../' than the picture has folders")
        parts, steps = parts[:-1], steps[1:]
    return "/".join(parts + steps + [file.replace(STEM, _stem(picture))])


def _pairs(z: ZipFile, url: str, glob: str | None, template: str | None) -> list[Pair]:
    """The pictures `glob` chooses in one zip, sorted by member name as strings, each with its mask (the label
    form, `template` given) or with none."""
    members = _files(z)
    pictures = [n for n in members if fnmatchcase(n, glob or "")]
    if not pictures:
        what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob the pattern of the PICTURES (in the label form too: the "
                         "pictures the masks were drawn on), over the member names (fnmatch; `*` also crosses "
                         f"`/`), anchored at their folder, such as '<folder>/*.png'. {url} holds: {_folders(z)}")
    if template is None:
        return [(z, url, p, "") for p in pictures]
    masks = [_mask_of(p, template) for p in pictures]
    chosen = set(pictures)
    both = [m for m in masks if m in chosen]
    if both:
        raise ValueError(f"params.glob {glob!r} also chooses mask files as pictures ({_some(both, 4)}); anchor it "
                         "at the pictures' folder or name, so that it matches the pictures alone")
    there = set(members)
    lacking = [f"{p} -> {m}" for p, m in zip(pictures, masks) if m not in there]
    if lacking:
        folders = sorted({m.rpartition("/")[0] for m in masks})
        held = [n for n in members if n.rpartition("/")[0] in folders and n not in chosen]
        raise ValueError(f"params.masks {template!r} names a mask that the zip does not hold for {len(lacking)} of "
                         f"the {len(pictures)} pictures params.glob {glob!r} chooses: {_some(lacking, 6)}. The "
                         f"folder(s) it names, {_some([f + '/' if f else '(top level)' for f in folders], 4)}, hold "
                         f"{len(held)} other files{': ' + _some(held, 6) if held else ''}. Every picture needs "
                         "its mask: write the pattern as the masks are named, or narrow params.glob (in the raw "
                         f"array as well) to the pictures that have one. {url} holds: {_folders(z)}")
    if len(set(masks)) != len(masks):
        seen: dict[str, str] = {}
        for p, m in zip(pictures, masks):
            if m in seen:
                raise ValueError(f"{url}: {seen[m]!r} and {p!r} have the same mask, {m!r} (their file names "
                                 "differ in the extension only); choose pictures of one format with params.glob")
            seen[m] = p
    return [(z, url, p, m) for p, m in zip(pictures, masks)]


def _texts(pairs: list[Pair]) -> str:
    """The text files of the first zip, by name: one of them may say which colour is which class."""
    names = [n for n in _files(pairs[0][0]) if n.lower().endswith(TEXTS) and not n.startswith("__MACOSX/")
             and not n.rpartition("/")[2].startswith("._")]
    return f" Files of the zip that may name the classes: {_some(names)}." if names else ""


def _offer(pairs: list[Pair]) -> str:
    """What a binding without params.colours is told: the colours of the first mask, which it is decoded for."""
    z, url, _, mask = pairs[0]
    packed = _pack(_colours(z, f"{url}::{mask}", mask))
    n = len(np.unique(packed))
    if n > MAX_CLASSES + 1:
        return (f"{url}::{mask}: params.colours is missing, and this file holds {n} colours, e.g. "
                f"{_counted(packed, 4)}; this does not look like a colour-coded mask with one colour per class")
    return ("params.colours is missing: the colours of the classes, a list of [r, g, b] of which the first is "
            "read as class id 1, the next as 2, and so on (0 is kept for what no class covers: the plane around "
            "a mask, and the colour params.background names, if the masks have one for pixels of no class). The "
            f"mask of the first of the {len(pairs)} pictures, {url}::{mask}, holds {n} colour(s): "
            f"{_counted(packed, MAX_CLASSES + 1)}. Other masks may hold more; a read names every colour the "
            f"binding lacks.{_texts(pairs)}")


def _measured(pairs: list[Pair]) -> str:
    """What the files offer `canvas`: the largest height and the largest width among the headers of the masks
    (the label form) or of the pictures, each size with its number of files, and the share that would be fill."""
    masks = bool(pairs[0][3])
    sizes = [_mask_size(z, f"{url}::{mask}", mask) if masks else _picture_size(z, f"{url}::{picture}", picture)
             for z, url, picture, mask in pairs]
    names = [p[3] if masks else p[2] for p in pairs]
    tall, wide = max(range(len(pairs)), key=lambda k: sizes[k][0]), max(range(len(pairs)), key=lambda k: sizes[k][1])
    low, narrow = min(s[0] for s in sizes), min(s[1] for s in sizes)
    count = Counter(sizes)
    listed = ", ".join(f"{h}x{w} ({n})" for (h, w), n in count.most_common(LISTED))
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * sizes[tall][0] * sizes[wide][1])
    return (f"the {'masks of the ' if masks else ''}{len(pairs)} pictures are {low} to {sizes[tall][0]} high and "
            f"{narrow} to {sizes[wide][1]} wide, in {len(count)} sizes (height x width, with the number of files): "
            f"{listed}{', ...' if len(count) > LISTED else ''}; the highest is {names[tall]!r}, the widest "
            f"{names[wide]!r}, so the canvas that holds them all is [{sizes[tall][0]}, {sizes[wide][1]}], of which "
            f"{fill:.0%} would be fill")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, template, canvas = src.params.get("glob"), src.params.get("masks"), src.params.get("canvas")
    colours, background, alpha = src.params.get("colours"), src.params.get("background"), src.params.get("alpha")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'Images/*.png', got {glob!r}")
    if template is not None and not _fits(template):
        raise ValueError("params.masks must be the name of a picture's mask file, from the picture's folder: "
                         "folders ('../' one folder up, only at the start), then a file name with {stem} once, "
                         "standing for the picture's file name without its extension, and no wildcard (a picture "
                         f"has one mask), such as '../Masks/{{stem}}_Mask.png'; got {template!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if template is None and (colours is not None or background is not None):
        raise ValueError("params.colours and params.background belong to the label form, which params.masks "
                         "selects: the name of a picture's mask file, from the picture's own folder, with {stem} "
                         "for the picture's file name without its extension, such as '../Masks/{stem}_Mask.png' "
                         "or '{stem}_mask.png'. Without params.masks the array is the pictures")
    if alpha is not None and (template is not None or alpha != "ignore"):
        raise ValueError(f"params.alpha is 'ignore' or absent, and belongs to the pictures (the form without "
                         f"params.masks); got {alpha!r}{' with params.masks' if template is not None else ''}. A "
                         "mask's alpha must be opaque")
    keys, ground = _keys(colours, background) if colours is not None else ([], None)
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures and their masks (at most one "
                             "'::'); the pattern for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    pairs: list[Pair] = []
    for url in urls:
        pairs += _pairs(_open_zip(url, io), url, glob, template)
    if template is not None and colours is None:
        raise ValueError(_offer(pairs))
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(pairs)}. Give that as params.canvas, the same to "
                         "the raw and to its labels (a mask has its picture's size, checked at read, so both "
                         "forms measure the same). Open then reads no file")
    if template is None:
        return _Pictures(pairs, (canvas[0], canvas[1]), alpha == "ignore")
    return _ClassPlanes(pairs, (canvas[0], canvas[1]), keys, ground)
