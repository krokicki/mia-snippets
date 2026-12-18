"""A label only: the cells of one frame of a Leukocyte Tracking Database (LTDB) track table, marked on the grid of
that video's planes at that time point, as `zyx` instance ids.

A track table is semicolon-separated text without column names:

    CS018_a;0.56;0.56;3;30      line 1: <VideoID>_<population>;dx;dy;dz;dt   voxel size in um, frame interval in s
    1;0;0;0;0                   line 2: one 0/1 flag per channel, 1 where the tracked cells appear (here C000)
    1;42.46;11.92;2.41;1        every later line: track_id;x;y;z;t

x, y and z are micrometres from the top-left corner of the first plane of the stack, t is a whole frame number that
counts from 1. The planes are single-page TIFFs named `<VideoID>_Z###_C###_T###.tif`, whose numbers count from 0:
frame t is the files `_T(t-1)`.

`urls` are exactly one table and the plane files of one video (zip members chosen by glob, or plain urls), in any
order: a file whose name ends `_Z<n>_C<n>_T<n>.tif` is a plane, any other is the table. Of the planes only the names
(the zip's listing) and the header of one file are read, never a pixel: the grid is the Z numbers of the files at
T = frame - 1 (they must be 0 .. nz-1) by the rows and columns of a plane. A row of the frame marks the voxel

    plane  floor(z / dz)      row  floor(y / dy)      column  floor(x / dx)

with its track_id; every other voxel is 0. With `radius_um`, every voxel whose centre is within that many
micrometres of the centre of a cell's voxel is marked too (a ball in space, measured with dx, dy, dz). `read` paints
only the region it is asked for; nothing is kept between reads.
"""
import math
import re
from fractions import Fraction
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ltdb-track-points-tiff-planes-i735"
PLANE = re.compile(r"^(?P<video>.+)_Z(?P<z>\d+)_C(?P<c>\d+)_T(?P<t>\d+)\.tiff?$", re.IGNORECASE)
TABLE_NAME = re.compile(r"^(?P<video>.+?)_[A-Za-z]_(?:GT|OP\d+)\.+csv$", re.IGNORECASE)
DECIMAL = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
TABLE_MAX = 16 << 20            # a row is about 25 bytes and the largest table of the database 173 kB
ID_MAX = 2**32 - 1
REACH_MAX = 512                 # voxels a ball may reach along one axis
LISTED = 40                     # runs of frames, or names, that an error lists at most
CLOSE = 1e-9                    # a voxel centre this near the ball's surface (relative) is on it
EXPECTED = ("this snippet reads an LTDB track table: text separated by ';' without column names, line 1 "
            "'<VideoID>_<population>;dx;dy;dz;dt' (voxel size in um, frame interval in s), line 2 five 0/1 flags (the "
            "channels the cells appear in), every later line 'track_id;x;y;z;t' with x, y, z in um and t a whole "
            "frame number from 1")
URLS = ("urls are exactly one track table and the plane files of its video, single-page TIFFs named "
        "<VideoID>_Z###_C###_T###.tif (zip members chosen by glob, <zip url>::<VideoID>/<VideoID>_Z*_C*_T000.tif, or "
        "plain urls): bind the urls of the raw the label pairs with")
Index = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do (a deflated zip member)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _name(url: str) -> str:
    """The file's own name: a zip member's without its folders, a plain url's last path part."""
    path = url.partition("::")[2] if "::" in url else url.partition("?")[0]
    return path.rstrip("/").rpartition("/")[2]


def _runs(values: list[int]) -> str:
    """Whole numbers as runs: '1..60' or '4..120', '50, 99..101'."""
    values = sorted(set(values))
    if not values:
        return "none"
    runs: list[str] = []
    first = last = values[0]
    for v in values[1:] + [None]:
        if v is not None and v == last + 1:
            last = v
            continue
        runs.append(str(first) if first == last else f"{first}..{last}")
        first = last = v
    return ", ".join(runs[:LISTED]) + (f", ... ({len(runs)} runs)" if len(runs) > LISTED else "")


def _decimal(text: str) -> Fraction | None:
    """A number written in decimal, exactly ('0.56' is 14/25, not the nearest binary float); else None."""
    return Fraction(text) if DECIMAL.fullmatch(text) else None


def _whole(text: str) -> int | None:
    value = _decimal(text)
    return int(value) if value is not None and value.denominator == 1 else None


class _Table:
    """One track table: its video name, voxel size and every row."""

    def __init__(self, io: IO, url: str) -> None:
        with _file(io, url) as fh:
            data = fh.read(TABLE_MAX + 1)
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a track table; {EXPECTED}")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
        lines = [(n, line.strip()) for n, line in enumerate(text.split("\n"), 1) if line.strip()]
        if len(lines) < 2:
            raise ValueError(f"{url}: {len(lines)} lines, not the two header lines of a track table; {EXPECTED}")
        head = [f.strip() for f in lines[0][1].split(";")]
        sizes = [_decimal(f) for f in head[1:]]
        if len(head) != 5 or not head[0] or None in sizes or any(v <= 0 for v in sizes[:3]):
            raise ValueError(f"{url}: line 1 is {lines[0][1][:120]!r}, not '<VideoID>_<population>;dx;dy;dz;dt' with "
                             f"a positive dx, dy and dz; {EXPECTED}")
        flags = [f.strip() for f in lines[1][1].split(";")]
        if len(flags) != 5 or any(f not in ("0", "1") for f in flags):
            raise ValueError(f"{url}: line 2 is {lines[1][1][:120]!r}, not five 0/1 channel flags; {EXPECTED}")
        self.url, self.video = url, head[0]
        self.dx, self.dy, self.dz = sizes[0], sizes[1], sizes[2]
        ids: list[int] = []
        frames: list[int] = []
        numbers: list[int] = []
        self.xyz: list[tuple[Fraction, Fraction, Fraction]] = []
        for number, line in lines[2:]:
            fields = [f.strip() for f in line.split(";")]
            track = _whole(fields[0])
            xyz = [_decimal(f) for f in fields[1:4]]
            frame = _whole(fields[-1])
            if len(fields) != 5:
                found = f"it has {len(fields)} fields, not 5"
            elif track is None or not 1 <= track <= ID_MAX:
                found = (f"its track_id {fields[0]!r} is not a whole number from 1 to {ID_MAX} (0 is the label's "
                         "background)")
            elif None in xyz:
                found = f"its x, y, z {fields[1:4]} are not three decimal numbers"
            elif frame is None or frame < 1:
                found = (f"its t {fields[4]!r} is not a whole frame number from 1 (this snippet reads t as counting "
                         "from 1: frame t is the files _T(t-1))")
            else:
                ids.append(track)
                frames.append(frame)
                numbers.append(number)
                self.xyz.append((xyz[0], xyz[1], xyz[2]))
                continue
            raise ValueError(f"{url} line {number}: {line[:120]!r}: {found}; {EXPECTED}")
        if not ids:
            raise ValueError(f"{url}: no rows after the two header lines; {EXPECTED}")
        self.ids, self.frames, self.lines = ids, frames, numbers

    def videos(self) -> set[str]:
        """The video ids the table may be of: line 1's name with and without its population suffix, and the one in
        the file's name (LTDB004_b_GT.csv says LTDB005_b on its line 1)."""
        found = {self.video, re.sub(r"_[A-Za-z]$", "", self.video)}
        named = TABLE_NAME.match(_name(self.url))
        return found | ({named.group("video")} if named else set())

    def offered(self) -> str:
        return f"{_runs(self.frames)} ({len(set(self.frames))} frames, {len(self.ids)} rows)"


def _plane_shape(io: IO, url: str) -> tuple[int, int]:
    """(rows, columns) of a single-page grey TIFF, from its header."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]
        if len(tif.pages) != 1 or len(page.shape) != 2:
            raise ValueError(f"{url}: {len(tif.pages)} pages of shape {tuple(page.shape)}; a plane of an LTDB video "
                             "is a single-page grey TIFF (rows by columns)")
        return int(page.shape[0]), int(page.shape[1])


class _Points:
    """zyx instance ids: each cell's track_id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], size_um: tuple[float, float, float], dtype: np.dtype,
                 ids: np.ndarray, at: np.ndarray, radius_um: float) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = {a: s * 1000.0 for a, s in zip("zyx", size_um)}
        order = np.argsort(ids, kind="stable")                  # ascending ids: of two equally near, the lower wins
        self._ids = ids[order]
        self._z, self._y, self._x = (at[order, k] for k in range(3))
        self._size = size_um                                    # um per voxel along z, y, x
        self._r2 = radius_um * radius_um * (1 + CLOSE)
        self._reach = tuple(int(math.floor(radius_um / s + CLOSE)) for s in size_um)    # voxels along z, y, x
        self.n_points = len(ids)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several cells takes the
        nearest, measured between voxel centres in um, and the lower id of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        rz, ry, rx = self._reach
        sz, sy, sx = self._size
        near = np.flatnonzero((np.abs(self._z - k) <= rz) & (self._y >= y0 - ry) & (self._y < y1 + ry)
                              & (self._x >= x0 - rx) & (self._x < x1 + rx))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.inf)                       # squared distance (um) to the voxel's cell
        for i in near.tolist():
            zc, yc, xc = int(self._z[i]), int(self._y[i]), int(self._x[i])
            ya, yb = max(yc - ry, y0), min(yc + ry + 1, y1)
            xa, xb = max(xc - rx, x0), min(xc + rx + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * sy) ** 2 + (xx * sx) ** 2 + ((zc - k) * sz) ** 2
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= self._r2) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._ids[i]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if not ys.size or not xs.size:
            return np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())

        def plane(k: int) -> np.ndarray:
            box = self._paint(k, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            return box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)

        if planes.ndim == 0:
            return plane(int(planes))
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = plane(k)
        return out


def open_array(src: Source, io: IO) -> Array:
    frame, radius = src.params.get("frame"), src.params.get("radius_um", 0)
    if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius < 0:
        raise ValueError(f"params.radius_um must be a number of micrometres >= 0, got {radius!r}")
    tables: list[str] = []
    planes: list[tuple[str, str, int, int, int]] = []          # url, video, Z, C, T
    for url in src.urls:
        for file in io.expand(url):             # a glob url as its files, sorted by name; any other url as itself
            named = PLANE.match(_name(file))
            if named:
                planes.append((file, named.group("video"), int(named.group("z")), int(named.group("c")),
                               int(named.group("t"))))
            else:
                tables.append(file)
    if len(tables) != 1 or not planes:
        raise ValueError(f"{NAME}: {URLS}; got {len(planes)} plane file(s) and {len(tables)} other(s)"
                         + (f": {', '.join(tables[:LISTED])}" if tables else "") + f", from the urls "
                         f"{', '.join(src.urls) or '(none)'}")
    table = _Table(io, tables[0])
    times = [p[4] for p in planes]
    offered = (f"{table.url} has rows at t {table.offered()}; the plane files bound are of T {_runs(times)}, which "
               f"are the frames {_runs([t + 1 for t in times])}")
    if isinstance(frame, bool) or not isinstance(frame, int) or frame < 1:
        raise ValueError(f"params.frame must be the frame to mark, the table's t, a whole number from 1 (frame t is "
                         f"the files _T(t-1), so frame 1 pairs with a raw of _T000), got {frame!r}; {offered}")
    rows = [n for n, t in enumerate(table.frames) if t == frame]
    if not rows:
        raise ValueError(f"params.frame {frame}: the table has no row at t {frame}, so it marks nothing at this "
                         f"frame; {offered}")
    chosen = [p for p in planes if p[4] == frame - 1]
    if not chosen:
        raise ValueError(f"params.frame {frame} is the plane files _T{frame - 1:03d}, and none of the {len(planes)} "
                         f"bound is of that T; {offered}. Bind the planes of the paired raw's time point and the "
                         "frame one above its T")
    videos = sorted({p[1] for p in chosen})
    if len(videos) != 1 or videos[0] not in table.videos():
        raise ValueError(f"the plane files at T {frame - 1} are of video {', '.join(videos[:LISTED])} and the table "
                         f"{table.url} is of {', '.join(sorted(table.videos()))} (its line 1 names {table.video!r}); "
                         "a table's coordinates are of its own video's stack. " + URLS)
    by_channel: dict[int, list[int]] = {}
    for _, _, z, c, _ in chosen:
        by_channel.setdefault(c, []).append(z)
    nz = max(len(zs) for zs in by_channel.values())
    for c, zs in sorted(by_channel.items()):
        if sorted(zs) != list(range(nz)):
            raise ValueError(f"the plane files of {videos[0]} at T {frame - 1}, channel C{c:03d}, have Z "
                             f"{_runs(zs)} in {len(zs)} files, not each of 0..{nz - 1} once; the table's z is "
                             "measured from the first plane of the whole stack, so bind every plane of the time "
                             "point (Z*), as the paired raw does")
    first = min(chosen, key=lambda p: (p[3], p[2]))             # the lowest channel's Z 0
    ny, nx = _plane_shape(io, first[0])
    shape = (nz, ny, nx)

    sizes = (table.dz, table.dy, table.dx)
    at = np.array([[math.floor(table.xyz[n][2 - k] / sizes[k]) for k in range(3)] for n in rows], np.int64)
    ids = np.array([table.ids[n] for n in rows], np.int64)

    def row(i: int) -> str:
        x, y, z = (float(v) for v in table.xyz[rows[i]])
        return f"line {table.lines[rows[i]]} (track_id {int(ids[i])}, x {x:g}, y {y:g}, z {z:g})"

    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(shape)), axis=1))
    if outside.size:
        spans = ", ".join(f"{a} 0 to {float(s * n):g}" for a, s, n in zip("zyx", sizes, shape))
        found = ", ".join(f"{a} {float(min(table.xyz[n][2 - k] for n in rows)):g} to "
                          f"{float(max(table.xyz[n][2 - k] for n in rows)):g}" for k, a in enumerate("zyx"))
        raise ValueError(f"{outside.size} of the {len(rows)} rows at t {frame} of {table.url} lie outside the stack "
                         f"of {videos[0]} at T {frame - 1} (zyx {list(shape)} voxels of {float(table.dz):g} x "
                         f"{float(table.dy):g} x {float(table.dx):g} um), the first {row(int(outside[0]))}. The "
                         f"stack covers {spans} um, and the rows at t {frame} run {found}. A cell outside the stack "
                         "is refused, not dropped or moved: the table is not of this video, or not in micrometres "
                         "from its top-left corner")
    order = np.argsort(ids, kind="stable")
    twice = np.flatnonzero(ids[order][1:] == ids[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"{table.url}: track_id {int(ids[a])} is on two rows at t {frame}: {row(a)} and {row(b)}; "
                         "a track is in one place at a frame, so this is not one track table")
    flat = (at[:, 0] * ny + at[:, 1]) * nx + at[:, 2]
    order = np.argsort(flat, kind="stable")
    twice = np.flatnonzero(flat[order][1:] == flat[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"{table.url}: two cells at t {frame} fall in one voxel, zyx {at[a].tolist()}: {row(a)} "
                         f"and {row(b)}; a voxel holds one id, so one of them would be lost")
    size_um = tuple(float(s) for s in sizes)
    if radius / min(size_um) > REACH_MAX:
        raise ValueError(f"params.radius_um {radius!r} reaches more than {REACH_MAX} voxels of "
                         f"{min(size_um):g} um; a ball is a mark around a cell, a few um")
    # the type of every frame of the table: its largest track_id decides it, not this frame's
    dtype = np.dtype("uint16" if max(table.ids) <= 65535 else "uint32")
    return _Points(shape, (size_um[0], size_um[1], size_um[2]), dtype, ids, at, float(radius))
