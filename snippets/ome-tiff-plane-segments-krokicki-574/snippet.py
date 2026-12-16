"""One single-image OME-TIFF at a plain HTTP(S) URL, one grey page per plane, as `cyx`, `zcyx`, `zyx` or `yx`,
for a file of hundreds of megabytes to gigabytes on a host that drops connections.

The planes of such a file are the pages (IFDs) of its main chain, and its OME-XML (the first page's
ImageDescription) says which page holds which z and channel. `open_array` reads the header, the first IFD and
the OME-XML, and no other page: in a file written page after page the IFDs lie megabytes apart, so visiting
them all (as tifffile does to list a series) costs one request per page. `read` walks the chain only as far as
the pages it is asked for, checks each of them against the first page, and fetches only the segments (strips,
or tiles) the y/x box overlaps, decoded by tifffile's own segment decoder. Reduced copies in SubIFDs are not
read.

Every read of the file's bytes is tried again, up to ATTEMPTS times and with waits up to 30 s, when it fails in
transit, below tifffile: tifffile never sees a request fail and so cannot take a failed read for the end of the
IFD chain or for a corrupt tag.

`drop_channels` leaves channels out of the c axis by their OME names: an imaging mass cytometry export carries
the acquisition's X, Y and Z columns as its first three channels, which are stage coordinates and not images.
"""
import struct
import time
import xml.etree.ElementTree as ElementTree
from io import RawIOBase
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-tiff-plane-segments-krokicki-574"
WAITS = (1, 2, 4, 8, 16, 30, 30, 30, 30, 30, 30)    # seconds before each further attempt of a read
ATTEMPTS = len(WAITS) + 1        # tries per read
PATIENCE = 600.0                 # seconds after which a read that still fails is not tried again
MAX_TAGS = 4096                  # more entries than this is not an IFD
LISTED = 100                     # channels an error names
TO_NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a refused or dropped connection, a
    proxy's 502 to a CONNECT, a timeout, a body cut short), a 5xx answer, and the harness's plain OSError for a
    body of the wrong length. Told by class name, since a snippet may not import the client. A 429 is not one:
    the harness has already waited as long as the server named."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and status >= 500
    return type(e) is OSError and e.errno is None


def _patient(step: Callable[[], T]) -> T:
    """`step()`, tried up to ATTEMPTS times within PATIENCE while it fails in transit, WAITS apart; any other
    error (BudgetExceeded, HostNotAllowed, NeedsFetch, a 404, this snippet's own) is raised at once."""
    start = time.monotonic()
    for attempt in range(ATTEMPTS):
        try:
            return step()
        except Exception as e:
            if attempt == ATTEMPTS - 1 or not _transient(e) or time.monotonic() - start > PATIENCE:
                raise
            time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


class _File(RawIOBase):
    """The file's bytes by position, each read tried patiently. tifffile reads the file through it; `failed`
    keeps the error of a read that failed for good, which tifffile may report as a corrupt tag or swallow."""

    def __init__(self, io: IO, url: str):
        super().__init__()
        self.url = url
        try:
            self._fh: BinaryIO = _patient(lambda: io.open(url))
        except NeedsFetch:      # a server without Range: staged whole, read the same way
            self._fh = open(_patient(lambda: io.fetch(url)), "rb")
        self.size = self._fh.seek(0, 2)
        self._pos = 0
        self.failed: Exception | None = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.size, self._pos + n)
        if end <= self._pos:
            return b""
        data = self.at(self._pos, end - self._pos)
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: bytearray | memoryview) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def at(self, pos: int, n: int) -> bytes:
        """Bytes pos..pos + n of the file, all of them."""
        fh = self._fh
        try:
            if pos < 0 or n < 0 or pos + n > self.size:
                raise ValueError(f"{self.url}: bytes {pos}..{pos + n} lie outside the file ({self.size} B)")
            data = _patient(lambda: (fh.seek(pos), fh.read(n))[1])
            if len(data) != n:
                raise ValueError(f"{self.url}: {len(data)} of {n} bytes read at {pos}")
        except Exception as e:
            self.failed = e
            raise
        return data


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _Ome:
    """What the OME-XML of the first page says of the file's one image: its sizes, the channel names in c
    order, the voxel size, and the page (IFD of the main chain, from 0) of every plane."""

    def __init__(self, description: str | None, url: str):
        refuse = f"{NAME} reads a single-image OME-TIFF with one grey page per plane"
        if not description or "<OME" not in description[:4096]:
            raise ValueError(f"{url}: the file is not an OME-TIFF (its first page carries no OME-XML), so its "
                             f"pages are not named as z or channel planes; {refuse}")
        try:
            root = ElementTree.fromstring(description)
        except ElementTree.ParseError as e:
            raise ValueError(f"{url}: the OME-XML of the first page does not parse ({e})") from None
        pixels = [el for el in root.iter() if _local(el.tag) == "Pixels"]
        if len(pixels) != 1:
            raise ValueError(f"{url}: the OME-XML describes {len(pixels)} images (Pixels elements), not one; "
                             f"{refuse}")
        px = pixels[0]
        order = px.get("DimensionOrder", "")
        try:
            size = {a: int(px.get(f"Size{a}", "")) for a in "XYZCT"}
        except ValueError:
            size = {}
        if not size or min(size.values()) < 1 or sorted(order) != sorted("XYZCT") or order[:2] != "XY":
            sizes = ", ".join(f"Size{a} {px.get(f'Size{a}')!r}" for a in "XYZCT")
            raise ValueError(f"{url}: the OME-XML's Pixels give {sizes} and DimensionOrder {order!r}, which are "
                             "not five sizes of 1 or more and an order of XY and then Z, C and T")
        if size["T"] != 1:
            raise ValueError(f"{url}: the image has SizeT {size['T']} (SizeZ {size['Z']}, SizeC {size['C']}): "
                             "time is not an axis an array has (c, z, y, x), and this snippet has no param "
                             f"that picks a time point; {refuse}")
        self.nz, self.nc, self.ny, self.nx = size["Z"], size["C"], size["Y"], size["X"]
        channels = [el for el in px if _local(el.tag) == "Channel"]
        samples = [ch.get("SamplesPerPixel", "1") for ch in channels]
        if any(s != "1" for s in samples):
            raise ValueError(f"{url}: the OME-XML's channels have {sorted(set(samples))} samples per pixel: a "
                             f"page is not one channel's plane; {refuse}")
        # the names, when the file gives one Channel element per channel; else none are known
        self.names: list[str] | None = ([ch.get("Name") or "" for ch in channels]
                                        if len(channels) == self.nc else None)
        self.voxel_size_nm: dict[str, float] = {}
        for axis in "zyx":
            value, unit = px.get(f"PhysicalSize{axis.upper()}"), px.get(f"PhysicalSize{axis.upper()}Unit", "µm")
            try:
                if unit in TO_NM and float(value) > 0:          # float(None) raises TypeError
                    self.voxel_size_nm[axis] = float(value) * TO_NM[unit]
            except (TypeError, ValueError):
                pass
        # planes in DimensionOrder (its third letter runs fastest) -> page
        self._stride: dict[str, int] = {}
        total = 1
        for a in order[2:]:
            self._stride[a] = total
            total *= size[a]
        self.pages: dict[int, int] = {}
        data = [el for el in px if _local(el.tag) == "TiffData"]
        files = {child.get("FileName") for el in data for child in el if _local(child.tag) == "UUID"}
        if len(files) > 1:
            raise ValueError(f"{url}: the OME-XML puts the image's planes in {len(files)} files "
                             f"({', '.join(sorted(str(f) for f in files)[:8])}); {refuse}, all in this file")
        if not data:
            self.pages = {i: i for i in range(total)}
        try:
            for el in data:
                start = self.plane(int(el.get("FirstZ", 0)), int(el.get("FirstC", 0)), int(el.get("FirstT", 0)))
                first = int(el.get("IFD", 0))
                count = int(el.get("PlaneCount", 1 if "IFD" in el.attrib else total - start))
                if start < 0 or first < 0 or count < 0:
                    raise ValueError("negative")
                for j in range(min(count, total - start)):
                    self.pages.setdefault(start + j, first + j)
        except ValueError:
            raise ValueError(f"{url}: a TiffData element of the OME-XML has an IFD, PlaneCount or First* that is "
                             "not a number of 0 or more") from None
        missing = total - len(self.pages)
        if missing:
            raise ValueError(f"{url}: the OME-XML's TiffData elements place {len(self.pages)} of the image's "
                             f"{total} planes (SizeZ {self.nz} x SizeC {self.nc}) on pages of this file; "
                             f"{missing} have none")

    def plane(self, z: int, c: int, t: int = 0) -> int:
        """The number of plane (z, c, t) in the image's DimensionOrder."""
        return z * self._stride["Z"] + c * self._stride["C"] + t * self._stride["T"]

    def listed(self) -> str:
        names = self.names or []
        more = f"; ... ({len(names) - LISTED} more)" if len(names) > LISTED else ""
        return "; ".join(f"{i}: {n!r}" for i, n in enumerate(names[:LISTED])) + more


def _picked(sel: int | slice, n: int) -> tuple[range, bool]:
    """The indices `sel` picks on an axis of length n, and whether the axis stays in the result (a slice) or
    is dropped (an integer; IndexError when out of range, like numpy)."""
    if isinstance(sel, slice):
        return range(n)[sel], True
    i = range(n)[sel]
    return range(i, i + 1), False


class _Planes:
    voxel_size_nm: dict[str, float] | None

    def __init__(self, io: IO, url: str, drop: list[str]):
        self._url = url
        self._f = f = _File(io, url)
        try:
            self._tif = tif = self._parsed(lambda: tifffile.TiffFile(f))      # the header and the first IFD
            first = self._parsed(lambda: tif.pages[0])
            ome = _Ome(self._parsed(lambda: getattr(first, "description", None)), url)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url}: not a TIFF this snippet can open ({e})") from None
        self._ome = ome
        if not isinstance(first, tifffile.TiffPage) or first.axes != "YX":
            raise ValueError(f"{url}: the first page has tifffile axes {getattr(first, 'axes', None)!r} "
                             f"{tuple(getattr(first, 'shape', ()))}; {NAME} reads grey pages (YX), one per plane")
        if tuple(first.shape) != (ome.ny, ome.nx):
            raise ValueError(f"{url}: the first page is {tuple(first.shape)} (rows, columns) and the OME-XML "
                             f"says SizeY {ome.ny}, SizeX {ome.nx}")
        self._page_shape, self.dtype = (ome.ny, ome.nx), np.dtype(first.dtype)
        self._chain = [first.offset]            # offsets of the main chain's IFDs, as far as it was walked
        self._ended = False                     # the last of them names no next IFD
        self._pages: dict[int, tifffile.TiffPage] = {}
        self._check(first, 0)
        self._pages[0] = first
        # the channels of the c axis: all of the file's, without those params.drop_channels names
        if drop and ome.names is None:
            raise ValueError(f"{url}: params.drop_channels {drop} cannot be looked up: the OME-XML has no Channel "
                             f"element per channel (SizeC {ome.nc}), so the channels have no names")
        unknown = [name for name in drop if name not in (ome.names or [])]
        if unknown:
            raise ValueError(f"{url}: params.drop_channels names {unknown}, which the file's {ome.nc} channels "
                             f"do not include. By c index: {ome.listed()}")
        self._channels = [c for c in range(ome.nc) if not drop or ome.names[c] not in drop]
        if not self._channels:
            raise ValueError(f"{url}: params.drop_channels {drop} leaves none of the file's {ome.nc} channels. "
                             f"By c index: {ome.listed()}")
        nc = len(self._channels)
        self.axes = ("z" if ome.nz > 1 else "") + ("c" if nc > 1 else "") + "yx"
        self.shape: tuple[int, ...] = tuple(n for n, keep in ((ome.nz, ome.nz > 1), (nc, nc > 1)) if keep) \
            + self._page_shape
        self.voxel_size_nm = {a: nm for a, nm in ome.voxel_size_nm.items() if a in self.axes} or None
        # a y/x box costs the segments it overlaps; a page stored as one segment is fetched and decoded whole
        self.access = "chunk" if len(first.dataoffsets) > 1 else "plane"

    def _parsed(self, step: Callable[[], T]) -> T:
        """`step()`, in which tifffile reads the file: a read that failed for good is raised as itself, whatever
        tifffile made of it."""
        self._f.failed = None
        try:
            result = step()
        except Exception as e:
            if self._f.failed is not None and e is not self._f.failed:
                raise self._f.failed from None
            raise
        if self._f.failed is not None:
            raise self._f.failed
        return result

    def _check(self, page: object, k: int) -> tifffile.TiffPage:
        """`page`, the main chain's page k, checked to be a plane of the image, stored as this snippet reads."""
        url = self._url
        if not isinstance(page, tifffile.TiffPage) or page.axes != "YX":
            raise ValueError(f"{url}: page {k} has tifffile axes {getattr(page, 'axes', None)!r} "
                             f"{tuple(getattr(page, 'shape', ()))}; {NAME} reads grey pages (YX), one per plane")
        if tuple(page.shape) != self._page_shape or np.dtype(page.dtype) != self.dtype:
            raise ValueError(f"{url}: page {k} is {page.dtype} {tuple(page.shape)} and the first page "
                             f"{self.dtype} {self._page_shape}: the pages are not the planes of one image")
        th, tw = page.chunks[:2]
        expected = -(-self._page_shape[0] // th) * -(-self._page_shape[1] // tw)
        if len(page.dataoffsets) != expected or len(page.databytecounts) != expected:
            raise ValueError(f"{url}: page {k} has {len(page.dataoffsets)} segment offsets and "
                             f"{len(page.databytecounts)} byte counts; its {th} x {tw} "
                             f"{'tiles' if page.is_tiled else 'strips'} make {expected}")
        return page

    def _ifd(self, k: int) -> int:
        """The offset of the IFD of page k: the main chain, walked from where it was left, two short reads per
        IFD (its entry count and, after its entries, the next IFD's offset)."""
        f, tiff = self._f, self._tif.tiff
        while len(self._chain) <= k:
            at = self._chain[-1]
            if self._ended:
                raise ValueError(f"{self._url}: the file's IFD chain ends after {len(self._chain)} pages (the "
                                 f"last at byte {at}) and the OME-XML puts a plane on page {k} (from 0)")
            (n,) = struct.unpack(tiff.tagnoformat, f.at(at, tiff.tagnosize))
            if not 1 <= n <= MAX_TAGS:
                raise ValueError(f"{self._url}: no IFD at byte {at}, where page {len(self._chain) - 1}'s is "
                                 f"({n} entries)")
            (following,) = struct.unpack(tiff.offsetformat,
                                         f.at(at + tiff.tagnosize + n * tiff.tagsize, tiff.offsetsize))
            if following == 0:
                self._ended = True
            elif following >= f.size or following in self._chain:
                raise ValueError(f"{self._url}: the IFD of page {len(self._chain) - 1} at byte {at} names byte "
                                 f"{following} as the next IFD, which is "
                                 + ("an IFD already passed" if following in self._chain
                                    else f"outside the file ({f.size} B)"))
            else:
                self._chain.append(following)
        return self._chain[k]

    def _page(self, k: int) -> tifffile.TiffPage:
        """Page k of the main chain; its IFD is read and checked the first time."""
        if k not in self._pages:
            offset = self._ifd(k)

            def parse() -> tifffile.TiffPage:
                self._tif.filehandle.seek(offset)       # a TiffPage is read from where the file stands
                return tifffile.TiffPage(self._tif, index=k)

            try:
                self._pages[k] = self._check(self._parsed(parse), k)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{self._url}: the IFD of page {k} at byte {offset} does not read ({e})") from None
        return self._pages[k]

    def _box(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 of page k, from the segments (strips or tiles) they overlap."""
        page = self._page(k)
        ny, nx = self._page_shape
        th, tw = page.chunks[:2]                # tile, or strip (rows per strip x the page's width)
        across = -(-nx // tw)                   # segments per row of segments
        out = np.full((y1 - y0, x1 - x0), page.nodata, self.dtype)
        for ty in range(y0 // th, (y1 - 1) // th + 1):
            for tx in range(x0 // tw, (x1 - 1) // tw + 1):
                index = ty * across + tx
                offset, count = page.dataoffsets[index], page.databytecounts[index]
                if count == 0:                  # a segment the file does not store: nodata
                    continue
                data = self._f.at(offset, count)
                segment, (_, _, sy, sx, _), (_, h, w, _) = page.decode(data, index, jpegtables=page.jpegtables)
                if (sy, sx) != (ty * th, tx * tw) or segment is None:
                    raise ValueError(f"{self._url}: segment {index} of page {k} decodes to y {sy}, x {sx}, not "
                                     f"to y {ty * th}, x {tx * tw} where its index puts it")
                h, w = min(h, ny - sy), min(w, nx - sx)         # an edge tile is stored padded
                a, b = max(y0, sy), min(y1, sy + h)
                c, d = max(x0, sx), min(x1, sx + w)
                out[a - y0:b - y0, c - x0:d - x0] = np.asarray(segment).reshape(
                    segment.shape[-3], segment.shape[-2])[a - sy:b - sy, c - sx:d - sx]
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self._page_shape
        rows, keep_y = _picked(region.get("y", slice(None)), ny)
        cols, keep_x = _picked(region.get("x", slice(None)), nx)
        zs, keep_z = _picked(region.get("z", slice(None)), self._ome.nz) if "z" in self.axes else (range(1), False)
        cs, keep_c = (_picked(region.get("c", slice(None)), len(self._channels)) if "c" in self.axes
                      else (range(1), False))
        out = np.empty((len(zs), len(cs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
            for i, z in enumerate(zs):
                for j, c in enumerate(cs):
                    box = self._box(self._ome.pages[self._ome.plane(z, self._channels[c])], y0, y1, x0, x1)
                    if rows.step != 1:
                        box = box[np.asarray(rows) - y0]
                    if cols.step != 1:
                        box = box[:, np.asarray(cols) - x0]
                    out[i, j] = box
        return out[tuple(slice(None) if keep else 0 for keep in (keep_z, keep_c, keep_y, keep_x))]


def open_array(src: Source, io: IO) -> Array:
    drop = src.params.get("drop_channels")
    if drop is None:
        drop = []
    if not isinstance(drop, (list, tuple)) or any(not isinstance(name, str) for name in drop):
        raise ValueError(f"params.drop_channels must be a list of channel names as the file's OME-XML writes "
                         f"them (Channel/@Name), got {drop!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1]:
        raise ValueError(f"{NAME} reads one OME-TIFF at one plain url (no glob, no zip member), got "
                         f"{list(src.urls)}")
    return _Planes(io, src.urls[0], list(drop))
