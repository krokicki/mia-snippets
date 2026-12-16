"""PNG images of differing height and width and their colour-coded mask PNGs (8-bit RGB, each class painted in
one colour), members of a zip, as a raw array and a label array that pair plane for plane. `params.glob` chooses
the images, sorted by name as strings: one image per z plane.

Raw form (no `masks`, no `colours`): the images, red, green and blue as the c axis (`zcyx`, uint8), a grey image as
R = G = B. An alpha sample is dropped when it is fully opaque; one that is not raises, unless `params.alpha` is
'drop', which returns the stored colour samples whatever alpha says.

Label form (`masks` and `colours`): plane k is the mask of the k-th image as class ids (`zyx`, uint8), whatever
order the mask names sort in. `params.masks` gives the name of an image's mask. A pixel's id is the position of
its colour in the binding's `colours` table; a colour the table does not list raises, naming it. A mask that does
not have its image's height and width raises.

An array has one shape, so every plane is `params.canvas` (height, width): a file's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0, in both
forms, so a mask's pixels are on its image's.

`open_array` reads the zips' directories and no file. `read` inflates and decodes the files it needs; the label
form also reads the header of each mask's image for its size.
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
RGB = 2                 # IHDR colour type of a truecolour PNG without alpha
STEM = "{stem}"         # in params.masks: the image's file name without its folder and its last extension
MAX_COLOURS = 256       # ids are uint8
STRIP = 1 << 22         # pixels mapped at a time, so a large mask costs its decoded samples and little more
SHOWN = 16              # colours named in an error; a file with more unlisted ones is not a colour-coded mask
HEAD = 1 << 16          # bytes of a JPEG image read first when its size is wanted
LISTED = 12             # folders an error lists

IMAGE_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}    # the IHDR colour types read; 3 is a palette
RAW = "jpeg-png-zip-canvas-glob-krokicki-65"                        # reads JPEG images, placed the same way

Pair = tuple[ZipFile, str, str, str | None]     # (open zip, its url, image member, mask member): one z plane


def _keys(colours: object) -> list[int]:
    """params.colours as one 24-bit number per colour (r << 16 | g << 8 | b), in id order."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_COLOURS:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_COLOURS} [r, g, b] colours, id 0 first, "
                         f"got {colours!r}")
    keys = []
    for k, c in enumerate(colours):
        if not (isinstance(c, list) and len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c)):
            raise ValueError(f"params.colours[{k}] must be [r, g, b] with integers 0..255, got {c!r}")
        keys.append(c[0] << 16 | c[1] << 8 | c[2])
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice))
    return keys


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _packed(a: np.ndarray) -> np.ndarray:
    """(Y, X, 3) uint8 colours as (Y, X) 24-bit numbers."""
    packed = a[:, :, 0].astype(np.uint32) << 16
    packed |= a[:, :, 1].astype(np.uint32) << 8
    packed |= a[:, :, 2]
    return packed


def _mask_size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) from the first bytes of a mask, which must be an 8-bit RGB PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{name}: the mask is not a PNG file (starts {head[:8]!r})")
    if len(head) < 26 or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != RGB or depth != 8:
        raise ValueError(f"{name}: a PNG of colour type {kind}, bit depth {depth}; this snippet reads 8-bit RGB "
                         "masks (colour type 2) only. The ids of a palette PNG are its stored indices and those of "
                         "a grey PNG its values: neither has a colour table to map")
    return height, width


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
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


def _image_size(z: ZipFile, member: str, name: str) -> tuple[int, int]:
    """(height, width) of an image, a PNG of any kind or a JPEG, from its header: the first bytes of the member
    are inflated, not the image."""
    with z.open(member) as fh:
        data = fh.read(32)          # a PNG's signature and IHDR
        if data[:8] == PNG:
            if len(data) < 26 or data[12:16] != b"IHDR":
                raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            return height, width
        if data[:3] != JPEG:
            raise ValueError(f"{name}: the image is neither a PNG nor a JPEG (starts {data[:8]!r}), so its size "
                             "cannot be compared with its mask's; params.glob must choose the images")
        data += fh.read(HEAD)       # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_size(data)
            if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_size(data + fh.read())
        except ValueError as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _image(data: bytes, name: str, drop: bool) -> np.ndarray:
    """The image in `data`, an 8-bit PNG, as uint8 (3, Y, X) RGB."""
    if data[:8] != PNG:
        raise ValueError(f"{name}: the image is not a PNG (starts {data[:8]!r}); the raw form of this snippet reads "
                         f"PNG images only. {RAW} reads JPEGs and places them the same way")
    if len(data) < 26 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    depth, kind = struct.unpack(">BB", data[24:26])
    if depth != 8 or kind not in IMAGE_KINDS:
        what = "a palette" if kind == 3 else IMAGE_KINDS.get(kind, f"colour type {kind}")
        raise ValueError(f"{name}: a {depth}-bit {what} PNG; the raw form of this snippet reads 8-bit grey, "
                         "grey+alpha, RGB and RGBA PNGs only")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim == 3 and a.shape[2] in (2, 4):        # grey+alpha, RGBA, or a transparent colour (tRNS)
        alpha = a[:, :, -1]
        if not drop and int(alpha.min()) != 255:
            ys, xs = np.nonzero(alpha != 255)
            raise ValueError(f"{name}: the PNG's alpha is not 255 everywhere: {len(ys)} of {alpha.size} pixels, in "
                             f"rows {ys.min()}..{ys.max()} and columns {xs.min()}..{xs.max()}, the lowest alpha "
                             f"{int(alpha.min())}. An alpha sample is dropped unasked only when it is fully opaque; "
                             "params.alpha 'drop' reads the stored colour samples whatever alpha says")
        a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the PNG decoded as {a.dtype} {a.shape}; the raw form of this snippet reads "
                         "8-bit grey (Y, X) and three-sample (Y, X, 3) images only")
    if a.ndim == 2:                                 # grey: the same value in R, G and B
        return np.repeat(a[None], 3, axis=0)
    return np.moveaxis(a, 2, 0)


def _decode(data: bytes, shape: tuple[int, int], name: str) -> np.ndarray:
    """The mask in `data` as uint8 (Y, X, 3)."""
    a = np.asarray(imagecodecs.png_decode(data))
    if a.shape != shape + (3,) or a.dtype != np.uint8:
        raise ValueError(f"{name}: decoded to {a.dtype} {a.shape}, not uint8 {shape + (3,)} as its header says (a "
                         "tRNS chunk adds an alpha sample, which this snippet does not read)")
    return a


class _Canvas:
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that file
    voxel_size_nm = None        # a PNG's pHYs chunk describes print size
    dtype = np.dtype(np.uint8)

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int], keys: list[int] | None, drop: bool):
        self._pairs, self._canvas, self._drop = pairs, canvas, drop
        self._label = keys is not None
        if keys is not None:
            order = np.argsort(keys)
            self._sorted = np.asarray(keys, np.uint32)[order]   # the table's colours, ascending
            self._id = order.astype(np.uint8)                   # the id of each of them
        self.axes = "zyx" if self._label else "zcyx"
        self._plane_shape = canvas if self._label else (3, *canvas)
        self.shape = (len(pairs), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built: its crops share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: the k-th image, or the ids of its mask, in the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            z, url, image, mask = self._pairs[k]
            name = f"{url}::{mask if self._label else image}"
            data = z.read(mask if self._label else image)       # zipfile inflates the member and checks its CRC
            if mask is None:
                picture = _image(data, name, self._drop)
                h, w = picture.shape[1:]
            else:
                h, w = _mask_size(data[:32], name)
                size = _image_size(z, image, f"{url}::{image}")
                if size != (h, w):
                    raise ValueError(f"{name}: the mask is {h}x{w} (height x width) and its image {image} is "
                                     f"{size[0]}x{size[1]}; a mask is placed where its image is, so it must be on "
                                     "its image's grid")
            H, W = self._canvas
            if h > H or w > W:
                raise ValueError(f"{name}: the file is {h}x{w} (height x width), larger than params.canvas "
                                 f"{H}x{W}; nothing is cropped, so give the canvas that holds the largest file, the "
                                 "same to the raw and its label (leave params.canvas out and open reads every "
                                 "file's header and names it)")
            if mask is not None:
                picture = self._ids(_decode(data, (h, w), name), name)
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.zeros(self._plane_shape, self.dtype)
            plane[..., y:y + h, x:x + w] = picture
            self._last = (k, plane)
        return self._last[1]

    def _ids(self, a: np.ndarray, name: str) -> np.ndarray:
        """(Y, X, 3) colours as (Y, X) ids; raises when a colour is not in the table."""
        out = np.empty(a.shape[:2], np.uint8)
        unlisted: Counter = Counter()       # colour -> pixels
        rows = max(1, STRIP // max(1, a.shape[1]))
        for y in range(0, a.shape[0], rows):
            packed = _packed(a[y:y + rows])
            at = np.minimum(np.searchsorted(self._sorted, packed), len(self._sorted) - 1)
            bad = self._sorted[at] != packed
            if bad.any():
                unlisted.update(dict(zip(*(v.tolist() for v in np.unique(packed[bad], return_counts=True)))))
                if len(unlisted) > SHOWN:
                    break
            out[y:y + rows] = self._id[at]
        if len(unlisted) > SHOWN:
            raise ValueError(f"{name}: more than {SHOWN} colours that params.colours does not list (so far "
                             f"{len(unlisted)}, e.g. {', '.join(_rgb(k) for k in sorted(unlisted)[:4])}); this "
                             "does not look like a colour-coded mask with one colour per class")
        if unlisted:
            named = ", ".join(f"{_rgb(k)} ({n} px)" for k, n in sorted(unlisted.items()))
            raise ValueError(f"{name}: {sum(unlisted.values())} of {out.size} pixels have a colour that "
                             f"params.colours does not list: {named}. Append each to the table (the ids already "
                             "given keep their meaning)")
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob and a mask name: its folders with the number of files of each extension and one
    file name, largest first."""
    found: dict[str, Counter] = {}
    first: dict[str, str] = {}
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            folder = folder + "/" if folder else "(top level)"
            found.setdefault(folder, Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
            if folder not in first or (first[folder].startswith(".") and not file.startswith(".")):
                first[folder] = file        # a picture's name rather than a sidecar's ('._1.png')
    # macOS sidecar folders last: their files have the images' names and are not images
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}; e.g. {first[d]})"
             for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _stem(member: str) -> str:
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] if "." in file.strip(".") else file


def _pairs(url: str, z: ZipFile, glob: object, masks: object, label: bool) -> list[Pair]:
    """The images of one zip that `glob` matches, sorted by name as strings, each with its mask member in the
    label form."""
    names = [n for n in z.namelist() if not n.endswith("/")]
    images = sorted(n for n in names if fnmatchcase(n, glob or ""))
    if not images:
        what = f"no member of {url} matches {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob a pattern over the member names that chooses the IMAGES "
                         "(in the label form too: the images the masks belong to, the glob of the raw the label "
                         f"pairs with), anchored at their folder, such as '<folder>/*.png'. {url} holds: "
                         f"{_folders(z)}")
    if not label:
        return [(z, url, n, None) for n in images]
    if masks is None:
        raise ValueError(f"params.masks is missing (the label form, which params.colours selects): the member name of an image's mask, with {STEM} where the "
                         "image's file name (without folder and extension) goes, such as "
                         f"'<folder>/{STEM}_mask.png'. The first image is {images[0]} (stem {_stem(images[0])!r}); "
                         f"{url} holds: {_folders(z)}")
    have = set(names)
    pairs = [(z, url, n, masks.replace(STEM, _stem(n))) for n in images]
    missing = [p for p in pairs if p[3] not in have]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(images)} images that {glob!r} matches have no mask named as "
                         f"params.masks {masks!r} says, e.g. {missing[0][2]} -> {missing[0][3]}, which is not in "
                         f"the zip. {url} holds: {_folders(z)}")
    if len({p[3] for p in pairs}) != len(pairs):
        raise ValueError(f"params.masks {masks!r} gives two images that {glob!r} matches the same mask (images of "
                         "one stem in two folders, or with two extensions); choose one set of images")
    return pairs


def _colours_held(pair: Pair) -> str:
    """What the first mask offers `colours`: the colours it holds, most pixels first."""
    name = f"{pair[1]}::{pair[3]}"
    data = pair[0].read(pair[3])
    values, counts = np.unique(_packed(_decode(data, _mask_size(data[:32], name), name)), return_counts=True)
    order = np.argsort(-counts, kind="stable")[:SHOWN]
    held = ", ".join(f"{_rgb(int(values[i]))} ({int(counts[i])} px)" for i in order)
    more = f", and {len(values) - SHOWN} more colours" if len(values) > SHOWN else ""
    return f"{name} holds {len(values)} colours: {held}{more}"


def _measured(pairs: list[Pair]) -> str:
    """What the files offer `canvas`: the largest height and the largest width among the headers of the masks
    (label form) or of the images (raw form)."""
    sizes = []
    for z, url, image, mask in pairs:
        if mask is None:
            sizes.append(_image_size(z, image, f"{url}::{image}"))
        else:
            with z.open(mask) as fh:
                sizes.append(_mask_size(fh.read(32), f"{url}::{mask}"))
    n = range(len(pairs))
    tall, wide = max(n, key=lambda k: sizes[k][0]), max(n, key=lambda k: sizes[k][1])
    low, narrow = min(s[0] for s in sizes), min(s[1] for s in sizes)
    what = "images" if pairs[0][3] is None else "masks"
    return (f"the {len(pairs)} {what} are {low} to {sizes[tall][0]} high and {narrow} to {sizes[wide][1]} wide "
            f"({len(set(sizes))} different sizes; the highest is {pairs[tall][3] or pairs[tall][2]}, "
            f"{sizes[tall][0]}x{sizes[tall][1]}, the widest {pairs[wide][3] or pairs[wide][2]}, {sizes[wide][0]}x{sizes[wide][1]}), "
            f"so the canvas that holds them all is [{sizes[tall][0]}, {sizes[wide][1]}]")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, masks = src.params.get("glob"), src.params.get("masks")
    canvas, colours, alpha = src.params.get("canvas"), src.params.get("colours"), src.params.get("alpha")
    label = masks is not None or colours is not None
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*.png', got {glob!r}")
    if masks is not None and (not isinstance(masks, str) or masks.count(STEM) != 1):
        raise ValueError(f"params.masks must be a member name holding {STEM} once, such as "
                         f"'set/masks/{STEM}_mask.png', got {masks!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if alpha is not None and (alpha != "drop" or label):
        raise ValueError(f"params.alpha is 'drop' or absent, and belongs to the raw form (no masks, no colours): "
                         f"masks have no alpha sample to drop; got {alpha!r}")
    keys = _keys(colours) if colours is not None else None
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images and masks (at most one '::'); the "
                             "patterns for the files inside it go in params.glob and params.masks")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    pairs = [p for url in urls for p in _pairs(url, _open_zip(url, io), glob, masks, label)]
    if label and keys is None:
        raise ValueError("params.colours is missing: the colour table, a list of [r, g, b] colours whose position "
                         f"is the class id, the background or unlabelled colour first (id 0). {_colours_held(pairs[0])}"
                         ". Other masks may hold more: a colour the table does not list raises at read and is named")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(pairs)}. Give that as params.canvas, the same "
                         "to the raw and to its label; open then reads no file")
    return _Canvas(pairs, (canvas[0], canvas[1]), keys, alpha == "drop")
