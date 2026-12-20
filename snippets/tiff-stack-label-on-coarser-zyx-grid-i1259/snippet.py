"""A TIFF stack of grey planes, an ImageJ stack stored behind one IFD (ImageJ's way past 4 GiB) included, from
a plain URL or a zip member, as it is or on the voxels it shares with a second stack.

One url, `urls: [<tiff>]`: the stack as it is, or one channel of an ImageJ hyperstack (`channel`).

Two urls, `urls: [<presented tiff>, <other tiff>]`: the two files are one field at two voxel sizes, the coarser
voxel a whole number k of the finer along z, y and x (k per axis from the two files' own ImageJ calibration).
Coarse voxel (r, y, x) lies on fine voxel (r * kz + z_shift, y * ky, x * kx). The array holds the first file's
voxels at those places, for every coarse plane r that has its fine plane and every y, x of the coarse file:

- the first file is the finer, a stack of label ids: array[z, y, x] = stored[(r0 + z) * kz + z_shift, y * ky,
  x * kx], one stored id, never a mixture of ids;
- the first file is the coarser, the raw of such a label: array[z, y, x] = stored[r0 + z, y, x], the stack cut
  to the planes its label covers (r0 the first coarse plane that has a fine plane).

So a label and its raw, each bound with the other as its second url and the same `z_shift`, have one shape. Of
the second file only the header is read. A plane is read by byte offset, only the rows a region asks for.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-stack-label-on-coarser-zyx-grid-i1259"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c"}   # tifffile letter of an axis that indexes planes -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
TOLERANCE = 0.01    # how far the ratio of two voxel sizes may lie from a whole number, as a part of that number
LISTED = 24         # the most z_shift choices an error spells out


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
        outer = tuple(int(n) for n in s.shape[:-2])                    # the dimensions that index planes
        keep = [i for i, n in enumerate(outer) if n > 1]               # size-1 ones are dropped
        letters = "".join(AXIS.get(s.axes[i], "?") for i in keep)
        if "?" in letters or len(set(letters)) != len(letters):
            raise ValueError(f"{self.said}: the axes before Y and X do not map to one z and one c "
                             f"({NAME} reads z stacks and ImageJ hyperstacks of channels and z planes)")
        self.outer_axes = letters                                      # e.g. "zc" for an ImageJ ZCYX hyperstack
        self.sizes = {a: outer[i] for a, i in zip(letters, keep)} | {"y": self.rows, "x": self.cols}
        planes = int(np.prod(outer))
        # the number of each plane in the file, indexed by the outer axes that are kept
        self.table = np.arange(planes).reshape(tuple(outer[i] for i in keep))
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
        self.voxel_nm = _voxel_nm(tif)
        self.said += " voxel z/y/x in nm " + " / ".join(
            f"{self.voxel_nm[a]:.6g}" if a in self.voxel_nm else "not stated" for a in "zyx")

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
    """A stack's planes, with one channel chosen or none to choose: the z planes `zs` of it (all when None), and
    of each every `ky`-th row and `kx`-th column, `yx` of them."""

    def __init__(self, stack: _Stack, channel: int | None, zs: np.ndarray | None, ky: int, kx: int,
                 yx: tuple[int, int], voxel: dict[str, float] | None):
        self._stack, self._channel, self._zs, self._ky, self._kx = stack, channel, zs, ky, kx
        table, outer = stack.table, stack.outer_axes
        if channel is not None:
            table, outer = np.take(table, channel, axis=outer.index("c")), outer.replace("c", "")
        if zs is not None:
            table = np.take(table, zs, axis=outer.index("z"))
        self._table = table                                            # plane numbers by the array's outer axes
        self.axes = outer + "yx"
        self.shape = tuple(int(n) for n in table.shape) + yx
        self.dtype, self.access, self.voxel_size_nm = stack.dtype, stack.access, voxel

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._stack.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        keys = self._table[tuple(sel[a] for a in self.axes[:-2])]
        ky, kx = self._ky, self._kx
        r0, r1, rows = _span(sel["y"], self.shape[-2])
        c0, c1, cols = _span(sel["x"], self.shape[-1])
        if keys.size == 0 or r1 == r0 or c1 == c0:      # nothing to read: the shape the selection has, empty
            cut = np.empty((r1 - r0, c1 - c0), self.dtype)[rows, cols]
            return np.empty(np.shape(keys) + cut.shape, self.dtype)
        planes = []
        for key in np.ravel(keys):
            # the stored rows from the first to the last the region takes; of them every ky-th, and of those
            # every kx-th column from the first to the last the region takes
            block = self._stack.read_rows(int(key), r0 * ky, (r1 - 1) * ky + 1)
            planes.append(np.array(block[::ky, c0 * kx:(c1 - 1) * kx + 1:kx][rows, cols]))   # a copy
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


def _voxel_nm(tif: tifffile.TiffFile) -> dict[str, float]:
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


def _channel(stack: _Stack, channel: int | None) -> None:
    """Raises unless `channel` fits the stack: set, and one of its channels, for a stack with a channel axis; not
    set for one without. The error lists the channels."""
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


def _whole(ratios: dict[str, float]) -> dict[str, int] | None:
    """The ratios as whole numbers of at least 1, when each lies within TOLERANCE of one; else None."""
    k = {a: round(r) for a, r in ratios.items()}
    return k if all(k[a] >= 1 and abs(r - k[a]) <= TOLERANCE * k[a] for a, r in ratios.items()) else None


def _steps(first: _Stack, second: _Stack, both: str) -> tuple[bool, dict[str, int]]:
    """Whether the first file is the finer of the two (or neither is), and how many voxels of the finer file a
    voxel of the coarser is long along z, y and x (z 1 for files without z), from the two files' own voxel
    sizes. Raises unless each is a whole number and the same file is the finer along every axis."""
    for a in "yx":
        if a not in first.voxel_nm or a not in second.voxel_nm:
            raise ValueError("one of the two files does not state its pixel size (an ImageJ unit of length with "
                             f"X/YResolution), so the step between their grids cannot be checked and {NAME} does "
                             f"not take it from the shapes alone:{both}")
    if ("z" in first.sizes) != ("z" in second.sizes):
        raise ValueError(f"one of the two files is a z stack and the other a single plane; {NAME} presents a "
                         f"stack on a stack's planes or a plane on a plane:{both}")
    axes = [a for a in "zyx" if a in first.voxel_nm and a in second.voxel_nm and a in first.sizes]
    ratios = {a: second.voxel_nm[a] / first.voxel_nm[a] for a in axes}
    k, first_finer = _whole(ratios), True
    if k is None:
        k, first_finer = _whole({a: 1 / r for a, r in ratios.items()}), False
    if k is None:
        raise ValueError("a voxel of the second file is " + ", ".join(f"{ratios[a]:.4f} ({a})" for a in axes)
                         + " voxels of the first long by the files' voxel sizes. That is not a whole number of "
                         f"at least 1 along every axis, nor one over a whole number along every axis. {NAME} "
                         "takes every k-th voxel of the finer file; it does not repeat or interpolate "
                         f"voxels:{both}")
    if "z" in first.sizes and "z" not in k:     # a stack that does not state its spacing: no step is known
        if first.sizes["z"] != second.sizes["z"]:
            raise ValueError(f"the files have {first.sizes['z']} and {second.sizes['z']} z planes and one of them "
                             "does not state its z spacing (ImageJ `spacing`), so the step between their planes "
                             f"cannot be checked and {NAME} does not take it from the plane counts:{both}")
        k["z"] = 1
    return first_finer, {"z": 1} | k


def _z_window(n_fine: int, n_grid: int, kz: int, shift: int) -> tuple[int, int]:
    """The coarse planes r0..r1 (r1 excluded) whose fine plane r * kz + shift is one of the fine file's."""
    return max(0, -(shift // kz)), min(n_grid, (n_fine - 1 - shift) // kz + 1)


def _z_choices(n_fine: int, n_grid: int, kz: int, fine: str, grid: str) -> str:
    """One line per z_shift at which one stack lies within the other, with what it keeps and drops."""
    extent = n_grid * kz
    shifts = list(range(min(0, n_fine - extent), max(0, n_fine - extent) + kz))
    lines = []
    for t in shifts if len(shifts) <= LISTED else shifts[:LISTED // 2] + [None] + shifts[-LISTED // 2:]:
        if t is None:
            lines.append(f"\n  ... (every whole number from {shifts[0]} to {shifts[-1]})")
            continue
        r0, r1 = _z_window(n_fine, n_grid, kz, t)
        lines.append(f"\n  z_shift {t}: {grid} planes {r0}..{r1 - 1} ({r1 - r0} of {n_grid}; {r0} dropped at the "
                     f"first end, {n_grid - r1} at the last) lie on {fine} planes {r0 * kz + t}, "
                     f"{(r0 + 1) * kz + t}, .. {(r1 - 1) * kz + t} of 0..{n_fine - 1}")
    return "".join(lines)


def _pair(first: _Stack, second: _Stack, channel: int | None, shift: int | None) -> _Array:
    """The first stack on the voxels it shares with the second (module docstring)."""
    both = f"\n  first url  {first.said}\n  second url {second.said}"
    first_finer, k = _steps(first, second, both)
    fine, grid = (first, second) if first_finer else (second, first)
    names = ("the first url's", "the second url's") if first_finer else ("the second url's", "the first url's")
    stepped = max(k.values()) > 1
    if first_finer and stepped and "c" in first.sizes:
        raise ValueError(f"the first url is the finer file and has a channel axis ({first.sizes['c']} channels). "
                         f"{NAME} steps over the voxels of a label stack of ids, never of a picture: put the "
                         f"label first to present it on the other file's grid, or the coarser file first to "
                         f"present that one on the planes its label covers:{both}")
    if first_finer and stepped and first.dtype.kind not in "biu":
        raise ValueError(f"the first url is the finer file, but its dtype is {first.dtype}, not an integer or "
                         f"boolean type of ids; {NAME} steps over the voxels of a label, never of a picture:{both}")
    _channel(first, channel)
    for a in "yx":
        n, m = fine.sizes[a], grid.sizes[a]
        if not n // k[a] <= m <= -(-n // k[a]):   # every coarse pixel has its fine pixel, and none is left over
            raise ValueError(f"the finer file's {n} {a} pixels at one in {k[a]} are {n // k[a]} to "
                             f"{-(-n // k[a])} pixels of the coarser, which has {m}: the two files do not cover "
                             f"the same field:{both}")
    voxel = {a: grid.voxel_nm[a] for a in "yx"}
    zs = None
    if "z" in first.sizes:
        n, m, kz = fine.sizes["z"], grid.sizes["z"], k["z"]
        said = (f"plane r of {names[1]} file ({m} planes) lies on plane r * {kz} + z_shift of {names[0]} "
                f"({n} planes)")
        choices = _z_choices(n, m, kz, names[0], names[1])
        if shift is None:
            if not n // kz <= m <= -(-n // kz):
                raise ValueError(f"the two files' z planes do not cover each other: {n} planes at one in {kz} "
                                 f"are {n // kz} to {-(-n // kz)} planes of the coarser file, which has {m}. No "
                                 "file states where the one stack starts in the other, so params.z_shift has to "
                                 f"say it, a whole number measured on the pixels of the two files: {said}. The "
                                 "array holds the planes that have their plane in the other file, and none is "
                                 f"made up for the rest. Where one stack lies within the other:{choices}{both}")
            shift = 0
        r0, r1 = _z_window(n, m, kz, shift)
        if r1 <= r0:
            raise ValueError(f"params.z_shift {shift} leaves no plane: {said}. Where one stack lies within the "
                             f"other:{choices}{both}")
        zs = np.arange(r0, r1) * kz + shift if first_finer else np.arange(r0, r1)
        z_nm = grid.voxel_nm.get("z") or (fine.voxel_nm.get("z") if kz == 1 else None)
        if z_nm:
            voxel["z"] = z_nm
    elif shift is not None:
        raise ValueError(f"params.z_shift {shift} is set, but the files have no z axis; leave it out:{both}")
    ky, kx = (k["y"], k["x"]) if first_finer else (1, 1)
    return _Array(first, channel, zs, ky, kx, (grid.sizes["y"], grid.sizes["x"]), voxel)


def _int(params: dict, name: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"params.{name} must be an integer, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    channel, shift = _int(src.params, "channel"), _int(src.params, "z_shift")
    if len(src.urls) == 2:
        second = _open(src.urls[1], io)     # header only; closed again
        try:
            first = _open(src.urls[0], io)
            try:
                return _pair(first, second, channel, shift)
            except Exception:
                first.tif.close()
                raise
        finally:
            second.tif.close()
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url (a stack as it is) or two (the stack to present, then the stack "
                         f"whose voxels it is presented on), got {len(src.urls)}")
    stack = _open(src.urls[0], io)
    try:
        if shift is not None:
            raise ValueError(f"params.z_shift {shift} is for two urls (where the one stack starts in the other); "
                             f"with one url the stack is presented as it is ({stack.said})")
        _channel(stack, channel)
    except Exception:
        stack.tif.close()
        raise
    axes = "".join(a for a in stack.outer_axes if a != "c") + "yx"
    voxel = {a: stack.voxel_nm[a] for a in "zyx" if a in axes and a in stack.voxel_nm} or None
    return _Array(stack, channel, None, 1, 1, (stack.rows, stack.cols), voxel)
