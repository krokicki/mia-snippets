"""The cell outlines of a tracked time-lapse, kept as loose ImageJ .roi files in a zip, one file per cell per frame
named `<frame>-<tracking id>.roi` (36-3.roi is cell 3 in frame 36, as a Phasefocus export writes them), as ONE
instance label with a t axis (`tyx`) on the grid of the frames' TIFFs. A pixel holds the tracking id of the cell
that covers it, so a cell keeps its id from frame to frame.

urls: the .roi members of one zip (one glob url over them) and the TIFFs of the same series, a file per frame (one
glob url; zip members or plain urls). The TIFFs say which frames there are (the last number in each name, as a
reader of the frames orders them) and the first of them gives the grid and the voxel size; none of their pixels
are read. A .roi belongs to the frame whose TIFF has its first number, and a frame without a .roi is empty.

Nothing of the .roi files is read when the array is opened. The first read takes them all at once: the zip's
directory, then the run of the zip they lie in by range (they lie in no order of frames there, so one frame's
files are spread over the whole run). See README.md for how an outline is filled and what that was checked
against."""
import math
import re
import struct
import threading
import zlib
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imagej-roi-frame-id-files-zip-time-series-i1586"
ROI_NAME = re.compile(r"(\d+)-(\d+)\.roi", re.IGNORECASE)
NUMBER = re.compile(r"\d+")
ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
TRACED = 8                      # the one type read: a closed outline of whole-pixel vertices
SUB_PIXEL = 128                 # header option bit: float coordinates follow the int16 ones
GLOB = "*?["
SHOWN = 24                      # names, folders or numbers quoted in an error
GAP = 1 << 20                   # members less than this apart in the zip are read as one run: `io` reads in 1 MiB blocks
BATCH = 64 << 20                # bytes of runs asked for, and held, at once
SLACK = 1024                    # bytes allowed for a local header's extra field, which the directory does not give
PLANE_AXES = "YXSC"             # tifffile's letters for the axes a frame's TIFF may have beside y and x
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
URLS = ("urls are the .roi files of one series, members of one zip named '<frame>-<tracking id>.roi' (one glob url, "
        "'<zip url>::<folder>/*.roi'), and the TIFFs of the same series, a file per frame (one glob url, "
        "'<zip url>::<folder>/*.tif')")

Cell = tuple[int, np.ndarray, np.ndarray]       # tracking id, the outline's x and y (whole pixels)


def _quote(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Sorted whole numbers as their runs: '1 to 481', '1 to 12, 14, 20 to 481'."""
    out, k = [], 0
    while k < len(numbers):
        j = k
        while j + 1 < len(numbers) and numbers[j + 1] == numbers[j] + 1:
            j += 1
        out.append(str(numbers[k]) if j == k else f"{numbers[k]} to {numbers[j]}")
        k = j + 1
    return _quote(out)


def _split(url: str) -> tuple[str, str | None]:
    """(container, member) as `io` splits a url: at the first '::' of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _leaf(url: str) -> str:
    """The file a url names, without its folders and without a query."""
    container, member = _split(url)
    path = member if member is not None else container.split("?", 1)[0].split("#", 1)[0]
    return path.rstrip("/").rpartition("/")[2]


def _sidecar(url: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._36-3.roi`): never a file of the series."""
    return (_split(url)[1] or "").startswith("__MACOSX/") or _leaf(url).startswith("._")


def _offers(container: str, io: IO) -> str:
    """What a zip or a directory index holds, for an error: its folders of .roi and TIFF files, with an example."""
    try:
        names = [n for n in io.list(container) if not n.endswith("/") and not n.startswith("__MACOSX/")
                 and not n.rpartition("/")[2].startswith("._")]
    except Exception as e:      # the error this text is added to is the finding; the listing is a help
        return f"(listing {container} failed: {type(e).__name__}: {e})"
    folders: dict[tuple[str, str], list[str]] = {}
    for n in names:
        kind = ".roi" if n.lower().endswith(".roi") else ".tif" if n.lower().endswith((".tif", ".tiff")) else None
        if kind:
            folders.setdefault((n.rpartition("/")[0], kind), []).append(n.rpartition("/")[2])
    if not folders:
        return f"{container} holds no .roi and no TIFF file among its {len(names)} files"
    return f"{container} holds, by folder: " + _quote(
        [f"{(d + '/') if d else '(top level)'!r} {len(m)} {kind} (e.g. {m[0]!r})"
         for (d, kind), m in sorted(folders.items())])


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """The files the urls stand for: a glob url as its matches, without macOS sidecars."""
    out: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is not None and any(ch in member for ch in GLOB):
            try:
                found = [u for u in io.expand(url) if not _sidecar(u)]
            except ValueError:
                found = []
            if not found:
                raise ValueError(f"the glob {member!r} matches no file of {container}; {_offers(container, io)}")
            out += found
        elif not _sidecar(url):
            out.append(url)
    twice = sorted({u for u in out if out.count(u) > 1}) if len(set(out)) != len(out) else []
    if twice:
        raise ValueError(f"the urls name a file twice: {_quote(twice)}")
    return out


def _roi_files(urls: list[str], io: IO) -> tuple[str, dict[tuple[int, int], str]]:
    """(the zip, its member by (frame number, tracking id)) of the .roi urls, from their names alone."""
    zips = sorted({_split(u)[0] for u in urls if _split(u)[1] is not None})
    plain = [u for u in urls if _split(u)[1] is None]
    if plain or len(zips) != 1:
        raise ValueError(f"the .roi files are read at once from the one zip that holds them: every .roi url is "
                         f"'<zip url>::<member>' of the same zip, got {len(plain)} plain url{'s' * (len(plain) != 1)} "
                         f"({_quote(plain)}) and members of {len(zips)} zips ({_quote(zips)}); {URLS}")
    members: dict[tuple[int, int], str] = {}
    odd = []
    for url in urls:
        member = _split(url)[1] or ""
        m = ROI_NAME.fullmatch(_leaf(url))
        if m is None:
            odd.append(member)
            continue
        key = (int(m[1]), int(m[2]))
        if key[1] == 0:
            raise ValueError(f"{member} names tracking id 0, which is the background of a label; ids start at 1")
        if key in members:
            raise ValueError(f"two .roi files give cell {key[1]} in frame {key[0]}: {members[key]} and {member}; "
                             "the urls name the .roi files of one series (one folder)")
        members[key] = member
    if odd:
        raise ValueError(f"{len(odd)} of {len(urls)} .roi files are not named '<frame>-<tracking id>.roi' (two whole "
                         f"numbers, 36-3.roi): {_quote(odd)}; {NAME} takes a file's frame and its cell's id from "
                         f"that name and reads no other; {_offers(zips[0], io)}")
    return zips[0], members


def _frame_files(urls: list[str]) -> dict[int, str]:
    """The TIFFs by the frame each one's name gives: the last number in the name."""
    frames: dict[int, str] = {}
    for url in urls:
        found = NUMBER.findall(_leaf(url).rpartition(".")[0])
        if not found:
            raise ValueError(f"{url}: a frame's TIFF is known by the last number in its name "
                             "(25112020_D3_1_Phase-0036.tif is frame 36), and this name has none")
        n = int(found[-1])
        if n in frames:
            raise ValueError(f"two TIFFs give frame {n}: {frames[n]} and {url}; the urls name the frames of one "
                             "series (one folder)")
        frames[n] = url
    return frames


def _grid(io: IO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """The (y, x) size of a frame's TIFF and its y/x voxel size in nm (OME PhysicalSize, or ImageJ's unit with
    X/YResolution; None when the file states none). Its header only, where the file can be read by range."""
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: the file is staged whole
        fh = open(io.fetch(url), "rb")
    with fh:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); {URLS}") from None
        with tif:
            s = tif.series[0]
            sizes = ", ".join(f"{a}={n}" for a, n in zip(s.axes, s.shape))
            if s.axes.count("Y") != 1 or s.axes.count("X") != 1:
                raise ValueError(f"{url}: tifffile axes {sizes} have no single Y and X")
            if any(a not in PLANE_AXES and n > 1 for a, n in zip(s.axes, s.shape)):
                raise ValueError(f"{url}: tifffile axes {sizes}: the TIFF holds several planes, and {NAME} takes a "
                                 "TIFF per frame, each one plane, to know the frames and their grid")
            shape = (int(s.shape[s.axes.index("Y")]), int(s.shape[s.axes.index("X")]))
            out: dict[str, float] = {}
            if tif.is_ome:
                img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
                px = (img[0] if isinstance(img, list) else img)["Pixels"]
                for a in "yx":
                    v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
                    if v and unit in NM and float(v) > 0:
                        out[a] = float(v) * NM[unit]
            elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
                scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages.first.tags
                for a, tag in (("y", "YResolution"), ("x", "XResolution")):
                    num, den = tags[tag].value if tag in tags else (0, 0)
                    if num and den:
                        out[a] = den / num * scale
    return shape, out or None


def _outline(b: bytes, name: str, frame: int, cell: int) -> tuple[np.ndarray, np.ndarray]:
    """The vertices (xs, ys), whole pixels of the image, of one .roi: a traced outline with int16 coordinates. The
    frame and the id that the file's name gives are checked against what its header says of them."""
    if len(b) < 64 or b[:4] != b"Iout":
        raise ValueError(f"{name}: not an ImageJ .roi (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, _, _, n = struct.unpack_from(">hhhhH", b, 8)
    subtype, options = struct.unpack_from(">hh", b, 48)
    position, header2 = struct.unpack_from(">ii", b, 56)
    has = (f"ROI type {ROI_TYPES.get(kind, kind)}, subtype {subtype}, options {options}, {n} points, version "
           f"{version}")
    if kind != TRACED or subtype != 0 or options & SUB_PIXEL:
        raise ValueError(f"{name}: {has} is not read; {NAME} reads traced outlines (type 8, subtype 0) of whole-pixel "
                         "vertices, the outline's own pixels, as the export it was written for holds them, and "
                         "fills no other kind: how another kind's vertices lie on the pixels is not known here")
    if n < 1 or len(b) < 64 + 4 * n:
        raise ValueError(f"{name}: {has}: {len(b)} bytes do not hold an outline of {n} points")
    stack_t, label = 0, None
    if 0 < header2 and header2 + 24 <= len(b):
        stack_t = struct.unpack_from(">i", b, header2 + 12)[0]
        at, length = struct.unpack_from(">ii", b, header2 + 16)
        if 0 < at and length > 0 and at + 2 * length <= len(b):
            label = b[at:at + 2 * length].decode("utf-16-be", "replace")
    for what, said in (("position", position), ("frame position", stack_t)):
        if said > 0 and said != frame:
            raise ValueError(f"{name}: the file's name gives frame {frame} (its first number) and its header "
                             f"{what} {said}; {NAME} reads files named '<frame>-<tracking id>.roi' and places none "
                             "whose header says another frame")
    if label is not None and label.isdigit() and int(label) != cell:
        raise ValueError(f"{name}: the file's name gives tracking id {cell} (its second number) and the ROI name "
                         f"in its header is {label!r}; {NAME} reads files named '<frame>-<tracking id>.roi' and "
                         "numbers no cell whose header says another id")
    xy = np.frombuffer(b, ">i2", 2 * n, 64).astype(np.int64)
    return xy[:n] + left, xy[n:] + top


def _fill(xs: np.ndarray, ys: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """The pixels of rows [y0, y1) and columns [x0, x1) that belong to the cell whose outline has the vertices
    (xs, ys), as a boolean (y1 - y0, x1 - x0): the vertices, which are pixels of the cell, and every pixel that
    lies strictly inside the polygon through them (even-odd). A pixel on an edge between two vertices more than a
    pixel apart is not a vertex and not inside, so it is not of the cell.

    Whole numbers throughout. An edge crosses the rows from its upper end to the one before its lower end, at the
    x it has there; a pixel is inside when an odd number of crossings lie left of it."""
    xb, yb = np.roll(xs, -1), np.roll(ys, -1)
    lo = np.clip(np.minimum(ys, yb), y0, y1)
    count = np.clip(np.maximum(ys, yb), y0, y1) - lo
    edge = np.repeat(np.arange(len(xs)), count)
    flips = np.zeros((y1 - y0, x1 - x0 + 1), bool)          # a crossing right of the last column: the extra one
    if edge.size:
        rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
        first = xs[edge] + ((rows - ys[edge]) * (xb[edge] - xs[edge])) // (yb[edge] - ys[edge]) + 1
        np.logical_xor.at(flips, (rows - y0, np.clip(first, x0, x1) - x0), True)
    inside = np.logical_xor.accumulate(flips, axis=1)[:, :-1]
    dx, dy = xb - xs, yb - ys
    for k in np.flatnonzero(np.maximum(np.abs(dx), np.abs(dy)) > 1).tolist():     # few: an outline steps by a pixel
        g = math.gcd(int(dx[k]), int(dy[k]))
        for s in range(1, g):                               # the pixels whose centres the edge passes through
            y, x = int(ys[k] + dy[k] // g * s), int(xs[k] + dx[k] // g * s)
            if y0 <= y < y1 and x0 <= x < x1:
                inside[y - y0, x - x0] = False
    here = (ys >= y0) & (ys < y1) & (xs >= x0) & (xs < x1)
    inside[ys[here] - y0, xs[here] - x0] = True
    return inside


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


class _Tracks:
    """Pixel (t, y, x) holds the tracking id of the cell whose outline covers it in frame t; 0 where none does."""

    def __init__(self, io: IO, zip_url: str, members: dict[tuple[int, int], str], first: int,
                 shape: tuple[int, int, int], voxel_size_nm: dict[str, float] | None):
        self._io, self._zip, self._members, self._first = io, zip_url, members, first
        self.axes, self.shape = "tyx", shape
        self.dtype = np.dtype("uint16" if max(cell for _, cell in members) <= 65535 else "uint32")
        self.voxel_size_nm = voxel_size_nm
        # a box costs its frame's plane: the outlines of that frame are filled over it. The .roi files themselves
        # are all taken by the first read, whichever frame it asks for, and no read after it fetches anything
        self.access = "plane"
        self._lock = threading.Lock()
        self._cells: list[list[Cell]] | None = None         # per frame, by ascending id

    def _zipfile(self) -> tuple[ZipFile, BinaryIO, bool]:
        """(the zip's directory, the file it is read through, whether that file is range-backed)."""
        url = self._zip
        try:
            try:
                f: BinaryIO = self._io.open(url)
                return ZipFile(f), f, True
            except NeedsFetch:      # a server without Range, which may say so at the first read: staged whole
                f = open(self._io.fetch(url), "rb")
                return ZipFile(f), f, False
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip file ({e}); {URLS}") from None

    def _load(self) -> list[list[Cell]]:
        """Every .roi of the series, read from the zip in as few runs as hold them, inflated, checked against the
        directory's size and CRC and parsed: per frame, its cells by ascending id."""
        z, f, ranged = self._zipfile()
        try:
            want: list[tuple[ZipInfo, tuple[int, int]]] = []
            for key, member in self._members.items():
                try:
                    info = z.getinfo(member)
                except KeyError:
                    raise ValueError(f"{self._zip} has no member {member!r}") from None
                if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError(f"{self._zip}::{member} is encrypted or compressed by method "
                                     f"{info.compress_type}; stored and deflated members are read")
                want.append((info, key))
            want.sort(key=lambda w: w[0].header_offset)
            size = f.seek(0, 2)

            def one(start: int, end: int) -> bytes:
                f.seek(start)
                return f.read(end - start)

            # members that lie close together are one run: (start, end, its members)
            runs: list[tuple[int, int, list[tuple[ZipInfo, tuple[int, int]]]]] = []
            for info, key in want:
                end = min(size, info.header_offset + 30 + len(info.filename.encode()) + SLACK + info.compress_size)
                if runs and info.header_offset - runs[-1][1] < GAP and end - runs[-1][0] <= BATCH:
                    runs[-1] = (runs[-1][0], max(runs[-1][1], end), runs[-1][2] + [(info, key)])
                else:
                    runs.append((info.header_offset, end, [(info, key)]))
            many = getattr(self._io, "read_many", None) if ranged else None
            cells: list[list[Cell]] = [[] for _ in range(self.shape[0])]
            ny, nx = self.shape[1:]
            k = 0
            while k < len(runs):
                j, held = k + 1, runs[k][1] - runs[k][0]
                while j < len(runs) and held + runs[j][1] - runs[j][0] <= BATCH:
                    held, j = held + runs[j][1] - runs[j][0], j + 1
                batch = runs[k:j]
                bodies = (many([(self._zip, a, b) for a, b, _ in batch]) if many
                          else [one(a, b) for a, b, _ in batch])
                for (start, _, held_members), body in zip(batch, bodies):
                    for info, (frame, cell) in held_members:
                        name = f"{self._zip}::{info.filename}"
                        data = self._member(body or b"", start, info, name, one)
                        xs, ys = _outline(data, name, frame, cell)
                        if xs.max() < 0 or ys.max() < 0 or xs.min() >= nx or ys.min() >= ny:
                            raise ValueError(f"{name} spans x {xs.min()}..{xs.max()}, y {ys.min()}..{ys.max()}, "
                                             f"outside the {ny} x {nx} (y, x) grid of the frames' TIFFs; are "
                                             "these the frames the outlines were drawn on?")
                        cells[frame - self._first].append((cell, xs, ys))
                k = j
        finally:
            z.close()
            f.close()
        for frame in cells:
            frame.sort(key=lambda c: c[0])
        return cells

    @staticmethod
    def _member(body: bytes, start: int, info: ZipInfo, name: str, one) -> bytes:
        """The inflated bytes of one member whose local header starts `info.header_offset - start` into `body`."""
        p = info.header_offset - start
        head = body[p:p + 30]
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{name}: the zip has no local file header where its directory says")
        name_len, extra_len = struct.unpack("<2H", head[26:30])
        at = p + 30 + name_len + extra_len
        data = body[at:at + info.compress_size]
        if len(data) != info.compress_size:         # an extra field longer than allowed for: the data by itself
            data = one(start + at, start + at + info.compress_size)
        try:
            if info.compress_type == ZIP_DEFLATED:
                data = zlib.decompress(data, -15)
        except zlib.error as e:
            raise ValueError(f"{name}: the member does not inflate ({e})") from None
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{name}: {len(data)} bytes that do not have the size ({info.file_size}) or the CRC "
                             "the zip's directory gives")
        return data

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nt, ny, nx = self.shape
        t = region.get("t", 0)
        if isinstance(t, slice) or not -nt <= t < nt:
            raise IndexError(f"t {t!r}: a read names one frame, 0 to {nt - 1}")
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        with self._lock:
            if self._cells is None:
                self._cells = self._load()
            cells = self._cells[int(t) % nt]
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for cell, xs, ys in cells:          # by ascending id: where two cells overlap, the higher id is kept
            a0, a1 = max(y0, int(ys.min())), min(y1, int(ys.max()) + 1)
            b0, b1 = max(x0, int(xs.min())), min(x1, int(xs.max()) + 1)
            if a0 < a1 and b0 < b1:
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_fill(xs, ys, a0, a1, b0, b1)] = cell
        return np.array(out[yi][..., xi])


def open_array(src: Source, io: IO) -> Array:
    rois, tiffs, rest = [], [], []
    for url in _expand(src.urls, io):
        leaf = _leaf(url).lower()
        (rois if leaf.endswith(".roi") else tiffs if leaf.endswith((".tif", ".tiff")) else rest).append(url)
    if not rois or not tiffs or rest:
        containers = sorted({_split(u)[0] for u in src.urls if _split(u)[1] is not None})
        raise ValueError(f"got {len(rois)} .roi files, {len(tiffs)} TIFFs and {len(rest)} other files"
                         f"{' (' + _quote(rest) + ')' if rest else ''}; {URLS}"
                         + "".join(f"; {_offers(c, io)}" for c in containers[:2]))
    zip_url, members = _roi_files(rois, io)
    frames = _frame_files(tiffs)
    first, last = min(frames), max(frames)
    missing = [n for n in range(first, last + 1) if n not in frames]
    if missing:
        raise ValueError(f"the TIFFs name frames {first} to {last} (the last number in each name) and none is frame "
                         f"{_runs(missing)}: a series has every frame from its first to its last, and its TIFFs "
                         "are how this label knows its frames")
    named = sorted({frame for frame, _ in members})
    stray = [n for n in named if n not in frames]
    if stray:
        raise ValueError(f"the .roi files name frames {_runs(named)} (the first number of '<frame>-<tracking id>"
                         f".roi') and the TIFFs frames {first} to {last} (the last number in each name, "
                         f"{_leaf(frames[first])} to {_leaf(frames[last])}): no TIFF is frame {_runs(stray)}. The "
                         "urls name every frame's TIFF of the series the outlines were drawn on (one glob url over "
                         "its folder), as the raw's urls do")
    (ny, nx), voxel_size_nm = _grid(io, frames[first])
    return _Tracks(io, zip_url, members, first, (last - first + 1, ny, nx), voxel_size_nm)
