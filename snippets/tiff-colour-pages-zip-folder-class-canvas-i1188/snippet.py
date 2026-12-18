"""Multi-page colour TIFFs of differing height and width, members of a zip chosen by a glob over their names: every
page of every file is one z plane with red, green and blue as the c axis (`zcyx`, uint8), and the class that a
file's folder stands for is the label on the same planes (`zyx`, uint8).

The files are taken in the order of the urls and, within a zip, of their member names; each has `params.pages`
pages, so plane z is page z % pages of file z // pages. An array has one shape, so every plane is `params.canvas`
(height, width): a page's pixels sit unchanged in the centre of its plane, at row (height - h) // 2 and column
(width - w) // 2, with 0 around them. Nothing is cropped or resampled. With `params.classes` (folder name -> id)
the array is the label instead: the id of the file's folder on the pixels the page occupies, 0 around them.

Opening with `canvas` and `pages` reads the zips' directories and nothing else: the planes are counted from the
names. A file is read, whole (one zip member), when a plane of it is first asked for, and is checked then: its
page count against `pages`, its pages against the canvas. Opening without `canvas` or without `pages` measures:
it takes each zip whole, reads every file the glob chooses and raises with their page counts, their sizes and the
smallest canvas that holds them all, which is where a binding takes the two params from.

Pages are 8 bit with 3 samples a pixel, stored as RGB or as JPEG-compressed YCbCr, which the JPEG decoder returns
as RGB.
"""
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple
from zipfile import ZipFile
import struct

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")    # classic TIFF and BigTIFF, of either byte order
RGB, YCBCR, JPEG = 2, 6, 7      # PhotometricInterpretation RGB and YCbCr; Compression JPEG
KEPT = 8                        # parsed files kept, so the planes and channels of one file cost one read of it
LISTED = 20                     # folders, or files, an error lists

Size = tuple[int, int]          # (height, width)


class _NotRead(ValueError):
    """A file that is not one this snippet reads; the message says what the file is."""


class Member(NamedTuple):
    """One file: a member of a zip."""
    url: str                # the zip
    name: str               # the member's full name

    @property
    def address(self) -> str:
        return f"{self.url}::{self.name}"

    @property
    def folder(self) -> str:
        """The name of the folder that holds the file ('' at the zip's top level): what `classes` maps."""
        return self.name.rpartition("/")[0].rpartition("/")[2]


def _parse(data: bytes) -> tuple[tifffile.TiffFile, Size]:
    """A file's bytes as an open TIFF and the (height, width) its pages share. Every page is looked at, none
    decoded; a file that is not colour pages of one size raises and says what it is."""
    if not data.startswith(MAGIC):
        raise _NotRead(f"is not a TIFF: its first bytes are {data[:8]!r}")
    try:
        tif = tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise _NotRead(f"starts like a TIFF but cannot be read as one: {e}") from e
    try:
        tif.pages.useframes = False             # every IFD is read with its own tags, not as a copy of the first
        sizes: Counter[Size] = Counter()
        for k in range(len(tif.pages)):
            page = tif.pages[k]
            if not isinstance(page, tifffile.TiffPage):
                raise _NotRead(f"has no image in page {k}")
            photometric, compression = int(page.photometric), int(page.compression)
            what = (f"page {k} of {len(tif.pages)} is {np.dtype(page.dtype).name} {tuple(page.shape)} with axes "
                    f"{page.axes!r}, {int(page.samplesperpixel)} samples a pixel, photometric "
                    f"{getattr(page.photometric, 'name', photometric)}, compression "
                    f"{getattr(page.compression, 'name', compression)}")
            if (page.dtype != np.uint8 or page.axes != "YXS" or page.shape[2] != 3 or page.subfiletype
                    or not (photometric == RGB or (photometric == YCBCR and compression == JPEG))):
                raise _NotRead(f"{what}{f', subfile type {int(page.subfiletype)}' * bool(page.subfiletype)}; this "
                               "snippet reads full-resolution colour pages of 8 bits a sample, 3 samples a pixel "
                               "stored together (YXS), as RGB or as JPEG-compressed YCbCr")
            sizes[int(page.shape[0]), int(page.shape[1])] += 1
        if len(sizes) != 1:
            raise _NotRead(f"has {len(tif.pages)} pages of {len(sizes)} sizes ("
                           + ", ".join(f"{n} of {h}x{w}" for (h, w), n in sizes.most_common(LISTED))
                           + "); this snippet reads files whose pages share one height x width")
        return tif, next(iter(sizes))
    except BaseException:
        tif.close()
        raise


class _Files:
    """The files of an array, each read whole when it is first needed and checked against the binding then. One
    zip member is one request (`io.fetch` of the member, kept in the job's cache), or no request at all where the
    zip was taken whole."""

    def __init__(self, io: IO, members: list[Member], pages: int, canvas: Size, zips: dict[str, ZipFile]):
        self.members, self.pages, self.canvas = members, pages, canvas
        self._io, self._zips = io, zips
        self._open: OrderedDict[int, tifffile.TiffFile] = OrderedDict()
        self._sizes: dict[int, Size] = {}       # of every file read so far
        self._page: tuple[int, int, np.ndarray] | None = None

    def _tiff(self, f: int) -> tifffile.TiffFile:
        if f in self._open:
            self._open.move_to_end(f)
            return self._open[f]
        member = self.members[f]
        z = self._zips.get(member.url)
        # either way the member is inflated whole and its length and CRC are checked
        data = z.read(member.name) if z is not None else self._io.fetch(member.address).read_bytes()
        try:
            tif, (h, w) = _parse(data)
        except _NotRead as e:
            raise ValueError(f"{member.address} {e}. Leave it out with params.exclude, or open the binding without "
                             "params.canvas to have every file the glob chooses looked at") from e
        n, (H, W) = len(tif.pages), self.canvas
        if n != self.pages or h > H or w > W:
            tif.close()
            seen = sorted(set(self._sizes.values()))
            known = ("no other file was read before it" if not seen else "the files read before it are "
                     + ", ".join(f"{a}x{b}" for a, b in seen[:LISTED]) + ", ..." * (len(seen) > LISTED))
            raise ValueError(
                f"{member.address}: {n} pages of {h}x{w} (height x width); "
                + (f"params.pages is {self.pages}, and plane z is page z % {self.pages} of file z // {self.pages}, "
                   "so a file with another number of pages cannot be one of the array's: leave it out with "
                   "params.exclude" if n != self.pages else
                   f"larger than params.canvas {H}x{W} ({known}), and nothing is cropped")
                + ". Open the binding without params.canvas: the snippet then reads every file the glob chooses "
                "and states their page counts, their sizes and the smallest canvas that holds them all")
        self._sizes[f] = (h, w)
        self._open[f] = tif
        while len(self._open) > KEPT:
            self._open.popitem(last=False)[1].close()
        return tif

    def size(self, f: int) -> Size:
        """(height, width) of file f's pages."""
        if f not in self._sizes:
            self._tiff(f)
        return self._sizes[f]

    def page(self, f: int, k: int) -> np.ndarray:
        """Page k of file f decoded whole: (height, width, 3) uint8, R, G, B. The last one is kept, so its
        channels and patches cost one decoding."""
        if self._page is None or self._page[:2] != (f, k):
            self._page = None
            member, tif = self.members[f], self._tiff(f)
            try:
                img = np.asarray(tif.pages[k].asarray())
            except MemoryError:
                raise
            except Exception as e:      # whatever a decoder raises for a page that is cut short or damaged
                raise ValueError(f"{member.address}: page {k} cannot be decoded: {type(e).__name__}: {e}") from e
            if img.dtype != np.uint8 or img.shape != (*self._sizes[f], 3):
                raise ValueError(f"{member.address}: page {k} decoded as {img.dtype} {img.shape}, but its tags give "
                                 f"{self._sizes[f][0]}x{self._sizes[f][1]} (height x width) with 3 samples of 8 bits")
            self._page = (f, k, img)
        return self._page[2]


class _Planes:
    """Every page of every file as one z plane, in the centre of a canvas of 0: the pages' colours (`zcyx`), or
    with `ids` the id of each file's class on the pixels its pages occupy (`zyx`)."""
    dtype = np.dtype("uint8")
    access = "plane"            # a y/x region that meets the page costs its file (one zip member) and decoding it
    voxel_size_nm = None        # the files state none (resolution 1/1, no unit)

    def __init__(self, files: _Files, ids: list[int] | None):
        self._files, self._ids = files, ids
        self.axes = "zcyx" if ids is None else "zyx"
        planes = len(files.members) * files.pages
        self.shape = (planes, 3, *files.canvas) if ids is None else (planes, *files.canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z = region.get("z", slice(None))
        rest = tuple(region.get(axis, slice(None)) for axis in self.axes[1:])
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], rest)      # IndexError when out of range, like numpy
        planes = [self._plane(k, rest) for k in range(self.shape[0])[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[rest].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, z: int, rest: tuple[int | slice, ...]) -> np.ndarray:
        """The region `rest` (c, y, x or y, x) of plane z: the page where the region meets it, 0 elsewhere."""
        f, k = divmod(z, self._files.pages)
        (H, W), (h, w) = self._files.canvas, self._files.size(f)
        top, left = (H - h) // 2, (W - w) // 2
        asked = [np.arange(n)[r] for n, r in zip(self.shape[1:], rest)]     # the channels, rows, columns asked for
        *chans, rows, cols = (np.atleast_1d(a) for a in asked)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        if self._ids is not None:
            out = np.zeros((len(rows), len(cols)), self.dtype)
            out[np.ix_(on_y, on_x)] = self._ids[f]
        else:
            out = np.zeros((len(chans[0]), len(rows), len(cols)), self.dtype)
            if out.size and on_y.any() and on_x.any():
                pixels = self._files.page(f, k)[np.ix_(rows[on_y] - top, cols[on_x] - left, chans[0])]  # (y, x, c)
                out[:, np.ix_(on_y, on_x)[0], np.ix_(on_y, on_x)[1]] = np.moveaxis(pixels, 2, 0)
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in asked)]


def _folders(names: list[str]) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension and
    a first file."""
    found: dict[str, tuple[Counter[str], str]] = {}
    for n in sorted(names):
        folder, _, file = n.rpartition("/")
        exts, _ = found.setdefault(folder, (Counter(), n))
        exts["." + file.rpartition(".")[2] if "." in file.strip(".") else "(no extension)"] += 1
    lines = [f"{folder + '/' if folder else '(top level)'} ({', '.join(f'{n} {e}' for e, n in exts.most_common(8))}; "
             f"e.g. {first!r})" for folder, (exts, first) in found.items()]
    return "; ".join(lines[:LISTED]) + (f"; ... ({len(lines)} folders)" if len(lines) > LISTED else "")


def _classes(members: list[Member]) -> str:
    """The folder names of the files, each with its number of files: the keys `classes` takes."""
    return ", ".join(f"{folder!r} ({n} file{'s' * (n != 1)})" for folder, n in sorted(Counter(m.folder for m in members).items()))


def _measure(io: IO, members: list[Member]) -> str:
    """Reads every file whole, from its zip taken whole, and states what a binding needs of them: the page counts,
    the sizes and the smallest canvas. Raises instead where files are not ones this snippet reads."""
    measured: list[tuple[Member, int, int, int]] = []       # member, pages, height, width
    refused: list[str] = []
    for url in dict.fromkeys(m.url for m in members):
        with ZipFile(io.fetch(url)) as z:
            for m in members:
                if m.url == url:
                    try:
                        tif, (h, w) = _parse(z.read(m.name))
                        measured.append((m, len(tif.pages), h, w))
                        tif.close()
                    except _NotRead as e:
                        refused.append(f"{m.address} {e}")
    if refused:
        raise ValueError(f"of the {len(members)} files that params.glob chooses, {len(refused)} are not files this "
                         f"snippet reads: {'; '.join(refused[:LISTED])}"
                         + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                         + ". Choose a params.glob that does not match them, or leave them out with params.exclude")
    counts = Counter(n for _, n, _, _ in measured)
    pages = "; ".join(
        f"{n} pages in {k} file{'s' * (k != 1)}" + ("" if k == max(counts.values()) else " ("
                                     + ", ".join(repr(m.name) for m, p, _, _ in measured if p == n)[:2000] + ")")
        for n, k in counts.most_common())
    if len(counts) > 1:
        pages += (". An array takes files of one page count: give params.pages that count and leave the other "
                  "files out with params.exclude, or bind them as an array of their own")
    tall, wide = max(measured, key=lambda t: t[2]), max(measured, key=lambda t: t[3])
    fits, s = [], 64
    while True:
        n = sum(h <= s and w <= s for _, _, h, w in measured)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(measured):
            break
        s *= 2
    fill = 1 - sum(h * w for _, _, h, w in measured) / (len(measured) * tall[2] * wide[3])
    return (f"All {len(measured)} files that params.glob chooses were read to measure them, their zips taken whole. "
            f"Page counts: {pages}. Their pages are {min(t[2] for t in measured)} to {tall[2]} pixels high and "
            f"{min(t[3] for t in measured)} to {wide[3]} wide (height x width; {', '.join(fits)}); the tallest file "
            f"is {tall[0].name!r} ({tall[2]}x{tall[3]}), the widest {wide[0].name!r} ({wide[2]}x{wide[3]}). The "
            f"smallest canvas that holds them all is canvas: [{tall[2]}, {wide[3]}], of which {fill:.0%} would be "
            f"0 around the pages. The files' folders, which params.classes maps to ids for the label, are "
            f"{_classes([t[0] for t in measured])}")


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, exclude, canvas, pages = p.get("glob"), p.get("exclude", []), p.get("canvas"), p.get("pages")
    count, classes, staged = p.get("count"), p.get("classes"), p.get("staged", False)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'data/*/*.tif', got {glob!r}")
    if isinstance(exclude, str):
        exclude = [exclude]
    if not isinstance(exclude, list) or not all(isinstance(e, str) and e for e in exclude):
        raise ValueError("params.exclude must be a list of member names or patterns over member names, got "
                         f"{p.get('exclude')!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    for key, value in (("pages", pages), ("count", count)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and _whole(v, 0) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map folder names to ids from 0 to 255, e.g. {flat: 1, nonflat: 2}, "
                         f"got {classes!r}")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the TIFFs, and params.glob the TIFFs inside it")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")

    members: list[Member] = []
    unused = set(exclude)
    for url in src.urls:
        if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
            raise ValueError(f"{url}: a url names the zip that holds the TIFFs, with no '::'; the pattern for the "
                             "files inside it goes in params.glob")
        # macOS sidecars have the files' names and are not TIFFs
        names = [n for n in io.list(url) if not n.endswith("/") and not n.startswith("__MACOSX/")
                 and not n.rpartition("/")[2].startswith("._")]
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the TIFFs, such as 'data/*/*.tif' "
                             f"(the letters of a pattern match in their own case only); {url} has {_folders(names)}")
        matched = sorted(n for n in names if fnmatchcase(n, glob))
        unused -= {e for e in exclude if any(fnmatchcase(n, e) for n in matched)}
        chosen = [Member(url, n) for n in matched if not any(fnmatchcase(n, e) for e in exclude)]
        if not chosen:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}"
                             + f" and not params.exclude {exclude!r}" * bool(exclude)
                             + f"; the zip has {_folders(names)}")
        members += chosen
    if unused:
        raise ValueError(f"params.exclude {sorted(unused)!r} matches none of the files that params.glob {glob!r} "
                         "chooses: it names files to leave out, by their full member names or by patterns over them")
    if count is not None and count != len(members):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and params.exclude choose "
                         f"{len(members)} files, in the folders {_classes(members)}")
    ids = None
    if classes is not None:
        missing = sorted({m.folder for m in members} - set(classes))
        if missing:
            raise ValueError(f"params.classes has no id for the folder{'s' * (len(missing) > 1)} "
                             f"{', '.join(map(repr, missing))}: it maps the name of the folder that holds a file to "
                             f"the id of its class (0 for none). The files chosen are in {_classes(members)}")
        ids = [classes[m.folder] for m in members]
    if canvas is None or pages is None:
        needed = " and ".join(f"params.{k}" for k, v in (("canvas", canvas), ("pages", pages)) if v is None)
        raise ValueError(f"{needed} {'is' if ' and ' not in needed else 'are'} required: canvas is [height, width] "
                         "of every plane, pages the number of pages each file has. " + _measure(io, members))
    zips = {url: ZipFile(io.fetch(url)) for url in src.urls} if staged else {}
    return _Planes(_Files(io, members, pages, (canvas[0], canvas[1]), zips), ids)
