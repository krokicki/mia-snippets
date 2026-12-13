"""One image per TIFF file, each file holding exactly one IFD, from zip members or directory files chosen by glob
(or listed one by one), stacked along z: one file per z plane.

Written for single-image TIFFs that tifffile refuses to open. A file saved by an early Zeiss confocal program
(Software `ZIF 1.81 MAR-93`) carries the private tag 34412 that later became CZ_LSMINFO. tifffile takes that tag
as proof of an LSM 5 file, which interleaves images with thumbnails, and looks at a second IFD while it opens
the file; these files have one, so `TiffFile(...)` ends in a bare `IndexError: index out of range`. Apart from
that tag they are baseline TIFF (uncompressed strips, 8-bit grey, or three samples stored as separate planes).

So this snippet reads the IFDs itself before tifffile sees the file: it counts them, tells tifffile not to
treat the file as LSM (a file of one IFD has no thumbnails to skip), and names the file's tags in every error
it raises. The pixels are decoded by tifffile from the one IFD, so an ordinary one-image TIFF (PackBits, LZW,
Deflate, RGB) reads here too.

A file's samples are a `c` axis (`zcyx`), in the file's order, whether they are stored interleaved or as
separate planes. `sample: <k>` returns one of them and the array has no `c` axis: for a file whose samples are
unlike channels of which one is the image wanted. Values are returned as stored.

`open_array` reads the first file's header and decodes nothing; `read` fetches and decodes the files it needs.
"""
import struct
from io import BytesIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
APPLEDOUBLE = b"\x00\x05\x16\x07"
CZ_LSMINFO = 34412
INTS = {1: "B", 3: "H", 4: "I", 13: "I", 16: "Q", 18: "Q"}      # BYTE, SHORT, LONG, IFD, LONG8, IFD8
SHOWN_INTS, SHOWN_CHARS, SHOWN_TAGS, SHOWN_IFDS = 8, 48, 24, 2  # how much of a file an error quotes
NAMED = {256: "ImageWidth", 257: "ImageLength", 258: "BitsPerSample", 259: "Compression",
         262: "PhotometricInterpretation", 277: "SamplesPerPixel", 284: "PlanarConfiguration", 339: "SampleFormat",
         32997: "ImageDepth", 271: "Make", 272: "Model", 305: "Software"}
Tags = dict[int, str | tuple[int, ...] | None]


def _value(data: bytes, bo: str, typ: int, count: int, pos: int, room: int) -> str | tuple[int, ...] | None:
    """A tag's value where it is ASCII or unsigned integers (its first characters or numbers), else None."""
    if typ != 2 and typ not in INTS:
        return None
    size = 1 if typ == 2 else struct.calcsize(INTS[typ])
    n = min(count, SHOWN_CHARS if typ == 2 else SHOWN_INTS)
    if size * count > room:                                     # the field holds an offset to the value
        (pos,) = struct.unpack_from(bo + ("Q" if room == 8 else "I"), data, pos)
    if pos + size * n > len(data):
        return None
    if typ == 2:
        return data[pos:pos + n].split(b"\0")[0].decode("latin-1")
    return struct.unpack_from(bo + INTS[typ] * n, data, pos)


def _ifds(data: bytes, url: str) -> list[Tags]:
    """Every IFD of a classic TIFF or BigTIFF as {tag: value}, read here and not by tifffile, so that an error
    can say what the file holds where tifffile stops. Raises on an IFD that lies outside the file."""
    bo = "<" if data[:2] == b"II" else ">"
    big = data[:4] in TIFF[2:]
    ifds: list[Tags] = []
    try:
        if big:
            offsize, zero, off = struct.unpack_from(bo + "HHQ", data, 4)
            if (offsize, zero) != (8, 0):
                raise ValueError(f"{url}: a BigTIFF header with offset size {offsize}, {zero} (8, 0 expected)")
        else:
            (off,) = struct.unpack_from(bo + "I", data, 4)
        count_fmt, word, room = (bo + "Q", 8, 8) if big else (bo + "H", 2, 4)
        entry = 4 + 2 * room                                    # tag, type, count, value or offset
        seen: set[int] = set()
        while off:
            if off in seen:
                raise ValueError(f"{url}: the IFD chain returns to offset {off} after IFD {len(ifds) - 1}")
            seen.add(off)
            (n,) = struct.unpack_from(count_fmt, data, off)
            tags: Tags = {}
            for i in range(n):
                p = off + word + i * entry
                tag, typ = struct.unpack_from(bo + "HH", data, p)
                (count,) = struct.unpack_from(bo + ("Q" if big else "I"), data, p + 4)
                tags[tag] = _value(data, bo, typ, count, p + 4 + room, room)
            ifds.append(tags)
            (off,) = struct.unpack_from(bo + ("Q" if big else "I"), data, off + word + n * entry)
    except struct.error:
        raise ValueError(f"{url}: a TIFF header, but IFD {len(ifds)} lies outside the file's {len(data)} bytes "
                         "(a cut or damaged file)") from None
    return ifds


def _ifd_text(tags: Tags) -> str:
    """One IFD for an error: the tags that decide how it reads, by name, and the numbers of the others."""
    parts = []
    for tag, name in NAMED.items():
        if tag in tags:
            v = tags[tag]
            parts.append(f"{name} {v!r}" if isinstance(v, str) else
                         f"{name} {','.join(map(str, v))}" if v is not None else f"{name} (not read)")
    others = sorted(t for t in tags if t not in NAMED)
    if others:
        more = f", ... ({len(others)} in all)" if len(others) > SHOWN_TAGS else ""
        parts.append("other tags " + ", ".join(str(t) + (" (the Zeiss LSM block)" if t == CZ_LSMINFO else "")
                                               for t in others[:SHOWN_TAGS]) + more)
    return ", ".join(parts) or "no tags"


def _file_text(ifds: list[Tags]) -> str:
    """What the file holds, for an error."""
    if not ifds:
        return "no IFD"
    text = "; ".join(f"IFD {i}: {_ifd_text(t)}" for i, t in enumerate(ifds[:SHOWN_IFDS]))
    return f"{len(ifds)} IFD{'s' if len(ifds) > 1 else ''}; {text}" + ("; ..." if len(ifds) > SHOWN_IFDS else "")


def _decode(data: bytes, url: str, sample: int | None, pixels: bool) -> tuple[tuple[int, ...], np.dtype,
                                                                             np.ndarray | None]:
    """The file's one image as its shape, (Y, X) or (S, Y, X), its dtype and, when `pixels`, the array. With
    `sample` the shape is (Y, X): that sample alone."""
    if data[:4] not in TIFF:
        hint = ("; this is the AppleDouble file a Mac archive keeps beside a file (__MACOSX/.../._<name>): "
                "write the glob so that it starts at the image folder") if data[:4] == APPLEDOUBLE else ""
        raise ValueError(f"{url}: not a TIFF file: header={data[:8]!r}{hint}")
    ifds = _ifds(data, url)
    what = _file_text(ifds)
    if len(ifds) != 1:
        raise ValueError(f"{url}: this snippet reads TIFF files of one IFD, one image each; this file holds "
                         f"{what}. A file of several IFDs is a stack, a pyramid or an image with thumbnails, "
                         "which tiff-zip-member and the pyramid readers take")
    a = None
    try:
        # is_lsm=False: tag 34412 in a file of one IFD is not an LSM 5 file, whose second IFD tifffile would
        # look for while opening (the IndexError this snippet was written for)
        with tifffile.TiffFile(BytesIO(data), is_lsm=False) as tif:
            page = tif.pages[0]
            if page.dtype is None:
                raise ValueError("no numpy dtype for its BitsPerSample and SampleFormat")
            axes, shape, dtype = page.axes, tuple(page.shape), np.dtype(page.dtype)
            in_series = sum(s.size for s in tif.series)
            if pixels:
                a = np.asarray(page.asarray())
    except MemoryError:                                         # the job's memory limit: reported as it is
        raise
    except Exception as e:
        raise ValueError(f"{url}: tifffile could not read this file ({type(e).__name__}: {e}). "
                         f"It holds {what}") from e
    if in_series != int(np.prod(shape)):
        raise ValueError(f"{url}: the one IFD describes {shape} ({axes}), {int(np.prod(shape))} values, but the "
                         f"file's own metadata (ImageJ's or tifffile's) says it holds {in_series}: several images "
                         f"behind one IFD, which this snippet does not read. It holds {what}")
    if axes not in ("YX", "YXS", "SYX"):
        raise ValueError(f"{url}: tifffile axes {axes!r} {shape}; this snippet reads YX, YXS and SYX images. "
                         f"The file holds {what}")
    if a is not None and (a.shape != shape or a.dtype != dtype):
        raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, the IFD says {dtype} {shape}. It holds {what}")
    if axes == "YXS":                                           # samples first, as SYX stores them
        shape = (shape[2], shape[0], shape[1])
        a = None if a is None else np.ascontiguousarray(np.moveaxis(a, 2, 0))
    if dtype == np.dtype(bool):                                 # a 1-bit image: its stored 0/1
        dtype = np.dtype(np.uint8)
        a = None if a is None else a.astype(np.uint8)
    if sample is None:
        return shape, dtype, a
    if len(shape) == 2:
        raise ValueError(f"{url}: params.sample is {sample}, but the file has one sample per pixel and nothing "
                         f"to choose from; drop params.sample. It holds {what}")
    if not 0 <= sample < shape[0]:
        if a is None:                                           # an error path: decode once, to say what each holds
            a = _decode(data, url, None, True)[2]
        ranges = "; ".join(f"sample {k}: values {int(p.min())}..{int(p.max())}, mean {float(p.mean()):.1f}"
                           if p.dtype.kind in "iu" else f"sample {k}: {p.dtype}" for k, p in enumerate(a))
        raise ValueError(f"{url}: params.sample {sample} does not fit: the file has {shape[0]} samples, "
                         f"0 to {shape[0] - 1} ({ranges}). It holds {what}")
    return shape[1:], dtype, None if a is None else a[sample]


class _Tiles:
    def __init__(self, io: IO, urls: list[str], sample: int | None):
        self._io, self._urls, self._sample = io, urls, sample
        self._last: tuple[int, np.ndarray] | None = None    # the last file decoded: c planes are read one by one
        self._plane_shape, self.dtype, _ = self._load(0, pixels=False)      # (Y, X) or (C, Y, X), from the header
        self.axes = ("z" if len(urls) > 1 else "") + ("cyx" if len(self._plane_shape) == 3 else "yx")
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, read by
        self.voxel_size_nm = None       # range (stored member, plain url) or staged (deflated member)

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
        shape, dtype, a = self._load(k, pixels=True)
        if shape != self._plane_shape or dtype != self.dtype:
            raise ValueError(f"{self._urls[k]}: {dtype} {shape} differs from the first file's {self.dtype} "
                             f"{self._plane_shape} ({self._urls[0]}); all files of one array must agree, so "
                             "bind files of another size, dtype or sample count as an array of their own")
        self._last = (k, a)
        return a

    def _load(self, k: int, pixels: bool) -> tuple[tuple[int, ...], np.dtype, np.ndarray | None]:
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        return _decode(data, url, self._sample, pixels)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    sample = src.params.get("sample")
    if sample is not None and (isinstance(sample, bool) or not isinstance(sample, int) or sample < 0):
        raise ValueError(f"params.sample must be the 0-based number of one sample (0, 1, 2, ...), got {sample!r}")
    return _Tiles(io, _expand(src.urls, io), sample)
