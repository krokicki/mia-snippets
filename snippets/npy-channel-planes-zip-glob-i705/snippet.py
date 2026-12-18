"""One channel of 3-D NumPy `.npy` files `(channel, y, x)`, members of a zip chosen by glob, as one `zyx` array of
whole numbers: one file per z plane in sorted name order, `params.channel` picking the index along each file's
first axis. For per-class masks saved one file per image, where each channel holds the ids of one class.

A file is what `np.save` writes: a short text header (shape, dtype, C or Fortran order) and then the values. The
header is parsed with `numpy.lib.format` and the values are taken from the member's bytes; nothing is unpickled,
and an object array is refused.

The files of a set need not share a dtype (masks written as int32 by one tool and as float64 by another). The
array has one integer dtype, and every plane is brought to it without changing a value: a float plane must hold
whole numbers, and every value must fit the dtype. A plane that cannot be brought over raises, naming the file
and the value.

Each url names the zip; `params.glob` picks the files inside it. The zip is read by range through `io.open`:
its directory and the first file's header when the array is opened, a file's bytes when its plane is read.
"""
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import ZIP_STORED, BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
DTYPES = ("int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64")     # what params.dtype takes
FLOAT_DEFAULT = "int32"     # the array's dtype when the first file is float and params.dtype is not given


def _folders(names: list[str]) -> str:
    """What a zip offers a glob, for an error: its files as `<folder>/*.<extension>` patterns with their counts."""
    counts: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
            counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown) - 30} more)" if len(shown) > 30 else "") or "no file"


class _File:
    """One `.npy` member of a zip: its header when made, one channel of its values when asked."""

    def __init__(self, zf: ZipFile, url: str, member: str):
        self._zf = zf
        self.name = f"{url}::{member}"
        self._info = zf.getinfo(member)
        with zf.open(self._info) as fh:
            self._header(fh)

    def _header(self, fh: BinaryIO) -> None:
        """The shape, dtype and order the header states, and where the values start; refuses what is not read."""
        head = fh.read(8)
        if head[:6] != NPY:
            what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
            raise ValueError(f"{self.name} is not a .npy file: it starts {head!r}{what}")
        version = (head[6], head[7])
        if version not in HEADERS:
            raise ValueError(f"{self.name}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, "
                             "2.0 and 3.0")
        # the header's length field (2 bytes in 1.0, 4 after) and its text, read here and parsed from memory
        field = fh.read(2 if version == (1, 0) else 4)
        length = int.from_bytes(field, "little")
        if length > MAX_HEADER:
            raise ValueError(f"{self.name}: its .npy header says it is {length} bytes long; one of a bool, integer "
                             f"or float array is a few hundred, and more than {MAX_HEADER} is not read")
        text = fh.read(length)
        self._offset = 8 + len(field) + length
        try:
            shape, fortran, stored = HEADERS[version](BytesIO(field + text))
        except Exception as e:          # a damaged header, a dtype description numpy does not take
            raise ValueError(f"{self.name}: its .npy header does not parse: {type(e).__name__}: {e}") from None
        self.shape = tuple(int(n) for n in shape)
        self.stored, self.fortran = np.dtype(stored), bool(fortran)
        self.holds = f"{self.stored} {self.shape}"
        if self.stored.hasobject:
            raise ValueError(f"{self.name}: an object array ({self.holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self.stored.fields is not None or self.stored.kind not in "biuf":
            raise ValueError(f"{self.name}: dtype {self.holds}; this snippet reads bool, integer and float arrays")
        if len(self.shape) != 3 or 0 in self.shape:
            other = (": a 2-D file is one plane and has no channel to choose, npy-planes-zip-glob-krokicki-179 "
                     "stacks those" if len(self.shape) == 2 else "")
            raise ValueError(f"{self.name}: shape {self.shape} ({self.stored}); this snippet reads 3-D files "
                             f"(channel, y, x), one channel of each file as a z plane{other}")
        if self._info.file_size < self._offset + int(np.prod(self.shape)) * self.stored.itemsize:
            raise ValueError(f"{self.name}: the file is {self._info.file_size} bytes, which ends before the "
                             f"{self.holds} its header promises is complete")

    def channel(self, c: int) -> np.ndarray:
        """Channel `c` as (y, x), as stored but in the native byte order."""
        channels, height, width = self.shape
        plane = height * width * self.stored.itemsize
        with self._zf.open(self._info) as fh:
            if self._info.compress_type == ZIP_STORED and not self.fortran:
                # a stored member's bytes are the file's: only this channel's are read (and no CRC, which is the
                # whole member's)
                fh.seek(self._offset + c * plane)
                data = fh.read(plane)
                values = np.frombuffer(data, self.stored).reshape(height, width) if len(data) == plane else None
            else:
                # a deflated member is one stream: inflated to its end, where zipfile checks its CRC. A
                # Fortran-ordered file spreads a channel over all of its bytes.
                data = fh.read()[self._offset:self._offset + channels * plane]
                values = (np.frombuffer(data, self.stored).reshape(self.shape, order="F" if self.fortran else "C")[c]
                          if len(data) == channels * plane else None)
        if values is None:
            raise ValueError(f"{self.name}: the file ends before the {self.holds} its header promises is complete")
        return values.astype(self.stored.newbyteorder("="), copy=False)


def _whole_numbers(values: np.ndarray, dtype: np.dtype, name: str, channel: int, first: str) -> np.ndarray:
    """`values` as `dtype`, every value unchanged; raises on a value the dtype cannot hold."""
    if values.dtype == dtype:
        return values
    where = f"{name}: channel {channel} ({values.dtype})"
    if values.dtype.kind == "f":
        finite = np.isfinite(values)
        if not finite.all():
            raise ValueError(f"{where} holds {values[~finite].flat[0]} ({int((~finite).sum())} values that are not "
                             f"finite); the array is of whole numbers ({dtype}), so the plane is not read")
        part = values != np.trunc(values)
        if part.any():
            raise ValueError(f"{where} holds {values[part].flat[0]!r} ({int(part.sum())} values that are not whole "
                             f"numbers); the array is of whole numbers ({dtype}) and no value is rounded, so the "
                             "plane is not read. Such a file holds measurements, not ids")
    if not np.can_cast(values.dtype, dtype, "safe"):
        lo, hi = values.min().item(), values.max().item()       # Python numbers: compared exactly with the limits
        low, high = (0, 1) if dtype == np.bool_ else (int(np.iinfo(dtype).min), int(np.iinfo(dtype).max))
        if lo < low or hi > high:
            raise ValueError(f"{where} holds values from {lo} to {hi}, which {dtype} ({low} to {high}) cannot "
                             f"hold. The array's dtype is params.dtype, or without it the first file's ({first}; "
                             f"{FLOAT_DEFAULT} when that is float): set params.dtype to one of {', '.join(DTYPES)}")
    return values.astype(dtype)


class _Planes:
    """One channel of one `.npy` file per z plane. The last plane read is kept, so the patches of one plane read
    its file once."""
    axes = "zyx"
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration
    # One file is one z plane. A deflated member is inflated whole whatever the region, and a plane is brought
    # to the array's dtype whole, so that whether it reads does not depend on the box asked for.
    access = "plane"

    def __init__(self, files: list[tuple[ZipFile, str, str]], channel: object, dtype: str | None):
        self._files = files                             # (open zip, its url, member name), one per z plane
        first = _File(*files[0])
        self._first, self._shape = first, first.shape
        n = first.shape[0]
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < n:
            raise ValueError(f"params.channel {'is needed' if channel is None else f'is {channel!r} and'} must be one "
                             f"of {', '.join(str(i) for i in range(n))}: the first file {first.name} holds "
                             f"{first.holds}, {n} channel{'s' if n > 1 else ''} along its first axis, each a "
                             f"{first.shape[1]}x{first.shape[2]} (y, x) plane. An array is one channel of every "
                             "file; bind one array per channel")
        self._channel = channel
        native = first.stored.newbyteorder("=")
        self.dtype = np.dtype(dtype if dtype is not None else FLOAT_DEFAULT if native.kind == "f" else native)
        self.shape = (len(files), *first.shape[1:])
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._files))[z])[y, x])     # IndexError out of range, like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: the channel of file k, in the array's dtype. The file's header is checked against the first."""
        if self._last is None or self._last[0] != k:
            f = self._first if k == 0 else _File(*self._files[k])
            if f.shape != self._shape:
                raise ValueError(f"{f.name} holds {f.holds}, but the first file {self._first.name} holds "
                                 f"{self._first.holds}; the files of one array must have one shape (their dtypes "
                                 "may differ), so choose the files of each shape with a narrower params.glob")
            values = _whole_numbers(f.channel(self._channel), self.dtype, f.name, self._channel, self._first.holds)
            self._last = (k, values)
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip file ({e}); a url names the zip that holds the .npy files") from None


def open_array(src: Source, io: IO) -> Array:
    glob, dtype = src.params.get("glob"), src.params.get("dtype")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'masks/*.npy', got {glob!r}")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {', '.join(DTYPES)}, got {dtype!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    for url in src.urls:
        at = url.find("::", max(url.find("/", url.find("://") + 3), 0))
        if at >= 0:
            raise ValueError(f"{url}: a url names the zip itself and params.glob the files inside it, so write "
                             f"urls: [{url[:at]}] and glob: {url[at + 2:]!r}. The zip is then one download for "
                             "`harness fetch`, where a member url is one download per file")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    files: list[tuple[ZipFile, str, str]] = []
    for url in src.urls:
        zf = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is needed: the member name pattern of the .npy files, one per z plane, "
                             f"such as 'masks/*.npy'. {url} holds: {_folders(zf.namelist())}")
        names = sorted(n for n in zf.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip holds: "
                             f"{_folders(zf.namelist())}")
        files += [(zf, url, n) for n in names]
    return _Planes(files, src.params.get("channel"), dtype)
