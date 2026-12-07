"""One TIFF stack (multi-page or single) that is a member of a zip staged whole with `io.fetch(<zip url>)` and
read from the local file, presented with the TIFF's own axes (a z-stack as `zyx`); optionally with the id a label
file gives its background returned as 0 (`background`).

The other zip snippets reach a member through `io.open` / `io.fetch` on the `<zip>::<member>` url, which needs
the zip's central directory by range and so the zip's size. A server that sends no Content-Length (a DSpace
bitstream) fails both with NeedsFetch, and `harness list` with them; only `io.fetch` of the zip itself works
there. So the member is found in the staged zip here, by name or by a glob that matches one member, and an url
that names none or several raises with what the zip holds.

A deflated member is inflated from its start only as far as a read reaches, and what was inflated is kept (up to
HELD_MAX bytes over all members). A stored member is read in place."""
import threading
import weakref
import zipfile
from fnmatch import fnmatchcase
from io import RawIOBase
from itertools import count

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
UNITS = ("nm", "um", "mm")                 # what `unit` may name
GLOB_CHARS = "*?["
TIFF_ENDINGS = (".tif", ".tiff")
NAMES_MAX = 120          # member names one error lists; a longer list is cut and says how to narrow it
HELD_MAX = 1 << 30       # inflated bytes kept over all deflated members; the least recently read are dropped first
STEP = 1 << 20           # bytes inflated at a time

_ZIPS: dict[str, zipfile.ZipFile] = {}                       # staged zip path -> its one open handle in this process
_HELD: "weakref.WeakSet[_Inflated]" = weakref.WeakSet()      # every deflated member a live array reads
_CLOCK = count()
_LOCK = threading.RLock()                                    # one read at a time: the members share the zip's handle


class _Inflated(RawIOBase):
    """A deflated zip member as a seekable file. Deflate has no way in but from the start, so a read inflates
    from where the last one stopped up to its own end and keeps what it inflated; seeking costs nothing. zipfile
    checks the member's CRC32 when the stream reaches its end."""

    def __init__(self, archive: zipfile.ZipFile, info: zipfile.ZipInfo):
        super().__init__()
        self._zip, self._info, self._size = archive, info, info.file_size
        self._stream = None                 # the inflating stream, open while part of the member is held
        self._data = bytearray()            # the member's first bytes, as far as a read has reached
        self._pos, self._used = 0, next(_CLOCK)
        _HELD.add(self)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        with _LOCK:
            self._reach(end)
            data = bytes(self._data[self._pos:end])
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")     # len and slicing in bytes, whatever b's item type (numpy arrays)
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def _reach(self, end: int) -> None:
        """Hold the member's bytes [0, end)."""
        self._used = next(_CLOCK)
        if len(self._data) >= end:
            return
        if self._stream is None:
            self._stream = self._zip.open(self._info)
        while len(self._data) < end:
            chunk = self._stream.read(STEP)     # zipfile checks the CRC32 as it hands on the member's last bytes
            if not chunk:
                raise OSError(f"{self._info.filename!r}: the member ends after {len(self._data)} of its "
                              f"{self._size} bytes")
            self._data += chunk
        others = sorted((m for m in _HELD if m is not self and m._data), key=lambda m: m._used)
        held = len(self._data) + sum(len(m._data) for m in others)
        for m in others:                    # the member being read stays, whatever its size
            if held <= HELD_MAX:
                break
            held -= len(m._data)
            m._drop()

    def _drop(self) -> None:
        """Let go of what was inflated; the next read starts at the member's first byte again."""
        if self._stream is not None:
            self._stream.close()
        self._stream, self._data = None, bytearray()


class _Stack:
    access = "file"            # the zip was staged whole at open

    def __init__(self, tif: tifffile.TiffFile, member: str, axes: str | None, background: int | None,
                 unit: str | None):
        self.tif = tif
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{member!r}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])    # dims that index pages
        self._page = page
        planes = int(np.prod(self._outer))
        if s.is_truncated and planes > 1:
            raise ValueError(f"{member!r}: series 0 has one page for its {planes} planes (shape {tuple(s.shape)}, "
                             f"axes {s.axes!r}; an ImageJ stack over 4 GiB), which this snippet does not read")
        self.dtype = np.dtype(s.dtype)
        self._ndim = len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        shape = tuple(int(s.shape[i]) for i in self._keep)
        offers = f"{member!r} has tifffile axes {s.axes!r} {tuple(s.shape)}, {self.dtype.name}"
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offers}, which do not map to czyx; set params.axes, one letter of czyx per "
                                 f"axis longer than 1 (and y, x): {len(shape)} letters for {shape}")
        elif not isinstance(axes, str) or len(axes) != len(shape):
            raise ValueError(f"params.axes {axes!r} does not have one letter for each of the {len(shape)} axes "
                             f"{shape}: {offers}")
        self.axes, self.shape = axes, shape     # check_array (run by the harness) checks the letters
        if background is not None:
            if isinstance(background, bool) or not isinstance(background, int):
                raise ValueError(f"params.background must be an integer id, got {background!r}")
            if self.dtype.kind not in "iu":
                raise ValueError(f"params.background is set, but {offers}: it names an id of an integer label "
                                 "file. Leave it out")
            lo, hi = np.iinfo(self.dtype).min, np.iinfo(self.dtype).max
            if not lo <= background <= hi:
                raise ValueError(f"params.background {background} is not an id {self.dtype.name} holds "
                                 f"({lo} to {hi}): {offers}")
        self._background = background or None   # 0 is the background already
        self.voxel_size_nm = _voxel_size(tif, self.axes, member, unit)

    def __del__(self):          # the harness never closes arrays; the member's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        within = tuple(idx[n:])
        if keys.size == 0:      # an empty run of planes: no page to decode
            empty = np.broadcast_to(np.zeros((), self.dtype), self._page)[within]
            return np.zeros(np.shape(keys) + empty.shape, self.dtype)
        with _LOCK:
            pages = [self.tif.asarray(key=int(k), series=0).reshape(self._page)[within] for k in np.ravel(keys)]
        out = np.stack(pages).reshape(np.shape(keys) + pages[0].shape)   # a new array, not a view of a page
        if self._background is not None:
            out[out == self._background] = 0
        return out


def _voxel_size(tif: tifffile.TiffFile, axes: str, member: str, unit: str | None) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say. `unit` is
    the binding's word for the unit of an ImageJ calibration whose own unit is not a length (`pixel`, or none)."""
    if unit is not None and unit not in UNITS:
        raise ValueError(f"params.unit must be one of {UNITS}, got {unit!r}")
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, stated = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and stated in NM:
                out[a] = float(v) * NM[stated]
        calibration = "is an OME-TIFF, whose pixel sizes carry their own units"
    elif tif.is_imagej:
        stated, tags = tif.imagej_metadata.get("unit"), tif.pages[0].tags
        per = {a: tags[tag].value if tag in tags else (0, 0)
               for a, tag in (("y", "YResolution"), ("x", "XResolution"))}
        spacing = tif.imagej_metadata.get("spacing")
        calibration = (f"has the ImageJ calibration unit {stated!r}, XResolution {per['x'][0]}/{per['x'][1]} and "
                       f"YResolution {per['y'][0]}/{per['y'][1]} pixels per unit, spacing {spacing!r}")
        if stated in NM and unit is not None and NM[stated] != NM[unit]:
            raise ValueError(f"params.unit {unit!r} is set, but {member!r} {calibration}: the file names its "
                             "unit itself. Leave it out")
        scale = NM.get(stated) or (NM[unit] if unit is not None else None)
        if scale is not None:
            for a, (num, den) in per.items():
                if num:
                    out[a] = den / num * scale
            if "z" in axes and spacing:
                out["z"] = float(spacing) * scale
    else:
        calibration = "has no ImageJ or OME metadata, so no calibration to give a unit to"
    if unit is not None and not (tif.is_imagej and out):
        raise ValueError(f"params.unit {unit!r} is set, but {member!r} {calibration}. Leave it out")
    return out or None


def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob) of `<zip url>::<member>`; the "::" is looked for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"expected <zip url>::<member or glob>, got {url!r}")
    return url[:i], url[i + 2:]


def _listed(names: list[str]) -> str:
    """The names, one per line; past NAMES_MAX the first of them and how many were left out."""
    shown = "".join(f"\n  {n}" for n in names[:NAMES_MAX])
    more = len(names) - NAMES_MAX
    return shown + (f"\n  ... and {more} more; a glob that matches fewer lists them all" if more > 0 else "")


def _folders(files: list[str]) -> str:
    """Every folder of the zip that holds files, one per line: how many files, how many of them TIFFs, and one
    of its names as an example of how they are written."""
    inside: dict[str, list[str]] = {}
    for n in files:
        inside.setdefault(n.rpartition("/")[0], []).append(n)
    lines = []
    for folder, names in sorted(inside.items()):
        tiffs = [n for n in names if n.lower().endswith(TIFF_ENDINGS)]
        lines.append(f"\n  {folder + '/' if folder else '(top level)'}  files: {len(names)}, TIFF: {len(tiffs)}, "
                     f"e.g. {(tiffs or names)[0].rpartition('/')[2]}")
    return "".join(lines)


def _member(names: list[str], pattern: str) -> str:
    """The one file member `pattern` names: its exact name, or an fnmatch glob (`*` crosses `/`) that matches a
    single member. Anything else raises with what the zip holds, so that a member can be chosen from the error."""
    files = sorted(n for n in names if not n.endswith("/"))
    if pattern in files:
        return pattern
    glob = any(ch in pattern for ch in GLOB_CHARS)
    matched = [n for n in files if fnmatchcase(n, pattern)] if glob else []
    if len(matched) == 1:
        return matched[0]
    if matched:
        raise ValueError(f"{pattern!r} matches {len(matched)} members of the zip and this snippet reads one per "
                         f"array; name one of them:{_listed(matched)}")
    folder = pattern.rpartition("/")[0]
    here = [n for n in files if n.rpartition("/")[0] == folder]
    if here and not any(ch in folder for ch in GLOB_CHARS):
        found = f"its folder {folder + '/' if folder else '(top level)'} holds:{_listed(here)}\nand "
    else:
        found = ""
    raise ValueError(f"no member of the zip {'matches' if glob else 'is named'} {pattern!r}; {found}the zip's "
                     f"{len(files)} files are in these folders (the url <zip url>::<folder>/* lists a folder's "
                     f"files):{_folders(files)}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"tiff-zip-staged-stack-krokicki-40 reads one zip member, got {len(src.urls)} urls")
    zip_url, pattern = _split(src.urls[0])
    path = str(io.fetch(zip_url))                      # the whole zip, staged once per job and cached
    with _LOCK:
        if path not in _ZIPS:
            _ZIPS[path] = zipfile.ZipFile(path)
        archive = _ZIPS[path]
        member = _member(archive.namelist(), pattern)
        info = archive.getinfo(member)
        # a stored member is read in place (zipfile seeks within it); a deflated one from its start, as far as needed
        fh = archive.open(info) if info.compress_type == zipfile.ZIP_STORED else _Inflated(archive, info)
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{member!r} is not a TIFF file ({e}); the TIFF members of its folder are the ones "
                             f"ending in .tif or .tiff, which the url <zip url>::{member.rpartition('/')[0]}/* "
                             "lists") from e
        return _Stack(tif, member, src.params.get("axes"), src.params.get("background"), src.params.get("unit"))
