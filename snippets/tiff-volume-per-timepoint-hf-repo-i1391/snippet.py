"""A time-lapse of volumes kept as one TIFF per time point in one folder of a Hugging Face Hub dataset repository,
presented whole as one `tzyx` array in the files' own type: frame t is the t-th file, plane z its z-th page.

The url is the Hub's repo-info document, `https://huggingface.co/api/datasets/<owner>/<repo>` (or
`.../<repo>/revision/<revision>`), best asked for as `...?expand[]=siblings&expand[]=sha`, which leaves out what
changes from day to day (the download count). It is a JSON object whose `siblings` are `{"rfilename": <path in
the repository>}`, one per file of the repository, all in one answer, and whose `sha` is the commit they are of.
A Hub repository has no directory index (a GET of `resolve/<revision>/<folder>/` is 404), so `io.list` and a glob
url cannot stand for its files. The frames are the paths that `params.glob` matches (fnmatch over the whole path,
`*` crosses `/`), and a file's url is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`.

The order of the frames is the time stamp that ends each file's name, `<name>_<YYYYMMDD>_<HHMMSS>.tif`
(`embryo_1_20251222_175656.tif`): the date and time of the acquisition, read as a date and compared as one, never
the names sorted as text. The files of an array lie in one folder and share the name before the stamp, and no two
share a stamp; anything else raises.

Each file is a volume as tifffile writes it: a "shaped" TIFF whose description states its shape
(`{"shape": [1, 50, 512, 1024]}`) and names no axis, one grey page per z plane. The axes before y and x count the
pages; at most one of them is longer than 1, and that one is z (the file is one time point, so a leading 1 is the
file's own single time point and nothing of the array's).

Opening reads the listing, the first file's first IFD and, where the folder holds one, its `annotations.json`
(for the voxel size). A read takes one file: its IFDs lie between its compressed pages, so page z is found by
reading the file up to it, and of the pages under the box only the strips that hold its rows are decoded.
"""
import json
import operator
import re
import threading
from collections import Counter
from datetime import datetime
from fnmatch import fnmatchcase
from io import RawIOBase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-volume-per-timepoint-hf-repo-i1391"
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
HEX = frozenset("0123456789abcdef")
TIFF_ENDS = (".tif", ".tiff")
SIDECAR = "annotations.json"    # beside the frames: {"voxel_size_um": [...], "voxel_size_source": {"axes": "ZYX"}}
NAMED = 6                       # names an error gives
LISTED = 150                    # folders an error lists
JPEG = (6, 7, 33007, 34892)     # compressions whose strips are not decoded from their own bytes alone
DIGITS = re.compile(r"(\d+)")
STAMP = re.compile(r"^(?P<series>.*?)(?<!\d)(?P<date>\d{8})_(?P<time>\d{6})$")     # of a file name's stem
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")      # the shaped description of tifffile before 2018
TAKES = ("this snippet takes one url, the repo-info document of a Hugging Face Hub dataset repository, "
         "https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha (or "
         ".../<repo>/revision/<revision>?...), whose files params.glob chooses")
NAMES = ("the frames are put in order by the time stamp that ends each file's name, <name>_<YYYYMMDD>_<HHMMSS>.tif "
         "(the date and time the frame was taken)")


class _File(NamedTuple):
    path: str               # in the repository: data/volumes/embryo_1/embryo_1_20251222_175656.tif
    url: str                # where its bytes are
    taken: datetime         # the time stamp of its name


class _Layout(NamedTuple):
    """What one file holds: `z` grey pages of `h` x `w`."""
    z: int
    h: int
    w: int
    dtype: str              # the name of a native numpy type: int32

    def __str__(self) -> str:
        return f"{self.z} pages of {self.h}x{self.w} (height x width) {self.dtype}"


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (f", ... ({len(names)} in all)" if len(names) > NAMED else "")


def _natural(path: str) -> tuple[list[str | int], str]:
    """Sort key for what an error lists: runs of digits by their value, so that embryo_2 is before embryo_10."""
    return [int(part) if n % 2 else part for n, part in enumerate(DIGITS.split(path))], path


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# -- the files of the array


def _repository(url: str) -> tuple[str, str | None] | None:
    """(`<origin>/datasets/<owner>/<repo>/resolve/`, the revision the url names or None) of a repo-info url;
    None for any other url."""
    scheme, sep, rest = url.partition("?")[0].partition("#")[0].partition("://")
    host, _, path = rest.partition("/")
    parts = path.rstrip("/").split("/")     # api, datasets, <owner>, <repo>[, revision, <revision>]
    if not (sep and scheme in ("http", "https") and host and all(parts) and parts[:2] == ["api", "datasets"]
            and (len(parts) == 4 or (len(parts) == 6 and parts[4] == "revision"))):
        return None
    return f"{scheme}://{host}/datasets/{parts[2]}/{parts[3]}/resolve/", parts[5] if len(parts) == 6 else None


def _listing(io: IO, url: str) -> tuple[list[str], str | None]:
    """(every path of the repository; the commit they are of, when the document states it)."""
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError:      # not JSON, or not text at all
        doc = None
    siblings = doc.get("siblings") if isinstance(doc, dict) else None
    if not isinstance(siblings, list) or not all(
            isinstance(s, dict) and isinstance(s.get("rfilename"), str) and s["rfilename"] for s in siblings):
        raise ValueError(f"{url} is not a Hub repo-info document that lists its files (a JSON object whose "
                         "`siblings` are {\"rfilename\": <path>}, one per file; with expand[] in the url, "
                         f"expand[]=siblings must be there); it starts {data[:80]!r}; {TAKES}")
    sha = doc.get("sha")
    commit = sha if isinstance(sha, str) and len(sha) == 40 and set(sha) <= HEX else None
    return sorted({s["rfilename"] for s in siblings}), commit


def _folder(path: str) -> str:
    return path.rpartition("/")[0]


def _offer(paths: list[str]) -> str:
    """What the repository offers a glob: its folders that hold TIFF files, each with the number of them."""
    folders: Counter[str] = Counter()
    for p in paths:
        if p.lower().endswith(TIFF_ENDS):
            folders[_folder(p) + "/" if "/" in p else "(the top folder)"] += 1
    listed = sorted(folders.items(), key=lambda item: _natural(item[0]))
    return (f"the repository holds {len(paths)} files, {sum(folders.values())} of them .tif or .tiff, in "
            f"{len(listed)} folders, here with the number each holds: "
            + "; ".join(f"{f} {n}" for f, n in listed[:LISTED])
            + (f"; ... ({len(listed) - LISTED} more such folders)" if len(listed) > LISTED else "")
            + ". A glob is matched against the whole path and its * crosses '/'; an array is the files of one "
              "folder, <folder>/*.tif, one array per folder")


def _taken(path: str) -> tuple[str, datetime] | None:
    """(the file name before its time stamp, the time stamp) of a path; None for a name that ends in no stamp
    or in digits that are no date and time."""
    name = path.rpartition("/")[2]
    found = STAMP.match(name.rpartition(".")[0])
    if not found:
        return None
    try:
        return found["series"], datetime.strptime(found["date"] + found["time"], "%Y%m%d%H%M%S")
    except ValueError:      # 20251345_996070
        return None


def _frames(io: IO, url: str, base: str, revision: str | None, glob: object,
            count: int | None) -> tuple[list[_File], str | None]:
    """(the files `glob` matches in the repository's listing, in the order they were taken; the url of the
    `annotations.json` their folder holds, or None)."""
    paths, commit = _listing(io, url)
    if not paths:
        raise ValueError(f"{url}: the repository's listing (`siblings`) is empty: it holds no file")
    offer = _offer(paths)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the paths of the repository's files "
                         f"that takes the TIFFs of one folder, such as '<folder>/*.tif', got {glob!r}; {offer}")
    chosen = [p for p in paths if fnmatchcase(p, glob)]
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {offer}")
    others = [p for p in chosen if not p.lower().endswith(TIFF_ENDS)]
    if others:
        raise ValueError(f"params.glob {glob!r} matches {len(others)} files that are not .tif or .tiff "
                         f"({_some(others)}) among its {len(chosen)}; end it in .tif. {offer}")
    folders = Counter(_folder(p) for p in chosen)
    if len(folders) > 1:
        listed = sorted(folders.items(), key=lambda item: _natural(item[0]))
        raise ValueError(f"params.glob {glob!r} matches files of {len(folders)} folders, and a series is the "
                         "files of one folder (its * crosses '/'): "
                         + "; ".join(f"{f or '(the top folder)'}/ {n}" for f, n in listed[:LISTED])
                         + (f"; ... ({len(listed) - LISTED} more)" if len(listed) > LISTED else "")
                         + ". Bind one array per folder, <folder>/*.tif")
    stamps = {p: _taken(p) for p in chosen}
    unstamped = [p for p in chosen if stamps[p] is None]
    if unstamped:
        raise ValueError(f"{len(unstamped)} of the {len(chosen)} files that params.glob {glob!r} matches have no "
                         f"time stamp in their name: {_some(unstamped)}. {NAMES}; this snippet takes the order "
                         "from nothing else, so narrow the glob to files named so, or bind another reader")
    series = Counter(stamps[p][0] for p in chosen)
    if len(series) > 1:
        raise ValueError(f"the files that params.glob {glob!r} matches are named in {len(series)} ways before "
                         "their time stamp, so they are not one series: "
                         + "; ".join(f"{name!r} x{n}" for name, n in sorted(series.items())[:LISTED])
                         + ". Narrow the glob to the files of one name, e.g. "
                         f"'{_folder(chosen[0]) + '/' if '/' in chosen[0] else ''}{sorted(series)[0]}*.tif'")
    chosen.sort(key=lambda p: stamps[p][1])
    twice = [f"{a} and {b}" for a, b in zip(chosen, chosen[1:]) if stamps[a][1] == stamps[b][1]]
    if twice:
        raise ValueError(f"files of params.glob {glob!r} share a time stamp, so their names do not say which was "
                         f"taken first: {_some(twice)}. {NAMES}")
    if count is not None and len(chosen) != count:
        raise ValueError(f"params.glob {glob!r} matches {len(chosen)} files (the first "
                         f"{chosen[0].rpartition('/')[2]}, the last {chosen[-1].rpartition('/')[2]}), not "
                         f"params.count {count}: the repository changed, or the binding is wrong; {offer}")
    # the revision a url names is one path part as the url writes it, so it is not encoded again
    root = f"{base}{commit or revision or 'main'}/"

    def at(path: str) -> str:
        return root + "/".join(_quote(part) for part in path.split("/"))

    folder = _folder(chosen[0])
    sidecar = f"{folder}/{SIDECAR}" if folder else SIDECAR
    return ([_File(p, at(p), stamps[p][1]) for p in chosen], at(sidecar) if sidecar in set(paths) else None)


# -- the voxel size, from the folder's annotations.json


def _lengths(value: object) -> list[float] | None:
    ok = (isinstance(value, list) and len(value) == 3
          and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float("inf") for v in value))
    return [float(v) for v in value] if ok else None


def _voxel_size(data: bytes) -> dict[str, float] | None:
    """The length of a voxel along z, y and x in nm, from a folder's `annotations.json`: `voxel_size_um`, three
    numbers in the order `voxel_size_source.axes` states (`ZYX`). Where the document gives sizes for ranges of
    time points as well (`voxel_size_um_by_timepoint`), an axis whose size is not the same in all of them has no
    entry: an array has one size per axis. A document that states none of this, or not in this form, gives None."""
    try:
        doc = json.loads(data)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    source = doc.get("voxel_size_source")
    order = source.get("axes") if isinstance(source, dict) else None
    if not isinstance(order, str) or sorted(order.lower()) != ["x", "y", "z"]:
        return None
    stated = [doc.get("voxel_size_um")]
    ranges = doc.get("voxel_size_um_by_timepoint")
    if ranges is not None:
        if not isinstance(ranges, list) or not all(isinstance(r, dict) for r in ranges):
            return None
        stated += [r.get("voxel_size_um") for r in ranges]
    sizes = [_lengths(s) for s in stated]
    if any(s is None for s in sizes):
        return None
    found = {}
    for i, axis in enumerate(order.lower()):
        values = {s[i] for s in sizes}
        if len(values) == 1:
            found[axis] = round(values.pop() * 1000.0, 6)
    return {axis: found[axis] for axis in "zyx" if axis in found} or None


# -- one file


class _Ranged(RawIOBase):
    """The handle `io.open` gave, as tifffile reads it. tifffile logs an error that a read raises while it parses
    a tag and goes on with half a page, so the first such error is kept in `failed` for the caller to raise."""

    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh
        self.size = fh.seek(0, 2)
        self.failed: Exception | None = None
        fh.seek(0)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._fh.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._fh.seek(pos, whence)

    def read(self, n: int | None = -1) -> bytes:
        try:
            return self._fh.read(-1 if n is None else n)
        except Exception as e:
            if self.failed is None:
                self.failed = e
            raise

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: bytearray | memoryview) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()


class _Opened:
    """One frame's file, open: by range where its host serves ranges, else staged whole."""

    def __init__(self, io: IO, k: int, f: _File) -> None:
        self.k, self.f = k, f
        self.warm = 0       # the file's bytes below this were asked for at once
        try:
            self.fh: _Ranged | None = _Ranged(io.open(f.url))
        except NeedsFetch:      # a host that ignores Range: the file cannot be read in part
            self.fh = None
        try:
            self.tif = tifffile.TiffFile(self.fh if self.fh is not None else io.fetch(f.url))
        except BaseException as e:
            failed = self.fh.failed if self.fh is not None else None
            if self.fh is not None:
                self.fh.close()
            if failed is not None and failed is not e:
                raise failed from None
            if isinstance(e, tifffile.TiffFileError):
                raise ValueError(f"{f.path} ({f.url}) is not a TIFF file ({e}); {NAME} reads a folder whose "
                                 "frames are TIFF volumes") from None
            raise

    def check(self) -> None:
        """Raise what a read by range raised inside tifffile, which goes on without it."""
        if self.fh is not None and self.fh.failed is not None:
            failed, self.fh.failed = self.fh.failed, None
            raise failed

    def page(self, z: int) -> tifffile.TiffPage | tifffile.TiffFrame | None:
        """Page z of the file, None when the file has no such page."""
        try:
            page = self.tif.pages[z]
        except IndexError:
            page = None
        self.check()
        return page

    def bytes(self, offset: int, count: int, what: str) -> bytes:
        fh = self.tif.filehandle
        fh.seek(offset)
        data = fh.read(count)
        if len(data) != count:
            raise OSError(f"{self.f.path} ({self.f.url}): {what} ends after {len(data)} of its {count} bytes")
        return data

    def reach(self, upto: int) -> None:
        """Ask at once for the file's bytes below `upto` (an estimate of where a page lies) that were not asked
        for yet: the IFDs are read one after the other, and each would otherwise be a request of its own block."""
        if self.fh is None:
            return
        upto = min(upto, self.fh.size)
        if upto > self.warm:
            self.fh.seek(self.warm)
            self.fh.read(upto - self.warm)      # into io's block cache; tifffile reads it from there
            self.warm = upto

    def close(self) -> None:
        try:
            self.tif.close()
        finally:
            if self.fh is not None:
                self.fh.close()


def _stated(page: tifffile.TiffPage) -> list[int] | None:
    """The shape that the tifffile description of a file's first page states; None where there is none."""
    text = page.shaped_description      # the ImageDescription that starts {"shape": or shape=(
    if not text:
        return None
    try:
        if text.startswith("{"):
            shape = json.loads(text).get("shape")
        else:
            found = OLD_SHAPE.match(text)
            shape = [int(v) for v in found[1].split(",") if v.strip()] if found else None
    except (ValueError, AttributeError):
        return None
    return shape if isinstance(shape, list) and shape and all(_whole(v) for v in shape) else None


def _layout(o: _Opened) -> _Layout:
    """What the file of a frame holds, from its first IFD and its description; a file that is not one volume of
    grey pages raises, saying what it is."""
    where = f"{o.f.path} ({o.f.url}), frame {o.k}"
    page = o.page(0)
    if page is None:
        raise ValueError(f"{where}: the TIFF holds no page")
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    has = (f"its first page is {page.dtype} {page.axes} {tuple(page.shape)}, photometric "
           f"{page.photometric.name}, compression {page.compression.name}")
    if (page.axes != "YX" or page.samplesperpixel != 1 or dtype is None or dtype.kind not in "uif"
            or page.photometric != tifffile.PHOTOMETRIC.MINISBLACK):
        raise ValueError(f"{where}: {has}; {NAME} reads volumes of grey pages (one sample per pixel, an integer "
                         "or float type, min-is-black) only")
    h, w = int(page.imagelength), int(page.imagewidth)
    shape = _stated(page)
    if shape is None:
        raise ValueError(f"{where}: {has}, and its description is not tifffile's shaped one "
                         f"({{\"shape\": [...]}}): it starts {str(page.description)[:80]!r}. {NAME} reads volumes "
                         "that tifffile wrote with their shape in the description, which says how many pages "
                         "the volume has without the file being read to its end; an ImageJ or OME-TIFF stack per "
                         "time point is another reader's")
    lead = shape[:-2]
    if len(shape) < 2 or shape[-2:] != [h, w] or sum(n > 1 for n in lead) > 1:
        raise ValueError(f"{where}: the description states shape {shape} and {has}. {NAME} reads a file that is "
                         "one volume of one time point: a stated shape that ends in the page's height and width, "
                         "with at most one axis longer than 1 before them, the z planes (as [1, 50, 512, 1024]). "
                         "A file with several such axes (time points or channels in one file) is another "
                         "reader's")
    return _Layout(int(np.prod(lead, dtype=np.int64)), h, w, dtype.newbyteorder("=").name)


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not
    tiled, every strip present, no JPEG (its strips need the page's tables). None for any other page, which is
    decoded whole."""
    key = page.keyframe
    if key.is_tiled or key.imagedepth != 1 or key.compression in JPEG:
        return None
    rps = min(int(key.rowsperstrip), int(key.imagelength))
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-int(key.imagelength) // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _index(key: object, n: int, axis: str) -> int:
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"{axis} index {key} is out of range for an axis of {n}")
    return i


class _Series:
    """The files of one folder as the frames of a tzyx array, each file a volume of one time point."""
    axes = "tzyx"
    access = "frame"        # a read costs its frame's file up to the last page under the box: its IFDs lie
                            # between its compressed pages, so a page is found by reading the file up to it

    def __init__(self, io: IO, files: list[_File], voxel_size_nm: dict[str, float] | None) -> None:
        self._io, self._files = io, files
        self._lock = threading.Lock()       # one read at a time: a read moves the open file's position
        self._open: _Opened | None = None   # the file of the last frame read
        self.voxel_size_nm = voxel_size_nm
        first = _Opened(io, 0, files[0])
        try:
            self._layout = _layout(first)   # the first file says what a frame is; every other is checked on read
        except BaseException:
            first.close()
            raise
        self._open = first
        self.shape = (len(files), self._layout.z, self._layout.h, self._layout.w)
        self.dtype = np.dtype(self._layout.dtype)

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        o = getattr(self, "_open", None)
        if o is not None:
            o.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        t, zsel, ysel, xsel = (region.get(axis, slice(None)) for axis in self.axes)
        with self._lock:
            if not isinstance(t, slice):
                return self._frame(_index(t, len(self._files), "t"), zsel, ysel, xsel)
            # the harness asks for one frame a read; a range of t is as many files, one after the other
            parts = [self._frame(k, zsel, ysel, xsel) for k in range(len(self._files))[t]]
            return np.stack(parts) if parts else np.empty((0, *self._cut(zsel, ysel, xsel)), self.dtype)

    def _cut(self, zsel: int | slice, ysel: int | slice, xsel: int | slice) -> tuple[int, ...]:
        """The shape of a frame at (zsel, ysel, xsel), as numpy cuts it; IndexError when an index is out of range."""
        return np.broadcast_to(np.empty((), bool), self.shape[1:])[zsel, ysel, xsel].shape

    def _frame(self, k: int, zsel: int | slice, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Frame k at (zsel, ysel, xsel): of each page under the box, the rows the box covers."""
        cut = self._cut(zsel, ysel, xsel)
        _, Z, H, _ = self.shape
        zs, ys = np.arange(Z)[zsel], np.arange(H)[ysel]
        if not zs.size or not ys.size or 0 in cut:
            return np.empty(cut, self.dtype)
        o = self._file(k)
        lo, hi = int(ys.min()), int(ys.max()) + 1
        # the IFD of page z lies behind the pages before it: about z parts in Z of the file, the pages being
        # of about one size. What an estimate misses is read as tifffile comes to it
        if o.fh is not None:
            o.reach(o.fh.size * int(zs.max()) // Z)
        planes = {z: self._rows(o, z, lo, hi) for z in sorted({int(z) for z in np.atleast_1d(zs)})}
        band = np.stack([planes[int(z)] for z in np.atleast_1d(zs)])        # (planes, rows lo..hi-1, width)
        out = band if isinstance(zsel, slice) else band[0]
        out = out[..., ys - lo if ys.ndim else int(ys) - lo, :][..., xsel]
        return np.array(out, self.dtype)        # a copy of its own, 0-d where every axis is an index

    def _file(self, k: int) -> _Opened:
        """The file of frame k, open, and found to hold what the first frame's does."""
        o = self._open
        if o is not None and o.k == k:
            return o
        self._open = None
        if o is not None:
            o.close()
        o = _Opened(self._io, k, self._files[k])
        try:
            layout = _layout(o)
            if layout != self._layout:
                raise ValueError(f"{o.f.path} ({o.f.url}), frame {k}, holds {layout} and the first frame "
                                 f"({self._files[0].path}) {self._layout}: an array has one shape and one type, "
                                 "and no frame is cut, padded or converted. Leave the file out of the glob, or "
                                 "bind the frames of each shape as arrays of their own")
        except BaseException:
            o.close()
            raise
        self._open = o
        return o

    def _rows(self, o: _Opened, z: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page z of an open file as (hi - lo, width), in the native byte order: decoded from
        the strips that hold them, or cut from the whole page where its strips cannot be decoded one by one."""
        _, h, w, _ = self._layout
        where = f"{o.f.path} ({o.f.url}), frame {o.k}, page {z}"
        page = o.page(z)
        if page is None:
            raise ValueError(f"{where}: the file has no such page: its description states {self._layout.z} "
                             "pages and it holds fewer (a file cut short, or one written with a single IFD for "
                             "all its pages)")
        if tuple(page.shape) != (h, w) or page.dtype is None or np.dtype(page.dtype).name != self._layout.dtype:
            raise ValueError(f"{where} is {page.dtype} {tuple(page.shape)}, not the {self._layout.dtype} "
                             f"({h}, {w}) of the file's first page")
        rps = _strips(page)
        if rps is None:
            whole = np.asarray(page.asarray())
            o.check()
            if whole.shape != (h, w):
                raise ValueError(f"{where} decodes to {whole.shape}, not ({h}, {w})")
            return whole[lo:hi].astype(self.dtype, copy=False)
        parts = []
        for s in range(lo // rps, (hi - 1) // rps + 1):
            rows = min(rps, h - s * rps)
            data = o.bytes(int(page.dataoffsets[s]), int(page.databytecounts[s]), f"strip {s} of page {z}")
            segment = page.keyframe.decode(data, s)[0]
            if segment is None or segment.size < rows * w or segment.size % w:
                raise ValueError(f"{where}: strip {s} decodes to "
                                 f"{'nothing' if segment is None else f'{segment.size} samples'}, not its {rows} "
                                 f"rows of {w} pixels")
            parts.append(np.asarray(segment).reshape(-1, w)[:rows].astype(self.dtype, copy=False))
        first = lo // rps * rps
        return np.concatenate(parts)[lo - first:hi - first]


def open_array(src: Source, io: IO) -> Array:
    glob, count = src.params.get("glob"), src.params.get("count")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, the number of frames, got {count!r}")
    if len(src.urls) != 1 or _repository(src.urls[0]) is None:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    files, sidecar = _frames(io, src.urls[0], *_repository(src.urls[0]), glob, count)
    voxel_size_nm = _voxel_size(io.fetch(sidecar).read_bytes()) if sidecar is not None else None
    return _Series(io, files, voxel_size_nm)
