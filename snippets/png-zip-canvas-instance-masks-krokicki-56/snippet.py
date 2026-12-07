"""RGB PNG images of differing height and width, chosen by glob from the members of a zip, one image per z plane
(R, G, B as the c axis, or the samples `params.samples` names);
or, with `params.masks`, the instance masks of those images: one file per object, each a binary mask, merged into
one plane of instance ids per image.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. A mask
file is not placed: it must have the canvas's height and width, because the masks this snippet was written for
were drawn on a frame of one size with each image centred in it. Raw and label of one binding take the same urls,
`glob` and `canvas`, so plane k of both is the k-th image.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another).
`open_array` reads each zip's directory and, for images, decodes the first one; `read` decodes the files of the
planes it is asked for.
"""
from fnmatch import fnmatchcase
from io import BytesIO
from zipfile import ZipFile

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*")
SAMPLES = "rgb"                 # the letters of params.samples, in the decoded image's sample order
STEM = "{stem}"                 # in params.masks: an image's file name without its extension
MAX_ID = 65535                  # label planes are uint16

File = tuple[ZipFile, str, str]     # (open zip, its url, member name)


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    name = member.rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _image(f: File) -> np.ndarray:
    """The decoded image of one member as stored, (Y, X, 3): an 8 or 16 bit RGB PNG."""
    data = f[0].read(f[2])                  # zipfile inflates the member and checks its CRC
    if data[:8] != PNG:
        raise ValueError(f"{_name(f)} is not a PNG (starts {data[:8]!r})")
    # IHDR follows the signature: byte 24 is the bit depth, byte 25 the colour type (2 is RGB)
    if len(data) < 26 or data[25] != 2 or data[24] not in (8, 16):
        kind = f"colour type {data[25]}, {data[24]} bit" if len(data) >= 26 else "cut short"
        raise ValueError(f"{_name(f)}: a PNG that is not 8 or 16 bit RGB ({kind}; colour type 0 is grey, 3 a "
                         "palette, 4 and 6 carry alpha); this snippet reads three-sample RGB images only")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim != 3 or a.shape[2] != 3:      # an RGB PNG with a transparent colour (tRNS) decodes with alpha
        raise ValueError(f"{_name(f)}: the PNG decoded as {a.dtype} {a.shape}, not three samples (Y, X, 3)")
    return a


def _mask(f: File) -> np.ndarray:
    """One object's mask as a boolean (Y, X): a single-sample PNG or TIFF (told apart by the first bytes, not the
    name) that holds 0 and at most one other value."""
    data = f[0].read(f[2])
    if data[:8] == PNG:
        a = np.asarray(imagecodecs.png_decode(data))
    elif data[:4] in TIFF:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            if len(tif.pages) != 1:
                raise ValueError(f"{_name(f)}: a TIFF of {len(tif.pages)} pages; a mask file is one page")
            a = tif.pages[0].asarray()
    else:
        raise ValueError(f"{_name(f)} is neither a PNG nor a TIFF (starts {data[:8]!r})")
    if a.ndim != 2:
        raise ValueError(f"{_name(f)}: decoded as {a.dtype} {a.shape}; a mask file has one sample per pixel")
    values = np.unique(a)
    if len(values[values != 0]) > 1:
        raise ValueError(f"{_name(f)}: holds {len(values)} values ({values[:6].tolist()}"
                         f"{' ...' if len(values) > 6 else ''}); a mask file is one object, 0 outside it and one "
                         "value inside. Is this a label image of several ids, or an image?")
    return a != 0


class _Planes:
    """One image per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one image cost one decoding."""
    access = "plane"            # one image per z plane: any y/x region costs decoding that image's files whole
    voxel_size_nm = None        # neither the PNGs nor the masks state a pixel size (a PNG's pHYs is a print size)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, count: int):
        self._count = count
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self._count)[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self._count)[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Planes):
    """Image k in the centre of plane k, 0 around it: zcyx with the chosen samples as c (R, G, B without
    params.samples), zyx when one sample is chosen."""

    def __init__(self, files: list[File], canvas: tuple[int, int] | None, samples: str | None):
        super().__init__(len(files))
        self._files = files
        self._sel = [SAMPLES.index(ch) for ch in samples or SAMPLES]
        first = _image(files[0])
        if canvas is None:
            raise ValueError("params.canvas is required: [height, width] of every plane, at least the largest "
                             f"height and the largest width among the images. The first image, {_name(files[0])}, "
                             f"is {first.shape[0]}x{first.shape[1]} (height x width); where the binding has masks, "
                             "the canvas is their height and width")
        self._canvas = canvas
        self.axes = "zcyx" if len(self._sel) > 1 else "zyx"
        self.shape = (len(files), *((len(self._sel),) if len(self._sel) > 1 else ()), *canvas)
        self.dtype = np.dtype(first.dtype)
        self._last = (0, self._place(0, first))     # a first image larger than the canvas raises here

    def _build(self, k: int) -> np.ndarray:
        return self._place(k, _image(self._files[k]))

    def _place(self, k: int, img: np.ndarray) -> np.ndarray:
        if img.dtype != self.dtype:
            raise ValueError(f"{_name(self._files[k])}: a {img.dtype} image, but the first file "
                             f"{_name(self._files[0])} is {self.dtype}; all files of one array must agree")
        (h, w), (H, W) = img.shape[:2], self._canvas
        if h > H or w > W:
            raise ValueError(f"{_name(self._files[k])}: the image is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the largest "
                             "image of the array")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self.shape[1:], self.dtype)
        if len(self._sel) == 1:
            plane[y:y + h, x:x + w] = img[:, :, self._sel[0]]
        else:
            plane[:, y:y + h, x:x + w] = np.moveaxis(img[:, :, self._sel], 2, 0)
        return plane


class _Masks(_Planes):
    """zyx uint16: the masks of image k merged into plane k. A pixel holds the 1-based number, in name order, of
    the mask that covers it, 0 where none does; where masks overlap, the one covering fewer pixels is on top."""
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, masks: list[list[File]], canvas: tuple[int, int]):
        super().__init__(len(masks))
        self._masks = masks
        self._canvas = canvas
        self.shape = (len(masks), *canvas)

    def _build(self, k: int) -> np.ndarray:
        found = []
        for number, f in enumerate(self._masks[k], 1):
            mask = _mask(f)
            if mask.shape != self._canvas:
                raise ValueError(f"{_name(f)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height x width), "
                                 f"params.canvas is {self._canvas[0]}x{self._canvas[1]}; a mask is not placed, it "
                                 "must be the canvas (the frame its image is centred in)")
            found.append((int(mask.sum()), number, mask))
        plane = np.zeros(self._canvas, self.dtype)
        # the masks covering more pixels first, so a smaller one stays whole on top of a larger one it overlaps;
        # of two that cover as many, the later in name order is on top
        for _, number, mask in sorted(found, key=lambda m: (-m[0], m[1])):
            plane[mask] = number
        return plane


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _masks_of(z: ZipFile, url: str, images: list[str], template: str) -> list[list[File]]:
    """The mask members of each image of one zip, sorted by name: those matching `template` with `{stem}` replaced
    by the image's stem. Every member the template can match must be the mask of exactly one of the images."""
    before, _, after = template.partition(STEM)
    stems: dict[str, int] = {}
    for k, member in enumerate(images):
        if stems.setdefault(_stem(member), k) != k:
            raise ValueError(f"{url}: {images[stems[_stem(member)]]} and {member} have the same file name without "
                             f"extension, {_stem(member)!r}, so params.masks cannot tell their masks apart; choose "
                             "the images of one folder with params.glob")
    out: list[list[File]] = [[] for _ in images]
    unclaimed, total = [], 0
    for n in sorted(z.namelist()):
        if n.endswith("/") or not n.startswith(before) or not fnmatchcase(n[len(before):], "*" + after):
            continue
        total += 1
        rest = n[len(before):]
        # the stems that start `rest` and leave an ending the pattern after {stem} matches
        owners = [stems[rest[:i]] for i in range(1, len(rest) + 1)
                  if rest[:i] in stems and fnmatchcase(rest[i:], after)]
        if len(owners) > 1:
            raise ValueError(f"{url}::{n} matches params.masks for {len(owners)} images "
                             f"({', '.join(images[k] for k in owners[:3])}); a mask belongs to one image")
        if owners:
            out[owners[0]].append((z, url, n))
        else:
            unclaimed.append(n)
    if not total:
        raise ValueError(f"no member of {url} matches params.masks {template!r} for any image; the zip has "
                         f"{_folders(z)}")
    if unclaimed:
        raise ValueError(f"{len(unclaimed)} of the {total} members of {url} that params.masks {template!r} can "
                         f"match belong to none of the {len(images)} images params.glob chooses, e.g. "
                         f"{unclaimed[0]}; the masks pattern must cover the masks of these images only (one "
                         "folder per array), and an image without its file leaves masks without a plane")
    for k, files in enumerate(out):
        if len(files) > MAX_ID:
            raise ValueError(f"{url}::{images[k]} has {len(files)} masks; ids are uint16, at most {MAX_ID}")
    return out


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    template, count, samples = src.params.get("masks"), src.params.get("count"), src.params.get("samples")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'images/train/*.png', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if samples is not None and (not isinstance(samples, str) or not samples or len(set(samples)) != len(samples)
                                or not set(samples) <= set(SAMPLES)):
        raise ValueError(f"params.samples must be distinct letters of {SAMPLES!r} such as 'r', got {samples!r}")
    if template is not None:
        if samples is not None:
            raise ValueError("params.samples chooses the samples of the images (raw form); the label form "
                             "(params.masks) has none, drop it there")
        before = template.partition(STEM)[0] if isinstance(template, str) else ""
        if not isinstance(template, str) or template.count(STEM) != 1 or set(before) & set("*?["):
            raise ValueError("params.masks must be the member name pattern of an image's masks with {stem} once, "
                             "standing for the image's file name without extension, and wildcards only after it, "
                             f"such as 'masks/train/{{stem}}_*.png'; got {template!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    images: list[File] = []
    masks: list[list[File]] = []
    for url in urls:
        z = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the images, such as "
                             f"'images/train/*.png'; {url} has {_folders(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        images += [(z, url, n) for n in names]
        if template is not None:
            masks += _masks_of(z, url, names, template)
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but the urls and params.glob choose {len(images)} images")
    if template is None:
        return _Images(images, None if canvas is None else (canvas[0], canvas[1]), samples)
    if canvas is None:
        first = next((f for files in masks for f in files))
        shape = _mask(first).shape
        raise ValueError("params.canvas is required: [height, width] of the frame the masks were drawn on, the "
                         f"same as the raw's. The first mask, {_name(first)}, is {shape[0]}x{shape[1]} (height x "
                         "width)")
    return _Masks(masks, (canvas[0], canvas[1]))
