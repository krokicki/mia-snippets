"""One time point of a volume kept as one multi-page TIFF per z plane (and channel), found without the IFD chain.

Written for the SDT-4D two-photon data (Zenodo 24297361): 26 plain BigTIFFs of 1 GB, one per channel and z plane
(`ch<c>_..._slice<NNN>.tif`), each 1998 uncompressed one-strip 512 x 512 int16 pages that are time points. The
pages lie evenly in the file: a page's pixels, then its IFD, every 524,524 bytes. A reader that walks the chain of
IFDs asks for nearly every 1 MiB block of the file to learn where page 999 is; the first IFD says it already.

Of the first file of the volume `open_array` reads the header and the first IFD (one block) and takes from them

- the page: width, height, type, one uncompressed strip, and where its pixels start;
- the stride: the distance from the first IFD to the one it names as next;
- the number of pages: the file's size from the first page on, divided by the stride. It must divide.

Page `t` then starts at the first page's start + t x stride, and its IFD lies at the first IFD + t x stride. That
IFD is read with the first rows read of a file, in the same request (it lies behind the page's pixels, in a block
the page needs anyway), and must describe the same page at the computed place and name the IFD one stride on as
next (none after the last page). A file whose pages are not spaced so is refused there, with what was found.

zenodo.org limits requests, so the other files are not opened with the array: each is opened at its first read
(one HEAD, one range request), must have the first file's size, and is held to the first file's layout by the
check of its IFD at the computed place.

An Array has no time axis: `params.t` fixes the time point. The urls are the files of one volume. The last run of
digits of a file's name is its z plane number (`slice007` is 7) and the rest of the name is its channel; the files
of one channel are the z planes in the order of their numbers, the channels are in the order of their names. One
channel is `zyx`, several are `czyx`."""
from __future__ import annotations

import operator
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 12                      # entries of a list that an error spells out
MAX_TAGS = 4096                 # an IFD with more entries is not one
# TIFF field types -> (bytes of one value, struct code of a whole number or None)
TYPES = {1: (1, "B"), 2: (1, None), 3: (2, "H"), 4: (4, "I"), 5: (8, None), 6: (1, "b"), 7: (1, None), 8: (2, "h"),
         9: (4, "i"), 10: (8, None), 11: (4, None), 12: (8, None), 13: (4, "I"), 16: (8, "Q"), 17: (8, "q"),
         18: (8, "Q")}
WIDTH, LENGTH, BITS, COMPRESSION, STRIP_OFFSETS, SAMPLES, STRIP_COUNTS, TILE_WIDTH, SAMPLE_FORMAT = (
    256, 257, 258, 259, 273, 277, 279, 322, 339)
KINDS = {1: "u", 2: "i", 3: "f"}                    # SampleFormat -> numpy kind
NUMBER = re.compile(r"\d+(?=\D*$)")                 # the last run of digits


def _file_name(url: str) -> str:
    """The file's name: of the member for `<zip>::<member>`, else of the url's path (no query)."""
    path = url.split("::", 1)[1] if "::" in url else url.split("#", 1)[0].split("?", 1)[0]
    return path.rstrip("/").rsplit("/", 1)[-1]


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _runs(values: list[int]) -> str:
    """Sorted whole numbers as runs: '1..13' or '1..4, 6, 9..13'."""
    runs: list[list[int]] = []
    for v in sorted(set(values)):
        if runs and v == runs[-1][1] + 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    return _some([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _natural(text: str) -> list[tuple[int, int, str]]:
    """A sort key that orders the numbers in a name by value: ch2 before ch10."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", text) if p]


def _exactly(fh: BinaryIO, at: int, n: int, url: str, what: str) -> bytes:
    fh.seek(at)
    data = fh.read(n)
    if len(data) != n:
        raise ValueError(f"{url}: the file ends inside {what} (bytes {at}..{at + n - 1}, {len(data)} of {n} read)")
    return data


class _Ifd:
    """The entries of the IFD at byte `at` of a file, parsed from `data`, the file's bytes from `base` on:
    tag -> (field type, count, value field as stored), and the offset of the next IFD."""

    def __init__(self, data: bytes, base: int, at: int, order: str, big: bool, url: str, what: str):
        self.at, self.order, self.big = at, order, big
        count_size, entry_size, self.field = (8, 20, 8) if big else (2, 12, 4)
        lo = at - base
        if lo < 0 or lo + count_size > len(data):
            raise ValueError(f"{url}: {what} at byte {at} lies outside the bytes read for it")
        n = struct.unpack_from(order + ("Q" if big else "H"), data, lo)[0]
        self.size = count_size + n * entry_size + self.field
        if not 0 < n <= MAX_TAGS or lo + self.size > len(data):
            raise ValueError(f"{url}: {what} at byte {at} is not the IFD expected there (it would have {n} entries)")
        self.entries: dict[int, tuple[int, int, bytes]] = {}
        for i in range(n):
            entry = lo + count_size + i * entry_size
            tag, kind, count = struct.unpack_from(order + ("HHQ" if big else "HHI"), data, entry)
            self.entries[tag] = (kind, count, data[entry + entry_size - self.field:entry + entry_size])
        self.next = struct.unpack_from(order + ("Q" if big else "I"), data, lo + self.size - self.field)[0]

    def stored_at(self, tag: int) -> int | None:
        """The offset of a tag's values when they do not fit its value field, else None."""
        kind, count, field = self.entries[tag]
        if TYPES.get(kind, (1, None))[0] * count <= self.field:
            return None
        return struct.unpack(self.order + ("Q" if self.big else "I"), field)[0]

    def number(self, tag: int, default: int | None = None) -> int | None:
        """The one whole number a tag holds; `default` for a tag the IFD lacks, None for any other value."""
        if tag not in self.entries:
            return default
        kind, count, field = self.entries[tag]
        code = TYPES.get(kind, (0, None))[1]
        if count != 1 or code is None:
            return None
        return struct.unpack_from(self.order + code, field)[0]


class _Page:
    """What an IFD says of its page, as far as reading it by range needs: width, height, type and offset."""

    def __init__(self, ifd: _Ifd, url: str, what: str):
        e = ifd.entries
        if TILE_WIDTH in e or STRIP_OFFSETS not in e:
            raise ValueError(f"{url}: {what} is not in strips (tiled, or without StripOffsets: tags {sorted(e)}); "
                             f"it is not read")
        width, height = ifd.number(WIDTH), ifd.number(LENGTH)
        bits, kind = ifd.number(BITS, 1), KINDS.get(ifd.number(SAMPLE_FORMAT, 1) or 0)
        samples, compression = ifd.number(SAMPLES, 1), ifd.number(COMPRESSION, 1)
        if not width or not height:
            raise ValueError(f"{url}: {what} states no size (ImageWidth {width}, ImageLength {height})")
        if samples != 1:
            raise ValueError(f"{url}: {what} has SamplesPerPixel {samples}; only pages of one sample are read")
        if compression != 1:
            raise ValueError(f"{url}: {what} is compressed (Compression {compression}); only uncompressed pages "
                             f"(Compression 1) can be read by range")
        if kind is None or bits not in (8, 16, 32, 64) or (kind == "f" and bits < 32):
            raise ValueError(f"{url}: {what} has BitsPerSample {bits}, SampleFormat {ifd.number(SAMPLE_FORMAT, 1)}; "
                             f"read are 8, 16, 32 and 64 bit integers and 32 and 64 bit floats")
        self.width, self.height = width, height
        self.stored = np.dtype(f"{ifd.order}{kind}{bits // 8}")
        offset, nbytes = ifd.number(STRIP_OFFSETS), ifd.number(STRIP_COUNTS)
        if offset is None:
            raise ValueError(f"{url}: {what} is in {e[STRIP_OFFSETS][1]} strips; only a page in one strip is read")
        self.offset, self.nbytes = offset, width * height * self.stored.itemsize
        if nbytes != self.nbytes:
            raise ValueError(f"{url}: the strip of {what} has {nbytes} bytes (StripByteCounts), not the "
                             f"{self.nbytes} of {height} x {width} {self.stored.name} pixels")

    def __str__(self) -> str:
        return f"{self.height} x {self.width} {self.stored.name} at byte {self.offset}"


def _open(url: str, io: IO) -> tuple[BinaryIO, int]:
    """The file, read by range, and its size."""
    try:
        fh = io.open(url)
    except NeedsFetch as e:
        raise ValueError(f"{url}: the file cannot be read by range ({e}), and this snippet reads no other way: a "
                         f"deflated zip member is for a snippet that stages the file") from e
    return fh, fh.seek(0, 2)


class _Layout:
    """Where the pages of a file lie, from its header and first IFD: page t is t strides after page 0."""

    def __init__(self, url: str, fh: BinaryIO, size: int):
        self.url, self.size = url, size
        head = _exactly(fh, 0, 8, url, "the TIFF header")
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        version = struct.unpack((order or "<") + "H", head[2:4])[0]
        if order is None or version not in (42, 43):
            raise ValueError(f"{url}: not a TIFF (first bytes {head[:4]!r})")
        self.order, self.big = order, version == 43
        if self.big:
            head += _exactly(fh, 8, 8, url, "the BigTIFF header")
            if struct.unpack(order + "HH", head[4:8]) != (8, 0):
                raise ValueError(f"{url}: not a BigTIFF header (bytes 4..7 are {head[4:8]!r})")
        code, count_size, entry_size = ("Q", 8, 20) if self.big else ("I", 2, 12)
        at = struct.unpack(order + code, head[-struct.calcsize(code):])[0]
        n = struct.unpack(order + ("Q" if self.big else "H"), _exactly(fh, at, count_size, url, "the first IFD"))[0]
        if not 0 < n <= MAX_TAGS:
            raise ValueError(f"{url}: the first IFD, at byte {at}, would have {n} entries; not a TIFF this reads")
        data = _exactly(fh, at, count_size + n * entry_size + struct.calcsize(code), url, "the first IFD")
        self.ifd = _Ifd(data, at, at, order, self.big, url, "the first IFD")
        self.page = _Page(self.ifd, url, "page 0")
        # where the first page's bytes begin: its pixels, its IFD, or a tag's values kept outside the IFD
        stored = [v for tag in self.ifd.entries if (v := self.ifd.stored_at(tag)) is not None]
        self.start = min([at, self.page.offset, *stored])
        self.stride = self.ifd.next - at if self.ifd.next else size - self.start
        used = max(at + self.ifd.size, self.page.offset + self.page.nbytes) - self.start
        if self.stride < used:
            raise ValueError(f"{url}: {self}: the next IFD lies {self.stride} bytes after the first, less than the "
                             f"{used} bytes the first page and its IFD take, so the pages of this file do not lie "
                             f"one after the other and their places cannot be computed; it needs a snippet that "
                             f"walks the IFD chain")
        self.pages, rest = divmod(size - self.start, self.stride)
        if rest or self.pages < 1:
            raise ValueError(f"{url}: {self}: the {size - self.start} bytes from byte {self.start} on are not a "
                             f"whole number of pages {self.stride} bytes apart ({self.pages} and {rest} bytes), so "
                             f"the pages are not evenly spaced and their places cannot be computed; it needs a "
                             f"snippet that walks the IFD chain")

    def __str__(self) -> str:
        return (f"page 0 is {self.page}, its IFD at byte {self.ifd.at} names the next at byte {self.ifd.next}, "
                f"the file has {self.size} bytes")

    def check(self, t: int, data: bytes, base: int, url: str) -> None:
        """The IFD at the place computed for page t of `url` (in `data`, the file's bytes from `base` on) describes
        the first file's page, with its pixels where they are computed to be, and names the IFD one stride on."""
        shift = t * self.stride
        what = f"the IFD computed for page {t} (byte {self.ifd.at} + {t} x {self.stride})"
        why = (f"the pages of this file do not lie {self.stride} bytes apart from the first on, as computed from "
               f"{self.url} ({self}); it needs a snippet that walks the IFD chain")
        try:
            ifd = _Ifd(data, base, self.ifd.at + shift, self.order, self.big, url, what)
            page = _Page(ifd, url, f"page {t}")
        except ValueError as e:
            raise ValueError(f"{e}: {why}") from e
        after = 0 if t == self.pages - 1 else ifd.at + self.stride
        if ((page.width, page.height, page.stored, page.offset, ifd.next) !=
                (self.page.width, self.page.height, self.page.stored, self.page.offset + shift, after)):
            raise ValueError(f"{url}: {what} describes {page} and names the next IFD at byte {ifd.next}; expected "
                             f"is {self.page.height} x {self.page.width} {self.page.stored.name} at byte "
                             f"{self.page.offset + shift} and the next IFD at byte {after}"
                             f"{' (none: the last page)' if not after else ''}: {why}")


def _span(key: int | slice, n: int, axis: str) -> tuple[int, int, int | slice]:
    """The run lo..hi-1 that `key` needs of an axis of n, and `key` as an index into that run."""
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
        raise IndexError(f"index {key} is out of range for axis {axis} of {n}")
    return i, i + 1, 0


class _Volume:
    """Page t of every file, files[c][z], as zyx (one channel) or czyx. Only the first file is opened with the
    array; each other is opened when it is first read."""
    access = "plane"            # a read costs the rows it covers; a page is at most a few of io's blocks
    voxel_size_nm = None        # the files state no pixel size (resolution tags are not read)

    def __init__(self, urls: list[list[str]], io: IO, layout: _Layout, first: BinaryIO, t: int):
        self.urls, self.io, self.layout, self.t = urls, io, layout, t
        self._handles: dict[str, BinaryIO] = {layout.url: first}
        self._checked: set[str] = set()
        self.height, self.width = layout.page.height, layout.page.width
        self.dtype = layout.page.stored.newbyteorder("=")
        self.axes = "zyx" if len(urls) == 1 else "czyx"
        self.shape = (len(urls), len(urls[0]), self.height, self.width)[4 - len(self.axes):]

    def _file(self, url: str) -> BinaryIO:
        if url not in self._handles:
            fh, size = _open(url, self.io)
            if size != self.layout.size:
                raise ValueError(f"{url} has {size} bytes, {self.layout.url} has {self.layout.size}: the files of "
                                 f"a volume are read as laid out like its first file ({self.layout}; "
                                 f"{self.layout.pages} pages), which a file of another size is not")
            self._handles[url] = fh
        return self._handles[url]

    def _rows(self, url: str, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page t of one file, full width, as stored. The first read of a file takes the page's
        IFD along in the same request and checks it."""
        layout, fh = self.layout, self._file(url)
        row = self.width * layout.page.stored.itemsize
        a = layout.page.offset + self.t * layout.stride + lo * row
        b = a + (hi - lo) * row
        what = f"rows {lo}..{hi - 1} of page {self.t}"
        if url in self._checked:
            data = _exactly(fh, a, b - a, url, what)
        else:
            ifd = layout.ifd.at + self.t * layout.stride
            base, end = min(a, ifd), max(b, ifd + layout.ifd.size)
            span = _exactly(fh, base, end - base, url, f"{what} and its IFD")
            layout.check(self.t, span, base, url)
            self._checked.add(url)
            data = span[a - base:b - base]
        return np.frombuffer(data, layout.page.stored).reshape(hi - lo, self.width)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        sizes = dict(zip(self.axes, self.shape))
        keys = {a: region.get(a, slice(None)) for a in self.axes}
        c0, _, c_sub = _span(keys["c"], sizes["c"], "c") if "c" in keys else (0, 1, 0)
        z0, _, z_sub = _span(keys["z"], sizes["z"], "z")
        y0, y1, y_sub = _span(keys["y"], self.height, "y")
        x0, x1, x_sub = _span(keys["x"], self.width, "x")
        cs = [c0] if isinstance(c_sub, int) else list(range(sizes["c"])[keys["c"]])
        zs = [z0] if isinstance(z_sub, int) else list(range(sizes["z"])[keys["z"]])
        tail = np.empty((y1 - y0, x1 - x0), np.bool_)[y_sub, x_sub].shape
        out = np.empty((len(cs), len(zs), *tail), self.dtype)
        if out.size:
            for i, c in enumerate(cs):
                for j, z in enumerate(zs):
                    out[i, j] = self._rows(self.urls[c][z], y0, y1)[:, x0:x1][y_sub, x_sub]
        return out[0 if isinstance(c_sub, int) else slice(None), 0 if isinstance(z_sub, int) else slice(None)]


def _grouped(urls: list[str]) -> list[list[str]]:
    """The urls as channels of z planes: urls[c][z], by the last run of digits of each file name."""
    if len(set(urls)) != len(urls):
        raise ValueError(f"a url is listed twice: {_some(sorted({u for u in urls if urls.count(u) > 1}))}")
    channels: dict[str, dict[int, str]] = {}
    for url in urls:
        name = _file_name(url)
        stem = name.rsplit(".", 1)[0] if "." in name else name
        m = NUMBER.search(stem)
        if m is None:
            if len(urls) > 1:
                raise ValueError(f"{url}: the file name {name!r} has no number; with several urls the last run of "
                                 f"digits of each name is its z plane number (slice007 is plane 7) and the rest "
                                 f"of the name is its channel")
            return [[url]]
        key, plane = stem[:m.start()] + "#" + stem[m.end():], int(m.group())
        if plane in channels.setdefault(key, {}):
            raise ValueError(f"{url} and {channels[key][plane]} are both plane {plane} of the channel {key!r} (a "
                             f"name with the last run of its digits as #)")
        channels[key][plane] = url
    names = sorted(channels, key=_natural)
    offered = "; ".join(f"{k!r}: planes {_runs(list(channels[k]))}" for k in names[:SHOWN])
    planes = sorted(channels[names[0]])
    if any(sorted(channels[k]) != planes for k in names):
        raise ValueError(f"the channels do not have the same z planes, so they are not one volume. The last run of "
                         f"digits of a file name is its plane number and the rest of the name (the number as #) "
                         f"its channel: {offered}")
    if planes != list(range(planes[0], planes[0] + len(planes))):
        raise ValueError(f"the z plane numbers of the urls have gaps, so the files are not one volume of evenly "
                         f"spaced planes: {offered}")
    return [[channels[k][p] for p in planes] for k in names]


def open_array(src: Source, io: IO) -> Array:
    """Page `params.t` of every file as one volume: zyx, or czyx when the names are of several channels."""
    if not src.urls:
        raise ValueError("no urls: give the files of one volume, one multi-page TIFF per z plane (and channel)")
    unknown = set(src.params) - {"t"}
    if unknown:
        raise ValueError(f"unknown params {sorted(unknown)}; this snippet takes t")
    urls = _grouped(list(src.urls))
    fh, size = _open(urls[0][0], io)
    layout = _Layout(urls[0][0], fh, size)
    t = src.params.get("t")
    span = f"0..{layout.pages - 1}" if layout.pages > 1 else "0"
    if t is None and layout.pages > 1:
        raise ValueError(f"{layout.url} has {layout.pages} pages, which are time points, and an Array has no time "
                         f"axis; set params.t, the 0-based page to present of every file ({span}, with a reason in "
                         f"the binding)")
    if isinstance(t, bool) or not isinstance(t, int | None):
        raise ValueError(f"params.t must be a whole number ({span}), not {t!r}")
    if not 0 <= (t or 0) < layout.pages:
        raise ValueError(f"params.t {t} is not a time point of these files: {layout.url} has {layout.pages} pages "
                         f"({layout}), so t is {span}")
    return _Volume(urls, io, layout, fh, t or 0)
