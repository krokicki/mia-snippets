"""Single-page grey TIFFs of differing height and width, chosen by glob from the members of a zip that is staged
whole, one image per z plane on a canvas; and masks among them, checked against the images they were drawn on.

The zip is fetched once with `io.fetch(<zip url>)` and every member is read from that file. This is for zips whose
members cannot be measured by range: deflated members of TIFFs that keep their tags after the pixels, where a
height and width cost the whole member, and a request per member meets the host's rate limit long before a
thousand files are measured. Staged, the zip costs its own size once, in as few requests as its length takes.

The array is zyx. A plane is a canvas (height, width), the largest height and the largest width among the files
`params.glob` chooses, read from every file's tags at open (each member inflated, no pixel decoded). An image sits
unchanged in the centre of its plane, at row (H - h) // 2 and column (W - w) // 2, and the rest of the plane is 0.
Nothing is cropped or resampled. The planes are ordered by base name without extension, digit runs as numbers.

The dtype is the files': uint8 when every file is of 8 bits, uint16 when some are of 16 (values unchanged).

`params.pictures` names the images a set of masks was drawn on: open fails unless both folders hold the same base
names and every mask is of its image's height and width, so a mask and its image are centred alike. `params.values`
lists the values the masks store, and a mask that holds another raises when it is read.

`read` inflates the member of each plane it needs and decodes the strips that hold the rows asked for.
"""
import re
import struct
import threading
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
OFFER_MAX = 40              # folders, names or values listed in an error
READS = ("this snippet reads one grey image per file: a TIFF of one page, one sample a pixel, 8 or 16 unsigned "
         "bits, photometric MINISBLACK")
Size = tuple[int, int, int]     # height, width, bytes a sample
# what the tags of a member say, by staged zip, member, CRC and length: a raw and the labels that name it as their
# `pictures` are opened in one process, and the second does not inflate the images again
_SEEN: dict[tuple[str, str, int, int], Size | str] = {}


class _Zip:
    """One zip, staged whole."""

    def __init__(self, url: str, names: list[str]):
        self.url, self.names = url, names           # the member names that are files, from the zip's directory
        self.path: Path | None = None
        self.zf: ZipFile | None = None

    def stage(self, io: IO) -> None:
        if self.zf is None:
            self.path = io.fetch(self.url)          # the whole zip, once: a cache hit costs nothing
            try:
                self.zf = ZipFile(self.path)
            except BadZipFile as e:
                raise ValueError(f"{self.url} is not a zip ({e}); a url names the zip that holds the images, and "
                                 "params.glob the images inside it") from e


class _File:
    """One image: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, member: str):
        self.zip, self.member = z, member
        self.name = f"{z.url}::{member}"

    def info(self) -> ZipInfo:
        return self.zip.zf.getinfo(self.member)

    def tiff(self) -> tifffile.TiffFile:
        """The member inflated (zipfile checks its CRC) and opened as a TIFF; anything else raises ValueError."""
        data = self.zip.zf.read(self.info())
        if data[:4] not in TIFF:
            raise ValueError(f"not a TIFF: its first bytes are {data[:8]!r}")
        try:
            return tifffile.TiffFile(BytesIO(data))
        except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
            raise ValueError(f"starts like a TIFF but cannot be read as one: {e}") from e

    def size(self) -> Size | str:
        """(height, width, bytes a sample) from the file's tags, or what the file is where this snippet does not
        read it. The tags may follow the pixels, so the member is inflated whole; no pixel is decoded."""
        info = self.info()
        seen = (str(self.zip.path), self.member, info.CRC, info.file_size)
        if seen not in _SEEN:
            try:
                with self.tiff() as tif:
                    _SEEN[seen] = _size(tif)
            except ValueError as e:
                _SEEN[seen] = str(e)
        return _SEEN[seen]


def _size(tif: tifffile.TiffFile) -> Size:
    """The size of a TIFF of one grey plane; any other TIFF raises and says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError("starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    dtype, samples = page.dtype, int(page.samplesperpixel)      # no dtype: a sample format tifffile does not know
    # a ColorMap beside MINISBLACK is a display LUT: the samples are intensities, and it is not applied
    if (len(tif.pages) == 1 and samples == 1 and dtype is not None and dtype.kind == "u" and dtype.itemsize <= 2
            and int(page.photometric) == 1):
        return int(page.imagelength), int(page.imagewidth), dtype.itemsize
    raise ValueError(f"a TIFF of {len(tif.pages)} pages, the first with axes {series.axes!r} "
                     f"{tuple(series.shape)}, {dtype.name if dtype is not None else 'unknown'} samples, {samples} "
                     f"a pixel, photometric {page.photometric!r}")


def _strips(page: tifffile.TiffPage) -> int:
    """Rows per strip of a page whose strips can be decoded one at a time, each a run of whole rows; 0 for a tiled
    page or one whose strip tables do not cover its rows, which is decoded whole."""
    height, rows = int(page.imagelength), int(page.rowsperstrip or 0)
    if page.is_tiled or rows < 1:
        return 0
    rows = min(rows, height)
    return rows if (len(page.dataoffsets), len(page.databytecounts)) == (-(-height // rows),) * 2 else 0


def _rows(page: tifffile.TiffPage, start: int, stop: int, name: str) -> np.ndarray:
    """Rows [start, stop) of a grey page, (stop - start, width): the strips that hold them and no others."""
    height, width, per = int(page.imagelength), int(page.imagewidth), _strips(page)
    if not per:
        return np.asarray(page.asarray()).reshape(height, width)[start:stop]
    fh, first, parts = page.parent.filehandle, start // per, []
    for i in range(first, (stop - 1) // per + 1):
        fh.seek(page.dataoffsets[i])
        data = fh.read(page.databytecounts[i])
        rows = min(per, height - i * per)
        segment, _, shape = page.decode(data, i) if len(data) == page.databytecounts[i] else (None, None, None)
        if segment is None or np.asarray(segment).size != rows * width:
            raise ValueError(f"{name}: strip {i} of {len(page.dataoffsets)} does not decode to its {rows} rows of "
                             f"{width} pixels ({len(data)} of {page.databytecounts[i]} bytes read"
                             + (f", decoded as {tuple(shape)}" if segment is not None else "") + ")")
        parts.append(np.asarray(segment).reshape(rows, width))
    return np.concatenate(parts)[start - first * per:stop - first * per]


def _tally(img: np.ndarray) -> dict[int, int]:
    """The values an image stores and the number of pixels of each."""
    if img.dtype == np.uint8:
        counts = np.bincount(img.ravel(), minlength=256)
        return {int(v): int(counts[v]) for v in np.flatnonzero(counts)}
    return {int(v): int(n) for v, n in zip(*np.unique(img, return_counts=True))}


def _some(items: list, limit: int = OFFER_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Canvas:
    axes = "zyx"                # z is there for one image too
    access = "plane"            # one file per z plane: any y/x region costs inflating that member whole
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], sizes: list[Size], values: list[int] | None):
        self._files, self._sizes, self._values = files, sizes, values       # one per z plane
        self._canvas = (max(s[0] for s in sizes), max(s[1] for s in sizes))
        self.shape = (len(files), *self._canvas)
        if values is not None:
            self.dtype = np.dtype("uint8" if max(values) <= 255 else "uint16")
        else:
            self.dtype = np.dtype("uint8" if max(s[2] for s in sizes) == 1 else "uint16")
        self._last: tuple[int, tifffile.TiffFile] | None = None     # the last member inflated
        self._reading = threading.Lock()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (i.ravel() for i in index)
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            (h, w, _), (H, W) = self._sizes[k], self._canvas
            top, left = (H - h) // 2, (W - w) // 2
            # the rows and columns asked for that lie in the image; a plane the region misses is not inflated
            inside_y = np.flatnonzero((rows >= top) & (rows < top + h))
            inside_x = np.flatnonzero((cols >= left) & (cols < left + w))
            if not (inside_y.size and inside_x.size):
                continue
            wanted = rows[inside_y] - top
            start, stop = int(wanted.min()), int(wanted.max()) + 1
            block = self._block(k, start, stop)
            ys, xs = slice(inside_y[0], inside_y[-1] + 1), slice(inside_x[0], inside_x[-1] + 1)
            out[i, ys, xs] = block[_run(wanted - start)][:, _run(cols[inside_x] - left)]
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _block(self, k: int, start: int, stop: int) -> np.ndarray:
        """Rows [start, stop) of image k, whole in width, checked against what open read and `values` list."""
        file, size = self._files[k], self._sizes[k]
        with self._reading:
            if self._last is None or self._last[0] != k:
                if self._last is not None:
                    self._last[1].close()
                    self._last = None
                try:
                    tif = file.tiff()
                except ValueError as e:
                    raise ValueError(f"{file.name}: {e}") from e
                self._last = (k, tif)
            tif = self._last[1]
            try:
                found = _size(tif)
            except ValueError as e:
                raise ValueError(f"{file.name}: {e}; {READS}") from e
            if found != size:
                raise ValueError(f"{file.name} is {found[0]}x{found[1]} of {found[2] * 8} bits now and was "
                                 f"{size[0]}x{size[1]} of {size[2] * 8} bits at open: the staged zip changed")
            block = _rows(tif.pages[0], start, stop, file.name)
        if self._values is not None:
            found = _tally(block)
            other = sorted(set(found) - set(self._values))
            if other:
                raise ValueError(
                    f"{file.name}, rows {start}..{stop - 1}, stores "
                    f"{_some([f'{v} ({n} pixels)' for v, n in found.items()])}, and {_some(other)} is not in "
                    f"params.values {self._values}. List every value the masks store; params.values [] lists the "
                    "values of every file")
        return block.astype(self.dtype, copy=False)     # native byte order, values unchanged


def _natural(key: str) -> list[tuple[int, int | str]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", key) if t]


def _offer(names: list[str]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for name in names:
        folder, _, base = name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    return f"it holds {len(names)} files: " + _some(lines, sep="; ")


def _keyed(zips: list[_Zip], glob: str, param: str) -> dict[str, _File]:
    """The files a glob chooses in the zips, by base name without extension; no match and two files of one base
    name raise. Names alone, from each zip's directory: nothing is staged for it."""
    by_key: dict[str, _File] = {}
    for z in zips:
        matched = sorted(n for n in z.names if fnmatchcase(n, glob))
        if not matched:
            raise ValueError(f"no member of {z.url} matches params.{param} {glob!r}; {_offer(z.names)}")
        for member in matched:
            file = _File(z, member)
            base = member.rpartition("/")[2]
            key = base.rpartition(".")[0] or base
            if key in by_key:
                raise ValueError(f"{by_key[key].name} and {file.name} have the same base name {key!r}, which is "
                                 f"what orders the planes and pairs a mask with its image; let params.{param} "
                                 "choose one folder")
            by_key[key] = file
    return by_key


def _measure(files: list[_File], param: str) -> list[Size]:
    """Every file's size from its tags, read in the order the members lie in their zip; files this snippet does
    not read raise together, each with what it is."""
    found: dict[str, Size | str] = {}
    for f in sorted(files, key=lambda f: (f.zip.url, f.info().header_offset)):
        found[f.name] = f.size()
    bad = [f"{f.member} ({found[f.name]})" for f in files if isinstance(found[f.name], str)]
    if bad:
        raise ValueError(f"{len(bad)} of the {len(files)} files params.{param} chooses are not read: "
                         f"{_some(bad, 5, '; ')}. {READS}; let params.{param} choose such files alone")
    return [found[f.name] for f in files]


def _survey(files: list[_File]) -> str:
    """Every mask decoded: the values they store, with the files and pixels that hold each."""
    held: dict[int, list[str]] = {}
    pixels: dict[int, int] = {}
    for f in files:
        with f.tiff() as tif:
            page = tif.pages[0]
            img = _rows(page, 0, int(page.imagelength), f.name)
        for v, n in _tally(img).items():
            held.setdefault(v, []).append(f.member)
            pixels[v] = pixels.get(v, 0) + n
    lines = [f"{v} in {len(held[v])} files, {pixels[v]} pixels"
             + (f" ({_some(held[v], 3)})" if len(held[v]) < len(files) else "") for v in sorted(held)]
    return (f"the {len(files)} files store these values: " + _some(lines, sep="; ")
            + f". params.values lists every one of them: {_some(sorted(held))}")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, pictures, values = p.get("glob"), p.get("pictures"), p.get("values")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    for url in src.urls:
        if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
            raise ValueError(f"{url}: a url names the zip that holds the images, a plain URL without '::' (the zip "
                             "is fetched whole); the pattern for the images inside it goes in params.glob")
    if values is not None and not (isinstance(values, list) and len(set(values)) == len(values) and all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 65536 for v in values)):
        raise ValueError(f"params.values must be a list of different whole numbers from 0 to 65535, got {values!r}")
    # names first, from each zip's directory (one read of its tail): a glob is chosen before the zip is staged
    zips = [_Zip(url, [n for n in io.list(url) if not n.endswith("/")]) for url in src.urls]
    for name, given in (("glob", glob), ("pictures", pictures)):
        if (given is not None or name == "glob") and (not isinstance(given, str) or not given):
            offer = "; ".join(f"{z.url}: {_offer(z.names)}" for z in zips)
            raise ValueError(f"params.{name} must be a member name pattern such as 'images/*.tif', got {given!r}. "
                             f"{offer}")
    by_key = _keyed(zips, glob, "glob")
    order = sorted(by_key, key=_natural)
    files = [by_key[k] for k in order]
    partners = None
    if pictures is not None:
        theirs = _keyed(zips, pictures, "pictures")
        lone = [by_key[k].member for k in order if k not in theirs]
        bare = [theirs[k].member for k in sorted(theirs, key=_natural) if k not in by_key]
        if lone or bare:
            raise ValueError(
                f"params.glob chooses {len(files)} masks and params.pictures {len(theirs)} images, and their base "
                f"names differ: {len(lone)} masks have no image" + (f" ({_some(lone, 5)})" if lone else "")
                + f", {len(bare)} images have no mask" + (f" ({_some(bare, 5)})" if bare else "")
                + ". Both patterns must choose the same images, a mask named as its image but for the folder")
        partners = [theirs[k] for k in order]
    for z in zips:
        z.stage(io)
    sizes = _measure(files, "glob")
    if partners is not None:
        apart = [f"{f.member} is {s[0]}x{s[1]} and {q.member} is {t[0]}x{t[1]}"
                 for f, s, q, t in zip(files, sizes, partners, _measure(partners, "pictures")) if s[:2] != t[:2]]
        if apart:
            raise ValueError(
                f"{len(apart)} of the {len(files)} masks are not of their image's height and width: "
                f"{_some(apart, 5, '; ')}. Each would sit in the centre of its plane by itself, and the files do "
                "not say how a mask of another size lies on its image")
    if values is not None and not values:
        raise ValueError(f"params.values is empty, so every mask was decoded: {_survey(files)}")
    return _Canvas(files, sizes, values)
