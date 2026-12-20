"""A set of independent z stacks of one height, width, channel count and dtype but differing depth, one
uncompressed TIFF per stack, chosen by `<dir url>/::<glob>` over an HTTP directory index (or named one by one)
and presented as one array: czyx for multi-channel OME-TIFF stacks, zyx for single-channel ones and for tifffile
"shaped" stacks (the masks of such images).

The stacks follow each other along z in the order of the urls, each with its own planes. The layout is
`params.depths`, the number of z planes of every file: an image folder and its mask folders, bound with the same
list, are one layout plane for plane, and a file that is not its entry raises when it is read. Without `depths`
the open of several files measures every header and raises an error that gives the list to copy.

Nothing is staged and no IFD chain is walked. The TIFF structure is parsed here, by range:

- a file whose planes lie one after another behind the first IFD (tifffile's contiguous series) has plane k at
  the first strip + k * plane size;
- a file whose pages are deflated (tifffile's masks of large empty images, among raw ones in the same folder)
  has its IFD chain followed to the page asked for, which in a file that small is a few blocks, and the strips
  under the rows asked for inflated (zlib, horizontal predictor undone);
- a file that keeps an IFD between its planes (Huygens OME-TIFF: plane, IFD, plane, IFD, ...) has its pages a
  constant stride apart from the second on. The IFD of page k is read where the stride puts it and must be a
  page of this file (sorted tags, the file's width, height and sample type, strips in one run); the plane is
  then read from the offsets that IFD states. Where no such IFD lies there, the chain is followed from the
  nearest page known.

A read takes only the rows asked for, the planes of a box side by side (`io.read_many`). A request that fails
in transit (a dropped connection, a proxy's 502, a 5xx) is asked again, five times over a minute.
"""
import json
import struct
import time
import zlib
from bisect import bisect_right
from fnmatch import fnmatchcase
from operator import index
from typing import Callable, TypeVar
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-tiff-zstacks-range-glob-i1287"
UNIT_NM = {"nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "micron": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9,
           "pm": 1e-3, "Å": 0.1}            # OME PhysicalSize units, in nm; µ as U+00B5 and as the Greek letter
PIXEL_TOLERANCE = 1e-3              # relative difference in voxel size that counts as another voxel size
SHOWN = 6                           # how many names an error quotes
TEXT_MAX = 1 << 26                  # bytes of the longest description parsed here
TAGS_MAX = 4096                     # tags of the longest IFD taken for one
IFD_SPAN = 1 << 16                  # bytes asked for ahead at an IFD: its tags and, usually, its strip tables
DTYPES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (1, 64): "u8", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4",
          (2, 64): "i8", (3, 32): "f4", (3, 64): "f8"}      # (SampleFormat, BitsPerSample)
KINDS = {1: "B", 2: "c", 3: "H", 4: "I", 13: "I", 16: "Q", 17: "q", 18: "Q"}    # TIFF tag types read here
DEFLATE = (8, 32946)                # TIFF Compression values of zlib streams
WAITS = (2, 4, 8, 16, 32)           # seconds before each further try of a request that failed in transit
OTHERS = ("pages of another compression, or a file from a host without ranges, are staged whole by "
          "ome-tiff-staged-i576 (OME) or tiff-shaped-pages-i676 (shaped); ImageJ and plain grey stacks are read "
          "by tiff-zstacks-canvas-glob-i918")
T = TypeVar("T")
Tags = dict[int, tuple[int, int, bytes]]        # an IFD: tag -> (type, count, value field)
Strips = tuple[np.ndarray, np.ndarray, int]     # a deflated page: strip offsets, byte counts, rows per strip


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit: the HTTP client's transport errors
    (a timeout, a connection dropped or cut, a proxy that answers 502 for the host), 5xx, 408 and 429 answers,
    and the plain OSError `io` raises for a body of the wrong length. Told by class name, since a snippet may
    not import the client. Any other error (the byte cap, a host not allowed, a 404) is raised at once."""
    for wait in (*WAITS, None):
        try:
            return step()
        except Exception as e:
            names = {c.__name__ for c in type(e).__mro__}
            status = getattr(getattr(e, "response", None), "status_code", None)
            transient = ("TransportError" in names or "ProxyError" in names
                         or ("HTTPStatusError" in names and isinstance(status, int)
                             and (status >= 500 or status in (408, 429)))
                         or (type(e) is OSError and e.errno is None))
            if not transient or wait is None:
                raise
        time.sleep(wait)
    raise AssertionError("unreachable")


class _Empty(ValueError):
    """A file of 0 bytes: it holds no image."""


class _File:
    """One file open by range: what its header says and where its planes lie."""

    def __init__(self, io: IO, url: str):
        self.url, self.local = url, False
        try:
            self.fh = _retry(lambda: io.open(url))
        except NeedsFetch:      # the host states no length for it: an empty file, or one it serves whole only
            self.fh, self.local = open(_retry(lambda: io.fetch(url)), "rb"), True
        self.size = self.fh.seek(0, 2)
        if not self.size:
            self.fh.close()
            raise _Empty(f"{url}: the file is empty (0 bytes on the host): it holds no image. Leave it out with "
                         f"exclude: [{_name(url)!r}], together with the files of the same image in the arrays "
                         "that pair with this one (the image and its other masks), and bind that image by "
                         "itself with the masks it has")
        at = _first_ifd(self._at(0, 16))
        if at is None:
            raise ValueError(f"{url}: not a TIFF file (its first bytes are {self._at(0, 8)!r})")
        self.order, self.big, first = at
        ifd = self._ifd(first)
        if ifd is None:
            raise ValueError(f"{url}: no IFD at {first}, where the header puts the first")
        tags, following = ifd
        said = self._said(tags)
        if isinstance(said, str):
            raise ValueError(f"{url}: {said}; {NAME} reads grey pages stored raw or deflated, by range: {OTHERS}")
        self.said = said
        self.height, self.width, self.stored, packing, self.predictor = said
        self.packed = packing != 1
        self.dtype = self.stored.newbyteorder("=")
        self.plane = self.height * self.width * self.stored.itemsize
        text = self._text(tags)
        self.channels, self.depth, self.voxel = 1, 1, None
        if b"<OME" in text[:4096]:
            self.kind = "ome"
            self.pages = self._ome(text)
        else:
            self.kind = "shaped"
            self.pages = self._shaped(text)
        count = int(self.pages.max()) + 1
        start = self._place(tags)
        if start is None:
            raise ValueError(f"{url}: the strips of the first page are not one run of {self.plane} bytes (height x "
                             f"width x item size) or, deflated, not a strip table of its rows; {NAME} reads "
                             f"planes stored in strips: {OTHERS}")
        # one run: no IFD lies among the planes (tifffile's contiguous series); else page by page, by its IFD
        self.run: int | None = None
        if isinstance(start, int):
            end = start + count * self.plane
            self.run = start if count == 1 or (following >= end and not start <= first < end) else None
            if self.run is not None and end > self.size:
                raise ValueError(f"{url}: {count} planes of {self.plane} bytes from {start} pass the file's end "
                                 f"({self.size} bytes): the file is cut, or holds fewer planes than it states")
        if self.run is None and not following and count > 1:
            raise ValueError(f"{url}: the file states {count} planes and its first IFD is its only one")
        self.ifds = {0: first, 1: following}        # page -> the offset of its IFD, as far as known
        self.starts: dict[int, int | Strips] = {0: start}    # page -> where its plane lies, read from its IFD
        self.stride: int | None = None              # bytes between the IFDs of two pages, from the second page on

    def _at(self, offset: int, count: int) -> bytes:
        def step() -> bytes:
            self.fh.seek(offset)
            return self.fh.read(count)
        return _retry(step)

    def _ifd(self, offset: int) -> tuple[Tags, int] | None:
        """The IFD at `offset` as {tag: (type, count, value field)} and the offset of the next IFD; None where
        the bytes there are not an IFD: no room, no or too many tags, or tags that are not in rising order."""
        head, word = (8, "Q") if self.big else (2, "I")
        w = struct.calcsize(word)
        entry = 4 + 2 * w               # tag, type, count, value field
        if not 8 <= offset <= self.size - head - entry - w:
            return None
        count = struct.unpack(self.order + ("Q" if self.big else "H"), self._at(offset, head))[0]
        if not 1 <= count <= TAGS_MAX:
            return None
        table = self._at(offset + head, entry * count + w)
        if len(table) != entry * count + w:
            return None
        tags: Tags = {}
        last = -1
        for i in range(count):
            code, kind, n = struct.unpack(self.order + "HH" + word, table[entry * i:entry * i + 4 + w])
            if code <= last:
                return None
            last = code
            tags[code] = (kind, n, table[entry * i + 4 + w:entry * (i + 1)])
        return tags, struct.unpack(self.order + word, table[entry * count:])[0]

    def _values(self, tags: Tags, code: int, limit: int = 1 << 22) -> tuple | None:
        """A tag's values (whole numbers, or the bytes of a text as one item); None when the IFD has no such tag
        or it is not of a type or length read here."""
        if code not in tags:
            return None
        kind, n, field = tags[code]
        letter = KINDS.get(kind)
        if letter is None or not 1 <= n <= limit:
            return None
        width = struct.calcsize(letter) * n
        if width > len(field):
            at = struct.unpack(self.order + ("Q" if self.big else "I"), field)[0]
            field = self._at(at, width) if 8 <= at <= self.size - width else b""
            if len(field) != width:
                return None
        if letter == "c":
            return (field[:width],)
        return struct.unpack(f"{self.order}{n}{letter}", field[:width])

    def _said(self, tags: Tags) -> tuple[int, int, np.dtype, int, int] | str:
        """(height, width, stored dtype, Compression, Predictor) of a page of grey pixels in strips, stored raw
        or deflated; else why it is not one."""
        def one(code: int, default: int | None = None) -> int | None:
            v = self._values(tags, code)
            return default if v is None else v[0] if len(v) == 1 and isinstance(v[0], int) else None
        width, height = one(256), one(257)
        if not width or not height:
            return "the page states no width and height"
        packing, predictor = one(259, 1), one(317, 1)
        if packing != 1 and packing not in DEFLATE:
            return f"the pages are compressed with TIFF Compression {packing}, which is not deflate"
        if one(277, 1) != 1 or one(262, 1) not in (0, 1):
            return (f"the pages hold {one(277, 1)} samples per pixel with PhotometricInterpretation {one(262, 1)} "
                    "(colour or a palette)")
        if 322 in tags or 324 in tags:
            return "the pages are stored in tiles"
        if one(266, 1) != 1:
            return "the bits of a byte are stored in reverse (FillOrder 2)"
        stored = DTYPES.get((one(339, 1), one(258, 1)))
        if stored is None:
            return f"samples of {one(258, 1)} bits with SampleFormat {one(339, 1)}"
        if packing != 1 and (predictor not in (1, 2) or (predictor == 2 and stored[0] == "f")):
            return f"the pages are deflated with TIFF Predictor {predictor} on {stored} samples"
        return height, width, np.dtype(stored).newbyteorder(self.order), packing, predictor if packing != 1 else 1

    def _text(self, tags: Tags) -> bytes:
        v = self._values(tags, 270, TEXT_MAX)
        return v[0].split(b"\0", 1)[0].strip() if v else b""

    def _place(self, tags: Tags) -> int | Strips | None:
        """Where a page's plane lies. Stored raw: its first byte, when its strips are one run of the plane's
        bytes inside the file. Deflated: its strip table, when that covers the page's rows inside the file."""
        offsets, counts = self._values(tags, 273), self._values(tags, 279)
        if not offsets or not counts or len(offsets) != len(counts):
            return None
        o, c = np.asarray(offsets, np.int64), np.asarray(counts, np.int64)
        if self.packed:
            per = self._values(tags, 278) or (self.height,)
            rows = min(int(per[0]), self.height)
            if rows < 1 or len(o) != -(-self.height // rows) or (o < 8).any() or (c < 1).any() or (o + c > self.size).any():
                return None
            return o, c, rows
        if int(c.sum()) != self.plane or (o[:-1] + c[:-1] != o[1:]).any() or not 8 <= int(o[0]) <= self.size - self.plane:
            return None
        return int(o[0])

    def rows(self, page: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of a deflated page: the strips they lie in, inflated."""
        offsets, counts, per = self.start(page)
        first, last = lo // per, (hi - 1) // per
        parts = []
        for s in range(first, last + 1):
            n = min(per, self.height - s * per)
            try:
                data = zlib.decompress(self._at(int(offsets[s]), int(counts[s])))
            except zlib.error as e:
                raise ValueError(f"{self.url}: strip {s} of page {page} does not inflate ({e})") from None
            if len(data) != n * self.width * self.stored.itemsize:
                raise ValueError(f"{self.url}: strip {s} of page {page} inflates to {len(data)} bytes, not {n} rows")
            part = np.frombuffer(data, self.stored).reshape(n, self.width)
            # the horizontal predictor stores each sample as its difference from the one before, modulo the type
            parts.append(np.cumsum(part, axis=1, dtype=self.dtype) if self.predictor == 2 else part)
        return np.concatenate(parts)[lo - first * per:hi - first * per]

    def _ome(self, text: bytes) -> np.ndarray:
        """Sets channels, depth and voxel size from the OME-XML; returns the page of every plane as [c, z]."""
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as e:
            raise ValueError(f"{self.url}: the OME-XML of the first page does not parse ({e})") from None
        images = [e for e in root if _tag(e) == "Image"]
        pixels = [p for e in images for p in e if _tag(p) == "Pixels"]
        if len(images) != 1 or len(pixels) != 1:
            raise ValueError(f"{self.url}: the OME-XML describes {len(images)} images ("
                             + _quote([str(e.get("Name") or e.get("ID")) for e in images])
                             + f"); {NAME} reads files of one image, so that no image of a file is passed over")
        px = pixels[0]
        try:
            size = {a: int(px.get("Size" + a, "1")) for a in "XYZCT"}
        except ValueError:
            raise ValueError(f"{self.url}: the OME Pixels sizes are not numbers ({dict(px.attrib)})") from None
        order = str(px.get("DimensionOrder", "XYZCT"))[2:]
        if (size["X"], size["Y"]) != (self.width, self.height) or sorted(order) != ["C", "T", "Z"] or min(size.values()) < 1:
            raise ValueError(f"{self.url}: OME Pixels {size}, DimensionOrder {px.get('DimensionOrder')!r}, and a "
                             f"first page of {self.height} x {self.width}: not one page per plane of that size")
        if size["T"] != 1:
            raise ValueError(f"{self.url}: OME SizeT {size['T']} (SizeC {size['C']}, SizeZ {size['Z']}); {NAME} "
                             "reads z stacks, not time series, and joins its files along z")
        self.channels, self.depth = size["C"], size["Z"]
        voxel: dict[str, float] = {}
        for a in "zyx":
            unit = UNIT_NM.get(str(px.get(f"PhysicalSize{a.upper()}Unit", "µm")))
            try:
                length = float(px.get("PhysicalSize" + a.upper(), ""))
            except ValueError:
                continue
            if unit and length > 0:
                voxel[a] = unit * length
        self.voxel = voxel or None
        # plane number in DimensionOrder -> IFD, by the TiffData elements (none: the planes in that order)
        n = size["Z"] * size["C"]
        ifds = np.full(n, -1, np.int64)
        blocks = [e for e in px if _tag(e) == "TiffData"]
        for block in blocks:
            for uuid in block:
                if _tag(uuid) == "UUID" and (uuid.text or "").strip() != str(root.get("UUID", "")).strip():
                    raise ValueError(f"{self.url}: the OME-XML keeps planes in another file "
                                     f"({uuid.get('FileName')!r}); {NAME} reads files that hold their image whole")
            try:
                at = {a: int(block.get("First" + a, "0")) for a in "ZCT"}
                ifd = int(block.get("IFD", "0"))
                count = int(block.get("PlaneCount", "1" if "IFD" in block.attrib else str(n)))
            except ValueError:
                raise ValueError(f"{self.url}: OME TiffData {dict(block.attrib)} is not numbers") from None
            start = at[order[0]] + size[order[0]] * (at[order[1]] + size[order[1]] * at[order[2]])
            if min(start, ifd, count) < 0 or start + count > n:
                raise ValueError(f"{self.url}: OME TiffData {dict(block.attrib)} lies outside the {n} planes")
            ifds[start:start + count] = np.arange(ifd, ifd + count)
        if not blocks:
            ifds[:] = np.arange(n)
        if (ifds < 0).any() or len(set(ifds.tolist())) != n:
            raise ValueError(f"{self.url}: the OME TiffData elements do not give each of the {n} planes a page of "
                             "its own")
        shape = {"Z": size["Z"], "C": size["C"], "T": 1}
        cube = ifds.reshape([shape[a] for a in reversed(order)])      # the first letter of the order runs fastest
        return np.ascontiguousarray(cube.transpose([order[::-1].index(a) for a in "CZT"])[:, :, 0])

    def _shaped(self, text: bytes) -> np.ndarray:
        """Sets depth from tifffile's shaped description; returns the page of every plane as [0, z]."""
        try:
            said = json.loads(text.decode("utf-8", "replace")) if text[:1] == b"{" else None
        except ValueError:
            said = None
        shape = said.get("shape") if isinstance(said, dict) else None
        ok = (isinstance(shape, list) and len(shape) in (2, 3) and shape[-2:] == [self.height, self.width]
              and all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in shape)
              and str(said.get("axes", "YX"))[-2:] == "YX" and str(said.get("axes", "ZYX"))[:-2] in ("", "Z", "Q", "I"))
        if not ok:
            raise ValueError(f"{self.url}: the first page ({self.height} x {self.width}) is described as "
                             f"{text[:120]!r}: neither OME-XML nor tifffile's shaped description of a grey stack "
                             f"({{\"shape\": [z, y, x]}}); {NAME} takes the number of planes from one of these: "
                             f"{OTHERS}")
        self.depth = shape[0] if len(shape) == 3 else 1
        return np.arange(self.depth, dtype=np.int64)[None]

    def _page(self, offset: int) -> tuple[int | Strips, int] | None:
        """(where the plane lies, the next IFD) when the IFD at `offset` is a page like this file's first."""
        ifd = self._ifd(offset)
        if ifd is None or self._said(ifd[0]) != self.said:
            return None
        start = self._place(ifd[0])
        return None if start is None else (start, ifd[1])

    def guess(self, page: int) -> int | None:
        """Where the IFD of a page not yet placed is looked for: known from its neighbour, or by the stride."""
        if self.run is not None or page in self.starts:
            return None
        if page in self.ifds or self.packed:    # deflated pages have no stride: their chain is followed
            return self.ifds.get(page)
        if self.stride is None:
            self.start(1)               # reads the second IFD, which says where the third is
            self.stride = self.ifds.get(2, 0) - self.ifds[1]
        at = self.ifds[1] + (page - 1) * self.stride
        return at if self.stride > 0 and at < self.size else None

    def start(self, page: int) -> int | Strips:
        """Where a page's plane lies: its offset or, deflated, its strip table."""
        if self.run is not None:
            return self.run + page * self.plane
        if page in self.starts:
            return self.starts[page]
        last = int(self.pages.max())
        found = None
        if page not in self.ifds:
            at = self.guess(page)
            found = self._page(at) if at is not None else None
            if found is not None and (found[1] or page == last):    # a chain that ends early is not this page
                self.ifds[page] = at
            else:
                found = None
                near = max(k for k in self.ifds if k < page)
                while near < page:      # the stride did not hold here: follow the chain from the nearest page
                    self.start(near)
                    if near + 1 not in self.ifds:
                        raise ValueError(f"{self.url}: the IFD chain ends at page {near} and the file states "
                                         f"{last + 1} pages")
                    near += 1
        if found is None:
            found = self._page(self.ifds[page])
        if found is None:
            raise ValueError(f"{self.url}: the IFD of page {page} at {self.ifds[page]} is not a page of "
                             f"{self.height} x {self.width} {self.stored} stored in one run")
        if found[1]:
            self.ifds.setdefault(page + 1, found[1])
        self.starts[page] = found[0]
        return found[0]


class _Stacks:
    def __init__(self, io: IO, urls: list[str], depths: list[int] | None, dtype: np.dtype | None):
        self._io, self._urls, self._pinned, self._cast = io, urls, depths, dtype
        self._files: dict[int, _File] = {}
        first = self._file(0)
        self._first = first
        self.dtype: np.dtype = dtype if dtype is not None else first.dtype
        self.voxel_size_nm: dict[str, float] | None = first.voxel
        self._depths = depths if depths is not None else [first.depth]
        self._starts = [0]
        for depth in self._depths[:-1]:
            self._starts.append(self._starts[-1] + depth)
        zyx = (self._starts[-1] + self._depths[-1], first.height, first.width)
        self.axes = "czyx" if first.channels > 1 else "zyx"
        self.shape: tuple[int, ...] = ((first.channels,) if first.channels > 1 else ()) + zyx
        # a read costs the rows it asks for (and a page's IFD), by range; a file the host serves whole only
        self.access = "file" if first.local else "chunk"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks = [region.get(a, slice(None)) for a in self.axes]
        spans = [_indices(p, n) for p, n in zip(picks, self.shape)]
        cs = spans[0] if len(spans) == 4 else range(1)
        zs, ys, xs = spans[-3:]
        out = np.zeros((len(cs), len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            rows, cols = np.asarray(ys), np.asarray(xs)
            lo, hi = int(rows.min()), int(rows.max()) + 1
            wanted: list[tuple[_File, int, int, int]] = []
            for j, z in enumerate(zs):
                k = bisect_right(self._starts, z) - 1
                f = self._file(k)
                wanted += [(f, int(f.pages[c, z - self._starts[k]]), i, j) for i, c in enumerate(cs)]
            # the IFDs of the pages not yet placed, asked for together, then the rows of every plane together
            self._bytes([(f, at, min(at + IFD_SPAN, f.size)) for f, page, _, _ in wanted
                         for at in [f.guess(page)] if at is not None])
            reads = [(f, f.start(page) + lo * f.width * f.stored.itemsize,
                      f.start(page) + hi * f.width * f.stored.itemsize) for f, page, _, _ in wanted if not f.packed]
            raw = iter(self._bytes(reads))
            for f, page, i, j in wanted:
                if f.packed:
                    band = f.rows(page, lo, hi)
                else:
                    data = next(raw)
                    if len(data) != (hi - lo) * f.width * f.stored.itemsize:
                        raise ValueError(f"{f.url}: the file ends inside page {page} (rows {lo}..{hi - 1})")
                    band = np.frombuffer(data, f.stored).reshape(hi - lo, -1)
                out[i, j] = band[np.ix_(rows - lo, cols)]
        if len(spans) == 3:
            out = out[0]
        return out[tuple(slice(None) if isinstance(p, slice) else 0 for p in picks)]

    def _bytes(self, reads: list[tuple[_File, int, int]]) -> list[bytes]:
        """The bytes [start, end) of each read: side by side where the harness has `read_many`."""
        many = getattr(self._io, "read_many", None)
        far = [(f.url, a, b) for f, a, b in reads if not f.local]
        if many is None or len(far) < 2:
            return [f._at(a, b - a) for f, a, b in reads]
        got = iter(_retry(lambda: many(far)))
        return [f._at(a, b - a) if f.local else next(got) or b"" for f, a, b in reads]

    def _file(self, k: int) -> _File:
        """File k open, its header checked against its entry of `depths` and against file 0."""
        if k not in self._files:
            f = _File(self._io, self._urls[k])
            try:
                self._check(k, f)
            except BaseException:
                f.fh.close()
                raise
            self._files[k] = f
        return self._files[k]

    def _check(self, k: int, f: _File) -> None:
        if self._pinned is not None and f.depth != self._pinned[k]:
            raise ValueError(
                f"{f.url}: the file has {f.depth} z planes and depths[{k}] is {self._pinned[k]}. `depths` has one "
                f"entry per file in the order of the urls (a glob's files by name, as text); an array paired "
                f"with another takes its list only when its files have the same names and depths. Leave "
                f"`depths` out to have this array's files measured")
        if self._cast is not None and not np.can_cast(f.dtype, self._cast, "safe"):
            raise ValueError(f"{f.url}: the file is {f.dtype} and dtype is {self._cast}, which does not hold every "
                             f"{f.dtype} value; a type that holds both is {np.result_type(f.dtype, self._cast)}")
        if k == 0:
            return
        first = self._first
        if _layout(f) != _layout(first):
            raise ValueError(f"{f.url}: {_layout(f)} (channels, height, width) differs from the first "
                             f"file's {_layout(first)} ({first.url}); the files of one array differ in depth "
                             "only: bind the files of each kind as their own array (another glob)")
        if self._cast is None and f.dtype != first.dtype:
            raise ValueError(f"{f.url}: dtype {f.dtype} differs from the first file's {first.dtype} ({first.url}). "
                             f"Give dtype: {np.result_type(f.dtype, first.dtype)} (a type that holds every value "
                             "of both) to read files of several types as one array; leave `depths` out to "
                             "have every file's type measured")
        if not _same_voxel(f.voxel, first.voxel):
            raise ValueError(f"{f.url}: voxel size {f.voxel} nm differs from the first file's {first.voxel} "
                             f"({first.url}); an array states one voxel size: bind the files of each as their "
                             "own array (another glob)")


def _first_ifd(head: bytes | None) -> tuple[str, bool, int] | None:
    """(byte order, BigTIFF, offset of the first IFD) from the first 16 bytes of a TIFF; None for anything else."""
    if head is None or len(head) < 16 or head[:2] not in (b"II", b"MM"):
        return None
    order = "<" if head[:2] == b"II" else ">"
    magic = struct.unpack(order + "H", head[2:4])[0]
    if magic == 42:
        return order, False, struct.unpack(order + "I", head[4:8])[0]
    if magic == 43 and struct.unpack(order + "HH", head[4:8]) == (8, 0):
        return order, True, struct.unpack(order + "Q", head[8:16])[0]
    return None


def _tag(element: ElementTree.Element) -> str:
    """An element's name without its namespace."""
    return str(element.tag).rsplit("}", 1)[-1]


def _layout(f: _File) -> tuple[int, int, int]:
    return f.channels, f.height, f.width


def _indices(pick: int | slice, n: int) -> range:
    """The indices along an axis of length n that a region names; an integer out of range raises IndexError."""
    if isinstance(pick, slice):
        return range(n)[pick]
    i = range(n)[index(pick)]
    return range(i, i + 1)


def _same_voxel(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return a.keys() == b.keys() and all(abs(a[k] - b[k]) <= PIXEL_TOLERANCE * b[k] for k in b)


def _name(url: str) -> str:
    """The file name of a url: what follows its last `/`."""
    return url.rsplit("/", 1)[-1]


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files, in z order: each glob url as its matches sorted by name, the urls in binding order."""
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    files = [u for url in src.urls for u in io.expand(url)]
    exclude = src.params.get("exclude")
    if exclude is not None:
        if not isinstance(exclude, list) or not exclude or not all(isinstance(e, str) for e in exclude):
            raise ValueError(f"exclude is a list of file names or fnmatch patterns of names, as the urls spell "
                             f"them (%20 for a space), e.g. [{_name(files[0])!r}]; not {exclude!r}" if files
                             else f"exclude is a list of file names; not {exclude!r}")
        for pattern in exclude:
            if not any(fnmatchcase(_name(u), pattern) for u in files):
                raise ValueError(f"exclude {pattern!r} matches none of the {len(files)} files; their names are "
                                 f"{_quote([_name(u) for u in files])}")
        files = [u for u in files if not any(fnmatchcase(_name(u), pattern) for pattern in exclude)]
    if not files:
        raise ValueError(f"the urls {list(src.urls)} stand for no file" + (" outside exclude" if exclude else ""))
    if len(set(files)) != len(files):
        twice = sorted({u for u in files if files.count(u) > 1})
        raise ValueError(f"the urls (after glob expansion) name a file twice: {_quote([_name(u) for u in twice])}")
    return files


def _pinned(depths: object, files: list[str]) -> list[int] | None:
    """`params.depths` as the number of z planes per file, or None when the binding gives none."""
    if depths is None:
        return None
    how = ("depths is a list with the number of z planes of every file, in the order of the urls, e.g. "
           "[20, 31, 24]; leave it out to have the files measured (the open of several files then raises an "
           "error that gives the list)")
    if not isinstance(depths, list) or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in depths):
        raise ValueError(f"{how}; not {depths!r}")
    if len(depths) != len(files):
        raise ValueError(f"depths has {len(depths)} entries and the urls stand for {len(files)} files "
                         f"({_quote([_name(u) for u in files])}): {how}")
    return list(depths)


def _measured(io: IO, files: list[str]) -> str:
    """The error for several files without `depths`: what every file's header states, and the params to give."""
    many = getattr(io, "read_many", None)
    if many is not None:        # the headers side by side: the first bytes, then the first IFD they point at
        ranged = []
        for url in files:
            try:
                _retry(lambda: io.open(url)).close()
                ranged.append(url)
            except NeedsFetch:
                pass
        firsts = [_first_ifd(head) for head in _retry(lambda: many([(url, 0, 16) for url in ranged]))]
        _retry(lambda: many([(url, at[2], at[2] + IFD_SPAN) for url, at in zip(ranged, firsts) if at is not None]))
    heads: list[_File] = []
    empty: list[str] = []
    for url in files:
        try:
            heads.append(_File(io, url))
            heads[-1].fh.close()
        except _Empty:
            empty.append(_name(url))
    listed = f"{len(files)} files ({_quote([_name(u) for u in files])}) and params.depths is missing."
    gone = (f" {len(empty)} of them are empty (0 bytes on the host) and hold no image: leave them out with exclude: "
            f"{empty}, together with the files of the same images in the arrays that pair with this one, and bind "
            "each of those images by itself with the masks it has." if empty else "")
    if not heads:
        return listed + gone
    first = heads[0]
    depths = [f.depth for f in heads]
    layouts = sorted({_layout(f) for f in heads})
    dtypes = sorted({str(f.dtype) for f in heads})
    voxels: list[dict[str, float] | None] = []
    for f in heads:
        if not any(_same_voxel(f.voxel, v) for v in voxels):
            voxels.append(f.voxel)
    notes = ""
    if len(layouts) > 1 or len(voxels) > 1:
        odd = [_name(f.url) for f in heads if _layout(f) != _layout(first) or not _same_voxel(f.voxel, first.voxel)]
        notes = (" The files of one array differ in depth only, and these do not: bind those that differ from the "
                 f"first file as another array (another glob): {_quote(odd)}.")
    cast = ""
    if len(dtypes) > 1:
        cast = (f" The files are of several types ({', '.join(f'{d}: {sum(str(f.dtype) == d for f in heads)}' for d in dtypes)}"
                f" files): give dtype: {np.result_type(*dtypes)}, a type that holds every value of each, to read "
                "them as one array.")
    axes = "czyx" if first.channels > 1 else "zyx"
    shape = ([first.channels] if first.channels > 1 else []) + [sum(depths), first.height, first.width]
    return (f"{listed}{gone} By their headers the {len(heads)} files{' that are not empty' if empty else ''} have "
            f"{min(depths)} to {max(depths)} z planes, (channels, height, width) "
            f"{' and '.join(str(v) for v in layouts)}, dtype {', '.join(dtypes)}, voxel size nm "
            f"{' and '.join(str(v) for v in voxels)}.{notes}{cast} An array has one shape: the files follow each "
            f"other along z in this order, each with its own planes, {axes} {shape}. Give this array, and every "
            f"array of the same names and depths that pairs with it, depths: {depths}")


def _dtype(said: object) -> np.dtype | None:
    """`params.dtype` as a numpy type, or None when the binding gives none."""
    if said is None:
        return None
    try:
        dtype = np.dtype(said) if isinstance(said, str) else None
    except TypeError:
        dtype = None
    if dtype is None or dtype.kind not in "iuf":
        raise ValueError(f"dtype is the name of a number type that holds every file's values, e.g. int32, uint32 "
                         f"or int64 (the error of an open without `depths` names it); not {said!r}")
    return dtype


def open_array(src: Source, io: IO) -> Array:
    files = _files(src, io)
    depths = _pinned(src.params.get("depths"), files)
    if depths is None and len(files) > 1:
        raise ValueError(_measured(io, files))
    return _Stacks(io, files, depths, _dtype(src.params.get("dtype")))
