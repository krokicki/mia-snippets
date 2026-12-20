"""A time series as ONE array with a t axis, from the two layouts a record of time points is usually stored in:

- a TIFF per time point: the members of a zip a glob names (`<zip url>::TP_*.tif`), or plain urls. Each file is
  one frame, a single grey page (-> tyx) or a stack of grey pages (-> tzyx). The frames are ordered by the one
  number in which the names differ (TP_00002 before TP_00010, whatever the text order), never by name;
- an HDF5 dataset with a time axis: one url and `key`, e.g. stored [137, 1, 121, 392, 592] -> tczyx.

Opening reads no pixels and never every file: the zip's directory, and the start of the FIRST frame file for the
page shape, the dtype and the number of pages a file holds (its tifffile or ImageJ description). A deflated zip
member is inflated from the zip only as far as that first IFD. `read` takes one frame (`t` is an index) and
opens that frame's file alone. See README.md.
"""
import json
import re
import struct
import zlib
from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import h5py
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-frames-hdf5-time-axis-i1254"
CANONICAL = "tczyx"                                 # the order an HDF5 dataset's axes are presented in
DEFAULT_AXES = {3: "tyx", 4: "tzyx", 5: "tczyx"}    # HDF5 storage order by rank, unless params.axes says otherwise
HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
HDF5_NAMES = (".h5", ".hdf5", ".hdf", ".he5")
TIFF_NAMES = (".tif", ".tiff")
HEAD = 1 << 18                  # inflated bytes of a deflated member read at open: its header and first IFD
HELD = 2                        # frame files kept open
DESCRIBED = 12                  # members of an HDF5 group opened for an error (dtype and stored shape)
NAMED = 40                      # names in an error before it is cut
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


def _split(url: str) -> tuple[str, str | None]:
    container, sep, member = url.partition("::")
    return container, (member if sep else None)


def _frame_index(region: dict[str, int | slice], axes: str, frames: int) -> int:
    """The one frame a region names. `t` is an index (SPEC §2); it may be left out of a series of one frame."""
    unknown = sorted(set(region) - set(axes))
    if unknown:
        raise KeyError(f"region names {unknown}, and the array's axes are {axes!r}")
    t = region.get("t", 0 if frames == 1 else None)
    if isinstance(t, (bool, slice)) or not isinstance(t, (int, np.integer)):
        raise ValueError(f"a region names one frame: t takes an index 0..{frames - 1}, got {t!r}")
    return range(frames)[int(t)]        # IndexError when out of range, like numpy


# ---------------------------------------------------------------------------------------------- TIFF frame files

def _cut(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (f", ... ({len(names)} in all)" if len(names) > NAMED else "")


def _ordered(urls: list[str]) -> tuple[list[str], list[int]]:
    """The frame files in the order they were taken, and their numbers: sorted by the one number in which their
    urls differ (`TP_00007.tif` is 7). Files whose names differ in anything else, or whose numbers leave gaps
    of different lengths, do not say their order, and the series is not presented."""
    if len(urls) == 1:
        return list(urls), [0]
    parts = [re.split(r"(\d+)", url) for url in urls]
    names = [(_split(url)[1] or url) for url in urls]
    if any(part[0::2] != parts[0][0::2] for part in parts):
        raise ValueError(f"{NAME} orders its frame files by the one number in which their names differ, and these "
                         f"{len(urls)} differ in more than numbers: {_cut(names)}. Name the files of ONE series "
                         "(a narrower glob); each other series is its own array")
    varying = [i for i in range(1, len(parts[0]), 2) if len({int(part[i]) for part in parts}) > 1]
    if len(varying) != 1:
        raise ValueError(f"{NAME} orders its frame files by the one number in which their names differ, and these "
                         f"{len(urls)} differ in {len(varying)} numbers: {_cut(names)}. With two numbers (a "
                         "position and a time point, say) name the files of ONE series with a narrower glob; "
                         "names that differ only in leading zeros name no order")
    numbers = [int(part[varying[0]]) for part in parts]
    order = sorted(range(len(urls)), key=numbers.__getitem__)
    numbers = [numbers[i] for i in order]
    steps = {b - a for a, b in zip(numbers, numbers[1:])}
    if 0 in steps:
        raise ValueError(f"two frame files have the same number: {_cut(names)}")
    if len(steps) > 1:
        step = min(steps)
        missing = sorted(set(range(numbers[0], numbers[-1], step)) - set(numbers))
        raise ValueError(f"the frame numbers run {numbers[0]}..{numbers[-1]} in steps of {step}, and {len(missing)} "
                         f"of them have no file: {_cut([str(n) for n in missing])}. Frame i would not be time point "
                         "i of the series (or of an array paired with it), so the series is not presented; name "
                         "a run of files without gaps")
    return [urls[i] for i in order], numbers


def _head(io: IO, url: str) -> tuple[BinaryIO | None, bool]:
    """The start of a frame file, without its pixels where the container allows, and whether a read of the file
    has to take it whole. A plain url or a stored member is a range file. A deflated member is inflated from the
    zip, read by range, only as far as HEAD bytes; None where that cannot be done (the file is then fetched)."""
    try:
        return io.open(url), False
    except NeedsFetch:
        zip_url, member = _split(url)
        if member is None:
            return None, True
        try:
            with ZipFile(io.open(zip_url)) as z, z.open(member) as inflated:
                return BytesIO(inflated.read(HEAD)), True
        except (NeedsFetch, BadZipFile, NotImplementedError, KeyError, OSError, zlib.error):
            return None, True


def _first_page(tif: tifffile.TiffFile) -> dict:
    """What the first IFD says, as plain data: page shape, dtype, tifffile's axes, the description, ImageJ's
    metadata where the file is ImageJ's, and the resolution tags."""
    page = tif.pages[0]
    return {"shape": tuple(int(n) for n in page.shape), "axes": page.axes, "description": page.description or "",
            "dtype": None if page.dtype is None else np.dtype(page.dtype).newbyteorder("="),
            "imagej": (tif.imagej_metadata or {}) if page.is_imagej else None,
            "resolution": {tag: page.tags[tag].value for tag in ("YResolution", "XResolution") if tag in page.tags}}


def _check_page(page: dict, url: str) -> None:
    if page["dtype"] is None or len(page["shape"]) != 2:
        raise ValueError(f"{url}: its pages are {page['dtype']} {list(page['shape'])} (tifffile axes "
                         f"{page['axes']!r}); {NAME} reads grey pages [y, x], not colour or sample planes")


def _declared_pages(page: dict, name: str) -> int | None:
    """How many pages the file holds, by its first page's description: tifffile's `{"shape": [49, 931, 1406]}`
    or ImageJ's `images=49`. None when the description does not say (the pages are then counted)."""
    text, imagej = page["description"], page["imagej"]
    shape = None
    if imagej is not None:
        if int(imagej.get("channels", 1)) > 1 or int(imagej.get("frames", 1)) > 1:
            raise ValueError(f"{name} is an ImageJ hyperstack ({text.strip()!r}): a frame file of {NAME} is a "
                             "single page or one stack of pages, not channels and frames of its own")
        return int(imagej.get("images", 1))
    try:
        shape = json.loads(text)["shape"]
    except (ValueError, TypeError, KeyError):
        found = re.match(r"shape=\(([\d,\s]+)\)", text)
        if found:
            shape = [int(n) for n in found.group(1).split(",") if n.strip()]
    if not isinstance(shape, list) or not all(isinstance(n, int) and n > 0 for n in shape):
        return None
    if tuple(shape[-2:]) != page["shape"] or len(shape) > 3:
        raise ValueError(f"{name}: its description says the file is shaped {shape} and its pages are "
                         f"{list(page['shape'])}: a frame file of {NAME} is a single grey page [y, x] or one stack "
                         "of grey pages [n, y, x]")
    return int(shape[0]) if len(shape) == 3 else 1


def _voxel_size(page: dict, axes: str) -> dict[str, float] | None:
    """From ImageJ's unit with X/YResolution and spacing; None when the file does not say. A bare resolution
    without a unit (tifffile writes 1/1) or in dots per inch is not a voxel size."""
    imagej = page["imagej"]
    if imagej is None or imagej.get("unit") not in NM:
        return None
    scale, out = NM[imagej["unit"]], {}
    for axis, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = page["resolution"].get(tag, (0, 0))
        if num and den:
            out[axis] = den / num * scale
    if "z" in axes and imagej.get("spacing"):
        out["z"] = float(imagej["spacing"]) * scale
    return out or None


class _TiffFrames:
    """Frame files as one array: t, then the pages of a file where it has several, then y and x."""

    def __init__(self, io: IO, urls: list[str], numbers: list[int], page_axis: str) -> None:
        self._io, self._urls, self.numbers, self._page_axis = io, urls, numbers, page_axis
        self._open: OrderedDict[int, tifffile.TiffFile] = OrderedDict()
        self._pages: int | None = None
        head, whole = _head(io, urls[0])
        page, pages = None, None
        if head is not None:
            try:
                with tifffile.TiffFile(head) as tif:
                    page = _first_page(tif)
            except (tifffile.TiffFileError, struct.error, ValueError, IndexError, OSError, TypeError, AttributeError,
                    KeyError):
                page = None             # the first IFD is not in the head of the file: the file is opened whole
        if page is not None:
            _check_page(page, urls[0])
            pages = _declared_pages(page, self._name(0))
        if pages is None:               # no head, or a description that does not count the pages: they are counted
            tif = self._file(0, first=True)
            page, pages = _first_page(tif), len(tif.pages)
            _check_page(page, urls[0])
        self._page_shape, self.dtype, self._pages = page["shape"], page["dtype"], pages
        self.voxel_size_nm = _voxel_size(page, page_axis)
        stack = self._pages > 1
        self.axes: str = "t" + (page_axis if stack else "") + "yx"
        self.shape: tuple[int, ...] = (len(urls),) + ((self._pages,) if stack else ()) + self._page_shape
        if self.voxel_size_nm is not None:
            self.voxel_size_nm = {a: v for a, v in self.voxel_size_nm.items() if a in self.axes} or None
        # a frame file taken whole costs every plane of its time point; one read by range costs the page
        self.access: str = "frame" if whole and stack else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the files' handles go with the array
        for tif in getattr(self, "_open", {}).values():
            try:
                tif.close()
            except Exception:
                pass

    def _name(self, t: int) -> str:
        zip_url, member = _split(self._urls[t])
        return f"frame {t} ({member or zip_url})"

    def _file(self, t: int, first: bool = False) -> tifffile.TiffFile:
        """Frame t's file, opened: by range where the container allows, else fetched whole. A fetched file is
        checked against the first frame's pages here; one read by range when its pages are read."""
        if t in self._open:
            self._open.move_to_end(t)
            return self._open[t]
        url = self._urls[t]
        try:
            try:
                tif, local = tifffile.TiffFile(self._io.open(url)), False
            except NeedsFetch:      # a deflated member, or a server without Range
                path: Path = self._io.fetch(url)
                tif, local = tifffile.TiffFile(path), True
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self._name(t)} is not a TIFF that tifffile can open: {e}") from e
        if local and not first and len(tif.pages) != self._pages:
            count = len(tif.pages)
            tif.close()
            raise ValueError(f"{self._name(t)} holds {count} pages and the first frame {self._pages}: the files "
                             "are not frames of one series")
        self._open[t] = tif
        while len(self._open) > HELD:
            self._open.popitem(last=False)[1].close()
        return tif

    def _page(self, tif: tifffile.TiffFile, t: int, k: int) -> np.ndarray:
        try:
            page = tif.pages[k]
        except IndexError:
            raise ValueError(f"{self._name(t)} has no page {k}, and the first frame holds {self._pages}: the "
                             "files are not frames of one series") from None
        got = (tuple(page.shape), None if page.dtype is None else np.dtype(page.dtype).newbyteorder("="))
        if got != (self._page_shape, self.dtype):
            raise ValueError(f"{self._name(t)}: page {k} is {got[1]} {list(got[0])} and the first frame's pages "
                             f"are {self.dtype} {list(self._page_shape)}: the files are not frames of one series")
        return page.asarray().astype(self.dtype, copy=False)    # a big-endian file's values in native order

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t = _frame_index(region, self.axes, self.shape[0])
        tif = self._file(t)
        rows, cols = region.get("y", slice(None)), region.get("x", slice(None))
        if self._pages == 1:
            return np.ascontiguousarray(self._page(tif, t, 0)[rows, cols])
        planes = region.get(self._page_axis, slice(None))
        if not isinstance(planes, slice):
            return np.ascontiguousarray(self._page(tif, t, range(self._pages)[planes])[rows, cols])
        out = [self._page(tif, t, k)[rows, cols] for k in range(self._pages)[planes]]
        return np.stack(out) if out else np.zeros((0, *self._page_shape), self.dtype)[:, rows, cols]


def _open_tiffs(io: IO, urls: list[str], params: dict) -> Array:
    for name in ("key", "axes"):
        if params.get(name) is not None:
            raise ValueError(f"params.{name} is for an HDF5 dataset, and the urls name {len(urls)} TIFF frame "
                             f"file{'s' if len(urls) != 1 else ''} ({_cut([_split(u)[1] or u for u in urls[:3]])}"
                             f"{', ...' if len(urls) > 3 else ''}); leave it out (the pages of a frame file are "
                             "named with params.page_axis, 'z' or 'c')")
    page_axis = params.get("page_axis", "z")
    if page_axis not in ("z", "c"):
        raise ValueError(f"params.page_axis {page_axis!r}: it takes 'z' (the pages of a frame file are the planes "
                         "of a volume, the default) or 'c' (they are its channels)")
    ordered, numbers = _ordered(urls)
    return _TiffFrames(io, ordered, numbers, page_axis)


# -------------------------------------------------------------------------------------------------- HDF5 dataset

def _selection(sel: int | slice, n: int) -> tuple[int | slice, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    the rows it reads come out in the opposite order to the one asked for."""
    if not isinstance(sel, slice):
        return range(n)[sel], False     # IndexError when out of range, like numpy
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


class _Hdf5Series:
    """An HDF5 dataset with a time axis, presented in tczyx order."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, stored: str, whole_file: bool) -> None:
        self._f, self._ds, self._stored = f, ds, stored
        sizes = dict(zip(stored, (int(n) for n in ds.shape)))
        self.axes: str = "".join(a for a in CANONICAL if a in stored)
        self.shape: tuple[int, ...] = tuple(sizes[a] for a in self.axes)
        self.dtype: np.dtype = np.dtype(ds.dtype).newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = _hdf5_voxel_size(ds, stored)
        # a chunk that spans a whole time point (one chunk per frame, as HyLFM's ls_reg): any box costs its frame,
        # so the frame is decoded once and held, and the next box in it costs nothing
        self._by_frame = ds.chunks is not None and all(
            int(c) == int(n) for a, c, n in zip(stored, ds.chunks, ds.shape) if a != "t")
        self._held: tuple[int, np.ndarray] | None = None
        if whole_file:
            self.access: str = "file"
        elif self._by_frame:
            self.access = "frame" if len(self.axes) > 3 else "plane"
        else:
            self.access = "chunk"

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def _read(self, t: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region of frame t, read as a hyperslab (only the chunks under it), in the presented order."""
        index: list[int | slice] = []
        kept: list[str] = []            # the axes the block keeps, in storage order
        undo: list[slice] = []          # per kept axis: reverse what was read forwards
        for a, n in zip(self._stored, self._ds.shape):
            if a == "t":
                index.append(t)
                continue
            sel, backwards = _selection(region.get(a, slice(None)), int(n))
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])
        return block[tuple(undo)].transpose([kept.index(a) for a in CANONICAL if a in kept])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t = _frame_index(region, self.axes, self.shape[0])
        if not self._by_frame:
            return np.array(self._read(t, region), dtype=self.dtype, order="C")
        if self._held is None or self._held[0] != t:
            self._held = None           # let go of the last frame before the next one is decoded
            self._held = (t, self._read(t, {}))
        box = self._held[1][tuple(region.get(a, slice(None)) for a in self.axes[1:])]
        return np.array(box, dtype=self.dtype, order="C")


def _what(node: h5py.Group | h5py.Dataset | None) -> str:
    if isinstance(node, h5py.Dataset):
        chunks = f", chunks {[int(n) for n in node.chunks]}" if node.chunks else ""
        return f"{node.dtype} {[int(n) for n in node.shape]}{chunks}"
    return "a group" if isinstance(node, h5py.Group) else "not a dataset or a group"


def _offers(group: h5py.Group, walked: str) -> str:
    """What a group holds, for an error: its members' names, and for the first DESCRIBED of them what each is.
    Nothing below the group is visited, so a file of many objects costs what this one group costs."""
    names = sorted(group.keys())
    where = f"group {walked!r}" if walked else "the file's root"
    if not names:
        return f"{where} holds nothing"
    rows = [f"{name} ({_what(group.get(name))})" for name in names[:DESCRIBED]] + names[DESCRIBED:NAMED]
    more = f", ... ({len(names)} in all)" if len(names) > NAMED else ""
    return f"{where} holds {len(names)} member{'s' if len(names) != 1 else ''}: {', '.join(rows)}{more}"


def _dataset(f: h5py.File, key: object) -> tuple[h5py.Dataset, str]:
    """The dataset at `key` and its path, reached one path component at a time. A key that is missing, names
    no member or ends at a group is refused with what the last group reached holds."""
    if not isinstance(key, str) or not key.strip("/"):
        raise ValueError(f"params.key is needed, the HDF5 path of the dataset to read (got {key!r}); {_offers(f, '')}"
                         ". A group's members are listed by naming the group as key")
    node: h5py.Group | h5py.Dataset = f
    walked = ""
    for part in [p for p in key.split("/") if p]:
        if not isinstance(node, h5py.Group):
            raise ValueError(f"params.key {key!r}: {walked!r} is a dataset ({_what(node)}), not a group; it is "
                             "the key to name")
        if part not in node:
            raise ValueError(f"params.key {key!r}: there is no member {part!r}; {_offers(node, walked)}")
        node = node.get(part)
        walked = f"{walked}/{part}".lstrip("/")
    if isinstance(node, h5py.Group):
        raise ValueError(f"params.key {key!r} is a group, not a dataset; {_offers(node, walked)}. Name one of its "
                         f"datasets, as {walked}/<member>")
    if not isinstance(node, h5py.Dataset) or node.dtype.kind not in "biuf":
        raise ValueError(f"params.key {key!r} is not an array of numbers ({_what(node)})")
    return node, walked


def _stored_axes(ds: h5py.Dataset, key: str, axes: object) -> str:
    """The axis letter of every stored dimension: letters of tczyx, with t, y and x among them."""
    shape = [int(n) for n in ds.shape]
    takes = (f"one letter per stored dimension, in storage order: different letters of {CANONICAL!r}, with t (the "
             "dimension that counts time points), y and x among them")
    if axes is None:
        axes = DEFAULT_AXES.get(ds.ndim)
        if axes is None:
            raise ValueError(f"dataset {key!r} is stored as {shape}, rank {ds.ndim}: without params.axes a dataset "
                             f"of rank 3, 4 or 5 is read, as {', '.join(DEFAULT_AXES.values())}. Another rank "
                             f"needs params.axes, {takes}; a dataset without a time axis is not for {NAME}")
    if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
            or not set(axes) <= set(CANONICAL) or not {"t", "y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit dataset {key!r}, stored as {shape}: it takes {takes}; "
                         f"{ds.ndim} letters here, e.g. {DEFAULT_AXES.get(ds.ndim, 'tzyx')!r}. A dataset without "
                         f"a time axis is not for {NAME}")
    return axes


def _hdf5_voxel_size(ds: h5py.Dataset, stored: str) -> dict[str, float] | None:
    """The voxel size in nm per spatial axis from `element_size_um` on the dataset (the ImageJ HDF5 / ilastik
    convention, micrometres, in storage order: one value per spatial dimension or one per stored dimension).
    None when there is none or it does not fit."""
    if "element_size_um" not in ds.attrs:
        return None
    spatial = [a for a in stored if a in "zyx"]
    try:
        vals = [float(v) for v in np.ravel(ds.attrs["element_size_um"])]
    except (TypeError, ValueError):
        return None
    if len(vals) == len(stored) and len(stored) != len(spatial):
        vals = [v for a, v in zip(stored, vals) if a in "zyx"]
    if len(vals) == len(spatial) and all(np.isfinite(v) and v > 0 for v in vals):
        return {a: v * 1e3 for a, v in zip(spatial, vals)}
    return None


def _open_hdf5(io: IO, url: str, params: dict) -> Array:
    if params.get("page_axis") is not None:
        raise ValueError(f"params.page_axis is for TIFF frame files, and {url} is an HDF5 file; leave it out (the "
                         "stored dimensions of a dataset are named with params.axes)")
    try:
        file: BinaryIO | Path = io.open(url)
        whole = False
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        file, whole = io.fetch(url), True
    try:
        f = h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e
    try:
        ds, key = _dataset(f, params.get("key"))
        return _Hdf5Series(f, ds, _stored_axes(ds, key, params.get("axes")), whole)
    except Exception:
        f.close()
        raise


def _is_hdf5(io: IO, url: str) -> bool:
    """Whether the one url is an HDF5 file: by its name, and for a name that does not say by its first bytes."""
    container, member = _split(url)
    name = (member if member is not None else container.split("?")[0]).lower()
    if name.endswith(TIFF_NAMES):
        return False
    if name.endswith(HDF5_NAMES):
        return True
    try:
        fh = io.open(url)
    except NeedsFetch:
        return False
    return fh.read(len(HDF5_MAGIC)) == HDF5_MAGIC


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"{NAME} needs urls: the TIFF frame files of one series (a zip member glob such as "
                         "'<zip url>::TP_*.tif', or the files' urls), or one HDF5 file with params.key")
    urls = [found for url in src.urls for found in io.expand(url)]
    if len(urls) == 1 and _is_hdf5(io, urls[0]):
        return _open_hdf5(io, urls[0], dict(src.params))
    return _open_tiffs(io, urls, dict(src.params))
