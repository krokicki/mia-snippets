"""A CSV table of particle centres that is a member of a gzip-compressed tar archive (one row per particle,
`X-Coordinate` and `Y-Coordinate` columns in micrograph pixels) as a label on the grid of the MRC micrograph it was
picked on: zyx (1, ny, nx) uint16, 0 for background and the particle's 1-based row number at its centre pixel (or,
with `radius`, in a disc around it). The label is what csv-points-mrc-grid makes of a table that is a plain file.

The archive and the micrograph: either the micrograph as the one url and the archive's url in `archive` (for a record
whose hosts do not include the archive's: a binding's urls are on the record's hosts), or two urls, the archive and
then the micrograph. The table is named by `member`, its full name in the tar. A tar.gz has
no index and inflates only from its first byte, so the archive is staged whole with `io.fetch` and walked once per
job: that one pass keeps the bytes of every small member, and every later label of the job that names the same
archive takes its table from them, with no further request and no further inflation. Only the micrograph's
1024-byte header is read, for nx, ny and nz. The table does not say whether its Y counts rows down from the first
stored row or up from the last one, so the binding has to: `y_axis`. `open_array` reads the header and the table
(no pixels) and checks every row; the plane is painted at the first `read` and kept.
"""
import csv
import difflib
import gzip
import math
import posixpath
import struct
import tarfile
import weakref
import zlib
from pathlib import Path
from typing import Any

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

X, Y = "X-Coordinate", "Y-Coordinate"       # the columns read; every other column is ignored
Y_AXES = ("up", "down")
MRC_MODES = (0, 1, 2, 6, 12)                # the modes mrc-http-3 reads: this label pairs with what it opens
TABLE_MAX = 16 << 20                        # a coordinate table is kB; more than this is not one
RADIUS_MAX = 2048
KEEP_EACH = 1 << 20                         # a member up to this size is kept by the pass that indexes the archive
KEEP_ALL = 256 << 20                        # ... while the kept members together stay under this
FOLDERS, SHOWN, NEAR = 12, 3, 5             # what an error lists: folders, names in each, names like the one asked
NEAR_MAX = 20000                            # names beyond which the nearest ones are not looked for (difflib's cost)


def _name(name: str) -> str:
    """A member name as it is compared: `./a/t.csv` and `a/t.csv` are one member."""
    return posixpath.normpath(name)


class _Archive:
    """One staged tar.gz, walked once: the size of every regular member, and the bytes of the small ones."""

    def __init__(self, path: Path, url: str) -> None:
        self.path, self.url = path, url
        self.sizes: dict[str, int] = {}     # regular members by name
        self.other: dict[str, str] = {}     # members that are no regular file (links, sparse files): what they are
        self.twice: set[str] = set()        # names the tar holds more than once
        self._kept: dict[str, bytes] = {}
        with open(path, "rb") as fh:
            magic = fh.read(2)
        if magic != b"\x1f\x8b":
            raise ValueError(f"{url}: not a gzip file (its first bytes are {magic.hex() or 'none'}, a gzip file "
                             "starts 1f8b); params.archive (or the first of two urls) must be the tar.gz archive that "
                             "holds the table")
        self._walk(None)

    def _walk(self, only: str | None) -> bytes | None:
        """One pass over the archive. Without `only`: index every member and keep the small ones. With it: the
        bytes of that member, the pass ending there."""
        kept = 0
        try:
            with gzip.open(self.path, "rb") as gz, tarfile.open(fileobj=gz, mode="r|") as tar:
                for info in tar:
                    name = _name(info.name)
                    if info.isdir():
                        continue
                    if not info.isreg() or info.issparse():
                        self.other[name] = (f"tar type {info.type!r}" + (", sparse" if info.issparse() else "") +
                                            (f", a link to {info.linkname!r}" if info.linkname else ""))
                        continue
                    if only is not None:
                        if name == only:
                            return tar.extractfile(info).read()
                        continue
                    if name in self.sizes:
                        self.twice.add(name)
                        self._kept.pop(name, None)
                    self.sizes[name] = info.size
                    if name not in self.twice and info.size <= KEEP_EACH and kept + info.size <= KEEP_ALL:
                        self._kept[name] = tar.extractfile(info).read()
                        kept += info.size
        except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
            raise ValueError(f"{self.url}: not a gzip-compressed tar archive this snippet can walk: "
                             f"{type(e).__name__}: {e}") from None
        return None

    def table(self, member: Any) -> bytes:
        """The bytes of the member a binding names; a name that does not fit fails with the names there are."""
        if not (isinstance(member, str) and member):
            raise ValueError(f"params.member is needed: the full name of the coordinate table in {self.url}, got "
                             f"{member!r}. {self._offer(None)}")
        name = _name(member)
        if name in self.other:
            raise ValueError(f"{self.url}: member {member!r} is not a regular file stored in one piece "
                             f"({self.other[name]}). {self._offer(name)}")
        if name not in self.sizes:
            raise ValueError(f"{self.url} has no member {member!r}. {self._offer(name)}")
        if name in self.twice:
            raise ValueError(f"{self.url}: the tar holds member {member!r} more than once; which of them is the "
                             "table is not this snippet's to choose")
        if self.sizes[name] > TABLE_MAX:
            raise ValueError(f"{self.url}: member {member!r} is {self.sizes[name]} bytes, more than {TABLE_MAX}: "
                             f"not a coordinate table of one micrograph. {self._offer(name)}")
        if name not in self._kept:          # larger than KEEP_EACH, or past KEEP_ALL: a pass of its own
            data = self._walk(name)
            if data is None:
                raise ValueError(f"{self.url}: member {member!r} was there on the first pass and not on the second")
            return data
        return self._kept[name]

    def _offer(self, want: str | None) -> str:
        """What the archive holds, for an error: the names nearest the one asked for, then per folder the number
        of files and the first of them."""
        names = sorted(self.sizes)
        if not names:
            return "The archive holds no regular file."
        near: list[str] = []
        if want is not None:
            base = posixpath.basename(want)
            near = [n for n in names if posixpath.basename(n) == base][:NEAR]
            if not near and len(names) <= NEAR_MAX:
                near = difflib.get_close_matches(want, names, n=NEAR, cutoff=0.6)
        folders: dict[str, list[str]] = {}
        for n in names:
            folders.setdefault(posixpath.dirname(n), []).append(posixpath.basename(n))
        lines = [f"{folder + '/' if folder else '(top level)'} ({len(files)} file{'s' * (len(files) != 1)}): "
                 + ", ".join(files[:SHOWN]) + (", ..." if len(files) > SHOWN else "")
                 for folder, files in sorted(folders.items())[:FOLDERS]]
        more = f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else ""
        return ((f"Nearest names: {near}. " if near else "") + "Set params.member to the full name (folder/file) "
                f"of one of its {len(names)} files, by folder: " + "; ".join(lines) + more)


_ARCHIVES: "weakref.WeakKeyDictionary[Any, dict[str, _Archive]]" = weakref.WeakKeyDictionary()


def _archive(io: IO, url: str) -> _Archive:
    """The archive at url, staged whole and walked once for all the arrays of a job that name it. An `io` that
    cannot be a weak key has it walked for each array (io.fetch still stages it once)."""
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the archive's url is its own, without `::` (io reads that as a zip "
                         "member); name the table with params.member")
    try:
        known = _ARCHIVES.setdefault(io, {})
    except TypeError:
        known = {}
    if url not in known:
        known[url] = _Archive(io.fetch(url), url)
    return known[url]


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _grid(io: IO, url: str) -> tuple[int, int, int]:
    """(nz, ny, nx) from an MRC header, read as mrc-http-3 reads it."""
    h = _head(io, url, 1024)
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; its first "
                         f"bytes are {h[:16].hex()}); the last url must be the micrograph the table's "
                         "coordinates are on")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    return nz, ny, nx


def _centres(data: bytes, where: str) -> list[tuple[float, float]]:
    """(x, y) of every data row, in file order; [] for a table with only its header line."""
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL bytes: a binary file")
    except UnicodeError:
        raise ValueError(f"{where}: not a text table (its first bytes are {data[:16].hex()}); params.member must "
                         "name the CSV") from None
    rows = [r for r in csv.reader(text.splitlines()) if any(cell.strip() for cell in r)]
    header = [cell.strip() for cell in rows[0]] if rows else []
    if header.count(X) != 1 or header.count(Y) != 1:
        raise ValueError(f"{where}: the header line needs one {X!r} and one {Y!r} column, got "
                         f"{[c[:40] for c in header[:20]]}")
    ix, iy = header.index(X), header.index(Y)
    out = []
    for n, row in enumerate(rows[1:], 1):
        try:
            x, y = float(row[ix]), float(row[iy])
        except (IndexError, ValueError):
            raise ValueError(f"{where}: data row {n} has no number in {X!r} / {Y!r}: {row[:20]}") from None
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"{where}: data row {n} has a non-finite coordinate: {row[:20]}")
        out.append((x, y))
    return out


class _Points:
    axes: str = "zyx"
    access: str = "file"        # the table is read at open; reads cost no bytes
    dtype: np.dtype = np.dtype("uint16")
    voxel_size_nm: dict[str, float] | None = None       # the table has none

    def __init__(self, table: bytes, where: str, grid: tuple[int, int, int], micrograph: str, y_axis: str,
                 radius: int) -> None:
        nz, ny, nx = grid
        if nz != 1:
            raise ValueError(f"{micrograph}: {nz} sections; a coordinate table is one micrograph's, with no z")
        self.shape: tuple[int, ...] = (1, ny, nx)
        self._radius = radius
        self._plane: np.ndarray | None = None
        centres = _centres(table, where)
        if len(centres) > 65535:
            raise ValueError(f"{where}: {len(centres)} particles exceed uint16 ids")
        self._pixels: list[tuple[int, int]] = []        # (row, column) of particle k + 1
        seen: dict[tuple[int, int], int] = {}
        for n, (x, y) in enumerate(centres, 1):
            if not (0 <= x < nx and 0 <= y < ny):
                raise ValueError(f"{where}: data row {n} is at x {x:g} y {y:g}, outside the {nx}x{ny} micrograph "
                                 f"{micrograph}")
            # coordinates are pixel indices: column floor(x); row floor(y) from the first stored row (down) or
            # from the last one (up)
            at = (ny - 1 - math.floor(y) if y_axis == "up" else math.floor(y)), math.floor(x)
            if at in seen:
                raise ValueError(f"{where}: data rows {seen[at]} and {n} are the same pixel (x {x:g} y {y:g}); "
                                 "one of the two particles would be lost")
            seen[at] = n
            self._pixels.append(at)

    def _paint(self) -> np.ndarray:
        """The label plane: id k at the centre pixel of particle k; with a radius, at every pixel whose distance
        to that centre pixel is <= radius, a pixel in reach of several going to the nearest (lowest id on a tie)."""
        _, ny, nx = self.shape
        out = np.zeros((ny, nx), self.dtype)
        r = self._radius
        if r == 0:
            for k, (row, col) in enumerate(self._pixels, 1):
                out[row, col] = k
            return out
        nearest = np.full((ny, nx), np.iinfo(np.int32).max, np.int32)      # squared distance to the id's centre
        for k, (row, col) in enumerate(self._pixels, 1):
            ys, xs = slice(max(row - r, 0), min(row + r + 1, ny)), slice(max(col - r, 0), min(col + r + 1, nx))
            yy, xx = np.ogrid[ys, xs]
            d = ((yy - row) ** 2 + (xx - col) ** 2).astype(np.int32)
            take = (d <= r * r) & (d < nearest[ys, xs])
            nearest[ys, xs][take] = d[take]
            out[ys, xs][take] = k
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if self._plane is None:
            self._plane = self._paint()
        part = np.array(self._plane[y, x])
        if isinstance(z, slice):
            return np.stack([part] * len(range(1)[z])) if range(1)[z] else np.zeros((0,) + part.shape, self.dtype)
        range(1)[z]                 # IndexError when out of range, like numpy
        return part


def _sources(src: Source) -> tuple[str, str]:
    """(archive url, micrograph url) of a binding: the micrograph as the one url with the archive in
    params.archive, or the two as urls, archive first."""
    urls, named = list(src.urls), src.params.get("archive")
    forms = ("csv-points-targz-member-mrc-grid-i630 reads a tar.gz archive that holds the coordinate table and the "
             "micrograph the table is on: either urls [micrograph] with params.archive the archive's url, or "
             "urls [archive, micrograph] without params.archive")
    if named is None:
        if len(urls) != 2:
            raise ValueError(f"{forms}; got {len(urls)} url{'s' * (len(urls) != 1)} and no params.archive")
        return urls[0], urls[1]
    if not (isinstance(named, str) and "://" in named and named == named.strip()):
        raise ValueError(f"params.archive must be the url of the tar.gz archive (https://.../<name>.tar.gz), got "
                         f"{named!r}")
    if len(urls) != 1:
        raise ValueError(f"{forms}; got {len(urls)} urls with params.archive {named!r}: the archive is named "
                         "twice or the micrograph is missing")
    return named, urls[0]


def open_array(src: Source, io: IO) -> Array:
    y_axis, radius = src.params.get("y_axis"), src.params.get("radius", 0)
    if y_axis not in Y_AXES:
        raise ValueError(f"params.y_axis must be one of {Y_AXES}, got {y_axis!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels, 0..{RADIUS_MAX}, got {radius!r}")
    archive, micrograph = _sources(src)
    table = _archive(io, archive).table(src.params.get("member"))
    where = f"{archive} member {src.params['member']}"
    return _Points(table, where, _grid(io, micrograph), micrograph, y_axis, radius)
