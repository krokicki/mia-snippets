"""One ImageJ hyperstack TIFF, from a zip member or a plain URL, at one index of its T axis (`repeat`), for a
record that has no time.

ImageJ has three stack axes, channels, slices and frames, and a file that needs a fourth kind of axis borrows
one: a stack that was acquired several times over is saved with the repeats as frames. Such a file states T,
the record states a 3D stack, and the label is one z stack for all repeats. This reader presents one repeat:
a TZCYX file as zcyx, a TZYX file as zyx, a TCYX file as cyx, each T index its own array, so a label without T
pairs with every one of them. A file without a T axis longer than 1 (the label, a ZCYX stack) is presented as
it is, in the file's order of axes.

The pages of the file count its axes in the order the ImageJ header states, the last one fastest (page
(t * slices + z) * channels + c), as tifffile resolves it in `series`. A read takes, of each page under its
box, only the rows the box covers when the page is stored raw, only the strips that hold them when it is
compressed in strips, and no page of another T index. A deflated zip member cannot be read in part and is
fetched whole, once for all the arrays that name it."""
from __future__ import annotations

import operator
import threading
import weakref

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-imagej-hyperstack-repeat-zip-member-i1705"
STATED = {"T": "t", "Z": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}    # the tifffile letters that name an axis
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 33007, 34892)     # compressions whose strips are not decoded from their own bytes alone
COUNTS = ("images", "frames", "slices", "channels")     # what an ImageJ header says about its pages


def _span(key: int | slice, n: int, axis: str) -> tuple[int, int, slice]:
    """The indices lo..hi-1 that `key` needs of an axis of n, and `key` as a slice of those (an index as the
    slice of length 1 that holds it)."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
        stop = idx.stop - lo
        return lo, hi, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"{axis} index {key} is out of range for an axis of {n}")
    return i, i + 1, slice(0, 1)


def _within(lo: int, hi: int, key: slice) -> slice:
    """`key`, a slice of the indices lo..hi-1, as a slice of the whole axis."""
    idx = range(lo, hi)[key]
    return slice(idx.start, idx.stop if idx.stop >= 0 else None, idx.step)


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame, key: tifffile.TiffPage) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    if key.is_tiled or key.dtype is None or key.imagedepth != 1 or key.compression in JPEG:
        return None
    if key.samplesperpixel != 1 and key.planarconfig != 1:
        return None
    if key.shape[0] != key.imagelength or len(key.shape) != (2 if key.samplesperpixel == 1 else 3):
        return None
    rps = min(int(key.rowsperstrip), key.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-key.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


class _File:
    """One opened hyperstack: what its header states and the rows of its pages. The arrays that name the same
    url (the repeats of one file) share it, so the file is opened once and holds one handle."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url     # `io` is kept so that its identity, the key in _OPEN, stays this one's
        self._lock = threading.Lock()   # one page at a time: looking a page up moves the file's position
        try:
            self.tif, self.ranged = tifffile.TiffFile(io.open(url)), True
        except NeedsFetch:      # a deflated zip member: it cannot be read in part, and is staged whole, once
            self.tif, self.ranged = tifffile.TiffFile(io.fetch(url)), False
        tif = self.tif
        every = tif.series
        if not every:
            raise ValueError(f"{url}: tifffile finds no image series in the file")
        s = self.series = every[0]
        key = s.keyframe
        self.shape = tuple(int(v) for v in s.shape)
        self.letters = str(s.axes)
        self.page_shape = tuple(int(v) for v in key.shape)
        self.native = np.dtype(s.dtype).newbyteorder("=")              # as tifffile decodes a page
        self._disk = np.dtype(s.dtype).newbyteorder(tif.byteorder)     # as a page stored raw lies in the file
        meta = tif.imagej_metadata if tif.is_imagej else None
        header = ", ".join(f"{k}={meta[k]}" for k in COUNTS if k in meta) if meta else ""
        self.has = (f"{'an ImageJ' if meta else 'a ' + (s.kind or 'plain')} TIFF, tifffile axes {self.letters!r} "
                    f"{self.shape}, {self.native.name}" + (f" (ImageJ header: {header})" if header else ""))
        if not meta:
            raise ValueError(f"{url}: the file is {self.has}, with no ImageJ header: {NAME} reads ImageJ "
                             "hyperstacks, whose header states what their pages are")
        if len(every) > 1:
            listed = "; ".join(f"{i}: {e.kind or 'pages'} axes {e.axes!r} {tuple(e.shape)} {e.dtype}"
                               for i, e in enumerate(every))
            raise ValueError(f"{url}: the file holds {len(every)} series ({listed}); {NAME} reads a file that "
                             "is one hyperstack")
        n = len(self.shape) - len(self.page_shape)
        if n < 0 or not self.page_shape or self.shape[n:] != self.page_shape or len(self.letters) != len(self.shape):
            raise ValueError(f"{url}: {self.has} does not end in the shape of its pages {self.page_shape}; "
                             f"{NAME} reads a stack whose pages are its last axes")
        self.outer = self.shape[:n]                                     # the axes that count pages
        # tifffile presents a file that is cut short as the pages it finds; what the header states is checked
        images, pages = meta.get("images"), int(np.prod(self.outer, dtype=np.int64))
        if isinstance(images, int) and images > 1 and images != pages:
            raise ValueError(f"{url}: the ImageJ header states {images} images and the file gives {self.has}, "
                             f"of {pages} page(s): it is cut short, or the header is not this file's; {NAME} "
                             "does not present part of a stack")
        self._final = bool(key.is_final and not key.is_tiled)    # stored raw, row after row; byte order aside
        self._slab = int(np.prod(self.page_shape[1:], dtype=np.int64)) * self._disk.itemsize    # bytes of a row
        self._start: int | None = None      # where the first page begins when the file has one IFD for all pages
        if s.is_truncated:                  # an ImageJ stack over 4 GB: the pages follow each other without IFDs
            length = tif.filehandle.size
            start = s.dataoffset
            if start is None or not self._final or start + pages * self.page_shape[0] * self._slab > length:
                raise ValueError(f"{url}: {self.has}, stored behind one IFD, but not as {pages} pages stored raw "
                                 f"one after the other within the file's {length} bytes; {NAME} cannot find "
                                 "its pages")
            self._start = int(start)
        rows = _strips(key, key)
        by_rows = self._final or (rows is not None and rows < self.page_shape[0])
        self.access = "file" if not self.ranged else "chunk" if by_rows else "plane"
        self.stated = self._stated()

    def __del__(self) -> None:      # the harness never closes arrays; the handle goes with the last array
        if hasattr(self, "tif"):
            self.tif.close()

    def _stated(self) -> dict[str, float]:
        """The length of a voxel in nm along Z, Y and X, where the ImageJ header states it: its unit with
        spacing (z) and the X/YResolution tags. A header without a unit that is a length states none."""
        meta, out = self.tif.imagej_metadata or {}, {}
        try:
            if meta.get("unit") not in NM:
                return {}
            scale, tags = NM[meta["unit"]], self.series.keyframe.tags
            for letter, tag in (("Y", "YResolution"), ("X", "XResolution")):
                num, den = tags[tag].value if tag in tags else (0, 0)
                if num and den:
                    out[letter] = den / num * scale
            spacing = meta.get("spacing")
            if isinstance(spacing, (int, float)) and not isinstance(spacing, bool):
                out["Z"] = float(spacing) * scale
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            return {}               # a header that is not what its format says: no size is taken from it
        return {k: v for k, v in out.items() if 0 < v < float("inf")}

    def rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page k of the stack along the page's first axis, whole in the others, in the
        native byte order: the rows' own bytes when the page is stored raw as one run, else decoded from the
        strips that hold them, else cut from the whole page as tifffile decodes it."""
        if hi <= lo:
            return np.empty((0,) + self.page_shape[1:], self.native)
        at = f"{self.url}: page {k} of the stack"
        with self._lock:
            fh = self.tif.filehandle
            page = None if self._start is not None else self._page(k, at)
            start = self._start + k * self.page_shape[0] * self._slab if page is None else self._run(page)
            if start is not None:
                count = (hi - lo) * self._slab
                fh.seek(start + lo * self._slab)
                data = fh.read(count)
                if len(data) != count:
                    raise OSError(f"{at} ends after {len(data)} of the {count} bytes of rows {lo}..{hi - 1}")
                got = np.frombuffer(data, self._disk).reshape((hi - lo,) + self.page_shape[1:])
                return got.astype(self.native, copy=False)
            rps = _strips(page, self.series.keyframe)
            if rps is None:
                whole = np.asarray(page.asarray())
                if whole.shape != self.page_shape:
                    raise ValueError(f"{at} decodes to {whole.shape}, not the {self.page_shape} of the stack")
                return whole[lo:hi]
            key = page.keyframe
            height, parts = self.page_shape[0], []
            for i in range(lo // rps, (hi - 1) // rps + 1):
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
                if len(data) != page.databytecounts[i]:
                    raise OSError(f"{at}, strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
                segment, _, shape = key.decode(data, i)
                rows = min(rps, height - i * rps)
                if segment is None or shape[1] != rows:
                    raise ValueError(f"{at}, strip {i} decodes to {shape[1]} rows, not its {rows}")
                parts.append(np.asarray(segment).reshape((rows,) + self.page_shape[1:]))
            first = lo // rps * rps
            return np.concatenate(parts)[lo - first:hi - first]

    def _page(self, k: int, at: str) -> tifffile.TiffPage | tifffile.TiffFrame:
        """Page k of the stack, which must be a page of this file with the stack's size and type."""
        try:
            page = self.series.pages[k]
        except IndexError:
            page = None
        if page is None:
            raise ValueError(f"{at}: the file has no such page: it states {self.letters!r} {self.shape} and "
                             "holds fewer pages")
        if page.parent is not self.tif:
            raise ValueError(f"{at} is in another file ({page.parent.filename!r}), which {NAME}, a reader of "
                             "one file, does not join")
        if tuple(page.shape) != self.page_shape or page.dtype != self.series.dtype:
            raise ValueError(f"{at} is {tuple(page.shape)} {page.dtype}, not the {self.page_shape} "
                             f"{self.native.name} of the stack")
        return page

    def _run(self, page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
        """Where the page's pixels begin in the file when they lie there as one run stored raw, rows of the
        page's first axis one after the other; else None. Byte order aside."""
        if not self._final:
            return None
        offsets, counts = page.dataoffsets, page.databytecounts       # this page's own, not its keyframe's
        if not offsets or len(offsets) != len(counts) or sum(counts) != self.page_shape[0] * self._slab:
            return None
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
            return None
        return int(offsets[0])


_OPEN: weakref.WeakValueDictionary[tuple[int, str], _File] = weakref.WeakValueDictionary()   # by (id(io), url)
_OPENING = threading.Lock()


def _file(io: IO, url: str) -> _File:
    """The opened file of `url` in this job: the one an earlier array of the same url opened, while such an
    array lives, else a new one."""
    with _OPENING:
        found = _OPEN.get((id(io), url))
        if found is None:
            found = _OPEN[(id(io), url)] = _File(io, url)
        return found


class _Repeat:
    """One T index of a hyperstack, or the whole of a file that has no T axis longer than 1."""

    def __init__(self, f: _File, repeat: int | None):
        self._f, url = f, f.url
        keep = [i for i, (a, n) in enumerate(zip(f.letters, f.shape)) if n > 1 or a in "YX"]
        names = [STATED.get(f.letters[i], "?") for i in keep]
        if "?" in names or len(set(names)) != len(names) or not {"y", "x"} <= set(names):
            offers = ", ".join(f"{f.letters[i]}={f.shape[i]}" for i in keep)
            raise ValueError(f"{url}: the file is {f.has}: its axes longer than 1 ({offers}) are not each one "
                             f"of T, Z, C (or samples), Y, X once, so {NAME} cannot say what they are")
        self._name = dict(zip(keep, names))                 # index of a series axis -> the letter it is read by
        self._t = next((i for i in keep if self._name[i] == "t"), None)
        rest = [i for i in keep if i != self._t]
        axes = "".join(self._name[i] for i in rest)
        shape = tuple(f.shape[i] for i in rest)
        if self._t is None:
            if repeat is not None:
                raise ValueError(f"{url}: params.repeat {repeat!r} does not fit the file, which is {f.has}: it "
                                 f"has no T axis longer than 1, so there is no repeat to choose; leave "
                                 f"params.repeat out and the file is presented whole as {axes} {shape}")
        else:
            n = f.shape[self._t]
            offers = (f"its T axis has {n} entries and {NAME} presents one of them as {axes} {shape}: "
                      f"params.repeat is the 0-based T index, one of 0..{n - 1} (with a reason in the binding); "
                      "each index is its own array, and a label without T pairs with every one of them. This "
                      "is for a record without time, whose T counts repeats of one stack; a record whose T "
                      "is time needs a reader that presents the series whole")
            if repeat is None:
                raise ValueError(f"{url}: the file is {f.has}: {offers}")
            if isinstance(repeat, bool) or not isinstance(repeat, int) or not 0 <= repeat < n:
                raise ValueError(f"{url}: params.repeat {repeat!r} does not fit the file, which is {f.has}: "
                                 f"{offers}")
        self._repeat = repeat
        self.axes, self.shape, self.dtype, self.access = axes, shape, f.native, f.access
        size = {a: f.stated[f.letters[i]] for i, a in self._name.items() if a in "zyx" and f.letters[i] in f.stated}
        self.voxel_size_nm = {a: size[a] for a in "zyx" if a in size} or None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        f = self._f
        if set(region) - set(self.axes):
            raise ValueError(f"{f.url}: region {sorted(region)} names axes the array ({self.axes}) does not "
                             "have")
        spans: list[tuple[int, int, slice]] = []
        index: list[int | slice] = []                       # what is left of each axis of the stack at the end
        for i, n in enumerate(f.shape):
            if i == self._t:                                # the one T index of this array
                spans.append((self._repeat, self._repeat + 1, slice(0, 1)))
                index.append(0)
            elif i not in self._name:                       # an axis of length 1 that the array does not have
                spans.append((0, 1, slice(0, 1)))
                index.append(0)
            else:
                key = region.get(self._name[i], slice(None))
                spans.append(_span(key, n, self._name[i]))
                index.append(slice(None) if isinstance(key, slice) else 0)
        n = len(f.outer)
        numbers = np.arange(int(np.prod(f.outer, dtype=np.int64))).reshape(f.outer)
        for i, (lo, hi, key) in enumerate(spans[:n]):       # the pages under the box, by their place in the stack
            numbers = np.take(numbers, np.arange(lo, hi)[key], axis=i)
        lo, hi, first = spans[n]                            # of a page: the rows the box covers, the rest whole
        inner = (first, *(_within(*span) for span in spans[n + 1:]))
        cut = np.broadcast_to(np.empty((), bool), (hi - lo,) + f.page_shape[1:])[inner].shape
        out = np.empty((numbers.size,) + cut, self.dtype)
        for j, k in enumerate(np.ravel(numbers)):
            out[j] = f.rows(int(k), lo, hi)[inner]
        return out.reshape(numbers.shape + cut)[tuple(index)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls; each file, and each repeat of it, "
                         "is its own array")
    return _Repeat(_file(io, src.urls[0]), src.params.get("repeat"))
