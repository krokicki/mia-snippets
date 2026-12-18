"""One plain multi-page TIFF at an http URL, written by tifffile with a shaped description
(`{"shape": [39, 47, 320, 320]}`) that names no axes: a stack of z planes, of channels, of time points, or of
several of these. The binding names the axes of the stated shape (`axes`: `zyx`, `zcyx`, `tzyx`, `tyx`, ...) and,
where there is a time axis, the time point to read (`t`); the array is the rest, in the file's own dtype.

A page holds the last axes of the stated shape: y, x of a grey page; an axis of 3 or 4 and y, x of a page whose
samples are stored as separate planes (tifffile writes a [z, 3, y, x] stack so, whatever the 3 are: `axes` names
them, usually c); or y, x and the samples of a page that interleaves them. The axes before them count the
pages, in file order, the last one fastest.

Opening costs the first IFD and the description, whatever the file holds. No other IFD is read then. A read
finds its pages in one of two ways:

- by range, when they lie at the start of the file: pages of the first eighth of the stated pages whose IFDs
  are then found within the first eighth of the file, and any page within the block that the open read. The
  IFDs of such a file lie between its compressed pages, so the chain is walked through blocks that are asked
  for 8 MiB at a time, not one request per IFD. Time point 0 of a movie is read so, and costs its pages;
- from the whole file, staged with `io.fetch` on the first read that needs a page further in. Its pages are then
  counted and compared with what the description states.

Only the strips that a read covers are decoded, and of a page with separate sample planes only the channels
asked for. Every page read is compared with page 0.
"""
import json
import re
from io import RawIOBase
from itertools import product
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-shaped-axes-i1043"
LETTERS = "tczyx"                        # what `axes` may name; t is fixed by the param `t`
OPENED = 1 << 20                         # the block that opening a file reads: pages inside it cost nothing more
WINDOW = 8 << 20                         # bytes asked for at once while the IFDs at the start of a file are walked
NEAR = 8                                 # pages within the first 1/NEAR of a file are read by range
JPEG = (6, 7, 33007, 34892)              # compressions whose strips need the page's tables: decoded by tifffile
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")      # the shaped description of tifffile before 2018


class _Ranged(RawIOBase):
    """The handle `io.open` gave, as tifffile reads it. tifffile logs an error that a read raises while it parses
    a tag and goes on with half a page, so the first such error is kept in `failed` for the caller to raise."""

    def __init__(self, fh: BinaryIO):
        self._fh = fh
        self.size = fh.seek(0, 2)
        self.failed: Exception | None = None
        fh.seek(0)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._fh.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._fh.seek(pos, whence)

    def read(self, n: int | None = -1) -> bytes:
        try:
            return self._fh.read(-1 if n is None else n)
        except Exception as e:
            if self.failed is None:
                self.failed = e
            raise

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()


class _Shaped:
    def __init__(self, io: IO, url: str, params: dict):
        self._io, self._url = io, url
        self._tif: tifffile.TiffFile | None = None      # the file by range, while it is not staged
        self._fh: _Ranged | None = None
        self._staged: tifffile.TiffFile | None = None   # the whole file, once a read needed it
        self._ifds: list[int] = []                      # offsets of the IFDs walked by range, from page 0
        self._warm = OPENED                             # the file's bytes below this were asked for
        self._counted = False                           # whether the staged file's pages were counted
        try:
            self._tif, self._fh = self._ranged()
            first = self._tif
        except NeedsFetch:      # no size, or a host that ignores Range: nothing is known before the whole file
            self._staged = first = self._local()
        try:
            self._describe(first, params)
        except BaseException:
            self._close()
            raise
        self.voxel_size_nm = None       # a shaped description states none; resolution tags describe print size
        self.access = "file"            # one file's reads belong together: far pages cost the whole file, once

    def __del__(self) -> None:          # the harness never closes arrays; the handles go with the array
        self._close()

    def _close(self) -> None:
        for name in ("_tif", "_staged", "_fh"):
            held = getattr(self, name, None)
            if held is not None:
                setattr(self, name, None)
                held.close()

    def _ranged(self) -> tuple[tifffile.TiffFile, _Ranged]:
        fh = _Ranged(self._io.open(self._url))
        try:
            return tifffile.TiffFile(fh), fh
        except tifffile.TiffFileError as e:
            fh.close()
            raise fh.failed or ValueError(f"{self._url}: {e}") from e
        except BaseException:
            fh.close()
            raise

    def _local(self) -> tifffile.TiffFile:
        try:
            return tifffile.TiffFile(self._io.fetch(self._url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self._url}: {e}") from e

    def _transit(self) -> None:
        """Raises the error a read of the range handle met inside tifffile, which tifffile itself only logs."""
        if self._fh is not None and self._fh.failed is not None:
            failed, self._fh.failed = self._fh.failed, None
            raise failed

    def _describe(self, tif: tifffile.TiffFile, params: dict) -> None:
        """Axes, shape and dtype, from the first IFD, its description and the params alone."""
        url = self._url
        page = tif.pages[0]
        self._transit()
        has = (f"page 0 {tuple(page.shape)} {page.axes!r} {page.dtype}, compression "
               f"{getattr(page.compression, 'name', page.compression)}")
        ny, nx, spp = int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel)
        if spp == 1:
            held, layout = (ny, nx), "yx"
        elif page.planarconfig == 2:
            held, layout = (spp, ny, nx), "cyx"
        else:
            held, layout = (ny, nx, spp), "yxc"
        if page.dtype is None or page.imagedepth != 1 or tuple(page.shape) != held or 0 in held:
            raise ValueError(f"{url}: {has}: {NAME} reads pages of y x pixels, grey or with samples; "
                             "tiff-zip-member-i566 reads other pages")
        orientation = page.tags.get("Orientation")
        if orientation is not None and int(orientation.value) != 1:
            raise ValueError(f"{url}: Orientation tag {int(orientation.value)} ({has}): {NAME} gives the rows "
                             "as stored; tiff-zip-member-i566 turns such a file the right way up")
        stated, named = _stated(page, url, has)
        offers = f"the shaped description states shape {list(stated)} and {has}"
        if len(stated) < len(held) or tuple(stated[len(stated) - len(held):]) != held:
            raise ValueError(f"{url}: {offers}: the stated shape does not end in the {len(held)} axes a page "
                             f"holds, {list(held)}")
        where = {"yx": "y and x last, the axes of a page",
                 "cyx": f"y and x last: a page holds {spp} sample planes, the number before them, then y, x",
                 "yxc": f"y and x before the last: a page holds y, x, then {spp} interleaved samples"}[layout]
        rule = (f"It takes one letter of {LETTERS!r} for each of the {len(stated)} numbers, each once, with "
                f"{where}: {_choices(len(stated), layout)}")
        axes, source = params.get("axes"), "params.axes"
        if axes is None:
            axes, source = named or ("yx" if len(stated) == 2 else None), "the description's axes"
            if axes is None:
                raise ValueError(f"{url}: params.axes is needed: {offers}, and names no axes. {rule}. Which it "
                                 "is comes from the record; with t, params.t picks the time point")
        if not isinstance(axes, str):
            raise ValueError(f"{url}: params.axes {axes!r} is not a string. {rule}")
        axes = axes.lower()
        yx = len(stated) - (3 if layout == "yxc" else 2)
        if (len(axes) != len(stated) or not set(axes) <= set(LETTERS) or len(set(axes)) != len(axes)
                or axes[yx:yx + 2] != "yx"):
            raise ValueError(f"{url}: {source} {axes!r} do not fit: {offers}. {rule}")
        self._sample: str | None = {"yx": None, "cyx": axes[yx - 1], "yxc": axes[-1]}[layout]
        t = params.get("t")
        self._t: int | None = None
        if "t" in axes:
            nt = stated[axes.index("t")]
            if isinstance(t, bool) or not isinstance(t, int) or not 0 <= t < nt:
                raise ValueError(f"{url}: params.t {t!r} does not fit: axes {axes!r} of shape {list(stated)} "
                                 f"have {nt} time point(s); give t from 0 to {nt - 1}")
            self._t = t
        elif t is not None:
            raise ValueError(f"{url}: params.t {t!r} is given and axes {axes!r} of shape {list(stated)} have no "
                             "time axis: leave t out, or name the time axis t in params.axes")
        lead = len(stated) - len(held)
        self._lead_axes, self._lead_shape = axes[:lead], tuple(stated[:lead])
        self._layout, self._ny, self._nx, self._spp = layout, ny, nx, spp
        self._held, self._planar = held, page.planarconfig
        self._file_axes, self._stated = axes, tuple(stated)
        self._pages = int(np.prod(self._lead_shape, dtype=np.int64)) if lead else 1
        self.axes = axes.replace("t", "")
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(axes, stated) if a != "t")
        self.dtype = np.dtype(page.dtype)                # the file's own, native byte order
        self._classic = not tif.is_bigtiff
        self._order = "<" if tif.byteorder == "<" else ">"
        self._ifds = [int(page.offset)]
        if self._fh is not None:
            self._limit = max(OPENED, self._fh.size // NEAR)

    # -- where a read's pages come from

    def _source(self, last: int) -> tifffile.TiffFile:
        """The file to read pages up to `last` from: by range when they lie at the start of the file, else the
        staged copy, whose pages are counted against the stated shape when it is first opened."""
        if self._staged is None:
            if self._near(last):
                return self._tif
            staged = self._local()
            self._close()
            self._staged = staged
        if not self._counted:
            counted = len(self._staged.pages)
            if counted != self._pages:
                raise ValueError(f"{self._url}: the shaped description states shape {list(self._stated)}, "
                                 f"{self._pages} page(s) of {list(self._held)}, and the file has {counted} "
                                 "page(s)")
            self._counted = True
        return self._staged

    def _near(self, last: int) -> bool:
        """Whether the IFDs of pages 0 to `last` lie at the start of the file, walking the chain there: below
        `_limit` for a page that by its number is in the first 1/NEAR of the pages, and for any other page
        within the bytes already asked for, so that a far page costs no walk before the file is staged. A file
        whose description states more pages than it has raises ValueError here."""
        if last >= self._pages:
            return False
        bound = self._limit if (last + 1) * NEAR <= self._pages else self._warm
        while len(self._ifds) <= last:
            offset = self._ifds[-1]
            count_size, entry, pointer = (2, 12, 4) if self._classic else (8, 20, 8)
            if offset + count_size > bound:
                return False
            count = int.from_bytes(self._bytes(offset, count_size), "little" if self._order == "<" else "big")
            at = offset + count_size + count * entry
            if at + pointer > bound:
                return False
            following = int.from_bytes(self._bytes(at, pointer), "little" if self._order == "<" else "big")
            if following == 0:
                raise ValueError(f"{self._url}: the shaped description states shape {list(self._stated)}, "
                                 f"{self._pages} page(s) of {list(self._held)}, and the file has "
                                 f"{len(self._ifds)} page(s)")
            if following <= offset or following >= self._limit:
                return False
            self._ifds.append(following)
        return True

    def _bytes(self, start: int, n: int) -> bytes:
        """Bytes of the start of the file, by range. What lies beyond the bytes asked for so far is asked for a
        WINDOW at a time: an IFD lies between every two compressed pages, and a request for each would cost one
        per block."""
        assert self._fh is not None
        while self._warm < start + n:
            self._fh.seek(self._warm)
            got = len(self._fh.read(min(WINDOW, self._limit - self._warm)))
            if not got:
                break
            self._warm += got
        self._fh.seek(start)
        data = self._fh.read(n)
        if len(data) != n:
            raise ValueError(f"{self._url}: {len(data)} of the {n} bytes at offset {start} came, inside the "
                             f"{self._fh.size} bytes the file is said to have")
        return data

    # -- reading

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picked: dict[str, list[int]] = {}       # per axis of the array, the indices asked for, in order
        for a, n in zip(self.axes, self.shape):
            sel = region.get(a, slice(None))
            picked[a] = list(range(n)[sel]) if isinstance(sel, slice) else [range(n)[sel]]   # IndexError as numpy
        out = np.empty([len(picked[a]) for a in self.axes], self.dtype)
        if out.size:
            self._fill(out, picked)
        return out[tuple(slice(None) if isinstance(region.get(a, slice(None)), slice) else 0 for a in self.axes)]

    def _fill(self, out: np.ndarray, picked: dict[str, list[int]]) -> None:
        if self._fh is not None:
            self._fh.failed = None
        ys, xs = np.asarray(picked["y"]), np.asarray(picked["x"])
        lo, hi = int(ys.min()), int(ys.max()) + 1
        # the samples of a page that the read covers: the time point where `axes` names them t
        chosen = [0] if self._sample is None else [self._t] if self._sample == "t" else picked[self._sample]
        planes = chosen if self._layout == "cyx" else [0]
        lead = [[self._t] if a == "t" else picked[a] for a in self._lead_axes]
        numbers = [int(np.ravel_multi_index(combo, self._lead_shape)) if combo else 0 for combo in product(*lead)]
        tif = self._source(max(numbers))
        places = product(*[range(len(picked[a])) for a in self._lead_axes if a != "t"])
        for place, k in zip(places, numbers):
            block = self._rows(tif, k, lo, hi, planes)[:, ys - lo][:, :, xs]     # (planes, ys, xs, samples)
            if self._layout == "yx":
                block = block[0, :, :, 0]
            elif self._layout == "cyx":
                block = block[0, :, :, 0] if self._sample == "t" else block[:, :, :, 0]
            else:
                block = block[0, :, :, chosen[0]] if self._sample == "t" else block[0][:, :, chosen]
            out[place] = block

    def _page(self, tif: tifffile.TiffFile, k: int) -> tifffile.TiffPage:
        """Page k, which must be stored like page 0."""
        try:
            page = tif.pages[k]
        except IndexError:
            self._transit()
            raise ValueError(f"{self._url}: no page {k}: the shaped description states shape "
                             f"{list(self._stated)} and the file has fewer than {k + 1} pages") from None
        self._transit()
        if tuple(page.shape) != self._held or page.dtype != self.dtype or page.planarconfig != self._planar:
            raise ValueError(f"{self._url}: page {k} is {tuple(page.shape)} {page.axes!r} {page.dtype}, page 0 "
                             f"{self._held} {self.dtype}: the pages are not planes of one stack")
        return page

    def _rows(self, tif: tifffile.TiffFile, k: int, lo: int, hi: int, planes: list[int]) -> np.ndarray:
        """Rows [lo, hi) of the sample planes `planes` of page k, as (planes, rows, x, interleaved samples): from
        the strips that hold them, each decoded by tifffile's decoder for the page, or from the whole page where
        it is not stored in such strips."""
        ny, nx = self._ny, self._nx
        separate = self._spp if self._layout == "cyx" else 1
        inner = self._spp if self._layout == "yxc" else 1
        page = self._page(tif, k)
        rps = _strips(page, separate)
        if rps is None:
            whole = np.asarray(page.asarray())
            self._transit()
            return whole.reshape(separate, ny, nx, inner)[planes, lo:hi].astype(self.dtype, copy=False)
        per, first, fh = -(-ny // rps), lo // rps, tif.filehandle
        out = np.empty((len(planes), hi - lo, nx, inner), self.dtype)
        for j, plane in enumerate(planes):
            for i in range(first, (hi - 1) // rps + 1):
                index = plane * per + i
                offset, count = page.dataoffsets[index], page.databytecounts[index]
                fh.seek(offset)
                data = fh.read(count)
                rows = min(rps, ny - i * rps)
                segment = page.decode(data, index)[0] if len(data) == count else None
                if segment is None or segment.size != rows * nx * inner:
                    raise ValueError(f"{self._url}: page {k} strip {index} ({len(data)} of {count} bytes at "
                                     f"offset {offset}) does not decode to its {rows} rows of {nx} pixels")
                top = i * rps
                a, b = max(lo, top), min(hi, top + rows)
                out[j, a - lo:b - lo] = np.asarray(segment).reshape(rows, nx, inner)[a - top:b - top]
        return out


def _choices(n: int, layout: str) -> str:
    """Every `axes` that fits a stated shape of n numbers whose pages hold `layout`."""
    other = n - 2
    found = ["".join(p) for p in product("tzc", repeat=other) if len(set(p)) == other] if other <= 3 else []
    found = [p[:-1] + "yx" + p[-1:] if layout == "yxc" else p + "yx" for p in found]
    return " or ".join(repr(a) for a in found) if found else "none: the stated shape has too many numbers"


def _stated(page: tifffile.TiffPage, url: str, has: str) -> tuple[tuple[int, ...], str | None]:
    """The shape the file's shaped description states, and the axes it names when they are letters of LETTERS
    (S, the samples of a page, read as c). Raises ValueError, with what the file says instead, for a file
    without such a description."""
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
    if not (isinstance(shape, list) and shape
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        said = page.description or page.description1 or ""
        raise ValueError(f"{url}: no shaped description: {NAME} takes the shape from the description tifffile "
                         f"writes with a stack ({{\"shape\": [39, 47, 320, 320]}}), and this file's says "
                         f"{said[:200]!r} ({has}, software {page.software!r}). tiff-zip-member-i566 reads an "
                         "ImageJ or OME TIFF by its own axes; tiff-pages-staged-i383 reads a stack of pages as "
                         "z planes")
    named = meta.get("axes") if isinstance(meta, dict) else None
    if isinstance(named, str):
        named = named.lower().replace("s", "c")
        if len(named) != len(shape) or not set(named) <= set(LETTERS) or len(set(named)) != len(named):
            named = None
    else:
        named = None
    return tuple(shape), named


def _strips(page: tifffile.TiffPage, planes: int) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows of one of its
    `planes` sample planes: not tiled, every strip present, and no JPEG (its strips need the page's tables).
    None for any other page, which is decoded whole."""
    if page.is_tiled or page.compression in JPEG:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != planes * -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    return _Shaped(io, src.urls[0], src.params)
