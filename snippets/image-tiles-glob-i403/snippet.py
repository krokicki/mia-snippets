"""One image per file (PNG, JPEG or single-image TIFF, told apart by the file's first bytes), from zip members or
directory files chosen by glob (or listed one by one), stacked along z. A colour file's samples are exposed as
a `c` axis (`zcyx`), so no colour is lost; `samples: grey` instead returns one plane from a file whose samples
are identical copies (a class map or grey image saved as RGB) and raises when they differ.

As image-tiles-glob-krokicki-344, plus what a set of tens of thousands of files needs when one of them is bad:

- a file whose bytes cannot be decoded is named. A TIFF whose bytes hold no page (its header's first-IFD offset
  lies at or past their end; tifffile: 'invalid offset to first page', then a bare IndexError from `series[0]`),
  or any other failure of the decoder, raises a ValueError with the URL, the number of bytes read, the size the
  file handle states and the header's first-IFD offset;
- before it raises, the file is read once more by the other path (`io.fetch(url)` after `io.open(url).read()`)
  and that read is used when it decodes; the error says whether the two reads agree;
- `exclude` drops files by name from the expansion of the urls.

Values are returned as the decoder gives them, e.g. the class ids of a mask PNG. Files are opened lazily:
`open_array` reads the first file only; `read` fetches the files it needs, one file per z plane.
"""
import difflib
import logging
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path
from typing import Callable, NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("grey",)
INTEGERS = ("int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64")
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
OPEN, FETCH = "io.open(url).read()", "io.fetch(url)"
LOG = logging.getLogger("image-tiles-glob-i403")


class _Damaged(ValueError):
    """The bytes read are not a whole file of their format; the message says what failed, without the URL."""


class _Read(NamedTuple):
    """One read of a file."""
    data: bytes
    how: str                    # OPEN or FETCH
    stated: int | None          # the size the handle of io.open states (fh.seek(0, 2))
    path: str | None            # the local file the bytes came from, when they came from one
    no_range: str | None        # why io.open could not read the file (NeedsFetch), when it could not


def _sis_bands_are_samples(tif: tifffile.TiffFile) -> bool:
    """An Olympus SIS file of one RGB page whose OlympusINI tag (`[Dimension] Band=3`) names the page's three
    samples as bands. tifffile puts the tag's dimensions in front of the page's, so its series is CYXS
    (3, Y, X, 3), three pages, where the file holds one. The page is the whole image."""
    if len(tif.series) != 1 or len(tif.pages) != 1:
        return False
    s, page = tif.series[0], tif.pages[0]
    return (s.kind == "sis" and page.axes == "YXS" and s.axes == "CYXS"
            and tuple(s.shape) == (page.shape[2],) + tuple(page.shape))


def _tiff(data: bytes, url: str) -> np.ndarray:
    """The TIFF's one image. Bytes without a page or series, and anything tifffile raises on them, are
    `_Damaged`; a file that is whole and not one image is refused by a plain ValueError."""
    end = 0     # where the first page's pixel data end, as its IFD states
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            if len(tif.pages) == 0:     # tif.series[0] would be a bare IndexError
                raise _Damaged("the TIFF holds no page in these bytes")
            page = tif.pages[0]
            end = max((o + n for o, n in zip(page.dataoffsets, page.databytecounts) if n), default=0)
            if len(tif.series) == 0:
                raise _Damaged(f"tifffile finds {len(tif.pages)} page(s) and no series in these bytes")
            s = tif.series[0]
            if len(tif.series) == 1 and s.axes in ("YX", "YXS"):
                return s.asarray()
            if _sis_bands_are_samples(tif):
                return page.asarray()
            refusal = (
                f"{url}: a TIFF of {len(tif.pages)} page(s) and {len(tif.series)} series; tifffile reads "
                f"series 0 ({s.kind}) as axes {s.axes!r} {tuple(s.shape)} and page 0 as {page.axes!r} "
                f"{tuple(page.shape)}. This snippet reads a file that is one image: a single YX or YXS (RGB) "
                "series, or the one YXS page of an Olympus SIS file whose band count repeats the page's "
                "samples (series CYXS (S, Y, X, S)); see tiff-zip-member for stacks")
    except (_Damaged, MemoryError):
        raise
    except Exception as e:      # whatever tifffile or a codec makes of bytes that are cut or damaged
        cut = f"; the first page's pixel data end at byte {end} by its IFD" if end > len(data) else ""
        raise _Damaged(f"tifffile raised {type(e).__name__}: {e}{cut}") from e
    raise ValueError(refusal)


def _decode(data: bytes, url: str) -> np.ndarray:
    """The file's one image as (Y, X) or (Y, X, S), by its magic bytes (a zip member's name is not trusted)."""
    if data[:8] == PNG:
        # IHDR follows the signature: byte 24 is the bit depth, byte 25 the colour type (3 = palette)
        if len(data) < 26:
            raise _Damaged("the bytes end inside the PNG header")
        if data[25] == 3 or data[24] < 8:
            raise ValueError(f"{url}: a palette or 1/2/4-bit PNG; the decoder would replace the stored indices "
                             "by palette colours or rescale them to 0..255, so this snippet does not read it")
        a = _codec(imagecodecs.png_decode, data)
    elif data[:3] == JPEG:
        a = _codec(imagecodecs.jpeg_decode, data)
    elif data[:4] in TIFF:
        a = _tiff(data, url)
    else:
        raise ValueError(f"{url}: not a PNG, JPEG or TIFF file: {len(data)} bytes, header={data[:8]!r}")
    a = np.asarray(a)
    if a.ndim not in (2, 3):
        raise ValueError(f"{url}: decoded to shape {a.shape}, not (Y, X) or (Y, X, S)")
    return a


def _codec(decode: Callable[[bytes], np.ndarray], data: bytes) -> np.ndarray:
    try:
        return decode(data)
    except MemoryError:
        raise
    except Exception as e:
        raise _Damaged(f"imagecodecs raised {type(e).__name__}: {e}") from e


def _whole(got: _Read, url: str) -> np.ndarray:
    """The image of one read; `_Damaged` when fewer bytes came than the handle states, or they do not decode."""
    if got.stated is not None and len(got.data) != got.stated:
        raise _Damaged(f"{len(got.data)} bytes came where the file handle states {got.stated}")
    return _decode(got.data, url)


def _read(io: IO, url: str) -> _Read:
    """The file's bytes: by range through io.open, or staged whole when that raises NeedsFetch (a deflated
    member, a server without Range)."""
    try:
        with io.open(url) as fh:
            stated = fh.seek(0, 2)
            fh.seek(0)
            return _Read(fh.read(), OPEN, stated, _local(getattr(fh, "name", None)), None)
    except NeedsFetch as e:
        return _fetched(io, url, str(e))


def _fetched(io: IO, url: str, no_range: str | None) -> _Read:
    path = io.fetch(url)
    return _Read(path.read_bytes(), FETCH, None, str(path), no_range)


def _local(name: object) -> str | None:
    """The path of a handle that is a local file (io.open hands one out for a file the harness has whole)."""
    return str(name) if isinstance(name, (str, Path)) else None


def _header(data: bytes) -> str:
    """What a TIFF header says of its first IFD against the bytes read; '' for another format."""
    if data[:4] not in TIFF:
        return ""
    order, big = "<" if data[:2] == b"II" else ">", data[2:4] in (b"+\x00", b"\x00+")
    kind = f"{'little' if order == '<' else 'big'}-endian {'BigTIFF' if big else 'classic TIFF'}"
    if len(data) < (16 if big else 8):
        return f" The bytes end inside the {kind} header."
    offset = struct.unpack(order + "Q", data[8:16])[0] if big else struct.unpack(order + "I", data[4:8])[0]
    where = "at or past the end of" if offset >= len(data) else "inside"
    return f" Its {kind} header puts the first IFD at byte {offset}, {where} the {len(data)} bytes read."


def _report(url: str, first: _Read, why: str, tail: str) -> str:
    stated = "" if first.stated is None else f"; the file handle states a size of {first.stated} bytes"
    source = "" if first.path is None else f", from the local file {first.path}"
    return (f"{url}: cannot be decoded as one image: {why}. {len(first.data)} bytes were read by "
            f"{first.how}{source}{stated}.{_header(first.data)} {tail} To bind the array without this file, "
            f"name it in params.exclude: [{_names(url)[-1]!r}]")


class _Tiles:
    def __init__(self, io: IO, urls: list[str], samples: str | None, dtype: np.dtype | None):
        self._io, self._urls, self._samples, self._dtype = io, urls, samples, dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last file decoded: c planes are read one by one
        first = self._load(0)                               # (Y, X) or (C, Y, X); every file must match
        self._plane_shape, self.dtype = first.shape, np.dtype(first.dtype)
        self.axes = ("z" if len(urls) > 1 else "") + ("cyx" if first.ndim == 3 else "yx")
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + first.shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, read by
        self.voxel_size_nm = None       # range (stored member, plain url) or staged (deflated member)
        self._last = (0, first)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) or (C, Y, X), checked against file 0."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        a = self._load(k)
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            hint = ""
            if a.shape == self._plane_shape and a.dtype.kind in "iu" and self.dtype.kind in "iu":
                hint = "; params.dtype reads integer files of different dtypes as one"
            raise ValueError(f"{self._urls[k]}: {a.dtype} {a.shape} differs from the first file's "
                             f"{self.dtype} {self._plane_shape} (c, y, x); all files of one array must agree"
                             + hint)
        self._last = (k, a)
        return a

    def _load(self, k: int) -> np.ndarray:
        url = self._urls[k]
        first = _read(self._io, url)
        try:
            a = _whole(first, url)
        except _Damaged as e:
            a = self._again(url, first, e)
        a = self._cast(a, url)
        if a.ndim == 2:
            return a
        if self._samples == "grey":
            if not np.array_equal(a, np.broadcast_to(a[:, :, :1], a.shape)):
                raise ValueError(f"{url}: samples differ, so this is not a grey image or class map stored as "
                                 "RGB; drop params.samples to read the samples as a c axis")
            return a[:, :, 0]
        return np.ascontiguousarray(np.moveaxis(a, 2, 0))

    def _again(self, url: str, first: _Read, error: _Damaged) -> np.ndarray:
        """The image from a second read of a file whose first read is damaged, by the path the first did not
        take; a ValueError that names the file and both reads when there is none or it is no better."""
        why = str(error)
        if first.how == FETCH:      # io.open raised NeedsFetch, so the staged file is the only way to the bytes
            raise ValueError(_report(url, first, why, "There is no second way to read it: io.open cannot read "
                                     f"this file by range ({first.no_range}).")) from error
        try:
            second = _fetched(self._io, url, None)
        except (BudgetExceeded, HostNotAllowed):    # the job's limits are the harness's to report
            raise
        except Exception as e:
            raise ValueError(_report(url, first, why, f"A second read, by {FETCH}, failed: "
                                     f"{type(e).__name__}: {e}.")) from e
        if second.data == first.data:
            if first.path is not None and first.path == second.path:
                tail = (f"A second read, by {FETCH}, is of the same local file, so it says nothing new: the copy "
                        "the harness holds for this URL is short or damaged, and only a fresh download can tell "
                        "whether the server's copy is.")
            else:
                tail = (f"A second read, by {FETCH}, gave the same {len(second.data)} bytes: both reads agree, "
                        "so the copy the server sends is short or damaged, not one transfer.")
            raise ValueError(_report(url, first, why, tail)) from error
        try:
            a = _whole(second, url)
        except _Damaged as e:
            raise ValueError(_report(
                url, first, why, f"A second read, by {FETCH}, gave {len(second.data)} bytes that differ from the "
                f"first read's and cannot be decoded either: {e}.{_header(second.data)}")) from e
        LOG.warning("%s: the first read (%s, %d bytes) could not be decoded: %s. A second read by %s gave %d "
                    "bytes that decode, and is used", url, first.how, len(first.data), why, FETCH, len(second.data))
        return a

    def _cast(self, a: np.ndarray, url: str) -> np.ndarray:
        """`a` in params.dtype, every value kept: a file with a value outside that dtype raises."""
        want = self._dtype
        if want is None or a.dtype == want:
            return a
        if a.dtype.kind not in "iu":
            raise ValueError(f"{url}: the file's dtype is {a.dtype}; params.dtype converts integer files only")
        if not np.can_cast(a.dtype, want) and a.size:       # the file's dtype reaches beyond `want`: look
            lo, hi, info = int(a.min()), int(a.max()), np.iinfo(want)
            if lo < info.min or hi > info.max:
                raise ValueError(f"{url}: {a.dtype} values {lo}..{hi} do not fit params.dtype {want.name} "
                                 f"({info.min}..{info.max}); name a dtype that holds every file's values")
        return a.astype(want)


def _names(url: str) -> tuple[str, ...]:
    """What `exclude` is matched against: the file's name (its last path component, as the url spells it) and,
    for a zip member, its whole member path."""
    i = url.find("::", url.find("://") + 3)
    path = url if i < 0 else url[i + 2:]
    name = path.rsplit("/", 1)[-1]
    return (name,) if i < 0 or name == path else (name, path)


def _expand(urls: tuple[str, ...], io: IO, exclude: list[str]) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls. Files that a pattern of `exclude` names are then dropped."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if not exclude:
        return out
    names = [_names(u) for u in out]
    unused = [p for p in exclude if not any(fnmatchcase(n, p) for ns in names for n in ns)]
    if unused:
        every = [ns[-1] for ns in names]
        near = {p: difflib.get_close_matches(p, every, n=5) for p in unused}
        shown = every if len(every) <= 12 else every[:8] + ["..."] + every[-2:]
        raise ValueError(f"params.exclude: {unused} match(es) no file of the urls. A pattern is matched (fnmatch, "
                         "case-sensitive) against a file's name and, for a zip member, its whole member path. "
                         f"Nearest names: {near}. The urls stand for {len(every)} file(s): {shown}")
    kept = [u for u, ns in zip(out, names) if not any(fnmatchcase(n, p) for p in exclude for n in ns)]
    if not kept:
        raise ValueError(f"params.exclude {exclude} drops all {len(out)} file(s) of the urls")
    return kept


def open_array(src: Source, io: IO) -> Array:
    samples = src.params.get("samples")
    if samples is not None and samples not in MODES:
        raise ValueError(f"params.samples must be one of {MODES}, got {samples!r}")
    dtype = src.params.get("dtype")
    if dtype is not None and dtype not in INTEGERS:
        raise ValueError(f"params.dtype must be one of {INTEGERS}, got {dtype!r}")
    exclude = src.params.get("exclude")
    if exclude is not None and not (isinstance(exclude, list) and exclude
                                    and all(isinstance(p, str) and p for p in exclude)):
        raise ValueError("params.exclude must be a list of file names or globs over file names, "
                         f"e.g. ['r01c01f01p01-ch1sk1fk1fl1.tiff'], got {exclude!r}")
    return _Tiles(io, _expand(src.urls, io, exclude or []), samples, None if dtype is None else np.dtype(dtype))
