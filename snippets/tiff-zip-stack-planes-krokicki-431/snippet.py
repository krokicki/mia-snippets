"""Listed planes of one grey TIFF stack (zyx), cut along z, y or x, presented as a zyx stack of those planes.

The file is one multi-page TIFF, a zip member or a plain URL. `axis` names the stack axis the planes are cut
across and `positions` their 1-based numbers on it, in the order of the array's pages:

    axis z -> page k is file[positions[k] - 1, :, :]   (file rows y, columns x)
    axis y -> page k is file[:, positions[k] - 1, :]   (file planes z as rows, columns x)
    axis x -> page k is file[:, :, positions[k] - 1]   (file planes z as rows, file rows y as columns)

`flip` mirrors the pages for a label stack that was saved mirrored: 'y' reverses a page's rows, 'x' its columns,
'yx' both. Nothing is interpolated or filled in: every value returned is a value of the file. An uncompressed stack
is read by byte offset, one run of rows per file plane a read touches; a compressed one is decoded page by page.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-stack-planes-krokicki-431"
Z_LETTERS = "ZQI"       # tifffile's letters for a stack of grey pages: depth, unknown, sequence
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
PAGES = {"z": "rows = file y, columns = file x", "y": "rows = file z, columns = file x",
         "x": "rows = file z, columns = file y"}


class _Planes:
    axes = "zyx"

    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axis: object, positions: list[int] | None,
                 flip: str):
        self.tif, self.access, self._url = tif, access, url
        s = tif.series[0]
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        letters, size = "".join(s.axes[i] for i in keep), tuple(int(s.shape[i]) for i in keep)
        if len(letters) != 3 or letters[0] not in Z_LETTERS or letters[1:] != "YX" or s.keyframe.shape != size[1:]:
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} are not one stack of grey pages "
                             f"(zyx); {NAME} reads only such a stack")
        self._size = dict(zip("zyx", size))                 # the file's own grid
        offers = "; ".join(f"axis {a}: positions 1..{self._size[a]}, pages of "
                           f"{' x '.join(str(self._size[b]) for b in 'zyx' if b != a)} ({PAGES[a]})" for a in "zyx")
        offers = f"the file is zyx {list(size)} {s.dtype}, which offers {offers}"
        if axis not in ("z", "y", "x"):
            raise ValueError(f"{url}: params.axis must be 'z', 'y' or 'x', got {axis!r}; {offers}")
        n = self._size[axis]
        if not positions:
            raise ValueError(f"{url}: params.positions is missing: the 1-based numbers of the planes along "
                             f"{axis}, in page order; {offers}")
        outside = [p for p in positions if not 1 <= p <= n]
        if outside:
            raise ValueError(f"{url}: params.positions {outside} are outside the file's {n} planes along {axis} "
                             f"(1-based: 1..{n}); {offers}")
        self._order = axis + "".join(a for a in "zyx" if a != axis)   # the file axis behind the array's z, y, x
        self._index = np.asarray(positions, dtype=np.int64) - 1        # array z -> file index along `axis`
        self._flip = flip                                              # the page axes (array y, x) that are reversed
        self.shape = (len(positions),) + tuple(self._size[a] for a in self._order[1:])
        self.dtype = np.dtype(s.dtype)
        self._stored = self.dtype.newbyteorder(tif.byteorder)
        nbytes = size[1] * size[2] * self.dtype.itemsize
        # planes one after another, uncompressed (ImageJ's layout, also behind a single IFD): read by offset
        self._plane0: int | None = None if s.dataoffset is None else int(s.dataoffset)
        if self._plane0 is not None and self._plane0 + size[0] * nbytes > tif.filehandle.size:
            raise ValueError(f"{url}: {size[0]} planes of {nbytes} bytes from offset {self._plane0} end past the "
                             f"file's {tif.filehandle.size} bytes")
        if self._plane0 is None and s.is_truncated:
            raise ValueError(f"{url}: series 0 has one page for its {size[0]} planes and they are not stored one "
                             "after another uncompressed: the planes after the first cannot be found")
        self._page: tuple[int, np.ndarray] | None = None    # the last page decoded (compressed files only)
        file_nm = _voxel_size(tif)
        nm = {a: file_nm[f] for a, f in zip("zyx", self._order) if f in file_nm}
        self.voxel_size_nm: dict[str, float] | None = nm or None

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel: dict[str, int | np.ndarray] = {}
        for a, n in zip(self.axes, self.shape):
            s = region.get(a, slice(None))
            if isinstance(s, slice):
                sel[a] = np.arange(n)[s]
            elif not -n <= int(s) < n:
                raise IndexError(f"{a} {s} is out of range for {n}")
            else:
                sel[a] = int(s) % n
            if a in self._flip:
                sel[a] = n - 1 - sel[a]
        of_file = dict(zip(self._order, (self._index[sel["z"]], sel["y"], sel["x"])))
        block = self._block(*(np.atleast_1d(of_file[a]) for a in "zyx"))       # in the file's order
        out = block.transpose(["zyx".index(a) for a in self._order])           # in the array's order
        return out[tuple(slice(None) if np.ndim(sel[a]) else 0 for a in "zyx")].copy()   # an int drops its axis

    def _block(self, planes: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """file[planes][:, rows][:, :, cols]: of each file plane, only the rows from the first to the last asked
        for are read (of a single row, only the columns from the first to the last)."""
        out = np.empty((len(planes), len(rows), len(cols)), self.dtype)
        if out.size == 0:
            return out
        r0, r1 = int(rows.min()), int(rows.max()) + 1
        c0, c1 = (int(cols.min()), int(cols.max()) + 1) if r1 - r0 == 1 else (0, self._size["x"])
        pick = np.ix_(rows - r0, cols - c0)
        read: dict[int, np.ndarray] = {}                    # a plane listed twice is read once
        for i, k in enumerate(planes.tolist()):
            if k not in read:
                read[k] = self._rows(k, r0, r1, c0, c1)[pick]
            out[i] = read[k]
        return out

    def _rows(self, k: int, r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
        """Rows r0..r1-1 of file plane k from column c0 to c1-1 (all columns unless it is a single row)."""
        if self._plane0 is None:                            # compressed: the page is decoded whole
            if self._page is None or self._page[0] != k:
                self._page = (k, self.tif.asarray(key=k, series=0))
            return self._page[1][r0:r1, c0:c1]
        width, item = self._size["x"], self.dtype.itemsize
        start = self._plane0 + ((k * self._size["y"] + r0) * width + c0) * item
        count = ((r1 - r0 - 1) * width + c1 - c0) * item
        fh = self.tif.filehandle
        with fh.lock:
            fh.seek(start)
            data = fh.read(count)
        if len(data) != count:
            raise OSError(f"{self._url}: plane {k}: {len(data)} of {count} bytes read; the file ends early")
        return np.frombuffer(data, self._stored).astype(self.dtype, copy=False).reshape(r1 - r0, c1 - c0)


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float]:
    """The file's voxel size per axis of its own grid, from OME PhysicalSize* or ImageJ unit + X/YResolution +
    spacing; an axis the file does not state is left out."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out


def _positions(value: object) -> list[int] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(isinstance(p, bool) or not isinstance(p, int) for p in value):
        raise ValueError(f"params.positions must be a list of whole numbers (1-based plane numbers), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    axis, positions = src.params.get("axis"), _positions(src.params.get("positions"))
    flip = src.params.get("flip") or ""
    if flip not in ("", "y", "x", "yx"):
        raise ValueError(f"params.flip must be 'y' (the pages' rows reversed), 'x' (their columns reversed) or 'yx' "
                         f"(both), or left out for pages as the file has them; got {flip!r}")
    url = src.urls[0]
    if axis in ("y", "x"):      # such a plane crosses every page of the file: the file is staged whole
        tif, access = tifffile.TiffFile(io.fetch(url)), "file"
    else:
        try:
            tif, access = tifffile.TiffFile(io.open(url)), "plane"
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            tif, access = tifffile.TiffFile(io.fetch(url)), "file"
    return _Planes(tif, access, url, axis, positions, flip)
