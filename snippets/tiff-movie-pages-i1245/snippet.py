"""A multi-page TIFF movie as one array with a t axis: every page of the file is one frame, in page order.

One file (a plain URL or a zip member), classic TIFF or BigTIFF. The array is `t` and then the page's own axes
(`tyx`; `tyxc` for pages with samples), in the file's dtype, and the number of frames is the number of pages the
file has. A read names one frame and gets the box of it that it asks for.

A plain multi-page TIFF has no table of its pages: each IFD points at the next, and they lie between the pages'
data. What a recording instrument writes is regular all the same: uncompressed pages of one size, so the IFDs
are one fixed number of bytes apart (ScanImage pads each frame's description to make it so). Such a file is read
by range and never whole: the first three IFDs give the spacing, the IFD that the spacing puts last must end the
chain, and from then on frame t is read from where the spacing puts it, each IFD checked when it is first read
(its layout, its link to the next page, and its ScanImage frame number where there is one). Any other file
(compressed pages, IFDs that are not evenly spaced) is staged whole with `io.fetch` and read from the local copy
with tifffile.

A file that itself says its pages are channels or z planes (ImageJ, OME, a tifffile shape, ScanImage's channel
and slice counts) is refused. There are no params."""
from __future__ import annotations

import operator
import re
import struct
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-movie-pages-i1245"
AXIS = {"S": "c", "Y": "y", "X": "x"}       # tifffile's letters for a page's own axes -> cyx
FRAMES = "TIQ"                              # tifffile's letters for an axis that can be frames: time, or unnamed
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
UNIT_NM = {2: 2.54e7, 3: 1e7}               # TIFF ResolutionUnit: inch, centimetre
SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
CODE = {1: "B", 3: "H", 4: "I", 5: "I", 6: "b", 8: "h", 9: "i", 10: "i", 11: "f", 12: "d", 13: "I", 16: "Q",
        17: "q", 18: "Q"}                   # TIFF field types as struct codes (5 and 10: pairs)
OTHERS = ("tiff-pages-staged-i383 reads pages that are z planes, tiff-zip-member-timepoint a file with several "
          "of channels, z and time")


class _File:
    """The bytes of one file: by range through io, or from the local copy once it is staged whole."""

    def __init__(self, io: IO, url: str):
        self.io, self.url, self.path = io, url, None
        try:
            with io.open(url) as fh:
                self.size = fh.seek(0, 2)
        except NeedsFetch:                  # a deflated zip member has no ranges
            self.stage()

    def stage(self) -> None:
        self.path = self.io.fetch(self.url)
        self.size = self.path.stat().st_size

    def open(self) -> BinaryIO:
        return open(self.path, "rb") if self.path is not None else self.io.open(self.url)

    def read(self, start: int, n: int) -> bytes:
        if start < 0 or n < 0 or start + n > self.size:
            raise ValueError(f"{self.url}: bytes {start}..{start + n} are not in the file ({self.size} bytes)")
        with self.open() as fh:
            fh.seek(start)
            data = fh.read(n)
        if len(data) != n:
            raise OSError(f"{self.url}: {len(data)} of the {n} bytes at {start} were read")
        return data


class _Ifd:
    """One image file directory, parsed as far as a frame needs it. ValueError where there is none."""

    def __init__(self, file: _File, big: bool, order: str, offset: int, length: int = 0):
        count, entry, link = ("Q", 20, "Q") if big else ("H", 12, "I")
        head, tail = struct.calcsize(count), struct.calcsize(link)
        if not 8 <= offset <= file.size - head - entry - tail:
            raise ValueError(f"{file.url}: no IFD fits at byte {offset} of {file.size}")
        data = file.read(offset, min(length or 1024, file.size - offset))
        (n,) = struct.unpack_from(order + count, data)
        self.length = head + n * entry + tail
        if not 0 < n <= 4096 or offset + self.length > file.size:
            raise ValueError(f"{file.url}: byte {offset} does not start an IFD ({n} tags)")
        if self.length > len(data):
            data = file.read(offset, self.length)
        self.file, self.big, self.order, self.offset = file, big, order, offset
        (self.next,) = struct.unpack_from(order + link, data, head + n * entry)
        self.tags: dict[int, tuple[int, int, bytes]] = {}       # code -> field type, count, the value field
        for at in range(head, head + n * entry, entry):
            code, kind, values = struct.unpack_from(order + ("HHQ" if big else "HHI"), data, at)
            self.tags[code] = (kind, values, data[at + entry - (8 if big else 4):at + entry])

    def raw(self, code: int) -> tuple[int, bytes]:
        """A tag's field type and the bytes of its values; (0, b"") for a tag the IFD does not have."""
        if code not in self.tags:
            return 0, b""
        kind, count, field = self.tags[code]
        size = SIZE.get(kind, 0) * count
        if not 0 < size <= self.file.size:
            raise ValueError(f"{self.file.url}: tag {code} of the IFD at {self.offset} has type {kind} and "
                             f"{count} values")
        if size <= len(field):
            return kind, field[:size]
        (at,) = struct.unpack(self.order + ("Q" if self.big else "I"), field)
        return kind, self.file.read(at, size)

    def numbers(self, code: int, default: tuple = ()) -> tuple:
        """A tag's values as numbers (a rational as numerator, denominator), `default` where it is absent."""
        kind, data = self.raw(code)
        if kind not in CODE:
            return default
        return struct.unpack(f"{self.order}{len(data) // struct.calcsize(CODE[kind])}{CODE[kind]}", data)

    def text(self, code: int) -> str:
        return self.raw(code)[1].split(b"\0")[0].decode("latin-1")

    def layout(self) -> tuple:
        """What every frame of a movie read by range has in common with the first."""
        one = self.numbers
        rows = one(257, (0,))[0]
        return (rows, one(256, (0,))[0], one(277, (1,))[0], one(258, (1,)), one(339, (1,)), one(259, (1,))[0],
                one(284, (1,))[0], one(317, (1,))[0], one(266, (1,))[0], min(one(278, (rows,))[0], rows),
                len(one(273)), 322 in self.tags or 324 in self.tags)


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


def _number(description: str, key: str) -> float | None:
    """A number that a ScanImage frame description gives as `key = value`."""
    found = re.search(rf"(?m)^{key} = (-?[0-9.]+(?:e[-+]?[0-9]+)?)\s*$", description)
    return float(found.group(1)) if found else None


class _Movie:
    voxel_size_nm: dict[str, float] | None

    def __init__(self, io: IO, url: str):
        self._url, self._file = url, _File(io, url)
        file = self._file
        if file.size < 16:
            raise ValueError(f"{url}: {file.size} bytes are not a TIFF")
        head = file.read(0, 16)
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        version = struct.unpack_from(order + "H", head, 2)[0] if order else 0
        if version not in (42, 43):
            raise ValueError(f"{url}: not a TIFF (the file starts {head[:4]!r})")
        big = version == 43
        (start,) = struct.unpack_from(order + ("Q" if big else "I"), head, 8 if big else 4)
        with file.open() as fh, tifffile.TiffFile(fh) as tif:   # the first page only: no other IFD is touched
            first = tif.pages[0]
            if first.dtype is None or len(first.shape) not in (2, 3):
                raise ValueError(f"{url}: page 0 has shape {tuple(first.shape)}, axes {first.axes!r}, dtype "
                                 f"{first.dtype}; {NAME} reads pages of y x pixels (with samples: y x c)")
            shape, dtype = tuple(int(v) for v in first.shape), np.dtype(first.dtype)
            axes = "".join(AXIS.get(a, "?") for a in first.axes)
            self._has = f"page 0 {shape} {first.axes!r} {dtype}"
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{url}: {self._has}: the page axes do not map to y, x and c (samples)")
            images = _pages_are_frames(tif, url, self._has)
            self.voxel_size_nm = _voxel_size(tif)
        self.axes, self.dtype = "t" + axes, dtype.newbyteorder("=")
        self._stored = dtype.newbyteorder(order)
        self._tif: tifffile.TiffFile | None = None
        self._ifds: dict[int, _Ifd] = {}
        self._numbered: float | None = None     # page 0's ScanImage frame number where page k's is that plus k
        self._length = 0
        if file.path is None and not self._index(big, order, start, shape):
            file.stage()
        if file.path is not None:
            self._staged(shape, dtype)
        if self.frames == 1 and images > 1:
            raise ValueError(f"{url}: ImageJ stack of images={images} planes behind one IFD ({self._has}; a "
                             f"stack over 4 GB): {NAME} reads a page per frame; tiff-zip-member-timepoint reads "
                             "such a stack")
        self.shape = (self.frames,) + shape
        self.access = "file" if file.path is not None else "chunk"

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        if getattr(self, "_tif", None) is not None:
            self._tif.close()

    # -- a regular file, by range

    def _index(self, big: bool, order: str, start: int, shape: tuple[int, ...]) -> bool:
        """Whether the file can be read by range: uncompressed strips, and IFDs that are found without walking
        the chain. Sets the frame count and where each IFD is; False leaves the file to be staged whole."""
        file = self._file
        try:
            ifds = [_Ifd(file, big, order, start)]
            want = ifds[0].layout()
            rows, width, samples, bits, _, compression, planar, predictor, fill, _, strips, tiled = want
            if (compression != 1 or tiled or predictor != 1 or fill != 1 or (samples > 1 and planar != 1)
                    or shape != (rows, width) + ((samples,) if samples > 1 else ())
                    or set(bits) != {self._stored.itemsize * 8} or strips < 1):
                return False
            while ifds[-1].next and len(ifds) < 3:
                ifds.append(_Ifd(file, big, order, ifds[-1].next))
            self._known, self._step, self.frames = [ifd.offset for ifd in ifds], 0, len(ifds)
            if ifds[-1].next:       # more than three pages: evenly spaced from the second on, or staged
                self._step = ifds[2].offset - ifds[1].offset
                if self._step <= 0 or ifds[2].next != ifds[2].offset + self._step:
                    return False
                self.frames = 2 + (file.size - 1 - ifds[1].offset) // self._step
                self._length = ifds[1].length
                ifds.append(_Ifd(file, big, order, self._where(self.frames - 1), self._length))
                if ifds[-1].next:
                    return False
            if any(ifd.layout() != want for ifd in ifds):
                return False
        except ValueError:          # no IFD where the spacing puts the last one
            return False
        pages = [0, 1, 2][:len(ifds) - 1] + [self.frames - 1]
        numbers = [_number(ifd.text(270), "frameNumbers") for ifd in ifds]
        if None not in numbers:     # ScanImage numbers its frames: they count up with the pages, or it is no movie
            if any(b <= a for a, b in zip(numbers, numbers[1:])):
                raise ValueError(f"{self._url}: the pages are not in the order the frames were taken: ScanImage "
                                 f"frameNumbers {dict(zip(pages, numbers))} (page: number)")
            if all(number == numbers[0] + page for page, number in zip(pages, numbers)):
                self._numbered = numbers[0]
        self._ifds = dict(zip(pages, ifds))
        self._want, self._form = want, (big, order)
        return True

    def _where(self, t: int) -> int:
        return self._known[t] if t < len(self._known) else self._known[1] + (t - 1) * self._step

    def _page(self, t: int) -> _Ifd:
        """Frame t's IFD, checked to be the page the spacing says it is."""
        if t not in self._ifds:
            link = self._where(t + 1) if t + 1 < self.frames else 0
            try:
                ifd = _Ifd(self._file, *self._form, self._where(t), self._length)
                number = _number(ifd.text(270), "frameNumbers") if self._numbered is not None else None
                right = ifd.next == link and ifd.layout() == self._want and (
                    self._numbered is None or number == self._numbered + t)
            except ValueError:
                right = False
            if not right:
                raise ValueError(f"{self._url}: page {t} of {self.frames} is not where the spacing of the file's "
                                 f"IFDs ({self._step} bytes) puts it, or is not a frame like page 0")
            if len(self._ifds) >= 4096:
                self._ifds.clear()
            self._ifds[t] = ifd
        return self._ifds[t]

    def _rows(self, t: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of frame t, whole along x, in the stored byte order: only their bytes are read."""
        ifd = self._page(t)
        rows, per = self._want[0], self._want[9]
        row = int(np.prod(self.shape[2:])) * self._stored.itemsize
        offsets, counts = ifd.numbers(273), ifd.numbers(279)
        runs: list[list[int]] = []          # [start, end) in the file; strips that follow each other are one run
        for strip in range(lo // per, (hi - 1) // per + 1):
            top, below = strip * per, min((strip + 1) * per, rows)
            if strip >= min(len(offsets), len(counts)) or counts[strip] < (below - top) * row:
                raise ValueError(f"{self._url}: frame {t} has no strip {strip} that holds rows {top}..{below - 1}")
            start = offsets[strip] + (max(lo, top) - top) * row
            end = offsets[strip] + (min(hi, below) - top) * row
            if runs and runs[-1][1] == start:
                runs[-1][1] = end
            else:
                runs.append([start, end])
        data = b"".join(self._file.read(start, end - start) for start, end in runs)
        return np.frombuffer(data, self._stored).reshape((hi - lo,) + self.shape[2:])

    # -- any other file, staged whole

    def _staged(self, shape: tuple[int, ...], dtype: np.dtype) -> None:
        self._tif = tifffile.TiffFile(self._file.path)
        pages = self._tif.pages
        self.frames = len(pages)            # walks every IFD, on disk
        kinds: dict[tuple, list[int]] = {}  # (shape, dtype) -> the pages that have it
        numbers = []
        for k in range(self.frames):
            kinds.setdefault((tuple(pages[k].shape), str(pages[k].dtype)), []).append(k)
            numbers.append(_number(pages[k].description, "frameNumbers"))
        if len(kinds) > 1:
            listed = "; ".join(f"{len(ks)} page(s) {kind} {name} (first: page {ks[0]})"
                               for (kind, name), ks in kinds.items())
            raise ValueError(f"{self._url}: the pages are not frames of one movie: {listed}. {NAME} takes every "
                             "page of the file as a frame and has no param to choose among kinds of page")
        late = [k for k in range(1, self.frames) if None not in numbers and numbers[k] <= numbers[k - 1]]
        if late:
            raise ValueError(f"{self._url}: the pages are not in the order the frames were taken: ScanImage "
                             f"frameNumbers {numbers[late[0] - 1]:g} on page {late[0] - 1}, {numbers[late[0]]:g} "
                             f"on page {late[0]}")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        if isinstance(region.get("t"), slice) or "t" not in region:
            raise ValueError(f"{self._url}: a read names one frame: t is an index (0..{self.frames - 1}), got "
                             f"{region.get('t')!r}")
        t = operator.index(region["t"])
        if not 0 <= t < self.frames:
            raise IndexError(f"{self._url}: frame {t} is not one of the file's {self.frames} (0..{self.frames - 1})")
        keys = [region.get(a, slice(None)) for a in self.axes[1:]]
        if self._tif is not None:           # staged: the page decoded whole, then cut
            frame = np.asarray(self._tif.pages[t].asarray())
            if frame.shape != self.shape[1:]:
                raise ValueError(f"{self._url}: page {t} decodes as {frame.shape}, not {self.shape[1:]}")
            return np.array(frame[tuple(keys)], dtype=self.dtype)
        lo, hi, first = _rows_of(keys[0], self.shape[1])
        block = self._rows(t, lo, hi) if hi > lo else np.zeros((0,) + self.shape[2:], self._stored)
        return np.array(block[(first, *keys[1:])], dtype=self.dtype)       # a copy, in the native byte order


def _scanimage(page: tifffile.TiffPage) -> dict[str, str] | None:
    """What a ScanImage header says of the pages: the channels it saved and the slices of a volume, as written.
    None for a file that is not ScanImage's or does not name them."""
    text = "\n".join(str(page.tags[code].value) for code in (305, 270) if code in page.tags)
    said = {}
    for name, key in (("channelSave", r"hChannels\.channelSave"), ("actualNumSlices", r"hStackManager\.actualNumSlices"),
                      ("numSlices", r"hStackManager\.numSlices")):
        found = re.search(rf"(?m)^(?:scanimage\.)?SI\.{key} = (.*?)\s*$", text)
        if found:
            said[name] = found.group(1)
    return said or None


def _pages_are_frames(tif: tifffile.TiffFile, url: str, has: str) -> int:
    """Raises ValueError when the file itself says its pages are something other than the frames of one movie: an
    ImageJ hyperstack with channels or slices, an OME-TIFF with channels, z planes or several images, a tifffile
    shape that gives the pages more than one axis or names their axis, a ScanImage file that saved several
    channels or slices. A file that says nothing (a plain multi-page TIFF) or says frames passes, and so does a
    count that differs from the page count: the pages are what there is. Returns the planes an ImageJ header
    counts (1 for any other file), for the caller to refuse a stack kept behind one IFD. Reads page 0 only."""
    page = tif.pages[0]
    if tif.is_ome:
        images = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        images = images if isinstance(images, list) else [images]
        px = images[0]["Pixels"]
        c, z = int(px.get("SizeC", 1)), int(px.get("SizeZ", 1))
        if len(images) > 1 or z > 1 or (c > 1 and c != page.samplesperpixel):
            raise ValueError(f"{url}: OME-TIFF with {len(images)} image(s), the first SizeC {c}, SizeZ {z}, SizeT "
                             f"{px.get('SizeT')} ({has}): its pages are not all frames of one movie. {NAME} has "
                             f"only t; {OTHERS}")
    elif tif.is_imagej:
        ij = tif.imagej_metadata or {}
        c, z = int(ij.get("channels", 1)), int(ij.get("slices", 1))
        if c > 1 or z > 1:
            raise ValueError(f"{url}: ImageJ stack with channels={c}, slices={z}, frames={ij.get('frames', 1)} "
                             f"({has}): its pages are not all frames of one movie. {NAME} has only t; {OTHERS}")
        return int(ij.get("images", 1))
    elif tif.is_shaped:
        meta = (tif.shaped_metadata or ({},))[0] or {}
        shape = [int(v) for v in meta.get("shape") or []]
        own = [int(v) for v in page.shape if v != 1]
        outer = [v for v in shape if v != 1]
        outer = outer[:len(outer) - len(own)] if outer[len(outer) - len(own):] == own else None
        named = [a for a, v in zip(str(meta.get("axes") or ""), shape) if v != 1][:len(outer or [])]
        if shape and (outer is None or len(outer) > 1 or any(a not in FRAMES for a in named)):
            raise ValueError(f"{url}: tifffile description with shape {shape}, axes {meta.get('axes')!r} ({has}): "
                             f"its pages are not all frames of one movie. {NAME} has only t; {OTHERS}")
    elif (said := _scanimage(page)) is not None:
        channels = len(re.findall(r"[0-9]+", said.get("channelSave", "1")))
        slices = said.get("actualNumSlices", said.get("numSlices", "1"))
        if channels > 1 or not re.fullmatch(r"[01]", slices):
            raise ValueError(f"{url}: ScanImage file with " + ", ".join(f"{k} = {v}" for k, v in said.items())
                             + f" ({has}): its pages take turns between {channels} channel(s) and the slices of "
                             f"a volume, and are not all frames of one movie. {NAME} has only t; {OTHERS}")
    return 1


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from OME PhysicalSizeY/X, from a real ImageJ header's unit and X/YResolution, or from the
    X/YResolution that ScanImage writes (pixels per centimetre of its field of view); None when the file says
    none of them (a plain TIFF's resolution tags describe print size, not pixels)."""
    out: dict[str, float] = {}
    tags = tif.pages[0].tags
    scale = 0.0
    if tif.is_ome:
        image = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (image[0] if isinstance(image, list) else image)["Pixels"]
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if isinstance(v, (int, float)) and v > 0 and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej:
        scale = NM.get((tif.imagej_metadata or {}).get("unit"), 0.0)
    elif _scanimage(tif.pages[0]) is not None and "ResolutionUnit" in tags:
        scale = UNIT_NM.get(int(tags["ResolutionUnit"].value), 0.0)
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if scale and tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    return out if set(out) == {"y", "x"} else None


def open_array(src: Source, io: IO) -> Array:
    urls = [found for url in src.urls for found in io.expand(url)]      # a glob stands for the files it matches
    if len(urls) != 1:
        listed = ", ".join(urls[:20]) + (f", ... ({len(urls)} in all)" if len(urls) > 20 else "")
        raise ValueError(f"{NAME} reads one file whose pages are the frames of one movie, got {len(urls)}: "
                         f"{listed}. Bind each file as a raw of its own (a movie split over several files is not "
                         "joined)")
    return _Movie(io, urls[0])
