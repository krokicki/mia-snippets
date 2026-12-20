"""2-D NumPy `.npy` id masks of differing height and width, chosen by glob from the members of a zip (or from an
HTTP directory, or listed one by one), one file per z plane in sorted name order, as one `zyx` array of whole
numbers. For label masks saved one `.npy` per image beside pictures of many sizes, often as float64.

A file is what `np.save` writes: a short text header (shape, dtype, C or Fortran order) and then the values,
uncompressed. The header is parsed with `numpy.lib.format` and the values are taken from the file's bytes;
nothing is unpickled, and an object array is refused.

The array has one integer dtype (`params.dtype`, int32 without it) and every file is brought to it without
changing a value: a float file must hold whole numbers, and every value must fit the dtype. A file that cannot
be brought over raises when it is read, naming the file and the value.

An array has one shape and the files may have several, and a file's height and width are in its header only.
The binding says how the array gets its one shape, with exactly one of:

- `params.size` [height, width]: every file of the array is that size, each plane exactly its file. Open reads
  no file. `read` checks each file it reads and raises on another size, stating it; such a file is named in
  `params.skip` and bound in an array of its own.
- `params.measure: true`: open reads the header of every file and takes the one size they share; where they
  differ it raises with every size, its number of files and their names.
- `params.canvas` [height, width]: every file, unchanged in the centre of a plane of that size with 0 around it.
  Open reads no file; a file larger than the canvas raises at read.

`read` takes the files of the planes it is asked for, each whole (a file is one plane).
"""
from collections import Counter
from io import BytesIO
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
DTYPES = ("int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64")     # what params.dtype takes
DEFAULT = "int32"           # the array's dtype without params.dtype, whatever the files store
LISTED = 12                 # sizes, or file names of one size, an error lists
CHOICES = ("size", "measure", "canvas")

Size = tuple[int, int]      # (height, width)


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


class _Header:
    """What the header of one `.npy` file states: its (height, width), its dtype and order, where its values
    start. Raises on a file this snippet does not read, saying what the file holds."""

    def __init__(self, fh: BinaryIO, url: str):
        head = fh.read(8)
        if head[:6] != NPY:
            what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
            raise ValueError(f"{url} is not a .npy file: it starts {head!r}{what}; the urls must stand for .npy "
                             "files only, so end the glob in '.npy'")
        version = (head[6], head[7])
        if version not in HEADERS:
            raise ValueError(f"{url}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, 2.0 "
                             "and 3.0")
        # the header's length field (2 bytes in 1.0, 4 after) and its text, read here and parsed from memory
        field = fh.read(2 if version == (1, 0) else 4)
        length = int.from_bytes(field, "little")
        if length > MAX_HEADER:
            raise ValueError(f"{url}: its .npy header says it is {length} bytes long; one of a bool, integer or "
                             f"float array is a few hundred, and more than {MAX_HEADER} is not read")
        text = fh.read(length)
        self.offset = 8 + len(field) + length
        try:
            shape, fortran, stored = HEADERS[version](BytesIO(field + text))
        except Exception as e:          # a damaged header, a dtype description numpy does not take
            raise ValueError(f"{url}: its .npy header does not parse: {type(e).__name__}: {e}") from None
        shape = tuple(int(n) for n in shape)
        self.stored, self.fortran = np.dtype(stored), bool(fortran)
        self.holds = f"{self.stored} {shape}"
        if self.stored.hasobject:
            raise ValueError(f"{url}: an object array ({self.holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self.stored.fields is not None or self.stored.kind not in "biuf":
            raise ValueError(f"{url}: dtype {self.holds}; this snippet reads bool, integer and float arrays")
        if len(shape) != 2 or 0 in shape:
            raise ValueError(f"{url}: shape {shape} ({self.stored}); this snippet reads 2-D (y, x) masks, one "
                             "file per z plane. A file with a channel or class axis is not split into planes here")
        self.size: Size = (shape[0], shape[1])
        self.bytes = shape[0] * shape[1] * self.stored.itemsize


def _whole_numbers(values: np.ndarray, dtype: np.dtype, url: str) -> np.ndarray:
    """`values` as `dtype`, every value unchanged; raises on a value the dtype cannot hold."""
    if values.dtype == dtype:
        return values
    where = f"{url} ({values.dtype})"
    if values.dtype.kind == "f":
        finite = np.isfinite(values)
        if not finite.all():
            raise ValueError(f"{where} holds {values[~finite].flat[0]} ({int((~finite).sum())} values that are not "
                             f"finite); the array is of whole numbers ({dtype}), so the file is not read")
        part = values != np.trunc(values)
        if part.any():
            raise ValueError(f"{where} holds {values[part].flat[0]!r} ({int(part.sum())} values that are not whole "
                             f"numbers); the array is of whole numbers ({dtype}) and no value is rounded, so the "
                             "file is not read. Such a file holds measurements, not ids")
    if not np.can_cast(values.dtype, dtype, "safe"):
        lo, hi = values.min().item(), values.max().item()       # Python numbers: compared exactly with the limits
        low, high = int(np.iinfo(dtype).min), int(np.iinfo(dtype).max)
        if lo < low or hi > high:
            raise ValueError(f"{where} holds values from {lo} to {hi}, which {dtype} ({low} to {high}) cannot "
                             f"hold. The array's dtype is params.dtype ({DEFAULT} without it): set params.dtype to "
                             f"one of {', '.join(DTYPES)}")
    return values.astype(dtype)


def _npy(io: IO, url: str, dtype: np.dtype | None) -> tuple[Size, np.ndarray | None]:
    """(height, width) of the `.npy` file at `url` from its header and, with `dtype`, its values as (y, x) in
    that dtype.

    A file that can be read by range gives its header for the block that holds it; a deflated zip member (or a
    server without Range) is staged whole, which is also what its values cost."""

    def read(fh: BinaryIO) -> tuple[Size, np.ndarray | None]:
        h = _Header(fh, url)
        if dtype is None:
            return h.size, None
        data = fh.read(h.bytes)
        if len(data) != h.bytes:
            raise ValueError(f"{url}: the file ends before the {h.holds} its header promises is complete")
        values = np.frombuffer(data, h.stored).reshape(h.size, order="F" if h.fortran else "C")
        # the native byte order first (a big-endian file is byte-swapped, its values unchanged)
        return h.size, np.ascontiguousarray(_whole_numbers(values.astype(h.stored.newbyteorder("="), copy=False),
                                                           dtype, url))

    try:
        with io.open(url) as fh:
            return read(fh)
    except NeedsFetch:
        with io.fetch(url).open("rb") as fh:
            return read(fh)


class _Masks:
    axes = "zyx"
    access = "plane"            # one file per z plane: a file is read and brought to the dtype whole
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration

    def __init__(self, io: IO, urls: list[str], plane: Size, how: str, dtype: np.dtype):
        self._io, self._urls, self._plane_size, self._how = io, urls, plane, how   # how: one of CHOICES
        self.shape = (len(urls), *plane)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: the patches of a plane share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")       # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._urls))[z])[idx])    # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_size, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X): file k itself, or with a canvas file k in the centre of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        (h, w), plane = _npy(self._io, url, self.dtype)
        H, W = self._plane_size
        if self._how == "canvas":
            if h > H or w > W:
                raise ValueError(f"{url}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                                 "nothing is cropped, so give a canvas that holds the largest file of the array")
            y, x = (H - h) // 2, (W - w) // 2
            mask, plane = plane, np.zeros(self._plane_size, self.dtype)
            plane[y:y + h, x:x + w] = mask
        elif (h, w) != (H, W):
            stated = f"params.size {H}x{W}" if self._how == "size" else f"the {H}x{W} open measured"
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), not {stated}. An array holds files of "
                             f"one size: name this file in params.skip ({_name(url)!r}) and bind it in an array of "
                             f"its own (its url, size [{h}, {w}]), which adds nothing to a mask; or give every "
                             "plane a params.canvas, which puts 0 around the smaller files")
        self._last = (k, plane)
        return plane


def _files(urls: tuple[str, ...], io: IO, skip: list[str]) -> list[str]:
    """The array's files in plane order: each url expanded (a glob's files sorted by name) in binding order, minus
    the files `skip` names."""
    if not urls:
        raise ValueError("the binding gives no url")
    files = [u for url in urls for u in io.expand(url)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    for s in skip:
        hits = sum(_name(u) == s for u in files)
        if hits != 1:
            what = ("is the name of several files of this array; bind one folder per array, so that a name is "
                    "one file") if hits else (f"is not the name (the part after the last /) of any of the "
                                              f"{len(files)} files of this array, e.g. {_name(files[0])!r}")
            raise ValueError(f"params.skip {s!r} {what}")
    kept = [u for u in files if _name(u) not in skip]
    if not kept:
        raise ValueError("params.skip leaves the array no file")
    return kept


def _offered(urls: list[str], sizes: list[Size]) -> str:
    """What measured files offer `size`, `skip` and `canvas`: each size with its number of files and their names,
    the most frequent first, and the canvas that holds them all with the share of it that would be fill."""
    count = Counter(sizes)
    names: dict[Size, list[str]] = {}
    for u, s in zip(urls, sizes):
        names.setdefault(s, []).append(_name(u))
    order = sorted(count, key=lambda s: (-count[s], s))

    def line(s: Size) -> str:
        shown = ", ".join(names[s][:LISTED]) + (f", and {count[s] - LISTED} more" if count[s] > LISTED else "")
        return f"[{s[0]}, {s[1]}] has {count[s]} ({shown})"

    listed = "; ".join(line(s) for s in order[:LISTED])
    if len(order) > LISTED:
        listed += f"; and {len(order) - LISTED} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(urls)} files have {len(order)} different sizes [height, width]: {listed}. The canvas that "
            f"holds them all is [{H}, {W}], of which {fill:.0%} would be fill")


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, canvas, measure, skip = p.get("size"), p.get("canvas"), p.get("measure", False), p.get("skip")
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if not isinstance(measure, bool):
        raise ValueError(f"params.measure must be true or false, got {measure!r}")
    if skip is not None and not (isinstance(skip, list) and all(isinstance(s, str) and s for s in skip)
                                 and len(set(skip)) == len(skip)):
        raise ValueError(f"params.skip must be a list of different file names, got {skip!r}")
    if p.get("dtype", DEFAULT) not in DTYPES:
        raise ValueError(f"params.dtype must be one of {', '.join(DTYPES)}, got {p.get('dtype')!r}")
    dtype = np.dtype(p.get("dtype", DEFAULT))
    files = _files(src.urls, io, skip or [])
    chosen = [key for key, given in zip(CHOICES, (size is not None, measure, canvas is not None)) if given]
    if len(chosen) != 1:
        got = f"params.{' and params.'.join(chosen)} are given together" if chosen else "none is given"
        raise ValueError(f"an array has one shape, and the binding says how with exactly one of params.size, "
                         f"params.measure and params.canvas; {got}. The urls stand for {len(files)} files (the first "
                         f"is {_name(files[0])}) whose heights and widths are in their .npy headers. measure: true "
                         "has open read every header and state the sizes found, which costs each file whole where "
                         "it is a deflated zip member (a mask of few ids deflates to a small part of its size). "
                         "size [height, width] says every file is that size (open reads none, read checks each); "
                         "canvas [height, width] puts every file in the centre of a plane of that size with 0 "
                         "around it")
    if size is not None:
        return _Masks(io, files, (size[0], size[1]), "size", dtype)
    if canvas is not None:
        return _Masks(io, files, (canvas[0], canvas[1]), "canvas", dtype)
    sizes = [_npy(io, u, None)[0] for u in files]
    if len(set(sizes)) != 1:
        raise ValueError(f"the files differ in size and an array has one shape: {_offered(files, sizes)}. Give "
                         "params.size the size of most files, name the files of every other size in params.skip "
                         "and bind those in arrays of their own, which adds nothing to a mask; or give that "
                         "canvas as params.canvas, which puts 0 around every smaller file")
    return _Masks(io, files, sizes[0], "measure", dtype)
