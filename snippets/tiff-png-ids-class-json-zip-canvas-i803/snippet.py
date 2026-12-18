"""Grey TIFF images, or the instances of one class from their colour-coded PNG masks, of differing height and
width, chosen by glob from the members of a zip, one file per z plane.

The zip holds, per image, three members that share a base name:

    <folder>/images/<name>.tif              one grey plane, 8 or 16 unsigned bits
    <folder>/labels/masks/<name>.png        RGB or RGB with alpha, 8 bits a sample: a pixel's instance id is
                                            R + 256 * G + 65536 * B, and 0 is the background
    <folder>/labels/classes/<name>.json     {"annotations": [{"id": <instance id>, "category_id": <class>}, ...]}

`params.glob` picks the images (a raw array, uint16) or the masks (a label array, uint32). Of a mask the array
holds the instances whose `category_id` is `params.class_id`, with the ids the mask gives them; every other pixel
is 0. An array has one shape, so every plane is a canvas (height, width): a file's pixels sit unchanged in the
centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled. Planes are ordered by base
name (digit runs compare as numbers), so the images and the masks of one set of folders pair plane for plane.

The canvas is `params.canvas`, or, without it, the largest height and the largest width among the files, which
`open_array` reads from every header. No pixel is decoded at open; `read` decodes the files it needs, and checks
that a mask has the height and width of its image.
"""
import json
import re
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
RAW = np.dtype("uint16")    # of an array of images: the files are unsigned, of 8 or 16 bits
IDS = np.dtype("uint32")    # of an array of masks: an id is three bytes of a pixel
ID_MAX = (1 << 24) - 1      # the largest id three bytes hold
OFFER_MAX = 40              # folders listed in an error
SHOWN = 10                  # ids or names listed in an error
MASKS = ("labels", "masks")             # the folders a mask lies in, under the folder of its image set
CLASSES = ("labels", "classes")         # where its class file lies
IMAGES = ("images",)                    # where its image lies
IMAGE_EXTS = (".tif", ".tiff")
LAYOUT = ("an image is <folder>/images/<name>.tif, its mask <folder>/labels/masks/<name>.png and the mask's "
          "class file <folder>/labels/classes/<name>.json")


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # read by range, or the staged file when the zip is in the cache
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # no Content-Length, or a server without Range: staged whole
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]
        self.members = {i.filename: i for i in self.infos}


class _Image:
    """One grey TIFF: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"

    def _tiff(self) -> tifffile.TiffFile:
        """The member as a TIFF. Its tags may follow its pixels, so the member is read (and inflated) whole;
        zipfile checks its CRC."""
        data = self.zip.zf.read(self.info)
        if data[:8] == PNG:
            raise ValueError(f"{self.name} is a PNG among TIFF images; one array is the images (TIFF) or the masks "
                             f"(PNG) of the folders, so params.glob has to match one kind: {LAYOUT}")
        if data[:4] not in TIFF:
            raise ValueError(f"{self.name} is not a TIFF: its first bytes are {data[:8]!r}")
        try:
            return tifffile.TiffFile(BytesIO(data))
        except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
            raise ValueError(f"{self.name} starts like a TIFF but cannot be read as one: {e}") from e

    def size(self) -> tuple[int, int]:
        """(height, width) from the file's tags; a file this snippet does not read raises."""
        with self._tiff() as tif:
            return _tiff_size(tif, self.name)

    def pixels(self) -> np.ndarray:
        """The image decoded whole, (height, width), unsigned 8 or 16 bit."""
        with self._tiff() as tif:
            return np.asarray(tif.asarray(series=0)).reshape(_tiff_size(tif, self.name))


def _tiff_size(tif: tifffile.TiffFile, name: str) -> tuple[int, int]:
    """(height, width) of a TIFF that holds one grey plane of 8 or 16 unsigned bits; any other TIFF raises and
    says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError(f"{name} starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    if len(tif.pages) != 1 or len(tif.series) != 1 or axes != "YX":
        raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with "
                         f"axes {series.axes!r} {tuple(series.shape)}; this snippet reads one grey (YX) plane per "
                         "file")
    dtype = np.dtype(series.dtype)
    # a ColorMap beside MINISBLACK is ImageJ's display LUT: the samples are intensities, and it is not applied
    if dtype.kind != "u" or dtype.itemsize > 2 or int(page.photometric) != 1:
        raise ValueError(f"{name}: a TIFF of {dtype.name} samples, photometric {page.photometric!r}; this "
                         "snippet reads grey images of 8 or 16 unsigned bits only (photometric MINISBLACK: no "
                         "palette, no inverted grey)")
    sizes = dict(zip(series.axes, series.shape))
    return int(sizes["Y"]), int(sizes["X"])


class _Mask:
    """One colour-coded mask: its member, the image it was drawn on, and the class of each of its instances."""

    def __init__(self, z: _Zip, info: ZipInfo, image: _Image, classes_name: str, classes: dict[int, int]):
        self.zip, self.info, self.image = z, info, image
        self.name = f"{z.url}::{info.filename}"
        self.classes_name, self.classes = classes_name, classes     # instance id -> category_id
        self.class_id = -1              # set by open_array once the class files are read
        self._paired = False            # the image's size was compared with the mask's

    def size(self) -> tuple[int, int]:
        """(height, width) from the PNG's header, its first 29 bytes."""
        with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
            return _png_size(member.read(PNG_HEAD), self.name)

    def pair(self, size: tuple[int, int]) -> None:
        """A mask lies on its image pixel for pixel, and both are centred on the canvas by their own size: a
        mask of another height or width than its image would be drawn beside its objects. Costs the image's
        member, read whole for its tags; once per mask."""
        if self._paired:
            return
        of_image = self.image.size()
        if of_image != size:
            raise ValueError(f"{self.name}: the mask is {size[0]}x{size[1]} (height x width) and its image "
                             f"{self.image.name} is {of_image[0]}x{of_image[1]}; a mask is read only onto an "
                             "image of its own height and width")
        self._paired = True

    def pixels(self) -> np.ndarray:
        """The instances of the class, (height, width) uint32: a pixel of an instance whose category_id is
        `class_id` holds the instance's id, any other pixel 0."""
        data = self.zip.zf.read(self.info)      # zipfile inflates the member and checks its CRC
        size = _png_size(data, self.name)
        self.pair(size)
        img = np.asarray(imagecodecs.png_decode(data))
        if img.shape[:2] != size or img.ndim != 3 or img.shape[2] not in (3, 4) or img.dtype != np.uint8:
            raise ValueError(f"{self.name}: a colour PNG of {size[0]}x{size[1]} decoded as {img.dtype} "
                             f"{img.shape}; this snippet reads RGB of 8 bits a sample, with or without alpha")
        if img.shape[2] == 4 and not (img[..., 3] == 255).all():
            # the masks this was written on are opaque throughout; what a transparent pixel would mean is not known
            raise ValueError(f"{self.name}: {int((img[..., 3] != 255).sum())} pixels are not opaque (alpha below "
                             "255); this snippet reads the ids of opaque masks only and does not guess what "
                             "transparency marks")
        ids = img[..., 0].astype(IDS) | img[..., 1].astype(IDS) << 8 | img[..., 2].astype(IDS) << 16
        n = max(self.classes, default=0) + 1
        top = int(ids.max()) if ids.size else 0
        unlisted = [top] if top >= n else []
        if not unlisted:
            listed = np.zeros(n, bool)
            listed[[0, *self.classes]] = True       # 0 is the background
            unlisted = np.flatnonzero((np.bincount(ids.ravel(), minlength=n) > 0) & ~listed).tolist()
        if unlisted:
            raise ValueError(f"{self.name}: the mask holds instance id {_some(unlisted)} (R + 256 * G + 65536 * B "
                             f"of a pixel), which {self.classes_name} does not list ({len(self.classes)} "
                             f"annotations, ids {min(self.classes, default=0)} to {n - 1}); the class of such an "
                             "instance is not known")
        keep = [i for i, c in self.classes.items() if c == self.class_id]
        lut = np.zeros(n, IDS)
        lut[keep] = keep
        return lut[ids]


def _png_size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) from the IHDR of a mask: RGB or RGB with alpha, 8 bits a sample. Any other file raises
    and says what it is."""
    if head[:4] in TIFF:
        raise ValueError(f"{name} is a TIFF among PNG masks; one array is the images (TIFF) or the masks (PNG) "
                         f"of the folders, so params.glob has to match one kind: {LAYOUT}")
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG: its first bytes are {head[:8]!r}")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour not in (2, 6) or bits != 8:
        raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         "sample; this snippet reads masks whose colours code instance ids: RGB or RGB with "
                         "alpha, 8 bits a sample (id = R + 256 * G + 65536 * B)")
    return height, width


def _some(values: list) -> str:
    """The first few of a list, for an error."""
    more = f", ... ({len(values)} in all)" if len(values) > SHOWN else ""
    return ", ".join(str(v) for v in values[:SHOWN]) + more


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _classes(z: _Zip, member: str) -> dict[int, int]:
    """A class file as instance id -> category_id. The file is {"annotations": [{"id": .., "category_id": ..}]};
    anything else raises and says what was found."""
    name = f"{z.url}::{member}"
    try:
        doc = json.loads(z.zf.read(z.members[member]))
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"{name} is not JSON: {e}") from e
    rows = doc.get("annotations") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        found = f"an object with the keys {_some(sorted(map(str, doc)))}" if isinstance(doc, dict) else \
            f"a {type(doc).__name__}"
        raise ValueError(f"{name}: a class file is an object whose 'annotations' is a list of "
                         f"{{'id': <instance id>, 'category_id': <class>}}; this one is {found}")
    classes: dict[int, int] = {}
    for row in rows:
        if not (isinstance(row, dict) and _whole(row.get("id"), 1) and row["id"] <= ID_MAX
                and _whole(row.get("category_id"), 0)):
            raise ValueError(f"{name}: an annotation is {{'id': <instance id, 1 to {ID_MAX}>, 'category_id': "
                             f"<class, a whole number from 0>}}; this file holds {str(row)[:200]}")
        if row["id"] in classes:
            raise ValueError(f"{name} lists instance id {row['id']} twice; an instance has one class")
        classes[row["id"]] = row["category_id"]
    return classes


class _Canvas:
    axes = "zyx"                # z is there for one file too
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that file
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_Image] | list[_Mask], dtype: np.dtype, canvas: tuple[int, int], measured: bool):
        self._files = files                             # one per z plane
        self.dtype = dtype
        self._canvas, self._measured = canvas, measured
        self.shape = (len(files), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: file k, decoded whole, in the centre of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img = file.pixels()
        (h, w), (H, W) = img.shape, self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest file, or leave params.canvas out "
                    "and the snippet measures the largest height and width itself")
            raise ValueError(f"{file.name}: the file is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = img           # an 8-bit image's values, unchanged, in 16 bits
        self._last = (k, plane)
        return plane


def _natural(name: str) -> list[tuple[int, int | str]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t]


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more)


def _mask(z: _Zip, info: ZipInfo) -> _Mask:
    """A mask with its image and its class file, found by the mask's place in the zip."""
    name = f"{z.url}::{info.filename}"
    *folders, base = info.filename.split("/")
    stem = base.rpartition(".")[0] or base
    if tuple(folders[-len(MASKS):]) != MASKS:
        raise ValueError(f"{name} is a PNG outside a labels/masks/ folder; this snippet finds a mask's image and "
                         f"class file by their places ({LAYOUT}); {_offer(z.infos)}")
    root = folders[:-len(MASKS)]
    classes_name = "/".join([*root, *CLASSES, f"{stem}.json"])
    images = ["/".join([*root, *IMAGES, stem + ext]) for ext in IMAGE_EXTS]
    image = next((m for m in images if m in z.members), None)
    for wanted, found in ((classes_name, classes_name in z.members), (images[0], image is not None)):
        if not found:
            raise ValueError(f"{name}: the zip has no member {wanted!r} ({LAYOUT}); {_offer(z.infos)}")
    return _Mask(z, info, _Image(z, z.members[image]), f"{z.url}::{classes_name}", _classes(z, classes_name))


def _class_offer(masks: list[_Mask]) -> str:
    """The classes the class files name, with how many instances and masks have each: the choices of class_id."""
    instances: dict[int, int] = {}
    files: dict[int, int] = {}
    for mask in masks:
        for c in mask.classes.values():
            instances[c] = instances.get(c, 0) + 1
        for c in set(mask.classes.values()):
            files[c] = files.get(c, 0) + 1
    if not instances:
        return f"the class files of the {len(masks)} masks list no instance"
    return (f"the class files of the {len(masks)} masks give category_id "
            + ", ".join(f"{c} ({instances[c]} instances in {files[c]} masks)" for c in sorted(instances))
            + "; the files do not name the classes")


def open_array(src: Source, io: IO) -> Array:
    glob, class_id, canvas = (src.params.get(k) for k in ("glob", "class_id", "canvas"))
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob must be a member name pattern such as '*/images/*.tif' (the images) or "
                         f"'*/labels/masks/*.png' (the masks), got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if class_id is not None and not _whole(class_id, 0):
        raise ValueError(f"params.class_id must be a category_id of the class files, a whole number from 0, got "
                         f"{class_id!r}")
    if not src.urls:
        raise ValueError("no urls: each url names a zip, and params.glob the images or the masks inside it")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    chosen: dict[str, tuple[_Zip, ZipInfo]] = {}        # by base name without extension
    for url in src.urls:
        if "::" in url:
            raise ValueError(f"{url}: a url names the zip itself; the pattern for the files inside it goes in "
                             "params.glob")
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the files, and "
                             "params.glob the images or the masks inside it") from e
        matched = [i for i in z.infos if fnmatchcase(i.filename, glob)]
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(z.infos)}")
        for info in matched:
            base = info.filename.rpartition("/")[2]
            stem = base.rpartition(".")[0] or base
            if stem in chosen:
                other = chosen[stem]
                raise ValueError(f"{other[0].url}::{other[1].filename} and {url}::{info.filename} have the same "
                                 f"base name {stem!r}; planes are ordered by base name, so one array is the images "
                                 f"or the masks of the folders and no two of its files share a name ({LAYOUT})")
            chosen[stem] = (z, info)
    ordered = [chosen[stem] for stem in sorted(chosen, key=_natural)]
    z, info = ordered[0]
    with z.zf.open(info) as member:
        magic = member.read(8)
    files: list[_Image] | list[_Mask]
    if magic == PNG:
        files = masks = [_mask(z, info) for z, info in ordered]     # reads every class file
        offered = sorted({c for mask in masks for c in mask.classes.values()})
        if class_id is None:
            raise ValueError(f"params.glob {glob!r} matches masks, and a label array is the instances of one "
                             f"class: params.class_id is required; {_class_offer(masks)}")
        if class_id not in offered:
            raise ValueError(f"params.class_id {class_id} is not a class of these masks; {_class_offer(masks)}")
        for mask in masks:
            mask.class_id = class_id
        dtype = IDS
    elif magic[:4] in TIFF:
        if class_id is not None:
            raise ValueError(f"params.glob {glob!r} matches TIFF images ({z.url}::{info.filename}), which have no "
                             "classes: leave params.class_id out for the images, or give the pattern of the masks "
                             f"({LAYOUT})")
        files = [_Image(z, info) for z, info in ordered]
        dtype = RAW
    else:
        raise ValueError(f"{z.url}::{info.filename} is neither a TIFF image nor a PNG mask: its first bytes are "
                         f"{magic!r}; {LAYOUT}")
    if canvas is not None:
        h, w = files[0].size()      # the first file's header only: the others are checked when they are read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the file is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds the largest "
                             "file, or leave params.canvas out and the snippet measures the largest height and "
                             "width itself")
        return _Canvas(files, dtype, (canvas[0], canvas[1]), False)
    # every file's header, in the order the files lie in their zip: a range-read zip is then read front to back
    sizes = []
    for file in sorted(files, key=lambda f: (src.urls.index(f.zip.url), f.info.header_offset)):
        sizes.append(file.size())
        if isinstance(file, _Mask):
            file.pair(sizes[-1])    # every mask against its image, at open
    return _Canvas(files, dtype, (max(h for h, _ in sizes), max(w for _, w in sizes)), True)
