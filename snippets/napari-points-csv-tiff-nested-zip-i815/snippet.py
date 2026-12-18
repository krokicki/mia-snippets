"""A label only: the points of one napari points table (CSV), marked on the grid of the TIFF stack they annotate,
where the table and the TIFF are members of a zip that is itself a member of another zip.

A napari points table is comma-separated text whose first line names the columns:

    index,axis-0,axis-1,axis-2
    0.0,43.0,69.73703067216599,160.86481413312237

Columns are placed by their names. `axis-0`, `axis-1` and `axis-2` are a point's z, y, x as voxel indices of the
stack the table annotates (napari's data coordinates: a whole number is the centre of a voxel), so a point marks
the voxel floor(coordinate + 0.5) with its 1-based row number; every other voxel is 0. No other column is read.

`urls` are exactly one table and exactly one TIFF, in either order (the grid is the url that ends in .tif or
.tiff), each written `<outer zip url>::<inner zip member>::<member of the inner zip>`. `io` does not read a member
of a member, so the snippet opens the inner zip `<outer zip url>::<inner zip member>` itself: by range when the
outer zip stores it, staged whole with `io.fetch` when it is deflated there, and reads the two members from it
with `zipfile`. Of the TIFF only the header is used (the shape of its first series and what it says of the voxel
size); no pixel is decoded. `read` paints only the region it is asked for.
"""
import csv
import math
import zipfile
from io import BufferedReader, BytesIO, RawIOBase, StringIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "napari-points-csv-tiff-nested-zip-i815"
TABLE_MAX = 64 << 20            # a row is 30 to 70 bytes; more than this is not one stack's points
TIFF_MAX = 1 << 30              # a TIFF in a zip in a zip is inflated whole to reach its header
FOLDERS = 24                    # folders of a zip that an error lists at most ...
NAMES = 4                       # ... with this many of the first names of each kind of file
LISTED = 40                     # columns or members that an error lists at most
AXES = ("axis-0", "axis-1", "axis-2")           # the columns of a point's z, y, x
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
EXPECTED = ("this snippet reads a napari points table: comma-separated text whose first line names the columns, "
            "'axis-0', 'axis-1' and 'axis-2' among them (a point's z, y, x in voxels of the stack it annotates), and "
            "one point per line after it")
URLS = ("urls are exactly one points table (CSV) and exactly one TIFF stack (.tif or .tiff), the stack whose grid "
        "the points are marked on (the one the paired raw reads), each written "
        "<outer zip url>::<inner zip member>::<member of the inner zip>")
Index = int | slice


def _parts(url: str) -> list[str]:
    """[file url, member, member of that member, ...]: split at the '::' of the path, as `io` splits a url (not at
    the '::' of an IPv6 host)."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return [url] if at < 0 else [url[:at]] + url[at + 2:].split("::")


def _kind(url: str) -> str:
    """The name a url ends in, which says what it is: its last member, or the path of a plain url without a query."""
    parts = _parts(url)
    return parts[-1] if len(parts) > 1 else parts[0].partition("?")[0].rstrip("/")


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _junk(name: str) -> bool:
    """A macOS AppleDouble copy: `__MACOSX/<path>/._<name>` or `<path>/._<name>`. It has the name and the extension
    of the file it shadows and none of its content."""
    return name.startswith("__MACOSX/") or "/__MACOSX/" in name or _base(name).startswith("._")


def _is_tiff(name: str) -> bool:
    return name.lower().endswith((".tif", ".tiff"))


def _some(names: list[str], most: int = LISTED) -> str:
    return ", ".join(names[:most]) + (f", … ({len(names)} in all)" if len(names) > most else "") or "none"


def _offers(names: list[str]) -> str:
    """What a zip holds, for an error: its folders, each with its file counts by extension and its first names."""
    files = sorted(n for n in names if not n.endswith("/") and not _junk(n))
    left = sum(1 for n in names if not n.endswith("/") and _junk(n))
    folders: dict[str, dict[str, list[str]]] = {}
    for n in files:
        folder, _, base = n.rpartition("/")
        ext = "." + base.rpartition(".")[2].lower() if "." in base else "(no extension)"
        folders.setdefault(folder + "/" if folder else "", {}).setdefault(ext, []).append(base)
    shown = []
    for folder, kinds in list(folders.items())[:FOLDERS]:
        shown.append(f"{folder!r}: " + "; ".join(
            f"{len(found)} {ext} ({_some(found, NAMES)})" for ext, found in kinds.items()))
    more = f" | … ({len(folders)} folders in all)" if len(folders) > FOLDERS else ""
    apple = f" ({left} macOS AppleDouble copies, under __MACOSX/ or named ._*, are left out)" if left else ""
    return (f"{len(files)} file(s) in {len(folders)} folder(s){apple}: " + " | ".join(shown) + more) if files \
        else f"no file{apple}"


class _Zips:
    """The inner zips of one open, each opened once (the table and its TIFF are usually in the same one) and closed
    when the open is over: only the table's rows and the TIFF's header outlive it."""

    def __init__(self, io: IO) -> None:
        self._io = io
        self._open: dict[str, tuple[BinaryIO, zipfile.ZipFile]] = {}

    def close(self) -> None:
        for base, z in self._open.values():
            z.close()
            base.close()
        self._open.clear()

    def zip(self, url: str) -> zipfile.ZipFile:
        """The zip at `url`, a plain url or `<outer zip url>::<inner zip member>`: by range when it can be, else
        staged whole with `io.fetch` (a deflated inner zip, a server without Range)."""
        if url in self._open:
            return self._open[url][1]
        parts = _parts(url)
        try:
            try:
                base: BinaryIO = self._io.open(url)
            except NeedsFetch:
                base = open(self._io.fetch(url), "rb")
        except KeyError:
            if len(parts) < 2:
                raise
            files = [repr(n) for n in self._io.list(parts[0]) if not n.endswith("/")]
            raise ValueError(f"{parts[0]} has no member {parts[1]!r}; it holds: {_some(files)}. {URLS}") from None
        if isinstance(base, RawIOBase):         # range reads: one buffer of a block serves zipfile's small reads
            base = BufferedReader(base, 1 << 20)
        try:
            z = zipfile.ZipFile(base)
        except zipfile.BadZipFile as e:
            base.close()
            raise ValueError(f"{url} is not a zip ({e}); {URLS}") from None
        self._open[url] = (base, z)
        return z

    def file(self, url: str, what: str, most: int) -> BinaryIO:
        """The file at `url` as a seekable binary file. A member of a zip in a zip is read whole from the inner zip
        (inflated and CRC-checked by zipfile; at most `most` bytes); a plain url or a member of a plain zip is read
        through `io`, by range when it can be."""
        parts = _parts(url)
        if len(parts) > 3:
            raise ValueError(f"{url} names a member {len(parts) - 1} zips deep; this snippet reads a member of a "
                             f"zip in a zip. {URLS}")
        if _junk(parts[-1]) and len(parts) > 1:
            raise ValueError(f"{url} is a macOS AppleDouble copy (under __MACOSX/ or named ._*), not {what}: it has "
                             f"the name of the file it shadows and none of its content. Bind "
                             f"{_base(parts[-1]).removeprefix('._')!r} in its own folder")
        if len(parts) < 3:
            try:
                try:
                    return self._io.open(url)
                except NeedsFetch:
                    return open(self._io.fetch(url), "rb")
            except KeyError:
                if len(parts) < 2:
                    raise
                raise ValueError(f"{parts[0]} has no member {parts[1]!r}, bound as {what}; it holds "
                                 f"{_offers(self._io.list(parts[0]))}. {URLS}") from None
        container, member = f"{parts[0]}::{parts[1]}", parts[2]
        z = self.zip(container)
        info = z.NameToInfo.get(member)
        if info is None or info.is_dir():
            raise ValueError(f"{container} has no file {member!r}, bound as {what}; it holds "
                             f"{_offers(z.namelist())}. {URLS}")
        if info.file_size > most:
            raise ValueError(f"{url} is {info.file_size:,} bytes, more than the {most:,} this snippet reads whole "
                             f"from a zip in a zip for {what}")
        try:
            return BytesIO(z.read(info))
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as e:    # a bad CRC, an unknown method, a password
            raise ValueError(f"{url} cannot be read from its zip ({e})") from None


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file does not say (a plain
    TIFF's resolution tags describe print size, not voxels)."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


class _Grid:
    """What a TIFF's header says of its stack: the z, y, x sizes and, where it says so, the size of a voxel. The
    axes are those `tiff-nested-zip-member-krokicki-241` presents of the same file: tifffile's series 0 without its
    axes of size 1 other than y and x, a plain multi-page TIFF's pages being z."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); {URLS}") from None
        with tif:
            s = tif.series[0]
            page = tuple(s.keyframe.shape)
            offered = f"tifffile reads {url} as axes {s.axes!r}, shape {tuple(s.shape)}"
            planes = int(np.prod(s.shape[:len(s.shape) - len(page)]))
            if tuple(s.shape[len(s.shape) - len(page):]) != page or s.is_truncated or len(s.pages) != planes:
                raise ValueError(f"{offered}, with pages of shape {page} and {len(s.pages)} of them: not one page "
                                 "per plane (one IFD for several planes, as ImageJ writes a stack over 4 GiB, or a "
                                 "file cut short), so the grid the raw presents cannot be told from the header")
            kept = [(AXIS.get(a, "?"), int(n)) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
            letters = [a for a, _ in kept]
            if "?" in letters or len(set(letters)) != len(letters) or not {"z", "y", "x"} <= set(letters):
                raise ValueError(f"{offered}: without its axes of size 1 that is {''.join(letters)!r}, not a stack "
                                 "with a z, a y and an x axis (and at most a channel axis). The table gives each "
                                 "point a z, a y and an x, so the points cannot be placed on it")
            sizes = dict(kept)
            self.url = url
            self.shape: tuple[int, int, int] = (sizes["z"], sizes["y"], sizes["x"])
            self.stored = f"{s.axes} {tuple(s.shape)}"
            self.voxel_nm: dict[str, float] | None = _voxel_size(tif)


def _coordinate(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Table:
    """Every point of one table: its z y x and the line it is on."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        data = fh.read(TABLE_MAX + 1)
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one stack's points; {EXPECTED}")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
        header: list[str] | None = None
        where: list[int] = []                   # the header's positions of axis-0, axis-1, axis-2
        lines: list[int] = []
        coords: list[tuple[float, float, float]] = []
        reader = csv.reader(StringIO(text, newline=""))
        while True:
            try:
                fields = next(reader)
            except StopIteration:
                break
            except csv.Error as e:
                raise ValueError(f"{url} line {reader.line_num}: not CSV ({e}); {EXPECTED}") from None
            cells, number = [f.strip() for f in fields], reader.line_num
            if not any(cells):
                continue                        # a blank line
            if header is None:
                header = cells
                columns = f"its columns are: {_some([repr(c) for c in cells])}"
                more = sorted({c for c in cells if c.startswith("axis-") and c[5:].isdigit()} - set(AXES))
                missing = [a for a in AXES if cells.count(a) != 1]
                if missing:
                    raise ValueError(f"{url} line {number}: the first line does not name exactly one column "
                                     f"{' and '.join(repr(a) for a in missing)}; {columns}. {EXPECTED}")
                if more:
                    raise ValueError(f"{url} line {number}: the table also has the column(s) {', '.join(more)}: its "
                                     f"points have {3 + len(more)} dimensions, and this snippet marks points of "
                                     f"three (z, y, x) on a zyx grid; {columns}")
                where = [cells.index(a) for a in AXES]
                continue
            zyx = [_coordinate(cells[k]) if k < len(cells) else None for k in where]
            if len(cells) != len(header):
                found = f"it has {len(cells)} cells and the first line names {len(header)} columns"
            elif None in zyx:
                found = f"its axis-0, axis-1, axis-2 {[cells[k] for k in where]} are not three finite numbers"
            else:
                coords.append((zyx[0], zyx[1], zyx[2]))
                lines.append(number)
                continue
            raise ValueError(f"{url} line {number}: {','.join(cells)[:120]!r}: {found}; {EXPECTED}")
        if header is None:
            raise ValueError(f"{url}: no lines, so no column names; {EXPECTED}")
        self.url, self.columns = url, header
        self.coords = np.array(coords, np.float64).reshape(-1, 3)
        self.lines = np.array(lines, np.int64)


class _Points:
    """A zyx label: each point's 1-based row number at its voxel; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, at: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.n_points = len(at)
        self.dtype: np.dtype = np.dtype("uint16" if self.n_points <= 65535 else "uint32")
        self._at = at                           # (points, 3): the z y x voxel of each row, in row order
        self._ids = np.arange(1, self.n_points + 1, dtype=self.dtype)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        index = [region.get(a, slice(None)) for a in self.axes]
        picked = [np.arange(n)[i] for n, i in zip(self.shape, index)]       # an int out of range raises
        out = np.zeros(tuple(p.size for p in picked), self.dtype)
        inside = np.ones(self.n_points, bool)
        places = []
        for k, (n, p) in enumerate(zip(self.shape, picked)):
            place = np.full(n, -1, np.int64)        # where each index of the axis lands in the region, -1: not in it
            place[p.ravel()] = np.arange(p.size)
            places.append(place[self._at[:, k]])
            inside &= places[-1] >= 0
        out[places[0][inside], places[1][inside], places[2][inside]] = self._ids[inside]
        return out.reshape(tuple(n for p in picked for n in p.shape))       # an axis indexed by an int is dropped


def open_array(src: Source, io: IO) -> Array:
    zips = _Zips(io)
    try:
        kinds = [_kind(u) for u in src.urls]
        grids = [u for u, k in zip(src.urls, kinds) if _is_tiff(k)]
        tables = [u for u, k in zip(src.urls, kinds) if not _is_tiff(k) and not k.lower().endswith(".zip")]
        if len(grids) != 1 or len(tables) != 1 or len(src.urls) != 2:
            held = ""
            for u, k in zip(src.urls, kinds):       # a url that stops at a zip: say what the zip holds
                if k.lower().endswith(".zip") and len(_parts(u)) <= 2:
                    held += f". {u} holds {_offers(zips.zip(u).namelist())}"
            raise ValueError(f"{NAME}: {URLS}; got {len(grids)} TIFF url(s), {len(tables)} table url(s) and "
                             f"{len(src.urls) - len(grids) - len(tables)} zip url(s): "
                             f"{', '.join(src.urls) or 'no urls'}{held}")
        with zips.file(grids[0], "the TIFF stack", TIFF_MAX) as fh:
            grid = _Grid(fh, grids[0])
        with zips.file(tables[0], "the points table", TABLE_MAX) as fh:
            table = _Table(fh, tables[0])
    finally:
        zips.close()
    coord, line = table.coords, table.lines

    def row(i: int) -> str:
        z, y, x = coord[i].tolist()
        return f"line {int(line[i])} (row {i + 1}, axis-0 {z:g}, axis-1 {y:g}, axis-2 {x:g})"

    # napari's data coordinates: a whole number is the centre of a voxel, so a point goes to the nearest centre.
    at = np.floor(coord + 0.5)
    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(grid.shape)), axis=1))
    if outside.size:
        found = ", ".join(f"{a} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, a in enumerate(AXES))
        spans = ", ".join(f"{a} -0.5 to {n - 0.5:g}" for a, n in zip(AXES, grid.shape))
        raise ValueError(f"{outside.size} of the {len(coord)} points of {table.url} lie outside the grid of "
                         f"{grid.url} (zyx {list(grid.shape)}, stored as {grid.stored}), the first "
                         f"{row(int(outside[0]))}. The grid covers {spans} (below the upper end), and the table's "
                         f"points run {found}. A point outside the grid is refused, not dropped: the table does "
                         "not annotate this stack, or its axis-0, axis-1, axis-2 are not voxel indices in z, y, x")
    at = at.astype(np.int64)
    flat = (at[:, 0] * grid.shape[1] + at[:, 1]) * grid.shape[2] + at[:, 2]
    order = np.argsort(flat, kind="stable")
    same = np.flatnonzero(flat[order][1:] == flat[order][:-1])
    if same.size:
        a, b = int(order[same[0]]), int(order[same[0] + 1])
        raise ValueError(f"two points of {table.url} fall in one voxel, zyx {at[a].tolist()}: {row(a)} and {row(b)}; "
                         "a voxel holds one row number, so one of them would be lost")
    return _Points(grid.shape, grid.voxel_nm, at)
