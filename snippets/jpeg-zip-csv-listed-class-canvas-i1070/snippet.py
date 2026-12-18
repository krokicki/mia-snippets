"""The grey JPEGs that a CSV table inside a zip lists, one image per z plane on a canvas the binding gives; and,
with `params.classes`, the class name the table gives each image as a label on the same planes.

The one url is the zip. `params.table` is a member of it, a CSV with a header line that names the columns
`image_fn` (the member name of an image, e.g. `fe/65341786_t_m119_009_7227.jpg`) and `label` (its class name,
which may be empty). The planes of the array are the table's rows in the table's order: plane k is the image of
data row k (line k + 2 of the file). No glob is used: a deposit that keeps its images in hashed folders (`00/` to
`ff/`) keeps its splits in such tables, one table per split, and each table is an array of its own.

Each image is a JPEG of 8 bits a sample with one component, or with three that hold a grey picture (grey stored
as RGB): the plane is its luminance (Y) component, which is the grey value. The images differ in size and an
array has one shape, so every plane is `params.canvas` (height, width): the image unchanged at the top left of
its plane, 0 beyond it. Nothing is cropped or resampled. The sizes are not known before the images are read
(1.6 million of them in the deposit this was written for), so an image larger than the canvas is met when its
plane is read, and `params.larger` says what happens then: `error` raises, `empty` leaves its plane 0 in the
image array and in the label.

- without `classes`: the images, `zyx` uint8;
- with `classes` (class name -> id): a label, `zyx` uint16 on the same planes and canvas. Plane k holds the id
  of row k's class name over the height x width of image k, as its frame header states them, and 0 beyond. A
  row whose label cell is empty has no class: its plane is 0.

`open_array` reads the zip's directory, the table and the frame header of the first image. `read` fetches the
image of each plane it is asked for, one member in one request: the image array decodes it, the label reads its
frame header only. Without `canvas`, the headers of a few hundred images spread through the table are read and
the error states their sizes.
"""
import csv
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import StringIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

IMAGE, LABEL = "image_fn", "label"      # the table's columns, by the names of its header line
LARGER = ("error", "empty")
LABEL_DTYPE = np.dtype(np.uint16)
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
MEASURED = 256      # images whose headers are read for the error of a missing canvas
PARALLEL = 8        # of them at once
FITS = ((128, 128), (256, 256), (512, 512), (1024, 1024))   # canvases the measure counts the fitting images of
NAMED = 6           # names an error gives of a long list
TAKES = ("this snippet takes one url, the zip that holds the images and the table (no '::'): the table is "
         "params.table, and its image_fn column names the images")


def _frame(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) of a JPEG this snippet reads, from its frame header (SOFn), found by walking the segments
    before it; nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG: " + (f"{len(data)} bytes that start {data[:8]!r}" if data
                                                      else "it is empty (0 bytes)"))
    pos = 2
    while True:
        if len(data) < pos + 10:
            raise ValueError(f"{name}: the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {data[pos:pos + 2]!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            bits, n = data[pos + 4], data[pos + 9]
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8 or n not in (1, 3):
                raise ValueError(f"{name} is a JPEG of {n} component(s), {bits} bits a sample, {h}x{w} (height x "
                                 "width); this snippet reads grey pictures of 8 bits a sample, stored as one "
                                 "component or as three")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


class _Listed:
    """One listed image per z plane, each at the top left of a canvas of zeros: its grey values, or with class
    ids the id of its row over the image's height x width. The image of a plane is fetched when the plane is
    read; the last plane is kept, so the patches of one image cost one request and one decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # neither the table nor a JPEG gives one (JFIF density is a print size)
    axes = "zyx"

    def __init__(self, io: IO, url: str, names: list[str], canvas: tuple[int, int], larger: str,
                 ids: np.ndarray | None):
        self._io, self._url, self._names, self._canvas, self._larger, self._ids = io, url, names, canvas, larger, ids
        self.dtype = np.dtype(np.uint8) if ids is None else LABEL_DTYPE
        self.shape = (len(names), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._names))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def name(self, k: int) -> str:
        return f"{self._url}::{self._names[k]}"

    def image(self, k: int) -> tuple[bytes, int, int, bool]:
        """Image k: its bytes, the height and width its frame header states, and whether it fits the canvas. One
        request, the member's local header and data together; a later read finds the member in the cache."""
        data = self._io.fetch(self.name(k)).read_bytes()
        h, w = _frame(data, self.name(k))
        fits = h <= self._canvas[0] and w <= self._canvas[1]
        if not fits and self._larger == "error":
            raise ValueError(f"{self.name(k)}, plane {k}, is {h}x{w} (height x width), larger than params.canvas "
                             f"{self._canvas[0]}x{self._canvas[1]}; nothing is cropped. Give a canvas that holds "
                             "it, or larger: empty, which leaves the plane of every image larger than the canvas "
                             "0 in the image array and in its label (the same canvas and larger on both)")
        return data, h, w, fits

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            data, h, w, fits = self.image(k)
            plane = np.zeros(self._canvas, self.dtype)
            if not fits:
                pass                                        # larger: empty
            elif self._ids is not None:
                plane[:h, :w] = self._ids[k]                # the frame header is all a label needs of the file
            else:
                # the Y component as stored: of one component the picture itself, of three that hold a grey
                # picture the value R, G and B share
                grey = np.asarray(imagecodecs.jpeg_decode(data, outcolorspace="GRAYSCALE"))
                if grey.ndim == 3 and grey.shape[2] == 1:
                    grey = grey[:, :, 0]
                if grey.shape != (h, w) or grey.dtype != self.dtype:
                    raise ValueError(f"{self.name(k)}: {h}x{w} by its frame header, decoded as {grey.dtype} "
                                     f"{grey.shape}, not uint8 ({h}, {w})")
                plane[:h, :w] = grey
            self._last = (k, plane)
        return self._last[1]


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (f", ... ({len(names)})" if len(names) > NAMED else "")


def _tables(members: list[str]) -> str:
    found = sorted(n for n in members if n.lower().endswith((".csv", ".tsv", ".txt")))
    return (f"the zip's .csv, .tsv and .txt members are {found[:20]}"
            + (f" and {len(found) - 20} more" if len(found) > 20 else "")) if found else "the zip has no .csv member"


def _rows(text: str, table: str, labelled: bool) -> tuple[list[str], list[str]]:
    """(image_fn, label) of every data row, in the table's order; the labels are empty when the table has no
    `label` column and none is asked for."""
    reader = csv.reader(StringIO(text, newline=""))
    header = [c.strip() for c in next(reader, [])]
    if IMAGE not in header or header.count(IMAGE) > 1 or header.count(LABEL) > 1 or (labelled and LABEL not in header):
        raise ValueError(f"{table}: the first line must name the columns, among them one {IMAGE!r} (the member "
                         f"name of an image)" + (f" and one {LABEL!r} (its class name)" if labelled else "")
                         + f"; it is {header[:12]}")
    at, lab = header.index(IMAGE), header.index(LABEL) if LABEL in header else None
    names: list[str] = []
    labels: list[str] = []
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue                        # a blank line
        if len(cells) != len(header):
            raise ValueError(f"{table} line {reader.line_num}: {len(cells)} cells, {cells[:8]}; the header names "
                             f"{len(header)} columns, {header[:12]}")
        names.append(cells[at].strip())
        labels.append(cells[lab].strip() if lab is not None else "")
    if not names:
        raise ValueError(f"{table} has a header line and no row, so it lists no image")
    return names, labels


def _listed(names: list[str], members: list[str], table: str, url: str) -> list[str]:
    """The table's image names, each checked to be a member of the zip and named once."""
    known = {m: m for m in members}
    missing = [n for n in names if n not in known]
    if missing:
        jpegs = [m for m in members if m.lower().endswith((".jpg", ".jpeg"))]
        raise ValueError(f"{table}: {len(missing)} of its {len(names)} rows name an image that is no member of "
                         f"{url}, e.g. {_some(missing)}; the {IMAGE} column must hold member names as the zip "
                         f"has them. The zip has {len(members)} members, {len(jpegs)} of them .jpg or .jpeg, "
                         f"named like {_some(jpegs)}")
    if len(set(names)) != len(names):
        twice = [n for n, c in Counter(names).items() if c > 1]
        raise ValueError(f"{table}: {len(twice)} images are named by more than one row, e.g. {_some(twice)}; a "
                         "plane is one row, so an image named twice would be two planes")
    return [known[n] for n in names]        # the directory's own strings: the table's copies are not kept


def _class_ids(labels: list[str], classes: dict, table: str) -> np.ndarray:
    """The class id of every row: `classes` of its label, 0 for an empty label cell."""
    found = Counter(lb for lb in labels if lb)
    offer = (f"{table} holds {len(found)} class names in its {len(labels)} rows (rows of each): "
             + ", ".join(f"{name!r} ({n})" for name, n in sorted(found.items()))
             + (f"; {labels.count('')} rows have an empty label cell and get 0" if "" in labels else ""))
    if not found:
        raise ValueError(f"{table} has no class name: the label cell of all its {len(labels)} rows is empty, so "
                         "there is nothing to label. Bind its images without params.classes and without a label")
    unnamed = sorted(set(found) - set(classes))
    if unnamed:
        raise ValueError(f"params.classes gives no id to {len(unnamed)} of the table's class names "
                         f"({_some(unnamed)}). Every name the table holds needs an id (0 to leave its images "
                         f"unlabelled). {offer}")
    ids = {"": 0, **classes}
    return np.array([ids[lb] for lb in labels], LABEL_DTYPE)


def _measure(array: _Listed, names: list[str]) -> str:
    """What the images offer a canvas, as far as it can be said without reading them all: the sizes of MEASURED
    of them, evenly spaced through the table's rows, from their frame headers (each image is fetched for it)."""
    n = len(names)
    picks = sorted({round(i * (n - 1) / max(MEASURED - 1, 1)) for i in range(min(MEASURED, n))})
    with ThreadPoolExecutor(PARALLEL) as pool:
        sizes = [(h, w) for _, h, w, _ in pool.map(array.image, picks)]
    hs, ws = np.array([s[0] for s in sizes]), np.array([s[1] for s in sizes])
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))

    def spread(v: np.ndarray) -> str:
        return (f"{v.min()} to {v.max()} (median {int(np.median(v))}, 90% up to {int(np.percentile(v, 90))}, "
                f"99% up to {int(np.percentile(v, 99))})")

    fits = ", ".join(f"{int(((hs <= H) & (ws <= W)).sum())} fit [{H}, {W}]" for H, W in FITS)
    return (f"of the table's {n} images, {len(picks)} evenly spaced through its rows were measured (the frame "
            f"header of each; reading every image's would take a request per image): heights {spread(hs)}, "
            f"widths {spread(ws)}; {fits}; the tallest of them is {names[picks[kh]]} ({hs[kh]}x{ws[kh]}), the "
            f"widest {names[picks[kw]]} ({hs[kw]}x{ws[kw]}), so canvas: [{hs.max()}, {ws.max()}] holds "
            "the measured ones. Images that were not measured may be larger: params.larger says what becomes of "
            "an image larger than the canvas when its plane is read ('error' raises, 'empty' leaves its plane 0)")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    table, canvas, larger, classes = p.get("table"), p.get("canvas"), p.get("larger", "error"), p.get("classes")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the sizes of a sample of the images")
    if larger not in LARGER:
        raise ValueError(f"params.larger must be one of {LARGER}, got {larger!r}: what becomes of an image larger "
                         "than params.canvas when its plane is read ('error' raises and names it, 'empty' leaves "
                         "its plane 0 in the image array and in its label)")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and k and _whole(v) and 0 <= v <= np.iinfo(LABEL_DTYPE).max
            for k, v in classes.items())):
        raise ValueError("params.classes must map the table's class names to ids from 0 to 65535 (0: no label), "
                         f"such as {{detritus_fiber: 1, Metazoa_Annelida: 2}}, got {classes!r}")
    url = src.urls[0]
    members = [m for m in io.list(url) if not m.endswith("/")]
    if not isinstance(table, str) or table not in members:
        raise ValueError(f"params.table must be the member name of the CSV table that lists the array's images "
                         f"(columns {IMAGE}, {LABEL}), got {table!r}; {_tables(members)}")
    name = f"{url}::{table}"
    try:
        text = io.fetch(name).read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{name} is not UTF-8 text ({e}); params.table is the CSV table that lists the "
                         f"images; {_tables(members)}") from None
    listed, labels = _rows(text, name, classes is not None)
    names = _listed(listed, members, name, url)
    ids = None if classes is None else _class_ids(labels, classes, name)
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         + _measure(_Listed(io, url, names, (1, 1), "empty", None), names))
    array = _Listed(io, url, names, (canvas[0], canvas[1]), larger, ids)
    array.image(0)      # the first image is a JPEG this snippet reads (and fits, with larger: error)
    return array
