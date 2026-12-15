"""A YOLO image set in a zip whose label files mix polygon rows and box rows: the JPEG images chosen by glob,
one per z plane, or (with `params.labels`) the rows of each image's label .txt rasterised on that image's grid.

Each url names one zip; `params.glob` picks the images inside it. The label file of `<dir>/images/<stem>.jpg`
is `<dir>/labels/<stem>.txt` (the YOLO layout). Each of its rows is `<class id>` and then either

- three or more `x y` pairs, the vertices of a polygon (YOLO segmentation), or
- four numbers `x_center y_center width height`, a box (YOLO detection),

all as fractions of the image width and height. A Roboflow export writes both kinds into one file when an object
was annotated as a rectangle among objects drawn as outlines. A polygon is filled, a box is filled as its
rectangle, with instance ids (the row's line number) or class ids (+ 1); `leave_out` drops classes.

`open_array` reads each zip's directory and the first image's header (every image's header with `shape`); for a
label array it also reads and checks every label file, which are text and lie together in the zip, so that a row
it cannot read, or a class id the binding does not know, is found at open and not on the one plane that holds
it. `read` decodes or rasterises the planes it needs.
"""
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HEAD = 1 << 16      # bytes of a JPEG inflated for its frame header before the whole member is read
EDGE = 1e-6         # how far a box edge may lie outside the image, as a fraction: the rounding of six decimals
SHOWN = 5           # rows, files or folders an error names before it only counts them

File = tuple[ZipFile, str, str]                 # an open zip, its url, the image member's name
Row = tuple[int, int, np.ndarray, np.ndarray]   # line number, class id, the outline's x and y as fractions


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _frame(data: bytes) -> tuple[int, int, int] | None:
    """(Y, X, components) from the frame header in a JPEG's leading bytes; None when `data` holds none."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 10 > len(data):
                break
            ny, nx = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            return ny, nx, data[pos + 9]
        elif marker == 0xDA:                                        # start of scan: no frame header before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _header(f: File) -> tuple[int, int, int]:
    """(Y, X, components) of image `f` from its header; no pixel is decoded."""
    with f[0].open(f[2]) as fh:
        data = fh.read(HEAD)
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{_name(f)} is not a JPEG (starts {data[:4]!r}); params.glob must match JPEG images "
                             "only (anchor it at the folder: a bare '*.jpg' also matches macOS sidecars such as "
                             "'__MACOSX/a/._b.jpg')")
        frame = _frame(data) or _frame(data + fh.read())
    if frame is None or frame[2] not in (1, 3) or 0 in frame[:2]:
        raise ValueError(f"{_name(f)}: no frame header of a grey or three-component JPEG found ({frame})")
    return frame


def _label_name(image: str) -> str:
    """`<dir>/labels/<stem>.txt` for `<dir>/images/<stem>.<ext>`: the last `images` folder becomes `labels`."""
    parts = image.split("/")
    if "images" not in parts[:-1]:
        raise ValueError(f"{image!r} is not under an images/ folder, so it has no labels/<stem>.txt beside it; "
                         "params.labels needs the YOLO layout <dir>/images/<stem>.jpg, <dir>/labels/<stem>.txt")
    parts[len(parts) - 2 - parts[-2::-1].index("images")] = "labels"
    parts[-1] = parts[-1].rsplit(".", 1)[0] + ".txt"
    return "/".join(parts)


def _folders(z: ZipFile, url: str) -> str:
    """The folders of zip `z` that hold .jpg/.jpeg members, each with their number and a first name; macOS
    sidecars (`._<name>`, not images) are not counted."""
    found: dict[str, list[str]] = {}
    for n in z.namelist():
        if n.lower().endswith((".jpg", ".jpeg")) and not n.rsplit("/", 1)[-1].startswith("._"):
            found.setdefault(n.rsplit("/", 1)[0] + "/" if "/" in n else "", []).append(n.rsplit("/", 1)[-1])
    if not found:
        return f"{url} holds no .jpg or .jpeg member"
    shown = [f"{d or '(top level)'} ({len(found[d])}, e.g. {min(found[d])})" for d in sorted(found)[:4 * SHOWN]]
    more = f" and {len(found) - len(shown)} more folders" if len(found) > len(shown) else ""
    return f"folders of {url} with .jpg/.jpeg members: " + "; ".join(shown) + more


def _data_yaml(f: File) -> str:
    """What the data.yaml above image `f` says about its classes (its `nc` and `names` entries), for an error."""
    names = set(f[0].namelist())
    parts = f[2].split("/")[:-1]
    while parts:
        parts.pop()
        for base in ("data.yaml", "data.yml"):
            member = "/".join(parts + [base])
            if member in names:
                lines, keep = [], False
                for line in f[0].read(member).decode("utf-8", "replace").splitlines():
                    keep = line.startswith(("nc", "names")) or (keep and line[:1] in (" ", "-"))
                    if keep:
                        lines.append(line.strip())
                return f"; {member} in the zip says: " + " ".join(lines)[:300] if lines else ""
    return ""


def _rows(text: str) -> tuple[list[Row], list[str], dict[int, list[int]]]:
    """A label file as its rows, the rows that cannot be read (as messages) and, per class id, how many polygon
    rows and box rows carry it."""
    rows: list[Row] = []
    bad: list[str] = []
    use: dict[int, list[int]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if not (fields[0].isascii() and fields[0].isdecimal()):
            bad.append(f"line {number}: class id {fields[0]!r} is not a whole number")
            continue
        try:
            v = np.array([float(t) for t in fields[1:]])
        except ValueError:
            bad.append(f"line {number}: {line[:60]!r} holds a field that is not a number")
            continue
        if len(v) != 4 and (len(v) < 6 or len(v) % 2):
            bad.append(f"line {number}: {len(v)} numbers after the class id; a row is a box (4: x_center y_center "
                       "width height) or a polygon (6 or more: x y pairs)")
            continue
        if not (np.isfinite(v).all() and v.min() >= 0 and v.max() <= 1):
            bad.append(f"line {number}: numbers outside [0, 1] ({v.min()}..{v.max()}); they must be fractions of "
                       "the image width and height")
            continue
        if len(v) == 4:
            lo, hi = v[:2] - v[2:] / 2, v[:2] + v[2:] / 2          # (x, y) of the top left and bottom right
            if lo.min() < -EDGE or hi.max() > 1 + EDGE:
                bad.append(f"line {number}: the box x {lo[0]}..{hi[0]}, y {lo[1]}..{hi[1]} leaves the image")
                continue
            lo, hi = np.clip(lo, 0, 1), np.clip(hi, 0, 1)
            xs, ys = np.array([lo[0], hi[0], hi[0], lo[0]]), np.array([lo[1], lo[1], hi[1], hi[1]])
        else:
            xs, ys = v[0::2], v[1::2]
        rows.append((number, int(fields[0]), xs, ys))
        use.setdefault(int(fields[0]), [0, 0])[len(v) == 4] += 1
    return rows, bad, use


def _fill(xs: np.ndarray, ys: np.ndarray, shape: tuple[int, int]) -> tuple[int, int, np.ndarray]:
    """(y0, x0, mask) of the pixels whose centre the closed outline encloses (even-odd rule); xs, ys in pixels,
    pixel (r, c) spanning [c, c + 1) x [r, r + 1)."""
    x0, y0 = int(np.floor(xs.min())), int(np.floor(ys.min()))
    x1, y1 = min(int(np.ceil(xs.max())), shape[1]), min(int(np.ceil(ys.max())), shape[0])
    mask = np.zeros((max(y1 - y0, 0), max(x1 - x0, 0)), bool)
    px = np.arange(x0, x1) + 0.5
    for xa, ya, xb, yb in zip(xs, ys, np.roll(xs, -1), np.roll(ys, -1)):
        if ya == yb:
            continue
        # the rows whose centre line this edge crosses: min(ya, yb) <= r + 0.5 < max(ya, yb)
        r0, r1 = int(np.ceil(min(ya, yb) - 0.5)), min(int(np.ceil(max(ya, yb) - 0.5)), y1)
        if r1 > r0:
            cross = xa + (xb - xa) * (np.arange(r0, r1) + 0.5 - ya) / (yb - ya)
            mask[r0 - y0:r1 - y0] ^= px[None, :] < cross[:, None]
    return y0, x0, mask


class _Set:
    def __init__(self, files: list[File], frame: tuple[int, int, int], grey: bool, checked: bool,
                 mode: str | None, rows: list[list[Row]]):
        self._files, self._grey, self._mode, self._rows = files, grey, mode, rows
        self._yx = frame[:2]
        self._nc = 1 if grey or mode else frame[2]
        self._checked = checked         # every image's header was read at open (params.shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: (Y, X[, 3]) image or (Y, X) ids
        n = len(files)
        self.axes = ("z" if n > 1 else "") + ("c" if self._nc > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + ((self._nc,) if self._nc > 1 else ()) + self._yx
        self.dtype = np.dtype("uint16" if mode else "uint8")
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size; YOLO label files carry none
        self.access = "plane"           # one file per plane: any y/x region costs that whole image or label file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if "z" not in self.axes:
            return self._cut(self._plane(0), region)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cut(self._plane(range(len(self._files))[z]), region)   # IndexError like numpy
        planes = [self._cut(self._plane(k), region) for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = self._cut(np.empty(self._yx + ((3,) if "c" in self.axes else ()), self.dtype), region)
        return np.empty((0, *blank.shape), blank.dtype)       # an empty z range, as numpy

    def _cut(self, plane: np.ndarray, region: dict[str, int | slice]) -> np.ndarray:
        """The c, y, x part of `region` out of one plane (Y, X) or (Y, X, 3), as ([c,] y, x)."""
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if plane.ndim == 2:
            return plane[y, x]
        c = region.get("c", slice(None))
        if isinstance(c, slice):
            return np.moveaxis(plane[:, :, c], 2, 0)[:, y, x]
        return plane[:, :, c][y, x]

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._ids(k) if self._mode else self._image(k))
        return last[1]

    def _image(self, k: int) -> np.ndarray:
        """The decoded image of file k, (Y, X) or (Y, X, 3)."""
        z, _, member = self._files[k]
        name = _name(self._files[k])
        data = z.read(member)                               # zipfile inflates the member and checks its CRC
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.dtype != np.uint8 or a.shape[:2] != self._yx or a.shape[2:] not in ((), (3,)):
            raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, not the array's uint8 {self._yx}; all "
                             "images of one array must agree (params.shape picks the images of one shape)")
        if a.ndim == 3 and self._grey:
            if not ((a[:, :, 0] == a[:, :, 1]).all() and (a[:, :, 0] == a[:, :, 2]).all()):
                raise ValueError(f"{name}: its R, G and B samples differ, so it is not a grey image saved as "
                                 "colour; params.samples 'grey' reads only such images (leave it out for RGB)")
            a = a[:, :, 0]
        if (a.ndim == 3) != (self._nc == 3):
            raise ValueError(f"{name} has {3 if a.ndim == 3 else 1} sample(s) per pixel, the array's first image "
                             f"{self._nc}; params.samples 'grey' reads a set that mixes grey JPEGs and grey "
                             "images saved as colour")
        return a

    def _ids(self, k: int) -> np.ndarray:
        """The rows of image k's label file on its grid, uint16 (Y, X); 0 where there is none."""
        f = self._files[k]
        if not self._checked and _header(f)[:2] != self._yx:    # the fractions are of THIS image's width and height
            raise ValueError(f"{_name(f)} is {_header(f)[:2]}, not the array's {self._yx}; all images of one "
                             "array must agree (params.shape picks the images of one shape)")
        out = np.zeros(self._yx, np.uint16)
        masks: list[tuple[int, int, int, int, np.ndarray]] = []     # (-pixels, value, y0, x0, mask)
        for number, class_id, xs, ys in self._rows[k]:
            y0, x0, mask = _fill(xs * self._yx[1], ys * self._yx[0], self._yx)
            masks.append((-int(mask.sum()), number if self._mode == "instance" else class_id + 1, y0, x0, mask))
        for _, value, y0, x0, mask in sorted(masks, key=lambda m: m[0]):    # largest first: the smaller is on top
            out[y0:y0 + mask.shape[0], x0:x0 + mask.shape[1]][mask] = value
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _label_rows(files: list[File], classes: int | None, leave_out: list[int]) -> list[list[Row]]:
    """The rows to paint for each image, from its label file; every label file is read and checked here."""
    rows: list[list[Row]] = []
    bad: list[str] = []
    use: dict[int, list[int]] = {}
    missing = 0
    for f in files:
        label = _label_name(f[2])
        try:
            text = f[0].read(label).decode("utf-8")
        except KeyError:                    # YOLO: an image without a label file has no objects
            missing += 1
            rows.append([])
            continue
        except UnicodeDecodeError:
            bad.append(f"{f[1]}::{label} is not UTF-8 text")
            rows.append([])
            continue
        if text.count("\n") + 1 > 65535:
            raise ValueError(f"{f[1]}::{label}: more than 65535 lines do not fit uint16 ids")
        of_file, bad_rows, used = _rows(text)
        bad += [f"{f[1]}::{label} {b}" for b in bad_rows]
        for class_id, counts in used.items():
            both = use.setdefault(class_id, [0, 0])
            both[0], both[1] = both[0] + counts[0], both[1] + counts[1]
        rows.append([r for r in of_file if r[1] not in leave_out])
    if missing == len(files):
        raise ValueError(f"none of the {len(files)} images has a label file, e.g. no {_label_name(files[0][2])} "
                         f"in {files[0][1]}; params.labels reads <dir>/labels/<stem>.txt of <dir>/images/<stem>.jpg")
    if bad:
        more = f" (and {len(bad) - SHOWN} more)" if len(bad) > SHOWN else ""
        raise ValueError(f"{len(bad)} row(s) of the label files cannot be read{more}: " + "; ".join(bad[:SHOWN]))
    offers = "the label files use class id " + ", ".join(
        f"{c} ({use[c][0]} polygon rows, {use[c][1]} box rows)" for c in sorted(use)) + _data_yaml(files[0])
    if classes is None:
        raise ValueError("params.classes, the number of classes (nc in the set's data.yaml), is needed with "
                         f"params.labels; {offers}")
    if use and max(use) >= classes:
        raise ValueError(f"params.classes {classes} names the class ids 0..{classes - 1}, but {offers}")
    if any(c >= classes for c in leave_out):
        raise ValueError(f"params.leave_out {leave_out} names a class id outside 0..{classes - 1} "
                         f"(params.classes {classes}); {offers}")
    return rows


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, shape, samples = p.get("glob"), p.get("shape"), p.get("samples")
    mode, classes, leave_out = p.get("labels"), p.get("classes"), p.get("leave_out")
    if glob is not None and not (isinstance(glob, str) and glob):
        raise ValueError(f"params.glob must be an image member pattern such as 'train/images/*.jpg', got {glob!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2
                                  and all(type(n) is int and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [Y, X] in pixels, got {shape!r}")
    if samples not in (None, "grey"):
        raise ValueError(f"params.samples is 'grey' or left out, got {samples!r}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.labels must be one of {MODES} (or left out for the images), got {mode!r}")
    if classes is not None and (type(classes) is not int or classes < 1):
        raise ValueError(f"params.classes must be the number of classes, 1 or more, got {classes!r}")
    if leave_out is not None and not (isinstance(leave_out, list) and leave_out and len(set(leave_out)) == len(leave_out)
                                      and all(type(c) is int and c >= 0 for c in leave_out)):
        raise ValueError(f"params.leave_out must be a list of distinct class ids such as [4], got {leave_out!r}")
    if mode is None and (classes is not None or leave_out is not None):
        raise ValueError("params.classes and params.leave_out go with params.labels only; got "
                         f"classes {classes!r}, leave_out {leave_out!r} for an array of images")
    if mode is not None and samples is not None:
        raise ValueError("params.samples is for an array of images, not with params.labels")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob, the pattern of the image members, is needed, e.g. "
                             f"'set/train/images/*.jpg'; {_folders(z, url)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(z, url)}")
        files += [(z, url, n) for n in names]
    if shape is None:
        frame, checked = _header(files[0]), False
    else:
        frames = [_header(f) for f in files]
        keep = [k for k, fr in enumerate(frames) if list(fr[:2]) == shape]
        if not keep:
            sizes = sorted({fr[:2] for fr in frames})
            raise ValueError(f"none of the {len(files)} images matching {glob!r} is {shape[0]}x{shape[1]} (Y x X); "
                             f"their shapes: {', '.join(f'[{y}, {x}]' for y, x in sizes[:4 * SHOWN])}"
                             + (f" and {len(sizes) - 4 * SHOWN} more" if len(sizes) > 4 * SHOWN else ""))
        if mode is None and samples is None and len({frames[k][2] for k in keep}) > 1:
            raise ValueError(f"the {shape[0]}x{shape[1]} images matching {glob!r} mix one-component and "
                             "three-component JPEGs; params.samples 'grey' reads them as one grey array when the "
                             "three-component ones are grey images saved as colour")
        files, frame, checked = [files[k] for k in keep], frames[keep[0]], True
    rows = _label_rows(files, classes, leave_out or []) if mode else []
    return _Set(files, frame, samples == "grey", checked, mode, rows)
