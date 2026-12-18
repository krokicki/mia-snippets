"""One TIFF (multi-page or single) from a zip member or a plain URL, read with tifffile; optionally one channel
of it (`channel`), only a run of its z planes (`z_first`, `z_last`), of its rows (`y_first`, `y_last`) and of its
columns (`x_first`, `x_last`), and its whole numbers in an unsigned integer dtype (`dtype`). A stack whose planes
are stored one after another behind a single IFD (ImageJ over 4 GiB) is read by byte offset.

As tiff-zip-member-i566, which it supersedes (the TIFF Orientation tag is applied, a Zeiss LSM names its channels
and says which it wants, one channel stored as its own strip and a one-IFD stack are read by offset), plus:

- `x_first`/`x_last`: a run of the picture's columns, as `y_first`/`y_last` is a run of its rows, so that a box
  of a large volume can be laid under labels that cover only that box;
- a read by offset takes the columns it is asked for, not only the rows: of a staged file each row is read from
  the first column asked for to the last, and of a file read by range the rows are cut to those columns before
  anything else is done with them.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
# the axes a binding may give a run of, as `<axis>_first`/`<axis>_last`
RUNS = {"z": "z planes", "y": "rows", "x": "columns"}
DTYPES = ("uint8", "uint16", "uint32")  # what `dtype` may name
# TIFF Orientation (tag 274): where the page's stored row 0 and column 0 lie in the picture
ORIENTATION = {1: "row 0 is the top, column 0 the left (the default)",
               2: "row 0 is the top, column 0 the right: columns are stored from right to left",
               3: "row 0 is the bottom, column 0 the right: rows are stored from the bottom up and columns from "
                  "right to left",
               4: "row 0 is the bottom, column 0 the left: rows are stored from the bottom up",
               5: "row 0 is the left side, column 0 the top: rows and columns are exchanged",
               6: "row 0 is the right side, column 0 the top: rows and columns are exchanged",
               7: "row 0 is the right side, column 0 the bottom: rows and columns are exchanged",
               8: "row 0 is the left side, column 0 the bottom: rows and columns are exchanged"}
MIRRORED = {2: "X", 3: "YX", 4: "Y"}    # tag value -> the page axes (tifffile letters) stored in reverse
ORIENTATIONS = ("file", "stored")       # what `orientation` may name


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, channel: int | None,
                 runs: dict[str, tuple[int | None, int | None]], dtype: str | None, all_channels: bool = False,
                 orientation: str = "file"):
        self.tif, self.access, self._url = tif, access, url
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"series shape {s.shape} does not end in its page shape {page}")
        # series dimension -> its size, for the page axes the file stores in reverse and the array turns round
        self._mirror: dict[int, int] = _mirrored(s, url) if orientation == "file" else {}
        self._stored = np.dtype(s.dtype)                           # the file's dtype
        if dtype is not None and self._stored.kind not in "biuf":
            raise ValueError(f"params.dtype {dtype} is set, but the file's dtype is {self._stored}; it converts "
                             "whole numbers held in an integer or a float dtype. Leave it out")
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if self._convert else self._stored
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])   # dims that index pages
        self._page = page
        planes = int(np.prod(self._outer))
        # truncated: one page for several planes, which follow page 0's data (ImageJ over 4 GiB); else a page each
        self._plane0: int | None = _plane0_offset(tif, planes) if s.is_truncated and planes > 1 else None
        self._ndim = len(s.shape)
        self._strips = _one_strip_per_sample(s.keyframe)   # each sample of a page an uncompressed strip of its own
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        full_shape = tuple(s.shape[i] for i in self._keep)
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"tifffile axes {s.axes!r} {tuple(s.shape)} do not map to czyx; "
                                 "set params.axes (with a reason in the binding)")
        if len(axes) != len(full_shape):
            raise ValueError(f"params.axes {axes!r} has {len(axes)} letters for {len(full_shape)} axes {full_shape}")
        self._full_axes = axes
        sizes = dict(zip(axes, full_shape))
        self._channel = channel
        offers = _lsm_channels(tif, sizes["c"]) if tif.is_lsm and "c" in sizes else None   # what an LSM says of them
        listed = "".join(f"\n  {line}" for line in offers or [])
        if channel is not None and all_channels:
            raise ValueError("params.channel and params.all_channels are both set; give one channel, or keep all")
        if (channel is not None or all_channels) and "c" not in axes:
            raise ValueError(f"params.{'channel' if channel is not None else 'all_channels'} is set, but tifffile "
                             f"axes {s.axes!r} {tuple(s.shape)} map to {axes!r}, which has no channel axis")
        if channel is not None:
            if not 0 <= channel < sizes["c"]:
                raise ValueError(f"params.channel {channel} out of range for {sizes['c']} channels"
                                 + (f"; the file's channels (0-based):{listed}" if offers else ""))
            del sizes["c"]
        elif offers and not all_channels:
            raise ValueError(
                f"{url}: a Zeiss LSM with {sizes['c']} channels, and params.channel is not set. Set params.channel "
                f"to the one the labels annotate or the record means (0-based; the array then has no c axis):"
                f"{listed}\nor set params.all_channels: true to keep the c axis: a crop then shows one channel, "
                "drawn at random, so only when every channel is a picture the labels fit")
        self._first: dict[str, int] = {}               # axis -> the file index of the array's index 0 on it
        for a, (first, last) in runs.items():
            if first is None and last is None:
                continue
            if a not in sizes:
                raise ValueError(f"params.{a}_first/{a}_last are set, but tifffile axes {s.axes!r} "
                                 f"{tuple(s.shape)} map to {axes!r}, which has no {a} axis")
            lo, hi = first or 0, sizes[a] - 1 if last is None else last
            if not 0 <= lo <= hi < sizes[a]:
                raise ValueError(f"params.{a}_first {lo} .. {a}_last {hi} is not a run of the file's "
                                 f"{sizes[a]} {RUNS[a]} (0-based, both ends included)")
            self._first[a], sizes[a] = lo, hi - lo + 1
        self.axes = "".join(sizes)      # check_array (run by the harness) checks letters and length
        self.shape = tuple(sizes.values())
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        full: dict[str, int | slice] = dict(region)
        for a, first in self._first.items():
            full[a] = _shift(a, full.get(a, slice(None)), first, self.shape[self.axes.index(a)])
        if self._channel is not None:
            full["c"] = self._channel
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self._full_axes):
            idx[i] = full.get(a, slice(None))
        for i, size in self._mirror.items():                       # the picture's rows or columns -> the stored
            idx[i] = _turned(idx[i], size)
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        if keys.size == 0:                                         # no plane: the shape the selection has, empty
            inner = np.broadcast_to(np.zeros((), self.dtype), self._page)[tuple(idx[n:])]
            return np.empty(np.shape(keys) + inner.shape, self.dtype)
        if self._plane0 is None:
            pages = [self._of_page(int(k), idx[n:]) for k in np.ravel(keys)]
        else:
            plane = int(np.prod(self._page)) * self._stored.itemsize
            pages = [self._rows(self._plane0 + int(k) * plane, self._page, int(k), idx[n], tuple(idx[n + 1:]))
                     for k in np.ravel(keys)]
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)

    def _of_page(self, k: int, sel: list[int | slice]) -> np.ndarray:
        """Page k indexed by `sel`. One sample of a page that stores each sample as an uncompressed strip of its
        own is read at that strip; every other page is decoded whole."""
        if self._strips and not isinstance(sel[0], slice):
            page, c = self.tif.series[0].pages[k], range(self._page[0])[sel[0]]   # an int out of range raises
            size = int(np.prod(self._page[1:])) * self._stored.itemsize
            if page is not None and len(page.dataoffsets) == self._page[0] and page.databytecounts[c] == size:
                return self._rows(int(page.dataoffsets[c]), self._page[1:], k, sel[1], tuple(sel[2:]))
        return self._whole(self.tif.asarray(key=k, series=0), k)[tuple(sel)]

    def _rows(self, start: int, shape: tuple[int, ...], k: int, sel: int | slice,
              rest: tuple[int | slice, ...]) -> np.ndarray:
        """A block of plane k that is stored as plain samples from file offset `start` and has `shape` (rows
        first, then columns), indexed by `sel` on its rows and by `rest` on its other axes, columns first. Only
        the rows from the first to the last asked for are read: of a staged file, where a seek costs nothing,
        each of them from the first column asked for to the last, else all of them in one read. The block is a
        plane of a stack stored behind one IFD, or one sample's strip."""
        lo, hi, rows = _span(sel, shape[0])
        c0, c1, cols = _span(rest[0], shape[1])
        if hi == lo or c1 == c0:
            return np.empty((hi - lo, c1 - c0) + shape[2:], self.dtype)[(rows, cols) + rest[1:]]
        column = int(np.prod(shape[2:])) * self._stored.itemsize      # the bytes of one column of one row
        row, width = shape[1] * column, (c1 - c0) * column
        stored = self._stored.newbyteorder(self.tif.byteorder)
        fh = self.tif.filehandle
        if self.access == "file" and width < row:
            data = bytearray((hi - lo) * width)
            with fh.lock:
                for i in range(hi - lo):
                    fh.seek(start + (lo + i) * row + c0 * column)
                    piece = fh.read(width)
                    if len(piece) != width:
                        raise OSError(f"plane {k}, row {lo + i}: {len(piece)} of {width} bytes read; the file "
                                      "ends early")
                    data[i * width:(i + 1) * width] = piece
            block = np.frombuffer(data, stored).reshape((hi - lo, c1 - c0) + shape[2:])
        else:
            with fh.lock:
                fh.seek(start + lo * row)
                data = fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise OSError(f"plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file ends early")
            block = np.frombuffer(data, stored).reshape((hi - lo,) + shape[1:])[:, c0:c1]
        block = self._whole(block.astype(self._stored, copy=False), k)   # native byte order, as tifffile's pages
        return block[(rows, cols) + rest[1:]]

    def _whole(self, a: np.ndarray, k: int) -> np.ndarray:
        """What was decoded of plane k (a page, or the rows and columns read by offset of a plane stored behind
        one IFD or of one sample's strip): as it is without params.dtype, else in that dtype, each value compared
        with its conversion. One that differs raises."""
        if not self._convert or a.dtype == self.dtype:
            return a
        if np.can_cast(a.dtype, self.dtype):        # e.g. uint8 as uint16: every value fits
            return a.astype(self.dtype)
        with np.errstate(invalid="ignore", over="ignore"):   # a NaN or a number outside the dtype fails the
            b = a.astype(self.dtype)                         # comparison, whatever the cast made of it
        if not np.array_equal(b, a):
            raise ValueError(f"{self._url}: plane {k}: {_why(a, self.dtype)}")
        return b


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """A selection on an axis of n rows or columns as the run `lo`..`hi` (hi excluded) of them that it lies in,
    and the same selection, in the same order, on that run. An empty slice gives an empty run; an int out of
    range raises IndexError."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1, 0
    r = range(n)[sel]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    # a step up starts at the run's first index and a step down at its last, which is where such a slice starts
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


def _mirrored(s: tifffile.TiffPageSeries, url: str) -> dict[int, int]:
    """The dimensions of series `s` that its pages store in reverse, each with its size, as the Orientation tag
    of its first page says: the rows for a page stored from the bottom up, the columns for one stored from right
    to left. Empty without the tag, with the default, or with a value TIFF does not define. Raises for a value
    that exchanges rows and columns."""
    tag = s.keyframe.tags.get("Orientation")
    try:
        value = int(tag.value) if tag is not None else 1
    except (TypeError, ValueError):
        value = 1
    if value in (5, 6, 7, 8):
        raise ValueError(
            f"{url}: the TIFF Orientation tag is {value} ({ORIENTATION[value]}). This snippet turns round rows and "
            "columns stored in reverse (values 2, 3, 4) and does not exchange them. Set params.orientation: stored "
            "to read the page as it is stored, row 0 first, only when its pair is stored the same way; "
            f"params.orientation is one of {ORIENTATIONS}")
    page, first = s.keyframe, len(s.shape) - len(s.keyframe.shape)
    if value not in MIRRORED:
        return {}
    if len(page.axes) != len(page.shape) or any(a not in page.axes for a in MIRRORED[value]):
        raise ValueError(f"{url}: the TIFF Orientation tag is {value} ({ORIENTATION[value]}), but the page's axes "
                         f"{page.axes!r} {tuple(page.shape)} do not say which those are; set params.orientation: "
                         "stored to read the page as it is stored, only when its pair is stored the same way")
    return {first + page.axes.index(a): int(page.shape[page.axes.index(a)]) for a in MIRRORED[value]}


def _turned(sel: int | slice, n: int) -> int | slice:
    """A selection on an axis of n rows or columns counted from the picture's top or left, as the same selection,
    in the same order, on the stored ones, which run the other way: index k is stored at n - 1 - k."""
    if not isinstance(sel, slice):
        return n - 1 - range(n)[sel]            # an int out of range raises
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0)
    stop = n - 1 - r[-1] - r.step
    return slice(n - 1 - r[0], stop if stop >= 0 else None, -r.step)


def _one_strip_per_sample(page: tifffile.TiffPage) -> bool:
    """Whether a page of this kind stores each sample (channel) apart, as plain uncompressed rows: TIFF planar
    configuration "separate", samples first. A page's own strips are looked at when it is read."""
    return (page.planarconfig == 2 and len(page.shape) == 3 and page.axes[0] == "S" and page.compression == 1
            and not page.is_tiled and page.fillorder == 1 and page.predictor == 1 and not page.is_subsampled
            and page.sampleformat != 5 and page.bitspersample in (8, 16, 32, 64))


def _text(v: object) -> str:
    """A string the file states, cut and without control characters: it goes into an error message."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(v))[:60].strip()


def _lsm_channels(tif: tifffile.TiffFile, n: int) -> list[str] | None:
    """One line per channel of a Zeiss LSM, in file order, from its CZ_LSMINFO block: the channel's name and
    display colour (ChannelColors) and, where the scan information has the track the name points at, that
    track's name, its lasers, and the channel's detector, filter, detection band and dye. None for fewer than
    two channels."""
    if n < 2:
        return None
    meta = tif.lsm_metadata or {}
    cc = meta.get("ChannelColors") or {}
    names, colours = list(cc.get("ColorNames") or []), list(cc.get("Colors") or [])
    tracks = [t for t in (meta.get("ScanInformation") or {}).get("Tracks") or [] if t.get("Acquire")]
    lines = []
    for i in range(n):
        name = _text(names[i]) if i < len(names) else ""
        line = f"{i}: {name or '(unnamed)'}"
        if i < len(colours) and len(colours[i]) >= 3:
            line += " (colour #%02X%02X%02X)" % tuple(int(v) & 255 for v in colours[i][:3])
        data, sep, t = name.rpartition("-T")        # "ChS1-T3": data channel ChS1 of the third acquired track
        if not sep:                                 # "ChS1": a scan of one track
            data, t = name, "1" if len(tracks) == 1 else ""
        track = tracks[int(t) - 1] if data and t.isdigit() and 0 < int(t) <= len(tracks) else {}
        det = [d for d in track.get("DetectionChannels") or [] if d.get("ChannelName") == data and d.get("Acquire")]
        if len(det) == 1:                           # the track has this channel: the name was read rightly
            d, said = det[0], [f"track {_text(track.get('Name'))!r}"]
            lasers = [f"{float(c['Wavelength']):.0f} nm" for c in track.get("IlluminationChannels") or []
                      if c.get("Wavelength") and c.get("Aquire", c.get("Acquire", 1))]   # "Aquire": Zeiss's key
            said += [f"laser {' + '.join(lasers)}"] if lasers else []
            said += [f"detector {_text(d['PointDetectorName'])}"] if d.get("PointDetectorName") else []
            said += [f"filter {_text(d['FilterName'])}"] if d.get("FilterName") else []
            lo, hi = d.get("SpiWavelengthStart") or 0, d.get("SpiWavelengthStop") or 0
            said += [f"detects {lo:.0f}-{hi:.0f} nm"] if 0 < lo < hi else []
            said += [f"dye {_text(d['DyeName'])}"] if d.get("DyeName") else []
            line += " - " + ", ".join(said)
        if data.startswith("ChD"):                  # Zeiss's name for the detector behind the condenser
            line += "; transmitted light (ChD is the transmitted-light detector), not fluorescence"
        lines.append(line)
    return lines


def _plane0_offset(tif: tifffile.TiffFile, planes: int) -> int:
    """The file offset of plane 0 of a truncated series: its `planes` planes are stored one after another
    behind the file's only page. Raises ValueError unless the page is plain contiguous samples and the file is
    long enough to hold every plane."""
    s = tif.series[0]
    page = s.keyframe
    what = f"series 0 has one page for its {planes} planes (shape {tuple(s.shape)}, axes {s.axes!r})"
    if s.dataoffset is None or not page.is_final:
        raise ValueError(f"{what}, and the page is not stored as plain contiguous samples: the planes after "
                         "the first cannot be found by offset")
    offset, size, end = int(s.dataoffset), tif.filehandle.size, int(s.dataoffset) + planes * page.nbytes
    if end > size:
        raise ValueError(f"{what}; at {page.nbytes} bytes a plane from offset {offset} they end at byte {end}, "
                         f"but the file has {size} bytes")
    return offset


def _why(a: np.ndarray, want: np.dtype) -> str:
    """Why the values of `a` are not whole numbers that `want` holds, and what the binding should do instead."""
    out = f"leave params.dtype out (the array then has the file's dtype, {a.dtype})"
    if a.dtype.kind == "f":
        finite = np.isfinite(a)
        if not finite.all():
            return (f"{a.size - int(finite.sum())} of its {a.size} {a.dtype} values are NaN or infinite, so they "
                    f"are not whole numbers stored as floats and params.dtype {want.name} would change them; {out}")
        part = a != np.trunc(a)
        if part.any():
            return (f"{int(part.sum())} of its {a.size} {a.dtype} values are not whole numbers (the first is "
                    f"{float(a[part][0])!r}; all run from {float(a.min())!r} to {float(a.max())!r}), so "
                    f"params.dtype {want.name} would change them; {out}")
    lo, hi = a.min().item(), a.max().item()
    fits = [d for d in DTYPES if lo >= 0 and hi <= np.iinfo(d).max]
    return (f"its {a.dtype} values are whole numbers from {lo:.0f} to {hi:.0f}, which params.dtype {want.name} "
            f"(0 to {np.iinfo(want).max}) does not hold; "
            + (f"of {', '.join(DTYPES)}, {fits[0]} is the smallest that holds them" if fits else
               f"none of {', '.join(DTYPES)} holds them, so {out}"))


def _shift(axis: str, sel: int | slice, first: int, n: int) -> int | slice:
    """A selection on the array's n planes, rows or columns as the same selection on the file's, whose index
    `first` is the array's index 0."""
    if not isinstance(sel, slice):
        k = int(sel) + n if int(sel) < 0 else int(sel)
        if not 0 <= k < n:
            raise IndexError(f"{axis} {sel} is out of range for {n} {RUNS[axis]}")
        return k + first
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0)
    stop = r.stop + first
    return slice(r.start + first, stop if stop >= 0 else None, r.step)   # a reversed slice down to file index 0


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize*, a Zeiss LSM's VoxelSize* (metres) or ImageJ unit/spacing + X/YResolution; None
    when the file doesn't say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_lsm:
        for a in "zyx":
            v = (tif.lsm_metadata or {}).get(f"VoxelSize{a.upper()}")
            if a in axes and v and v > 0:
                out[a] = float(v) * 1e9
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def _int(params: dict, name: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"params.{name} must be an integer, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"tiff-zip-member-box-i733 reads one file, got {len(src.urls)} urls")
    channel = _int(src.params, "channel")
    runs = {a: (_int(src.params, f"{a}_first"), _int(src.params, f"{a}_last")) for a in RUNS}
    dtype, all_channels = src.params.get("dtype"), src.params.get("all_channels", False)
    if not isinstance(all_channels, bool):
        raise ValueError(f"params.all_channels must be true or false, got {all_channels!r}")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {DTYPES}, got {dtype!r}")
    orientation = src.params.get("orientation", "file")
    if orientation not in ORIENTATIONS:
        raise ValueError(f"params.orientation must be one of {ORIENTATIONS}, got {orientation!r}: 'file' (the "
                         "default) presents the picture as the file's Orientation tag says it lies, 'stored' "
                         "presents the rows and columns in the order they are stored")
    try:
        tif, access = tifffile.TiffFile(io.open(src.urls[0])), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(src.urls[0])), "file"
    return _Tiff(tif, access, src.urls[0], src.params.get("axes"), channel, runs, dtype, all_channels, orientation)
