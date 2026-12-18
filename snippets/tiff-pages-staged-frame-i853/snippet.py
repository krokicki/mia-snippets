"""One frame of a multi-page TIFF movie from a plain URL or a zip member, staged whole with `io.fetch` and read
from the local copy: every page of the file is one frame, in file order, and `params.t` chooses the one presented.

A plain multi-page TIFF has no table of its pages: each IFD points at the next and they lie between the pages'
data, so a reader that opens the URL with `io.open` walks the chain by range requests before it knows how many
pages there are, one request for nearly every 1 MiB block of the file. On a host that limits requests per minute
(zenodo.org answers most of them 429) a 720 MB movie of 1500 pages did not open in 40 minutes. This snippet asks
for the file once, whole (8 MiB pieces, the harness's transport retrying each), and walks the IFDs on disk.

An Array has no time axis, so a movie is presented one frame per bound array: the array is the page's own axes
(yx; yxc for pages with samples) and the number of frames is the number of pages the file has, never what a
description or a file name states. tiff-pages-staged-i383 stages a file the same way and presents its pages as z
planes; which of the two a plain file needs is the binding's statement, since such a file does not say."""
from __future__ import annotations

import operator

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-pages-staged-frame-i853"
AXIS = {"S": "c", "Y": "y", "X": "x"}       # tifffile's letters for a page's own axes -> czyx
FRAMES = "TIQ"                              # tifffile's letters for an axis that can be frames: time, or unnamed
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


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


class _Frame:
    access = "file"         # the file is staged whole before anything is known about it

    def __init__(self, tif: tifffile.TiffFile, url: str, t: int | None):
        self.tif, self._url = tif, url
        pages = tif.pages
        n = len(pages)                          # walks every IFD, on disk
        first = pages[0]
        if first.dtype is None or len(first.shape) not in (2, 3):
            raise ValueError(f"{url}: page 0 has shape {tuple(first.shape)}, axes {first.axes!r}, dtype "
                             f"{first.dtype}; {NAME} reads pages of y x pixels (with samples: y x c)")
        has = f"{n} page(s), page 0 {tuple(first.shape)} {first.axes!r} {first.dtype}"
        _pages_are_frames(tif, url, has)
        kinds: dict[tuple, list[int]] = {}      # (shape, dtype) -> the pages that have it
        for k in range(n):
            kinds.setdefault((tuple(pages[k].shape), str(pages[k].dtype)), []).append(k)
        if len(kinds) > 1:
            listed = "; ".join(f"{len(ks)} page(s) {shape} {dtype} (first: page {ks[0]})"
                               for (shape, dtype), ks in kinds.items())
            raise ValueError(f"{url}: the pages are not frames of one movie: {listed}. {NAME} takes every page of "
                             "the file as a frame and has no param to choose among kinds of page")
        axes = "".join(AXIS.get(a, "?") for a in first.axes)
        if "?" in axes or len(set(axes)) != len(axes):
            raise ValueError(f"{url}: {has}: the page axes do not map to y, x and c (samples)")
        if t is None and n > 1:
            raise ValueError(f"{url}: the file has {has}: every page is one frame and an Array has no time axis; "
                             f"set params.t, the 0-based frame to present (0..{n - 1}, with a reason in the binding)")
        self.t = t or 0
        if not 0 <= self.t < n:
            raise ValueError(f"{url}: params.t {t} is not a frame of the file, which has {has}: t is 0..{n - 1}")
        self.frames = n
        self._page = pages[self.t]
        self.axes = axes
        self.shape = tuple(int(v) for v in first.shape)
        self.dtype = np.dtype(first.dtype).newbyteorder("=")
        self._stored = np.dtype(first.dtype).newbyteorder(tif.byteorder)
        self.voxel_size_nm = _voxel_size(tif)

    def __del__(self) -> None:      # the harness never closes arrays; the staged file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def _rows(self, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the frame along its first axis, whole in the others, in the stored or the native
        byte order."""
        page = self._page
        row = int(np.prod(self.shape[1:])) * self._stored.itemsize
        if (page.is_contiguous and page.is_final and self.axes[0] == "y"       # uncompressed strips in one run,
                and sum(page.databytecounts) == self.shape[0] * row):           # rows first, stored as they read
            fh, n = self.tif.filehandle, (hi - lo) * row        # only the rows asked for are read
            with fh.lock:
                fh.seek(page.dataoffsets[0] + lo * row)
                data = fh.read(n)
            if len(data) != n:
                raise OSError(f"{self._url}: frame {self.t} ends after {len(data)} of the {n} bytes of rows "
                              f"{lo}..{hi - 1}")
            return np.frombuffer(data, self._stored).reshape((hi - lo,) + self.shape[1:])
        return np.asarray(page.asarray())[lo:hi]    # compressed, tiled or samples in planes: decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        keys = [region.get(a, slice(None)) for a in self.axes]
        lo, hi, first = _rows_of(keys[0], self.shape[0])
        block = self._rows(lo, hi) if hi > lo else np.zeros((0,) + self.shape[1:], self._stored)
        return np.array(block[(first, *keys[1:])], dtype=self.dtype)       # a copy, in the native byte order


def _pages_are_frames(tif: tifffile.TiffFile, url: str, has: str) -> None:
    """Raises ValueError when the file itself says its pages are something other than the frames of one movie: an
    ImageJ hyperstack with channels or slices, an ImageJ stack kept behind one IFD, an OME-TIFF with channels, z
    planes or several images, a tifffile shape that gives the pages more than one axis or names their axis. A
    file that says nothing (a plain multi-page TIFF) or says frames passes, and so does a count that differs from
    the page count: the pages are what there is."""
    n = len(tif.pages)
    others = ("tiff-pages-staged-i383 reads pages that are z planes, tiff-zip-member-timepoint a file with "
              "several of channels, z and time (and takes an axes override)")
    if tif.is_ome:
        images = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        images = images if isinstance(images, list) else [images]
        px = images[0]["Pixels"]
        c, z = int(px.get("SizeC", 1)), int(px.get("SizeZ", 1))
        if len(images) > 1 or z > 1 or (c > 1 and c != tif.pages[0].samplesperpixel):
            raise ValueError(f"{url}: OME-TIFF with {len(images)} image(s), the first SizeC {c}, SizeZ {z}, SizeT "
                             f"{px.get('SizeT')} ({has}): its pages are not all frames of one movie. {NAME} has "
                             f"only t; {others}")
    elif tif.is_imagej:
        ij = tif.imagej_metadata or {}
        c, z, images = int(ij.get("channels", 1)), int(ij.get("slices", 1)), int(ij.get("images", 1))
        if c > 1 or z > 1:
            raise ValueError(f"{url}: ImageJ stack with channels={c}, slices={z}, frames={ij.get('frames', 1)} "
                             f"({has}): its pages are not all frames of one movie. {NAME} has only t; {others}")
        if n == 1 and images > 1:
            raise ValueError(f"{url}: ImageJ stack of images={images} planes behind one IFD ({has}; a stack over "
                             f"4 GB): {NAME} reads a page per frame; tiff-zip-member-timepoint reads such a stack")
    elif tif.is_shaped:
        meta = (tif.shaped_metadata or ({},))[0] or {}
        shape = [int(v) for v in meta.get("shape") or []]
        page = [int(v) for v in tif.pages[0].shape if v != 1]
        outer = [v for v in shape if v != 1]
        outer = outer[:len(outer) - len(page)] if outer[len(outer) - len(page):] == page else None
        named = [a for a, v in zip(str(meta.get("axes") or ""), shape) if v != 1][:len(outer or [])]
        if shape and (outer is None or len(outer) > 1 or any(a not in FRAMES for a in named)):
            raise ValueError(f"{url}: tifffile description with shape {shape}, axes {meta.get('axes')!r} ({has}): "
                             f"its pages are not all frames of one movie. {NAME} has only t; {others}")


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from OME PhysicalSizeY/X, else from a real ImageJ header's unit and X/YResolution; None when the
    file says neither (a plain TIFF's resolution tags describe print size, not pixels)."""
    out: dict[str, float] = {}
    if tif.is_ome:
        image = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (image[0] if isinstance(image, list) else image)["Pixels"]
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if isinstance(v, (int, float)) and v > 0 and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url, t = src.urls[0], src.params.get("t")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"{url}: params.t must be an integer (the 0-based frame to present), got {t!r}")
    return _Frame(tifffile.TiffFile(io.fetch(url)), url, t)
