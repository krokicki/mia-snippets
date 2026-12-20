"""A time-lapse kept as one single-page grey TIFF per frame, as one array with a t axis (tyx).

The files of one series are the members of a zip that a glob names (`<zip url>::<folder>/*.tif`), the files of an
HTTP directory index (`<dir url>/::<glob>`) or plain urls. Frame i is the file with the i-th lowest frame number,
and a file's frame number is a run of digits in its name: the one run in which the names of the series differ
(`0000.tif` .. `0033.tif`), read as a number, so `frame2` comes before `frame10`. `count` pins how many frames
there are, and `pair_urls` holds the array to the frame numbers of the array it pairs with.

`open_array` reads the listing and the first frame's file, no other. `read` takes the file of the frame it is
asked for: a deflated zip member whole, any other file by range (the rows asked for where the pixels are stored
raw, else the strips or tiles the region meets), and checks it against the first (one grey page, size, dtype).
"""
import re
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                   # names, runs or forms quoted in an error
DIGITS = re.compile(r"[0-9]+")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a frame number is read from: a zip member's name with its folders, or a plain file's path on its
    host."""
    container, member = _split(url)
    return member if member is not None else container[max(container.find("/", container.find("://") + 3), 0):]


def _some(items: list) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _n(n: int, what: str) -> str:
    return f"{n} {what}" + ("" if n == 1 else "s")


def _spans(numbers: list[int]) -> str:
    """Frame numbers as their runs of consecutive numbers, for an error: '0..12, 14'."""
    spans: list[list[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in spans]
    return ", ".join(shown[:SHOWN]) + (f", ... ({len(shown)} runs, up to {spans[-1][1]})" if len(shown) > SHOWN
                                       else "") or "-"


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _forms(names: list[str]) -> str:
    """How files are named, for an error: each name with its runs of digits written N, how many files have that
    form, and one of them."""
    forms: dict[str, list[str]] = {}
    for n in names:
        forms.setdefault(DIGITS.sub("N", n), []).append(n)
    shown = [f"{form!r} ({_n(len(v), 'file')}, e.g. {min(v)!r})"
             for form, v in sorted(forms.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more forms" if len(shown) > SHOWN else "")


def _expand(urls: object, io: IO, what: str) -> list[str]:
    """The files the urls stand for (`io.expand`), once each, without the macOS sidecars a glob also matches. A
    glob that matches nothing says how the files of its zip or directory are named."""
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{what} must be a list of urls (<zip url>::<member or glob>, <dir url>/::<glob>, or plain "
                         f"file urls), got {urls!r}")
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob:
                raise
            held = [n for n in io.list(container) if not n.endswith("/") and not _sidecar(n)]
            raise ValueError(f"{what}: {e}; {container} holds {_n(len(held), 'file')}, named (digits written N): "
                             f"{_forms(held)}") from None
        out.update(dict.fromkeys(u for u in found if not (glob and _sidecar(_name(u)))))
    if not out:
        raise ValueError(f"{what} match only macOS sidecar files (__MACOSX/, ._name), which are not images")
    return list(out)


def _frames(files: list[str], number: object, what: str, param: str) -> dict[int, str]:
    """{frame number: url} of the files of one series, in number order. The frame number of a file is one run of
    digits of its name, the same run in every file: the run `number` names (an index into the name's runs, 0 the
    first and -1 the last), else the one run in which the names differ. Names of several forms, names that differ
    in several runs, and two files of one number raise, saying what the names offer."""
    names = [_name(u) for u in files]
    form = DIGITS.sub("N", names[0])
    if any(DIGITS.sub("N", n) != form for n in names):
        raise ValueError(f"{what} are named in several ways (digits written N): {_forms(names)}. The frames of one "
                         "series are named alike but for their frame number: narrow the urls to one series (one "
                         "folder, one name form)")
    runs = [DIGITS.findall(n) for n in names]
    width = len(runs[0])
    if not width:
        raise ValueError(f"{what}: no digits in the name {names[0]!r}, so no frame number says which frame the "
                         "file is. This snippet orders frames by the number in their names")
    differ = [i for i in range(width) if len({int(r[i]) for r in runs}) > 1]
    offer = "; ".join(f"run {i} (or {i - width}): {_spans([int(r[i]) for r in runs])}" for i in range(width))
    if number is None:
        if len(differ) > 1:
            raise ValueError(f"{what}, named {form!r} (digits written N), differ in {len(differ)} runs of digits, so "
                             f"the names do not say which one counts the frames. Their runs hold: {offer}. Set "
                             f"params.{param} to the index of the run that is the frame number, or narrow the urls "
                             "to one series")
        index = differ[0] if differ else width - 1      # one file, or several of one number: the last run
    else:
        if isinstance(number, bool) or not isinstance(number, int) or not -width <= number < width:
            raise ValueError(f"params.{param} must be the index of the run of digits that is the frame number in "
                             f"the names {form!r} (digits written N), 0 the first and -1 the last, got {number!r}. "
                             f"Their runs hold: {offer}")
        index = number % width
    frames: dict[int, str] = {}
    for url, name, r in zip(files, names, runs):
        other = frames.setdefault(int(r[index]), url)
        if other != url:
            raise ValueError(f"{_name(other)!r} and {name!r} are both frame {int(r[index])} (run {index} of the "
                             f"digits of {form!r}); a frame is one file. The runs hold: {offer}. Narrow the urls to "
                             f"one series, or name the run that counts the frames in params.{param}")
    return dict(sorted(frames.items()))


class _Layout(NamedTuple):
    """What the one page of a frame's file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


def _raw_offset(page: tifffile.TiffPage) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, so that rows can be read by range."""
    if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    size = page.imagelength * page.imagewidth * np.dtype(page.dtype).itemsize
    if not offsets or len(offsets) != len(counts) or sum(counts) != size:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """The layout of a file that holds one grey image; any other file raises with what tifffile reads in it."""
    page = tif.pages[0]
    several = tif.pages.is_multipage        # the first two IFDs at most: a long stack is not walked
    series = tif.series[0]
    h, w = page.imagelength, page.imagewidth
    one = (not several and len(tif.series) == 1 and page.samplesperpixel == 1 and series.axes[-2:] == "YX"
           and tuple(series.shape)[-2:] == (h, w) and all(n == 1 for n in tuple(series.shape)[:-2]))
    if not one:
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if several else '1 page'} and {len(tif.series)} series; tifffile "
            f"reads series 0 ({series.kind}) as axes {series.axes!r} {tuple(series.shape)} and page 0 as "
            f"{page.axes!r} {tuple(page.shape)}. This snippet reads a series whose every file is ONE grey image "
            "(one page of one sample per pixel), a frame per file as tyx. A file that is a stack (a volume per "
            "time point, a whole movie) or a colour image is another snippet's")
    dtype = np.dtype(page.dtype).newbyteorder("=") if page.dtype is not None else None
    if dtype is None or int(page.photometric) != 1 or dtype.kind not in "uif":
        raise ValueError(f"{url}: one page of {page.dtype}, photometric {page.photometric!r}; this snippet reads "
                         "grey images of whole or real numbers whose 0 is black (MINISBLACK), as stored: a "
                         "palette's indices and an inverted grey scale are not that")
    return _Layout(h, w, dtype, _raw_offset(page))


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a grey page: only the strips or tiles that meet the box are read and
    decoded."""
    out = np.zeros((y1 - y0, x1 - x0), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, 1)
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
    return out


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size an ImageJ TIFF states (its unit, and pixels per unit in X/YResolution); None when the file
    does not say. A plain TIFF's resolution tags are a print resolution, and are not read."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    out, tags = {}, tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * NM[meta["unit"]]
    return out or None


class _Series:
    axes = "tyx"                # also for one frame
    # a file is one frame: a read costs the file of its frame, whole where it is a deflated zip member
    access = "plane"

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, tifffile.TiffFile, _Layout] | None = None    # the last file read, kept open
        self._first: _Layout | None = None
        tif, first = self._file(0)
        self._first = first
        self.voxel_size_nm = _voxel_size(tif)
        self.shape = (len(urls), first.height, first.width)
        self.dtype = first.dtype

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int) -> tuple[tifffile.TiffFile, _Layout]:
        """The file of frame k, opened and checked against the first frame's; it stays open until another frame
        is read."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        url = self._urls[k]
        try:
            try:
                tif = tifffile.TiffFile(self._io.open(url))
            except NeedsFetch:      # a deflated zip member, or a server without Range: the whole file, CRC-checked
                tif = tifffile.TiffFile(self._io.fetch(url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the frames' TIFF files "
                             "only") from None
        try:
            layout = _layout(tif, url)
            first = self._first
            if first is not None and (layout.height, layout.width, layout.dtype) != first[:3]:
                raise ValueError(f"{url} is {layout.offer()} and the first frame {self._urls[0]} is "
                                 f"{first.offer()}: the frames of one series have one size and dtype. Narrow the "
                                 "urls to the files of one series")
        except BaseException:
            tif.close()
            raise
        self._last = (k, tif, layout)
        return tif, layout

    def _rows(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of frame k."""
        tif, layout = self._file(k)
        if layout.offset is None:
            return _box(tif.pages[0], y0, y1, x0, x1)
        stored = layout.dtype.newbyteorder(tif.byteorder)
        row = layout.width * stored.itemsize
        fh = tif.filehandle
        fh.seek(layout.offset + y0 * row)
        buf = fh.read((y1 - y0) * row)      # whole rows: the transport reads in 1 MiB blocks, so columns save nothing
        if len(buf) != (y1 - y0) * row:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        return np.frombuffer(buf, stored).reshape(y1 - y0, layout.width)[:, x0:x1].astype(layout.dtype, copy=False)

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        ts, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(ts), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(ts.tolist()):
                out[i] = self._rows(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    count, gaps = p.get("count"), p.get("gaps")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of frames, a positive whole number, got {count!r}")
    if gaps not in (None, False, True):
        raise ValueError(f"params.gaps must be true or false, got {gaps!r}")
    if p.get("pair_urls") is None and p.get("pair_number") is not None:
        raise ValueError("params.pair_number names the frame number in the names of params.pair_urls, which is not "
                         "set")
    files = _expand(list(src.urls), io, "the binding's urls")
    frames = _frames(files, p.get("number"), f"the {_n(len(files), 'file')} the urls name", "number")
    numbers = list(frames)
    if count is not None and len(numbers) != count:
        raise ValueError(f"the urls name {_n(len(numbers), 'frame')} (frame numbers {_spans(numbers)}), not "
                         f"params.count {count}: the listing changed, or the binding is wrong")
    steps = {b - a for a, b in zip(numbers, numbers[1:])}
    if len(steps) > 1 and not gaps:
        step = min(steps)
        after = [a for a, b in zip(numbers, numbers[1:]) if b - a != step]
        raise ValueError(f"the {len(numbers)} frame numbers ({_spans(numbers)}) are not evenly spaced: their "
                         f"smallest step is {step}, but the frame after {_some(after)} lies further on, so a frame "
                         "is missing there and the frames on its two sides are not one interval apart. Narrow the "
                         "urls to a run without a gap, or set params.gaps true to present the frames there are, in "
                         "the order of their numbers")
    if p.get("pair_urls") is not None:
        # the frame numbers of the array this one pairs with, read from its file names as it reads them itself
        theirs = _expand(p["pair_urls"], io, "params.pair_urls")
        other = list(_frames(theirs, p.get("pair_number"), f"the {_n(len(theirs), 'file')} params.pair_urls name",
                             "pair_number"))
        if numbers != other:
            here, there = sorted(set(numbers) - set(other)), sorted(set(other) - set(numbers))
            raise ValueError(f"the {len(numbers)} frames of this array ({_spans(numbers)}) and the {len(other)} of "
                             f"params.pair_urls ({_spans(other)}) do not pair frame for frame: {len(here)} frame "
                             f"numbers only here ({_spans(here)}), {len(there)} only there ({_spans(there)}). Frame "
                             "i of the two arrays would not be the same frame. Narrow the urls of both arrays to "
                             "the frames both have")
    return _Series(io, list(frames.values()))
