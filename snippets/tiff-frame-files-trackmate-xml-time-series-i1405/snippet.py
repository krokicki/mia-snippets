"""One field of a time lapse kept as a TIFF file per frame and channel, as one array with a t axis, and the
TrackMate XML that tracks its cells, painted as instance ids on the same frames.

The urls decide what is read. Frame files alone (`<folder>/<name><number>.tif`, zip members chosen by glob or plain
urls) are the raw: `tyx`, or `tcyx` where `channels` names the series of files that are its channels. The frames
are in the order of the numbers their names end with, read as numbers; the numbers must run on without a gap and
be the same in every channel. The same urls and one `.xml` are the label, where the files are numbered from 0:
`tyx`, the spots of
`<SpotsInFrame frame="t">` of a TrackMate document painted on frame t, a spot with an outline as its filled
polygon and one without as a disc of its RADIUS (or one pixel), holding a number that follows the cell through
time. The document's `<ImageData>` must state the frames' count, rows and columns.

Where the files are on a host that is not one of the record's (a binding's urls are on the record's hosts), the
one url is the page of the record that lists the field and `files` names what the urls would: the page is read,
and it must name the field's folder.

`open_array` reads the listing, the header of the first frame file and, for a label, the document (and the page,
where `files` is set). A read of the raw reads the files of the one frame it names; a read of the label costs no
bytes.
"""
import math
import re
import xml.etree.ElementTree as ElementTree
from typing import Any, BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
WHOLE = re.compile(r"[0-9]+")
FRAME_FILE = re.compile(r"(?P<stem>.*?)(?P<n>[0-9]+)\.tiff?", re.IGNORECASE | re.DOTALL)
NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6}
IDS = ("cell", "track", "spot")
NO_OUTLINE = ("disc", "point")
SHOWN = 8                       # entries listed in an error at most
BLOCK = 1 << 20
CELLS = 1 << 22                 # rows x columns x edges tested at once while a polygon is filled
READS = ("this snippet reads a TrackMate XML of a 2D time lapse (<TrackMate> holding <Model> with <AllSpots>, one "
         "<SpotsInFrame frame=\"t\"> per frame of <Spot ID POSITION_X POSITION_Y RADIUS [ROI_N_POINTS]>[x0 y0 x1 y1 "
         "...]</Spot>, and <AllTracks> of <Track TRACK_ID> with <Edge SPOT_SOURCE_ID SPOT_TARGET_ID>; and "
         "<Settings><ImageData width height nslices nframes pixelwidth pixelheight .../>)")
PAGE = 1 << 21                  # bytes of a page read at most
URLS_ARE = ("The urls of a raw are the frame files of one field (<folder>/<name><number>.tif, as zip member globs "
            "or plain urls); those of a label are its raw's urls and the one TrackMate .xml of that field. Where "
            "those files are not on one of the record's hosts, params.files is that list and the binding's one url "
            "the page of the record that lists the field")
Index = int | slice
Region = dict[str, Index]


def _some(items: list) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Whole numbers as their runs of consecutive numbers, for an error: '0..384, 386'."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in runs]
    return (", ".join(shown[:SHOWN]) + (f", ... ({len(shown)} runs, up to {runs[-1][1]})" if len(shown) > SHOWN
                                        else "")) or "none"


def _number(text: str | None) -> float | None:
    """A plain finite number, or None."""
    if text is None or not NUMBER.fullmatch(text.strip()):
        return None
    value = float(text)
    return value if math.isfinite(value) else None


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _path(url: str) -> str:
    """What a file is called: a zip member's name with its folders, or a plain file's url without its query."""
    member = _split(url)[1]
    return member if member is not None else url.split("?", 1)[0].split("#", 1)[0]


def _junk(path: str) -> bool:
    """What macOS leaves in an archive beside the files: AppleDouble twins (`__MACOSX/.../._pc_0000.tif`), which
    are named like the file they describe and match its glob, and `.DS_Store`."""
    base = path.rsplit("/", 1)[-1]
    return path.startswith("__MACOSX/") or base.startswith("._") or base == ".DS_Store"


def _holds(container: str, io: IO) -> str:
    """What a zip or a directory index offers a glob, for an error: its files, runs of digits written N."""
    forms: dict[str, int] = {}
    for name in io.list(container):
        if not name.endswith("/") and not _junk(name):
            form = re.sub(r"[0-9]+", "N", name)
            forms[form] = forms.get(form, 0) + 1
    shown = [f"{form!r} ({n})" for form, n in sorted(forms.items(), key=lambda kv: (-kv[1], kv[0]))]
    return (f"{container} holds the files (digits written N, with their number): " + "; ".join(shown[:2 * SHOWN])
            + (f"; and {len(shown) - 2 * SHOWN} more forms" if len(shown) > 2 * SHOWN else ""))


def _plain(name: str) -> str:
    """A name as its letters and digits: 'FLD_12' and 'FLD12' are one name."""
    return re.sub(r"[^0-9a-z]", "", name.lower())


def _named(params: dict, urls: list[str]) -> tuple[list[str], str | None]:
    """(what names the field's files, the page that lists the field or None): the urls, or params.files with the
    one url being the page."""
    files = params.get("files")
    if files is None:
        return urls, None
    if not (isinstance(files, list) and files and all(isinstance(f, str) and "://" in f for f in files)):
        raise ValueError(f"params.files must be a list of urls, got {files!r}. It is what the urls would be if the "
                         "files were on one of the record's hosts: the frame files of one field (zip member globs "
                         "or plain urls) and, for a label, the field's one .xml")
    ends = [_path(u).rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower() for u in urls]
    if len(urls) != 1 or _split(urls[0])[1] is not None or ends[0] in ("tif", "tiff", "xml"):
        raise ValueError(f"params.files is set and the urls are {_some(urls)}: with files, the binding's one url is "
                         "the page of the record that lists the field (an HTML page, no zip member, no .tif or "
                         f".xml), and the frame files and the .xml are named in files only. {URLS_ARE}")
    return files, urls[0]


def _on_page(io: IO, page: str, chosen: list["_Series"]) -> None:
    """The page of the record lists the field that params.files names: a word of its text is the name of the
    folder the frame files are in, letters and digits compared (the page writes FLD_12, the folder is FLD12)."""
    fh = _open(io, page)[0]
    try:
        body = fh.read(PAGE + 1)
    finally:
        fh.close()
    if len(body) > PAGE or b"\0" in body:
        raise ValueError(f"{page} is {'more than ' + str(PAGE) + ' bytes' if len(body) > PAGE else 'not text'}: with "
                         "params.files the binding's url is the page of the record that lists the field, not a "
                         "data file")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>|<!--.*?-->", " ", body.decode("utf-8", "replace"))
    words = list(dict.fromkeys(re.findall(r"[0-9A-Za-z][0-9A-Za-z_\-]*", re.sub(r"(?s)<[^>]*>", " ", text))))
    plain = {_plain(w) for w in words}
    for s in chosen:
        field = s.folder.rsplit("/", 1)[-1]
        if _plain(field) in plain:
            continue
        letters = re.match(r"[a-z]*", _plain(field))[0]
        like = [w for w in words if re.fullmatch(re.escape(letters) + r"[0-9]+", _plain(w))] if letters else []
        like.sort(key=lambda w: int(_plain(w)[len(letters):]))
        raise ValueError(f"{page} does not list the field that params.files names: the frame files of "
                         f"{s.name + '<number>.tif'!r} are in the folder {field!r}, and no word of the page is that "
                         "name (letters and digits compared: FLD_12 is FLD12). "
                         + (f"The page names {_some(like)}" if like else "The page names nothing like it")
                         + ". With params.files the binding's url is the page of the record that lists the field: "
                         "bind the page of the field's cell line, or the files of a field it lists")


def _expand(urls: list[str], io: IO) -> list[str]:
    """The files the urls stand for, once each, without macOS's twins. A glob that matches nothing says what its
    zip or directory holds."""
    if not urls:
        raise ValueError(f"the binding names no url. {URLS_ARE}")
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in "*?[")
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob:
                raise
            raise ValueError(f"{e}; {_holds(container, io)}") from e
        kept = [u for u in found if not _junk(_path(u))]
        if not kept:
            raise ValueError(f"{url} names only files macOS left in the archive (__MACOSX/, ._name, .DS_Store); "
                             f"{_holds(container, io)}")
        out.update(dict.fromkeys(kept))
    return list(out)


class _Series:
    """The frame files of one channel: the files of one folder whose names differ only in the number they end
    with."""

    def __init__(self, folder: str, stem: str) -> None:
        self.folder, self.stem = folder, stem
        self.files: dict[int, str] = {}                 # frame number -> url

    @property
    def name(self) -> str:
        return f"{self.folder}/{self.stem}" if self.folder else self.stem

    def __str__(self) -> str:
        return f"{self.name + '<number>.tif'!r} ({len(self.files)} files, numbered {_runs(list(self.files))})"


def _series(files: list[str]) -> list[_Series]:
    """The frame files as their series, in the order of their names."""
    found: dict[tuple[str, str], _Series] = {}
    for url in files:
        path = _path(url)
        folder, _, base = path.rpartition("/")
        m = FRAME_FILE.fullmatch(base)
        if not m:
            raise ValueError(f"{url}: the name {base!r} does not end with a number before '.tif'. A frame file is "
                             "<name><number>.tif (pc_0007.tif), the number being the frame's place in the series: "
                             "narrow the urls to the frame files of one field")
        series = found.setdefault((folder, m["stem"]), _Series(folder, m["stem"]))
        other = series.files.setdefault(int(m["n"]), url)
        if other != url:
            raise ValueError(f"{other} and {url} both have the frame number {int(m['n'])} of the series "
                             f"{series.name + '<number>.tif'!r}; a frame is one file")
    return [found[key] for key in sorted(found)]


def _channels(series: list[_Series], wanted: object) -> tuple[list[_Series], bool]:
    """(the series that are the array's channels, in order; whether the array has a c axis)."""
    offer = (f"The urls name {len(series)} series of frame files: " + "; ".join(str(s) for s in series[:2 * SHOWN])
             + (f"; and {len(series) - 2 * SHOWN} more" if len(series) > 2 * SHOWN else ""))
    if wanted is None:
        if len(series) == 1:
            return series, False
        raise ValueError("params.channels is not set and the urls name the frame files of several series. Set "
                         "channels to a list with, for each channel of the c axis in order, a text found in the "
                         "name of exactly one series, e.g. ['Phase_contrast', 'Fluorescent_channel'] or ['pc_', "
                         f"'rfp_']; a label takes its raw's. {offer}")
    if not (isinstance(wanted, list) and wanted and all(isinstance(w, str) and w for w in wanted)):
        raise ValueError("params.channels must be a list of texts, each found in the name of exactly one series of "
                         f"frame files (its folders and the name before the number), got {wanted!r}. {offer}")
    chosen: list[_Series] = []
    for text in wanted:
        hits = [s for s in series if text in s.name]
        if len(hits) != 1 or hits[0] in chosen:
            what = ("is found in no series" if not hits else f"is found in {len(hits)} series" if len(hits) > 1
                    else "names a series that an earlier entry names")
            raise ValueError(f"params.channels {wanted!r}: {text!r} {what}; each entry is a text found in the name "
                             f"of exactly one series, and a series is one channel. {offer}")
        chosen.append(hits[0])
    return chosen, True


def _frames(chosen: list[_Series]) -> list[int]:
    """The frame numbers of the array, in order: those of every channel, which must be the same and run on
    without a gap."""
    first = sorted(chosen[0].files)
    for s in chosen:
        numbers = sorted(s.files)
        if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
            raise ValueError(f"the frame numbers of {s} do not run on without a gap: a frame is missing, and the "
                             "frames on its two sides are not one interval apart. This snippet presents a series "
                             "of consecutive frames only")
        if numbers != first:
            raise ValueError("the channels do not have the same frames: " + "; ".join(str(c) for c in chosen)
                             + ". A frame of the array is one file of every channel with the same number")
    return first


def _open(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(the file, whether it is read by range): by range where it can be (a plain url, a stored zip member), else
    staged whole (a deflated member, which cannot be read in part, or a server without Range)."""
    try:
        return io.open(url), True
    except NeedsFetch:
        return open(io.fetch(url), "rb"), False


def _tiff(fh: BinaryIO, url: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(fh, name=_path(url).rsplit("/", 1)[-1])
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF file ({e}); narrow the urls to the frame files") from None


def _page(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, np.dtype]:
    """The one grey page of a frame file and the dtype of its samples (native byte order); anything else raises,
    saying what the file holds."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads one image per file, a frame of "
                         "one channel (a file of several pages is a stack or a movie by itself)")
    page = tif.pages[0]
    if page.dtype is None or page.axes != "YX":
        raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype} "
                         "(samples per pixel, e.g. RGB, or an unknown sample format); this snippet reads grey "
                         "pages, one channel per file")
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF: its stored values are indices into a colour "
                         "table, which this snippet does not read")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if dtype.kind not in "uif":
        raise ValueError(f"{where}: samples of dtype {dtype} are not read by this snippet (integers and floats are)")
    return page, dtype


def _rows_at(page: tifffile.TiffPage) -> int | None:
    """The file offset of row 0 of a page whose rows lie in the file as they are, one after another: uncompressed
    whole-byte samples, no predictor, strips in order with no gap. None for any other page."""
    if not page.is_final or page.dtype is None:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != page.shape[0] * page.shape[1] * page.dtype.itemsize:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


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
    return out if len(out) == 2 else None


def _picks(region: Region, axes: str, shape: tuple[int, ...]) -> list[range | int]:
    """What a region selects along each axis, as numpy would: a range for a slice, the index for an index (one
    out of range is an IndexError)."""
    unknown = set(region) - set(axes)
    if unknown:
        raise ValueError(f"the region names the axes {sorted(unknown)}, and the array has {axes!r}")
    return [range(n)[region.get(a, slice(None))] for a, n in zip(axes, shape)]


class _Raw:
    """The frame files as one array, `urls[t][c]` being the file of frame t and channel c."""
    access: str = "plane"       # a file is one channel of one frame

    def __init__(self, io: IO, urls: list[list[str]], has_c: bool) -> None:
        self._io, self._urls = io, urls
        self._rows: dict[str, tuple[int, str]] = {}     # url -> (offset of row 0, byte order), files read by rows
        self._kept: tuple[int, dict[int, np.ndarray]] = (-1, {})    # the files decoded whole, of one frame
        self._first = urls[0][0]
        fh, ranged = _open(io, self._first)
        try:
            with _tiff(fh, self._first) as tif:
                page, self.dtype = _page(tif, self._first)
                self._plane = (int(page.shape[0]), int(page.shape[1]))
                self.voxel_size_nm: dict[str, float] | None = _voxel_size(tif)
                self._note(self._first, page, tif, ranged)
        finally:
            fh.close()
        self.axes: str = "tcyx" if has_c else "tyx"
        self.shape: tuple[int, ...] = (len(urls),) + ((len(urls[0]),) if has_c else ()) + self._plane

    def _note(self, url: str, page: tifffile.TiffPage, tif: tifffile.TiffFile, ranged: bool) -> None:
        """Remember where the rows of a file read by range lie, so that its header is read once."""
        at = _rows_at(page) if ranged else None
        if at is not None:
            self._rows[url] = (at, tif.byteorder)

    def _checked(self, fh: BinaryIO, url: str, ranged: bool) -> np.ndarray | None:
        """Read the header of a file not seen before and hold it to the first file's page. A file whose rows can
        be read by range is noted and None returned; any other is decoded whole and returned."""
        with _tiff(fh, url) as tif:
            page, stored = _page(tif, url)
            if (int(page.shape[0]), int(page.shape[1])) != self._plane or stored != self.dtype:
                raise ValueError(f"{url} is {page.shape[0]} x {page.shape[1]} (rows x columns) of {stored}, but the "
                                 f"array is {self._plane[0]} x {self._plane[1]} of {self.dtype}, as its first file "
                                 f"{self._first} is; the frames of one array have one size and dtype")
            self._note(url, page, tif, ranged)
            if url in self._rows:
                return None
            a = np.asarray(page.asarray())
        if a.shape != self._plane:
            raise ValueError(f"{url} decodes to shape {a.shape}, not the {self._plane} of its header")
        return a.astype(self.dtype, copy=False)

    def _file(self, t: int, c: int, rows: range, cols: range) -> np.ndarray:
        """The rows and columns asked for of the file of frame t and channel c."""
        if self._kept[0] == t and c in self._kept[1]:
            return self._kept[1][c][np.ix_(rows, cols)]
        url = self._urls[t][c]
        fh, ranged = _open(self._io, url)
        try:
            if url not in self._rows:
                a = self._checked(fh, url, ranged)
                if a is not None:               # decoded whole: kept while the reads stay on this frame
                    if self._kept[0] != t:
                        self._kept = (t, {})
                    self._kept[1][c] = a
                    return a[np.ix_(rows, cols)]
            at, byteorder = self._rows[url]     # only the rows asked for are fetched
            if not (len(rows) and len(cols)):
                return np.empty((len(rows), len(cols)), self.dtype)
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1])
            in_file = self.dtype.newbyteorder(byteorder)
            width = self._plane[1]
            fh.seek(at + lo * width * in_file.itemsize)
            data = fh.read((hi - lo + 1) * width * in_file.itemsize)
            if len(data) != (hi - lo + 1) * width * in_file.itemsize:
                raise OSError(f"{url}: rows {lo}..{hi} read back as {len(data)} bytes")
            block = np.frombuffer(data, in_file).reshape(hi - lo + 1, width)
            return block[np.ix_(np.asarray(rows) - lo, cols)].astype(self.dtype, copy=False)
        finally:
            fh.close()

    def read(self, region: Region) -> np.ndarray:
        picks = _picks(region, self.axes, self.shape)
        shape = tuple(len(p) for p in picks if isinstance(p, range))
        ts, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in (picks[0], picks[-2], picks[-1]))
        cs = picks[1] if "c" in self.axes else 0
        cs = cs if isinstance(cs, range) else range(cs, cs + 1)
        out = np.empty((len(ts), len(cs), len(rows), len(cols)), self.dtype)
        for i, t in enumerate(ts):
            for j, c in enumerate(cs):
                out[i, j] = self._file(t, c, rows, cols)
        return out.reshape(shape)


class _Document:
    """What one TrackMate XML says, gathered as the parser passes: of every spot its frame, position, RADIUS,
    VISIBILITY and outline, the edges of every track, the Model's units and the ImageData element."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.path: list[str] = []
        self.children: dict[str, int] = {}              # the root's elements, for the error of another document
        self.model: dict[str, str] | None = None
        self.image: dict[str, str] | None = None
        self.frames: dict[int, list[int]] = {}          # frame -> the IDs of its spots, in document order
        self.frame_of: dict[int, int] = {}              # spot ID -> frame
        self.spots: dict[int, tuple[float, float, float | None, np.ndarray | None]] = {}    # ID -> x, y, RADIUS,
        self.hidden: set[int] = set()                   # the spots with VISIBILITY 0           # outline (n, 2)
        self.edges: list[tuple[int, int]] = []
        self.track_of: dict[int, int] = {}              # spot ID -> TRACK_ID, from the edges
        self.tracks: set[int] = set()
        self._frame: int | None = None
        self._track: int | None = None
        self._spot: dict[str, str] | None = None
        self._text: list[str] = []

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        # called where the declaration starts, before any entity it declares is read
        raise ValueError(f"{self.url}: the document declares a DOCTYPE, which a TrackMate file does not; it is not "
                         "parsed")

    def _whole(self, attrib: dict[str, str], key: str, tag: str) -> int:
        text = attrib.get(key, "").strip()
        if not WHOLE.fullmatch(text):
            raise ValueError(f"{self.url}: a <{tag}> has {key} {text[:40]!r}, which is not a whole number; {READS}")
        return int(text)

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self.path.append(tag)
        depth = len(self.path)
        if depth == 1 and tag != "TrackMate":
            raise ValueError(f"{self.url}: the root element is <{tag}>; {READS}")
        if depth == 2:
            self.children[tag] = self.children.get(tag, 0) + 1
            if tag == "Model":
                self.model = dict(attrib)
        elif self.path == ["TrackMate", "Settings", "ImageData"]:
            self.image = dict(attrib)
        elif self.path[:2] != ["TrackMate", "Model"]:
            return
        elif self.path[2:] == ["AllSpots", "SpotsInFrame"]:
            self._frame = self._whole(attrib, "frame", tag)
            if self._frame in self.frames:
                raise ValueError(f"{self.url}: two <SpotsInFrame> have the frame {self._frame}; {READS}")
            self.frames[self._frame] = []
        elif self.path[2:] == ["AllSpots", "SpotsInFrame", "Spot"] and self._frame is not None:
            self._spot, self._text = attrib, []
        elif self.path[2:] == ["AllTracks", "Track"]:
            self._track = self._whole(attrib, "TRACK_ID", tag)
            if self._track in self.tracks:
                raise ValueError(f"{self.url}: two <Track> have the TRACK_ID {self._track}; {READS}")
            self.tracks.add(self._track)
        elif self.path[2:] == ["AllTracks", "Track", "Edge"] and self._track is not None:
            ends = (self._whole(attrib, "SPOT_SOURCE_ID", tag), self._whole(attrib, "SPOT_TARGET_ID", tag))
            for ident in ends:
                if self.track_of.setdefault(ident, self._track) != self._track:
                    raise ValueError(f"{self.url}: the spot {ident} is on an edge of track {self.track_of[ident]} "
                                     f"and of track {self._track}; a spot is of one track")
            self.edges.append(ends)

    def _add(self, a: dict[str, str], text: str) -> None:
        """One <Spot>, checked and kept."""
        frame = self._frame if self._frame is not None else -1
        ident = self._whole(a, "ID", "Spot")
        if ident in self.frame_of:
            raise ValueError(f"{self.url}: two <Spot> have the ID {ident} (in the frames {self.frame_of[ident]} and "
                             f"{frame}); an ID names one spot")
        x, y = _number(a.get("POSITION_X")), _number(a.get("POSITION_Y"))
        if a.get("FRAME", str(frame)).strip() != str(frame) or x is None or y is None:
            raise ValueError(f"{self.url}: <Spot ID=\"{ident}\"> in <SpotsInFrame frame=\"{frame}\"> has FRAME "
                             f"{a.get('FRAME')!r}, POSITION_X {str(a.get('POSITION_X'))[:40]!r} and POSITION_Y "
                             f"{str(a.get('POSITION_Y'))[:40]!r}; a spot has its frame's number and plain numbers")
        outline = None
        stated, words = a.get("ROI_N_POINTS"), text.split()
        if stated is not None or words:
            if (stated is None or not WHOLE.fullmatch(stated.strip()) or int(stated) * 2 != len(words)
                    or len(words) < 6 or not all(NUMBER.fullmatch(w) for w in words)):
                raise ValueError(f"{self.url}: <Spot ID=\"{ident}\"> of frame {frame} has ROI_N_POINTS {stated!r} "
                                 f"and {len(words)} words of text ({' '.join(words)[:60]!r}); an outline is "
                                 "ROI_N_POINTS pairs 'x y' of plain numbers, three at least, and a spot without "
                                 "an outline has neither the attribute nor text")
            outline = np.array([float(w) for w in words], np.float64).reshape(-1, 2)
        self.frames[frame].append(ident)
        self.frame_of[ident] = frame
        self.spots[ident] = (x, y, _number(a.get("RADIUS")), outline)
        if a.get("VISIBILITY", "1").strip() == "0":
            self.hidden.add(ident)

    def end(self, tag: str) -> None:
        if self._spot is not None and tag == "Spot":
            self._add(self._spot, "".join(self._text))
            self._spot = None
        elif tag == "SpotsInFrame":
            self._frame = None
        elif tag == "Track":
            self._track = None
        self.path.pop()

    def data(self, text: str) -> None:
        if self._spot is not None:
            self._text.append(text)

    def close(self) -> None:
        pass


def _document(io: IO, url: str) -> _Document:
    """The TrackMate XML, parsed as a stream."""
    doc = _Document(url)
    parser = ElementTree.XMLParser(target=doc)
    fh = _open(io, url)[0]
    try:
        for block in iter(lambda: fh.read(BLOCK), b""):
            parser.feed(block)
        parser.close()
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}); {READS}") from None
    finally:
        fh.close()
    if doc.model is None or doc.image is None or not doc.frames:
        found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(doc.children.items())[:2 * SHOWN]) or "no elements"
        raise ValueError(f"{url}: the root <TrackMate> holds {found}, with{'' if doc.image else 'out'} a "
                         f"<Settings><ImageData> and {len(doc.frames)} <SpotsInFrame> in <Model><AllSpots>; {READS}")
    return doc


def _grid(doc: _Document) -> tuple[int, int, int, float, float]:
    """(frames, rows, columns, pixelwidth, pixelheight) from the document's ImageData."""
    image = doc.image or {}
    whole = {key: image.get(key, "").strip() for key in ("nframes", "height", "width", "nslices")}
    size = {key: _number(image.get(key)) for key in ("pixelwidth", "pixelheight")}
    if (not all(WHOLE.fullmatch(v) and int(v) > 0 for v in whole.values())
            or not all(v is not None and v > 0 for v in size.values())):
        raise ValueError(f"{doc.url}: <ImageData> is {str(image)[:300]}; it must give nframes, height, width and "
                         "nslices as whole numbers above 0 and pixelwidth and pixelheight as numbers above 0")
    if int(whole["nslices"]) != 1:
        raise ValueError(f"{doc.url}: <ImageData nslices=\"{whole['nslices']}\">: the document was made on a "
                         "z-stack, where a TrackMate spot is a sphere. This snippet paints the spots of a 2D time "
                         "lapse (nslices 1)")
    return (int(whole["nframes"]), int(whole["height"]), int(whole["width"]),
            float(size["pixelwidth"] or 0), float(size["pixelheight"] or 0))


def _numbers(doc: _Document, ids: str) -> tuple[dict[int, int], int]:
    """({spot ID: the number it is painted with}, the highest number the document can give), by params.ids."""
    top = max(doc.spots) + 1
    if ids == "spot":
        return {i: i + 1 for i in doc.spots}, top
    stray = sorted({i for edge in doc.edges for i in edge} - set(doc.spots))
    if stray:
        raise ValueError(f"{doc.url}: {len(stray)} spots on the edges of <AllTracks> are not in <AllSpots> "
                         f"({_some(stray)}); the tracks are not of these spots")
    if ids == "track":
        loose = sorted(set(doc.spots) - set(doc.track_of) - doc.hidden)
        if loose:
            raise ValueError(f"{doc.url}: params.ids 'track', and {len(loose)} of the {len(doc.spots)} spots are on "
                             f"no edge of a track and have no TRACK_ID ({_some(loose)}, in the frames "
                             f"{_runs([doc.frame_of[i] for i in loose])}). ids 'cell' and 'spot' paint them with "
                             "the spot's ID + 1")
        return {i: t + 1 for i, t in doc.track_of.items()}, max(doc.tracks, default=0) + 1
    # cell: a number per run of spots linked one to one. An edge runs from its earlier spot to its later one
    before: dict[int, list[int]] = {}
    after: dict[int, int] = {}
    for a, b in doc.edges:
        fa, fb = doc.frame_of[a], doc.frame_of[b]
        if fa == fb:
            raise ValueError(f"{doc.url}: an <Edge> links the spots {a} and {b}, both of frame {fa}; an edge "
                             "follows a cell from one frame to a later one")
        early, late = (a, b) if fa < fb else (b, a)
        before.setdefault(late, []).append(early)
        after[early] = after.get(early, 0) + 1
    numbers: dict[int, int] = {}
    for ident in sorted(doc.spots, key=lambda i: (doc.frame_of[i], i)):
        parents = before.get(ident, [])
        alone = len(parents) == 1 and after[parents[0]] == 1
        numbers[ident] = numbers[parents[0]] if alone else ident + 1
    return numbers, top


class _Mark:
    """What one spot paints, in pixels: its filled outline, a disc or one pixel, with the number it holds."""

    def __init__(self, number: int, rows: tuple[int, int], cols: tuple[int, int], x: np.ndarray | None = None,
                 y: np.ndarray | None = None, disc: tuple[float, float, float, float] | None = None) -> None:
        self.number, self.rows, self.cols, self.x, self.y, self.disc = number, rows, cols, x, y, disc

    def fill(self, ya: int, yb: int, xa: int, xb: int) -> np.ndarray:
        """Which pixels of the rows ya..yb-1 and columns xa..xb-1 the mark holds. Of an outline: those whose
        centre (column, row) has an odd number of edges crossing its row to its right. A centre exactly on an
        edge is not to the left of it, so it is in the polygon that lies to its right and not in the one to its
        left, which is how TrackMate counts a spot's pixels. Of a disc: those whose centre is no further from
        the spot's than its radius."""
        if self.disc is not None:
            cx, cy, rx, ry = self.disc
            ys = (np.arange(ya, yb, dtype=np.float64)[:, None] - cy) / ry
            xs = (np.arange(xa, xb, dtype=np.float64)[None, :] - cx) / rx
            return ys * ys + xs * xs <= 1.0
        if self.x is None or self.y is None:            # one pixel
            return np.ones((yb - ya, xb - xa), bool)
        x1, y1, x2, y2 = self.x, self.y, np.roll(self.x, -1), np.roll(self.y, -1)   # edge i: vertex i to i + 1
        dy = y2 - y1
        slope = np.divide(x2 - x1, dy, out=np.zeros_like(dy), where=dy != 0)
        out = np.zeros((yb - ya, xb - xa), bool)
        xs = np.arange(xa, xb, dtype=np.float64)[None, :, None]
        step = max(1, CELLS // max(1, (xb - xa) * len(x1)))
        for a in range(ya, yb, step):
            ys = np.arange(a, min(a + step, yb), dtype=np.float64)[:, None, None]
            crossed = (y1 <= ys) != (y2 <= ys)                  # the edge passes the row's line of centres
            at = x1 + (ys - y1) * slope                         # where it does
            out[a - ya:a - ya + ys.shape[0]] = np.count_nonzero(crossed & (xs < at), axis=2) % 2 == 1
        return out


class _Label:
    """tyx instance ids: every pixel a spot of frame t marks holds the spot's number, every other pixel 0."""
    axes: str = "tyx"
    access: str = "plane"       # a plane costs no bytes (the document is read at open): the harness may search it

    def __init__(self, shape: tuple[int, int, int], doc: _Document, numbers: dict[int, int], dtype: np.dtype,
                 no_outline: str, pw: float, ph: float, voxel_size_nm: dict[str, float] | None) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self._doc, self._numbers, self._no_outline, self._pw, self._ph = doc, numbers, no_outline, pw, ph
        self._kept: tuple[int, list[_Mark]] = (-1, [])  # the marks of the frame last read

    def _mark(self, ident: int) -> _Mark:
        x, y, radius, outline = self._doc.spots[ident]
        number = self._numbers[ident]
        if outline is not None:
            px, py = (x + outline[:, 0]) / self._pw, (y + outline[:, 1]) / self._ph
            return _Mark(number, (math.ceil(float(py.min())), math.floor(float(py.max())) + 1),
                         (math.ceil(float(px.min())), math.floor(float(px.max())) + 1), px, py)
        cx, cy = x / self._pw, y / self._ph             # a whole number is the centre of a pixel
        if self._no_outline == "point":
            row, col = math.floor(cy + 0.5), math.floor(cx + 0.5)
            return _Mark(number, (row, row + 1), (col, col + 1))
        rx, ry = (radius or 0.0) / self._pw, (radius or 0.0) / self._ph
        return _Mark(number, (math.ceil(cy - ry), math.floor(cy + ry) + 1),
                     (math.ceil(cx - rx), math.floor(cx + rx) + 1), disc=(cx, cy, rx, ry))

    def _marks(self, t: int) -> list[_Mark]:
        """The marks of frame t, the highest number first: the lowest is painted last and stays."""
        if self._kept[0] != t:
            marks = [self._mark(i) for i in self._doc.frames.get(t, []) if i not in self._doc.hidden]
            self._kept = (t, sorted(marks, key=lambda m: -m.number))
        return self._kept[1]

    def _paint(self, out: np.ndarray, t: int, y0: int, x0: int) -> None:
        """Paint the box `out` (zeros) of frame t, which stands at row y0 and column x0. Each pixel is decided
        alone, so a region reads as the same pixels of the whole array."""
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        for m in self._marks(t):
            ya, yb, xa, xb = max(m.rows[0], y0), min(m.rows[1], y1), max(m.cols[0], x0), min(m.cols[1], x1)
            if ya < yb and xa < xb:
                out[ya - y0:yb - y0, xa - x0:xb - x0][m.fill(ya, yb, xa, xb)] = m.number

    def read(self, region: Region) -> np.ndarray:
        picks = _picks(region, self.axes, self.shape)
        shape = tuple(len(p) for p in picks if isinstance(p, range))
        ts, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(ts), len(rows), len(cols)), self.dtype)
        if not (len(rows) and len(cols)):
            return out.reshape(shape)
        lows = [min(p[0], p[-1]) for p in (rows, cols)]
        highs = [max(p[0], p[-1]) + 1 for p in (rows, cols)]
        for i, t in enumerate(ts):
            box = np.zeros((highs[0] - lows[0], highs[1] - lows[1]), self.dtype)   # the region's box, then its picks
            self._paint(box, t, lows[0], lows[1])
            out[i] = box[np.ix_(np.asarray(rows) - lows[0], np.asarray(cols) - lows[1])]
        return out.reshape(shape)


def _choice(params: dict, key: str, choices: tuple[str, ...], meaning: str) -> str:
    value = params.get(key, choices[0])
    if value not in choices:
        raise ValueError(f"params.{key} is {value!r}; it is one of {', '.join(choices)} ({meaning}), "
                         f"{choices[0]} when left out")
    return value


def _same_field(xml: str, chosen: list[_Series]) -> None:
    """The document is of the field whose frames it is bound with, as the deposit lays a field out:
    <field's folders>/Annotation/FLD_12.xml beside <field's folders>/Raw_images/<channel>/FLD12/<frame files>."""
    where = xml.split("?", 1)[0] if _split(xml)[1] is None else xml
    root, stem = where.rsplit("/", 2)[0], where.rsplit("/", 1)[-1].rsplit(".", 1)[0]

    for s in chosen:
        folder = next(iter(s.files.values())).rsplit("/", 1)[0]
        if not folder.startswith(root + "/") or _plain(folder.rsplit("/", 1)[-1]) != _plain(stem):
            raise ValueError(f"{xml} is not the document of the frames it is bound with, {folder}/: this snippet "
                             f"pairs a document <folders>/<any folder>/{stem}.xml with frame files in a folder of "
                             f"its name ({stem!r}, letters and digits compared: FLD_12 is FLD12) under the same "
                             f"<folders>, here {root}/, which is how the fields of the deposit are told apart (a "
                             "field number occurs under several folders). Bind the label with its raw's urls and "
                             "that field's .xml")


def _label(io: IO, url: str, chosen: list[_Series], first: int, raw: _Raw, params: dict) -> _Label:
    ids = _choice(params, "ids", IDS, "cell: a number per cell, kept through the frames and new for each daughter "
                  "of a division; track: the TRACK_ID + 1 of the spot's track, which the daughters of a division "
                  "share; spot: the spot's ID + 1, another number in every frame")
    no_outline = _choice(params, "no_outline", NO_OUTLINE, "what a spot without an outline paints: disc, the disc "
                         "of its RADIUS around its position; point, the one pixel its position falls in")
    _same_field(url, chosen)
    if first != 0:
        raise ValueError(f"{url}: the frame files it is bound with are numbered from {first} ("
                         + "; ".join(str(s) for s in chosen) + "), and a TrackMate document counts its frames "
                         "from 0. Whether <SpotsInFrame frame=\"t\"> lies on the file numbered t or on the t-th "
                         "file the files do not say, and one frame off is a wrong label on every frame: this "
                         "snippet paints a label only on frame files numbered from 0, where frame t is the file "
                         "numbered t. The raw of this field is read without the document")
    doc = _document(io, url)
    frames, rows, cols, pw, ph = _grid(doc)
    have = (raw.shape[0],) + raw.shape[-2:]
    if (frames, rows, cols) != have:
        raise ValueError(f"{url}: <ImageData> states nframes {frames}, height {rows}, width {cols} (filename "
                         f"{str((doc.image or {}).get('filename'))[:80]!r}), and the frame files it is bound with "
                         f"are {have[0]} frames of {have[1]} rows and {have[2]} columns ("
                         + "; ".join(str(s) for s in chosen) + "). The document was not made on these frames, or "
                         "frames are missing: a label is painted only on the frames its document counts")
    beyond = sorted(f for f in doc.frames if f >= frames)
    if beyond:
        raise ValueError(f"{url}: <SpotsInFrame> of the frames {_runs(beyond)}, and <ImageData nframes=\"{frames}\"> "
                         f"has the frames 0..{frames - 1}")
    if no_outline == "disc":
        bad = [i for i, (_, _, radius, outline) in doc.spots.items()
               if outline is None and i not in doc.hidden and not (radius is not None and radius > 0)]
        if bad:
            raise ValueError(f"{url}: {len(bad)} spots without an outline have no RADIUS above 0 ({_some(bad)}), so "
                             "no disc to paint; params.no_outline 'point' paints the pixel of their position")
    numbers, top = _numbers(doc, ids)
    unit = NM.get(str((doc.model or {}).get("spatialunits", "")).strip().lower())
    voxel_size = {"y": ph * unit, "x": pw * unit} if unit is not None else None
    return _Label((frames, rows, cols), doc, numbers, np.dtype("uint16" if top <= 65535 else "uint32"),
                  no_outline, pw, ph, voxel_size)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    names, page = _named(params, list(src.urls))
    kinds: dict[str, list[str]] = {"tiff": [], "xml": [], "other": []}
    for url in _expand(names, io):
        end = _path(url).rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower()
        kinds["tiff" if end in ("tif", "tiff") else "xml" if end == "xml" else "other"].append(url)
    if kinds["other"] or len(kinds["xml"]) > 1 or not kinds["tiff"]:
        raise ValueError(f"the {'urls' if page is None else 'params.files'} name {len(kinds['tiff'])} .tif files, "
                         f"{len(kinds['xml'])} .xml files "
                         f"({_some(kinds['xml'])}) and {len(kinds['other'])} other files ({_some(kinds['other'])}). "
                         f"{URLS_ARE}; narrow the globs to those")
    chosen, has_c = _channels(_series(kinds["tiff"]), params.get("channels"))
    if page is not None:
        _on_page(io, page, chosen)
    frames = _frames(chosen)
    raw = _Raw(io, [[s.files[n] for s in chosen] for n in frames], has_c)
    if not kinds["xml"]:
        for key in ("ids", "no_outline"):
            if key in params:
                raise ValueError(f"params.{key} is set and the urls name no .xml: it is a label's param, and a "
                                 f"label's urls are its raw's and the TrackMate .xml. {URLS_ARE}")
        return raw
    return _label(io, kinds["xml"][0], chosen, frames[0], raw, params)
