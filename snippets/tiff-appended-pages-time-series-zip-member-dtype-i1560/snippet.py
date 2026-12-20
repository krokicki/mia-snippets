"""One plain multi-page grey TIFF, a zip member or a plain URL, whose pages are the frames of one time-lapse,
presented whole as ONE array with a t axis (tyx): frame i is the i-th page of the file, the i-th IFD of its
chain.

Written for TIFFs that a program wrote a page at a time (MATLAB's imwrite with WriteMode append): each page is
its strips, LZW compressed, followed by its own IFD, so the IFDs lie between the pages from one end of the file
to the other and the file says nowhere how many there are. Finding the pages means following the chain through
the whole file. Read by range that is a request per page, each for a block that holds 462 bytes of directory
(439 requests and more than half the bytes of a 764 MB file, against 92 for all of it), so the file is taken
whole, once, and `access` is "file".

The chain is followed here, IFD by IFD, and never left early: an IFD that lies outside the file, a chain that
comes back on itself, a page that differs from the first in size, sample type or compression, and a page
count tifffile does not agree with all raise. The number of frames is the number of IFDs.

A label has to be of an integer type, and such files hold track ids as float32. `dtype: uint8 | uint16 |
uint32` returns the same numbers in that type: every value of the strips a read decodes is compared with its
converted value, and one that is not whole, is negative, NaN or infinite, or does not fit the type raises. No
value is rounded, clipped or wrapped.

A read decodes the strips that hold the rows it asks for, of the one frame it names, and nothing else."""
from __future__ import annotations

import operator
import re
import struct
import threading
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-appended-pages-time-series-zip-member-dtype-i1560"
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
GLOB = "*?["
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
# the tags that say what a page is: one value each, compared between the pages
WIDTH, LENGTH, BITS, COMPRESSION, SAMPLES, FORMAT, SUBFILE = 256, 257, 258, 259, 277, 339, 254
SIGNATURE = {WIDTH: "width", LENGTH: "height", BITS: "bits per sample", COMPRESSION: "compression",
             SAMPLES: "samples per pixel", FORMAT: "sample format", SUBFILE: "subfile type"}
DEFAULT = {BITS: 1, COMPRESSION: 1, SAMPLES: 1, FORMAT: 1, SUBFILE: 0}
INLINE = {1: "B", 3: "H", 4: "I", 16: "Q"}    # the TIFF types a page's size and sample type are written in


def _ifds(path: Path, what: str) -> list[dict[int, int]]:
    """The file's chain of IFDs from its header to the IFD that names no next one: per IFD the tags of
    SIGNATURE (the first value of each) and its offset under key 0. Raises where the chain cannot be followed
    to its end, so a file is never presented with fewer pages than it has."""
    out: list[dict[int, int]] = []
    seen: set[int] = set()
    with open(path, "rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(16)
        bo = {b"II": "<", b"MM": ">"}.get(head[:2])
        magic = struct.unpack(bo + "H", head[2:4])[0] if bo and len(head) >= 8 else 0
        if magic == 42:
            count, entry, ptr, off = "H", 12, "I", struct.unpack(bo + "I", head[4:8])[0]
        elif magic == 43 and len(head) == 16:
            count, entry, ptr, off = "Q", 20, "Q", struct.unpack(bo + "Q", head[8:16])[0]
        else:
            raise ValueError(f"{what} is not a TIFF: its {size} bytes begin with {head[:8]!r}")
        nc, np_ = struct.calcsize(count), struct.calcsize(ptr)
        while off:
            k = len(out)
            if off in seen:
                raise ValueError(f"{what}: the IFD chain comes back to offset {off} after {k} pages; {NAME} "
                                 "cannot say how many pages the file has")
            seen.add(off)
            fh.seek(off)
            raw = fh.read(nc)
            n = struct.unpack(bo + count, raw)[0] if len(raw) == nc else 0
            body = fh.read(n * entry + np_)
            if not n or len(body) != n * entry + np_:
                raise ValueError(f"{what}: IFD {k} at offset {off} does not lie within the file's {size} bytes "
                                 f"({k} pages were found before it); the file is cut short or not the TIFF its "
                                 "header says")
            tags = {0: off}
            for i in range(n):
                tag, typ = struct.unpack(bo + "HH", body[i * entry:i * entry + 4])
                if tag in SIGNATURE and typ in INLINE:      # one value, or the first of several, lies in the entry
                    value = body[i * entry + 4 + np_:i * entry + entry]
                    number = struct.unpack(bo + ptr, body[i * entry + 4:i * entry + 4 + np_])[0]
                    width = struct.calcsize(INLINE[typ])
                    if number * width > len(value):     # the values lie elsewhere: bits per sample of a colour page
                        at = struct.unpack(bo + ptr, value)[0]
                        fh.seek(at)
                        value = fh.read(width)
                    if len(value) >= width:
                        tags[tag] = struct.unpack(bo + INLINE[typ], value[:width])[0]
            out.append(tags)
            off = struct.unpack(bo + ptr, body[n * entry:])[0]
    if not out:
        raise ValueError(f"{what}: a TIFF header with no IFD, so no page")
    return out


def _rows_of(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those rows."""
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
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


class _Movie:
    axes = "tyx"
    access = "file"             # the file is staged whole: its IFDs lie between its pages (module docstring)
    voxel_size_nm = None        # a plain TIFF's resolution tags are a print size, and these files have none

    def __init__(self, path: Path, url: str, dtype: str | None):
        self._url, self._lock = url, threading.Lock()
        ifds = _ifds(path, url)
        self._offsets = [d[0] for d in ifds]
        first = {tag: ifds[0].get(tag, DEFAULT.get(tag)) for tag in SIGNATURE}
        for k, d in enumerate(ifds):
            differs = [f"{SIGNATURE[tag]} {d.get(tag, DEFAULT.get(tag))} (page 0: {first[tag]})"
                       for tag in SIGNATURE if d.get(tag, DEFAULT.get(tag)) != first[tag]]
            if differs:
                raise ValueError(f"{url}: page {k} of {len(ifds)} is not a frame like page 0: {', '.join(differs)}"
                                 f". {NAME} presents a file whose pages are all frames of one size and type")
        self.tif = tifffile.TiffFile(path)
        self.tif.pages.useframes = False        # every page is read from its own IFD
        key = self.tif.pages[0]
        n, pages = len(ifds), len(self.tif.pages)
        has = (f"{n} pages of {first[LENGTH]} x {first[WIDTH]}, {first[SAMPLES]} sample(s) per pixel, "
               f"{key.dtype}, compression {key.compression.name}")
        if pages != n:
            raise ValueError(f"{url}: the IFD chain has {n} pages and tifffile finds {pages}; {NAME} does not "
                             "present a file whose page count it cannot establish")
        if first[SAMPLES] != 1 or first[SUBFILE] & 1 or key.dtype is None or tuple(key.shape) != (
                first[LENGTH], first[WIDTH]):
            raise ValueError(f"{url}: {has}, page shape {tuple(key.shape)} axes {key.axes!r}: not full-size grey "
                             f"pages. {NAME} reads single-sample pages, each a frame")
        self._check_layout(has, n)
        self._page_shape = (int(first[LENGTH]), int(first[WIDTH]))
        self._native = np.dtype(key.dtype).newbyteorder("=")
        self.shape = (n,) + self._page_shape
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            raise ValueError(f"{url}: params.dtype {dtype!r} is not one of {', '.join(DTYPES)}; the file has "
                             f"{has}. Leave params.dtype out to get the values as stored")
        if dtype is not None and self._native.kind not in "buif":
            raise ValueError(f"{url}: params.dtype {dtype} is set, but the file has {has}, which are not real "
                             "numbers; leave params.dtype out to get the values as stored")
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if self._convert else self._native

    def _check_layout(self, has: str, n: int) -> None:
        """Raises for a file that states a layout of its own in which the pages are not simply frames: an
        ImageJ hyperstack with channels or slices, an OME-TIFF, a shaped file of more than [frames, y, x]."""
        series = self.tif.series
        s = series[0] if series else None
        lead = [(a, int(n)) for a, n in zip(s.axes[:-2], s.shape[:-2]) if n > 1] if s is not None else []
        plain = (len(series) == 1 and len(lead) <= 1 and all(a in "TIQ" for a, _ in lead)
                 and (lead[0][1] if lead else 1) == n)
        if not plain:
            listed = "; ".join(f"series {i}: {x.kind} axes {x.axes!r} shape {tuple(x.shape)} {x.dtype}"
                               for i, x in enumerate(series[:20]))
            raise ValueError(f"{self._url}: {has}, but the file states a layout in which its pages are not "
                             f"simply the frames of one movie ({listed or 'no series'}). {NAME} reads a "
                             "multi-page TIFF whose pages are frames (tifffile axes IYX, QYX or TYX); a file "
                             "with channels or planes needs a reader of its layout")

    def __del__(self) -> None:      # the harness never closes arrays; the staged file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        t, y, x = (region.get(a, slice(None)) for a in self.axes)
        lo, hi, rows = _rows_of(y, self._page_shape[0])
        if isinstance(t, slice):        # the harness asks for one frame a read; a range is its frames, stacked
            frames = [self._frame(k, lo, hi)[rows][..., x] for k in range(self.shape[0])[t]]
            empty = np.empty((0,) + np.empty(self._page_shape, bool)[y][..., x].shape, self.dtype)
            return np.stack(frames) if frames else empty
        k = operator.index(t)
        k += self.shape[0] if k < 0 else 0
        if not 0 <= k < self.shape[0]:
            raise IndexError(f"{self._url}: t {t} is not a frame of the file, which has {self.shape[0]} (0.."
                             f"{self.shape[0] - 1})")
        return np.array(self._frame(k, lo, hi)[rows][..., x], dtype=self.dtype)     # a copy, native byte order

    def _frame(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of frame k, whole in x, in the array's dtype: decoded from the strips that hold them
        where the page's strips are runs of whole rows, else cut from the page decoded whole. Every value
        decoded is checked (`_same`), not only those of the rows asked for."""
        if hi <= lo:
            return np.empty((0, self._page_shape[1]), self.dtype)
        with self._lock:        # one handle: a page's IFD and its strips are read by seeking it
            page = self.tif.pages[k]
            if page.offset != self._offsets[k] or tuple(page.shape) != self._page_shape:
                raise ValueError(f"{self._url}: page {k} at offset {page.offset} with shape {tuple(page.shape)} "
                                 f"is not IFD {k} of the chain (offset {self._offsets[k]}, {self._page_shape})")
            rps = _strips(page)
            if rps is None:
                return self._same(np.asarray(page.asarray()).reshape(self._page_shape), k)[lo:hi]
            first, last = lo // rps, (hi - 1) // rps
            fh, parts = self.tif.filehandle, []
            for i in range(first, last + 1):
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
                if len(data) != page.databytecounts[i]:
                    raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} "
                                  "bytes read")
                segment, _, shape = page.decode(data, i)
                n = min(rps, self._page_shape[0] - i * rps)
                if segment is None or shape[1] != n:
                    raise ValueError(f"{self._url}: page {k} strip {i} decodes to "
                                     f"{None if segment is None else shape[1]} rows, not its {n}")
                parts.append(np.asarray(segment).reshape(n, self._page_shape[1]))
        return self._same(np.concatenate(parts), k)[lo - first * rps:hi - first * rps]

    def _same(self, a: np.ndarray, k: int) -> np.ndarray:
        """`a`, values of page k as stored, in the array's dtype. With params.dtype, raises ValueError unless
        every value is the same number after the conversion: whole, not negative, finite and within the type."""
        if not self._convert:
            return a
        with np.errstate(invalid="ignore", over="ignore"):      # a NaN or a number outside the type: caught below
            out = a.astype(self.dtype)
        if np.array_equal(out, a):
            return out
        a = a.astype(a.dtype.newbyteorder("="))
        finite = a[np.isfinite(a)]
        whole = finite.size == a.size and bool(np.all(finite == np.trunc(finite)))
        lo, hi = (finite.min().item(), finite.max().item()) if finite.size else (0, 0)   # Python numbers: exact
        has = f"{a.dtype.name} values from {lo} to {hi}" if finite.size else f"{a.dtype.name} values"
        if finite.size != a.size:
            has += f", {a.size - finite.size} of {a.size} NaN or infinite"
        elif not whole:
            has += f", {int(np.count_nonzero(finite != np.trunc(finite)))} of {a.size} not whole numbers"
        fits = [d for d in DTYPES if whole and finite.size and lo >= 0 and hi <= np.iinfo(d).max]
        advice = (f"the smallest of {', '.join(DTYPES)} that holds them is {fits[0]}" if fits else
                  f"none of {', '.join(DTYPES)} holds them; leave params.dtype out to get them as stored")
        raise ValueError(f"{self._url}: frame {k} has {has} in the rows read, which params.dtype "
                         f"{self.dtype.name} would change; {advice}")


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not
    tiled, one plane, every strip present, and no JPEG (its strips need the page's tables). None for any other
    page, which is decoded whole."""
    if page.is_tiled or page.dtype is None or page.imagedepth != 1 or page.compression in JPEG:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _patterns(names: list[str]) -> str:
    """Names as their patterns, every number written as #, each with its count and one name in full."""
    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(re.sub(r"\d+", "#", name), []).append(name)
    return "; ".join(f"{p!r} ({len(g)} file{'s' * (len(g) > 1)}, e.g. {g[0]})" for p, g in sorted(groups.items()))


def _one_url(src: Source, io: IO) -> str:
    """The one file the binding names. Several urls or a glob raise with every file they stand for, and a zip
    member the zip does not hold with the TIFFs it does: each file is an array of its own."""
    urls = [u for url in src.urls for u in (io.expand(url) if any(ch in url.partition("::")[2] for ch in GLOB)
                                            else [url])]
    if len(urls) != 1 or urls != list(src.urls):
        raise ValueError(f"{NAME} reads one file per array, and the binding's urls stand for {len(urls)}: "
                         f"{', '.join(urls[:200])}{' ...' if len(urls) > 200 else ''}. Each time-lapse is a "
                         "series of its own, with its own number of frames: bind each file as its own raw (and "
                         "its mask as its own label, pairs_with that raw), one url each, named in full")
    url = urls[0]
    container, _, member = url.partition("::")
    if member:
        names = [n for n in io.list(container) if not n.endswith("/")]
        if member not in names:
            tiffs = [n for n in names if n.lower().endswith((".tif", ".tiff"))]
            raise ValueError(f"{container} has no member {member!r}. Its {len(tiffs)} TIFF members (of "
                             f"{len(names)} files), numbers written as #: {_patterns(tiffs) or 'none'}")
    return url


def open_array(src: Source, io: IO) -> Array:
    url = _one_url(src, io)
    return _Movie(io.fetch(url), url, src.params.get("dtype"))
