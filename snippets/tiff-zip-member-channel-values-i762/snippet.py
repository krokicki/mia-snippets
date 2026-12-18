"""One TIFF stack (multi-page or single page) from a zip member (`<zip url>::<member>`) or a plain URL, read with
tifffile: one channel of it by index (`channel`), and optionally with the values that channel stores returned as
the class ids a map gives them (`values`).

Written for masks that store their classes as grey values with the background not at 0: a channel that holds
128 outside every object, 0 inside one and 255 on its outline is read with `values: {128: 0, 0: 1, 255: 2}` as
uint8 0 = outside, 1 = interior, 2 = outline. Every stored value has to be in the map: a read that meets another
one raises, and an empty map makes open count the channel's values and raise with them.

Only the rows a read asks for are decoded where the pages are stored in strips that decode one by one; a stored
zip member or a plain file is read by range, a deflated member is staged whole with `io.fetch` of the member.
"""
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-channel-values-i762"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "millimeter": 1e6}                      # ImageJ's escaped form
STRIPWISE = (1, 5, 8, 32946, 32773, 34925, 50000)   # none, LZW, deflate (both tags), PackBits, LZMA, zstd: a
#                                                     strip of these decodes without the rest of its page
TIFF_ENDINGS = (".tif", ".tiff")
NAMES_MAX = 60           # member names one error lists
VALUES_MAX = 40          # stored values one error lists
COUNT_PLANES = 64        # planes that open decodes to list a channel's values (`values: {}`)


class _Stack:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, channel: int | None,
                 values: dict | None):
        self.tif, self.access, self._url = tif, access, url
        self._lock = threading.Lock()                              # one seek and read of the file at a time
        s = tif.series[0]
        page = tuple(int(n) for n in s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{url}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        self._outer = tuple(int(n) for n in s.shape[:len(s.shape) - len(page)])    # dims that index pages
        self._page = page
        planes = int(np.prod(self._outer))
        if s.is_truncated and planes > 1:
            raise ValueError(f"{url}: series 0 has one page for its {planes} planes (shape {tuple(s.shape)}, axes "
                             f"{s.axes!r}; an ImageJ stack over 4 GiB), which this snippet does not read")
        _upright(s.keyframe, url)
        self._stored = np.dtype(s.dtype)
        self._ndim = len(s.shape)
        self._rps = _strip_rows(s.keyframe)                        # rows per strip, where strips decode alone
        kf = s.keyframe                                            # strips that are the rows' bytes as they are
        self._raw = bool(kf.compression == 1 and kf.predictor == 1 and kf.fillorder == 1
                         and kf.bitspersample == self._stored.itemsize * 8)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        shape = tuple(int(s.shape[i]) for i in self._keep)
        offers = f"{url} has tifffile axes {s.axes!r} {tuple(s.shape)}, {self._stored.name}"
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offers}, which do not map to czyx; set params.axes, one letter of czyx per "
                                 f"axis longer than 1 (and y, x): {len(shape)} letters for {shape}, c for the "
                                 "axis params.channel indexes")
        elif not isinstance(axes, str) or len(axes) != len(shape):
            raise ValueError(f"params.axes {axes!r} does not have one letter for each of the {len(shape)} axes "
                             f"{shape}: {offers}")
        elif set(axes) - set("czyx") or len(set(axes)) != len(axes):
            raise ValueError(f"params.axes {axes!r} must be letters of czyx, each at most once: {offers}")
        self._full_axes = axes
        if "c" in axes:
            nc = shape[axes.index("c")]
            reads = f"{offers}, read as {axes!r}: {nc} channels"
            if channel is None:
                raise ValueError(f"params.channel is missing: {reads}; give the 0-based index of the one to "
                                 f"return, 0 to {nc - 1}")
            if isinstance(channel, bool) or not isinstance(channel, int):
                raise ValueError(f"params.channel must be an integer, 0 to {nc - 1}, got {channel!r}: {reads}")
            if not 0 <= channel < nc:
                raise ValueError(f"params.channel {channel} is not one of the {nc} channels, 0 to {nc - 1}: "
                                 f"{reads}")
            self._what = f"channel {channel} of {url}"
        elif channel is not None:
            raise ValueError(f"params.channel {channel!r} is set, but {offers}, read as {axes!r}, which has no "
                             "channel axis. Leave it out, or name the axis that holds the channels c in "
                             "params.axes")
        else:
            self._what = url
        self._channel = channel
        c = axes.find("c")
        self.axes = axes.replace("c", "")       # check_array (run by the harness) checks the letters
        self.shape = shape if c < 0 else shape[:c] + shape[c + 1:]
        self.dtype = self._stored
        self._keys = self._ids = self._lut = self._listed = None
        self.voxel_size_nm = _voxel_size(tif, self.axes)
        if values is not None:
            self._set_values(values, offers)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def _set_values(self, values: dict, offers: str) -> None:
        """Checks params.values against the stored type and keeps it as sorted stored values and their ids. An
        empty map counts the values of the channel and raises with them."""
        if not isinstance(values, dict):
            raise ValueError(f"params.values must be a map from stored value to class id, e.g. "
                             f"{{128: 0, 0: 1, 255: 2}}, got {values!r}")
        if self._stored.kind not in "iub":
            raise ValueError(f"params.values is set, but {offers}: it maps the values of an integer file. "
                             "Leave it out")
        if not values:
            raise ValueError(self._listing())
        lo, hi = (0, 1) if self._stored.kind == "b" else (np.iinfo(self._stored).min, np.iinfo(self._stored).max)
        pairs: dict[int, int] = {}
        for key, cid in values.items():
            try:                                    # a binding that went through JSON has its keys as text
                stored = int(key) if isinstance(key, str) else key
            except ValueError:
                stored = None
            if isinstance(stored, bool) or not isinstance(stored, int):
                raise ValueError(f"params.values: the key {key!r} is not an integer stored value")
            if not lo <= stored <= hi:
                raise ValueError(f"params.values: {stored} is not a value {self._stored.name} holds ({lo} to "
                                 f"{hi}): {offers}")
            if stored in pairs:
                raise ValueError(f"params.values names the stored value {stored} twice")
            if isinstance(cid, bool) or not isinstance(cid, int) or not 0 <= cid <= np.iinfo(np.uint32).max:
                raise ValueError(f"params.values: the class id {cid!r} of stored value {stored} is not an "
                                 "integer from 0 (unlabelled) up")
            pairs[stored] = cid
        top = max(pairs.values())
        self.dtype = np.dtype("uint8" if top <= 0xFF else "uint16" if top <= 0xFFFF else "uint32")
        order = sorted(pairs)
        self._keys = np.array(order, np.uint8 if self._stored.kind == "b" else self._stored)
        self._ids = np.array([pairs[k] for k in order], self.dtype)
        if self._keys.dtype.kind == "u" and self._keys.dtype.itemsize <= 2:
            size = 1 << 8 * self._keys.dtype.itemsize
            self._lut, self._listed = np.zeros(size, self.dtype), np.zeros(size, bool)
            self._lut[self._keys], self._listed[self._keys] = self._ids, True

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        out = self._read_stored(region)
        if self._keys is None:
            return out
        if out.dtype.kind == "b":
            out = out.astype(np.uint8)
        if self._lut is not None:               # 8 and 16 unsigned bits: a table over every value of the type
            listed = self._listed[out]
            if listed.all():
                return self._lut[out]
            unlisted = out[~listed]
        else:
            at = np.searchsorted(self._keys, out)
            at[at == len(self._keys)] = 0
            listed = self._keys[at] == out
            if listed.all():
                return self._ids[at]
            unlisted = out[~listed]
        other, counts = np.unique(unlisted, return_counts=True)
        asked = ", ".join(f"{a} {_said(region[a])}" for a in self.axes if a in region) or "everything"
        raise ValueError(f"{self._what} stores values that params.values does not list, in the region read "
                         f"({asked}): {_counted(other, counts)}. It lists {self._keys.tolist()}. Give every "
                         "stored value a class id; `values: {}` makes open list what the channel stores")

    def _read_stored(self, region: dict[str, int | slice]) -> np.ndarray:
        """The region as the file stores it, the channel taken."""
        full: dict[str, int | slice] = dict(region)
        if self._channel is not None:
            full["c"] = self._channel
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self._full_axes):
            idx[i] = full.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        within = tuple(idx[n:])
        if np.size(keys) == 0:  # an empty run of planes: no page to read
            empty = np.broadcast_to(np.zeros((), self._stored), self._page)[within]
            return np.zeros(np.shape(keys) + empty.shape, self._stored)
        pages = [self._of_page(int(k), within) for k in np.ravel(keys)]
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)   # a new array, not a view of a page

    def _of_page(self, k: int, within: tuple[int | slice, ...]) -> np.ndarray:
        """Page k indexed by `within`. A grey page stored in strips that decode one by one is decoded from the
        first row asked for to the last; any other page (tiled, JPEG, several samples) whole by tifffile."""
        page = self.tif.series[0].pages[k]
        ny = self._page[0]
        if self._rps is not None and page is not None and _strips_of(page, ny, self._rps):
            sel = within[0]
            picked = range(ny)[sel] if isinstance(sel, slice) else [range(ny)[sel]]   # an int out of range raises
            if len(picked) == 0:
                return np.empty((0,) + self._page[1:], self._stored)[(slice(None),) + within[1:]]
            lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
            block = self._rows(page, k, lo, hi)
            if not isinstance(sel, slice):
                return block[0][within[1:]]
            return (block if picked.step == 1 else block[np.asarray(picked) - lo])[(slice(None),) + within[1:]]
        with self._lock:
            return self.tif.asarray(key=k, series=0).reshape(self._page)[within]

    def _rows(self, page: tifffile.TiffPage | tifffile.TiffFrame, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of a grey page from the strips that hold them: the rows' own bytes where the strips
        store them as they are, else each strip decoded by tifffile's decoder for the page."""
        ny, nx = self._page
        rps, row = self._rps, nx * self._stored.itemsize
        first, last = lo // rps, (hi - 1) // rps
        strips = range(first, last + 1)
        offsets = [int(o) for o in page.dataoffsets[first:last + 1]]
        counts = [int(c) for c in page.databytecounts[first:last + 1]]
        rows = [min(rps, ny - i * rps) for i in strips]
        if self._raw and all(c == n * row for c, n in zip(counts, rows)):
            spans = []
            for i, offset in zip(strips, offsets):
                a, b = max(lo, i * rps), min(hi, (i + 1) * rps)
                spans.append((offset + (a - i * rps) * row, (b - a) * row))
            data = b"".join(self._spans(spans, k))
            block = np.frombuffer(data, self._stored.newbyteorder(self.tif.byteorder)).reshape(hi - lo, nx)
            return block.astype(self._stored)       # native byte order, and not a view of the bytes read
        parts = []
        for i, n, offset, count, data in zip(strips, rows, offsets, counts,
                                             self._spans(list(zip(offsets, counts)), k)):
            segment = page.decode(data, i)[0]
            if segment is None or segment.size != n * nx:
                raise OSError(f"{self._url}: plane {k}, strip {i} ({count} bytes at offset {offset}) does not "
                              f"decode to its {n} rows of {nx} pixels")
            parts.append(np.asarray(segment).reshape(n, nx))
        block = np.concatenate(parts).astype(self._stored, copy=False)
        return block[lo - first * rps:hi - first * rps]

    def _spans(self, spans: list[tuple[int, int]], k: int) -> list[bytes]:
        """The bytes of each (offset, count); spans that follow each other in the file come in one read."""
        out: list[bytes] = []
        fh, i = self.tif.filehandle, 0
        with self._lock:
            while i < len(spans):
                j, end = i + 1, spans[i][0] + spans[i][1]
                while j < len(spans) and spans[j][0] == end:
                    end += spans[j][1]
                    j += 1
                fh.seek(spans[i][0])
                run = fh.read(end - spans[i][0])
                if len(run) != end - spans[i][0]:
                    raise OSError(f"{self._url}: plane {k}: {len(run)} of the {end - spans[i][0]} bytes at "
                                  f"offset {spans[i][0]} read; the file ends early")
                at = 0
                for _, count in spans[i:j]:
                    out.append(run[at:at + count])
                    at += count
                i = j
        return out

    def _listing(self) -> str:
        """The values the channel stores, counted on planes spread through it: what `values` is chosen from."""
        lead = [a for a in self.axes if a not in "yx"]
        spans = [self.shape[self.axes.index(a)] for a in lead]
        total = int(np.prod(spans))
        picks = sorted({int(round(i)) for i in np.linspace(0, total - 1, min(total, COUNT_PLANES))})
        pixels: dict[int, int] = {}
        on: dict[int, int] = {}
        alone: dict[int, int] = {}
        for p in picks:
            where = np.unravel_index(p, spans) if lead else ()
            plane = self._read_stored({a: int(i) for a, i in zip(lead, where)})
            found, counts = np.unique(plane, return_counts=True)
            for v, n in zip(found.tolist(), counts.tolist()):
                v = int(v)
                pixels[v] = pixels.get(v, 0) + n
                on[v] = on.get(v, 0) + 1
                if len(found) == 1:
                    alone[v] = alone.get(v, 0) + 1
        every = sum(pixels.values())
        lines = []
        for v in sorted(pixels)[:VALUES_MAX]:
            only = f", the only value on {alone[v]} of them" if v in alone else ""
            lines.append(f"\n  {v}: {pixels[v]} pixels ({100 * pixels[v] / every:.2f}%), on {on[v]} planes{only}")
        more = len(pixels) - VALUES_MAX
        if more > 0:
            lines.append(f"\n  ... and {more} more values, up to {max(pixels)}: so many are ids or intensities "
                         "rather than classes, which are read without params.values")
        read = "all of them" if len(picks) == total else f"{len(picks)} of them, evenly spaced"
        example = ", ".join(f"{v}: {i}" for i, v in enumerate(sorted(pixels, key=lambda v: -pixels[v])[:3]))
        return (f"params.values is empty. {self._what} ({self._stored.name}, {self.axes} {self.shape}) stores "
                f"these values on its {total} planes ({read} read):" + "".join(lines)
                + "\nGive every stored value a class id, 0 for what is unlabelled, written like "
                f"{{{example}}} (the ids there only number the values by their pixels; which value is which "
                "class is for the record and the counts above to say). A read that meets a value the map does "
                "not list raises")


def _said(sel: int | slice) -> str:
    return str(sel) if not isinstance(sel, slice) else f"{sel.start}:{sel.stop}" + (
        f":{sel.step}" if sel.step not in (None, 1) else "")


def _counted(values: np.ndarray, counts: np.ndarray) -> str:
    """`value (n pixels)` of each value, the first VALUES_MAX of them."""
    shown = ", ".join(f"{int(v)} ({int(n)} pixels)" for v, n in zip(values[:VALUES_MAX], counts[:VALUES_MAX]))
    more = len(values) - VALUES_MAX
    return shown + (f", ... and {more} more values" if more > 0 else "")


def _strip_rows(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page of the kind whose strips each decode alone to whole rows; None for any
    other page (tiled, several samples, a compression that needs the page's tables), which is decoded whole."""
    if (page.is_tiled or len(page.shape) != 2 or page.axes != "YX" or page.imagedepth != 1
            or page.samplesperpixel != 1 or int(page.compression) not in STRIPWISE):
        return None
    rps = min(int(page.rowsperstrip), int(page.imagelength))
    return rps if rps >= 1 else None


def _strips_of(page: tifffile.TiffPage | tifffile.TiffFrame, ny: int, rps: int) -> bool:
    """Whether this page has every one of the strips that `rps` rows per strip make of its `ny` rows."""
    offsets, counts = page.dataoffsets, page.databytecounts
    return len(offsets) == len(counts) == -(-ny // rps) and all(offsets) and all(counts)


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
    return _Stack(tif, access, url, src.params.get("axes"), src.params.get("channel"), src.params.get("values"))
