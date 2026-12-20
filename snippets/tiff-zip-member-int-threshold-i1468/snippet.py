"""One TIFF stack (multi-page or single page; plain, ImageJ or OME) from a zip member (`<zip url>::<member>`) or a
plain URL, read with tifffile: as stored, or, with `threshold`, an integer stack presented as a binary mask,
uint8, 1 where the stored value is at least `threshold` and 0 elsewhere.

Written for 0/255 masks that were resampled with interpolation after they were drawn (an ImageJ macro that
rescales z bilinearly), so that their edges hold in-between greys: such a mask is binary again at half its scale
(128 of 0..255), and it is the binding's to state that.

Only the member is fetched: a stored member (or a plain file) is read by range, a deflated one is staged whole
with `io.fetch(<zip url>::<member>)`, which takes the member's own bytes out of the zip and nothing else of it.

The voxel size is what the file states: OME `PhysicalSize*`, or the calibration that ImageJ writes into the first
ImageDescription as `key=value` lines (`unit`, `spacing`) beside X/YResolution in pixels per that unit. A file
that names no length unit has none.
"""
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-int-threshold-i1468"
FLOAT_CUT = "tiff-zip-member-threshold-i982"     # the snippet that cuts a floating point probability map
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "millimeter": 1e6}                      # ImageJ's escaped form
TIFF_ENDINGS = (".tif", ".tiff")
NAMES_MAX = 60           # member names one error lists
VALUES_MAX = 128         # stored values one error lists
COUNT_PLANES = 16        # planes at most that the error of a threshold that does not fit counts values on
COUNT_BYTES = 64 << 20   # stored bytes at most that it reads for them (never less than one plane)
CHOOSE = ("an integer stored value t: the array is uint8, 1 where the stored value is >= t and 0 elsewhere. For a "
          "two-valued mask whose edges were interpolated t is half the scale the mask was written on, rounded "
          "up (128 for 0 and 255); otherwise it is the cutoff the dataset's authors state")


class _Stack:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, threshold: object):
        self.tif, self.access, self._url = tif, access, url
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
        self._stored = np.dtype(s.dtype)
        self._ndim = len(s.shape)
        self._rows_first = _plain_rows(s.keyframe)                 # pages of this kind may be read by offset
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        shape = tuple(int(s.shape[i]) for i in self._keep)
        offers = f"{url} has tifffile axes {s.axes!r} {tuple(s.shape)}, {self._stored.name}"
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offers}, which do not map to czyx; set params.axes, one letter of czyx per "
                                 f"axis longer than 1 (and y, x): {len(shape)} letters for {shape}")
        elif not isinstance(axes, str) or len(axes) != len(shape):
            raise ValueError(f"params.axes {axes!r} does not have one letter for each of the {len(shape)} axes "
                             f"{shape}: {offers}")
        self.axes, self.shape = axes, shape     # check_array (run by the harness) checks the letters
        self._t: int | None = None
        self.dtype = self._stored
        if threshold is not None:
            self._t = self._cutoff(threshold, offers)
            self.dtype = np.dtype("uint8")
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def _cutoff(self, t: object, offers: str) -> int:
        """params.threshold checked against the stored type. Raises ValueError for a file that is not of an
        integer type and for a value that is not an integer; a threshold that no mask comes of (one the stored
        type cannot hold, or its lowest value, which every voxel reaches) raises with the values the file
        stores, counted on a few planes."""
        if self._stored.kind == "f":
            raise ValueError(f"params.threshold is set, but {offers}, which is not an integer type: it is a stored "
                             f"integer value. {FLOAT_CUT} cuts a floating point probability map between 0 and 1")
        if self._stored.kind not in "iu":
            raise ValueError(f"params.threshold is set, but {offers}, which is not an integer type: it is a stored "
                             "integer value. A 1-bit file is a mask already; leave params.threshold out")
        if isinstance(t, bool) or not isinstance(t, int):
            raise ValueError(f"params.threshold {t!r} is not {CHOOSE}. {offers}")
        lo, hi = int(np.iinfo(self._stored).min), int(np.iinfo(self._stored).max)
        if not lo < t <= hi:
            why = (f"every {self._stored.name} value is >= {t}, so the mask would be 1 everywhere" if t <= lo else
                   f"no {self._stored.name} value is >= {t}, so the mask would be 0 everywhere")
            raise ValueError(f"params.threshold {t}: {why}. A threshold for this file lies in {lo + 1}..{hi}; it "
                             f"is {CHOOSE}. {self._listing()}")
        return t

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        out = self._read_stored(region)
        if self._t is None:
            return out
        return (out >= self._t).astype(np.uint8)       # exact: the threshold is a value of the stored type

    def _read_stored(self, region: dict[str, int | slice]) -> np.ndarray:
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        within = tuple(idx[n:])
        if np.size(keys) == 0:  # an empty run of planes: no page to read
            empty = np.broadcast_to(np.zeros((), self._stored), self._page)[within]
            return np.zeros(np.shape(keys) + empty.shape, self._stored)
        pages = [self._of_page(int(k), within) for k in np.ravel(keys)]
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)   # a new array, not a view of a page

    def _of_page(self, k: int, within: tuple[int | slice, ...]) -> np.ndarray:
        """Page k indexed by `within`. A page stored as plain rows, one after another, is read from the first row
        asked for to the last; any other page (compressed, tiled, strips apart) is decoded whole by tifffile."""
        page = self.tif.series[0].pages[k]
        row = int(np.prod(self._page[1:])) * self._stored.itemsize
        if self._rows_first and page is not None and _contiguous(page, self._page[0] * row):
            sel, rows = within[0], self._page[0]
            picked = range(rows)[sel] if isinstance(sel, slice) else [range(rows)[sel]]   # an int out of range raises
            if len(picked) == 0:
                return np.empty((0,) + self._page[1:], self._stored)[(slice(None),) + within[1:]]
            lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
            fh = self.tif.filehandle
            with self._lock:
                fh.seek(int(page.dataoffsets[0]) + lo * row)
                data = fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise OSError(f"{self._url}: plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file "
                              "ends early")
            block = np.frombuffer(data, self._stored.newbyteorder(self.tif.byteorder))
            block = block.reshape((hi - lo,) + self._page[1:]).astype(self._stored, copy=False)   # native byte order
            if not isinstance(sel, slice):
                return block[0][within[1:]]
            return (block if picked.step == 1 else block[np.asarray(picked) - lo])[(slice(None),) + within[1:]]
        with self._lock:
            return self.tif.asarray(key=k, series=0).reshape(self._page)[within]

    def _listing(self) -> str:
        """The values the file stores, counted on planes spread through it, each with the share of the pixels
        that a threshold at it would make 1: what `threshold` is chosen from."""
        lead = [a for a in self.axes if a not in "yx"]
        spans = [self.shape[self.axes.index(a)] for a in lead]
        total = int(np.prod(spans))
        plane = int(np.prod([n for a, n in zip(self.axes, self.shape) if a in "yx"])) * self._stored.itemsize
        picks = sorted({int(round(i)) for i in np.linspace(0, total - 1, max(1, min(total, COUNT_PLANES,
                                                                                    COUNT_BYTES // max(plane, 1))))})
        pixels: dict[int, int] = {}
        for p in picks:
            where = np.unravel_index(p, spans) if lead else ()
            found, counts = np.unique(self._read_stored({a: int(i) for a, i in zip(lead, where)}),
                                      return_counts=True)
            for v, n in zip(found.tolist(), counts.tolist()):
                pixels[int(v)] = pixels.get(int(v), 0) + int(n)
        every = sum(pixels.values())
        values = sorted(pixels)
        above, at = {}, every           # value -> pixels that hold it or more
        for v in values:
            above[v] = at
            at -= pixels[v]
        read = "all of them" if len(picks) == total else f"{len(picks)} of them, evenly spaced"
        head = (f"The file ({self._stored.name}, {self.axes} {self.shape}) stores {len(values)} values from "
                f"{values[0]} to {values[-1]} on its {total} planes ({read} read)")
        if len(values) > VALUES_MAX:
            upto = np.cumsum([pixels[v] for v in values])          # pixels that hold a value or less
            marks = ", ".join(f"p{q} {values[int(np.searchsorted(upto, every * q / 100))]}"
                              for q in (1, 25, 50, 75, 99))
            return (f"{head}: {marks}. So many values are intensities or ids, not a mask with in-between greys at "
                    "its edges; without params.threshold the file is returned as stored")
        lines = [f"\n  {v}: {pixels[v]} pixels ({100 * pixels[v] / every:.2f}%), {100 * above[v] / every:.2f}% at "
                 "or above" for v in values]
        return (f"{head}; each with its pixels and the share of all pixels that hold it or more, which a "
                "threshold at it makes 1:" + "".join(lines))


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
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    zip_url, member = _split(url)
    try:
        try:
            fh, access = io.open(url), "plane"
        except NeedsFetch:      # a deflated member, or a server without Range: this file whole, and only it
            fh, access = io.fetch(url), "file"
    except KeyError as e:       # io: the zip has no member of that name
        if member is None:
            raise
        raise ValueError(f"no member of {zip_url} is named {member!r}; {_offers(io, zip_url, member)}") from e
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF file ({e})") from e
    return _Stack(tif, access, url, src.params.get("axes"), src.params.get("threshold"))
