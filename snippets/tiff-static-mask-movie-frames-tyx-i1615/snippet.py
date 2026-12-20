"""A label only: the one mask plane of a movie, presented on every frame of that movie as one array with a t axis.

`urls` names one single-page TIFF, the mask (a plain URL or a zip member), and `params.movie` the multi-page TIFF
movie it belongs to, as the binding writes it for the raw. The array is `tyx`: t as long as the movie has pages
(counted in the movie file, no pixel of which is read), y and x the mask's, which must be the movie's. Every frame
is the same plane: a read names a frame and gets the box of the mask it asks for.

A label is of an integer type, so a mask stored as floats (0.0 and 1.0) is returned as uint8 after every sample was
checked to be a whole number from 0 to 255: no value is rounded, clipped or scaled, and a file with any other value
raises with the values it holds. A mask stored as integers is returned as stored."""
from __future__ import annotations

import operator
import struct
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-static-mask-movie-frames-tyx-i1615"
MOST = 1 << 28                      # samples of a mask plane, which is held whole
TIFFS = (".tif", ".tiff")
ONE = {3: "H", 4: "I", 16: "Q"}     # TIFF field types of a size tag as struct codes: SHORT, LONG, LONG8


class _File:
    """The bytes of one file: by range through io, or from the local copy where it cannot be read by range."""

    def __init__(self, io: IO, url: str):
        self.url, self._io = url, io
        self.path: Path | None = None
        try:
            with io.open(url) as fh:
                self.size = fh.seek(0, 2)
        except NeedsFetch:              # a deflated zip member has no ranges
            self.path = io.fetch(url)
            self.size = self.path.stat().st_size

    def open(self) -> BinaryIO:
        return open(self.path, "rb") if self.path is not None else self._io.open(self.url)


def _read(fh: BinaryIO, url: str, start: int, n: int) -> bytes:
    fh.seek(start)
    data = fh.read(n)
    if len(data) != n:
        raise OSError(f"{url}: {len(data)} of the {n} bytes at {start} were read")
    return data


def _ifd(fh: BinaryIO, file: _File, big: bool, order: str, offset: int) -> tuple[int, tuple]:
    """The IFD at `offset`: where the next one is (0 after the last) and what it says of its page (rows, columns,
    the codes of its tags). ValueError where no IFD is."""
    count, entry, link = ("Q", 20, "Q") if big else ("H", 12, "I")
    head, tail = struct.calcsize(count), struct.calcsize(link)
    if not 8 <= offset <= file.size - head - entry - tail:
        raise ValueError(f"{file.url}: no IFD fits at byte {offset} of {file.size}")
    data = _read(fh, file.url, offset, min(1024, file.size - offset))
    (n,) = struct.unpack_from(order + count, data)
    length = head + n * entry + tail
    if not 0 < n <= 4096 or offset + length > file.size:
        raise ValueError(f"{file.url}: byte {offset} does not start an IFD ({n} tags)")
    if length > len(data):
        data = _read(fh, file.url, offset, length)
    (after,) = struct.unpack_from(order + link, data, head + n * entry)
    codes, sizes = [], {}
    for at in range(head, head + n * entry, entry):
        code, kind, values = struct.unpack_from(order + ("HHQ" if big else "HHI"), data, at)
        codes.append(code)
        if code in (256, 257) and kind in ONE and values == 1:      # ImageWidth, ImageLength: the value is inline
            (sizes[code],) = struct.unpack_from(order + ONE[kind], data, at + entry - (8 if big else 4))
    return after, (sizes.get(257, 0), sizes.get(256, 0), tuple(codes))


def _pages(file: _File, most: int = 0) -> tuple[int, int, int]:
    """How many pages the TIFF has, and the rows and columns of its first: the IFDs of its chain, counted.

    A local copy is walked IFD by IFD. A file read by range is walked too, unless its IFDs are evenly spaced (what
    recording software writes: uncompressed pages of one size): then the IFD that the spacing puts last must be
    there, look like the second and end the chain, and the count is the spacing's. Stops at `most` pages when set."""
    with file.open() as fh:
        head = _read(fh, file.url, 0, 16) if file.size >= 16 else b""
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        version = struct.unpack_from(order + "H", head, 2)[0] if order else 0
        if version not in (42, 43):
            raise ValueError(f"{file.url}: not a TIFF (the file of {file.size} bytes starts {head[:4]!r})")
        big = version == 43
        (at,) = struct.unpack_from(order + ("Q" if big else "I"), head, 8 if big else 4)
        offsets, seen, first, second = [], set(), (0, 0, ()), (0, 0, ())
        while at and not (most and len(offsets) >= most):
            if at in seen:
                raise ValueError(f"{file.url}: the IFD chain comes back to byte {at} after {len(offsets)} pages")
            seen.add(at)
            offsets.append(at)
            at, says = _ifd(fh, file, big, order, at)
            if len(offsets) == 1:
                first = says
            if len(offsets) == 2:
                second = says
            step = offsets[2] - offsets[1] if len(offsets) == 3 else 0
            if file.path is None and step > 0 and at == offsets[2] + step and not most:
                count = 2 + (file.size - 1 - offsets[1]) // step
                try:
                    after, last = _ifd(fh, file, big, order, offsets[1] + (count - 2) * step)
                except ValueError:
                    continue            # no IFD where the spacing puts the last one: walk on
                if after == 0 and last == second:
                    return count, first[0], first[1]
    if not offsets:
        raise ValueError(f"{file.url}: a TIFF without a page")
    return len(offsets), first[0], first[1]


def _listed(names: list[str], most: int = 40) -> str:
    return ", ".join(names[:most]) + (f", ... ({len(names)} in all)" if len(names) > most else "")


def _offers(io: IO, mask: str) -> str:
    """What `movie` can be chosen from: the other TIFF members of the mask's zip, those nearest the mask first."""
    container, _, member = mask.partition("::")
    if not member:
        return (f"{mask} is a plain url, which lists nothing: give the url of the movie this mask belongs to, the "
                "url the binding has for the raw it pairs with")
    names = [n for n in io.list(container)
             if n.lower().endswith(TIFFS) and n != member and not n.startswith("__MACOSX/")
             and not n.rsplit("/", 1)[-1].startswith("._")]
    if not names:
        return f"{container} holds no other TIFF member: give the url of the movie, the raw this label pairs with"
    folders = member.split("/")[:-1]

    def near(name: str) -> tuple[int, str]:
        shared = 0
        for a, b in zip(folders, name.split("/")[:-1]):
            if a != b:
                break
            shared += 1
        return -shared, name

    return (f"the other TIFF members of {container}, those nearest the mask first, each to be given as "
            f"'{container}::<member>': {_listed(sorted(names, key=near))}")


class _Mask:
    axes = "tyx"
    access = "file"                     # any read costs the mask's file, taken and checked whole once
    voxel_size_nm: dict[str, float] | None = None

    def __init__(self, io: IO, url: str, movie: str):
        self._url, self._movie = url, movie
        self._file = _File(io, url)
        pages, _, _ = _pages(self._file, most=2)
        with self._file.open() as fh, tifffile.TiffFile(fh) as tif:     # the first page's tags only
            page = tif.pages[0]
            has = (f"{'2 or more pages' if pages > 1 else '1 page'}, the first {tuple(page.shape)} "
                   f"{page.axes!r} {page.dtype}, compression {page.compression.name}")
            if (pages != 1 or page.dtype is None or len(page.shape) != 2 or page.samplesperpixel != 1
                    or page.dtype.kind not in "fiub"):
                raise ValueError(f"{url}: {has}. {NAME} reads a mask of one page of y x pixels, one sample per "
                                 "pixel (floats that are whole numbers 0..255, or integers), and shows it on every "
                                 "frame of params.movie; it reads no stack, no movie of masks and no RGB picture")
            self._stored = np.dtype(page.dtype)
            ny, nx = (int(v) for v in page.shape)
        if ny * nx > MOST:
            raise ValueError(f"{url}: a mask of {ny} x {nx} pixels is not held whole (at most {MOST})")
        self._has = has
        self.dtype = np.dtype(np.uint8) if self._stored.kind == "f" else self._stored.newbyteorder("=")
        try:
            frames, rows, columns = _pages(_File(io, movie))
        except KeyError as e:           # io: no such member in the zip
            raise ValueError(f"{NAME}: params.movie {movie!r} is not there ({e}). Choose it from {_offers(io, url)}"
                             ) from None
        except ValueError as e:
            raise ValueError(f"{NAME}: params.movie: {e}. It is the multi-page TIFF movie the mask {url} belongs "
                             f"to. Choose it from {_offers(io, url)}") from None
        if (rows, columns) != (ny, nx):
            raise ValueError(f"{NAME}: the mask {url} is {ny} x {nx} (y, x) and the pages of params.movie {movie} "
                             f"are {rows} x {columns} ({frames} pages): the mask is not on that movie's grid, and "
                             f"is not resized. Is it this mask's movie? Choose it from {_offers(io, url)}")
        self.shape = (frames, ny, nx)
        self._plane: np.ndarray | None = None

    def _whole(self) -> np.ndarray:
        """The mask plane in the array's dtype, decoded once; a float plane with every sample checked."""
        if self._plane is None:
            with self._file.open() as fh, tifffile.TiffFile(fh) as tif:
                stored = np.asarray(tif.pages[0].asarray())
            if stored.shape != self.shape[1:]:
                raise ValueError(f"{self._url}: the page decodes as {stored.shape}, not {self.shape[1:]}")
            if stored.dtype.kind == "f":
                with np.errstate(invalid="ignore"):
                    fits = np.isfinite(stored) & (stored >= 0) & (stored <= 255) & (stored == np.floor(stored))
                if not fits.all():
                    values, counts = np.unique(stored[~fits], return_counts=True)
                    found = ", ".join(f"{v!r} ({n} px)" for v, n in zip(values[:12].tolist(), counts[:12].tolist()))
                    raise ValueError(f"{self._url}: a float mask ({self._has}) is presented as uint8 only when "
                                     f"every sample is a whole number from 0 to 255, and {int((~fits).sum())} of "
                                     f"{stored.size} are not: {found}{', ...' if len(values) > 12 else ''}. {NAME} "
                                     "rounds, clips and thresholds nothing; such a file needs a reader that says "
                                     "what its values mean")
            plane = stored.astype(self.dtype)
            if not np.array_equal(plane, stored):       # the cast changed a value: never returned
                raise ValueError(f"{self._url}: the samples do not survive as {self.dtype}")
            self._plane = plane
        return self._plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        frames = self.shape[0]
        if isinstance(region.get("t"), slice) or "t" not in region:
            raise ValueError(f"{self._url}: a read names one frame: t is an index (0..{frames - 1}), got "
                             f"{region.get('t')!r}")
        t = operator.index(region["t"])
        if not 0 <= t < frames:
            raise IndexError(f"{self._url}: frame {t} is not one of the {frames} (0..{frames - 1}) of {self._movie}")
        return np.array(self._whole()[region.get("y", slice(None)), region.get("x", slice(None))])


def _one(io: IO, urls: list[str], what: str) -> str:
    """The one file that `urls` stand for (a glob for what it matches)."""
    found = [url for given in urls for url in io.expand(given)]
    if len(found) != 1:
        raise ValueError(f"{NAME}: {what} must name one file, got {len(found)}: {_listed(found, 20)}")
    return found[0]


def open_array(src: Source, io: IO) -> Array:
    url = _one(io, list(src.urls), "urls (the mask: one single-page TIFF; its movie goes in params.movie)")
    movie = src.params.get("movie")
    if not isinstance(movie, str) or not movie.strip():
        raise ValueError(f"{NAME}: params.movie is needed: the url (plain, or <zip url>::<member>) of the "
                         f"multi-page TIFF movie the mask {url} belongs to, as the binding writes it for the raw "
                         f"this label pairs with; its pages give the label's length along t. Choose it from "
                         f"{_offers(io, url)}")
    movie = _one(io, [movie.strip()], f"params.movie {movie!r}")
    if movie == url:
        raise ValueError(f"{NAME}: params.movie is the mask itself ({url}); it is the movie the mask belongs to. "
                         f"Choose it from {_offers(io, url)}")
    return _Mask(io, url, movie)
