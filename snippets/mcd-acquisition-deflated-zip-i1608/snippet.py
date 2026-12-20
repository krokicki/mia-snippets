"""One acquisition (ROI) of a Fluidigm / Standard BioTools .mcd file (imaging mass cytometry) as a channel image
cyx of float32 ion counts. The .mcd may be the DEFLATED member of a large zip, which is not staged.

An .mcd holds every acquisition of a slide: binary pixel rows first and, at its end, an XML document (UTF-16)
that names each acquisition with its ID, width (MaxX), height (MaxY), channels and the byte offsets of its rows.
A pixel row is little-endian float32: X, Y, Z and one value per channel; X runs fastest, then Y.

A deflated zip member cannot be read by range, and a 26 GB .mcd cannot be staged. It is read here from the middle
of its deflate stream, through range reads of the zip:

- a deflate block can be inflated from its start but for what it copies from the 32 KiB before it. A block start
  is found by trying every bit of a stretch of the stream (`_sync`), and the stream is inflated from there twice,
  over two made-up histories that differ in every byte: a byte that comes out the same both times does not depend
  on the unseen history, and once 32 KiB in a row agree everything after is exact (`_from`);
- where in the .mcd a block start lies is told by the end of the stream (the XML) or by the pixel rows inflated
  after it, each of which states its X and Y: the width at which X starts again and the row number, or the height
  at which an acquisition ends, name the acquisition among those that the block starts already known leave
  possible (`_land`). A place that the rows do not settle raises; none is guessed.

Every pixel row handed out is checked against the X and Y it states. All bytes come through `io`.
"""
import re
import struct
import zlib
from html import unescape
from typing import BinaryIO, Iterator, NamedTuple
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "mcd-acquisition-deflated-zip-i1608"

WINDOW = 1 << 15            # how far back a deflate block may copy from
ZEROS, ONES = bytes(WINDOW), b"\xff" * WINDOW   # two histories that differ in every byte
SCAN = 1 << 14              # bytes of a stream searched for a block start at a time
PROOF = 1 << 20             # bytes that must inflate without error from a block start
HEAD = 512                  # bytes that hold a dynamic block's header, tried before PROOF
LANDS = 16                  # places tried in a row before a part of the stream is given up
CHUNK = 1 << 18             # bytes of a stream inflated at a time
STEP = 8 << 20              # bytes of a stream asked for at a time
# Inflated bytes. Pixel rows are mostly zeros, which blocks copy from far back, so what is inflated after a block
# start depends on the unseen history for long (40 MB on the file this was written on)
MARGIN = 64 << 20           # how far before the bytes wanted a new block start is looked for
NEAR = 160 << 20            # a known block start whose exact bytes begin this close before the bytes wanted is used
FAR = 1 << 30               # and one this far, when no nearer one could be placed
LOOK = 2 << 20              # exact bytes of a new block start looked at first for the rows that place it
OVER = 16 << 20             # bytes of the stream stepped over where a block start is followed by no pixel rows
TAIL = 8 << 20              # bytes of the stream's end inflated first for the XML
TAIL_MAX = 512 << 20        # and the most
TRIES = 8
PROBE = 32                  # pixel rows that must count on in X and Y for a row phase to be taken
PROBES = 64                 # places of the exact bytes tried for a row phase
LEAD = ("X", "Y", "Z")
OPEN, CLOSE = "<MCDSchema".encode("utf-16-le"), "</MCDSchema>".encode("utf-16-le")
FIELD = re.compile(r"<(\w+)>([^<]*)</\1>")
MAX_EDGE = 1 << 20


class _Acq(NamedTuple):
    """An acquisition as the XML states it."""
    id: int
    description: str
    width: int
    height: int
    start: int              # offset of its first pixel row in the .mcd
    end: int
    columns: int            # floats per pixel row: X, Y, Z and the channels
    names: tuple[str, ...]  # ChannelName of each channel, in the order of the row
    labels: tuple[str, ...]
    pitch: tuple[float, float] | None   # um between shots along (y, x)
    kind: str               # SegmentDataFormat and ValueBytes

    @property
    def stride(self) -> int:
        return 4 * self.columns


class _Anchor(NamedTuple):
    """A block start of the stream: the .mcd offset its first byte inflates to, the offset from which the bytes
    inflated from it are exact, and the byte and bit of the stream it lies at (bit 8: a stored block whose length
    field starts that byte)."""
    inner: int
    clean: int
    pos: int
    bit: int


class _Lost(ValueError):
    """What is inflated is not the stream: it ends where the stream does not."""


class _Unplaced(ValueError):
    """No block start could be placed from a part of the stream on."""


class _NoRows(ValueError):
    """The bytes inflated after a block start hold no pixel rows that place it."""


def _shift(raw: bytes, bit: int, n: int) -> bytes:
    """`n` bytes of a bit stream that starts `bit` bits into `raw` (which holds a byte more, but at its end)."""
    if not bit:
        return raw[:n]
    a = np.frombuffer(raw + b"\0", np.uint8)
    return ((a[:n] >> bit) | (a[1:n + 1] << (8 - bit))).astype(np.uint8).tobytes()


class _Rows(NamedTuple):
    """The pixel rows found in a stretch of exact bytes: where the first one starts, its X and Y, the width at
    which X started again (None: not seen), and where an acquisition ended, as (offset after its last row, the
    last row's X + 1, its Y + 1), or None."""
    at: int
    stride: int
    x: int
    y: int
    width: int | None
    reach: int              # the largest X seen before any end
    end: tuple[int, int, int] | None


def _phase(buf: memoryview, stride: int) -> int | None:
    """The offset in `buf`, below `stride`, at which PROBE rows in a row count on in X (and Y): the first row."""
    if len(buf) < (PROBE + 1) * stride:
        return None
    found = []
    for o in range(stride):
        a = np.frombuffer(buf, "<f4", PROBE * (stride // 4), o).reshape(PROBE, -1)
        x, y = a[:, 0], a[:, 1]
        with np.errstate(invalid="ignore"):
            whole = (x >= 0) & (x < MAX_EDGE) & (y >= 0) & (y < MAX_EDGE) & (x == np.floor(x)) & (y == np.floor(y))
            on = ((x[1:] == x[:-1] + 1) & (y[1:] == y[:-1])) | ((x[1:] == 0) & (y[1:] == y[:-1] + 1))
        if whole.all() and on.all():
            found.append(o)
    # where Z counts the pixels and the first channel is constant, Z and that channel count on as X and Y do
    first = [o for o in found if (o - 8) % stride not in found]
    return first[0] if len(first) == 1 else None


def _rows(buf: memoryview, strides: list[int]) -> _Rows | None:
    """The pixel rows that `buf` (exact bytes of the .mcd from an unknown offset) holds."""
    for stride in strides:
        hop = PROBE * stride
        for base in range(0, min(len(buf), PROBES * hop), hop):
            o = _phase(buf[base:], stride)
            if o is None:
                continue
            o += base
            n = (len(buf) - o) // stride
            a = np.frombuffer(buf, "<f4", n * (stride // 4), o).reshape(n, -1)
            x, y = a[:, 0], a[:, 1]
            same = (x[1:] == x[:-1] + 1) & (y[1:] == y[:-1])
            wrap = (x[1:] == 0) & (y[1:] == y[:-1] + 1)
            stop = np.flatnonzero(~(same | wrap))
            last = int(stop[0]) if stop.size else n - 1         # the last row that follows on
            turns = np.flatnonzero(wrap[:last])
            width = int(x[turns[0]]) + 1 if turns.size else None
            end = (o + (last + 1) * stride, int(x[last]) + 1, int(y[last]) + 1) if stop.size else None
            return _Rows(o, stride, int(x[0]), int(y[0]), width, int(x[:last + 1].max()), end)
    return None


class _Stream:
    """A deflated member of a zip, `csize` bytes from `start` of the file `fh` that inflate to `size` bytes: any
    part of the .mcd it inflates to, without inflating what lies before."""

    def __init__(self, fh: BinaryIO, start: int, csize: int, size: int, name: str):
        self._fh, self._start, self.csize, self.size, self.name = fh, start, csize, size, name
        self.anchors = [_Anchor(0, 0, 0, 0)]        # the stream's own start
        self.acqs: list[_Acq] = []                  # set once the XML is read: what places a block start

    def _raw(self, pos: int, n: int) -> bytes:
        self._fh.seek(self._start + pos)
        return self._fh.read(max(0, min(n, self.csize - pos)))

    def _sync(self, pos: int) -> tuple[int, int]:
        """The first block start at or after byte `pos` of the stream, as (byte, bit). A dynamic block starts with
        the bits 0, 0, 1 and two counts of at most 29, and a stored one with a length and its complement; zlib
        says which of those places a deflate stream goes on from for PROOF bytes."""
        while pos < self.csize:
            raw = self._raw(pos, SCAN + PROOF + 5)
            n = min(SCAN, len(raw))
            a = np.frombuffer(raw + bytes(5), np.uint8)
            found: list[tuple[int, int]] = []
            size = a[1:n + 1].astype(np.uint16) | (a[2:n + 2].astype(np.uint16) << 8)
            turned = a[3:n + 3].astype(np.uint16) | (a[4:n + 4].astype(np.uint16) << 8)
            streams = [raw] + [((a[:-1] >> bit) | (a[1:] << (8 - bit))).tobytes()[:len(raw)] for bit in range(1, 8)]
            for q in (np.flatnonzero((size ^ turned) == 0xFFFF) + 1).tolist():   # a stored block's length field
                if self._goes(memoryview(b"\x00" + raw[q:q + PROOF]), pos + q):
                    found.append((q, 8))
                    break
            last = found[0][0] if found else n
            starts = []
            for bit in range(8):
                s = np.frombuffer(streams[bit] + b"\0", np.uint8)
                head = np.flatnonzero(((s[:last] & 7) == 4) & ((s[:last] >> 3) <= 29) & ((s[1:last + 1] & 31) <= 29))
                starts.append(head * 8 + bit)
            for at in np.sort(np.concatenate(starts)).tolist():
                p, bit = divmod(at, 8)
                if self._goes(memoryview(streams[bit])[p:p + PROOF], pos + p):
                    found.append((p, bit))
                    break
            if found:
                p, bit = min(found)
                return pos + p, bit
            pos += n
        raise _Unplaced(f"{self.name}: no deflate block starts in the last bytes of the stream")

    def _goes(self, data: memoryview, at: int) -> bool:
        try:        # the block's header first, without a history: most places fail here, at little cost
            zlib.decompressobj(-15).decompress(data[:HEAD])
        except zlib.error as e:
            if "too far back" not in str(e):    # a header that holds, and a copy from before the block
                return False
        d = zlib.decompressobj(-15, zdict=ZEROS)
        try:
            d.decompress(data)
        except zlib.error:
            return False
        return not d.eof or at + len(data) >= self.csize

    def _from(self, pos: int, bit: int, ahead: int) -> Iterator[tuple[bytes, int, bool]]:
        """Inflate from the block start at (pos, bit), about `ahead` bytes of the stream asked for at first. Gives
        the bytes piece by piece, each with the number of bytes inflated so far that end in one which depends on
        what came before the block start, and whether that number is final: everything after it is exact."""
        fresh = pos == 0 and bit == 0
        one = zlib.decompressobj(-15) if fresh else zlib.decompressobj(-15, zdict=ZEROS)
        two = None if fresh else zlib.decompressobj(-15, zdict=ONES)
        lead, bit = (b"\x00", 0) if bit == 8 else (b"", bit)
        done = bad = 0
        while pos < self.csize and not one.eof:
            n = min(max(ahead, CHUNK), self.csize - pos)
            data = lead + _shift(self._raw(pos, n + 1), bit, n)     # a shifted byte holds bits of two
            base = pos - len(lead)      # the byte of the stream that data[0] stands for
            pos, ahead, lead = pos + n, STEP, b""
            view = memoryview(data)
            for k in range(0, len(data), CHUNK):
                piece = one.decompress(view[k:k + CHUNK])
                if two is not None:
                    other = two.decompress(view[k:k + CHUNK])
                    differ = np.flatnonzero(np.frombuffer(piece, np.uint8) != np.frombuffer(other, np.uint8))
                    if differ.size:
                        bad = done + int(differ[-1]) + 1
                done += len(piece)
                if two is not None and done - bad >= WINDOW:
                    two = None      # both histories gave the same last 32 KiB: they give the same from here on
                if piece:
                    yield piece, bad, two is None
                if one.eof:
                    # the last block ends in the stream's last byte, which a shift may spread over two
                    if self.csize - (base + min(k + CHUNK, len(data)) - len(one.unused_data)) > 1:
                        raise _Lost(f"{self.name}: its deflate stream ends before its member does")
                    break
        if not one.eof:
            raise _Lost(f"{self.name}: its deflate stream does not end where its member does")

    def _keep(self, anchor: _Anchor) -> _Anchor:
        self.anchors = sorted({*self.anchors, anchor})
        return anchor

    def tail(self, span: int) -> tuple[int, bytes]:
        """The exact bytes inflated from about `span` bytes before the stream's end, and the .mcd offset of the
        first: the stream's end says where they lie."""
        guess = max(0, self.csize - span)
        for _ in range(LANDS):
            try:
                pos, bit = self._sync(guess)
            except _Unplaced:               # a last block longer than `span`: its start lies before
                if not guess:
                    raise
                guess = max(0, guess - span)
                continue
            out, bad = bytearray(), 0
            try:
                for piece, bad, _ in self._from(pos, bit, span):
                    out += piece
            except (zlib.error, _Lost):     # not a block start of this stream after all: the next one is tried
                guess = pos + 1
                continue
            start = self.size - len(out)
            if start < 0:
                raise ValueError(f"{self.name}: its end inflates to more than the {self.size} bytes it should hold")
            self._keep(_Anchor(start, start + bad, pos, bit))
            return start + bad, bytes(out[bad:])
        raise ValueError(f"{self.name}: no deflate block start was found {span} bytes before the end of its stream")

    def _place(self, rows: _Rows, drop: int, pos: int, bit: int, ended: bool) -> list[tuple[int, _Acq]]:
        """The .mcd offsets that the first byte of the rows found after the block start (pos, bit) may have, each
        with its acquisition: those the rows fit that lie between the block starts known before and after."""
        lo = max((x for x in self.anchors if (x.pos, x.bit) <= (pos, bit)), key=lambda x: (x.pos, x.bit))
        hi = min((x for x in self.anchors if (x.pos, x.bit) > (pos, bit)), key=lambda x: (x.pos, x.bit),
                 default=_Anchor(self.size, self.size, self.csize, 0))
        fits = []
        for a in self.acqs:
            if a.stride != rows.stride:
                continue
            if ended:       # the rows run to an acquisition's last pixel
                end, width, height = rows.end       # type: ignore[misc]
                first = a.end - (end - rows.at)
                ok = ((a.width, a.height) == (width, height) and rows.width in (None, width)
                      and first == a.start + (rows.y * a.width + rows.x) * a.stride)
            else:
                ok = a.width == rows.width and rows.reach < a.width and rows.y < a.height
                first = a.start + (rows.y * a.width + rows.x) * a.stride
            if ok and a.start <= first < a.end and lo.inner <= first - rows.at - drop and first <= hi.inner:
                fits.append((first, a))
        return fits

    def _land(self, guess: int) -> _Anchor:
        """A new block start at or after byte `guess` of the stream, with the .mcd offset it inflates to. The
        pixel rows inflated after it tell: the width at which X starts again and the row's Y name the acquisition
        where one only fits between the block starts known around; else the rows are inflated up to the end of
        their acquisition, whose width and height name it. Rows that fit several acquisitions raise."""
        strides = sorted({a.stride for a in self.acqs})
        for _ in range(LANDS):
            pos, bit = self._sync(guess)
            out, drop, look, rows, bad = bytearray(), 0, LOOK, None, 0     # out: the exact bytes, `drop` before them
            try:
                run = self._from(pos, bit, STEP)
                more = True
                while more:
                    piece, bad, exact = next(run, (b"", bad, True))
                    more = bool(piece)
                    out += piece
                    if not exact:
                        continue
                    if not drop and bad:
                        del out[:bad]
                        drop = bad
                    if more and len(out) < look:
                        continue
                    look *= 2
                    rows = _rows(memoryview(out), strides)
                    if rows is None:
                        if len(out) >= 4 * LOOK or not more:
                            raise _NoRows()
                        continue
                    fits = self._place(rows, drop, pos, bit, False) if rows.width else []
                    if len(fits) != 1 and rows.end:
                        fits = self._place(rows, drop, pos, bit, True)
                    if len(fits) == 1:
                        inner = fits[0][0] - rows.at - drop
                        return self._keep(_Anchor(inner, inner + drop, pos, bit))
                    if rows.end or not more:
                        if not fits:        # rows of an acquisition this snippet does not read (one that was stopped)
                            raise _NoRows()
                        raise ValueError(
                            f"{self.name}: byte {pos} of its deflate stream inflates to pixel rows of width "
                            f"{rows.end[1] if rows.end else rows.width}"
                            + (f" that end at height {rows.end[2]}" if rows.end else f" from Y={rows.y} on")
                            + f", which {len(fits)} acquisitions fit (IDs {[a.id for _, a in fits]}): this snippet "
                            "tells an acquisition read from the middle of the stream by its width and height, and "
                            "these are alike")
            except _NoRows:                 # images, text or rows that fit nothing: further on
                guess = pos + OVER
            except (zlib.error, _Lost):     # not a block start of this stream after all: the next one is tried
                guess = pos + 1
            if guess >= self.csize:
                break
        raise _Unplaced(f"{self.name}: no deflate block start followed by pixel rows was found from byte {guess} "
                         "of its stream on")

    def _guess(self, inner: int) -> int:
        """About where in the stream the .mcd offset lies: on the line between the block starts known around it."""
        lo = max(x for x in self.anchors if x.inner <= inner)
        hi = min((x for x in self.anchors if x.inner > inner), default=_Anchor(self.size, self.size, self.csize, 0))
        along = (inner - lo.inner) * (hi.pos - lo.pos) // max(1, hi.inner - lo.inner)
        return min(self.csize - 1, lo.pos + along)

    def read(self, a: int, b: int) -> bytes:
        """Bytes [a, b) of the .mcd."""
        margin, tried = MARGIN, 0
        while True:
            anchor = max(x for x in self.anchors if x.clean <= a)
            if a - anchor.clean > NEAR and tried < TRIES:
                # a nearer start: where the offset a margin before `a` should lie. One that turns out to lie after
                # `a` is a known place above it, and the next guess is made from there
                tried += 1
                try:
                    landed = self._land(self._guess(max(0, a - margin)))
                except _Unplaced:           # nothing that can be placed from there on: from further before
                    landed = None
                if landed is None or landed.clean > a or landed == anchor:
                    margin *= 2
                continue
            if a - anchor.clean > FAR:
                raise ValueError(f"{self.name}: no deflate block start was placed within {FAR} bytes before byte "
                                 f"{a} of the .mcd in {TRIES} tries (known at {[x.clean for x in self.anchors]})")
            skip, need = a - anchor.inner, b - anchor.inner
            out, done, bad = bytearray(), 0, 0
            for piece, bad, _ in self._from(anchor.pos, anchor.bit, (need >> 2) + PROOF):
                if done + len(piece) > skip:
                    out += piece[max(0, skip - done):]
                done += len(piece)
                if done >= need:
                    break
            if done < need:
                raise ValueError(f"{self.name}: bytes {a}..{b} lie past the {self.size} bytes it inflates to")
            if bad <= skip:
                return bytes(out[:b - a])
            # bytes wanted depend on what lies before this start: it is exact only later, so an earlier one is used
            self.anchors.remove(anchor)
            self._keep(anchor._replace(clean=anchor.inner + bad))


class _Plain:
    """An .mcd that is read by range: a plain url or a stored zip member."""

    def __init__(self, fh: BinaryIO, name: str):
        self._fh, self.name = fh, name
        self.size = fh.seek(0, 2)
        self.acqs: list[_Acq] = []

    def tail(self, span: int) -> tuple[int, bytes]:
        start = max(0, self.size - span)
        return start, self.read(start, self.size)

    def read(self, a: int, b: int) -> bytes:
        self._fh.seek(a)
        return self._fh.read(b - a)


def _source(url: str, io: IO) -> _Stream | _Plain:
    try:
        return _Plain(io.open(url), url)
    except NeedsFetch:
        outer, sep, member = url.partition("::")
        if not sep:
            raise ValueError(f"{url}: its host does not serve ranges, and an .mcd is not staged whole") from None
    try:
        whole = io.open(outer)
        with ZipFile(whole) as z:
            info = z.getinfo(member)
    except (BadZipFile, KeyError) as e:
        raise ValueError(f"{url}: {outer} is not a zip that holds {member!r} ({e})") from e
    if info.flag_bits & 1 or info.compress_type != ZIP_DEFLATED:
        raise ValueError(f"{url} is encrypted or packed by method {info.compress_type}; stored and deflated "
                         "members are read")
    whole.seek(info.header_offset)
    head = whole.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{url}: no local header where the zip's directory says")
    start = info.header_offset + 30 + sum(struct.unpack("<2H", head[26:30]))
    return _Stream(whole, start, info.compress_size, info.file_size, url)


def _whole(text: str | None) -> int:
    return int(text) if text is not None and re.fullmatch(r"\s*\d+\s*", text) else -1


def _parse(xml: str) -> list[_Acq]:
    """The acquisitions of an .mcd's XML, in the order of their pixel rows in the file."""
    def records(tag: str) -> list[dict[str, str]]:
        return [{k: unescape(v) for k, v in FIELD.findall(body)}
                for body in re.findall(rf"<{tag}>(.*?)</{tag}>", xml, re.S)]

    channels: dict[int, list[tuple[int, str, str]]] = {}
    for c in records("AcquisitionChannel"):
        channels.setdefault(_whole(c.get("AcquisitionID")), []).append(
            (_whole(c.get("OrderNumber")), c.get("ChannelName", ""), c.get("ChannelLabel", "")))
    acqs = []
    for r in records("Acquisition"):
        columns = sorted(channels.get(_whole(r.get("ID")), []))
        try:
            pitch = (float(r["AblationDistanceBetweenShotsY"]), float(r["AblationDistanceBetweenShotsX"]))
            pitch = pitch if min(pitch) > 0 else None
        except (KeyError, ValueError):
            pitch = None
        acqs.append(_Acq(_whole(r.get("ID")), r.get("Description", ""), _whole(r.get("MaxX")),
                         _whole(r.get("MaxY")), _whole(r.get("DataStartOffset")), _whole(r.get("DataEndOffset")),
                         len(columns), tuple(c[1] for c in columns[len(LEAD):]),
                         tuple(c[2] for c in columns[len(LEAD):]), pitch,
                         f"{r.get('SegmentDataFormat')}, {r.get('ValueBytes')} bytes a value"
                         + ("" if tuple(c[1] for c in columns[:len(LEAD)]) == LEAD else
                            f", first columns {[c[1] for c in columns[:len(LEAD)]]}")))
    return sorted(acqs, key=lambda a: a.start)


def _whole_table(a: _Acq) -> bool:
    """Whether the acquisition is one this snippet reads: float32 rows X, Y, Z and channels, every pixel there."""
    return (a.kind == "Float, 4 bytes a value" and a.columns > len(LEAD) and 0 < a.width <= MAX_EDGE
            and 0 < a.height <= MAX_EDGE and a.start >= 0 and a.end - a.start == a.width * a.height * a.stride)


class _Mcd:
    """One .mcd: its acquisitions and their pixel rows."""

    def __init__(self, url: str, io: IO):
        self.url, self.src = url, _source(url, io)
        span = TAIL
        while True:
            start, data = self.src.tail(span)
            at = data.rfind(OPEN)
            stop = data.find(CLOSE, at) if at >= 0 else -1
            if stop >= 0:
                break
            if span >= TAIL_MAX or start == 0:
                raise ValueError(f"{url}: not an .mcd this snippet reads: no <MCDSchema> document (UTF-16) in its "
                                 f"last {len(data)} bytes; its last bytes are {data[-80:]!r}")
            span *= 2
        self.acqs = _parse(data[at:stop + len(CLOSE)].decode("utf-16-le", "replace"))
        # what places a block start: the acquisitions whose rows are whole, each with the bytes the XML gives it
        self.src.acqs = [a for a in self.acqs if _whole_table(a)]

    def offer(self) -> str:
        return (f"the file has {len(self.acqs)} acquisitions (ID: description, width x height): "
                + ", ".join(f"{a.id}: {a.description!r}, {a.width} x {a.height}" for a in self.acqs))

    def rows(self, a: _Acq, y0: int, y1: int) -> np.ndarray:
        """Pixel rows y0..y1 of the acquisition as (y1 - y0, width, channels), each checked against its X and Y."""
        n = (y1 - y0) * a.width
        first = a.start + y0 * a.width * a.stride
        data = self.src.read(first, first + n * a.stride)
        table = np.frombuffer(data, "<f4").reshape(n, a.columns) if len(data) == n * a.stride else None
        k = np.arange(y0 * a.width, y0 * a.width + n)
        if table is None or not (np.array_equal(table[:, 0], k % a.width) and np.array_equal(table[:, 1], k // a.width)):
            raise ValueError(f"{self.url}: bytes {first}.. of the .mcd are not pixel rows {y0}..{y1} of acquisition "
                             f"{a.id} ({a.width} x {a.height}): their X and Y do not count the pixels")
        return table[:, len(LEAD):].reshape(y1 - y0, a.width, a.columns - len(LEAD))


_OPENED: dict[str, tuple[IO, _Mcd]] = {}    # the .mcd opened last: the arrays of a binding are acquisitions of one
_KEPT: list = []                            # [array, y0, y1, rows]: the rows read last, with every channel


class _Image:
    access = "chunk"

    def __init__(self, mcd: _Mcd, acq: _Acq, chosen: tuple[int, ...]):
        self._mcd, self._acq, self._chosen = mcd, acq, np.array(chosen)
        self.axes = "cyx"
        self.shape = (len(chosen), acq.height, acq.width)
        self.dtype = np.dtype("float32")
        self.voxel_size_nm = {"y": acq.pitch[0] * 1000.0, "x": acq.pitch[1] * 1000.0} if acq.pitch else None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        c, y, x = (region.get(ax, slice(None)) for ax in self.axes)
        ys = np.arange(self.shape[1])[y]
        if not np.size(ys):
            block = np.zeros((0, self.shape[2], self._acq.columns - len(LEAD)), np.float32)
        else:
            y0, y1 = int(np.min(ys)), int(np.max(ys)) + 1
            if not (_KEPT and _KEPT[0] is self and _KEPT[1] <= y0 and y1 <= _KEPT[2]):
                _KEPT[:] = [self, y0, y1, self._mcd.rows(self._acq, y0, y1)]
            block, ys = _KEPT[3], ys - _KEPT[1]
        part = block[:, :, self._chosen[c]]         # (rows, width) of one channel, or (rows, width, channels)
        part = np.moveaxis(part, -1, 0) if part.ndim == 3 else part
        return np.array(part[..., int(ys) if np.ndim(ys) == 0 else ys, :][..., x], dtype=np.float32)


def _listed(a: _Acq) -> str:
    return (f"acquisition {a.id} has {len(a.names)} channels (name = label): "
            + ", ".join(f"{n!r} = {l!r}" for n, l in zip(a.names, a.labels)))


def _chosen(a: _Acq, value: object, url: str) -> tuple[int, ...]:
    if value is None:
        return tuple(range(len(a.names)))
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{url}: params.channels {value!r} is not a list of channel names or labels, each a string "
                         f"written as the file has it; {_listed(a)}")
    picked = []
    for v in value:
        hits = [i for i, n in enumerate(a.names) if n == v] or [i for i, l in enumerate(a.labels) if l == v]
        if len(hits) != 1 or hits[0] in picked:
            raise ValueError(f"{url}: params.channels names {v!r}, which acquisition {a.id} "
                             + ("does not have" if not hits else "has more than once" if len(hits) > 1 else
                                "was asked for twice") + f"; {_listed(a)}")
        picked.append(hits[0])
    return tuple(picked)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one .mcd per array, got {len(src.urls)} urls")
    url = src.urls[0]
    held = _OPENED.get(url)
    if held is None or held[0] is not io:
        _OPENED.clear()
        _OPENED[url] = held = (io, _Mcd(url, io))
    mcd = held[1]
    want = src.params.get("acquisition")
    hits = [a for a in mcd.acqs if not isinstance(want, bool) and a.id == want]
    if len(hits) != 1:
        raise ValueError(f"{url}: params.acquisition "
                         + ("is needed: the ID of one acquisition" if want is None else
                            f"{want!r} is not the ID (a whole number) of one acquisition of the file") + f"; {mcd.offer()}")
    acq = hits[0]
    if not _whole_table(acq):
        raise ValueError(f"{url}: acquisition {acq.id} ({acq.description!r}) is not one this snippet reads: the XML "
                         f"gives it {acq.width} x {acq.height} pixels, {acq.columns} columns ({acq.kind}) and bytes "
                         f"{acq.start}..{acq.end}; this snippet reads float32 rows of X, Y, Z and one or more "
                         "channels that hold every pixel (width x height x columns x 4 bytes), and does not fill "
                         "in an acquisition that was stopped")
    return _Image(mcd, acq, _chosen(acq, src.params.get("channels"), url))
