"""One TIFF stack (multi-page or single page) from a zip member (`<zip url>::<member>`) or a plain URL, read with
tifffile, with a chosen subset of its channel axis presented as the c axis (`channels`, a list of 0-based
indices, in the list's order).

Written for image stacks that carry their ground truth as one more channel: an ImageJ hyperstack ZCYX with four
channels, of which 0-2 are the stains and 3 is a hand-drawn mask, is read with `channels: [0, 1, 2]` as zcyx with
c = 3, so the mask is not served as a picture. The file's channels are never chosen by the snippet: without
`channels`, or with an index the file does not have, open raises with the file's axes, shape and channel count
and what the file says of each channel.

A stored zip member or a plain file is read by range, a deflated member is staged whole with `io.fetch` of the
member. Where a plane is stored as plain samples, only the rows a read asks for are read, and only of the
channels asked for.
"""
import itertools
import operator
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-channels-i838"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "millimeter": 1e6}                      # ImageJ's escaped form
TIFF_ENDINGS = (".tif", ".tiff")
NAMES_MAX = 60           # member names one error lists
CHANNELS_MAX = 64        # channels one error describes
TEXT_MAX = 60            # characters of a string the file states that an error quotes


class _Channels:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, channels: object):
        self.tif, self.access, self._url = tif, access, url
        self._lock = threading.Lock()                              # one seek and read of the file at a time
        s = tif.series[0]
        page = tuple(int(n) for n in s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{url}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        _upright(s.keyframe, url)
        self._series = tuple(int(n) for n in s.shape)
        self._outer = self._series[:len(self._series) - len(page)]    # the dims that index pages
        self._page = page
        self._stored = np.dtype(s.dtype)
        self.dtype = self._stored
        planes = int(np.prod(self._outer))
        self._plain = _plain(s.keyframe, self._stored)             # pages of this kind can be plain samples
        self._iy = s.keyframe.axes.index("Y") if self._plain else 0   # the page dim that holds the rows
        # truncated: one page for several planes, which follow page 0's data (ImageJ over 4 GiB); else a page each
        self._plane0: int | None = (_plane0_offset(tif, planes, url, self._plain)
                                    if s.is_truncated and planes > 1 else None)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, self._series)) if n > 1 or a in "YX"]
        shape = tuple(self._series[i] for i in self._keep)
        offers = f"{url} has tifffile axes {s.axes!r} {self._series}, {self._stored.name}"
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offers}, which do not map to czyx; set params.axes, one letter of czyx per "
                                 f"axis longer than 1 (and y, x): {len(shape)} letters for {shape}, c for the "
                                 "axis params.channels indexes")
        elif not isinstance(axes, str) or len(axes) != len(shape):
            raise ValueError(f"params.axes {axes!r} does not have one letter for each of the {len(shape)} axes "
                             f"{shape}: {offers}")
        elif set(axes) - set("czyx") or len(set(axes)) != len(axes):
            raise ValueError(f"params.axes {axes!r} must be letters of czyx, each at most once: {offers}")
        self._full_axes = axes
        if "c" not in axes:
            raise ValueError(
                f"{NAME} presents chosen channels of a file's channel axis, but {offers}, read as {axes!r}, "
                "which has no channel axis (an axis of length 1 is not kept). Read this file with a snippet that "
                "takes it as it is (tiff-zip-member-box-i733), or name the axis that holds the channels c in "
                "params.axes")
        self._cdim = self._keep[axes.index("c")]                   # the series dim that holds the channels
        nc = self._series[self._cdim]
        reads = f"{offers}, read as {axes!r}: {nc} channels"
        said = _channel_lines(tif, self._outer, self._cdim, nc, s.axes[self._cdim] == "C")
        ask = (f"give the 0-based indices of the channels that become the c axis, in that order, each of 0 to "
               f"{nc - 1} at most once, e.g. {list(range(min(nc, 3)))}. Which channel is which stain, and which "
               f"is a mask and not a picture, is the record's to say; the file says of each:{said}")
        if channels is None:
            raise ValueError(f"params.channels is missing: {reads}; {ask}")
        if (not isinstance(channels, (list, tuple)) or not channels
                or any(isinstance(c, bool) or not isinstance(c, int) for c in channels)):
            raise ValueError(f"params.channels must be a list of integers with at least one entry, got "
                             f"{channels!r}: {reads}; {ask}")
        wrong = [c for c in channels if not 0 <= c < nc]
        if wrong:
            raise ValueError(f"params.channels {list(channels)} names {wrong}, which the file does not have: "
                             f"{reads}; {ask}")
        if len(set(channels)) != len(channels):
            raise ValueError(f"params.channels {list(channels)} names a channel twice: {reads}; {ask}")
        self._channels = [int(c) for c in channels]
        self.axes = axes                # check_array (run by the harness) checks the letters
        self.shape = tuple(len(self._channels) if a == "c" else n for a, n in zip(axes, shape))
        self.voxel_size_nm = _voxel_size(tif, axes)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # per series dim: the file's indices that are asked for, in the order asked (a range, or the channels as a
        # list: the only list), and whether the dim is indexed by one number and so is not in the result
        picks: list[range | list[int]] = [range(1)] * len(self._series)     # dropped size-1 axes are index 0
        single = [True] * len(self._series)
        for i, a in zip(self._keep, self._full_axes):
            sel = region.get(a, slice(None))
            single[i] = not isinstance(sel, slice)
            if a == "c":                # the array's channel -> the file's
                picks[i] = self._channels[sel] if isinstance(sel, slice) else [
                    self._channels[range(len(self._channels))[operator.index(sel)]]]
            elif isinstance(sel, slice):
                picks[i] = range(self._series[i])[sel]
            else:                       # an int out of range raises IndexError
                at = range(self._series[i])[operator.index(sel)]
                picks[i] = range(at, at + 1)
        counts = [len(p) for p in picks]
        n = len(self._outer)
        out = np.empty([int(np.prod(counts[:n]))] + counts[n:], self.dtype)
        if out.size:
            grid = np.arange(int(np.prod(self._outer))).reshape(self._outer)
            keys = grid[np.ix_(*(np.asarray(p, np.intp) for p in picks[:n]))] if n else grid
            for j, k in enumerate(np.ravel(keys)):
                out[j] = self._of_page(int(k), picks[n:], counts[n:])
        return out.reshape([c for c, one in zip(counts, single) if not one])

    def _of_page(self, k: int, picks: list[range | list[int]], counts: list[int]) -> np.ndarray:
        """Plane k indexed by `picks`, one per page dim, every dim kept. A plane stored as plain samples is read
        from the first row asked for to the last (of each sample plane asked for, where the samples are stored
        apart); any other page (compressed, tiled, strips apart) is decoded whole by tifffile."""
        start = self._start(k)
        if start is None:
            with self._lock:
                whole = self.tif.asarray(key=k, series=0).reshape(self._page)
            return whole[tuple(_index(p, 0) for p in picks)]
        iy, item = self._iy, self._stored.itemsize
        stride = [int(np.prod(self._page[d + 1:])) * item for d in range(len(self._page))]   # bytes per index
        rows = picks[iy]
        lo, hi = min(rows), max(rows) + 1
        within = (_index(rows, lo),) + tuple(_index(p, 0) for p in picks[iy + 1:])
        stored = self._stored.newbyteorder(self.tif.byteorder)
        out = np.empty(counts, self._stored)
        places = itertools.product(*(range(c) for c in counts[:iy]))
        for place, lead in zip(places, itertools.product(*picks[:iy])):    # dims before the rows: sample planes
            at = start + sum(i * stride[d] for d, i in enumerate(lead)) + lo * stride[iy]
            size = (hi - lo) * stride[iy]
            fh = self.tif.filehandle
            with self._lock:
                fh.seek(at)
                data = fh.read(size)
            if len(data) != size:
                raise OSError(f"{self._url}: plane {k}: {len(data)} of the {size} bytes at offset {at} read; the "
                              "file ends early")
            block = np.frombuffer(data, stored).reshape((hi - lo,) + self._page[iy + 1:])
            out[place] = block[within]              # native byte order, and not a view of the bytes read
        return out

    def _start(self, k: int) -> int | None:
        """The file offset at which plane k lies as plain samples in the page's own order, or None when it is
        not stored so: a plane of a stack behind one IFD, or a page whose strips are uncompressed, follow each
        other and hold exactly the plane."""
        nbytes = int(np.prod(self._page)) * self._stored.itemsize
        if self._plane0 is not None:
            return self._plane0 + k * nbytes
        if not self._plain:
            return None
        page = self.tif.series[0].pages[k]
        if page is None:
            return None
        offsets, counts = page.dataoffsets, page.databytecounts
        if not offsets or len(offsets) != len(counts) or sum(int(c) for c in counts) != nbytes:
            return None
        if any(int(offsets[i]) + int(counts[i]) != int(offsets[i + 1]) for i in range(len(offsets) - 1)):
            return None
        return int(offsets[0]) if int(offsets[0]) > 0 else None


def _index(picked: range | list[int], lo: int) -> slice | np.ndarray:
    """Indices on an axis, as an index into a block of that axis that starts at the axis's index `lo`: a slice
    for a range (so that at most the channel list is a fancy index and every dim stays in its place)."""
    if not isinstance(picked, range):
        return np.asarray(picked, np.intp) - lo
    if len(picked) == 0:
        return slice(0, 0)
    stop = picked.stop - lo
    return slice(picked.start - lo, stop if stop >= 0 else None, picked.step)   # a step down ends at index 0


def _plain(page: tifffile.TiffPage, stored: np.dtype) -> bool:
    """Whether a page of this kind can hold its plane as plain samples: uncompressed strips of whole bytes, in
    the order of the page's shape, whose rows the page's axes name. A page's own strips are looked at when it
    is read."""
    return bool(page.compression == 1 and page.predictor == 1 and page.fillorder == 1 and not page.is_tiled
                and not page.is_subsampled and page.bitspersample == stored.itemsize * 8
                and len(page.axes) == len(page.shape) and "Y" in page.axes)


def _plane0_offset(tif: tifffile.TiffFile, planes: int, url: str, plain: bool) -> int:
    """The file offset of plane 0 of a truncated series: its `planes` planes are stored one after another
    behind the file's only page. Raises ValueError unless the page is plain contiguous samples and the file is
    long enough to hold every plane."""
    s = tif.series[0]
    page = s.keyframe
    what = f"{url}: series 0 has one page for its {planes} planes (shape {tuple(s.shape)}, axes {s.axes!r})"
    if s.dataoffset is None or not page.is_final or not plain:
        raise ValueError(f"{what}, and the page is not stored as plain contiguous samples: the planes after "
                         "the first cannot be found by offset")
    offset, size, end = int(s.dataoffset), tif.filehandle.size, int(s.dataoffset) + planes * page.nbytes
    if end > size:
        raise ValueError(f"{what}; at {page.nbytes} bytes a plane from offset {offset} they end at byte {end}, "
                         f"but the file has {size} bytes")
    return offset


def _text(v: object) -> str:
    """A string the file states, cut and without control characters: it goes into an error message."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(v))[:TEXT_MAX].strip()


def _channel_lines(tif: tifffile.TiffFile, outer: tuple[int, ...], cdim: int, nc: int, own: bool) -> str:
    """One line per channel, in file order, with what the file says of it: of an ImageJ stack the slice labels
    of the channel's planes and, where the channel axis is the file's own (`own`, not one params.axes names),
    its display range and the colour its lookup table ends in; of an OME-TIFF the channel's name. A file that
    says nothing of a channel gets `(the file says nothing of it)`."""
    said: list[list[str]] = [[] for _ in range(nc)]
    try:
        meta = tif.imagej_metadata if tif.is_imagej else None
    except Exception:           # metadata that does not parse says nothing
        meta = None
    meta = meta if isinstance(meta, dict) else {}
    labels, pages = meta.get("Labels"), int(np.prod(outer))
    if cdim < len(outer) and isinstance(labels, (list, tuple)) and len(labels) == pages:
        grid = np.arange(pages).reshape(outer)
        for c in range(nc):                             # the pages of channel c, first plane first
            mine = [_text(labels[int(k)]) for k in np.ravel(np.take(grid, c, axis=cdim))]
            have = [t for t in mine if t]
            if not have:
                said[c].append(f"no slice label on any of its {len(mine)} planes")
            else:
                first = f"slice label {mine[0]!r} on its first plane" if mine[0] else "no slice label on its " \
                    f"first plane, {have[0]!r} on a later one"
                said[c].append(f"{first} ({len(have)} of its {len(mine)} planes have one)")
    ranges = meta.get("Ranges") if own else None
    if isinstance(ranges, (list, tuple)) and len(ranges) == 2 * nc:
        for c in range(nc):
            said[c].append(f"display range {float(ranges[2 * c]):g} to {float(ranges[2 * c + 1]):g}")
    luts = meta.get("LUTs") if own else None
    if isinstance(luts, (list, tuple)) and len(luts) == nc:
        for c in range(nc):
            lut = np.asarray(luts[c])
            if lut.ndim == 2 and lut.shape[0] == 3 and lut.shape[1] > 0:
                said[c].append("lookup table up to colour #%02X%02X%02X" % tuple(int(v) & 255 for v in lut[:, -1]))
    if tif.is_ome and own:
        try:
            img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
            found = (img[0] if isinstance(img, list) else img)["Pixels"].get("Channel") or []
            found = found if isinstance(found, list) else [found]
            if len(found) == nc:
                for c, ch in enumerate(found):
                    if isinstance(ch, dict) and ch.get("Name"):
                        said[c].append(f"OME name {_text(ch['Name'])!r}")
        except Exception:       # OME-XML that does not parse says nothing
            pass
    lines = [f"\n  {c}: {'; '.join(said[c]) or '(the file says nothing of it)'}"
             for c in range(min(nc, CHANNELS_MAX))]
    return "".join(lines) + (f"\n  ... and {nc - CHANNELS_MAX} more" if nc > CHANNELS_MAX else "")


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
    return _Channels(tif, access, url, src.params.get("axes"), src.params.get("channels"))
