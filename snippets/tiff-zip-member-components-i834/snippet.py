"""One TIFF stack (multi-page or single page) from a zip member (`<zip url>::<member>`) or a plain URL, read with
tifffile; optionally with a label volume's connected components as its instance ids (`components`).

Only the member is fetched: a stored member (or a plain file) is read by range, a deflated one is staged whole
with `io.fetch(<zip url>::<member>)`, which takes the member's own bytes out of the zip and nothing else of it.

`components: true` is for a label volume painted with a few values that are used again and again, so that objects
which touch differ (ids 1..4 over hundreds of nuclei): the array is then one instance id per connected component
of one stored nonzero value, found over the whole volume at the first read. Without it the values are returned as
stored, so the same snippet reads the raw stacks beside the labels.

The voxel size is what the file states: OME `PhysicalSize*`, or the calibration that ImageJ writes into the first
ImageDescription as `key=value` lines (`unit`, `spacing`) beside X/YResolution in pixels per that unit.
"""
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-components-i834"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "millimeter": 1e6}                      # ImageJ's escaped form
TIFF_ENDINGS = (".tif", ".tiff")
NAMES_MAX = 60           # member names one error lists


class _Stack:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, background: int | None,
                 components: bool):
        self.tif, self._url = tif, url
        self._lock = threading.Lock()                              # one seek and read of the file at a time
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{url}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])    # dims that index pages
        self._page = page
        planes = int(np.prod(self._outer))
        if s.is_truncated and planes > 1:
            raise ValueError(f"{url}: series 0 has one page for its {planes} planes (shape {tuple(s.shape)}, axes "
                             f"{s.axes!r}; an ImageJ stack over 4 GiB), which this snippet does not read")
        _upright(s.keyframe, url)
        stored = np.dtype(s.dtype)
        self._stored = stored
        self._ndim = len(s.shape)
        self._rows_first = _plain_rows(s.keyframe)                 # pages of this kind may be read by offset
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        shape = tuple(int(s.shape[i]) for i in self._keep)
        offers = f"{url} has tifffile axes {s.axes!r} {tuple(s.shape)}, {stored.name}"
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offers}, which do not map to czyx; set params.axes, one letter of czyx per "
                                 f"axis longer than 1 (and y, x): {len(shape)} letters for {shape}")
        elif not isinstance(axes, str) or len(axes) != len(shape):
            raise ValueError(f"params.axes {axes!r} does not have one letter for each of the {len(shape)} axes "
                             f"{shape}: {offers}")
        self.axes, self.shape = axes, shape     # check_array (run by the harness) checks the letters
        if background is not None:
            if isinstance(background, bool) or not isinstance(background, int):
                raise ValueError(f"params.background must be an integer id, got {background!r}")
            if stored.kind not in "iu":
                raise ValueError(f"params.background is set, but {offers}: it names an id of an integer label "
                                 "file. Leave it out")
            lo, hi = np.iinfo(stored).min, np.iinfo(stored).max
            if not lo <= background <= hi:
                raise ValueError(f"params.background {background} is not an id {stored.name} holds "
                                 f"({lo} to {hi}): {offers}")
        self._background = background or None   # 0 is the background already
        if components:
            if stored.kind not in "iub":
                raise ValueError(f"params.components is set, but {offers}: components are those of the ids of an "
                                 "integer label file. Leave it out to read the values")
            if "c" in axes:
                raise ValueError(f"params.components is set, but the array's axes are {axes!r} {shape}: components "
                                 "are found over z, y and x, and an axis c is not one of them. Leave it out to "
                                 f"read the values, or set params.axes when the file's own are wrong: {offers}")
        self._components = components
        self._volume: np.ndarray | None = None  # the components of the whole volume, once a read has found them
        self.dtype = np.dtype(np.uint32) if components else stored
        self.access = "file" if components else access
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes!r}")
        if self._components:    # a new array, not a view of the volume that is kept
            return np.array(self._whole()[tuple(region.get(a, slice(None)) for a in self.axes)])
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        within = tuple(idx[n:])
        if np.size(keys) == 0:  # an empty run of planes: no page to read
            empty = np.broadcast_to(np.zeros((), self.dtype), self._page)[within]
            return np.zeros(np.shape(keys) + empty.shape, self.dtype)
        pages = [self._of_page(int(k), within) for k in np.ravel(keys)]
        out = np.stack(pages).reshape(np.shape(keys) + pages[0].shape)   # a new array, not a view of a page
        if self._background is not None:
            out[out == self._background] = 0
        return out

    def _whole(self) -> np.ndarray:
        """The instance ids of the whole volume: every page decoded and the components found, once, then kept."""
        with self._lock:
            if self._volume is None:
                stored = self.tif.asarray(series=0).reshape(self.shape)     # size-1 axes dropped, the order kept
                if self._background is not None:
                    stored = np.where(stored == self._background, stored.dtype.type(0), stored)
                self._volume = _label_components(stored)
            return self._volume

    def _of_page(self, k: int, within: tuple[int | slice, ...]) -> np.ndarray:
        """Page k indexed by `within`. A page stored as plain rows, one after another, is read from the first row
        asked for to the last; any other page (compressed, tiled, strips apart) is decoded whole by tifffile."""
        page = self.tif.series[0].pages[k]
        row = int(np.prod(self._page[1:])) * self.dtype.itemsize
        if self._rows_first and page is not None and _contiguous(page, self._page[0] * row):
            sel, rows = within[0], self._page[0]
            picked = range(rows)[sel] if isinstance(sel, slice) else [range(rows)[sel]]   # an int out of range raises
            if len(picked) == 0:
                return np.empty((0,) + self._page[1:], self.dtype)[(slice(None),) + within[1:]]
            lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
            fh = self.tif.filehandle
            with self._lock:
                fh.seek(int(page.dataoffsets[0]) + lo * row)
                data = fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise OSError(f"{self._url}: plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file "
                              "ends early")
            block = np.frombuffer(data, self.dtype.newbyteorder(self.tif.byteorder))
            block = block.reshape((hi - lo,) + self._page[1:]).astype(self.dtype, copy=False)   # native byte order
            if not isinstance(sel, slice):
                return block[0][within[1:]]
            return (block if picked.step == 1 else block[np.asarray(picked) - lo])[(slice(None),) + within[1:]]
        with self._lock:
            return self.tif.asarray(key=k, series=0).reshape(self._page)[within]


def _label_components(volume: np.ndarray) -> np.ndarray:
    """An id per connected component of one nonzero value of `volume`, 0 where it is 0 (or False). Voxels are
    connected through their faces (6 neighbours in zyx, 4 in a single plane). Ids are 1..n in the order of each
    component's first voxel: z first, then y, then x."""
    mask = volume != 0
    count = int(np.count_nonzero(mask))
    node = np.full(volume.shape, -1, np.int64)
    node[mask] = np.arange(count)                   # the voxels that hold a value, numbered in zyx order
    first: list[np.ndarray] = []
    second: list[np.ndarray] = []
    for axis in range(volume.ndim):                 # the pairs of neighbours along each axis with one value
        a = tuple(slice(0, -1) if k == axis else slice(None) for k in range(volume.ndim))
        b = tuple(slice(1, None) if k == axis else slice(None) for k in range(volume.ndim))
        same = mask[a] & (volume[a] == volume[b])
        first.append(node[a][same])
        second.append(node[b][same])
    del node
    left, right = np.concatenate(first), np.concatenate(second)
    parent = np.arange(count)                       # union-find: each tree's root is its lowest voxel
    while True:
        pa, pb = parent[left], parent[right]
        apart = pa != pb
        if not apart.any():
            break
        left, right, pa, pb = left[apart], right[apart], pa[apart], pb[apart]
        np.minimum.at(parent, np.maximum(pa, pb), np.minimum(pa, pb))       # the higher root joins the lower
        while True:                                 # every voxel points at its root again
            up = parent[parent]
            if np.array_equal(up, parent):
                break
            parent = up
    out = np.zeros(volume.shape, np.uint32)         # an id fits: a volume of 2**32 voxels is not held in memory
    out[mask] = np.unique(parent, return_inverse=True)[1].reshape(-1) + 1
    return out


def _plain_rows(page: tifffile.TiffPage) -> bool:
    """Whether a page of this kind stores its picture as plain rows from the top: uncompressed strips, whole
    bytes per sample, and the samples of a pixel together."""
    return bool(page.is_final and not page.is_tiled and len(page.shape) >= 2 and page.axes[0] == "Y"
                and page.bitspersample in (8, 16, 32, 64))


def _contiguous(page: tifffile.TiffPage, nbytes: int) -> bool:
    """Whether this page's strips lie one after another in the file and hold `nbytes` together."""
    offsets, counts = page.dataoffsets, page.databytecounts
    return (len(offsets) == len(counts) > 0 and sum(counts) == nbytes
            and all(offsets[i] + counts[i] == offsets[i + 1] for i in range(len(offsets) - 1)))


def _upright(page: tifffile.TiffPage, url: str) -> None:
    """Raises for a page whose Orientation tag says that its rows or columns are not stored from the top left:
    this snippet presents them as stored, which would lay such a file mirrored or turned over its pair."""
    tag = page.tags.get("Orientation")
    try:
        value = int(tag.value) if tag is not None else 1
    except (TypeError, ValueError):
        value = 1
    if 2 <= value <= 8:
        raise ValueError(f"{url}: the TIFF Orientation tag is {value} (1, or no tag, is row 0 at the top and column "
                         f"0 at the left). {NAME} reads rows and columns in the order they are stored and does not "
                         "turn them; this file needs a snippet that applies the tag")


def _stated(page: tifffile.TiffPage) -> dict[str, str]:
    """The `key=value` lines of the page's first ImageDescription, as ImageJ writes its calibration."""
    out: dict[str, str] = {}
    for line in str(page.description or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and key.strip() not in out:
            out[key.strip()] = value.strip()
    return out


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize*, or from the first ImageDescription's `unit` and `spacing` lines with X/YResolution
    in pixels per that unit (ImageJ, and writers that state the same without ImageJ's first line); None when the
    file names no length unit."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
        return out or None
    page = tif.pages[0]
    stated = _stated(page)
    scale = NM.get(stated.get("unit", ""))
    if scale is None:           # no unit, or `pixel`, `inch`, ...: resolution tags then describe print size
        return None
    for a, name in (("y", "YResolution"), ("x", "XResolution")):
        tag = page.tags.get(name)
        try:
            num, den = tag.value if tag is not None else (0, 0)
            if num > 0 and den > 0:
                out[a] = den / num * scale
        except (TypeError, ValueError):
            pass
    try:
        spacing = float(stated.get("spacing", ""))
    except ValueError:
        spacing = 0.0
    if "z" in axes and np.isfinite(spacing) and spacing != 0:
        out["z"] = abs(spacing) * scale     # ImageJ writes a negative spacing for a stack acquired downwards
    return out or None


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member) of `<zip url>::<member>`, or (url, None); the "::" is looked for in the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _tiff_name(name: str) -> bool:
    """Whether a member is named as a TIFF; a `._<name>` beside one is macOS's note about it, not a picture."""
    return name.lower().endswith(TIFF_ENDINGS) and not name.rpartition("/")[2].startswith("._")


def _offers(io: IO, zip_url: str, member: str) -> str:
    """What the zip holds, for the error of a member it does not have: the TIFFs of the member's folder, or
    else every folder with its number of files and one name."""
    files = sorted(n for n in io.list(zip_url) if not n.endswith("/"))
    folder = member.rpartition("/")[0]
    here = [n for n in files if n.rpartition("/")[0] == folder and _tiff_name(n)]
    if here:
        more = len(here) - NAMES_MAX
        return (f"its folder {folder + '/' if folder else '(top level)'} holds these TIFFs:"
                + "".join(f"\n  {n}" for n in here[:NAMES_MAX]) + (f"\n  ... and {more} more" if more > 0 else ""))
    inside: dict[str, list[str]] = {}
    for n in files:
        inside.setdefault(n.rpartition("/")[0], []).append(n)
    lines = []
    for folder, names in sorted(inside.items())[:NAMES_MAX]:
        tiffs = [n for n in names if _tiff_name(n)]
        lines.append(f"\n  {folder + '/' if folder else '(top level)'}  files: {len(names)}, TIFF: {len(tiffs)}, "
                     f"e.g. {(tiffs or names)[0].rpartition('/')[2]}")
    more = len(inside) - NAMES_MAX
    return (f"the zip's {len(files)} files are in these folders:" + "".join(lines)
            + (f"\n  ... and {more} more folders" if more > 0 else ""))


def open_array(src: Source, io: IO) -> Array:
    components = src.params.get("components", False)
    if not isinstance(components, bool):
        raise ValueError(f"params.components must be true or false (the default: the stored values), got "
                         f"{components!r}")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    zip_url, member = _split(url)
    try:
        if components:          # the components are those of the volume: this file whole, and only it
            fh, access = io.fetch(url), "file"
        else:
            try:
                fh, access = io.open(url), "plane"
            except NeedsFetch:  # a deflated member, or a server without Range: this file whole, and only it
                fh, access = io.fetch(url), "file"
    except KeyError as e:       # io: the zip has no member of that name
        if member is None:
            raise
        raise ValueError(f"no member of {zip_url} is named {member!r}; {_offers(io, zip_url, member)}") from e
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF file ({e})") from e
    return _Stack(tif, access, url, src.params.get("axes"), src.params.get("background"), components)
