"""An uncompressed TIFF stack whose planes lie in the file one after another (as ImageJ writes them), from a plain
URL, read by byte range: only the rows a read covers are fetched. Two kinds of file:

- an id mask (one sample per pixel, zyx). Float ids are presented as uint32 after checking that every value read
  is a whole number >= 0; integer files as they are.
- an image with samples (RGB, zyxc). With `mask_url` it is cut to the box of that id mask, a stack of the same
  z count that is smaller in y and x and whose place inside the image no file states. The place is found from the
  data on the first read: over every y/x shift the sizes allow, the shift at which the mask's boundaries (pixels
  whose 4-neighbour holds another id or background) correlate best with `boundary_channel` of the image, on
  bands of a few mid-stack planes. It must be a clear maximum, or the read raises with the scores instead of
  guessing. `array.meta` reports the offset and its evidence.

The label entry of the pair binds the mask file with no params: the cut image and the mask are then on one grid."""
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1
NAME = "tiff-stack-found-mask-box-krokicki-343"

AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x", "S": "c"}        # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form

PLANES = (0.3, 0.4, 0.5, 0.6, 0.7)   # where in z the search looks, as fractions of the stack
BAND = 512          # mask rows of each of those planes the search reads, about the middle row
MIN_SCORE = 0.05    # the least correlation at the best shift that counts as found
MIN_FALL = 0.1      # ... and the least part of it lost at every shift more than NEAR px away
NEAR = 4            # px; a membrane is a few px wide, so the scores next to the best one are close to it
MIN_PLANES = 3      # planes that must each, alone, put their best shift within 1 px of the pooled best


class _Stack:
    """The header of one stack and its rows by byte range."""

    def __init__(self, url: str, io: IO):
        self.url = url
        self._fh = io.open(url)                     # range-backed; a host without Range raises here
        self._lock = threading.Lock()
        size = self._fh.seek(0, 2)
        self._fh.seek(0)
        with tifffile.TiffFile(self._fh) as tif:    # the handle is ours, tifffile leaves it open
            s, page = tif.series[0], tif.pages[0]
            axes = "".join(AXIS.get(a, "?") for a in s.axes)
            said = f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} {s.dtype}"
            if axes not in ("zyx", "zyxc"):
                raise ValueError(f"{said} is not a stack of planes (ZYX), with samples or without (ZYXS)")
            if page.compression != 1 or page.predictor != 1 or s.dtype is None or s.dtype.kind not in "uif" \
                    or (page.samplesperpixel > 1 and page.planarconfig != 1):
                raise ValueError(f"{said}, compression {page.compression!r}, predictor {page.predictor!r}, planar "
                                 f"configuration {page.planarconfig!r}: only uncompressed whole-byte samples stored "
                                 "pixel by pixel are read by row")
            at = s.dataoffset           # None unless every page's data follows the one before, without a gap
            nbytes = int(np.prod(s.shape, dtype=np.int64)) * s.dtype.itemsize
            if at is None or at + nbytes > size:
                raise ValueError(f"{said}: its planes do not lie in the file one after another (data at {at}, "
                                 f"{nbytes} bytes needed, file of {size})")
            self.axes, self.shape = axes, tuple(int(n) for n in s.shape)
            self.stored = np.dtype(s.dtype).newbyteorder(tif.byteorder)
            self.dtype = np.dtype(s.dtype).newbyteorder("=")
            self._at = int(at)
            self._row = int(np.prod(self.shape[2:])) * self.stored.itemsize     # bytes of one row
            self.voxel_size_nm = _voxel_size(tif, page)

    def close(self) -> None:
        self._fh.close()

    def rows(self, z: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of plane z, as (hi - lo, x) or (hi - lo, x, c) in the machine's byte order."""
        start = self._at + (z * self.shape[1] + lo) * self._row
        with self._lock:
            self._fh.seek(start)
            data = self._fh.read((hi - lo) * self._row)
        if len(data) != (hi - lo) * self._row:
            raise OSError(f"{self.url}: plane {z} rows {lo}..{hi - 1} read back as {len(data)} bytes")
        return np.frombuffer(data, self.stored).reshape((hi - lo,) + self.shape[2:]).astype(self.dtype, copy=False)


class _Array:
    def __init__(self, stack: _Stack, mask: _Stack | None, channel: int):
        self._stack, self._mask, self._channel = stack, mask, channel
        self.axes, self.access, self.voxel_size_nm = stack.axes, "plane", stack.voxel_size_nm
        self.shape = stack.shape if mask is None else mask.shape + stack.shape[3:]
        self._ids = "c" not in stack.axes and stack.dtype.kind == "f"     # float ids are presented as uint32
        self.dtype = np.dtype(np.uint32) if self._ids else stack.dtype
        self._found: dict | None = None if mask is not None else {"offset": {"y": 0, "x": 0}, "mask_url": None}
        self._finding = threading.Lock()

    def __del__(self):          # the harness never closes arrays
        for s in (self._stack, self._mask):
            if s is not None:
                s.close()

    @property
    def meta(self) -> dict:
        """Where the array's index 0 lies in its file (`offset`), and for a cut image how that was found. Finding
        it reads voxels, on the first read or here, whichever comes first."""
        with self._finding:
            if self._found is None:
                self._found = _find(self._stack, self._mask, self._channel)
            return self._found

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        size = dict(zip(self.axes, self.shape))
        inner = tuple(sel[a] for a in self.axes[2:])               # x, or x and c: the same in the file
        zs = np.arange(size["z"])[sel["z"]]
        rows = np.arange(size["y"])[sel["y"]]                      # the array rows asked for, in the order asked
        if zs.size == 0 or rows.size == 0:
            plane = np.empty(self.shape[1:], bool)[(sel["y"],) + inner].shape
            return np.empty(np.shape(zs) + plane, self.dtype)
        dy, dx = (self.meta["offset"][a] for a in "yx")
        if dx:
            inner = (_shift(inner[0], dx, size["x"]),) + inner[1:]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        planes = [self._stack.rows(int(z), lo + dy, hi + dy)[rows - lo][(Ellipsis,) + inner] for z in np.ravel(zs)]
        out = np.stack(planes).reshape(np.shape(zs) + planes[0].shape)
        return _whole_ids(out, self._stack.url) if self._ids else out


def _whole_ids(a: np.ndarray, url: str) -> np.ndarray:
    with np.errstate(invalid="ignore"):
        ids = a.astype(np.uint32)
    if not np.array_equal(ids, a):
        bad = a[ids != a]
        raise ValueError(f"{url}: {bad.size} of the {a.size} values read are not whole ids >= 0 "
                         f"(e.g. {bad.ravel()[:5].tolist()}); the file is not an id mask")
    return ids


def _shift(sel: int | slice, first: int, n: int) -> int | slice:
    """A selection on the array's n indices of one axis as the same selection on the file's, whose index `first`
    is the array's index 0."""
    if not isinstance(sel, slice):
        k = int(sel) + n if int(sel) < 0 else int(sel)
        if not 0 <= k < n:
            raise IndexError(f"index {sel} is out of range for an axis of {n}")
        return k + first
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0)
    stop = r.stop + first
    return slice(r.start + first, stop if stop >= 0 else None, r.step)


def _boundaries(ids: np.ndarray) -> np.ndarray:
    """True where a pixel's 4-neighbour holds another value: the outlines of the objects and the gaps between."""
    e = np.zeros(ids.shape, bool)
    d = ids[1:] != ids[:-1]
    e[1:] |= d
    e[:-1] |= d
    d = ids[:, 1:] != ids[:, :-1]
    e[:, 1:] |= d
    e[:, :-1] |= d
    return e


def _products(g: np.ndarray, e: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """For every shift (dy, dx) at which the boundary map `e` lies inside the image band `g`: the sum of products
    of e, less its mean, with the window of g it then covers, and that window's sum of squares about its own mean;
    and e's sum of squares about its mean. Their quotient is the Pearson correlation of e and the window."""
    (h, w), (hg, wg) = e.shape, g.shape
    e0 = e - e.mean()
    cross = np.fft.irfft2(np.fft.rfft2(g) * np.conj(np.fft.rfft2(e0, s=g.shape)), s=g.shape)[:hg - h + 1, :wg - w + 1]

    def windows(a: np.ndarray) -> np.ndarray:        # the sum of `a` over each window, from its summed-area table
        t = np.zeros((hg + 1, wg + 1))
        t[1:, 1:] = a.cumsum(0).cumsum(1)
        return t[h:, w:] - t[:hg - h + 1, w:] - t[h:, :wg - w + 1] + t[:hg - h + 1, :wg - w + 1]

    about_mean = windows(g * g) - windows(g) ** 2 / e.size
    return cross, np.maximum(about_mean, 0.0), float((e0 * e0).sum())


def _scores(cross: np.ndarray, gg: np.ndarray, ee: float) -> np.ndarray:
    den = np.sqrt(gg * ee)
    return np.divide(cross, den, out=np.zeros_like(cross), where=den > 0)


def _find(image: _Stack, mask: _Stack, channel: int) -> dict:
    """The (y, x) of the image at which the mask's pixel (0, 0) lies; raises unless the data says it clearly."""
    (nz, hi, wi), (_, h, w) = image.shape[:3], mask.shape
    found = {"mask_url": mask.url, "boundary_channel": channel, "searched": {"y": [0, hi - h], "x": [0, wi - w]}}
    if (hi, wi) == (h, w):
        return found | {"offset": {"y": 0, "x": 0}, "how": "the mask has the image's size"}
    band = min(h, BAND)
    top = (h - band) // 2
    planes, maps, total = [], [], None
    for z in sorted({min(nz - 1, int(nz * f)) for f in PLANES}):
        e = _boundaries(mask.rows(z, top, top + band))
        g = image.rows(z, top, top + band + hi - h)[..., channel].astype(np.float64)
        part = _products(g, e)
        s = _scores(*part)
        k = np.unravel_index(int(s.argmax()), s.shape)
        planes.append({"z": z, "boundary_fraction": round(float(e.mean()), 4), "best": {"y": int(k[0]), "x": int(k[1])},
                       "score": round(float(s[k]), 4)})
        maps.append(s)
        total = part if total is None else tuple(a + b for a, b in zip(total, part))
    pooled = _scores(*total)
    k = np.unravel_index(int(pooled.argmax()), pooled.shape)
    dy, dx = int(k[0]), int(k[1])
    best = float(pooled[k])
    ys, xs = np.ogrid[:pooled.shape[0], :pooled.shape[1]]
    far = (abs(ys - dy) > NEAR) | (abs(xs - dx) > NEAR)
    rival = float(pooled[far].max()) if far.any() else None
    agree = [p["z"] for p in planes if max(abs(p["best"]["y"] - dy), abs(p["best"]["x"] - dx)) <= 1]
    found |= {"offset": {"y": dy, "x": dx}, "score": round(best, 4),
              "best_elsewhere": None if rival is None else round(rival, 4),
              "rows": [top, top + band - 1], "planes": planes}
    why = []
    if best < MIN_SCORE:
        why.append(f"the best score {best:.3f} is under {MIN_SCORE}")
    if rival is not None and rival > best * (1 - MIN_FALL):
        why.append(f"a shift more than {NEAR} px away scores {rival:.3f}, within {MIN_FALL:.0%} of the best")
    if len(agree) < min(MIN_PLANES, len(planes)):
        why.append(f"only planes {agree} of {[p['z'] for p in planes]} put their own best shift within 1 px of it")
    if why:
        raise ValueError(
            f"{NAME}: no clear place for the mask {mask.url} {mask.shape} inside the image {image.url} "
            f"{image.shape}: the boundaries of the mask correlate best with channel {channel} of the image at "
            f"y {dy}, x {dx}, but {'; '.join(why)}. Per plane (mask rows {top}..{top + band - 1}): {planes}. "
            f"The image has channels 0..{image.shape[3] - 1}: boundary_channel names the one that is bright "
            "between the objects (a membrane stain); with no such channel this snippet cannot place the mask")
    return found | {"how": f"best correlation of the mask's boundaries with image channel {channel}"}


def _voxel_size(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> dict[str, float] | None:
    """From ImageJ's unit and spacing and the X/YResolution tags (pixels per unit); None when the file says none."""
    ij = tif.imagej_metadata or {}
    scale = NM.get(ij.get("unit"))
    if scale is None:
        return None
    out = {}
    if ij.get("spacing"):
        out["z"] = abs(float(ij["spacing"])) * scale
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = page.tags[tag].value if tag in page.tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME} reads one file at a plain url, got {list(src.urls)}")
    mask_url, channel = src.params.get("mask_url"), src.params.get("boundary_channel")
    if mask_url is not None and (not isinstance(mask_url, str) or "::" in mask_url):
        raise ValueError(f"params.mask_url must be the plain url of one id mask, got {mask_url!r}")
    if channel is not None and (isinstance(channel, bool) or not isinstance(channel, int)):
        raise ValueError(f"params.boundary_channel must be an integer, got {channel!r}")
    stack = _Stack(src.urls[0], io)
    if mask_url is None:
        if channel is not None:
            raise ValueError("params.boundary_channel is set without params.mask_url: it only chooses the channel "
                             "that places a mask inside an image")
        return _Array(stack, None, 0)
    said = f"{stack.url} is {stack.axes} {stack.shape} {stack.dtype}"
    if "c" not in stack.axes:
        raise ValueError(f"params.mask_url is set, but {said}, a file without samples: mask_url goes on the image "
                         "(the raw entry), and the mask itself is bound with no params")
    channel = 1 if channel is None else channel
    if not 0 <= channel < stack.shape[3]:
        raise ValueError(f"params.boundary_channel {channel} is not one of the image's channels "
                         f"0..{stack.shape[3] - 1} ({said})")
    mask = _Stack(mask_url, io)
    if mask.axes != "zyx" or mask.shape[0] != stack.shape[0] or mask.shape[1] > stack.shape[1] \
            or mask.shape[2] > stack.shape[2]:
        raise ValueError(f"params.mask_url {mask.url} is {mask.axes} {mask.shape} {mask.dtype}, and {said}: the mask "
                         "must be a stack without samples that has the image's z count and is no larger in y and x")
    return _Array(stack, mask, channel)
