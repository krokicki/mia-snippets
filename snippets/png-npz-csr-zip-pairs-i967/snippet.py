"""PNG patches and the label maps kept for them as sparse matrices in NumPy `.npz` files, paired by file name.

A dataset of image patches keeps each patch as `<stem>.png` and its labels as `<stem>.npz`, in two zips (or two
folders). An `.npz` holds no image: it holds, for each label map, the four arrays of a SciPy CSR sparse matrix
under the map's name, `<matrix>_data`, `<matrix>_indices`, `<matrix>_indptr` and `<matrix>_shape` (STHELAR:
`inst_map` and `type_map`). Row r of the matrix holds the values `data[indptr[r]:indptr[r + 1]]` at the columns
`indices[indptr[r]:indptr[r + 1]]`; every other pixel is 0.

The urls name the files, as members, member globs or plain urls: those ending `.png` are the patches, those
ending `.npz` their label files. Without `params.matrix` the array is the patches; with it, that matrix of the
label files, rebuilt as a dense plane. When the urls name both kinds, the array holds only the stems that both
have, so a raw and its label that are given the same urls hold the same patches in the same order. One patch is
one z plane.

`open_array` expands the urls (a zip's directory each) and reads the first file's header; `read` fetches the
files of the planes it is asked for.
"""
import re
import struct
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PARTS = ("data", "indices", "indptr", "shape")      # the arrays of one CSR matrix, each `<matrix>_<part>.npy`
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGBA"}
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0}


def _stem(url: str) -> str:
    """The file's name without folders and extension: what pairs a patch with its label file."""
    return url.rpartition("::")[2].rpartition("/")[2].rpartition(".")[0]


def _natural(stem: str) -> list[int | str]:
    """Sort key that counts digit runs as numbers: `breast_s0_73` comes before `breast_s0_325`."""
    return [int(t) if i % 2 else t for i, t in enumerate(re.split(r"(\d+)", stem))]


def _by_stem(urls: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for url in urls:
        stem = _stem(url)
        if stem in out:
            raise ValueError(f"two files have the name {stem!r}: {out[stem]} and {url}; files pair by name, so "
                             "the urls of one array must not name it twice")
        out[stem] = url
    return out


def _some(urls: list[str]) -> str:
    """The first names of a list of files, for an error."""
    return ", ".join(repr(_stem(u)) for u in urls[:3]) + (", ..." if len(urls) > 3 else "")


# -- .npz label files


def _npy_header(fp: BinaryIO) -> tuple[tuple[int, ...], np.dtype]:
    version = np.lib.format.read_magic(fp)
    if version not in HEADERS:
        raise ValueError(f".npy version {version[0]}.{version[1]}; this snippet reads 1.0 and 2.0")
    shape, _, dtype = HEADERS[version](fp)
    return tuple(int(n) for n in shape), np.dtype(dtype)


def _open_npz(io: IO, url: str) -> ZipFile:
    path = io.fetch(url)                # a deflated member cannot be read by range, and the file is small
    try:
        return ZipFile(path)
    except BadZipFile:
        with open(path, "rb") as fp:
            start = fp.read(8)
        raise ValueError(f"{url} is not an .npz file (a zip of .npy arrays); it starts {start!r}") from None


def _offers(npz: ZipFile) -> str:
    """What an .npz holds, for an error: its CSR matrices by name, and its other arrays."""
    arrays: dict[str, str] = {}         # key -> "dtype [shape]"
    for member in npz.namelist():
        try:
            with npz.open(member) as fp:
                shape, dtype = _npy_header(fp)
            arrays[member.removesuffix(".npy")] = f"{dtype} {list(shape)}"
        except Exception:               # not an .npy member, or an .npy this snippet does not read
            arrays[member] = "not a readable .npy array"
    matrices = [k.removesuffix("_data") for k in arrays
                if k.endswith("_data") and all(f"{k.removesuffix('data')}{p}" in arrays for p in PARTS)]
    used = {f"{m}_{p}" for m in matrices for p in PARTS}
    shown = [f"{m!r} (values {arrays[m + '_data']}, shape array {arrays[m + '_shape']})" for m in matrices]
    rest = [f"{k} ({v})" for k, v in arrays.items() if k not in used]
    return (f"matrices (params.matrix): {', '.join(shown) or 'none'}"
            + (f"; other arrays: {', '.join(rest[:20])}" + (", ..." if len(rest) > 20 else "") if rest else ""))


def _part(npz: ZipFile, url: str, matrix: str, part: str) -> np.ndarray:
    try:
        with npz.open(f"{matrix}_{part}.npy") as fp:
            return np.lib.format.read_array(fp, allow_pickle=False)
    except KeyError:
        raise ValueError(f"{url}: no matrix {matrix!r} (an array {matrix}_{part} is missing); the file offers "
                         f"{_offers(npz)}") from None
    except ValueError as e:             # an object array (pickled), a damaged header
        raise ValueError(f"{url}: array {matrix}_{part}: {e}") from None


def _matrix_header(io: IO, url: str, matrix: str) -> tuple[tuple[int, int], np.dtype]:
    """((rows, columns), dtype) of one file's matrix, from its shape array and the header of its values."""
    with _open_npz(io, url) as npz:
        names = set(npz.namelist())
        if any(f"{matrix}_{p}.npy" not in names for p in PARTS):
            raise ValueError(f"{url}: params.matrix {matrix!r} is not a matrix of the file, which needs the "
                             f"arrays {', '.join(f'{matrix}_{p}' for p in PARTS)}; the file offers {_offers(npz)}")
        shape = _part(npz, url, matrix, "shape")
        with npz.open(f"{matrix}_data.npy") as fp:
            _, dtype = _npy_header(fp)
    if shape.shape != (2,) or shape.dtype.kind not in "iu" or min(shape.tolist()) < 1:
        raise ValueError(f"{url}: {matrix}_shape is {shape.dtype} {shape.tolist()}, not the (rows, columns) of a "
                         "matrix")
    if dtype.kind not in "biu":
        raise ValueError(f"{url}: the values of matrix {matrix!r} are {dtype}; this snippet reads label maps, "
                         "matrices of integers or booleans")
    return (int(shape[0]), int(shape[1])), dtype


def _dense(io: IO, url: str, matrix: str, shape: tuple[int, int], dtype: np.dtype) -> np.ndarray:
    """The matrix of one file as a dense (rows, columns) plane, checked to be the CSR matrix its arrays state."""
    with _open_npz(io, url) as npz:
        data, indices, indptr, stated = (_part(npz, url, matrix, p) for p in PARTS)
    if tuple(stated.tolist()) != shape or data.dtype != dtype:
        raise ValueError(f"{url}: matrix {matrix!r} is {data.dtype} {stated.tolist()}, the array's first file "
                         f"has {dtype} {list(shape)}; all files of one array must agree")
    rows, cols = shape
    if indptr.ndim != 1 or indptr.dtype.kind not in "iu" or indptr.size != rows + 1:
        raise ValueError(f"{url}: {matrix}_indptr has shape {list(indptr.shape)}, a CSR matrix of {rows} rows "
                         f"has {rows + 1} row pointers (a CSC matrix would have columns + 1 = {cols + 1}); this "
                         "snippet reads CSR")
    counts = np.diff(indptr.astype(np.int64))
    if (indptr[0] != 0 or (counts < 0).any() or data.ndim != 1 or indices.shape != data.shape
            or indices.dtype.kind not in "iu" or int(indptr[-1]) != data.size):
        raise ValueError(f"{url}: matrix {matrix!r} is not a CSR matrix: {data.size} values, "
                         f"{list(indices.shape)} column indices, row pointers from {int(indptr[0])} to "
                         f"{int(indptr[-1])}")
    out = np.zeros(shape, dtype)
    if not data.size:
        return out
    if int(indices.min()) < 0 or int(indices.max()) >= cols:
        raise ValueError(f"{url}: matrix {matrix!r} has column indices {int(indices.min())}..{int(indices.max())} "
                         f"outside its {cols} columns")
    if dtype.kind == "i" and int(data.min()) < 0:
        raise ValueError(f"{url}: matrix {matrix!r} stores the negative value {int(data.min())}; a label id is "
                         "not negative")
    flat = np.repeat(np.arange(rows, dtype=np.int64), counts) * cols + indices
    if np.unique(flat).size != flat.size:   # SciPy would add such entries up; ids are not added
        raise ValueError(f"{url}: matrix {matrix!r} stores some pixel twice")
    out.reshape(-1)[flat] = data
    return out


# -- .png patches


def _png_header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((samples,) height, width) and dtype from a PNG's IHDR chunk, its first 33 bytes."""
    try:
        with io.open(url) as fp:        # a plain url or a stored member: one small range read
            head = fp.read(33)
    except NeedsFetch:                  # a deflated member comes whole
        with open(io.fetch(url), "rb") as fp:
            head = fp.read(33)
    if len(head) < 33 or head[:8] != PNG_MAGIC or head[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG file; it starts {head[:8]!r}")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour not in (0, 2) or depth not in (8, 16):
        raise ValueError(f"{url} is a PNG of kind {PNG_KINDS.get(colour, f'colour type {colour}')} with "
                         f"{depth} bits a sample; this snippet reads grey and RGB patches of 8 or 16 bits")
    plane = (height, width) if colour == 0 else (3, height, width)
    return plane, np.dtype(np.uint8 if depth == 8 else np.uint16)


def _picture(io: IO, url: str, shape: tuple[int, ...], dtype: np.dtype) -> np.ndarray:
    """One patch decoded: (height, width) for a grey file, (3, height, width) for an RGB one."""
    a = imagecodecs.png_decode(io.fetch(url).read_bytes())
    if a.ndim == 3 and a.shape[2] == 3:
        a = np.moveaxis(a, 2, 0)
    if a.shape != shape or a.dtype != dtype:
        raise ValueError(f"{url} decodes to {a.dtype} {list(a.shape)}, the array's first file has {dtype} "
                         f"{list(shape)}; all files of one array must agree")
    return np.ascontiguousarray(a)


class _Planes:
    """The files of one array, one per z plane; a plane is decoded when it is first asked for."""

    def __init__(self, io: IO, urls: list[str], matrix: str | None):
        self._io, self._urls, self._matrix = io, urls, matrix
        if matrix is None:
            self._plane_shape, self.dtype = _png_header(io, urls[0])
        else:
            self._plane_shape, self.dtype = _matrix_header(io, urls[0], matrix)
        self._plane_axes = "cyx" if len(self._plane_shape) == 3 else "yx"
        self.axes = ("z" if len(urls) > 1 else "") + self._plane_axes
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.voxel_size_nm = None       # neither file states a pixel size
        self.access = "plane"           # one deflated file per plane: any region costs the whole file
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: boxes of one plane follow

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            a = (_picture(self._io, self._urls[k], self._plane_shape, self.dtype) if self._matrix is None
                 else _dense(self._io, self._urls[k], self._matrix, self._plane_shape, self.dtype))
            self._last = (k, a)
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(axis, slice(None)) for axis in self._plane_axes)
        if "z" not in self.axes:
            return self._plane(0)[idx].copy()
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    matrix = src.params.get("matrix")
    if matrix is not None and (not isinstance(matrix, str) or not matrix):
        raise ValueError(f"params.matrix must be the name of a matrix of the .npz files, such as 'inst_map' for "
                         f"the arrays inst_map_data, inst_map_indices, inst_map_indptr and inst_map_shape; got "
                         f"{matrix!r}")
    if not src.urls:
        raise ValueError("the binding names no url")
    pictures: list[str] = []
    tables: list[str] = []
    for url in src.urls:
        for u in io.expand(url):        # a `<zip>::<glob>` or `<dir>/::<glob>` url as its files
            kind = u.rpartition("::")[2].rpartition("/")[2].rpartition(".")[2].lower()
            if kind not in ("png", "npz"):
                raise ValueError(f"{url} names {u}, which is neither a .png patch nor an .npz label file; end "
                                 "each url (or its glob) in .png or .npz")
            (pictures if kind == "png" else tables).append(u)
    by_stem = {"png": _by_stem(pictures), "npz": _by_stem(tables)}
    if matrix is None and not pictures:
        with _open_npz(io, min(tables, key=lambda u: _natural(_stem(u)))) as npz:
            offers = _offers(npz)
        raise ValueError("the urls name .npz label files and no .png patch: params.matrix is required to read "
                         f"them, the name of the matrix to rebuild. The first file offers {offers}")
    if matrix is not None and not tables:
        raise ValueError(f"params.matrix {matrix!r} is read from .npz label files, and the urls name none "
                         f"(only .png patches: {_some(pictures)}); add the url of the label files")
    stems = set(by_stem["png"]) & set(by_stem["npz"]) if pictures and tables else set(by_stem["png" if matrix is None
                                                                                              else "npz"])
    if not stems:
        raise ValueError(f"no .png patch has the name of an .npz label file: the patches are {_some(pictures)} "
                         f"({len(pictures)}) and the label files {_some(tables)} ({len(tables)}); files pair by "
                         "name without folders and extension")
    chosen = by_stem["png" if matrix is None else "npz"]
    return _Planes(io, [chosen[s] for s in sorted(stems, key=_natural)], matrix)
