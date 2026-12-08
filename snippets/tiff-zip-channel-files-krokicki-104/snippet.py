"""Single-page grey TIFF files, one file per plane and channel, as one array: zip members chosen by glob (or
plain urls), placed on a z axis and a c axis by what a regular expression reads from each file's name.

A time-lapse exported as `img_t=7_ch=3.tif` is one image per frame and channel. Read as a stack in name order it
is 76 planes with the channels interleaved and t=10 before t=2; read one channel at a time it is four arrays with
nothing saying they are one image. Here `key` names the part of the file name that is the plane (`(?P<z>...)`)
and the part that is the channel (`(?P<c>...)`), and the array is `zcyx`: the planes and the channels each in
the order of their keys, digits compared as numbers. Every plane must have a file of every channel. A key with
`z` alone gives `zyx` (the label files of the same frames), and `pair_urls` checks that the planes of a label
and of its raw carry the same keys in the same order.

`open_array` expands the urls and reads the first file's TIFF header; `read` fetches and decodes the files of
the planes and channels it is asked for and checks each against the first (one page, grey, height, width,
dtype).
"""
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                   # names, keys or folders quoted in an error
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a key is searched in: a zip member's name, folders included, or a plain file's whole url."""
    return _split(url)[1] or url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (t=2 before t=10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/") and not _sidecar(n):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder!r} ({n} files)" for folder, n in sorted(count.items(), key=lambda kv: _natural(kv[0]))]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _named(urls: list[str]) -> str:
    """What the chosen files are called, for an error: their names without folders, each run of digits written
    N, with how many files have that form and one of them."""
    forms: dict[str, list[str]] = {}
    for u in urls:
        forms.setdefault(re.sub(r"\d+", "N", _name(u).rsplit("/", 1)[-1]), []).append(_name(u))
    shown = [f"{form!r} ({len(v)} files, e.g. {min(v, key=_natural)!r})"
             for form, v in sorted(forms.items(), key=lambda kv: -len(kv[1]))]
    return "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more forms" if len(shown) > SHOWN else "")


def _expand(urls: list[str], io: IO, param: str) -> list[str]:
    """The files the urls stand for (`io.expand`), once each, without the macOS sidecars a glob also matches. A
    zip glob that matches nothing says what the zip holds."""
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{param} must be a list of urls (<zip url>::<member or glob>, or plain file urls), got "
                         f"{urls!r}")
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob or container.endswith("/"):
                raise
            raise ValueError(f"{param}: {e}; the zip has {_folders(io.list(container))}") from e
        kept = [u for u in found if not (glob and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"{param}: {url} matches only macOS sidecar files (__MACOSX/, ._name), which are not "
                             f"images; the zip has {_folders(io.list(container))}")
        out.update(dict.fromkeys(kept))
    return list(out)


def _expression(params: dict, param: str, urls: list[str]) -> re.Pattern:
    """The regular expression of that param, compiled and checked: it has a group named z or c."""
    value = params.get(param)
    how = ("a regular expression (Python re) searched in each file's name, with the group (?P<z>...) around the "
           "part that names the plane and, where a plane has one file per channel, (?P<c>...) around the part that "
           r"names the channel, e.g. img_t=(?P<z>\d+)_ch=(?P<c>\d+)\.tif$")
    offer = f"The {len(urls)} files the urls name are called (digits written N): {_named(urls)}"
    if value is None:
        raise ValueError(f"params.{param} is not set. It is {how}. {offer}")
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{param} must be {how}; got {value!r}. {offer}")
    try:
        expression = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{param} {value!r} is not a regular expression: {e}. It is {how}") from None
    if not {"z", "c"} & set(expression.groupindex):
        raise ValueError(f"params.{param} {value!r} has no group named z or c. It is {how}. {offer}")
    return expression


def _grid(urls: list[str], key: re.Pattern, param: str) -> dict[str, dict[str, str]]:
    """{plane key: {channel key: url}} of the files, as `key` reads their names. A group the expression does not
    have gives the key ''. A file without a key, and two files of one plane and channel, raise."""
    grid: dict[str, dict[str, str]] = {}
    for url in urls:
        m = key.search(_name(url))
        z, c = ((m.groupdict().get(g) or "") if g in key.groupindex else "" for g in "zc") if m else (None, None)
        if m is None or any(g in key.groupindex and not k for g, k in (("z", z), ("c", c))):
            raise ValueError(f"params.{param} {key.pattern!r} reads no key from {_name(url)!r}, which the urls name. "
                             "Narrow the urls' glob to the files of this array, or widen the expression. The "
                             f"{len(urls)} files the urls name are called (digits written N): {_named(urls)}")
        other = grid.setdefault(z, {}).setdefault(c, url)
        if other != url:
            where = " and ".join(f"{n} {k!r}" for n, k in (("plane", z), ("channel", c)) if k)
            raise ValueError(f"params.{param} {key.pattern!r} reads {where} from both {_name(other)!r} and "
                             f"{_name(url)!r}; a plane and channel is one file. Narrow the urls' glob to one "
                             "folder, or write an expression that tells the two apart")
    return grid


def _channels(grid: dict[str, dict[str, str]], wanted: list | None, has_c: bool) -> list[str]:
    """The channel keys of the c axis, in order: the ones params.channels names, or all the files have. Every
    plane must have a file of each."""
    found: dict[str, list[str]] = {}
    for z in sorted(grid, key=_natural):
        for c in grid[z]:
            found.setdefault(c, []).append(z)
    offer = "the files have the channels " + ", ".join(
        f"{c!r} ({len(found[c])} of {len(grid)} planes)" for c in sorted(found, key=_natural))
    if wanted is None:
        chosen = sorted(found, key=_natural)
    else:
        if not has_c:
            raise ValueError("params.channels is set, but params.key has no (?P<c>...) group, so the files have no "
                             "channel keys to choose from; leave channels out")
        if not (isinstance(wanted, list) and wanted and all(isinstance(c, (str, int)) and not isinstance(c, bool)
                                                            for c in wanted)):
            raise ValueError("params.channels must be a list of channel keys as the file names write them, e.g. "
                             f"['1', '3'], got {wanted!r}; {offer}")
        chosen = [str(c) for c in wanted]
        missing = [c for c in chosen if c not in found]
        if missing or len(set(chosen)) != len(chosen):
            raise ValueError(f"params.channels {wanted!r}: " + (f"no file has the channel key {_some(missing)}"
                                                                if missing else "a channel is named twice")
                             + f"; {offer} (a key is the text params.key's c group matches)")
    for c in chosen:
        if len(found[c]) != len(grid):
            lacking = [z for z in sorted(grid, key=_natural) if c not in grid[z]]
            raise ValueError(f"channel {c!r} has no file for {len(lacking)} of the {len(grid)} planes: "
                             f"{_some(lacking)}; {offer}. An array has every channel on every plane: name the "
                             "complete channels in params.channels, or narrow the urls to the complete planes")
    return chosen


def _page(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, np.dtype]:
    """The one grey page of a single-image TIFF and the dtype of its samples (native byte order); anything else
    raises, saying what the file holds."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads one image per file (a file of "
                         "several pages is a stack or a multi-channel image by itself)")
    page = tif.pages[0]
    if page.dtype is None or page.axes != "YX":
        raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype} "
                         "(samples per pixel, e.g. RGB, or an unknown sample format); this snippet reads grey "
                         "pages, one channel per file")
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF: its stored values are indices into a colour "
                         "table, which this snippet does not read")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if dtype.kind not in "uif":
        raise ValueError(f"{where}: samples of dtype {dtype} are not read by this snippet (integers and floats are)")
    return page, dtype


def _rows_at(page: tifffile.TiffPage) -> int | None:
    """The file offset of row 0 of a page whose rows lie in the file as they are, one after another: uncompressed
    whole-byte samples, no predictor, strips in order with no gap. None for any other page."""
    if not page.is_final or page.dtype is None:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != page.shape[0] * page.shape[1] * page.dtype.itemsize:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size an ImageJ TIFF states (its unit, and pixels per unit in X/YResolution); None when the file
    does not say. A plain TIFF's resolution tags are a print resolution, and are not read."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    out, tags = {}, tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * NM[meta["unit"]]
    return out or None


class _Files:
    """The chosen files as one array, `urls[z][c]` being the file of plane z and channel c. Files decoded whole
    are kept while the reads stay on one z plane, so its channels and the crops of it cost one decode each."""
    access = "plane"            # a file is one plane of one channel; see the README for what a read fetches

    def __init__(self, io: IO, urls: list[list[str]], has_z: bool, has_c: bool, dtype: np.dtype | None):
        self._io, self._urls, self._cast = io, urls, dtype is not None
        self._kept: tuple[int, dict[int, np.ndarray]] = (-1, {})
        self._first = urls[0][0]
        fh, _ = self._open(self._first)
        try:
            with self._tiff(fh, self._first) as tif:
                page, stored = _page(tif, self._first)
                self._plane_shape = (int(page.shape[0]), int(page.shape[1]))
                self.voxel_size_nm = _voxel_size(tif)
        finally:
            fh.close()
        self.dtype = stored if dtype is None else dtype
        self.axes = ("z" if has_z else "") + ("c" if has_c else "") + "yx"
        self.shape = ((len(urls),) if has_z else ()) + ((len(urls[0]),) if has_c else ()) + self._plane_shape

    def _open(self, url: str) -> tuple[BinaryIO, bool]:
        """(the file, whether it is read by range): by range where it can be read so (a stored zip member, a
        plain url), else staged whole (a deflated member, which cannot be read in part, or a server without
        Range)."""
        try:
            return self._io.open(url), True
        except NeedsFetch:
            return open(self._io.fetch(url), "rb"), False

    @staticmethod
    def _tiff(fh: BinaryIO, url: str) -> tifffile.TiffFile:
        try:
            return tifffile.TiffFile(fh, name=_name(url).rsplit("/", 1)[-1])
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); narrow the urls' glob to the images") from None

    def _present(self, a: np.ndarray, stored: np.dtype, url: str) -> np.ndarray:
        """Decoded samples in the array's dtype. With params.dtype a file of another dtype is converted, and a
        value the dtype cannot hold exactly raises; without it every file has the first file's dtype."""
        if stored == self.dtype:
            return np.asarray(a, self.dtype)
        if not self._cast:
            raise ValueError(f"{url} stores {stored}, but the array is {self.dtype}, as its first file "
                             f"{self._first} stores; the files of one array have one dtype. params.dtype presents "
                             "files of differing dtypes as one (e.g. 'uint16' for ids saved as float32), checking "
                             "that every value read is kept exactly")
        with np.errstate(invalid="ignore", over="ignore"):
            out = a.astype(self.dtype)
            same = (out.astype(stored) == a) & ((out < 0) == (a < 0))   # the sign: 255 as int8 is -1 and comes back
        if not same.all():
            at = tuple(int(v[0]) for v in np.nonzero(~same))
            raise ValueError(f"{url} stores {stored} and holds {a[at].item()!r} (at row, column {at} of the part read; "
                             f"{int((~same).sum())} such values), which params.dtype {self.dtype.name!r} cannot hold "
                             f"exactly; leave dtype out to read the values as stored, or name a dtype that holds "
                             "them")
        return out

    def _file(self, z: int, c: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """[ys, xs] of the file of plane z and channel c, checked against the first file."""
        if self._kept[0] == z and c in self._kept[1]:
            return self._kept[1][c][ys, xs]
        url = self._urls[z][c]
        fh, ranged = self._open(url)
        try:
            with self._tiff(fh, url) as tif:
                page, stored = _page(tif, url)
                if tuple(page.shape) != self._plane_shape:
                    raise ValueError(f"{url} is {page.shape[0]}x{page.shape[1]} (height x width), but the planes "
                                     f"of the array are {self._plane_shape[0]}x{self._plane_shape[1]}, the size of "
                                     f"its first file {self._first}; an array has one shape. Narrow the urls to "
                                     "the files of one size")
                at = _rows_at(page) if ranged else None
                if at is not None:      # only the rows asked for are fetched
                    height, width = self._plane_shape
                    rows = np.arange(height)[ys]
                    if rows.size == 0:
                        return np.empty((0, width), self.dtype)[:, xs]
                    lo, hi = int(rows.min()), int(rows.max())
                    in_file = stored.newbyteorder(tif.byteorder)
                    fh.seek(at + lo * width * in_file.itemsize)
                    data = fh.read((hi - lo + 1) * width * in_file.itemsize)
                    if len(data) != (hi - lo + 1) * width * in_file.itemsize:
                        raise OSError(f"{url}: rows {lo}..{hi} read back as {len(data)} bytes")
                    block = np.frombuffer(data, in_file).reshape(hi - lo + 1, width).astype(stored, copy=False)
                    return self._present(block[rows - lo][..., xs], stored, url)
                a = self._present(np.asarray(page.asarray()), stored, url)
        finally:
            fh.close()
        if a.shape != self._plane_shape:
            raise ValueError(f"{url} decodes to shape {a.shape}, not the {self._plane_shape} of its header")
        if self._kept[0] != z:
            self._kept = (z, {})
        self._kept[1][c] = a
        return a[ys, xs]

    def read(self, region: Region) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        # the file indices asked for, as numpy selects them: an index out of range is an IndexError
        zi = np.arange(len(self._urls))[region.get("z", slice(None)) if "z" in self.axes else 0]
        ci = np.arange(len(self._urls[0]))[region.get("c", slice(None)) if "c" in self.axes else 0]
        yx = np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[ys, xs].shape
        out = np.empty((zi.size, ci.size) + yx, self.dtype)
        for i, z in enumerate(zi.ravel()):
            for j, c in enumerate(ci.ravel()):
                out[i, j] = self._file(int(z), int(c), ys, xs)
        return out.reshape(zi.shape + ci.shape + yx)


def _dtype(value: object) -> np.dtype | None:
    if value is None:
        return None
    try:
        dtype = np.dtype(value) if isinstance(value, str) else None
    except TypeError:
        dtype = None
    if dtype is None or dtype.kind not in "uif" or not dtype.isnative:
        raise ValueError("params.dtype must name an integer or float dtype the array presents, e.g. 'uint16' or "
                         f"'float32', got {value!r}")
    return dtype


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    dtype = _dtype(params.get("dtype"))
    urls = _expand(list(src.urls), io, "the binding's urls")
    key = _expression(params, "key", urls)
    has_z, has_c = "z" in key.groupindex, "c" in key.groupindex
    grid = _grid(urls, key, "key")
    channels = _channels(grid, params.get("channels"), has_c)
    planes = sorted(grid, key=_natural)

    pair_urls = params.get("pair_urls")
    if pair_urls is None and params.get("pair_key") is not None:
        raise ValueError("params.pair_key reads the plane keys of the files of params.pair_urls, which is not set")
    if pair_urls is not None:
        # the plane keys of the array this one is bound to pair with, read from its file names as it reads them
        if not has_z:
            raise ValueError("params.pair_urls compares plane keys, but params.key has no (?P<z>...) group: this "
                             "array has one plane; leave pair_urls out")
        theirs = _expand(pair_urls, io, "params.pair_urls")
        pair_key = _expression(params, "pair_key", theirs)
        if "z" not in pair_key.groupindex:
            raise ValueError(f"params.pair_key {pair_key.pattern!r} has no (?P<z>...) group: the planes of the "
                             "paired array are compared by it")
        other = sorted(_grid(theirs, pair_key, "pair_key"), key=_natural)
        if planes != other:
            here = [k for k in planes if k not in set(other)]
            there = [k for k in other if k not in set(planes)]
            raise ValueError(f"the {len(planes)} plane keys of this array and the {len(other)} of params.pair_urls "
                             f"do not pair plane for plane: {len(here)} only here ({_some(here)}), {len(there)} "
                             f"only there ({_some(there)}). A key is the text the z group matches, so '07' and '7' "
                             "differ: capture the number without its leading zeros")
    return _Files(io, [[grid[z][c] for c in channels] for z in planes], has_z, has_c, dtype)
