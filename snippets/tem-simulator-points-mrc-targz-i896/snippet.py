"""A label only. The particle positions that TEM-simulator was given (its particle coordinate files: a `N C` line,
then one `x y z phi theta psi` row per particle, in nm from the centre of the sample) marked on the grid of the
tomogram that was reconstructed from the simulated tilt series, where the tables and the tomogram are members of
one tar.gz archive: zyx uint16 of the tomogram's shape, 0 for background and each particle's 1-based number at its
voxel (or, with `radius`, in a ball around it). Written for the TomoTwin simulations (Zenodo 6637357):

    tomo_simulation_gen/gen_01.<timestamp>/tiltseries_rec.mrc           the tomogram, 512 x 512 x 200 float32
    tomo_simulation_gen/gen_01.<timestamp>/coords/1avo_coords.txt       100 particles of PDB 1avo
    tomo_simulation_gen/gen_01.<timestamp>/coords/fiducial_coords.txt   ... one table per kind of particle

One url, the archive. A gzip stream inflates only from its first byte and a tar is listed only by walking it, so
the archive is inflated forward by range reads through `io.open` (the blocks mrc-targz-member-krokicki-161 reads
for the raw are the same ones, fetched once), up to the end of the tomogram's folder and no further. That walk is
one per job: it notes of every member it passes its size and its first bytes (all of a small member, the MRC
header of a large one), a later label takes what it needs from those notes and walks on only for a folder further
in. Nothing else is kept of the bytes passed, and no voxel of the tomogram is read.

Where a particle goes was measured on the tested archive (README): voxel = floor(n / 2 + s / voxel size) with
s = -y for the column, +x for the row and +z for the section, the voxel size being the MRC header's.
"""
import fnmatch
import math
import posixpath
import struct
import tarfile
import weakref
import zlib
from typing import Any, BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tem-simulator-points-mrc-targz-i896"
MRC_MODES = {0: 1, 1: 2, 2: 4, 6: 2, 12: 2}     # the modes mrc-targz-member-krokicki-161 reads: bytes per voxel
MRC_ENDS = (".mrc", ".rec", ".map")             # what the default volume's name ends in, as that snippet's does
RADIUS_MAX = 512

GZIP = 31                   # zlib wbits: a gzip header and trailer around the deflate stream
STEP = 1 << 18              # compressed bytes handed to zlib in one call
BLOCK = 1 << 20             # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20         # the most compressed bytes asked of io at once: four 8 MiB range requests
TAR_READ = 1 << 18          # inflated bytes tarfile takes at a time
RATIO_AFTER = 8 << 20       # inflated bytes after which the compression ratio seen sizes the reads
HEAD = 1024                 # an MRC header: what is noted of a member too large to keep
KEEP_EACH = 1 << 20         # a member up to this size is kept whole by the walk (a table is some kB)
KEEP_ALL = 256 << 20        # ... while the kept members together stay under this
LISTED = 40                 # names an error lists


def _name(name: str) -> str:
    """A member name as it is compared: `./a/t.txt` and `a/t.txt` are one member."""
    return posixpath.normpath(name)


def _is_pattern(s: str) -> bool:
    return any(c in s for c in "*?[")


# ------------------------------------------------------------------------------------------------- the archive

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
        self._fh.seek(0)
        magic = self._fh.read(2) if self.size >= 2 else b""
        if magic != b"\x1f\x8b":
            raise ValueError(f"{url}: not a gzip file (its first bytes are {magic.hex() or 'none'}, a gzip file "
                             "starts 1f8b); the url must be the tar.gz archive that holds the tomogram and its "
                             "coordinate tables")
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
        ratio = min(self.at / self.out, 1.0) if self.out >= RATIO_AFTER else 1.0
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
                                 f"before it): {e}") from None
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


class _Member(NamedTuple):
    """What the walk notes of a regular member it passes."""
    size: int
    at: int             # compressed bytes of the archive read when its tar header was met: what reaching it costs
    head: bytes         # all of a member up to KEEP_EACH, else its first HEAD bytes
    other: str | None   # for a member that is no regular file stored in one piece: what it is


class _Walk:
    """The members of a tar.gz in archive order, as far as the walk has come. It goes forward only and resumes
    where it stopped."""

    def __init__(self, io: IO, url: str) -> None:
        self.url = url
        self._gz = _Inflate(io, url)
        self._tar: tarfile.TarFile | None = None
        self.members: dict[str, _Member] = {}       # files by name; the first of a name met twice
        self.names: list[str] = []                  # their names in archive order
        self.last = ""                              # the name of the entry met last, a directory's too
        self.ended = False
        self._kept = 0
        self._error: Exception | None = None        # what ended the walk before the archive did

    @property
    def at(self) -> int:
        return self._gz.at

    @property
    def size(self) -> int:
        return self._gz.size

    def step(self) -> None:
        """Note the next entry, or that there is none."""
        if self._error is not None:
            raise self._error
        if self.ended:
            return
        gz = self._gz
        try:
            if self._tar is None:
                gz.aim = TAR_READ
                self._tar = tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ)
            info = self._tar.next()
            if info is None:
                self.ended = True
                return
            name, at, head, other = _name(info.name), gz.at, b"", None
            self.last = name
            if info.isdir():
                return
            if not info.isreg() or info.issparse():
                other = (f"tar type {info.type!r}" + (", sparse" if info.issparse() else "") +
                         (f", a link to {info.linkname!r}" if info.linkname else ""))
            elif info.size:
                keep = info.size if info.size <= KEEP_EACH and self._kept + info.size <= KEEP_ALL else HEAD
                gz.aim = info.offset_data + min(keep, info.size)
                head = self._tar.extractfile(info).read(keep)
                self._kept += len(head)
            # the next tar header follows the member's data, padded to 512 bytes; reads are sized to reach it
            gz.aim = info.offset_data + -(-info.size // 512) * 512 + TAR_READ
            if name not in self.members:
                self.members[name] = _Member(info.size, at, head, other)
                self.names.append(name)
        except tarfile.TarError as e:
            first = "" if self.members else " (the gzip stream does not start with a tar header)"
            self._error = ValueError(f"{self.url}: the gzip stream does not hold a tar archive this snippet can "
                                     f"walk{first}: {e}")
            raise self._error from None
        except Exception as e:      # the job's byte cap, a request that failed for good, a broken gzip stream: the
            self._error = e         # tar reader may be left between two members, so the walk is not taken up again
            raise

    def where(self) -> str:
        return (f"the whole archive was walked: {self.size} bytes" if self.ended else
                f"walked up to compressed byte {self.at} of {self.size}")


_KNOWN: "weakref.WeakKeyDictionary[Any, dict[str, _Walk]]" = weakref.WeakKeyDictionary()


def _walk(io: IO, url: str) -> _Walk:
    """One walk of an archive for all the arrays of a job that name it. An `io` that cannot be a weak key has the
    archive walked for each array (io still fetches its bytes once)."""
    try:
        known = _KNOWN.setdefault(io, {})
    except TypeError:
        known = {}
    if url not in known:
        known[url] = _Walk(io, url)
    return known[url]


# ---------------------------------------------------------------------------------------------------- the volume

class _Grid(NamedTuple):
    shape: tuple[int, int, int]             # nz, ny, nx
    voxel_nm: tuple[float, float, float]    # z, y, x; 0.0 where the header's cell is unset


def _grid(m: _Member, where: str) -> _Grid:
    """The grid of an MRC member from its header, read as mrc-targz-member-krokicki-161 reads it."""
    if m.other is not None:
        raise ValueError(f"{where} is not a regular file stored in one piece ({m.other})")
    if m.size < HEAD:
        raise ValueError(f"{where}: {m.size} bytes, too short for an MRC header; params.volume must name the MRC "
                         "tomogram the coordinates belong to")
    h = m.head
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz = struct.unpack_from(order + "3i", h, 28)
    cell = struct.unpack_from(order + "3f", h, 40)
    maps = struct.unpack_from(order + "3i", h, 64)
    nsymbt = struct.unpack_from(order + "i", h, 92)[0]
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{where}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; its first "
                         f"bytes are {h[:16].hex()}); params.volume must name the MRC tomogram the coordinates "
                         "belong to")
    if maps != (1, 2, 3):
        raise ValueError(f"{where}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    need = HEAD + max(nsymbt, 0) + nx * ny * nz * MRC_MODES[mode]
    if m.size < need:
        raise ValueError(f"{where}: {m.size} bytes, but its header (n = {nx, ny, nz}, mode {mode}, extended header "
                         f"{nsymbt}) needs {need}")
    vz, vy, vx = (float(c) / (mm if mm > 0 else n) / 10.0 if math.isfinite(c) and c > 0 else 0.0     # A to nm
                  for c, mm, n in ((cell[2], mz, nz), (cell[1], my, ny), (cell[0], mx, nx)))
    return _Grid((nz, ny, nx), (vz, vy, vx))


def _volume(walk: _Walk, want: Any) -> str:
    """The name of the MRC member a binding names, walking on to it when it was not passed yet: a full name, an
    fnmatch pattern (the first regular member in archive order that fits) or, without the param, the first member
    whose name ends as an MRC's does. Chosen as mrc-targz-member-krokicki-161 chooses its `member`, so that the
    same value names the same file. A name that the archive does not hold fails with the MRC files it holds."""
    if want is not None and not (isinstance(want, str) and want):
        raise ValueError(f"params.volume must be a member name or a pattern for one, got {want!r}")
    exact = _name(want) if want is not None else None
    seen = 0

    def fits(name: str) -> bool:
        if name == exact:
            return True
        if posixpath.basename(name).startswith("._"):       # AppleDouble records macOS tar adds beside a file
            return False
        return name.lower().endswith(MRC_ENDS) if want is None else fnmatch.fnmatchcase(name, want)

    while True:
        for name in walk.names[seen:]:
            if fits(name):
                return name
        seen = len(walk.names)
        if walk.ended:
            break
        walk.step()
    names = walk.names
    mrcs = [n for n in names if n.lower().endswith(MRC_ENDS) and not posixpath.basename(n).startswith("._")]
    shown = mrcs or names
    what = ("no member whose name ends in .mrc, .rec or .map" if want is None else f"no member that fits {want!r}")
    return _raise(f"{walk.url} has {what} ({walk.where()}). Set params.volume to the full name of the tomogram "
                  "the coordinates belong to, or a pattern for it (the value of params.member of the raw read "
                  f"with mrc-targz-member-krokicki-161). The archive holds {len(names)} files"
                  + (f", {len(mrcs)} of them MRC" if mrcs else "") + ": "
                  + ", ".join(f"{n} ({walk.members[n].size} B)" for n in shown[:LISTED])
                  + (f", and {len(shown) - LISTED} more" if len(shown) > LISTED else ""))


def _raise(message: str) -> Any:
    raise ValueError(message)


# ---------------------------------------------------------------------------------------------------- the tables

def _table(data: bytes, where: str) -> np.ndarray:
    """The x y z columns (nm) of one TEM-simulator particle coordinate file: lines that start with `#` are
    comments, the first other line is `N C` (particles, columns), and N rows of C numbers follow."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not text (its first bytes are {data[:16].hex()}); a TEM-simulator particle "
                         "coordinate file is a text table") from None
    lines = [(i, s) for i, s in enumerate(text.splitlines(), 1) if s.strip() and not s.lstrip().startswith("#")]
    wants = ("a TEM-simulator particle coordinate file is '#' comment lines, a line 'N C' (particles, columns, C at "
             "least 3) and then N rows of C numbers, the first three x y z in nm")
    if not lines:
        raise ValueError(f"{where}: no line but comments; {wants}")
    i, first = lines[0]
    try:
        n, c = (int(v) for v in first.split())
    except ValueError:
        raise ValueError(f"{where}, line {i}: {first.strip()[:80]!r} is not the line 'N C'; {wants}") from None
    if n < 0 or c < 3:
        raise ValueError(f"{where}, line {i}: {n} particles of {c} columns; {wants}")
    if len(lines) - 1 != n:
        raise ValueError(f"{where}: line {i} announces {n} particles and {len(lines) - 1} rows follow; {wants}")
    out = np.empty((n, 3), dtype=np.float64)
    for k, (i, s) in enumerate(lines[1:]):
        try:
            row = [float(v) for v in s.split()]
        except ValueError:
            row = []
        if len(row) != c or not all(math.isfinite(v) for v in row[:3]):
            raise ValueError(f"{where}, line {i}: {s.strip()[:80]!r} is not {c} numbers with finite x y z; {wants}")
        out[k] = row[:3]
    return out


def _particles(data: bytes) -> int | None:
    """How many particles a member announces if it is a coordinate table, else None: for the list an error gives."""
    try:
        return len(_table(data, ""))
    except ValueError:
        return None


def _tables(walk: _Walk, volume: str, want: Any) -> list[str]:
    """The names of the tables a binding names, relative to the volume's folder: a name, or an fnmatch pattern
    for several. The walk goes on to the end of the folder (the first entry outside it that follows the volume)
    for a pattern, and for a name until it is met."""
    folder = posixpath.dirname(volume)
    prefix = folder + "/" if folder else ""
    ok = isinstance(want, str) and bool(want)
    exact = None if not ok or _is_pattern(want) else prefix + _name(want)

    def left() -> bool:     # whether the walk has left the folder: its files lie together in a tar of a directory
        return walk.ended or not (walk.last + "/").startswith(prefix)

    while not left() and (exact is None or exact not in walk.members):
        walk.step()
    inside = [n for n in walk.names if n.startswith(prefix) and n != volume]
    if exact is not None:
        found = [exact] if exact in walk.members else []
    elif ok:
        found = sorted(n for n in inside if fnmatch.fnmatchcase(n[len(prefix):], want)
                       and not posixpath.basename(n).startswith("._"))
    else:
        found = []
    if found:
        return found
    counts = {n: _particles(m.head) for n in inside
              if (m := walk.members[n]).other is None and 0 < m.size <= KEEP_EACH and len(m.head) == m.size}
    tables = [n for n in inside if counts.get(n) is not None]
    others = [n for n in inside if counts.get(n) is None]
    asked = (f"has no file that fits params.table = {want!r}" if ok else
             f"holds the coordinate tables, and params.table is needed to name the one to mark (got {want!r})")
    end = "the archive's end" if walk.ended else f"the first entry outside the folder, {walk.last!r}"
    return _raise(
        f"{walk.url}: the folder of {volume!r} {asked}. Set params.table to a name relative to that folder, or an "
        f"fnmatch pattern for several (* crosses /), from its {len(tables)} coordinate tables: "
        + (", ".join(f"{n[len(prefix):]} ({counts[n]} particles)" for n in tables[:LISTED]) or "none")
        + (f", and {len(tables) - LISTED} more" if len(tables) > LISTED else "")
        + ". Its other files: " + (", ".join(f"{n[len(prefix):]} ({walk.members[n].size} B)"
                                              for n in others[:LISTED]) or "none")
        + (f", and {len(others) - LISTED} more" if len(others) > LISTED else "")
        + f". The folder was walked up to {end}.")


# ----------------------------------------------------------------------------------------------------- the label

class _Points:
    axes = "zyx"
    access = "plane"    # a plane costs no bytes once the tables are read

    def __init__(self, grid: _Grid, zyx: np.ndarray, radius: int) -> None:
        self.shape = grid.shape
        self.voxel_size_nm = (dict(zip("zyx", grid.voxel_nm)) if all(v > 0 for v in grid.voxel_nm) else None)
        self.dtype = np.dtype(np.uint16 if len(zyx) <= np.iinfo(np.uint16).max else np.uint32)
        self._zyx, self._radius = zyx, radius           # particle k (id k + 1) at voxel zyx[k]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"region names axes {sorted(unknown)}; this array has {self.axes!r}")
        picks: list[np.ndarray] = []                    # the indices asked for along each axis
        squeeze = []
        for i, ax in enumerate(self.axes):
            sel, n = region.get(ax, slice(None)), self.shape[i]
            if isinstance(sel, slice):
                picks.append(np.arange(*sel.indices(n)))
            else:
                k = int(sel)
                if not -n <= k < n:
                    raise IndexError(f"{ax} = {k} is outside 0..{n - 1}")
                picks.append(np.array([k % n]))
                squeeze.append(i)
        out_shape = tuple(len(p) for p in picks)
        if 0 in out_shape:
            return np.zeros(tuple(s for i, s in enumerate(out_shape) if i not in squeeze), dtype=self.dtype)
        lo = np.array([int(p.min()) for p in picks])
        hi = np.array([int(p.max()) + 1 for p in picks])
        box = self._paint(lo, hi)
        out = box[np.ix_(*(p - l for p, l in zip(picks, lo)))]
        return out.reshape(tuple(s for i, s in enumerate(out_shape) if i not in squeeze))

    def _paint(self, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        """The label in the box [lo, hi) of the volume."""
        r = self._radius
        box = np.zeros(tuple(hi - lo), dtype=self.dtype)
        near = np.nonzero(np.all((self._zyx >= lo - r) & (self._zyx < hi + r), axis=1))[0]
        if r == 0:
            at = np.ravel_multi_index(tuple((self._zyx[near] - lo).T), box.shape)
            at, first = np.unique(at, return_index=True)        # of two particles in one voxel, the lower id stays
            box.reshape(-1)[at] = near[first] + 1
            return box
        best = np.full(box.shape, r * r + 1, dtype=np.int32)    # squared distance to the nearest particle so far
        for k in near:                                  # rising ids: of two equally near, the lower keeps the voxel
            c = self._zyx[k]
            a, b = np.maximum(c - r, lo), np.minimum(c + r + 1, hi)
            dz, dy, dx = (np.arange(a[i], b[i]) - c[i] for i in range(3))
            d2 = dz[:, None, None] ** 2 + dy[None, :, None] ** 2 + dx[None, None, :] ** 2
            sub = tuple(slice(a[i] - lo[i], b[i] - lo[i]) for i in range(3))
            closer = d2 < best[sub]
            best[sub][closer] = d2[closer]
            box[sub][closer] = k + 1
        return box


def _voxels(xyz_nm: np.ndarray, grid: _Grid) -> np.ndarray:
    """(z, y, x) voxel of each particle. TEM-simulator's coordinates are nm from the centre of the sample; in the
    reconstruction its x runs along the rows and its y against the columns (measured, README), and a voxel i
    covers [i, i + 1) of an axis that starts at the volume's face: voxel = floor(n / 2 + s / voxel size)."""
    (nz, ny, nx), (vz, vy, vx) = grid.shape, grid.voxel_nm
    return np.stack([np.floor(nz / 2 + xyz_nm[:, 2] / vz),
                     np.floor(ny / 2 + xyz_nm[:, 0] / vy),
                     np.floor(nx / 2 - xyz_nm[:, 1] / vx)], axis=1).astype(np.int64)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, the tar.gz archive that holds the tomogram and its coordinate "
                         f"tables, got {len(src.urls)}")
    url = src.urls[0]
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: {NAME} takes the archive's plain url; the tomogram and the tables are named by "
                         "params.volume and params.table, not by '::' (which io reads as a zip member)")
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")

    walk = _walk(io, url)
    volume = _volume(walk, src.params.get("volume"))
    grid = _grid(walk.members[volume], f"{url}: member {volume!r}")
    names = _tables(walk, volume, src.params.get("table"))
    if not all(v > 0 for v in grid.voxel_nm):
        raise ValueError(f"{url}: member {volume!r} states no voxel size (its header's cell is 0), and the "
                         "coordinates are in nm: they cannot be placed on its grid")
    tables = []
    for n in names:
        m = walk.members[n]
        where = f"{url}: member {n!r}"
        if m.other is not None:
            raise ValueError(f"{where} is not a regular file stored in one piece ({m.other})")
        if len(m.head) != m.size:
            raise ValueError(f"{where}: {m.size} bytes; a coordinate table of more than {KEEP_EACH} bytes is not "
                             "kept by the walk of the archive, and this snippet does not read it")
        tables.append(_table(m.head, where))
    xyz = np.concatenate(tables) if tables else np.empty((0, 3))
    zyx = _voxels(xyz, grid)
    outside = np.nonzero(np.any((zyx < 0) | (zyx >= np.array(grid.shape)), axis=1))[0]
    if len(outside):
        k = int(outside[0])
        half = [round(n * v / 2, 2) for n, v in zip(grid.shape[::-1], grid.voxel_nm[::-1])]
        raise ValueError(
            f"{url}: {len(outside)} of {len(xyz)} particles of {names} lie outside the volume {volume!r} "
            f"(nx, ny, nz = {grid.shape[::-1]}, voxel {grid.voxel_nm[::-1]} nm: it reaches +-{half[1]} nm in the "
            f"table's x, +-{half[0]} in y and +-{half[2]} in z from its centre; the tables have x "
            f"{xyz[:, 0].min():.2f}..{xyz[:, 0].max():.2f}, y {xyz[:, 1].min():.2f}..{xyz[:, 1].max():.2f}, z "
            f"{xyz[:, 2].min():.2f}..{xyz[:, 2].max():.2f}), the first being particle {k + 1} at "
            f"{tuple(xyz[k].round(2).tolist())} nm. The tables are not of this tomogram, or its header's voxel "
            "size is not the simulation's")
    return _Points(grid, zyx, radius)
