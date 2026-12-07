"""One TIFF (multi-page or single) that is a member of a zip which is itself a member of a plain, uncompressed
tar, read with tifffile; optionally only a box of it: its z planes `z_first`..`z_last`, every `z_step`-th of them,
its rows `y_first`..`y_last` and its columns `x_first`..`x_last`.

The url is the tar's own. Nothing is fetched whole: the tar's headers are walked by range reads (512 bytes each,
pax and GNU long-name headers included) to find where the zip named by `zip` lies, the zip's directory is read
from the end of that byte range, and the TIFF named by `member` is read from its own bytes inside it. A stored
member is read by range, page by page. A deflated member is inflated from its start as far as the reads have
reached and no further, and what was inflated is kept.

The box is a fixed part of the file that the binding declares, so that a volume and a label that covers only its
centre, or only some of its planes, are presented on one grid."""
import io as stdio
import struct
import tarfile
import zipfile
import zlib
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tar-zip-member-krokicki-34"
READ = 1 << 18      # packed bytes of a deflated member asked for at a time
SHOWN = 40          # names quoted in an error that lists what the tar or the zip offers
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
        self._base, self._offset, self._length, self._pos = base, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._base.seek(self._offset + self._pos)
        data = self._base.read(end - self._pos)
        if len(data) != end - self._pos:
            raise OSError(f"bytes {self._offset + self._pos}..{self._offset + end} read back as {len(data)} bytes")
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


class _Inflated(stdio.RawIOBase):
    """A deflated zip member as a seekable file. A deflate stream has no index, so a read inflates the member
    from where the last one stopped up to its own end, and the bytes inflated so far are kept: a read behind them
    costs nothing, and bytes past the furthest read are never asked for. The member's length and CRC, as the zip's
    directory states them, are checked when its last byte is reached."""

    def __init__(self, packed: BinaryIO, length: int, crc: int, name: str):
        self._packed, self._length, self._want, self._name = packed, length, crc, name
        self._inflater, self._data, self._crc, self._pos = zlib.decompressobj(-15), bytearray(), 0, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def _reach(self, end: int) -> None:
        while len(self._data) < end:
            chunk = b"" if self._inflater.eof else self._packed.read(READ)
            out = self._inflater.decompress(chunk) if chunk else self._inflater.flush()
            self._crc = zlib.crc32(out, self._crc)
            self._data += out
            if len(self._data) > self._length or (not chunk and len(self._data) < self._length):
                raise OSError(f"zip member {self._name!r} inflates to {len(self._data)} bytes"
                              f"{' or more' if chunk else ''}, its directory entry says {self._length}")
            if len(self._data) == self._length and self._crc != self._want:
                raise OSError(f"zip member {self._name!r} inflates to CRC {self._crc:08x}, its directory entry "
                              f"says {self._want:08x}")

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._reach(end)
        data = bytes(self._data[self._pos:end])
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _is_tiff(name: str) -> bool:
    return name.lower().endswith((".tif", ".tiff"))


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _zip_in_tar(base: BinaryIO, url: str, wanted: str | None) -> tuple[str, int, int]:
    """(name, offset of its bytes, length) of the tar's regular member that `wanted` names: by its full name (a
    leading ./ aside), or by the end of it after a /, when one member ends so. The whole tar is walked, header by
    header: a name written twice is the later entry, as tar reads it."""
    try:
        with tarfile.open(fileobj=base, mode="r:") as tar:
            files = {m.name.removeprefix("./"): (m.offset_data, m.size)
                     for m in tar if m.isreg() and not m.issparse()}
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar ({e}); a tar.gz or a zip needs another snippet") from None
    zips = [n for n in files if n.lower().endswith(".zip") and not n.rpartition("/")[2].startswith("._")]
    offers = (f"the tar's zip members: {_quote(zips)}" if zips else
              f"the tar has no member ending in .zip; its files: {_quote(list(files))}")
    if not isinstance(wanted, str) or not wanted:
        raise ValueError(f"params.zip must name the zip inside {url} that holds the TIFF, got {wanted!r}; {offers}")
    name = wanted.removeprefix("./")
    found = [name] if name in files else [n for n in files if n.endswith("/" + name)]
    if len(found) != 1:
        raise ValueError(f"params.zip {wanted!r} names {'no' if not found else 'several'} "
                         f"member{'s' if found else ''} of {url}{': ' + _quote(found) if found else ''}; {offers}")
    return found[0], *files[found[0]]


def _tiff_in_zip(base: BinaryIO, url: str, name: str, offset: int, length: int,
                 wanted: str | None) -> tuple[BinaryIO, str]:
    """(the TIFF's bytes as a seekable file, access) for the member `wanted` of the zip that is `length` bytes at
    `offset` of the tar: a stored member by range (`plane`), a deflated one inflated as far as it is read
    (`file`)."""
    part = _Part(base, offset, length)
    try:
        archive = zipfile.ZipFile(part)
    except zipfile.BadZipFile as e:
        raise ValueError(f"member {name!r} of {url} is not a zip file: {e}") from None
    files = sorted(i.filename for i in archive.infolist()
                   if not i.is_dir() and not i.filename.startswith("__MACOSX/"))
    tiffs = [n for n in files if _is_tiff(n)]
    offers = (f"its TIFF members: {_quote(tiffs)}" if tiffs else
              f"it has no member ending in .tif or .tiff; its files: {_quote(files)}")
    if not isinstance(wanted, str) or not wanted:
        raise ValueError(f"params.member must be the TIFF's full name in the zip {name!r}, got {wanted!r}; {offers}")
    info = archive.getinfo(wanted) if wanted in archive.namelist() else None
    if info is None or info.is_dir():
        raise ValueError(f"params.member {wanted!r} is not a file of the zip {name!r} in {url}; {offers}")
    if info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError(f"member {wanted!r} of the zip {name!r} is encrypted or packed with method "
                         f"{info.compress_type}; stored and deflated members are read")
    part.seek(info.header_offset)
    head = part.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"member {wanted!r} of the zip {name!r} has no local header at byte {info.header_offset}")
    at = offset + info.header_offset + 30 + sum(struct.unpack("<HH", head[26:30]))
    if info.compress_type == zipfile.ZIP_STORED:
        return _Part(base, at, info.file_size), "plane"
    return _Inflated(_Part(base, at, info.compress_size), info.file_size, info.CRC, wanted), "file"


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, access: str, axes: str | None,
                 box: dict[str, tuple[int | None, int | None]], z_step: int | None):
        self.tif, self.access = tif, access
        s = tif.series[0]
        key = s.keyframe
        page = tuple(key.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"series shape {s.shape} does not end in its page shape {page}")
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])   # dims that index pages
        self._page_shape, self._ndim = page, len(s.shape)
        # a stack whose planes lie in the file one after another (as ImageJ writes it): plane k is found by its
        # place, and the IFDs behind the pixels, which tifffile would look up for a page, are not read
        self._stack_at = s.dataoffset if key.is_final and len(page) == 2 else None
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        full_shape = tuple(s.shape[i] for i in self._keep)
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"tifffile axes {s.axes!r} {tuple(s.shape)} do not map to czyx; "
                                 "set params.axes (with a reason in the binding)")
        if not isinstance(axes, str) or len(axes) != len(full_shape):
            raise ValueError(f"params.axes {axes!r} must be one letter of czyx for each of the {len(full_shape)} "
                             f"axes {full_shape} (tifffile {s.axes!r} {tuple(s.shape)})")
        self._full_axes = axes
        sizes = dict(zip(axes, full_shape))
        self._first = {a: 0 for a in "zyx"}            # file index of the array's index 0, per boxed axis
        self._step = {a: 1 for a in "zyx"}             # file indices from one array index to the next
        for a, (first, last) in box.items():
            step = z_step if a == "z" and z_step is not None else 1
            if first is None and last is None and step == 1:
                continue
            if a not in sizes:
                raise ValueError(f"params.{a}_first/{a}_last{'/z_step' if a == 'z' else ''} are set, but tifffile "
                                 f"axes {s.axes!r} {tuple(s.shape)} map to {axes!r}, which has no {a} axis")
            first, last = first or 0, sizes[a] - 1 if last is None else last
            if not 0 <= first <= last < sizes[a]:
                raise ValueError(f"params.{a}_first {first} .. {a}_last {last} is not a run of the file's "
                                 f"{sizes[a]} {a} indices (0-based, both ends included)")
            if step < 1:
                raise ValueError(f"params.z_step must be 1 or more, got {step}")
            self._first[a], self._step[a], sizes[a] = first, step, (last - first) // step + 1
        self.axes = "".join(sizes)      # check_array (run by the harness) checks letters and length
        self.shape = tuple(sizes.values())
        self.voxel_size_nm = _voxel_size(tif, self.axes)
        if self.voxel_size_nm and "z" in self.voxel_size_nm:
            self.voxel_size_nm["z"] *= self._step["z"]      # the distance between the planes the array keeps

    def __del__(self):          # the harness never closes arrays
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        full: dict[str, int | slice] = dict(region)
        for a, n in zip(self.axes, self.shape):
            if a in self._first:
                full[a] = _shift(full.get(a, slice(None)), self._first[a], self._step[a], n)
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self._full_axes):
            idx[i] = full.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        cut = np.broadcast_to(np.zeros((), self.dtype), self._page_shape)[tuple(idx[n:])].shape
        out = np.empty((keys.size,) + cut, self.dtype)
        if out.size:
            for i, k in enumerate(np.ravel(keys)):
                out[i] = self._page(int(k), tuple(idx[n:]))
        return out.reshape(np.shape(keys) + cut)

    def _page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` of page k of the series: from the rows `sel` covers alone when the page's rows can be read
        straight from the file, else from the whole page as tifffile decodes it."""
        if self._stack_at is not None:
            height, width = self._page_shape
            at: int | None = self._stack_at + k * height * width * self.dtype.itemsize
        else:
            page = self.tif.series[0].pages[k]
            at = None if page is None or len(sel) != 2 else _rows_at(page)
        if at is None:
            return self.tif.asarray(key=k, series=0)[sel]
        height, width = self._page_shape
        ys, xs = sel
        rows = np.arange(height)[ys]            # the file rows asked for, in the order asked
        if rows.size == 0:
            return np.empty((0, width), self.dtype)[:, xs]
        lo, hi = int(rows.min()), int(rows.max())
        stored = self.dtype.newbyteorder(self.tif.byteorder)
        fh = self.tif.filehandle
        fh.seek(at + lo * width * stored.itemsize)
        data = fh.read((hi - lo + 1) * width * stored.itemsize)
        if len(data) != (hi - lo + 1) * width * stored.itemsize:
            raise OSError(f"page {k}: rows {lo}..{hi} read back as {len(data)} bytes")
        block = np.frombuffer(data, stored).reshape(hi - lo + 1, width)
        return block[rows - lo][..., xs]


def _rows_at(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """The file offset of row 0 of a page whose rows lie in the file as they are, one after another: uncompressed
    whole-byte samples, one per pixel, no predictor, strips (or full-width tiles) in order with no gap. None for
    any other page."""
    key = page.keyframe
    if not key.is_final or key.dtype is None or len(key.shape) != 2:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != key.shape[0] * key.shape[1] * key.dtype.itemsize:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _shift(sel: int | slice, first: int, step: int, n: int) -> int | slice:
    """A selection on the array's n indices of one axis as the same selection on the file's: the array's index i
    is the file's index first + i * step."""
    if not isinstance(sel, slice):
        k = int(sel) + n if int(sel) < 0 else int(sel)
        if not 0 <= k < n:
            raise IndexError(f"index {sel} is out of range for an axis of {n}")
        return first + k * step
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0)
    stop = first + r.stop * step
    return slice(first + r.start * step, stop if stop >= 0 else None, r.step * step)   # reversed, down to file index 0


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def _int(params: dict, name: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"params.{name} must be an integer, got {v!r}")
    return v


def _open(base: BinaryIO, url: str, params: dict) -> tuple[tifffile.TiffFile, str]:
    """(the TIFF that params.zip and params.member name in the tar `base`, its access)."""
    name, offset, length = _zip_in_tar(base, url, params.get("zip"))
    fh, access = _tiff_in_zip(base, url, name, offset, length, params.get("member"))
    try:
        return tifffile.TiffFile(fh), access
    except tifffile.TiffFileError as e:
        raise ValueError(f"member {params.get('member')!r} of the zip {name!r} is not a TIFF file: {e}") from None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one TIFF of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url[url.find("://") + 3:]:
        raise ValueError(f"{NAME} takes the tar's plain url, with the zip inside it as params.zip and the TIFF "
                         f"inside that as params.member, not {url!r}")
    box = {a: (_int(src.params, f"{a}_first"), _int(src.params, f"{a}_last")) for a in "zyx"}
    z_step = _int(src.params, "z_step")
    try:
        tif, access = _open(io.open(url), url, src.params)
    except NeedsFetch:      # a server without Range: the tar has to be staged whole
        tif, access = _open(open(io.fetch(url), "rb"), url, src.params)
    return _Tiff(tif, access, src.params.get("axes"), box, z_step)
