"""A TIFF stack of grey planes, an ImageJ stack stored behind one IFD (ImageJ's way past 4 GiB) included, from
a plain URL or a zip member, in one of two forms.

Stack form, `urls: [<tiff>]`: the stack as it is, or one channel of an ImageJ hyperstack (`channel`). A plane is
read by byte offset, only the rows a region asks for.

Grid form, `urls: [<label tiff>, <grid tiff>]`: the first file, a stack of label ids, on the y/x grid of the
second, whose pixels are a whole number k of the label's pixels wide (k from the two files' own pixel sizes).
Grid pixel (y, x) takes label pixel (y * k, x * k): one stored id, never a mixture of ids. Of the second file only
the header is read. Both files' pictures are taken to start at the same corner.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-stack-label-on-coarser-grid-i880"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c"}   # tifffile letter of an axis that indexes planes -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
TOLERANCE = 0.01    # how far the ratio of two pixel sizes may lie from a whole number, as a part of that number


class _Stack:
    """Series 0 of one TIFF as grey planes: what its header says, and a read of rows of one plane."""

    def __init__(self, tif: tifffile.TiffFile, access: str, url: str):
        self.tif, self.access, self.url = tif, access, url
        s = tif.series[0]
        page = s.keyframe
        self.said = f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} {s.dtype}"
        if page.axes != "YX" or tuple(s.shape[-2:]) != tuple(page.shape) or s.axes[-2:] != "YX":
            raise ValueError(f"{self.said}, pages {page.axes!r} {tuple(page.shape)}: {NAME} reads stacks whose "
                             "pages are grey planes (YX), not pages that hold samples (RGB) or anything else")
        self.dtype = np.dtype(s.dtype)
        self.rows, self.cols = (int(n) for n in page.shape)
        self._outer = tuple(int(n) for n in s.shape[:-2])              # the dimensions that index planes
        keep = [i for i, n in enumerate(self._outer) if n > 1]         # size-1 ones are dropped
        letters = "".join(AXIS.get(s.axes[i], "?") for i in keep)
        if "?" in letters or len(set(letters)) != len(letters):
            raise ValueError(f"{self.said}: the axes before Y and X do not map to one z and one c "
                             f"({NAME} reads z stacks and ImageJ hyperstacks of channels and z planes)")
        self._keep, self.outer_axes = keep, letters                    # e.g. "zc" for an ImageJ ZCYX hyperstack
        self.sizes = {a: self._outer[i] for a, i in zip(letters, keep)} | {"y": self.rows, "x": self.cols}
        planes = int(np.prod(self._outer))
        try:
            images = int((tif.imagej_metadata or {}).get("images") or 1) if tif.is_imagej else planes
        except (TypeError, ValueError):
            images = planes
        if images != planes:    # tifffile could not lay out what ImageJ's description states, and read less
            raise ValueError(f"{self.said}: ImageJ's description states images={images}, but tifffile finds "
                             f"{planes} plane(s) in {len(tif.pages)} page(s) of a file of {tif.filehandle.size} "
                             "bytes: the file is cut short, or is not laid out as ImageJ writes a stack")
        # truncated: one page for all planes, which follow page 0's data (ImageJ over 4 GiB); else a page each
        self._plane0: int | None = _plane0_offset(self, planes) if s.is_truncated and planes > 1 else None
        self.pixel_nm = _pixel_nm(tif)

    def keys(self, sel: dict[str, int | slice]) -> np.ndarray:
        """The numbers of the planes that `sel`, a selection per outer axis, takes, in the selection's shape."""
        idx: list[int | slice] = [0] * len(self._outer)
        for a, i in zip(self.outer_axes, self._keep):
            idx[i] = sel.get(a, slice(None))
        return np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx)]

    def read_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi (hi excluded) of plane k at their full width, in native byte order. Read as one byte range
        where the plane is stored as plain rows (a plane of a one-IFD stack, an uncompressed page of contiguous
        strips); any other page is decoded whole by tifffile and cut."""
        row = self.cols * self.dtype.itemsize
        if self._plane0 is not None:
            start: int | None = self._plane0 + k * self.rows * row
        else:
            start = _page_offset(self.tif.series[0].pages[k], self.rows * row)
        if start is None:
            return np.asarray(self.tif.asarray(key=k, series=0))[lo:hi]
        fh = self.tif.filehandle
        with fh.lock:
            fh.seek(start + lo * row)
            data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self.url}: plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file ends early")
        block = np.frombuffer(data, self.dtype.newbyteorder(self.tif.byteorder)).reshape(hi - lo, self.cols)
        return block.astype(self.dtype, copy=False)


class _Array:
    """A stack's planes, with one channel chosen or none to choose, every `step`-th row and column of them."""

    def __init__(self, stack: _Stack, channel: int | None, step: int, yx: tuple[int, int],
                 voxel: dict[str, float] | None):
        self._stack, self._channel, self._step = stack, channel, step
        outer = [a for a in stack.outer_axes if not (a == "c" and channel is not None)]
        self.axes = "".join(outer) + "yx"
        self.shape = tuple(stack.sizes[a] for a in outer) + yx
        self.dtype, self.access, self.voxel_size_nm = stack.dtype, stack.access, voxel

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._stack.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        if self._channel is not None:
            sel["c"] = self._channel
        keys = self._stack.keys(sel)
        k = self._step
        r0, r1, rows = _span(sel["y"], self.shape[-2])
        c0, c1, cols = _span(sel["x"], self.shape[-1])
        if keys.size == 0 or r1 == r0 or c1 == c0:      # nothing to read: the shape the selection has, empty
            cut = np.empty((r1 - r0, c1 - c0), self.dtype)[rows, cols]
            return np.empty(np.shape(keys) + cut.shape, self.dtype)
        planes = []
        for key in np.ravel(keys):
            # the stored rows from the first to the last the region takes; of them every k-th, and of those
            # every k-th column from the first to the last the region takes
            block = self._stack.read_rows(int(key), r0 * k, (r1 - 1) * k + 1)
            planes.append(np.array(block[::k, c0 * k:(c1 - 1) * k + 1:k][rows, cols]))   # a copy, not the rows read
        return np.stack(planes).reshape(np.shape(keys) + planes[0].shape)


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


def _plane0_offset(stack: _Stack, planes: int) -> int:
    """The file offset of plane 0 of a truncated series: its planes are stored one after another behind the
    file's only page. Raises ValueError unless the page is plain contiguous samples and the file is long enough
    to hold every plane."""
    s = stack.tif.series[0]
    page = s.keyframe
    what = f"{stack.said}: one page for {planes} planes"
    if s.dataoffset is None or not page.is_final:
        raise ValueError(f"{what}, and the page is not stored as plain contiguous samples: the planes after "
                         "the first cannot be found by offset")
    offset, size, end = int(s.dataoffset), stack.tif.filehandle.size, int(s.dataoffset) + planes * page.nbytes
    if end > size:
        raise ValueError(f"{what}; at {page.nbytes} bytes a plane from offset {offset} they end at byte {end}, "
                         f"but the file has {size} bytes")
    return offset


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


def _pixel_nm(tif: tifffile.TiffFile) -> dict[str, float]:
    """What an ImageJ TIFF says of its voxel, in nm per axis: `unit` with X/YResolution (pixels per unit) and
    `spacing`. Empty for any other file, and without a unit of length: a plain TIFF's resolution tags describe
    print size, not voxels."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    scale = NM.get(str((meta or {}).get("unit")))
    out: dict[str, float] = {}
    if scale is None:
        return out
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
    return out


def _text(v: object) -> str:
    """A string the file states, cut and without control characters: it goes into an error message."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(v))[:60].strip()


def _channels(stack: _Stack) -> list[str]:
    """One line per channel, in file order, with what an ImageJ hyperstack says of it: the colour its lookup
    table ends in, its display range and the label of its first plane. Only the index where the file says
    nothing."""
    n = stack.sizes["c"]
    meta = (stack.tif.imagej_metadata if stack.tif.is_imagej else None) or {}
    luts, ranges, labels = meta.get("LUTs"), meta.get("Ranges"), meta.get("Labels")
    lines = []
    for c in range(n):
        said = []
        try:
            if luts is not None and len(luts) == n:
                r, g, b = (int(v) & 255 for v in np.asarray(luts[c])[:3, -1])
                said.append("grey lookup table" if r == g == b else f"lookup table colour #{r:02X}{g:02X}{b:02X}")
            if ranges is not None and len(ranges) == 2 * n:
                said.append(f"display range {float(ranges[2 * c]):g} to {float(ranges[2 * c + 1]):g}")
            # ImageJ orders its planes channel first, so the first n labels are the channels' at the first z
            if labels is not None and len(labels) >= n and stack.outer_axes.endswith("c") and _text(labels[c]):
                said.append(f"first plane labelled {_text(labels[c])!r}")
        except (TypeError, ValueError, IndexError):
            pass                                    # metadata of another form: what was understood stays
        lines.append(f"{c}: {', '.join(said) if said else '(the file says nothing of it)'}")
    return lines


def _open(url: str, io: IO) -> _Stack:
    try:
        tif, access = tifffile.TiffFile(io.open(url)), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(url)), "file"
    try:
        return _Stack(tif, access, url)
    except Exception:
        tif.close()
        raise


def _voxel(nm: dict[str, float], axes: str) -> dict[str, float] | None:
    return {a: nm[a] for a in "zyx" if a in axes and a in nm} or None


def _factor(label: _Stack, grid: _Stack) -> int:
    """How many label pixels wide a grid pixel is, from the two files' own pixel sizes; raises unless that is one
    whole number for rows and columns and the grid's shape is the label's divided by it."""
    both = (f"\n  label (first url)  {label.said}, pixel size y/x in nm "
            f"{label.pixel_nm.get('y')} / {label.pixel_nm.get('x')}"
            f"\n  grid  (second url) {grid.said}, pixel size y/x in nm "
            f"{grid.pixel_nm.get('y')} / {grid.pixel_nm.get('x')}")
    if "c" in label.sizes:
        raise ValueError(f"the first url is the label and has a channel axis ({label.sizes['c']} channels); {NAME} "
                         f"takes a label stack of ids without channels first and the file with the grid second:{both}")
    if label.dtype.kind not in "biu":
        raise ValueError(f"the first url is the label, but its dtype is {label.dtype}, not an integer or boolean "
                         f"type of ids:{both}")
    ratios = []
    for a in "yx":
        if a not in label.pixel_nm or a not in grid.pixel_nm:
            raise ValueError("one of the two files does not state its pixel size (an ImageJ unit of length with "
                             f"X/YResolution), so the step between their grids cannot be checked and {NAME} does "
                             f"not take it from the shapes alone:{both}")
        ratios.append(grid.pixel_nm[a] / label.pixel_nm[a])
    k = round(ratios[0])
    if k < 1 or any(abs(r - k) > TOLERANCE * k for r in ratios):
        raise ValueError(f"a grid pixel is {ratios[0]:.4f} (y) and {ratios[1]:.4f} (x) label pixels wide by the "
                         f"files' pixel sizes, which is not one whole number of at least 1. {NAME} takes every "
                         "k-th pixel of a label that is finer than its grid; it does not repeat or interpolate "
                         f"pixels. If the urls are in the wrong order, put the label first:{both}")
    for a in "yx":
        n, m = label.sizes[a], grid.sizes[a]
        if not n // k <= m <= -(-n // k):     # every grid pixel has its label pixel, and none of the label is left
            raise ValueError(f"the label's {n} {a} pixels at one in {k} are {n // k} to {-(-n // k)} grid pixels, "
                             f"but the grid has {m}: the two files do not cover the same field:{both}")
    if "z" in grid.sizes and label.sizes.get("z", 1) != grid.sizes["z"]:
        raise ValueError(f"the label has {label.sizes.get('z', 1)} z planes and the grid {grid.sizes['z']}; {NAME} "
                         f"steps over rows and columns only:{both}")
    lz, gz = label.pixel_nm.get("z"), grid.pixel_nm.get("z")
    if "z" in grid.sizes and lz and gz and abs(lz - gz) > TOLERANCE * gz:
        raise ValueError(f"the label's z spacing is {lz} nm and the grid's {gz} nm; {NAME} steps over rows and "
                         f"columns only:{both}")
    return k


def open_array(src: Source, io: IO) -> Array:
    channel = src.params.get("channel")
    if channel is not None and (isinstance(channel, bool) or not isinstance(channel, int)):
        raise ValueError(f"params.channel must be an integer, got {channel!r}")
    if len(src.urls) == 2:
        if channel is not None:
            raise ValueError("params.channel is for one url (a stack as it is). With two urls the first is a "
                             "label stack without channels and of the second only the grid is read")
        grid = _open(src.urls[1], io)       # header only; closed again
        try:
            sizes, nm = dict(grid.sizes), dict(grid.pixel_nm)
            label = _open(src.urls[0], io)
            try:
                k = _factor(label, grid)
            except Exception:
                label.tif.close()
                raise
        finally:
            grid.tif.close()
        voxel = {a: nm[a] for a in "yx"} | ({"z": label.pixel_nm["z"]} if "z" in label.pixel_nm else {})
        return _Array(label, None, k, (sizes["y"], sizes["x"]), _voxel(voxel, label.outer_axes + "yx"))
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url (a stack as it is) or two (a label stack, then the file whose "
                         f"coarser y/x grid it is presented on), got {len(src.urls)}")
    stack = _open(src.urls[0], io)
    try:
        if "c" in stack.sizes:
            n = stack.sizes["c"]
            listed = "".join(f"\n  {line}" for line in _channels(stack))
            if channel is None:
                raise ValueError(f"{stack.said} has {n} channels and params.channel is not set. Set it to the one "
                                 f"the labels annotate (0-based; the array then has no c axis):{listed}")
            if not 0 <= channel < n:
                raise ValueError(f"params.channel {channel} is not one of the file's {n} channels "
                                 f"(0-based):{listed}\n  ({stack.said})")
        elif channel is not None:
            raise ValueError(f"params.channel {channel} is set, but the file has no channel axis ({stack.said}); "
                             "leave it out")
    except Exception:
        stack.tif.close()
        raise
    axes = "".join(a for a in stack.outer_axes if a != "c") + "yx"
    return _Array(stack, channel, 1, (stack.rows, stack.cols), _voxel(stack.pixel_nm, axes))
