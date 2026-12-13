"""One single-page grey TIFF at a plain URL, or the particles of its `*_particlepositions.txt` painted on its grid.

Written for the RAW images of the TEM virus dataset (Mendeley x4dwwfwtw3): analySIS / iTEM TIFFs, one grey page,
uncompressed, each with a text file of the virus particles marked on it:

    image size
    1376;1032            width;height of the image, in pixels
    particleposition     one line per particle, followed by its points
    801;602              x;y in image pixels: one point is a centre, several are the vertices of a centreline

A raw is bound with the image's url alone. A label is bound with two urls, the image and its text file, told apart
by their first bytes (the object urls carry no file name): `yx` on the image's grid, 0 where there is no particle
and, on a particle's point or along its centreline, the 1-based number of its `particleposition` block.

`open_array` reads the TIFF's header (and, for a label, the text file); pixels are read at `read`, by range and
only the rows asked for where the page is stored uncompressed in one run.
"""
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
SIS = 33560                 # the OlympusSIS tag of analySIS / iTEM files: pixel size in metres, magnification, camera
GREY = (0, 1)               # PhotometricInterpretation: WhiteIsZero, BlackIsZero
RADIUS_MAX = 255
TEXT_MAX = 16 << 20         # bytes; the tested file is 46 bytes
HEADER, BLOCK = "image size", "particleposition"

Point = tuple[int, int]                         # x, y as the text file gives them
Segment = tuple[int, int, int, int, int]        # id, x0, y0, x1, y1; a point is a segment of no length


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a server without Range or Content-Length: stage the whole file
        return io.fetch(url).open("rb")


def _is_tiff(io: IO, url: str) -> bool:
    with _open(io, url) as fh:
        return fh.read(4) in TIFF


def _ranges(region: dict[str, int | slice], shape: tuple[int, int]) -> tuple[range, range, tuple[int | slice, ...]]:
    """The rows and columns a region asks for, and the index that drops the axes it gave as a number."""
    sel = [region.get(k, slice(None)) for k in "yx"]
    rows, cols = (range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                  for s, n in zip(sel, shape))
    return rows, cols, tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)


def _pixel_size_nm(page: tifffile.TiffPage) -> dict[str, float] | None:
    """{y, x} in nm from the page's OlympusSIS tag (pixelsizey, pixelsizex in metres), None without one."""
    tag = page.tags.get(SIS)
    sis = tag.value if tag is not None else None
    if not isinstance(sis, dict):
        return None
    try:
        size = {"y": float(sis["pixelsizey"]) * 1e9, "x": float(sis["pixelsizex"]) * 1e9}
    except (KeyError, TypeError, ValueError):
        return None
    return size if all(np.isfinite(v) and 0 < v < 1e6 for v in size.values()) else None


class _Image:
    """The page as (Y, X), values and dtype as stored. Uncompressed data in one run is read by range, the rows
    asked for; any other page is decoded whole at the first read and kept."""

    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        with _open(io, url) as fh, tifffile.TiffFile(fh) as tif:
            series = tif.series
            if len(tif.pages) != 1 or len(series) != 1 or series[0].axes != "YX":
                found = "; ".join(f"{s.axes} {tuple(s.shape)} {s.dtype}" for s in series[:8])
                raise ValueError(f"{url}: {len(tif.pages)} page(s) in {len(series)} series ({found}); this snippet "
                                 "reads a TIFF of one grey page, axes YX")
            page = tif.pages[0]
            if int(page.photometric) not in GREY:
                raise ValueError(f"{url}: photometric {page.photometric.name}; this snippet reads grey values "
                                 "(MINISBLACK or MINISWHITE), not palette indices")
            self.axes, self.shape, self.dtype = "yx", (int(page.imagelength), int(page.imagewidth)), np.dtype(page.dtype)
            self.voxel_size_nm = _pixel_size_nm(page)
            self._stored = self.dtype.newbyteorder(tif.byteorder)
            self._offset: int | None = None
            if page.is_final and not page.is_tiled:        # uncompressed, contiguous, rows in order
                self._offset = int(page.dataoffsets[0])
                end = self._offset + self.shape[0] * self.shape[1] * self.dtype.itemsize
                fh.seek(0, 2)
                if end > fh.tell():
                    raise ValueError(f"{url}: the header places {self.shape[1]} x {self.shape[0]} {self.dtype} "
                                     f"pixels up to byte {end}, the file has {fh.tell()}; it is cut short")
        self.access = "chunk" if self._offset is not None else "plane"
        self._pixels: np.ndarray | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, cols, squeeze = _ranges(region, self.shape)
        if not len(rows) or not len(cols):
            return np.zeros((len(rows), len(cols)), self.dtype)[squeeze]
        first, last = min(rows[0], rows[-1]), max(rows[0], rows[-1])
        if self._offset is None:
            if self._pixels is None:
                self._pixels = self._decode()
            block = self._pixels[first:last + 1]
        else:
            block = self._rows(first, last + 1)
        return block[np.asarray(rows) - first][:, np.asarray(cols)][squeeze]

    def _rows(self, first: int, stop: int) -> np.ndarray:
        """Rows first..stop-1 of the stored page, one range of the file."""
        row = self.shape[1] * self.dtype.itemsize
        with _open(self._io, self._url) as fh:
            fh.seek(self._offset + first * row)
            data = fh.read((stop - first) * row)
        if len(data) != (stop - first) * row:
            raise ValueError(f"{self._url}: rows {first}..{stop - 1} read back as {len(data)} bytes, not "
                             f"{(stop - first) * row}")
        return np.frombuffer(data, self._stored).reshape(stop - first, self.shape[1]).astype(self.dtype, copy=False)

    def _decode(self) -> np.ndarray:
        with _open(self._io, self._url) as fh, tifffile.TiffFile(fh) as tif:
            a = np.asarray(tif.pages[0].asarray())
        if a.shape != self.shape or a.dtype != self.dtype:
            raise ValueError(f"{self._url}: decoded to {a.dtype} {a.shape}, the header says {self.dtype} {self.shape}")
        return a


def _pair(field: str) -> Point | None:
    """The two whole numbers of 'a;b', None for anything else."""
    parts = [p.strip() for p in field.split(";")]
    if len(parts) != 2 or not all(p.isascii() and p.removeprefix("-").isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1])


def _particles(text: str, url: str) -> tuple[Point, list[list[Point]]]:
    """((width, height), the points of every particle in file order) of a particle positions file."""
    lines = [(n, s.strip()) for n, s in enumerate(text.splitlines(), 1) if s.strip()]
    if not lines or lines[0][1].lower() != HEADER:
        raise ValueError(f"{url}: not a particle positions file: its first line is "
                         f"{(lines[0][1][:80] if lines else '')!r}, not {HEADER!r}")
    size = _pair(lines[1][1]) if len(lines) > 1 else None
    if size is None or min(size) < 1:
        raise ValueError(f"{url}: the line after {HEADER!r} must be the image's 'width;height' in pixels, got "
                         f"{(lines[1][1][:80] if len(lines) > 1 else '')!r}")
    particles: list[list[Point]] = []
    started: list[int] = []
    for n, s in lines[2:]:
        if s.lower() == BLOCK:
            particles.append([])
            started.append(n)
            continue
        point = _pair(s)
        if point is None:
            raise ValueError(f"{url}: line {n} is neither {BLOCK!r} nor a point 'x;y' of whole numbers: {s[:80]!r}")
        if not particles:
            raise ValueError(f"{url}: line {n} is a point before the first {BLOCK!r} line: {s[:80]!r}")
        particles[-1].append(point)
    for i, (points, n) in enumerate(zip(particles, started), 1):
        if not points:
            raise ValueError(f"{url}: particle {i} (line {n}) has no point after its {BLOCK!r} line; the file is "
                             "cut short or not of this form")
    return size, particles


def _read_particles(io: IO, url: str) -> tuple[Point, list[list[Point]]]:
    with _open(io, url) as fh:
        head = fh.read(64)
        if not head.removeprefix(b"\xef\xbb\xbf").lstrip().lower().startswith(HEADER.encode()):
            raise ValueError(f"{url}: neither a TIFF nor a particle positions file (a text that begins "
                             f"{HEADER!r}): its first bytes are {head[:24]!r}")
        fh.seek(0)
        data = fh.read(TEXT_MAX + 1)
    if len(data) > TEXT_MAX:
        raise ValueError(f"{url}: longer than {TEXT_MAX} bytes; not read as a particle positions file")
    return _particles(data.decode("utf-8-sig", errors="replace"), url)


class _Particles:
    """Particles on the (Y, X) grid of their image. Point x;y is the pixel in column x of row y. A pixel holds the
    id of the particle whose point or centreline (the straight lines joining its points in file order) is nearest
    to the pixel's centre, within max(radius, 0.5) pixels; the lower id of two equally near."""

    def __init__(self, particles: list[list[Point]], image: _Image, radius: int):
        self.axes, self.shape = "yx", image.shape
        self.dtype = np.dtype(np.uint16 if len(particles) < 1 << 16 else np.uint32)
        self.voxel_size_nm = image.voxel_size_nm
        self.access = "plane"       # painted from the points held in memory: the harness may search a plane whole
        self._reach = max(float(radius), 0.5)
        self._segments: list[Segment] = [
            (i, *a, *b) for i, points in enumerate(particles, 1)
            for a, b in (zip(points, points[1:]) if len(points) > 1 else [(points[0], points[0])])]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, cols, squeeze = _ranges(region, self.shape)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if not out.size:
            return out[squeeze]
        ys, xs = np.asarray(rows, dtype=np.float64), np.asarray(cols, dtype=np.float64)
        nearest = np.full(out.shape, np.inf)                # squared distance to the particle a pixel holds
        reach = self._reach
        for i, x0, y0, x1, y1 in self._segments:
            # the rows and columns asked for that the segment can reach: runs, since both are ranges
            r = np.flatnonzero((ys >= min(y0, y1) - reach) & (ys <= max(y0, y1) + reach))
            c = np.flatnonzero((xs >= min(x0, x1) - reach) & (xs <= max(x0, x1) + reach))
            if not r.size or not c.size:
                continue
            win = slice(r[0], r[-1] + 1), slice(c[0], c[-1] + 1)
            py, px = ys[win[0], None] - y0, xs[None, win[1]] - x0
            dy, dx = y1 - y0, x1 - x0
            if dy or dx:        # the nearest place on the segment: t in 0..1 along it
                t = np.clip((py * dy + px * dx) / (dy * dy + dx * dx), 0.0, 1.0)
                d = (py - t * dy) ** 2 + (px - t * dx) ** 2
            else:
                d = py ** 2 + px ** 2
            hit = (d <= reach * reach) & (d < nearest[win])
            nearest[win][hit] = d[hit]
            out[win][hit] = i
        return out[squeeze]


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius")
    urls = list(src.urls)
    if any("::" in u for u in urls):
        raise ValueError("this snippet reads plain urls, not zip members or globs")
    if len(urls) not in (1, 2):
        raise ValueError(f"{len(urls)} urls; bind one image url (a raw), or one image and its particle positions "
                         "text file (a label)")
    images = [u for u in urls if _is_tiff(io, u)]
    if len(urls) == 1:
        if not images:
            _read_particles(io, urls[0])        # raises unless it is a particle positions file
            raise ValueError(f"{urls[0]}: a particle positions file without its image; a label is bound with two "
                             "urls, the TIFF image and this file")
        if radius is not None:
            raise ValueError("params.radius is for a label (two urls: the image and its particle positions file); "
                             "the one url is an image")
        return _Image(io, urls[0])
    if len(images) != 1:
        raise ValueError(f"{len(images)} TIFF image(s) among the two urls; a label is one TIFF image and the "
                         "particle positions text file of that image")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels, 0 to {RADIUS_MAX}, got {radius!r}")
    table = next(u for u in urls if u not in images)
    image = _Image(io, images[0])
    size, particles = _read_particles(io, table)
    if size != (image.shape[1], image.shape[0]):
        raise ValueError(f"{table}: its image size line says {size[0]} x {size[1]} (width x height), the image "
                         f"{images[0]} is {image.shape[1]} x {image.shape[0]}; the two files do not belong together")
    return _Particles(particles, image, radius)
