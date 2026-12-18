"""A label stack that has `z_step` planes for every plane of its raw, presented on the raw's z grid.

The file is a TIFF z stack of one-sample planes (an ImageJ stack, one page per plane) at a plain URL or in a zip
member: a segmentation made on a copy of the raw that was scaled by a whole factor in z (S-BIAD2103: Cellpose
masks of `..._denoised-scaleZx2`, 112 planes over an image of 56). The array keeps one stored plane in `z_step`,

    array[z, y, x] = file[z_first + z * z_step, y, x]

a stored plane and never a mix of two, with y and x as they are. Ids stored as floats are presented as uint32
once every value read is a whole number; nothing is rounded. Planes are read by byte offset, only the rows a
region asks for.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-label-stack-z-step-i909"
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
IDS = np.dtype("uint32")    # what ids stored as floats are presented as


class _Array:
    """One plane in `step` of a stack: array[z, y, x] is stored[first + z * step, y, x]."""

    def __init__(self, tif: tifffile.TiffFile, url: str, access: str, first: int, step: int, dtype: np.dtype,
                 voxel: dict[str, float] | None):
        self._tif, self._url, self._first, self._step = tif, url, first, step
        series = tif.series[0]
        self._stored = np.dtype(series.dtype)
        self._rows, self._cols = (int(n) for n in series.shape[1:])
        self.axes, self.dtype = "zyx", dtype
        self.shape = (len(range(first, int(series.shape[0]), step)), self._rows, self._cols)
        self.access, self.voxel_size_nm = access, voxel

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        r0, r1, rows = _span(region.get("y", slice(None)), self.shape[1])
        c0, c1, cols = _span(region.get("x", slice(None)), self.shape[2])
        ks = list(range(self.shape[0])[z]) if isinstance(z, slice) else [range(self.shape[0])[z]]
        if not ks or r1 == r0 or c1 == c0:      # nothing to read: the shape the selection has, empty
            cut = np.empty((r1 - r0, c1 - c0), self.dtype)[rows, cols]
            return np.empty(((len(ks),) if isinstance(z, slice) else ()) + cut.shape, self.dtype)
        planes = []
        for k in ks:
            stored = self._first + k * self._step       # the file's plane under plane k of the array
            block = self._read_rows(stored, r0, r1)[:, c0:c1]
            planes.append(np.array(self._presented(block, stored)[rows, cols]))     # a copy, not the rows read
        return np.stack(planes) if isinstance(z, slice) else planes[0]

    def _read_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi (hi excluded) of the file's plane k at their full width, in native byte order. One byte
        range where the page is plain rows one after another; any other page is decoded whole by tifffile and
        cut."""
        row = self._cols * self._stored.itemsize
        start = _page_offset(self._tif.series[0].pages[k], self._rows * row)
        if start is None:
            return np.asarray(self._tif.asarray(key=k, series=0))[lo:hi]
        fh = self._tif.filehandle
        with fh.lock:
            fh.seek(start + lo * row)
            data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self._url}: plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file ends early")
        block = np.frombuffer(data, self._stored.newbyteorder(self._tif.byteorder)).reshape(hi - lo, self._cols)
        return block.astype(self._stored, copy=False)

    def _presented(self, block: np.ndarray, k: int) -> np.ndarray:
        """`block` in the array's dtype. Floats become ids only when every one is a whole number the ids hold."""
        if block.dtype == self.dtype:
            return block
        end = float(np.iinfo(self.dtype).max) + 1.0     # a power of two, which every float type holds exactly
        ok = np.isfinite(block) & (block >= 0) & (block < end) & (block == np.floor(block))
        if not ok.all():
            y, x = (int(i) for i in np.argwhere(~ok)[0])
            raise ValueError(f"{self._url}: plane {k} of the file: {int((~ok).sum())} of the {block.size} "
                             f"{block.dtype} values read are not whole numbers from 0 to {end - 1:.0f} (the first "
                             f"is {block[y, x]!r}); {NAME} presents stored ids as {self.dtype} and does not round")
        return block.astype(self.dtype)


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """A selection on an axis of n rows or columns as the run `lo`..`hi` (hi excluded) of them that it lies in,
    and the same selection, in the same order, on that run. An empty slice gives an empty run; an int out of
    range raises IndexError."""
    if not isinstance(sel, slice):
        i = range(n)[sel]
        return i, i + 1, 0
    r = range(n)[sel]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    # a step up starts at the run's first index and a step down at its last, which is where such a slice starts
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


def _page_offset(page: tifffile.TiffPage | tifffile.TiffFrame | None, nbytes: int) -> int | None:
    """The file offset of a page's plane when it is stored as plain rows, one after another, else None."""
    if page is None or not page.keyframe.is_final:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
        return None
    at = int(offsets[0])
    for offset, count in zip(offsets, counts):
        if int(offset) != at:
            return None
        at += int(count)
    return int(offsets[0])


def _calibration(tif: tifffile.TiffFile) -> tuple[dict[str, float], str]:
    """What an ImageJ TIFF says of its voxel: nm per axis of the stored planes (`unit` with X/YResolution in
    pixels per unit, and `spacing`), and the same as words for an error message. Empty without a unit of length:
    a plain TIFF's resolution tags describe print size, not voxels."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    scale = NM.get(str((meta or {}).get("unit")))
    out: dict[str, float] = {}
    if scale is None:
        return out, "no voxel size in the header"
    tags = tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    try:
        spacing = float(meta.get("spacing") or 0)
    except (TypeError, ValueError):
        spacing = 0.0
    if spacing > 0:
        out["z"] = spacing * scale
    said = ", ".join(f"{a} {out[a]:g} nm" for a in "zyx" if a in out)
    return out, f"header voxel size {said}" if said else "no voxel size in the header"


def _steps(n: int) -> str:
    """Every z_step a stack of n planes takes, with the planes each leaves: the choices of the param."""
    return "; ".join(f"z_step {k}: {n // k} plane{'' if n == k else 's'}" for k in range(1, n + 1) if n % k == 0)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _open(url: str, io: IO) -> tuple[tifffile.TiffFile, str]:
    try:
        return tifffile.TiffFile(io.open(url)), "plane"
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        return tifffile.TiffFile(io.fetch(url)), "file"


def _check(tif: tifffile.TiffFile, url: str) -> np.dtype:
    """The stored dtype of series 0 once it is a z stack of one-sample planes holding numbers. Raises ValueError
    for anything else, saying what the file is."""
    s = tif.series[0]
    page = s.keyframe
    said = f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} {s.dtype}"
    if page.axes != "YX" or len(s.shape) != 3 or s.axes[0] not in "ZIQ" or tuple(s.shape[1:]) != tuple(page.shape):
        raise ValueError(f"{said}, pages {page.axes!r} {tuple(page.shape)}: {NAME} reads a z stack of one-sample "
                         "planes (ZYX), not a single plane, RGB pages or a stack with a channel or time axis")
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{said}: the pages are palette indices; {NAME} reads stored label ids and applies no "
                         "colour map")
    stored = np.dtype(s.dtype)
    if stored.kind not in "biuf":
        raise ValueError(f"{said}: a stack of dtype {stored} holds no ids")
    if len(tif.pages) < int(s.shape[0]):
        raise ValueError(f"{said}: the file has {len(tif.pages)} IFD for {int(s.shape[0])} planes (an ImageJ stack "
                         f"behind one IFD); {NAME} reads stacks with one page per plane")
    return stored


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, the label stack (its raw is bound on its own, with the snippet "
                         f"that reads it), got {len(src.urls)}")
    url = src.urls[0]
    step, first = src.params.get("z_step"), src.params.get("z_first", 0)
    tif, access = _open(url, io)
    try:
        stored = _check(tif, url)
        n = int(tif.series[0].shape[0])
        voxel, said = _calibration(tif)
        has = (f"{url}: the file has {n} z planes of {tif.series[0].shape[1]}x{tif.series[0].shape[2]} (y, x), "
               f"{stored}, {said}")
        rule = ("the array keeps one stored plane in z_step, array[z] = file[z_first + z * z_step], for a label "
                "made on a copy of its raw that was scaled by z_step in z. Choose the z_step whose plane count is "
                f"the raw's: {_steps(n)}")
        if step is None:
            raise ValueError(f"{has}. {NAME} needs the param `z_step`: {rule}")
        if not _whole(step) or step < 1 or n % step:
            raise ValueError(f"{has}. z_step {step!r} is not a whole number that divides its {n} planes: {rule}")
        if not _whole(first) or not 0 <= first < step:
            raise ValueError(f"{has}. z_first {first!r} is not one of the {step} stored planes that lie under "
                             f"plane 0 of the array with z_step {step}: 0 to {step - 1} (0, the default, is the "
                             f"first of them; array[z] = file[z_first + z * {step}])")
        if "z" in voxel:        # the array's planes are z_step stored planes apart
            voxel["z"] *= step
    except Exception:
        tif.close()
        raise
    return _Array(tif, url, access, first, step, IDS if stored.kind == "f" else stored, voxel or None)
