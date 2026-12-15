"""A label only: object outlines kept one per line in a headerless CSV beside each image of a zip, filled on the
image's grid.

Each url names one zip; `params.glob` picks the images inside it (JPEG or BMP), one per z plane, sorted by member
name (the planes of an image reader given the same zip and glob). The annotation of `<folder>/<stem>.<ext>` is
`<folder>/<stem>.csv`: comma-separated numbers without a header row, one line per object, the line holding that
object's outline as `x1,y1,x2,y2,...` in pixels of the image (x to the right, y down, 0,0 the top left corner of
the top left pixel). The lines of a file are padded with empty fields to the length of its longest line; the
padding is dropped. Each outline is filled, and a pixel holds the 1-based number of its object's line in its
file, 0 where there is no object.

`open_array` reads each zip's directory and the first image's header (no pixel is decoded). `read` reads the
CSV files of the planes it is asked for and fills the outlines that reach into the region it is asked for.
"""
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_IDS = 65535     # uint16 ids
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HEAD = 1 << 16      # bytes of an image inflated for its header before the whole member is read

File = tuple[ZipFile, str, str, str]        # an open zip, its url, the image member, its CSV member
Outline = tuple[int, np.ndarray, np.ndarray]  # 1-based line number, xs, ys (pixels)
Span = tuple[int, int, int | slice]         # first index, one past the last, the index within that run


def _frame(data: bytes) -> tuple[int, int] | None:
    """(Y, X) from the frame header in a JPEG's leading bytes; None when `data` holds none."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 9 > len(data):
                break
            return int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
        elif marker == 0xDA:                                        # start of scan: no frame header before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _grid(f: File) -> tuple[int, int]:
    """(Y, X) of image `f` from its JPEG frame header or its BMP header; no pixel is decoded."""
    name = f"{f[1]}::{f[2]}"
    with f[0].open(f[2]) as fh:
        data = fh.read(HEAD)
        if data[:2] == b"\xff\xd8":
            size = _frame(data) or _frame(data + fh.read())
        elif data[:2] == b"BM" and len(data) >= 26 and int.from_bytes(data[14:18], "little") >= 40:
            # BITMAPINFOHEADER or later: width, then height (negative when the top row is stored first)
            size = (abs(int.from_bytes(data[22:26], "little", signed=True)),
                    int.from_bytes(data[18:22], "little", signed=True))
        else:
            raise ValueError(f"{name} is not a JPEG or a BMP (starts {data[:4]!r}); params.glob must match the "
                             "images, whose size gives the grid the outlines are drawn on")
    if size is None or min(size) <= 0:
        raise ValueError(f"{name}: no image size found in its header ({size})")
    return size


def _csv_name(image: str) -> str:
    """`<folder>/<stem>.csv` for `<folder>/<stem>.<ext>`."""
    stem, dot, ext = image.rpartition(".")
    if not dot or "/" in ext or ext.lower() == "csv":
        raise ValueError(f"{image!r} is not an image '<stem>.<ext>' with a '<stem>.csv' beside it; params.glob "
                         "must match the images (e.g. 'train images/*.jpg'), not the CSV files")
    return stem + ".csv"


def _offers(members: list[str]) -> str:
    """The folders of a zip that hold a `<stem>.csv` beside a `<stem>.<ext>`, with the count of each extension:
    what params.glob can choose from."""
    names = set(members)
    stems = {n[:-4] for n in names if n.endswith(".csv")}
    found: dict[str, int] = {}
    for n in sorted(names):
        stem, dot, ext = n.rpartition(".")
        if dot and stem in stems and ext != "csv" and "/" not in ext:
            pattern = f"{stem.rpartition('/')[0]}/*.{ext}".lstrip("/")
            found[pattern] = found.get(pattern, 0) + 1
    if not found:
        return "the zip has no '<stem>.csv' beside a '<stem>.<ext>' of the same folder"
    return ("files with a '<stem>.csv' beside them, as glob: count: "
            + ", ".join(f"{p!r}: {c}" for p, c in found.items()))


def _outlines(text: str, where: str, yx: tuple[int, int]) -> list[Outline]:
    """The outlines of one CSV file, one per line that holds numbers, checked against the image's grid `yx`; the
    larger before the smaller, so that a smaller one is drawn over a larger one it lies in."""
    outlines: list[Outline] = []
    areas: list[float] = []
    for number, line in enumerate(text.splitlines(), 1):
        at = f"{where} line {number}"
        fields = [t.strip() for t in line.split(",")]
        while fields and not fields[-1]:        # the padding to the file's longest line
            fields.pop()
        if not fields:                          # a line of padding only, or a blank one: no object, the number stays
            continue
        if number > MAX_IDS:
            raise ValueError(f"{at}: line numbers past {MAX_IDS} do not fit uint16 ids")
        try:
            v = np.array([float(t) for t in fields])
        except ValueError:
            raise ValueError(f"{at}: {line[:80]!r} is not 'x1,y1,x2,y2,...': it has a field that is not a number "
                             "(an empty field between numbers, a header row, a name); this snippet reads "
                             "headerless lines of numbers followed by empty padding only") from None
        if len(v) % 2 or not np.isfinite(v).all():
            raise ValueError(f"{at}: {len(v)} numbers" + ("" if np.isfinite(v).all() else ", not all finite")
                             + "; an outline is x y pairs, 'x1,y1,x2,y2,...'")
        xs, ys = v[0::2], v[1::2]
        if xs.min() < 0 or ys.min() < 0 or xs.max() > yx[1] or ys.max() > yx[0]:
            raise ValueError(f"{at}: x {xs.min():g}..{xs.max():g}, y {ys.min():g}..{ys.max():g} leaves the image "
                             f"({yx[1]} wide, {yx[0]} high); the coordinates must be pixels of the image")
        points = len(set(zip(xs.tolist(), ys.tolist())))
        area = abs(float(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1)))) / 2
        if points < 3 or area == 0:
            raise ValueError(f"{at}: {points} distinct point{'s' * (points != 1)} enclosing an area of {area:g} "
                             "pixels is not an outline (a single point, a segment or a line folded onto itself), "
                             "and filling it would mark no pixel; this snippet draws outlines only and does not "
                             "pass an object over")
        outlines.append((number, xs, ys))
        areas.append(area)
    return [outlines[i] for i in sorted(range(len(outlines)), key=lambda i: -areas[i])]     # a tie: in line order


def _inside(xs: np.ndarray, ys: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Which pixels of rows y0..y1, columns x0..x1 have their centre inside the closed polygon: a nonzero winding
    number. Pixel (r, c) spans [c, c + 1) x [r, r + 1), its centre is (c + 0.5, r + 0.5)."""
    px = np.arange(x0, x1) + 0.5
    wind = np.zeros((y1 - y0, x1 - x0), np.int16)
    for xa, ya, xb, yb in zip(xs.tolist(), ys.tolist(), np.roll(xs, -1).tolist(), np.roll(ys, -1).tolist()):
        if ya == yb:
            continue
        # the rows whose centre line the edge crosses: min(ya, yb) <= r + 0.5 < max(ya, yb)
        r0 = max(int(np.ceil(min(ya, yb) - 0.5)), y0)
        r1 = min(int(np.ceil(max(ya, yb) - 0.5)), y1)
        if r0 >= r1:
            continue
        py = np.arange(r0, r1)[:, None] + 0.5
        left = (px[None, :] < xa + (xb - xa) * (py - ya) / (yb - ya)).astype(np.int16)  # centre left of the crossing
        wind[r0 - y0:r1 - y0] += left if yb > ya else -left
    return wind != 0


def _span(index: int | slice, n: int) -> Span:
    """An index into an axis of length n as the run [lo, hi) it reaches and the index within that run."""
    if not isinstance(index, slice):
        i = range(n)[index]                 # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[index]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


class _Labels:
    def __init__(self, files: list[File], yx: tuple[int, int]):
        self._files, self._yx = files, yx
        self._planes: dict[int, list[Outline]] = {}     # the outlines of the planes read so far
        n = len(files)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + yx
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # neither the CSV files nor the images' headers state a pixel size
        self.access = "plane"           # one CSV file per plane, read whole for any region of it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, ly = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, lx = _span(region.get("x", slice(None)), self._yx[1])
        n = len(self._files)
        if "z" not in self.axes:
            return self._draw(0, y0, y1, x0, x1)[ly, lx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._draw(range(n)[z], y0, y1, x0, x1)[ly, lx]      # IndexError when out of range, like numpy
        planes = [self._draw(k, y0, y1, x0, x1)[ly, lx] for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros((y1 - y0, x1 - x0), self.dtype)[ly, lx]         # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _outlines(self, k: int) -> list[Outline]:
        """The outlines of plane k in drawing order, read once: its image's header and its CSV file."""
        if k not in self._planes:
            f = self._files[k]
            yx = _grid(f) if k else self._yx    # the outlines are pixels of their own image
            if yx != self._yx:
                raise ValueError(f"{f[1]}::{f[2]} is {yx} (y, x), the first image {self._files[0][1]}::"
                                 f"{self._files[0][2]} is {self._yx}; all images of one array must have one size")
            text = f[0].read(f[3]).decode("utf-8-sig", "replace")   # zipfile inflates the member, checks its CRC
            self._planes[k] = _outlines(text, f"{f[1]}::{f[3]}", self._yx)
        return self._planes[k]

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the outlines that reach into them are filled."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        for number, xs, ys in self._outlines(k):
            a0, a1 = max(int(np.floor(ys.min())), y0), min(int(np.ceil(ys.max())), y1)
            b0, b1 = max(int(np.floor(xs.min())), x0), min(int(np.ceil(xs.max())), x1)
            if a0 < a1 and b0 < b1:
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_inside(xs, ys, a0, a1, b0, b1)] = number
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def open_array(src: Source, io: IO) -> Array:
    glob = src.params.get("glob")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls or len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) must name at least one zip, each once")
    files: list[File] = []
    orphans: list[str] = []
    for url in urls:
        z = _open_zip(url, io)
        members = z.namelist()
        have = set(members)
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob must be a member name pattern that matches the images, got {glob!r}; "
                             f"{url} has {_offers(members)}")
        names = sorted(n for n in members if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches {glob!r}; it has {_offers(members)}")
        files += [(z, url, n, _csv_name(n)) for n in names]     # raises for a match that is not '<stem>.<ext>'
        orphans += [f"{url}::{n}" for n in names if _csv_name(n) not in have]
    if orphans:     # an image without a CSV was not annotated: an empty plane would say it holds no object
        raise ValueError(f"{len(orphans)} of the {len(files)} files matching {glob!r} have no '<stem>.csv' beside "
                         f"them, e.g. {orphans[:3]}; narrow params.glob to the annotated images")
    return _Labels(files, _grid(files[0]))
