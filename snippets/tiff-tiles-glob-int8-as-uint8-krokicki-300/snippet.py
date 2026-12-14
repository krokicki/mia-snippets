"""One single-page TIFF per file, from zip members or directory files chosen by glob (or listed one by one),
stacked along z. A colour page's samples are a `c` axis (`zcyx`), a grey page is `zyx`.

For a set whose files do not all declare the same 8-bit sample format: a camera's RGB photographs of which a few
were rewritten by another program that tagged the same unsigned bytes as signed (TIFF SampleFormat 2, int8).
`int8_as: uint8` presents such a file by its stored bytes, which are not changed, so the set is one uint8 array.
Without it a file is what it declares, and one that differs from the first raises at `read`, the error giving the
value range and the smoothness of that file under both readings, which is what tells a mislabel from signed data.

`open_array` reads the first file's header only. `read` reads the files of the planes it is asked for, and of each
the strips or tiles that the rows and columns asked for lie in.
"""
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

INT8_AS = ("uint8",)
EVIDENCE_ROWS = 256     # rows of a file that a dtype mismatch's error measures under both readings


class _Tiff:
    """One file, open: its single page, and the handle its strips or tiles are read from."""

    def __init__(self, io: IO, url: str):
        self.url = url
        self._fh: BinaryIO | None = None
        try:
            try:
                self._tif = self._parse(io.open(url))
            except NeedsFetch:      # a deflated member, or a server without Range: stage the whole file
                self.close()
                self._tif = self._parse(io.fetch(url).open("rb"))
            series = self._tif.series
            axes = series[0].axes if series else ""
            if len(series) != 1 or axes not in ("YX", "YXS", "SYX"):
                found = [f"{s.axes} {tuple(s.shape)}" for s in series]
                raise ValueError(f"{url}: tifffile finds {found}; this snippet reads files of one single page, "
                                 "grey (YX) or with samples (YXS, SYX), see tiff-zip-member for stacks")
            page = series[0].keyframe
            if page.dtype is None or page.imagedepth != 1:
                raise ValueError(f"{url}: {page.bitspersample} bits per sample in SampleFormat "
                                 f"{page.sampleformat}, depth {page.imagedepth}: not a plane of one numpy dtype")
            self.page = page
            self.ny, self.nx, self.samples = int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel)
            self.declared = np.dtype(page.dtype).newbyteorder("=")      # what the file says its samples are
            self.shape = ((self.samples,) if self.samples > 1 else ()) + (self.ny, self.nx)
            self._separate = self.samples > 1 and page.planarconfig == 2    # one run of pieces per sample
            if page.is_tiled:
                self._th, self._tw = int(page.tilelength), int(page.tilewidth)
            else:
                self._th, self._tw = min(int(page.rowsperstrip), self.ny), self.nx
            self._down, self._across = -(-self.ny // self._th), -(-self.nx // self._tw)
            pieces = (self.samples if self._separate else 1) * self._down * self._across
            if len(page.dataoffsets) != pieces or len(page.databytecounts) != pieces:
                raise ValueError(f"{url}: {len(page.dataoffsets)} strips or tiles where a {self.ny}x{self.nx} "
                                 f"page of {self.samples} sample(s) in {self._th}x{self._tw} pieces has {pieces}")
        except BaseException:
            self.close()
            raise

    def _parse(self, fh: BinaryIO) -> tifffile.TiffFile:
        self._fh = fh
        try:
            return tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            fh.seek(0)
            raise ValueError(f"{self.url}: not a TIFF file ({e}): its first bytes are {fh.read(8)!r}") from None

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def box(self, y0: int, y1: int, x0: int, x1: int, samples: list[int]) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 as (len(samples), y1 - y0, x1 - x0) in the declared dtype, decoded
        from the strips or tiles that overlap them; one the file leaves out (byte count 0) stays 0."""
        out = np.zeros((len(samples), y1 - y0, x1 - x0), self.declared)
        if out.size == 0:
            return out
        page, fh = self.page, self._fh
        offsets, counts = page.dataoffsets, page.databytecounts
        for run in (samples if self._separate else [0]):
            for ty in range(y0 // self._th, (y1 - 1) // self._th + 1):
                for tx in range(x0 // self._tw, (x1 - 1) // self._tw + 1):
                    i = (run * self._down + ty) * self._across + tx
                    if counts[i] == 0 or offsets[i] == 0:
                        continue
                    fh.seek(offsets[i])
                    data = fh.read(counts[i])
                    if len(data) != counts[i]:
                        raise ValueError(f"{self.url}: the file ends inside a strip or tile "
                                         f"({counts[i]} bytes at {offsets[i]})")
                    piece, (_, _, py, px, _), (_, h, w, _) = page.decode(data, i, jpegtables=page.jpegtables)
                    if piece is None:
                        continue
                    piece = np.asarray(piece).reshape(h, w, -1)     # (rows, columns, samples in this piece)
                    ys, xs = slice(max(y0, py), min(y1, py + h)), slice(max(x0, px), min(x1, px + w))
                    part = piece[ys.start - py:ys.stop - py, xs.start - px:xs.stop - px]
                    to = (slice(ys.start - y0, ys.stop - y0), slice(xs.start - x0, xs.stop - x0))
                    if self._separate:
                        out[(samples.index(run), *to)] = part[:, :, 0]
                    else:
                        out[(slice(None), *to)] = np.moveaxis(part[:, :, samples], 2, 0)
        return out


def _bounds(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The run lo..hi of 0..n-1 that `sel` touches, and `sel` as an index into that run."""
    if not isinstance(sel, slice):
        i = range(n)[sel]       # IndexError when out of range, like numpy
        return i, i + 1, 0
    picked = range(n)[sel]
    if len(picked) == 0:
        return 0, 0, slice(0, 0)
    lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
    stop = picked[-1] - lo + picked.step
    return lo, hi, slice(picked[0] - lo, stop if stop >= 0 else None, picked.step)


def _steps(a: np.ndarray) -> str:
    """How rough `a` (samples, rows, columns) is along a row: a photograph is smooth, and one read with the
    wrong sign jumps by about 256 wherever it crosses the middle of its range."""
    step = np.abs(np.diff(a.astype(np.int16), axis=2))
    if step.size == 0:
        return f"{int(a.min())}..{int(a.max())}"
    return (f"{int(a.min())}..{int(a.max())}, mean step {step.mean():.2f}, "
            f"{100 * float((step > 127).mean()):.2f}% of steps over 127")


class _Tiles:
    def __init__(self, io: IO, urls: list[str], int8_as: str | None):
        self._io, self._urls, self._int8_as = io, urls, int8_as
        self._open: tuple[int, _Tiff] | None = None     # the last file read stays open: c planes come one by one
        first = self._file(0)
        self._plane_shape, self._declared = first.shape, first.declared
        self.dtype = self._presented(first.declared)
        self.axes = ("z" if len(urls) > 1 else "") + ("cyx" if len(first.shape) == 3 else "yx")
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + first.shape
        self.access = "plane"           # one file per z plane; a deflated member is fetched whole for any region
        self.voxel_size_nm = None       # a plain TIFF's resolution tags describe print size

    def _presented(self, declared: np.dtype) -> np.dtype:
        return np.dtype(np.uint8) if self._int8_as == "uint8" and declared == np.int8 else declared

    def _file(self, k: int) -> _Tiff:
        if self._open is not None and self._open[0] == k:
            return self._open[1]
        if self._open is not None:
            self._open[1].close()
            self._open = None
        self._open = (k, _Tiff(self._io, self._urls[k]))
        return self._open[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel], region)     # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._urls))[sel]]
        if not planes:
            idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region of file k, as (c, y, x) or (y, x) less the axes the region gives an index for."""
        f = self._file(k)
        if f.shape != self._plane_shape or self._presented(f.declared) != self.dtype:
            raise ValueError(self._differs(k, f))
        y0, y1, ysel = _bounds(region.get("y", slice(None)), f.ny)
        x0, x1, xsel = _bounds(region.get("x", slice(None)), f.nx)
        csel: int | slice = region.get("c", slice(None)) if f.samples > 1 else 0
        picked = range(f.samples)[csel]
        box = f.box(y0, y1, x0, x1, [picked] if isinstance(picked, int) else list(picked))
        if self._presented(f.declared) != f.declared:
            box = box.view(np.uint8)        # the stored bytes, unchanged: a declared -1 is 255
        return box[(0 if isinstance(picked, int) else slice(None), ysel, xsel)]

    def _differs(self, k: int, f: _Tiff) -> str:
        url, first = self._urls[k], self._urls[0]
        if f.shape != self._plane_shape:
            return (f"{url}: {f.declared} {f.shape} differs in shape from the first file's {self._declared} "
                    f"{self._plane_shape} ((c,) y, x); all files of one array must agree, bind the files of "
                    "another shape as another array (several globs select a range of numbered names)")
        mixed = {f.declared, self._declared} == {np.dtype(np.int8), np.dtype(np.uint8)}
        if not mixed:
            return (f"{url}: declares {f.declared} samples and the first file {first} {self._declared}; all "
                    "files of one array must agree, bind the others as another array (params.int8_as reads "
                    "int8 files among uint8 ones, no other pair)")
        signed = k if f.declared == np.int8 else 0      # the file whose tag is in question
        g = self._file(signed)
        mid = g.ny // 2
        rows = g.box(max(0, mid - EVIDENCE_ROWS // 2), min(g.ny, mid + EVIDENCE_ROWS // 2), 0, g.nx,
                     list(range(g.samples)))
        # what the choice needs comes first: `harness describe` keeps 300 characters of an error
        return (f"{_short(url)}: declares {f.declared}, first file {self._declared}. params.int8_as: one of "
                f"{INT8_AS} reads int8 files by their stored bytes. {rows.shape[1]} rows of "
                f"{'it' if signed == k else 'the first'} as uint8: {_steps(rows.view(np.uint8))}; as int8: "
                f"{_steps(rows)}. A step is the difference between neighbours in a row. An unsigned image "
                "tagged as signed (TIFF SampleFormat 2 with 8 bits) wraps between 127 and -128 when it is read "
                "as declared: the int8 reading then has the larger mean step and more steps over 127; for truly "
                "signed samples it is the reverse, and the int8 files are then bound as another array. Both "
                f"files are {f.shape}: {url} and the first file {first}")


def _short(url: str) -> str:
    """A url without what leads to its file or zip: `c.zip::dir/a.tif` for `https://host/path/c.zip::dir/a.tif`."""
    container, sep, member = url.partition("::")
    return container.rstrip("/").rsplit("/", 1)[-1] + sep + member


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the binding names no url")
    if len(set(out)) != len(out):
        seen: set[str] = set()
        twice = sorted({u for u in out if u in seen or seen.add(u)})
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} file(s) twice, e.g. {twice[:3]}")
    return out


def open_array(src: Source, io: IO) -> Array:
    int8_as = src.params.get("int8_as")
    if int8_as is not None and int8_as not in INT8_AS:
        raise ValueError(f"params.int8_as must be one of {INT8_AS}, got {int8_as!r}")
    return _Tiles(io, _expand(src.urls, io), int8_as)
