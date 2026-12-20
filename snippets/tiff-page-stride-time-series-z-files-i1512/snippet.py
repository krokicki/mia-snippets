"""A time series kept as one multi-page TIFF per z plane (and channel): every page a frame, found without the IFD chain.

Written for the simulated SDT-4D calcium imaging data (Zenodo 21912409 and 21960236): one plain TIFF of 720 MB per
imaging depth (`clean_depth160um_..._1500frames_preprocessed.tif`), each 1500 uncompressed one-strip 490 x 490
int16 pages that are the frames of that plane's time series. The pages lie evenly in the file: a page's pixels,
then its IFD, every 480,338 bytes. A reader that walks the chain of IFDs asks for nearly every 1 MiB block of the
file to learn where a page is; the first IFD says it already.

Of the first file `open_array` reads the header and the first IFD (one block) and takes from them

- the page: width, height, type, one uncompressed strip, and where its pixels start;
- the stride: the distance from the first IFD to the one it names as next;
- the number of pages: the file's size from the first page on, divided by the stride. It must divide.

Page i is frame i of the series: it starts at the first page's start + i x stride, and its IFD lies at the first
IFD + i x stride. That IFD is read with the first rows read of a frame of a file (it lies behind the page's
pixels, in a block the page needs anyway) and must describe the same page at the computed place and name the IFD
one stride on as next (none after the last page). A file whose pages are not spaced so is refused there, with
what was found.

One url is `tyx`. Several urls are the planes of one volume over time: `params.z_after` names the text that
stands right before the z plane number in every file name (`depth` for `depth160um`), `params.c_after` the text
before the channel number, and the array is `tzyx`, `tcyx` or `tczyx`, the planes and channels in the order of
their numbers. zenodo.org limits requests, so only the first file is opened with the array; each other file is
opened at its first read, must have the first file's size, and is held to its layout by the check of the IFD at
the computed place of every frame read of it."""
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
NEAR = 1 << 20                  # a page's IFD this near the rows read of it is read with them, as one run of bytes
# TIFF field types -> (bytes of one value, struct code of a whole number or None)
TYPES = {1: (1, "B"), 2: (1, None), 3: (2, "H"), 4: (4, "I"), 5: (8, None), 6: (1, "b"), 7: (1, None), 8: (2, "h"),
         9: (4, "i"), 10: (8, None), 11: (4, None), 12: (8, None), 13: (4, "I"), 16: (8, "Q"), 17: (8, "q"),
         18: (8, "Q")}
WIDTH, LENGTH, BITS, COMPRESSION, STRIP_OFFSETS, SAMPLES, STRIP_COUNTS, TILE_WIDTH, SAMPLE_FORMAT = (
    256, 257, 258, 259, 273, 277, 279, 322, 339)
KINDS = {1: "u", 2: "i", 3: "f"}                    # SampleFormat -> numpy kind
PARAMS = {"z_after": "z plane", "c_after": "channel"}


def _file_name(url: str) -> str:
    """The file's name as the url writes it: of the member for `<zip>::<member>`, else of the url's path (no
    query). Percent escapes are not decoded."""
    path = url.split("::", 1)[1] if "::" in url else url.split("#", 1)[0].split("?", 1)[0]
    return path.rstrip("/").rsplit("/", 1)[-1]


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _runs(values: list[int]) -> str:
    """Whole numbers, sorted, as runs with their step: '1..13', '100..300 by 5' or '1..4, 6, 9..13'."""
    todo = sorted(set(values))
    runs: list[str] = []
    while todo:
        step = todo[1] - todo[0] if len(todo) > 2 else 1
        n = 1
        while n < len(todo) and todo[n] == todo[0] + n * step:
            n += 1
        if n < 3 and step != 1:                     # two numbers some way apart are no run
            step, n = 1, 1
        runs.append(str(todo[0]) if n == 1 else f"{todo[0]}..{todo[n - 1]}" + (f" by {step}" if step != 1 else ""))
        todo = todo[n:]
    return _some(runs)


def _offered(names: list[str]) -> str:
    """The numbers of the file names, by the text that stands before each: what z_after and c_after choose from."""
    fields: dict[str, list[int]] = {}
    for name in names:
        for m in re.finditer(r"(\D*)(\d+)", name):
            fields.setdefault(m.group(1), []).append(int(m.group(2)))
    if not fields:
        return f"The file names hold no number ({_some(names)})"
    return ("The file names hold these numbers, each after the text given with it (a param is that text or the end "
            "of it, 'depth' for 'noisy_depth'): " + "; ".join(f"{text!r}: {_runs(v)}" for text, v in fields.items()))


def _number(name: str, after: str, param: str, url: str, names: list[str]) -> int:
    """The whole number that follows the text `after` in a file name: the text stands right before digits at one
    place of the name, and the digits from there on are the number."""
    found = [int(m.group(1)) for m in re.finditer(re.escape(after) + r"(\d+)", name)]
    if len(found) != 1:
        raise ValueError(f"{url}: params.{param} {after!r} stands right before a number at {len(found)} places of "
                         f"the file name {name!r}" + (f" (the numbers {_some([str(v) for v in found])})" if found
                                                      else "") +
                         f"; it must be the text right before the {PARAMS[param]} number, and no other number, in "
                         f"every file name. {_offered(names)}")
    return found[0]


def _grid(urls: list[str], z_after: str | None, c_after: str | None) -> tuple[list[list[str]], list[int], list[int]]:
    """The urls as files[c][z], the channels and the planes each in the order of their numbers, and those numbers
    (0 for an axis the names are not asked for)."""
    if len(set(urls)) != len(urls):
        raise ValueError(f"a url is listed twice: {_some(sorted({u for u in urls if urls.count(u) > 1}))}")
    names = [_file_name(u) for u in urls]
    if z_after is None and c_after is None:
        if len(urls) > 1:
            raise ValueError(f"{len(urls)} urls and neither params.z_after nor params.c_after: a file is the time "
                             f"series of one z plane (of one channel), and a number in its name says which. Set "
                             f"z_after to the text right before the z plane number in every file name, c_after to "
                             f"the text right before the channel number, or give one url (tyx). "
                             f"{_offered(names)}")
        return [[urls[0]]], [0], [0]
    at: dict[tuple[int, int], str] = {}
    for url, name in zip(urls, names):
        c = 0 if c_after is None else _number(name, c_after, "c_after", url, names)
        z = 0 if z_after is None else _number(name, z_after, "z_after", url, names)
        if (c, z) in at:
            which = " and ".join(f"{PARAMS[p]} {v}" for p, v, given in (("c_after", c, c_after), ("z_after", z, z_after))
                                 if given is not None)
            missing = [p for p, given in (("z_after", z_after), ("c_after", c_after)) if given is None]
            raise ValueError(f"{at[c, z]} and {url} are both {which} by their names"
                             + (f"; if they differ in another number, params.{missing[0]} names it" if missing else "")
                             + f". {_offered(names)}")
        at[c, z] = url
    channels, planes = sorted({c for c, _ in at}), sorted({z for _, z in at})
    if len(at) != len(channels) * len(planes):
        held = "; ".join(f"channel {c}: planes {_runs([z for k, z in at if k == c])}" for c in channels[:SHOWN])
        raise ValueError(f"the channels do not have the same z planes, so the files are not one volume ({held}); the "
                         f"numbers are those after c_after {c_after!r} and z_after {z_after!r} in the file names")
    steps = {b - a for a, b in zip(planes, planes[1:])}
    if len(steps) > 1:
        raise ValueError(f"the z plane numbers of the urls are not evenly spaced, so the files are not the planes "
                         f"of one volume: {_runs(planes)} (the numbers after z_after {z_after!r} in the file "
                         f"names; steps of {_some([str(s) for s in sorted(steps)])})")
    return [[at[c, z] for z in planes] for c in channels], channels, planes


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
    """Where the pages of a file lie, from its header and first IFD: page i is i strides after page 0."""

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


def _picked(key: int | slice, n: int, axis: str) -> tuple[list[int], bool]:
    """The indices `key` names of an axis of n, and whether the axis stays (a slice) or is dropped (an index)."""
    if isinstance(key, slice):
        return list(range(n)[key]), True
    return [_span(key, n, axis)[0]], False


class _Series:
    """Every page of every file as one array: t the page, files[c][z] the file. Only the first file is opened
    with the array; each other is opened when it is first read."""
    access = "plane"            # a read costs the rows it covers; a page is at most a few of io's blocks
    voxel_size_nm = None        # the files state no pixel size (resolution tags are not read)

    def __init__(self, files: list[list[str]], io: IO, layout: _Layout, first: BinaryIO, axes: str,
                 channels: list[int], planes: list[int]):
        self.files, self.io, self.layout = files, io, layout
        self.channels, self.planes = channels, planes       # the numbers in the file names, in the order of c and z
        self._handles: dict[str, BinaryIO] = {layout.url: first}
        self._checked: set[tuple[str, int]] = set()         # (file, page) whose IFD was found where it is computed
        self.height, self.width = layout.page.height, layout.page.width
        self.dtype = layout.page.stored.newbyteorder("=")
        self.axes = axes
        sizes = {"t": layout.pages, "c": len(files), "z": len(files[0]), "y": self.height, "x": self.width}
        self.shape = tuple(sizes[a] for a in axes)

    def _handle(self, url: str) -> BinaryIO:
        """The file, opened once. A file other than the first is read as laid out like the first, so it must
        have its size."""
        if url not in self._handles:
            fh, size = _open(url, self.io)
            if size != self.layout.size:
                raise ValueError(f"{url} has {size} bytes, {self.layout.url} has {self.layout.size}: the files of "
                                 f"an array are read as laid out like its first file ({self.layout}; "
                                 f"{self.layout.pages} pages), which a file of another size is not")
            self._handles[url] = fh
        return self._handles[url]

    def _bytes(self, reads: list[tuple[str, int, int]]) -> list[bytes]:
        """The bytes [start, end) of each (url, start, end). What a box needs of several files is asked for in one
        call where `io` takes one (SPEC §2: `read_many`; it takes no zip member), else a read at a time."""
        urls = list(dict.fromkeys(url for url, _, _ in reads))
        many = getattr(self.io, "read_many", None)
        bodies: list[bytes | None] | None = None
        if many is not None and len(urls) > 1 and not any("::" in url for url in urls):
            bodies = many(reads)
        for url in urls:                                    # after read_many io knows the size: no request
            self._handle(url)
        if bodies is None:
            bodies = []
            for url, start, end in reads:
                fh = self._handle(url)
                fh.seek(start)
                bodies.append(fh.read(end - start))
        out: list[bytes] = []
        for (url, start, end), body in zip(reads, bodies):
            if body is None or len(body) != end - start:
                raise ValueError(f"{url}: bytes {start}..{end - 1} were asked for and "
                                 f"{'the file is not there' if body is None else f'{len(body)} came'}")
            out.append(body)
        return out

    def _rows(self, pages: list[tuple[str, int]], lo: int, hi: int) -> list[np.ndarray]:
        """Rows lo..hi-1 of each (file, page), full width, as stored. The first read of a page takes its IFD
        along and checks it: in the same run of bytes where it lies near the rows, as its own read otherwise."""
        layout = self.layout
        row = self.width * layout.page.stored.itemsize
        reads: list[tuple[str, int, int]] = []
        plan: list[tuple[int, int, int | None]] = []        # per page: its rows' offset, their read, its IFD's read
        for url, t in pages:
            a = layout.page.offset + t * layout.stride + lo * row
            b = a + (hi - lo) * row
            if (url, t) in self._checked:
                plan.append((a, len(reads), None))
                reads.append((url, a, b))
                continue
            at = layout.ifd.at + t * layout.stride
            end = at + layout.ifd.size
            if at - b <= NEAR and a - end <= NEAR:
                plan.append((a, len(reads), len(reads)))
                reads.append((url, min(a, at), max(b, end)))
            else:
                plan.append((a, len(reads), len(reads) + 1))
                reads += [(url, a, b), (url, at, end)]
        bodies = self._bytes(reads)
        out: list[np.ndarray] = []
        for (url, t), (a, i, j) in zip(pages, plan):
            if j is not None:
                layout.check(t, bodies[j], reads[j][1], url)
                self._checked.add((url, t))
            base = reads[i][1]
            data = bodies[i][a - base:a - base + (hi - lo) * row]
            out.append(np.frombuffer(data, layout.page.stored).reshape(hi - lo, self.width))
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        sizes = dict(zip(self.axes, self.shape))
        outer = [_picked(region.get(a, slice(None)), sizes[a], a) if a in sizes else ([0], False) for a in "tcz"]
        y0, y1, y_sub = _span(region.get("y", slice(None)), self.height, "y")
        x0, x1, x_sub = _span(region.get("x", slice(None)), self.width, "x")
        (ts, _), (cs, _), (zs, _) = outer
        tail = np.empty((y1 - y0, x1 - x0), np.bool_)[y_sub, x_sub].shape
        out = np.empty((len(ts), len(cs), len(zs), *tail), self.dtype)
        if out.size:
            pages = [(self.files[c][z], t) for t in ts for c in cs for z in zs]
            flat = out.reshape(len(pages), *tail)
            for i, rows in enumerate(self._rows(pages, y0, y1)):
                flat[i] = rows[:, x0:x1][y_sub, x_sub]
        return out[tuple(slice(None) if kept else 0 for _, kept in outer)]


def _after(params: dict, name: str) -> str | None:
    value = params.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value or value[-1].isdigit():
        raise ValueError(f"params.{name} must be the text that stands right before the {PARAMS[name]} number in "
                         f"every file name ('depth' for depth160um), text that does not end in a digit; it is "
                         f"{value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    """The pages of every file as the frames of one array: tyx for one url, tzyx, tcyx or tczyx for the files
    that `params.z_after` and `params.c_after` order."""
    if not src.urls:
        raise ValueError("no urls: give one multi-page TIFF (tyx), or one per z plane (and channel) of a volume")
    unknown = set(src.params) - set(PARAMS)
    if unknown:
        raise ValueError(f"unknown params {sorted(unknown)}; this snippet takes {sorted(PARAMS)}")
    z_after, c_after = _after(src.params, "z_after"), _after(src.params, "c_after")
    if z_after is not None and z_after == c_after:
        raise ValueError(f"params.z_after and params.c_after are both {z_after!r}: one number of a file name cannot "
                         f"be its z plane and its channel")
    files, channels, planes = _grid(list(src.urls), z_after, c_after)
    axes = "t" + ("c" if c_after is not None else "") + ("z" if z_after is not None else "") + "yx"
    fh, size = _open(files[0][0], io)
    return _Series(files, io, _Layout(files[0][0], fh, size), fh, axes, channels, planes)
