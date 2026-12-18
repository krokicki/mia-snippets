"""A CSV table of particle centres that is a member of a gzip-compressed tar archive (one row per particle,
`X-Coordinate` and `Y-Coordinate` columns in micrograph pixels) as a label on the grid of the MRC micrograph it was
picked on, where that micrograph is itself a member of a second, large tar.gz: zyx (1, ny, nx) uint16, 0 for
background and the particle's 1-based row number at its centre pixel (or, with `radius`, in a disc around it). The
label is the one csv-points-targz-member-mrc-grid-i630 makes on a micrograph that is a plain file.

Two archives, read in two ways. The table archive is small (CryoPPP's Zenodo deposit holds the labels only): it is
staged whole with `io.fetch` and walked once per job, and every label that names it takes its table from that pass.
The micrograph archive is not (14 to 232 GB): only the micrograph's 1024-byte MRC header is wanted from it, for nx,
ny and nz. A gzip stream inflates only from its first byte, so the archive is inflated forward by range reads
through `io.open`, as mrc-targz-member-krokicki-161 reads it, up to the header of the member `micrograph` names and
no further. That walk is one per job as well: it notes the header of every member it passes, a later label takes a
member behind it from those notes and one ahead of it by walking on from where the last one stopped. Nothing is
kept of the bytes passed, and no pixel is read.

The table does not say whether its Y counts rows down from the first stored row or up from the last one, so the
binding has to: `y_axis`. `open_array` reads the table and the header and checks every row; the plane is painted
at the first `read` and kept.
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
from typing import Any, BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-points-targz-member-mrc-targz-grid-i760"
X, Y = "X-Coordinate", "Y-Coordinate"       # the columns read; every other column is ignored
Y_AXES = ("up", "down")
MRC_MODES = (0, 1, 2, 6, 12)                # the modes mrc-targz-member-krokicki-161 reads: this label pairs with it
RADIUS_MAX = 2048

# the table archive: staged whole
TABLES_MAX = 1 << 30                        # a table archive longer than this is not staged: it is not a labels archive
TABLE_MAX = 16 << 20                        # a coordinate table is kB; more than this is not one
KEEP_EACH = 1 << 20                         # a member up to this size is kept by the pass that indexes the archive
KEEP_ALL = 256 << 20                        # ... while the kept members together stay under this

# the micrograph archive: inflated forward by range reads
GZIP = 31                                   # zlib wbits: a gzip header and trailer around the deflate stream
STEP = 1 << 18                              # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                             # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20                         # the most compressed bytes asked of io at once: four 8 MiB range requests
TAR_READ = 1 << 18                          # inflated bytes tarfile takes at a time
RATIO_AFTER = 8 << 20                       # inflated bytes after which the compression ratio seen sizes the reads
HEAD = 1024                                 # an MRC header
NOTED = 216                                 # the bytes of it that are noted for a member passed: up to MACHST
GIB = 1 << 30
SEARCH_GIB, SEARCH_GIB_MAX = 2, 1024        # params.search_gib: its default and its largest value

FOLDERS, SHOWN, NEAR = 12, 3, 5             # what an error lists of the table archive: folders, names in each, near names
PASSED = 8                                  # ... and of the micrograph archive: names in each folder, in archive order
NEAR_MAX = 20000                            # names beyond which the nearest ones are not looked for (difflib's cost)


def _name(name: str) -> str:
    """A member name as it is compared: `./a/t.csv` and `a/t.csv` are one member."""
    return posixpath.normpath(name)


def _plain(url: str) -> bool:
    """Whether a url is a file's own: no `::`, which io reads as a zip member."""
    return "::" not in url[url.find("/", url.find("://") + 3):]


def _near(want: str, names: list[str]) -> list[str]:
    """The names most like the one asked for: the same file name in another folder, else the nearest by spelling."""
    base = posixpath.basename(want)
    near = [n for n in names if posixpath.basename(n) == base][:NEAR]
    if not near and len(names) <= NEAR_MAX:
        near = difflib.get_close_matches(want, names, n=NEAR, cutoff=0.6)
    return near


# ---------------------------------------------------------------------------------------------- the table archive

class _Tables:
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
        near = _near(want, names) if want is not None else []
        folders: dict[str, list[str]] = {}
        for n in names:
            folders.setdefault(posixpath.dirname(n), []).append(posixpath.basename(n))
        lines = [f"{folder + '/' if folder else '(top level)'} ({len(files)} file{'s' * (len(files) != 1)}): "
                 + ", ".join(files[:SHOWN]) + (", ..." if len(files) > SHOWN else "")
                 for folder, files in sorted(folders.items())[:FOLDERS]]
        more = f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else ""
        return ((f"Nearest names: {near}. " if near else "") + "Set params.member to the full name (folder/file) "
                f"of one of its {len(names)} files, by folder: " + "; ".join(lines) + more)


# ----------------------------------------------------------------------------------------- the micrograph archive

class _Inflate:
    """The inflated bytes of a gzip file, forward only and never held: compressed bytes come through io.open in
    reads sized by how far the walk has to go, and what is inflated is handed on and forgotten."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._where = io, url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self.size = self._fh.seek(0, 2)
        self._z = zlib.decompressobj(GZIP)
        self._buf, self._i = memoryview(b""), 0     # compressed bytes read and how many of them are used
        self.at = 0             # archive offset of the next compressed byte
        self.out = 0            # inflated bytes handed on
        self.aim = 0            # the inflated offset the walk is headed for
        self.ended = False      # the gzip stream's end was met

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._where), "rb")

    def _more(self) -> None:
        """Archive bytes from `at` on: about as many as the inflated bytes up to `aim` take at the ratio seen so
        far, between one block and MAX_READ, so a far member is reached in few large reads and a near one is not
        overshot by more than a block."""
        ratio = self.at / self.out if self.out >= RATIO_AFTER else 1.0
        want = min(max(int((self.aim - self.out) * ratio), 1), MAX_READ)
        end = min(self.size, -(-(self.at + want) // BLOCK) * BLOCK)
        self._fh.seek(self.at)
        try:
            data = self._fh.read(end - self.at)
        except NeedsFetch:      # a server that answers a range request with the whole file: staged whole, once
            self._fh = self._whole()
            self._fh.seek(self.at)
            data = self._fh.read(end - self.at)
        if len(data) != end - self.at:
            raise ValueError(f"{self._where}: {len(data)} bytes read at {self.at}, {end - self.at} asked for")
        self._buf, self._i = memoryview(data), 0

    def read(self, n: int) -> bytes:
        """The next n inflated bytes; fewer only at the stream's end."""
        kept, left = [], n
        while left and not self.ended:
            if self._i >= len(self._buf) and self.at < self.size:
                self._more()
            piece = self._buf[self._i:self._i + STEP]
            try:
                data = self._z.decompress(piece, left)
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream at byte {self.at} ({self.out} bytes inflated "
                                 f"before it; the file's first bytes are {self._first()}, a gzip file starts "
                                 f"1f8b): {e}; the last url must be the tar.gz archive that holds the "
                                 "micrograph") from None
            z = self._z
            used = len(piece) - len(z.unused_data if z.eof else z.unconsumed_tail)
            self._i, self.at, self.out, left = self._i + used, self.at + used, self.out + len(data), left - len(data)
            if data:
                kept.append(data)
            if z.eof:   # the end of one gzip member; a gzip file may hold several, one after another
                if len(self._buf) - self._i < 2 and self.at < self.size:
                    self._more()
                if bytes(self._buf[self._i:self._i + 2]) != b"\x1f\x8b":    # nothing, or padding that is no member
                    self.ended = True
                else:
                    self._z = zlib.decompressobj(GZIP)
            elif not data and not used and self.at >= self.size:
                raise ValueError(f"{self._where}: the gzip stream is cut short: the archive's {self.size} bytes "
                                 f"inflate to {self.out}, and the stream has not ended")
        return b"".join(kept)

    def _first(self) -> str:
        self._fh.seek(0)
        return self._fh.read(16).hex() or "none"


class _Member(NamedTuple):
    """What the walk notes of a member it passes."""
    size: int
    at: int             # compressed bytes of the archive read when its tar header was met: what reaching it costs
    head: bytes         # the first NOTED bytes of a regular member that is at least an MRC header long
    other: str | None   # for a member that is no regular file: what it is


class _Walk:
    """The members of a tar.gz in archive order, as far as the walk has come. It goes forward only, resumes where
    it stopped, and notes of every member its size, where it was met and the start of its MRC header."""

    def __init__(self, io: IO, url: str) -> None:
        self.url = url
        self._gz = _Inflate(io, url)
        self._tar: tarfile.TarFile | None = None
        self.members: dict[str, _Member] = {}       # by name, in archive order; the first of a name met twice
        self._ended = False
        self._error: Exception | None = None        # what ended the walk before the archive did

    def _step(self) -> None:
        """Note the next member, or that there is none."""
        gz = self._gz
        try:
            if self._tar is None:
                gz.aim = TAR_READ
                self._tar = tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ)
            info = self._tar.next()
            if info is None:
                self._ended = True
                return
            name, at, head, other = _name(info.name), gz.at, b"", None
            if info.isdir():
                return
            if not info.isreg() or info.issparse():
                other = (f"tar type {info.type!r}" + (", sparse" if info.issparse() else "") +
                         (f", a link to {info.linkname!r}" if info.linkname else ""))
            elif info.size >= HEAD:
                gz.aim = info.offset_data + HEAD
                head = self._tar.extractfile(info).read(NOTED)
            # the next tar header follows the member's data, padded to 512 bytes; reads are sized to reach it
            gz.aim = info.offset_data + -(-info.size // 512) * 512 + TAR_READ
            self.members.setdefault(name, _Member(info.size, at, head, other))
        except tarfile.TarError as e:
            first = "" if self.members else " (the gzip stream does not start with a tar header)"
            self._error = ValueError(f"{self.url}: the gzip stream does not hold a tar archive this snippet can "
                                     f"walk{first}: {e}; the last url must be the tar.gz archive that holds the "
                                     "micrograph")
            raise self._error from None
        except Exception as e:      # the job's byte cap, a request that failed for good, a broken gzip stream: the
            self._error = e         # tar reader may be left between two members, so the walk is not taken up again
            raise

    def find(self, want: str, micrograph: str, search_gib: int) -> _Member:
        """The member a binding names, walking on to it when it was not passed yet. A name that is not met within
        `search_gib` GiB of the archive, or not at all, fails with the members there are up to there."""
        limit = search_gib * GIB
        while want not in self.members:
            if self._error is not None:
                raise self._error
            if self._ended or self._gz.at >= limit:
                raise ValueError(self._absent(want, micrograph, search_gib))
            self._step()
        return self.members[want]

    def _absent(self, want: str, micrograph: str, search_gib: int) -> str:
        gz, names = self._gz, list(self.members)
        if self._ended:
            where = f"{self.url} has no member {micrograph!r} (the whole archive was walked: {gz.size} bytes)"
            further = ""
        else:
            where = (f"{self.url} has no member {micrograph!r} in its first {gz.at} bytes (of {gz.size}; the walk "
                     f"stops at the first member met past params.search_gib = {search_gib} GiB)")
            further = (" A member further in costs every compressed byte before it, for this label and for the raw "
                       "it pairs with; to look further, set params.search_gib higher (a reason is required).")
        if not names:
            return f"{where}. The archive holds no file up to there.{further}"
        near = _near(want, names)
        folders: dict[str, list[str]] = {}
        for n in names:                     # archive order, which is the order of what a member costs
            folders.setdefault(posixpath.dirname(n), []).append(n)
        lines = []
        for folder, files in list(folders.items())[:FOLDERS]:
            first, last = self.members[files[0]].at, self.members[files[-1]].at
            lines.append(f"{folder + '/' if folder else '(top level)'} ({len(files)} file{'s' * (len(files) != 1)}"
                         f", met at compressed bytes {first}..{last}): "
                         + ", ".join(posixpath.basename(n) for n in files[:PASSED])
                         + (", ..." if len(files) > PASSED else ""))
        more = f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else ""
        return (f"{where}. " + (f"Nearest names: {near}. " if near else "") + "Set params.micrograph to the full "
                f"name (folder/file) of the MRC the table was picked on, one of the {len(names)} files "
                f"{'the archive holds' if self._ended else 'met so far'}, by folder in archive order: "
                + "; ".join(lines) + more + "." + further)


_KNOWN: "weakref.WeakKeyDictionary[Any, dict[tuple[str, str], Any]]" = weakref.WeakKeyDictionary()


def _shared(io: IO, kind: str, url: str, make: Any) -> Any:
    """One reader of an archive for all the arrays of a job that name it. An `io` that cannot be a weak key has
    the archive read for each array (io still fetches its bytes once)."""
    try:
        known = _KNOWN.setdefault(io, {})
    except TypeError:
        known = {}
    if (kind, url) not in known:
        known[kind, url] = make()
    return known[kind, url]


def _tables(io: IO, url: str) -> _Tables:
    """The table archive at url, staged whole and walked once per job."""
    def make() -> _Tables:
        try:
            with io.open(url) as fh:        # its length, before all of it is asked for
                size = fh.seek(0, 2)
        except NeedsFetch:
            size = 0
        if size > TABLES_MAX:
            raise ValueError(f"{url}: {size} bytes. The archive that holds the table is staged whole, so it has to "
                             f"be the small one that holds the labels only (at most {TABLES_MAX} bytes; CryoPPP's "
                             "is https://zenodo.org/api/records/7934683/files/<EMPIAR>.tar.gz/content), not the "
                             "archive of the micrographs")
        return _Tables(io.fetch(url), url)
    return _shared(io, "tables", url, make)


def _grid(m: _Member, where: str) -> tuple[int, int, int]:
    """(nz, ny, nx) from the MRC header of a member, read as mrc-targz-member-krokicki-161 reads it."""
    if m.other is not None:
        raise ValueError(f"{where} is not a regular file stored in one piece ({m.other})")
    if m.size < HEAD:
        raise ValueError(f"{where}: {m.size} bytes, too short for an MRC header; params.micrograph must name the "
                         "MRC micrograph the table's coordinates are on")
    h = m.head
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{where}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; its first "
                         f"bytes are {h[:16].hex()}); params.micrograph must name the MRC micrograph the table's "
                         "coordinates are on (a TIFF or EER micrograph is not read)")
    if maps != (1, 2, 3):
        raise ValueError(f"{where}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    return nz, ny, nx


# ------------------------------------------------------------------------------------------------------ the label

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
    """(table archive url, micrograph archive url) of a binding: the micrograph archive as the one url with the
    table archive in params.archive, or the two as urls, the table archive first."""
    urls, named = list(src.urls), src.params.get("archive")
    forms = (f"{NAME} reads two tar.gz archives, the one that holds the coordinate table and the one that holds "
             "the micrograph the table is on: either urls [micrograph archive] with params.archive the table "
             "archive's url, or urls [table archive, micrograph archive] without params.archive")
    if named is None:
        if len(urls) != 2:
            raise ValueError(f"{forms}; got {len(urls)} url{'s' * (len(urls) != 1)} and no params.archive")
        tables, micrographs = urls
    else:
        if not (isinstance(named, str) and "://" in named and named == named.strip()):
            raise ValueError("params.archive must be the url of the tar.gz archive that holds the table "
                             f"(https://.../<name>.tar.gz), got {named!r}")
        if len(urls) != 1:
            raise ValueError(f"{forms}; got {len(urls)} urls with params.archive {named!r}: the table archive is "
                             "named twice or the micrograph archive is missing")
        tables, micrographs = named, urls[0]
    for url, what in ((tables, "params.member"), (micrographs, "params.micrograph")):
        if not _plain(url):
            raise ValueError(f"{url}: an archive's url is its own, without `::` (io reads that as a zip member); "
                             f"name its member with {what}")
    if tables == micrographs:
        raise ValueError(f"{tables} is named as the table archive and as the micrograph archive. {forms}; the "
                         "table archive is staged whole, so it is the small one that holds the labels only")
    return tables, micrographs


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    y_axis, radius, search_gib = p.get("y_axis"), p.get("radius", 0), p.get("search_gib", SEARCH_GIB)
    if y_axis not in Y_AXES:
        raise ValueError(f"params.y_axis must be one of {Y_AXES}, got {y_axis!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels, 0..{RADIUS_MAX}, got {radius!r}")
    if isinstance(search_gib, bool) or not isinstance(search_gib, int) or not 1 <= search_gib <= SEARCH_GIB_MAX:
        raise ValueError(f"params.search_gib must be a whole number of GiB, 1..{SEARCH_GIB_MAX}, got {search_gib!r}")
    tables, micrographs = _sources(src)
    table = _tables(io, tables).table(p.get("member"))      # the small archive first: its errors cost little
    where = f"{tables} member {p['member']}"
    micrograph = p.get("micrograph")
    if not (isinstance(micrograph, str) and micrograph):
        stem = posixpath.splitext(posixpath.basename(_name(p["member"])))[0]
        raise ValueError(f"params.micrograph is needed: the full name, in {micrographs}, of the MRC micrograph that "
                         f"table {p['member']!r} was picked on, got {micrograph!r}. CryoPPP names a micrograph "
                         f"after its table: <EMPIAR>/micrographs/{stem}.mrc. A name the archive does not hold is "
                         "answered with the names it does hold, as far as params.search_gib lets the walk go")
    walk = _shared(io, "walk", micrographs, lambda: _Walk(io, micrographs))
    member = walk.find(_name(micrograph), micrograph, search_gib)
    on = f"{micrographs} member {micrograph}"
    return _Points(table, where, _grid(member, on), on, y_axis, radius)
