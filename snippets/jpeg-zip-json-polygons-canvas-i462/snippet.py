"""JPEG images of differing height and width in a zip, and the cell outlines a separate JSON file holds for them:
either the images (`read: image`) or the outlines filled as polygons (`read: instance` or `semantic`), one z plane
per image on a canvas the binding gives.

The JSON is a list with one entry per image, `{"image": <the JPEG's name without folder and extension>, "width",
"height", "species", "polygons": [[[x, y], ...], ...]}`, vertices in the pixels of that image; it is a plain url
of its own, not a member of the zip. The planes are the zip members `params.glob` matches, sorted by name, the
same for every form, so plane k of a label is the entry of plane k's image. An array has one shape, so every
plane is `params.canvas` (height, width): an image, or the polygons of its entry, sits unchanged in the centre of
its plane and the rest is 0. Nothing is cropped or resampled.

`open_array` reads the zip's directory, and for a label the whole JSON, for an image array the first JPEG's frame
header. A `read` decodes the images it is asked for; a label `read` reads its image's frame header only, to see
that the entry's width and height are the image's.
"""
import json
from fnmatch import fnmatchcase
from typing import Callable
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READS = ("image", "instance", "semantic")
HEAD = 1 << 16      # bytes of a JPEG searched first for its frame header; the whole member only when that is not enough
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
SHOWN = 40          # names an error lists before it cuts the list


def _listed(names: list[str]) -> str:
    return f"{names[:SHOWN]}" + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _jpeg_frame(data: bytes) -> tuple[int, int, int, int] | None:
    """(Y, X, samples, bits per sample) from the start-of-frame segment, or None when `data` ends before it;
    nothing is decoded."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 10 > len(data):
                break
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9], data[pos + 4])
        elif marker == 0xDA:                            # start of scan: no frame header came before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _frame(zf: ZipFile, name: str, where: str) -> tuple[int, int, int]:
    """(Y, X, samples) of the 8-bit JPEG member `name`, from its frame header."""
    with zf.open(name) as f:
        head = f.read(HEAD)
        if head[:3] != b"\xff\xd8\xff":
            raise ValueError(f"{where} is not a JPEG (starts {head[:4]!r})")
        frame = _jpeg_frame(head) or _jpeg_frame(head + f.read())
    if frame is None or min(frame[:2]) <= 0:
        raise ValueError(f"{where}: no JPEG start-of-frame segment with an image size found")
    if frame[2] not in (1, 3) or frame[3] != 8:
        raise ValueError(f"{where}: a JPEG of {frame[2]} samples of {frame[3]} bits; this snippet reads 8-bit grey "
                         "and three-sample JPEGs only")
    return frame[:3]


def _centred(size: tuple[int, int], canvas: tuple[int, int], where: str) -> tuple[slice, slice]:
    """The rows and columns an image of `size` (height, width) takes in the centre of the canvas."""
    (h, w), (H, W) = size, canvas
    if h > H or w > W:
        raise ValueError(f"{where}: the image is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                         "nothing is cropped, so give a canvas that holds the largest image of the array")
    return slice((H - h) // 2, (H - h) // 2 + h), slice((W - w) // 2, (W - w) // 2 + w)


def _image(zf: ZipFile, name: str, where: str, samples: int, canvas: tuple[int, int]) -> np.ndarray:
    """The decoded JPEG member on a canvas of zeros: (Y, X), or (3, Y, X) with the samples R, G, B as c."""
    data = zf.read(name)                    # zipfile inflates the member and checks its CRC
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{where} is not a JPEG (starts {data[:4]!r})")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or (a.shape[2:] or (1,)) != (samples,):
        raise ValueError(f"{where}: decoded as {a.dtype} {a.shape}, but the first image of the array is uint8 with "
                         f"{samples} sample(s); all images of one array must agree")
    rows, cols = _centred(a.shape[:2], canvas, where)
    if a.ndim == 2:
        plane = np.zeros(canvas, np.uint8)
        plane[rows, cols] = a
    else:
        plane = np.zeros((samples, *canvas), np.uint8)
        plane[:, rows, cols] = np.moveaxis(a, 2, 0)
    return plane


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _entries(doc: object, url: str) -> dict[str, dict]:
    """Image name -> its entry, from the JSON's list of entries."""
    if not isinstance(doc, list) or not doc:
        raise ValueError(f"{url}: not a list of image entries (image, width, height, species, polygons)")
    out: dict[str, dict] = {}
    for i, e in enumerate(doc):
        if not (isinstance(e, dict) and isinstance(e.get("image"), str) and isinstance(e.get("polygons"), list)
                and _whole(e.get("width")) and _whole(e.get("height"))):
            raise ValueError(f"{url}: entry {i} is not an image entry with 'image' (a name), 'width' and 'height' "
                             "(pixels) and 'polygons' (a list)")
        if e["image"] in out:
            raise ValueError(f"{url}: two entries for image {e['image']!r}")
        out[e["image"]] = e
    return out


def _polygons(entry: dict, where: str) -> list[np.ndarray]:
    """The polygons of one entry as (n, 2) arrays of x, y, in file order, each checked: 3 or more finite vertices."""
    out: list[np.ndarray] = []
    for i, p in enumerate(entry["polygons"], 1):
        try:
            a = np.asarray(p, dtype=np.float64)
        except (TypeError, ValueError):
            a = np.empty(0)
        if a.ndim != 2 or a.shape[1] != 2 or len(a) < 3 or not np.isfinite(a).all():
            raise ValueError(f"{where} polygon {i}: not the 3 or more [x, y] vertices of a polygon")
        out.append(a)
    if len(out) > 65535:
        raise ValueError(f"{where}: {len(out)} polygons exceed uint16 ids")
    return out


def _inside(x: np.ndarray, y: np.ndarray, ny: int, nx: int) -> tuple[int, int, np.ndarray]:
    """(row, column, mask) of the pixels of an (ny, nx) grid whose centres the closed polygon encloses: a nonzero
    winding number, so the part an outline goes round twice is inside too. Pixel (i, j) has its centre at
    x = j + 0.5, y = i + 0.5. The part outside the grid is cut off."""
    r0, r1 = (int(np.clip(v, 0, ny)) for v in (np.floor(y.min()), np.ceil(y.max())))
    c0, c1 = (int(np.clip(v, 0, nx)) for v in (np.floor(x.min()), np.ceil(x.max())))
    if r1 <= r0 or c1 <= c0:
        return r0, c0, np.zeros((0, 0), bool)
    xa, ya, xb, yb = x, y, np.roll(x, -1), np.roll(y, -1)       # edge k runs from vertex k to vertex k + 1
    yc = np.arange(r0, r1)[:, None] + 0.5                       # pixel-centre rows
    with np.errstate(divide="ignore", invalid="ignore"):
        xc = xa + (yc - ya) * (xb - xa) / (yb - ya)             # where each edge meets each row
    down = (ya <= yc) & (yb > yc)                               # the edge crosses the row towards larger y
    rows, edges = np.nonzero(down | ((yb <= yc) & (ya > yc)))   # the edges that cross the row (never horizontal)
    first = np.clip(np.ceil(xc[rows, edges] - 0.5), c0, c1).astype(np.int64) - c0   # first centre at or right of it
    turns = np.zeros((r1 - r0, c1 - c0 + 1), np.int32)
    np.add.at(turns, (rows, first), np.where(down[rows, edges], 1, -1))
    return r0, c0, np.cumsum(turns[:, :-1], axis=1) != 0        # the winding number about each centre


def _label(polygons: list[np.ndarray], size: tuple[int, int], canvas: tuple[int, int], value: int | None,
           where: str) -> np.ndarray:
    """One entry's polygons on the canvas, in the place its image has there: each filled with `value`, or with
    its 1-based position in the entry when `value` is None. Largest first, so the smaller of two overlapping
    polygons is on top (file order breaks ties). 0 is background and the canvas around the image."""
    plane = np.zeros(canvas, np.uint16)
    image = plane[_centred(size, canvas, where)]                # a view: the image's own grid
    masks = [_inside(p[:, 0], p[:, 1], *size) for p in polygons]
    for i in sorted(range(len(masks)), key=lambda i: -int(masks[i][2].sum())):
        r0, c0, mask = masks[i]
        image[r0:r0 + mask.shape[0], c0:c0 + mask.shape[1]][mask] = i + 1 if value is None else value
    return plane


class _Stack:
    """One plane per image, axes z + the plane's own (cyx or yx); a plane is made when it is read and the last one
    is kept, so the c planes and the crops of one image share it."""
    access = "plane"            # one file per z plane: any y/x region costs that whole image or its polygons
    voxel_size_nm = None        # the JSON holds pixel coordinates only; a JPEG's JFIF density is a print size

    def __init__(self, n: int, plane_axes: str, plane_shape: tuple[int, ...], dtype: type,
                 plane: Callable[[int], np.ndarray]):
        self._n, self._plane_axes, self._plane_shape, self._make = n, plane_axes, plane_shape, plane
        self._last: tuple[int, np.ndarray] | None = None
        self.axes = "z" + plane_axes
        self.shape = (n, *plane_shape)
        self.dtype = np.dtype(dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        cut = tuple(region.get(ax, slice(None)) for ax in self._plane_axes)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self._n)[z])[cut]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[cut] for k in range(self._n)[z]]
        if planes:
            return np.stack(planes)
        return np.empty((0, *np.empty(self._plane_shape, self.dtype)[cut].shape), self.dtype)   # an empty z range

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._make(k))
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _stem(member: str) -> str:
    """A member's name without its folders and its extension: 'a/H1_E1.2.0H.jpg' -> 'H1_E1.2.0H'."""
    name = member[member.rfind("/") + 1:]
    return name[:name.rfind(".")] if "." in name else name


def open_array(src: Source, io: IO) -> Array:
    read, glob, canvas = src.params.get("read"), src.params.get("glob"), src.params.get("canvas")
    classes = src.params.get("classes")
    if read not in READS:
        raise ValueError(f"params.read must be one of {READS}, got {read!r}")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.jpg', got {glob!r}")
    if not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct species names, got {classes!r}")
    if classes is not None and read != "semantic":
        raise ValueError(f"params.classes gives the class ids of read 'semantic'; drop it for read {read!r}")
    size = (canvas[0], canvas[1])

    jsons = [u for u in src.urls if u.lower().endswith(".json")]
    zips = [u for u in src.urls if u not in jsons]
    if len(zips) != 1 or len(jsons) != (0 if read == "image" else 1):
        raise ValueError(f"the urls name {len(zips)} zip(s) and {len(jsons)} .json file(s); read 'image' takes the "
                         "url of the zip that holds the images, and a label takes that url and the url of the "
                         "JSON that holds the polygons")
    zf = _open_zip(zips[0], io)
    members = [n for n in zf.namelist() if not n.endswith("/")]
    names = sorted(n for n in members if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {zips[0]} matches params.glob {glob!r}; its members: {_listed(members)}")
    where = [f"{zips[0]}::{n}" for n in names]

    if read == "image":
        samples = _frame(zf, names[0], where[0])[2]
        return _Stack(len(names), "yx" if samples == 1 else "cyx", size if samples == 1 else (samples, *size),
                      np.uint8, lambda k: _image(zf, names[k], where[k], samples, size))

    try:
        entries = _entries(json.loads(io.fetch(jsons[0]).read_bytes()), jsons[0])
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{jsons[0]} is not JSON: {e}") from None
    stems = [_stem(n) for n in names]
    if len(set(stems)) != len(stems):
        raise ValueError(f"two of the members params.glob {glob!r} matches have the same name without folder and "
                         "extension; an entry names its image that way, so they cannot be told apart")
    missing = [n for n, s in zip(names, stems) if s not in entries]
    if missing:
        raise ValueError(f"{jsons[0]}: {len(missing)} of the {len(names)} images have no entry: "
                         f"{_listed(missing)}; the file's entries are for the images {_listed(sorted(entries))}")
    bound = [entries[s] for s in stems]
    sizes = [(e["height"], e["width"]) for e in bound]
    need = [max(s[0] for s in sizes), max(s[1] for s in sizes)]
    if need[0] > size[0] or need[1] > size[1]:
        raise ValueError(f"params.canvas {canvas} is smaller than the images of {jsons[0]}'s entries, whose largest "
                         f"height and largest width are {need}; nothing is cropped, so give at least that")
    values: list[int | None] = [None] * len(bound)
    if read == "semantic":
        species = [e.get("species") for e in bound]
        if classes is None or not all(s in classes for s in species):
            raise ValueError(f"params.classes {classes!r} must list the 'species' of every entry read, in class id "
                             f"order; they are {sorted({s for s in species if isinstance(s, str)})}")
        values = [classes.index(s) + 1 for s in species]
    polygons = [_polygons(e, f"{jsons[0]} image {e['image']!r}") for e in bound]

    def plane(k: int) -> np.ndarray:
        y, x, _ = _frame(zf, names[k], where[k])
        if (y, x) != sizes[k]:
            raise ValueError(f"{where[k]} is {y}x{x} (height x width), but its entry in {jsons[0]} says "
                             f"{sizes[k][0]}x{sizes[k][1]}: the polygons are not in this image's pixels")
        return _label(polygons[k], sizes[k], size, values[k], where[k])

    return _Stack(len(names), "yx", size, np.uint16, plane)
