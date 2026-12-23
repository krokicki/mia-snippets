"""One uncompressed TIFF at an http URL, written by tifffile with a shaped description, whose axis before y and x
is its channels: `{"shape": [1, 5, 98724, 99352]}` or `{"shape": [1, 4, 98738, 98830]}`. Presented as cyx
(size-1 axes dropped), or as yx where the file has one channel or the binding names one.

The channels are stored in one of three ways, and the file's own tags say which:

- a page per channel (5 pages 'YX' of 19.6 GB each);
- one page whose samples are stored as planes (one page 'SYX', 4 samples, planar configuration "separate");
- one page whose samples are interleaved (one page 'YXS').

A read takes the rows it is asked for, of the channels it is asked for, by byte range from the strip table of
the page that holds them: never a page, a strip or the file whole. Opening reads the IFDs only (the first,
and one per further channel page), checks each against the stated shape and keeps the strip offsets.
"""
import json
import re
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-shaped-channels-i1695"
BATCH = 32 << 20                                    # bytes of whole rows held at once, before they are cut to x
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")      # the shaped description of tifffile before 2018
CHANNEL_LETTERS = "CSQI"                            # stated axes that may be channels: C, samples, unknown
OTHERS = ("tiff-shaped-pages-i676 reads a shaped stack whose pages are z planes; tiff-zip-member-box-i733 reads "
          "ImageJ, OME and compressed files and decodes a page whole")


class _Channels:
    def __init__(self, io: IO, url: str, channel: int | None):
        self._io, self._url = io, url
        self._fh: BinaryIO | None = None            # the handle reads go to, opened at the first read
        self._local: Path | None = None             # the staged copy, of a file its host does not serve by range
        try:
            with io.open(url) as fh:
                self._describe(fh)
        except NeedsFetch:      # no size, or a host that ignores Range: nothing is known before the whole file
            self._local = io.fetch(url)
            with open(self._local, "rb") as fh:
                self._describe(fh)
        self._channel: int | None = None
        if channel is not None or self._nc == 1:
            if channel is not None and not (type(channel) is int and 0 <= channel < self._nc):
                raise ValueError(
                    f"{url}: channel {channel!r} is not a channel of this file. It has {self._nc}, numbered "
                    f"{', '.join(str(k) for k in range(self._nc))} in file order ({self._layout}); the file "
                    "names none of them. Leave `channel` out to keep them all as the c axis")
            self._channel = channel or 0
        self.axes = "yx" if self._channel is not None else "cyx"
        self.shape: tuple[int, ...] = (self._ny, self._nx) if self._channel is not None \
            else (self._nc, self._ny, self._nx)
        self.voxel_size_nm = None       # a shaped description states none; resolution tags describe print size
        # chunk: the rows of a box by range. file: the host gave no ranges, so the whole file came at open
        self.access = "chunk" if self._local is None else "file"

    def __del__(self) -> None:          # the harness never closes arrays; the handle goes with the array
        fh = getattr(self, "_fh", None)
        if fh is not None:
            fh.close()

    # -- open: IFDs only

    def _describe(self, fh: BinaryIO) -> None:
        """Shape, dtype and where every channel's rows lie, from the IFDs and the description."""
        url = self._url
        size = fh.seek(0, 2)
        fh.seek(0)
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url}: {e}") from e
        with tif:
            page = tif.pages[0]
            has = _says(page)
            if page.dtype is None:
                raise ValueError(f"{url}: {has}: {NAME} reads whole-byte samples. {OTHERS}")
            _upright(page, url, has)
            stated, axes = _stated(page, url, has)
            ny, nx, spp = int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel)
            planar = spp > 1 and int(page.planarconfig) == 2
            # the stated shape without its size-1 axes, as the file must hold it
            lead = [(i, n) for i, n in enumerate(stated[:-3 if spp > 1 and not planar else -2]) if n != 1]
            if spp == 1:
                fits = tuple(stated[-2:]) == (ny, nx) and len(lead) <= 1
                nc, at = (lead[0][1], lead[0][0]) if fits and lead else (1, None)
            elif planar:
                fits = tuple(stated[-2:]) == (ny, nx) and len(lead) == 1 and lead[0][1] == spp
                nc, at = spp, lead[0][0] if fits else None
            else:
                fits = tuple(stated[-3:]) == (ny, nx, spp) and not lead
                nc, at = spp, len(stated) - 1
            if not fits:
                raise ValueError(
                    f"{url}: the shaped description states shape {list(stated)} and {has}: not [channels, y, "
                    f"x] with a page per channel or the samples of one page as channels, nor [y, x, samples] "
                    f"interleaved, nor [y, x], whatever size-1 axes stand before. {OTHERS}")
            if axes is not None and at is not None and axes[at].upper() not in CHANNEL_LETTERS:
                raise ValueError(
                    f"{url}: the shaped description states axes {axes!r} for shape {list(stated)} ({has}): "
                    f"its axis of {nc} is {axes[at]!r}, not channels. {NAME} presents that axis as c and has "
                    f"no axis param. {OTHERS}")
            self._ny, self._nx, self._nc = ny, nx, nc
            self._stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)     # as the file holds it
            self.dtype = np.dtype(page.dtype).newbyteorder("=")                 # the file's own, native order
            self._together = spp if spp > 1 and not planar else 1               # samples interleaved in a row
            self._tables: list[tuple[int, np.ndarray]] = _tables(page, url, 0, size)
            pages = 1 if spp > 1 else nc
            self._layout = (f"{nc} pages 'YX', a page per channel" if spp == 1 else
                            f"one page of {spp} samples stored as planes" if planar else
                            f"one page of {spp} interleaved samples")
            for k in range(1, pages):
                try:
                    other = tif.pages[k]
                except IndexError:
                    raise ValueError(f"{url}: the shaped description states shape {list(stated)}, {nc} "
                                     f"channels of one page each, and the file has {k} page(s) in its "
                                     f"{size} bytes") from None
                if (tuple(other.shape) != (ny, nx) or other.dtype != page.dtype
                        or int(other.samplesperpixel) != 1):
                    raise ValueError(f"{url}: page {k} is {_says(other)[7:]}, page 0 {(ny, nx)} {page.dtype}: "
                                     "the pages are not the channels of one image")
                _upright(other, url, _says(other, k))
                self._tables += _tables(other, url, k, size)
            try:
                extra = tif.pages[pages]
            except IndexError:
                extra = None
            if extra is not None:
                raise ValueError(f"{url}: the shaped description states shape {list(stated)}, which is "
                                 f"{pages} page(s) of this file ({self._layout}), and the file has more: page "
                                 f"{pages} is {_says(extra)[7:]}. {NAME} reads a file that is one image")

    # -- read: the rows of a box

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if self._channel is not None:
            return self._box([self._channel], y, x)[0]
        c = region.get("c", slice(None))
        if isinstance(c, slice):
            return self._box(list(range(self._nc)[c]), y, x)
        return self._box([range(self._nc)[c]], y, x)[0]         # IndexError when out of range, like numpy

    def _box(self, channels: list[int], y: int | slice, x: int | slice) -> np.ndarray:
        """Channels `channels` of the rows y, cut to the columns x: (channels, [rows], [columns])."""
        ny, nx = self._ny, self._nx
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if isinstance(x, int):
            range(nx)[x]                                        # IndexError when out of range
        if len(rows) == 0 or not channels:
            empty = np.empty((len(channels), len(rows), nx), self.dtype)[:, :, x]
            return empty if isinstance(y, slice) else empty[:, 0]      # one row of no channel
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        if self._together > 1:      # one run of rows holds every channel: (rows, [columns], samples)
            block = np.moveaxis(self._span(0, lo, hi, x)[..., channels], -1, 0)
        else:
            block = np.stack([self._span(k, lo, hi, x) for k in channels])
        if not isinstance(y, slice):
            return block[:, 0]
        return block if rows.step == 1 else block[:, np.arange(rows.start, rows.stop, rows.step) - lo]

    def _span(self, plane: int, lo: int, hi: int, x: int | slice) -> np.ndarray:
        """Rows [lo, hi) of stored plane `plane` (a channel, or all of them where they are interleaved), cut
        to the columns x. The rows come whole, BATCH bytes at a time, and each batch is cut before the next."""
        width = (self._nx, self._together) if self._together > 1 else (self._nx,)
        per_row = int(np.prod(width)) * self._stored.itemsize
        step = max(1, BATCH // per_row)
        parts = []
        for a in range(lo, hi, step):
            b = min(hi, a + step)
            rows = np.frombuffer(self._bytes(plane, a, b, per_row), self._stored).reshape(b - a, *width)
            parts.append(rows[:, x].astype(self.dtype, copy=True))
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def _bytes(self, plane: int, lo: int, hi: int, per_row: int) -> bytes:
        """The stored bytes of rows [lo, hi) of plane `plane`; rows that follow each other in the file, in one
        strip or in strips that touch, are one read."""
        rps, offsets = self._tables[plane]
        runs: list[list[int]] = []      # [offset, bytes] of each run of rows that lie together in the file
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top = i * rps
            a, b = max(lo, top), min(hi, top + rps)
            offset, count = int(offsets[i]) + (a - top) * per_row, (b - a) * per_row
            if runs and runs[-1][0] + runs[-1][1] == offset:
                runs[-1][1] += count
            else:
                runs.append([offset, count])
        if self._fh is None:
            self._fh = open(self._local, "rb") if self._local is not None else self._io.open(self._url)
        parts = []
        for offset, count in runs:
            self._fh.seek(offset)
            data = b""
            while len(data) < count:
                more = self._fh.read(count - len(data))
                if not more:
                    raise ValueError(f"{self._url}: rows {lo}-{hi - 1} of channel plane {plane}: {len(data)} "
                                     f"of the {count} bytes at offset {offset} came; the file ends before "
                                     "its rows do")
                data += more
            parts.append(data)
        return parts[0] if len(parts) == 1 else b"".join(parts)


def _says(page: tifffile.TiffPage, k: int = 0) -> str:
    """What page k is, for an error."""
    spp = int(page.samplesperpixel)
    samples = "" if spp == 1 else (f", {spp} samples stored as planes" if int(page.planarconfig) == 2
                                   else f", {spp} interleaved samples")
    return (f"page {k} {tuple(page.shape)} {page.axes!r} {page.dtype}{samples}, compression "
            f"{getattr(page.compression, 'name', page.compression)}")


def _upright(page: tifffile.TiffPage, url: str, has: str) -> None:
    orientation = page.tags.get("Orientation")
    if orientation is not None and int(orientation.value) != 1:
        raise ValueError(f"{url}: Orientation tag {int(orientation.value)} ({has}): {NAME} gives the rows as "
                         "stored; tiff-zip-member-box-i733 turns such a file the right way up")


def _stated(page: tifffile.TiffPage, url: str, has: str) -> tuple[tuple[int, ...], str | None]:
    """The shape the file's shaped description states, and the axes when it states them for that shape.
    Raises ValueError, with what the file says instead, for a file without one."""
    meta, shape = None, None
    for text in (page.description, page.description1):      # tifffile writes its own after one the user gave
        if text and text.startswith("{") and '"shape"' in text:
            try:
                meta = json.loads(text)
            except ValueError:
                meta = None
            shape = meta.get("shape") if isinstance(meta, dict) else None
        elif text and (old := OLD_SHAPE.match(text)):
            shape = [int(n) for n in old[1].replace(" ", "").split(",") if n]
        if shape is not None:
            break
    if not (isinstance(shape, list) and len(shape) >= 2
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        said = page.description or page.description1 or ""
        raise ValueError(f"{url}: no shaped description: {NAME} takes the channels from the description "
                         f"tifffile writes ({{\"shape\": [channels, y, x]}}), and this file's says "
                         f"{said[:200]!r} ({has}, software {page.software!r}). {OTHERS}")
    axes = meta.get("axes") if isinstance(meta, dict) else None
    return tuple(shape), axes if isinstance(axes, str) and len(axes) == len(shape) else None


def _tables(page: tifffile.TiffPage, url: str, k: int, size: int) -> list[tuple[int, np.ndarray]]:
    """Rows per strip and the strips' offsets of each plane page k stores (one, or one per sample where the
    samples are stored as planes). Raises ValueError unless the strips hold whole rows as they are (no
    compression, no predictor, whole bytes, every strip of its full length and inside the file), so that a row
    is a byte range."""
    ny, nx, spp = int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel)
    itemsize = np.dtype(page.dtype).itemsize
    planes = spp if spp > 1 and int(page.planarconfig) == 2 else 1
    per_row = nx * itemsize * (spp // planes)
    has = _says(page, k)
    if page.is_tiled or page.compression != 1 or page.predictor != 1:
        how = (", tiled" if page.is_tiled else "") + (
            f", predictor {getattr(page.predictor, 'name', page.predictor)}" if page.predictor != 1 else "")
        raise ValueError(f"{url}: {has}{how}: {NAME} reads rows stored raw in strips, by byte range, and a "
                         "compressed or tiled page has no such rows. tiff-zip-member-box-i733 decodes such a "
                         "page whole")
    if page.fillorder != 1 or page.bitspersample != itemsize * 8 or page.imagedepth != 1 or ny == 0 or nx == 0:
        raise ValueError(f"{url}: {has}, {page.bitspersample} bits a sample, fill order {int(page.fillorder)}, "
                         f"depth {page.imagedepth}: {NAME} reads whole-byte samples of one plane a page")
    rps = max(1, min(int(page.rowsperstrip), ny))
    strips = -(-ny // rps)
    offsets, counts = np.asarray(page.dataoffsets, np.int64), np.asarray(page.databytecounts, np.int64)
    first = np.arange(strips, dtype=np.int64) * rps
    expected = np.tile((np.minimum(ny, first + rps) - first) * per_row, planes)
    if len(offsets) != planes * strips or len(counts) != len(offsets) or not (counts == expected).all():
        raise ValueError(f"{url}: {has}: its {len(offsets)} strip(s) of {rps} rows are not the {planes * strips} "
                         f"that hold {planes} plane(s) of {ny} rows of {per_row} bytes ({int(counts.sum())} "
                         f"bytes stored, {planes * ny * per_row} expected)")
    if (offsets <= 0).any() or (offsets + counts > size).any():
        raise ValueError(f"{url}: {has}: its strips end at byte {int((offsets + counts).max())} and the file "
                         f"has {size}: the file is cut short")
    return [(rps, offsets[p * strips:(p + 1) * strips]) for p in range(planes)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    return _Channels(io, src.urls[0], src.params.get("channel"))
