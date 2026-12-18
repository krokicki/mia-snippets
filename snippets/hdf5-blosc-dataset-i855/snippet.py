"""One dataset of an HDF5 file at a plain URL whose chunks are compressed with the Blosc HDF5 filter (id 32001),
which the HDF5 library of the harness has no plugin for: the snippet takes each chunk's stored bytes from h5py
and decodes them itself.

Written for the DeepD3 files of Zenodo 7590773, saved by deepdish through PyTables (CARRAY nodes, Blosc at level
9 with its byte shuffle):

- `Segmentation_{U,V,W}.mask`: one dataset `mask`, uint8, stored as z, x, y (71 x 1444 x 366, chunks 1 x 358 x 366);
- `DeepD3_{Training,Validation}.d3set`: `data/stacks/x<n>` (uint16), `data/spines/x<n>` and `data/dendrites/x<n>`
  (uint8), stored as z, y, x, a chunk being part of one plane, and `meta`, a pandas table with a row per stack.

h5py opens such a file and states every shape; only reading through the library's filter pipeline fails ("can't
open directory .../lib/hdf5/plugin"). `read_direct_chunk` hands on a chunk as it is stored, and
`imagecodecs.blosc_decode` undoes Blosc, shuffle included (a Blosc chunk's own header states it). The other
filters a pipeline may state beside Blosc are undone in the pipeline's reverse order: HDF5's own shuffle, deflate
and the Fletcher32 checksum. A chunk the file never allocated is the dataset's fill value. A dataset without Blosc
(contiguous, or chunked with filters the library has) is read by h5py as it is.

The array is presented in czyx order whatever order the file stores (`axes`). The voxel size is taken from a
d3set's `meta` table (Resolution_XY and Resolution_Z, micrometres, of the row whose index is the n of x<n> and
whose Depth, Height and Width are the dataset's shape); no other file of the record states one.
"""
import itertools
import re
import zlib
from pathlib import Path
from typing import BinaryIO, Callable

import h5py
import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-blosc-dataset-i855"
CANONICAL = "czyx"                               # the order every array is presented in
DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # storage order by rank, unless params.axes says otherwise
UM_TO_NM = 1e3
LISTED = 150                                     # datasets named in an error (a training d3set holds 93 arrays)

BLOSC, DEFLATE, SHUFFLE, FLETCHER32 = 32001, 1, 2, 3
FILTER_NAMES = {BLOSC: "blosc", DEFLATE: "deflate", SHUFFLE: "shuffle", FLETCHER32: "fletcher32"}
STACK_KEY = re.compile(r"x(\d+)")                # a d3set stack's name: the n of x<n> is its row of `meta`


def _unblosc(data: bytes, values: tuple[int, ...]) -> bytes:
    return bytes(imagecodecs.blosc_decode(data))    # the chunk's header states compressor, shuffle and type size


def _inflate(data: bytes, values: tuple[int, ...]) -> bytes:
    return zlib.decompress(data)


def _unshuffle(data: bytes, values: tuple[int, ...]) -> bytes:
    """HDF5's shuffle filter undone: the first bytes of every element, then the second bytes, ...; bytes past the
    last whole element are stored as they are."""
    size = int(values[0]) if values else 1
    n = len(data) // size if size > 1 else 0
    if n == 0:
        return data
    whole = np.frombuffer(data, dtype=np.uint8, count=n * size).reshape(size, n)
    return whole.T.tobytes() + data[n * size:]


def _unchecksum(data: bytes, values: tuple[int, ...]) -> bytes:
    return data[:-4]                                # the Fletcher32 checksum follows the data; it is not verified


DECODERS: dict[int, Callable[[bytes, tuple[int, ...]], bytes]] = {
    BLOSC: _unblosc, DEFLATE: _inflate, SHUFFLE: _unshuffle, FLETCHER32: _unchecksum}


def _pipeline(ds: h5py.Dataset) -> list[tuple[int, tuple[int, ...]]]:
    """The dataset's filters in the order they were applied when written: (HDF5 filter id, its parameters)."""
    plist = ds.id.get_create_plist()
    out: list[tuple[int, tuple[int, ...]]] = []
    for i in range(plist.get_nfilters()):
        code, _flags, values, _name = plist.get_filter(i)
        out.append((int(code), tuple(int(v) for v in values)))
    return out


def _filters(pipeline: list[tuple[int, tuple[int, ...]]]) -> str:
    return ", ".join(f"{FILTER_NAMES.get(code, 'filter')} (id {code})" for code, _ in pipeline) or "none"


class _Dataset:
    def __init__(self, f: h5py.File, url: str, key: str | None, access: str, axes: str | None) -> None:
        self._f = f
        if key is None:
            key = _only(f)
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key {key!r} is not the HDF5 path of a dataset; {_offers(f)}")
        ds = f.get(key)
        if not isinstance(ds, h5py.Dataset):
            raise KeyError(f"no dataset {key!r} in the file; {_offers(f)}")
        if ds.dtype.kind not in "biuf":
            raise ValueError(f"dataset {key!r} is {ds.dtype} (references, text or a compound), not an array of "
                             f"numbers; {_offers(f)}")
        self._ds = ds
        self._key = key
        self._shape: tuple[int, ...] = tuple(int(n) for n in ds.shape)
        if axes is None:
            axes = DEFAULT_AXES.get(ds.ndim)
            if axes is None:
                raise ValueError(f"dataset {key!r} has rank {ds.ndim} {list(self._shape)}; set params.axes (one "
                                 "czyx letter per dimension in storage order, with a reason in the binding)")
        if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
                or not set(axes) <= set(CANONICAL) or not {"y", "x"} <= set(axes)):
            raise ValueError(f"params.axes {axes!r} does not fit dataset {key!r}, stored as {list(self._shape)}: it "
                             f"takes {ds.ndim} different letters of {CANONICAL!r}, y and x among them, one per "
                             "dimension in storage order")
        self._stored: str = axes
        self._chunks: tuple[int, ...] | None = tuple(int(c) for c in ds.chunks) if ds.chunks else None
        self._filters = _pipeline(ds)
        codes = [code for code, _ in self._filters]
        # Blosc in the pipeline: the snippet decodes the chunks. Without it the HDF5 library reads the dataset.
        self._direct: bool = self._chunks is not None and BLOSC in codes
        if self._direct and not set(codes) <= set(DECODERS):
            raise ValueError(f"dataset {key!r} of {url} is stored with the filters {_filters(self._filters)}: "
                             f"{NAME} undoes {_filters([(c, ()) for c in DECODERS])} and no other filter beside "
                             "Blosc")
        if not self._direct:
            missing = [(code, v) for code, v in self._filters if not h5py.h5z.filter_avail(code)]
            if missing:
                raise ValueError(f"dataset {key!r} of {url} is stored with the filters {_filters(self._filters)}, "
                                 f"of which the HDF5 library here has no {_filters(missing)}: {NAME} decodes the "
                                 "chunks itself only where Blosc (id 32001) is among them")
        self.axes: str = "".join(a for a in CANONICAL if a in axes)
        self.shape: tuple[int, ...] = tuple(self._shape[axes.index(a)] for a in self.axes)
        self._file_dtype: np.dtype = np.dtype(ds.dtype)
        self.dtype: np.dtype = self._file_dtype.newbyteorder("=")
        self.access: str = access if access == "file" else ("chunk" if self._chunks else "plane")
        self.voxel_size_nm: dict[str, float] | None = _d3set_voxel_size(f, key, dict(zip(axes, self._shape)))

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        runs: list[range] = []          # per stored dimension, the indexes asked for, ascending
        kept: list[str] = []            # the axes the block keeps, in storage order
        squeeze: list[int | slice] = []
        undo: list[slice] = []          # per kept axis: back into the order asked for
        for a, n in zip(self._stored, self._shape):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                r = range(n)[sel]
                kept.append(a)
                squeeze.append(slice(None))
                undo.append(slice(None, None, -1) if r.step < 0 else slice(None))
                runs.append(r[::-1] if r.step < 0 else r)
            else:
                i = range(n)[sel]       # IndexError when out of range, like numpy
                squeeze.append(0)
                runs.append(range(i, i + 1))
        if any(len(r) == 0 for r in runs):
            block = np.zeros([len(r) for r in runs], dtype=self.dtype)
        elif self._direct:
            block = self._chunked(runs)
        else:
            block = np.asarray(self._ds[tuple(slice(r[0], r[-1] + 1, r.step) for r in runs)]).astype(
                self.dtype, copy=False)
        block = block[tuple(squeeze)][tuple(undo)]
        return np.array(block.transpose([kept.index(a) for a in CANONICAL if a in kept]), order="C")

    def _chunked(self, runs: list[range]) -> np.ndarray:
        """The indexes `runs` (ascending, none empty) of the dataset, from the chunks that hold any of them: each
        such chunk is fetched and decoded once, and no other chunk is touched."""
        chunks = self._chunks
        assert chunks is not None
        out = np.empty([len(r) for r in runs], dtype=self.dtype)
        per_dim: list[list[tuple[int, slice, slice]]] = []     # (chunk number, where in out, where in the chunk)
        for r, c in zip(runs, chunks):
            parts: list[tuple[int, slice, slice]] = []
            for k in range(r[0] // c, r[-1] // c + 1):
                first = max(0, -((r.start - k * c) // r.step))             # first position at or past k * c
                stop = min(len(r), -((r.start - (k + 1) * c) // r.step))   # first position at or past (k + 1) * c
                if stop > first:
                    parts.append((k, slice(first, stop),
                                  slice(r[first] - k * c, r[stop - 1] - k * c + 1, r.step)))
            per_dim.append(parts)
        for combo in itertools.product(*per_dim):
            corner = tuple(k * c for (k, _, _), c in zip(combo, chunks))
            chunk = self._chunk(corner)
            out[tuple(o for _, o, _ in combo)] = chunk[tuple(i for _, _, i in combo)]
        return out

    def _chunk(self, corner: tuple[int, ...]) -> np.ndarray:
        """The chunk whose first element is at `corner`, decoded, in the chunk's full shape (HDF5 stores a chunk
        at the dataset's edge whole)."""
        chunks = self._chunks
        assert chunks is not None
        info = self._ds.id.get_chunk_info_by_coord(corner)
        if info.byte_offset is None:        # never written: the fill value
            return np.full(chunks, self._ds.fillvalue, dtype=self.dtype)
        mask, data = self._ds.id.read_direct_chunk(corner)
        try:
            for i in reversed(range(len(self._filters))):
                if not (mask >> i) & 1:     # a set bit: this filter was skipped when the chunk was written
                    code, values = self._filters[i]
                    data = DECODERS[code](data, values)
        except Exception as e:
            raise ValueError(f"dataset {self._key!r}: the chunk at {list(corner)} ({info.size} bytes at file offset "
                             f"{info.byte_offset}, filter mask {mask}) does not decode through "
                             f"{_filters(self._filters)}: {type(e).__name__}: {e}") from e
        want = int(np.prod(chunks)) * self._file_dtype.itemsize
        if len(data) != want:
            raise ValueError(f"dataset {self._key!r}: the chunk at {list(corner)} decodes to {len(data)} bytes, and "
                             f"a chunk of {list(chunks)} {self._file_dtype} is {want}")
        return np.frombuffer(data, dtype=self._file_dtype).reshape(chunks)


def _numeric(f: h5py.File) -> list[h5py.Dataset]:
    """The datasets a binding can name as `key`: every array of numbers in the file."""
    found: list[h5py.Dataset] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        if isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biuf" and obj.ndim >= 2:
            found.append(obj)

    f.visititems(visit)
    # x2 before x10: a d3set's stacks in the order of their numbers
    return sorted(found, key=lambda ds: [(not p.isdigit(), int(p) if p.isdigit() else p)
                                         for p in re.findall(r"\d+|\D+", ds.name)])


def _offers(f: h5py.File) -> str:
    """The datasets of `_numeric`, each with its dtype and stored shape, as an error names them."""
    rows = [f"{ds.name.lstrip('/')} ({ds.dtype} {list(ds.shape)})" for ds in _numeric(f)]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"datasets of two or more dimensions (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _only(f: h5py.File) -> str:
    """The key of the file's one array of numbers, for a binding that names none."""
    found = _numeric(f)
    if len(found) != 1:
        raise ValueError(f"params.key is needed, the HDF5 path of the dataset to read: the file holds "
                         f"{len(found)} arrays of numbers, and only a file with exactly one is read without it; "
                         f"{_offers(f)}")
    return found[0].name.lstrip("/")


def _d3set_voxel_size(f: h5py.File, key: str, sizes: dict[str, int]) -> dict[str, float] | None:
    """The voxel size in nm that a DeepD3 d3set states for the stack `key` names, else None.

    A d3set's `meta` is a pandas table (fixed format: `axis1` the index, `block<i>_items` the column names of
    block i and `block<i>_values` its rows) with one row per stack; the stack x<n> of data/stacks, data/spines and
    data/dendrites is the row with index n. Resolution_XY and Resolution_Z are micrometres per pixel and per
    plane (DeepD3's documentation; the file states no unit). The row is believed only when its Depth, Height and
    Width are the dataset's z, y and x sizes. Only blocks of numbers are read: the text columns are pickled."""
    name = key.rstrip("/").rsplit("/", 1)[-1]
    found = STACK_KEY.fullmatch(name)
    if found is None or not {"z", "y", "x"} <= set(sizes):
        return None
    try:
        meta = f.get("meta")
        if not isinstance(meta, h5py.Group) or "axis1" not in meta:
            return None
        index = np.ravel(meta["axis1"][()])
        if index.dtype.kind not in "iu":
            return None
        rows = np.flatnonzero(index == int(found.group(1)))
        if len(rows) != 1:
            return None
        row: dict[str, float] = {}
        for i in range(int(meta.attrs.get("nblocks", 0))):
            items, values = meta.get(f"block{i}_items"), meta.get(f"block{i}_values")
            if (not isinstance(items, h5py.Dataset) or not isinstance(values, h5py.Dataset)
                    or items.dtype.kind != "S" or values.dtype.kind not in "iuf" or values.ndim != 2
                    or values.shape != (len(index), items.shape[0])):
                continue
            for column, v in zip(items[()], values[int(rows[0])]):
                row[column.decode("utf-8", "replace")] = float(v)
    except (KeyError, ValueError, TypeError, OSError):
        return None
    if any(row.get(column) != sizes[a] for column, a in (("Depth", "z"), ("Height", "y"), ("Width", "x"))):
        return None
    xy, z = row.get("Resolution_XY"), row.get("Resolution_Z")
    if xy is None or z is None or not (np.isfinite(xy) and np.isfinite(z) and xy > 0 and z > 0):
        return None
    return {"z": z * UM_TO_NM, "y": xy * UM_TO_NM, "x": xy * UM_TO_NM}


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py. One it refuses (not HDF5, or cut short) is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one dataset of one HDF5 file, got {len(src.urls)} urls; each stack of a "
                         "d3set and each annotator's mask is an array of its own, bound with its own key")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # a server without Range, or a deflated zip member: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    return _Dataset(f, url, src.params.get("key"), access, src.params.get("axes"))
