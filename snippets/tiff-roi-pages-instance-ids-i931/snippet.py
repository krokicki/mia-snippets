"""One multi-page TIFF whose pages are binary masks, one region of interest (ROI) per page, merged into one yx
plane of instance ids: the id of a ROI is its 1-based page number, 0 is where no page is set.

The ROIs of such a file may overlap (two neurons one above the other in a widefield video), and one plane of
ids holds one id per pixel. `params.overlap` says which ROI a pixel set in several pages goes to: by default the
ROI that covers the fewest pixels, the later page among ROIs of one size, so that a small ROI lying on a large
one stays whole. tiff-zip-member-channel (`channels: onehot`) reads the same layout and raises on such a pixel."""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-roi-pages-instance-ids-i931"
RULES = {"smaller": "the ROI that covers the fewest pixels in its whole page, the later page among equals",
         "first": "the earliest page that is set there",
         "last": "the latest page that is set there"}
DTYPE = np.dtype("uint16")          # the ids are page numbers, not the bytes the file stores
MAX_PAGES = int(np.iinfo(DTYPE).max)
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


def _series(tif: tifffile.TiffFile) -> str:
    """What the file holds, for an error: each series' axes, shape and dtype (the first 8)."""
    said = [f"{s.axes} {tuple(s.shape)} {s.dtype}" for s in tif.series[:8]]
    more = f" and {len(tif.series) - 8} more" if len(tif.series) > 8 else ""
    return f"{len(tif.series)} series ({'; '.join(said)}{more})"


class _RoiPages:
    axes = "yx"
    dtype = DTYPE
    access = "plane"    # one plane, and any box of it costs every page: the smaller rule needs each ROI's whole area

    def __init__(self, tif: tifffile.TiffFile, url: str, rule: str):
        self.tif, self._url, self._rule = tif, url, rule
        self._plane: np.ndarray | None = None
        if len(tif.series) != 1:
            raise ValueError(f"{url}: the file has {_series(tif)}; {NAME} reads a file whose pages all have one "
                             "shape and dtype, one binary mask per page")
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        outer = tuple(n for n in s.shape[:len(s.shape) - len(page)] if n > 1)
        if len(page) != 2 or tuple(s.shape[len(s.shape) - 2:]) != page or len(outer) > 1:
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)}, page {page}: {NAME} reads pages of "
                             "one sample (y, x) along one axis, a ROI per page; a file with channels, samples or "
                             "several page axes is not one")
        if np.dtype(s.dtype).kind not in "uib":
            raise ValueError(f"{url}: pages of {s.dtype} ({s.axes!r} {tuple(s.shape)}); {NAME} reads integer or "
                             "boolean masks")
        self._n = outer[0] if outer else 1
        if self._n > MAX_PAGES:
            raise ValueError(f"{url}: {self._n} pages; {NAME} gives ids as {DTYPE.name}, at most {MAX_PAGES} pages")
        if len(tif.pages) != self._n:   # tifffile leaves out a page that does not fit its series (another size)
            said = [f"{i}: {tuple(q.shape)} {q.dtype}" for i, q in enumerate(tif.pages[:8])]
            raise ValueError(f"{url}: the file has {len(tif.pages)} pages ({'; '.join(said)}"
                             f"{'; ...' if len(tif.pages) > 8 else ''}) and tifffile's series {s.axes!r} "
                             f"{tuple(s.shape)} holds {self._n} of them; {NAME} reads a file whose pages all have "
                             "one shape and dtype")
        self.shape = page
        self.voxel_size_nm = _voxel_size(tif)

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def _merge(self) -> np.ndarray:
        """Every page decoded once, in page order; `ids` is the plane and `area` the size of the ROI holding each
        of its pixels."""
        ids = np.zeros(self.shape, DTYPE)
        area = np.zeros(self.shape, np.int64)
        for k in range(self._n):
            page = np.asarray(self.tif.asarray(key=k, series=0)).reshape(self.shape)
            hot = page != 0
            size = int(hot.sum())
            if not size:
                continue            # a page with no pixel set: its id is in no plane
            values = np.unique(page[hot])
            if len(values) > 1:
                raise ValueError(f"{self._url}: page {k} holds the values {values[:8].tolist()}"
                                 f"{' ...' if len(values) > 8 else ''} beside 0, so it is not one binary mask; "
                                 f"{NAME} reads one ROI per page")
            if self._rule == "smaller":
                take = hot & ((ids == 0) | (size <= area))
            elif self._rule == "first":
                take = hot & (ids == 0)
            else:
                take = hot
            ids[take] = k + 1
            area[take] = size
        return ids

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self._plane is None:
            self._plane = self._merge()
        return self._plane[region.get("y", slice(None)), region.get("x", slice(None))].copy()


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from OME PhysicalSize* or ImageJ unit + X/YResolution; None when the file doesn't say."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    rule = src.params.get("overlap", "smaller")
    if rule not in RULES:
        raise ValueError(f"params.overlap {rule!r} is not one of "
                         + "; ".join(f"{k!r} ({v})" for k, v in RULES.items()))
    url = src.urls[0]
    try:
        tif = tifffile.TiffFile(io.open(url))
    except NeedsFetch:      # a deflated member, or a server without Range: stage the whole file
        tif = tifffile.TiffFile(io.fetch(url))
    return _RoiPages(tif, url, rule)
