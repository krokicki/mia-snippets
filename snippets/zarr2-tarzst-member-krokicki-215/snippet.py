"""One Zarr v2 array whose directory is a set of members of a zstd-compressed tar archive
(`set.tar.zst` holding `zarr_data/set_test/images.zarr/{.zarray, 0.0.0.0, ...}`), for an archive of any size:
neither the archive nor its inflated bytes are ever held whole in memory or written anywhere.

A zstd frame has no index and starts only at its first byte, and the harness environment has a one-shot zstd
decoder only (`imagecodecs.zstd_decode`: a whole frame in, its whole content out). This snippet walks the frame's
blocks itself (a frame header, then blocks of at most 128 KiB behind 3-byte headers: raw, RLE or compressed) and
has the decoder inflate one *piece* of the stream at a time (64 MiB of archive bytes), as a frame of its own:

    frame header | the frame's earlier compressed blocks | the inflated bytes before the piece | the piece
                   (behind a window of zeros)             (one window, as raw blocks)

A compressed block depends on what came before it in two ways. Its matches copy from the last `Window_Size`
inflated bytes, which the raw blocks give back exactly. Its entropy tables and its three repeat offsets may be
those of an earlier compressed block; that state is a function of the compressed blocks' own bits and not of the
bytes they copy, so the frame's earlier compressed blocks, replayed in order over a window of zeros, leave the
decoder in the state the piece was written for. What the replay inflates is dropped: the piece's bytes are the
tail of the output. Raw and RLE blocks carry no state and are not replayed, so the replay is short where the
archive holds data that is compressed already (the blosc chunks of a Zarr store: 87 % of the sample archive is
raw blocks).

Each piece keeps the archive offset it starts at and the window before it, so a later read of a chunk inflates
the piece (or two) that holds it and nothing else. The first time a piece is read again, a replay of only the 64
compressed blocks before it is tried and compared, byte for byte, with the full one; where it gives the same
piece (nearly always: tables and offsets are renewed every few blocks) later reads of that piece use it.

The inflated stream is walked as a tar (`tarfile`, forward only) as far as the members asked for: `.zarray` at
open, the chunks at each read. Compressed bytes come through `io.open` (range requests, cached and counted by
`io`); nothing behind the last member needed is asked for. Chunks are decoded here (blosc, zstd, zlib, gzip or
none), a chunk the archive does not hold is `fill_value`.
"""
import bisect
import itertools
import json
import posixpath
import tarfile
import zlib
from typing import BinaryIO, Callable, Iterator

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr2-tarzst-member-krokicki-215"
MAGIC = b"\x28\xb5\x2f\xfd"     # a zstd frame
BLOCK_MAX = 1 << 17             # the most a zstd block inflates to, and the most a raw or compressed one stores
PIECE = 64 << 20                # archive bytes inflated at a time, or WINDOWS windows when that is more
WINDOWS = 4                     # a piece is at least this many windows, so the kept windows stay a fraction
WINDOW_MAX = 1 << 27            # the largest Window_Size read (zstd --long=27, and libzstd's own default limit)
REPLAY_MAX = 2 << 30            # the most the replayed compressed blocks of one frame may inflate to
KEEP = 64                       # compressed blocks replayed for a piece once that few are seen to give it
PIECES = 2                      # inflated pieces kept, most recent last
TAR_READ = 1 << 20              # inflated bytes tarfile takes at a time
META_MAX = 1 << 20              # a .zarray longer than this is not read
ARCHIVES = 2                    # archives this module keeps open, so a raw and its label share one walk
CHUNK_BYTES = 256 << 20         # decoded chunks one array keeps
NAMES_MAX = 60                  # array directories or member names an error lists
SAMPLES_MAX = 4                 # a 4-d array whose last dimension is at most this is read as z, y, x, samples
DEFAULT_AXES = {2: "yx", 3: "zyx"}      # stored order by rank; 4 dimensions: see _axes
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "blosc": imagecodecs.blosc_decode,
    "zstd": imagecodecs.zstd_decode,
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
}


class _Frame:
    """One zstd frame while and after it is walked."""

    def __init__(self, window: int, checksum: bool) -> None:
        self.window = window                    # Window_Size: how far back a match may reach
        self.checksum = checksum                # 4 bytes follow the last block
        exponent = max(0, (window - 1).bit_length() - 10)
        # the header of the frames built here: no content size, no checksum, a window of 2^(10 + exponent) >= window
        self.header = MAGIC + bytes([0, exponent << 3])
        self.zeros = _blocks(window, None)      # a window of zeros, as RLE blocks
        self.cblocks: list[bytes] = []          # its compressed blocks so far, each with its 3-byte header
        self.regen = 0                          # the bytes those inflate to
        self.tail = b""                         # its last `window` inflated bytes so far


class _Piece:
    """A run of blocks of one frame that is inflated together."""
    __slots__ = ("out", "size", "at", "length", "last", "frame", "prior", "window", "keep")

    def __init__(self, out: int, size: int, at: int, length: int, last: int, frame: _Frame) -> None:
        self.out, self.size = out, size         # inflated offset and length
        self.at, self.length = at, length       # archive offset and length of its blocks
        self.last = last                        # offset in the piece of its last block's header
        self.frame, self.prior = frame, len(frame.cblocks)     # the frame's compressed blocks before it
        self.window = frame.tail                # the frame's inflated bytes before it, one window at most
        self.keep: int | None = None            # how many of `prior` (the last ones) give the piece; None: untried


def _blocks(size: int, data: bytes | None) -> bytes:
    """`data` as raw zstd blocks, or `size` zeros as RLE blocks; none of them the frame's last."""
    parts = []
    for i in range(0, size, BLOCK_MAX):
        n = min(BLOCK_MAX, size - i)
        parts.append((n << 3 | (0 if data is not None else 2)).to_bytes(3, "little"))
        parts.append(data[i:i + n] if data is not None else b"\0")
    return b"".join(parts)


class _Zstd:
    """The inflated bytes of a zstd file, by offset, through an index of pieces that grows as far as the reads go."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._where = io, url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self._size = self._fh.seek(0, 2)
        self._pieces: list[_Piece] = []
        self._outs: list[int] = []              # their inflated offsets, for bisect
        self._recent: dict[int, bytes] = {}     # inflated pieces by index, most recent last
        self._at = self._out = 0                # where the walk stands: archive offset, inflated offset
        self._frame: _Frame | None = None       # the frame the walk is in; None between frames
        self._end: int | None = None            # the inflated length, once the walk has met the archive's end

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._where), "rb")

    def _span(self, start: int, stop: int) -> bytes:
        """Archive bytes [start, stop), short only at the archive's end."""
        stop = min(stop, self._size)
        if stop <= start:
            return b""
        self._fh.seek(start)
        try:
            data = self._fh.read(stop - start)
        except NeedsFetch:      # a server that answers a range request with the whole file: staged whole, once
            self._fh = self._whole()
            self._fh.seek(start)
            data = self._fh.read(stop - start)
        if len(data) != stop - start:
            raise ValueError(f"{self._where}: {len(data)} bytes read at {start}, {stop - start} asked for")
        return data

    def _header(self) -> None:
        """Read what stands at the walk's offset: a frame's header (the walk is then in it) or a skippable frame."""
        at = self._at
        h = self._span(at, at + 18)
        if len(h) >= 8 and h[1:4] == b"\x2a\x4d\x18" and h[0] & 0xF0 == 0x50:      # a skippable frame: no content
            self._at = at + 8 + int.from_bytes(h[4:8], "little")
            return
        if h[:4] != MAGIC:
            raise ValueError(f"{self._where}: not a zstd frame at byte {at}: header={h[:4]!r} "
                             f"(a zstd frame starts with {MAGIC!r})")
        if len(h) < 6:
            raise ValueError(f"{self._where}: the zstd stream is cut short in a frame header at byte {at}")
        fhd = h[4]
        single, checksum, did = fhd >> 5 & 1, bool(fhd >> 2 & 1), (0, 1, 2, 4)[fhd & 3]
        fcs = (1 if single else 0, 2, 4, 8)[fhd >> 6]
        p = 5
        window = 0
        if not single:
            window = 1 << 10 + (h[p] >> 3)
            window += (window >> 3) * (h[p] & 7)
            p += 1
        if len(h) < p + did + fcs:
            raise ValueError(f"{self._where}: the zstd stream is cut short in a frame header at byte {at}")
        if int.from_bytes(h[p:p + did], "little"):
            raise ValueError(f"{self._where}: the zstd frame at byte {at} needs a dictionary "
                             f"(id {int.from_bytes(h[p:p + did], 'little')}), which this snippet does not have")
        p += did
        if single:              # no window descriptor: the window is the frame's whole content
            window = int.from_bytes(h[p:p + fcs], "little") + (256 if fcs == 2 else 0)
        if window > WINDOW_MAX:
            raise ValueError(f"{self._where}: the zstd frame at byte {at} has a window of {window} bytes; this "
                             f"snippet keeps one window per piece and reads windows up to {WINDOW_MAX} (--long=27)")
        self._frame = _Frame(max(window, 1 << 10), checksum)
        self._at = at + p + fcs

    def _inflate(self, frame: _Frame, prior: list[bytes], window: bytes, body: bytes, at: int) -> bytes:
        """What a frame of `prior` (compressed blocks, replayed for their state), `window` and the piece `body`
        inflates to. The piece is the output's tail."""
        parts = [frame.header, *([frame.zeros] if prior else []), *prior, _blocks(len(window), window), body]
        try:
            return imagecodecs.zstd_decode(b"".join(parts))
        except imagecodecs.ZstdError as e:
            raise ValueError(f"{self._where}: the zstd blocks from byte {at} on do not inflate: {e}") from None

    def _extend(self) -> None:
        """Inflate the next piece behind the walk, or find the archive's end."""
        while self._frame is None:
            if self._at >= self._size:
                if not self._at:
                    raise ValueError(f"{self._where}: the file is empty")
                self._end = self._out
                return
            self._header()
        frame, at = self._frame, self._at
        target = max(PIECE, WINDOWS * frame.window)
        data = self._span(at, at + target + BLOCK_MAX + 3)
        p = last = plain = count = 0
        fresh: list[bytes] = []
        ended = False
        while p < target and not ended:
            head = int.from_bytes(data[p:p + 3], "little")
            kind, n = head >> 1 & 3, head >> 3
            stored = 1 if kind == 1 else n      # an RLE block stores the one byte it repeats
            if p + 3 > len(data) or kind != 3 and n <= BLOCK_MAX and p + 3 + stored > len(data):
                raise ValueError(f"{self._where}: the zstd stream is cut short: a block at byte {at + p} runs past "
                                 f"the archive's {self._size} bytes, and the frame has not ended")
            if kind == 3 or n > BLOCK_MAX:
                raise ValueError(f"{self._where}: not a zstd block at byte {at + p} (header {data[p:p + 3].hex()})")
            if kind == 2:
                fresh.append(data[p:p + 3 + stored])
            else:
                plain += n
            last, ended, p, count = p, bool(head & 1), p + 3 + stored, count + 1
        if (len(frame.cblocks) + len(fresh)) * BLOCK_MAX > REPLAY_MAX and not ended:
            raise ValueError(f"{self._where}: the zstd frame has more than {REPLAY_MAX // BLOCK_MAX} compressed "
                             f"blocks before byte {at + p}. This snippet replays a frame's earlier compressed "
                             "blocks for each piece it inflates, which is bounded only where most of the archive "
                             "is stored (raw blocks: data that is compressed already); this archive needs a "
                             "streaming zstd decoder, which the harness environment does not have")
        body = bytearray(data[:p])
        body[last] |= 1                         # the piece's last block ends the frame built for it
        out = self._inflate(frame, frame.cblocks, frame.tail, bytes(body), at)
        lead = (frame.window if frame.cblocks else 0) + frame.regen + len(frame.tail)
        size = len(out) - lead
        if not plain <= size <= count * BLOCK_MAX:
            raise ValueError(f"{self._where}: the {count} zstd blocks from byte {at} on inflate to {size} bytes, "
                             f"which their headers do not allow ({plain} of them raw or RLE)")
        piece = _Piece(self._out, size, at, p, last, frame)
        inflated = out[lead:] if lead else out
        del out
        frame.cblocks += fresh
        frame.regen += size - plain
        frame.tail = inflated[-frame.window:] if size >= frame.window else (frame.tail + inflated)[-frame.window:]
        self._at = at + p + (4 if ended and frame.checksum else 0)
        if self._at > self._size:
            raise ValueError(f"{self._where}: the zstd stream is cut short: the frame's checksum is missing")
        self._out += size
        if ended:
            self._frame = None
        if size:
            self._pieces.append(piece)
            self._outs.append(piece.out)
            self._remember(len(self._pieces) - 1, inflated)

    def _remember(self, i: int, inflated: bytes) -> None:
        self._recent[i] = inflated
        while len(self._recent) > PIECES:
            del self._recent[next(iter(self._recent))]

    def _piece(self, i: int) -> bytes:
        """The inflated bytes of piece i."""
        if i in self._recent:
            self._recent[i] = inflated = self._recent.pop(i)
            return inflated
        pc = self._pieces[i]
        frame = pc.frame
        body = bytearray(self._span(pc.at, pc.at + pc.length))
        body[pc.last] |= 1
        keep = pc.prior if pc.keep is None else pc.keep
        out = self._inflate(frame, frame.cblocks[pc.prior - keep:pc.prior], pc.window, bytes(body), pc.at)
        if len(out) < pc.size:
            raise ValueError(f"{self._where}: the zstd blocks from byte {pc.at} on inflate to less on a second read")
        inflated = out[len(out) - pc.size:]
        del out
        if pc.keep is None:                     # the full replay was just made: do the last KEEP blocks do as well?
            pc.keep = pc.prior
            if pc.prior > KEEP:
                try:
                    short = self._inflate(frame, frame.cblocks[pc.prior - KEEP:pc.prior], pc.window, bytes(body), pc.at)
                except ValueError:              # a table the piece repeats was set further back
                    short = b""
                if len(short) >= pc.size and short[len(short) - pc.size:] == inflated:
                    pc.keep = KEEP
        self._remember(i, inflated)
        return inflated

    def read(self, start: int, stop: int, exact: bool = True) -> bytes:
        """Inflated bytes [start, stop). Short at the stream's end when not `exact`, an error there otherwise."""
        while self._out < stop and self._end is None:
            self._extend()
        if self._end is not None and stop > self._end:
            if exact:
                raise ValueError(f"{self._where}: the zstd stream inflates to {self._end} bytes, {stop} are wanted")
            stop = self._end
        if stop <= start:
            return b""
        i = bisect.bisect_right(self._outs, start) - 1
        parts = []
        while start < stop:
            pc = self._pieces[i]
            parts.append(self._piece(i)[start - pc.out:stop - pc.out])
            start, i = min(stop, pc.out + pc.size), i + 1
        return parts[0] if len(parts) == 1 else b"".join(parts)


class _Forward:
    """The inflated archive as the forward-only file that tarfile's stream mode reads."""

    def __init__(self, z: _Zstd) -> None:
        self._z, self._pos = z, 0

    def read(self, n: int) -> bytes:
        data = self._z.read(self._pos, self._pos + n, exact=False)
        self._pos += len(data)
        return data


def _name(name: str) -> str:
    """A member name as it is compared: `./a/x.zarr/.zarray` and `a/x.zarr/.zarray` are one member."""
    return posixpath.normpath(name)


class _Archive:
    """The regular members of the tar inside a zstd file, found as far as they are asked for."""

    def __init__(self, io: IO, url: str) -> None:
        self.io, self.where = io, url
        self.z = _Zstd(io, url)
        self.members: dict[str, tuple[int, int]] = {}   # name -> (offset of its data in the inflated tar, size)
        self.metas: dict[str, bytes] = {}               # array directory -> its .zarray
        self._walk: Iterator[None] | None = self._index()

    def _index(self) -> Iterator[None]:
        """Walk the tar's headers, stopping after each regular member."""
        try:
            with tarfile.open(fileobj=_Forward(self.z), mode="r|", bufsize=TAR_READ) as tar:
                for info in tar:
                    if not info.isreg() or info.issparse():
                        continue
                    name = _name(info.name)
                    self.members[name] = (info.offset_data, info.size)
                    if posixpath.basename(name) == ".zarray" and info.size <= META_MAX:
                        self.metas[posixpath.dirname(name) or "."] = tar.extractfile(info).read()
                    yield
        except tarfile.TarError as e:
            raise ValueError(f"{self.where}: the zstd stream does not hold a tar archive this snippet can walk: "
                             f"{e}") from None

    def _more(self) -> bool:
        """Walk to the next member; False at the archive's end."""
        if self._walk is not None and next(self._walk, self) is self:
            self._walk = None
        return self._walk is not None

    def find(self, name: str) -> tuple[int, int] | None:
        """Where a member's bytes are, walking on until it is met; None when the archive does not hold it."""
        while name not in self.members and self._more():
            pass
        return self.members.get(name)

    def meta(self, array: str) -> bytes | None:
        """The `.zarray` of an array directory, walking on until it is met."""
        while array not in self.metas and self._more():
            pass
        return self.metas.get(array)

    def offers(self) -> str:
        """What the whole archive holds, for an error: its array directories, or its files when it has none."""
        while self._more():
            pass
        if self.metas:
            listed = [f"{name} ({_says(body)})" for name, body in sorted(self.metas.items())]
            what = f"its {len(listed)} Zarr v2 array directories (those holding a .zarray)"
        else:
            listed = [f"{name} ({size} bytes)" for name, (_, size) in self.members.items()]
            what = f"no .zarray at all (a Zarr v3 array has zarr.json and is not read); its {len(listed)} files"
        more = f", ... ({len(listed)} in all)" if len(listed) > NAMES_MAX else ""
        return f"{what}: {', '.join(listed[:NAMES_MAX]) or 'none'}{more}"


def _says(body: bytes) -> str:
    """A .zarray in a few words, for a list of choices."""
    try:
        meta = json.loads(body)
        return f"shape {tuple(meta['shape'])}, {np.dtype(meta['dtype']).name}"
    except (ValueError, KeyError, TypeError):
        return "unreadable .zarray"


class _Zarr:
    """One Zarr v2 array of the archive, its dimensions in the order `czyx` gives them."""
    access = "chunk"
    voxel_size_nm: dict[str, float] | None = None       # .zarray has no place for one

    def __init__(self, archive: _Archive, array: str, body: bytes, axes: object) -> None:
        self._archive, self._dir = archive, array
        self._where = where = f"{archive.where} array {array}"
        try:
            meta = json.loads(body)
            if not isinstance(meta, dict):
                raise ValueError("not a JSON object")
            shape = tuple(int(n) for n in meta["shape"])
            chunks = tuple(int(n) for n in meta["chunks"])
            stored = np.dtype(meta["dtype"])
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(f"{where}: unreadable .zarray ({type(e).__name__}: {e}): {body[:200]!r}") from None
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{where}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        if not shape or len(chunks) != len(shape) or min(chunks) < 1 or min(shape) < 1:
            raise ValueError(f"{where}: shape {shape} with chunks {chunks}")
        if stored.kind not in "biuf":
            raise ValueError(f"{where}: dtype {meta['dtype']!r} is not a plain bool, integer or float type")
        if meta.get("filters"):
            raise ValueError(f"{where}: filters {meta['filters']!r} are not supported")
        compressor = meta.get("compressor")
        if compressor is not None and compressor.get("id") not in DECODERS:
            raise ValueError(f"{where}: compressor {compressor.get('id')!r} is not one of {sorted(DECODERS)}")
        self._decode: Callable[[bytes], bytes] | None = DECODERS[compressor["id"]] if compressor else None
        self._order: str = meta.get("order", "C")
        if self._order not in ("C", "F"):
            raise ValueError(f"{where}: order {self._order!r}")
        self._separator: str = meta.get("dimension_separator", ".")
        self._stored, self._chunks, self._stored_shape = stored, chunks, shape
        self.dtype: np.dtype = stored.newbyteorder("=")
        fill = meta.get("fill_value")
        self._fill = np.zeros((), self.dtype)[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.dtype)[()]
        order = _axes(axes, shape, where)               # one letter per stored dimension
        self.axes: str = "".join(a for a in "zcyx" if a in order)
        self._to_stored = [self.axes.index(a) for a in order]       # stored dimension -> presented dimension
        self._to_shown = [order.index(a) for a in self.axes]        # presented dimension -> stored dimension
        self.shape: tuple[int, ...] = tuple(shape[d] for d in self._to_shown)
        self._cache: dict[tuple[int, ...], np.ndarray] = {}         # decoded chunks, most recent last
        self._cached = 0

    def _chunk(self, cidx: tuple[int, ...]) -> np.ndarray | None:
        """A decoded chunk in stored order, or None for one the archive does not hold (fill_value)."""
        if cidx in self._cache:
            self._cache[cidx] = chunk = self._cache.pop(cidx)
            return chunk
        key = self._separator.join(map(str, cidx))
        found = self._archive.find(_name(f"{self._dir}/{key}"))
        if found is None:
            return None
        offset, size = found
        data = self._archive.z.read(offset, offset + size)
        if self._decode is not None:
            try:
                data = self._decode(data)
            except Exception as e:
                raise ValueError(f"{self._where}: chunk {key} ({size} bytes) does not decode: "
                                 f"{type(e).__name__}: {e}") from None
        want = int(np.prod(self._chunks)) * self._stored.itemsize
        if len(data) != want:
            raise ValueError(f"{self._where}: chunk {key} decodes to {len(data)} bytes, .zarray says {want} "
                             f"(chunks {self._chunks} of {self._stored.name})")
        chunk = np.frombuffer(data, self._stored).reshape(self._chunks, order=self._order)
        chunk = chunk.astype(self.dtype, copy=False)
        self._cache[cidx] = chunk
        self._cached += chunk.nbytes
        while self._cached > CHUNK_BYTES and len(self._cache) > 1:
            self._cached -= self._cache.pop(next(iter(self._cache))).nbytes
        return chunk

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._where}: region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        # per presented axis: the indices asked for (an int or a slice, checked against the shape by numpy)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        picks = [np.atleast_1d(asked[p]) for p in self._to_stored]          # per stored dimension
        if any(not pick.size for pick in picks):
            box = np.empty([pick.size for pick in picks], self.dtype)
        else:
            lo = [int(pick.min()) for pick in picks]
            hi = [int(pick.max()) + 1 for pick in picks]
            box = np.empty([h - l for l, h in zip(lo, hi)], self.dtype)
            spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, self._chunks)]
            for cidx in itertools.product(*spans):
                start = [i * c for i, c in zip(cidx, self._chunks)]
                src = tuple(slice(max(l, s) - s, min(h, s + c) - s)
                            for l, h, s, c in zip(lo, hi, start, self._chunks))
                dst = tuple(slice(max(l, s) - l, min(h, s + c) - l)
                            for l, h, s, c in zip(lo, hi, start, self._chunks))
                chunk = self._chunk(cidx)
                box[dst] = self._fill if chunk is None else chunk[src]
            box = box[np.ix_(*[pick - l for pick, l in zip(picks, lo)])]
        out = box.transpose(self._to_shown)
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def _axes(value: object, shape: tuple[int, ...], where: str) -> str:
    """The stored order of the dimensions, one letter of `czyx` each: params.axes, or what the rank says."""
    offers = (f"one letter of 'czyx' per dimension in the order .zarray stores them, each at most once, with y "
              f"and x, for shape {shape}; z is a stack of planes or patches, c the channels or colour samples")
    if value is None:
        if len(shape) in DEFAULT_AXES:
            return DEFAULT_AXES[len(shape)]
        if len(shape) == 4 and shape[-1] <= SAMPLES_MAX:
            return "zyxc"                       # a stack of images with their samples last, as image files have them
        raise ValueError(f"{where}: shape {shape} does not say which dimension is which (2 dimensions are read as "
                         f"yx, 3 as zyx, 4 with a last one of at most {SAMPLES_MAX} as zyxc); set params.axes: "
                         f"{offers}")
    if not (isinstance(value, str) and len(value) == len(shape) and len(set(value)) == len(value)
            and set(value) <= set("czyx") and {"y", "x"} <= set(value)):
        raise ValueError(f"{where}: params.axes {value!r} does not fit; it is {offers}")
    return value


_archives: dict[str, _Archive] = {}     # by url, most recent last: a raw and its label walk one archive once


def _archive(io: IO, url: str) -> _Archive:
    archive = _archives.pop(url, None)
    if archive is None or archive.io is not io:
        archive = _Archive(io, url)
    _archives[url] = archive
    while len(_archives) > ARCHIVES:
        del _archives[next(iter(_archives))]
    return archive


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array of one archive, got {len(src.urls)} urls")
    url, array = src.urls[0], src.params.get("array")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the array's directory with params.array "
                         "(io reads `::` as a zip member)")
    if array is not None and not (isinstance(array, str) and array.strip("/")):
        raise ValueError(f"params.array must be the path of an array directory in the archive, got {array!r}")
    archive = _archive(io, url)
    if array is None:           # the archive's only array, if it has one: known at its end
        offers = archive.offers()
        if len(archive.metas) != 1:
            raise ValueError(f"{url}: params.array is not set; set it to one of {offers}")
        array = next(iter(archive.metas))
    else:
        array = _name(array.strip("/")) if array.strip("/") != "." else "."
        if posixpath.basename(array) == ".zarray":
            array = posixpath.dirname(array) or "."
    body = archive.meta(array)
    if body is None:
        raise ValueError(f"{url} has no array directory {array!r} (no member {array}/.zarray); set params.array "
                         f"to one of {archive.offers()}")
    return _Zarr(archive, array, body, src.params.get("axes"))
