"""ENVI image cubes (a headerless binary data file with a `.hdr` text header beside it), one cube per z plane,
or the LabelMe XML annotations of the same scenes, their polygons filled on the grid each file declares.

What the urls name decides the form. Data files (`<stem>.raw`, `.img`, `.dat`, ...; zip members by glob, files
of an HTTP directory by glob, or plain urls) give the cubes: `zcyx`, c being the bands, with shape, dtype,
interleave (bsq, bil, bip), byte order and header offset read from each file's header. `.xml` files give the
labels: `zyx` uint16, every `<object>` polygon that is not deleted filled with its number in its file
(`polygons: instance`) or the number of its class (`polygons: semantic`).

A plane is a scene, named by its file's name without folder and extension, letter case ignored; the planes are
in name order, digits compared as numbers. `pair_urls` names the files of the other form, and the planes are
then the scenes that have both, so the cubes and the labels of one binding pair plane for plane.

`open_array` lists the container and reads the first plane's header (cubes) or XML (labels); `read` fetches the
files of the planes it is asked for and checks each against the first.
"""
import re
from typing import BinaryIO, NamedTuple
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 8                   # names quoted in an error
CHUNK = 1 << 26             # bytes of a cube held at once while a region is cut from it
# ENVI `data type` codes; 6 and 9 are complex and are not read
DTYPES = {1: "u1", 2: "i2", 3: "i4", 4: "f4", 5: "f8", 12: "u2", 13: "u4", 14: "i8", 15: "u8"}
INTERLEAVES = ("bsq", "bil", "bip")
Region = dict[str, int | slice]


# -- urls, scenes and pairing

def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """A zip member's name with its folders, or a plain file's whole url."""
    return _split(url)[1] or url


def _ext(url: str) -> str:
    base = _name(url).rsplit("/", 1)[-1]
    return base.rpartition(".")[2].casefold() if "." in base else ""


def _scene(url: str) -> str:
    """The scene a file belongs to: its name without folder and extension, letter case ignored (the files of
    one scene were named on a file system that ignores it: `030406C_2-20x-roi1.raw`, `030406c_2-20x-roi1.xml`)."""
    base = _name(url).rsplit("/", 1)[-1]
    return (base.rpartition(".")[0] if "." in base else base).casefold()


def _natural(text: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (roi2 before roi10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", text) if p], text


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.raw`): named like the file it describes, and not data."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _offers(names: list[str]) -> str:
    """What a container offers a glob: its folders, each with its number of files by extension."""
    count: dict[str, dict[str, int]] = {}
    for n in names:
        if not n.endswith("/") and not _sidecar(n):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            by = count.setdefault(folder, {})
            by["." + _ext(n)] = by.get("." + _ext(n), 0) + 1
    shown = [f"{folder!r} ({', '.join(f'{e} {k}' for e, k in sorted(by.items()))})"
             for folder, by in sorted(count.items(), key=lambda kv: _natural(kv[0]))]
    return "; ".join(shown[:30]) + (f"; ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(io: IO, urls: object, param: str) -> list[str]:
    """The files the urls stand for (`io.expand`), once each, without the macOS sidecars a glob also matches.
    A zip glob that matches nothing says what the zip holds."""
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{param} must be a list of urls (<zip url>::<member or glob>, <dir url>/::<glob>, or "
                         f"plain file urls), got {urls!r}")
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob or container.endswith("/"):
                raise
            raise ValueError(f"{param}: {e}; the zip has {_offers(io.list(container))}") from e
        kept = [u for u in found if not (glob and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"{param}: {url} matches only macOS sidecar files (__MACOSX/, ._name); the zip has "
                             f"{_offers(io.list(container))}")
        out.update(dict.fromkeys(kept))
    return list(out)


def _form(urls: list[str], param: str) -> str:
    """'label' when the files are LabelMe `.xml`, 'cube' when they are ENVI data files."""
    exts: dict[str, list[str]] = {}
    for u in urls:
        exts.setdefault(_ext(u), []).append(_name(u))
    if "hdr" in exts:
        raise ValueError(f"{param} name ENVI headers ({_some(exts['hdr'])}). Name the data files (e.g. "
                         "<folder>/*.raw): each one's header is found beside it")
    if "xml" in exts and len(exts) > 1:
        other = [n for e, names in exts.items() if e != "xml" for n in names]
        raise ValueError(f"{param} name {len(exts['xml'])} .xml files and {len(other)} others ({_some(other)}). "
                         "An array is either the cubes (the data files) or the labels (the .xml files); the "
                         "files of the other form go in params.pair_urls")
    return "label" if "xml" in exts else "cube"


def _by_scene(urls: list[str], param: str) -> dict[str, str]:
    """{scene: url}; two files of one scene raise."""
    out: dict[str, str] = {}
    for u in urls:
        other = out.setdefault(_scene(u), u)
        if other != u:
            raise ValueError(f"{param}: {_name(other)!r} and {_name(u)!r} are named alike (folder, extension and "
                             "letter case set aside), and a scene is paired by that name. Narrow the urls to one "
                             "folder")
    return out


def _planes(mine: list[str], theirs: list[str] | None) -> list[str]:
    """This array's files in plane order: by scene name, digits as numbers. With `theirs` (the files of the
    paired array) only the scenes that both have."""
    if theirs is None:
        return sorted(mine, key=lambda u: (_natural(_scene(u)), u))
    here, there = _by_scene(mine, "the binding's urls"), _by_scene(theirs, "params.pair_urls")
    both = sorted(set(here) & set(there), key=_natural)
    if not both:
        raise ValueError(f"no scene has a file in both the binding's urls ({len(here)} files, scenes "
                         f"{_some(sorted(here, key=_natural))}) and params.pair_urls ({len(there)} files, scenes "
                         f"{_some(sorted(there, key=_natural))}). A scene is a file's name without folder and "
                         "extension, letter case ignored")
    return [here[k] for k in both]


def _open(io: IO, url: str) -> BinaryIO:
    """The file, by range where it can be read so (a stored zip member, a plain url), else staged whole (a
    deflated member, which cannot be read in part, or a server without Range)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _all(io: IO, url: str) -> bytes:
    with _open(io, url) as fh:
        return fh.read()


# -- ENVI cubes

class _Header(NamedTuple):
    samples: int            # x
    lines: int              # y
    bands: int              # c
    offset: int             # bytes before the first sample
    dtype: np.dtype         # of a sample, in the file's byte order
    interleave: str         # bsq [band][line][sample], bil [line][band][sample], bip [line][sample][band]


def _header(data: bytes, url: str) -> _Header:
    """An ENVI header: the line `ENVI`, then `key = value` lines, a value in braces running over lines."""
    text = data.decode("latin-1").lstrip("﻿\xef\xbb\xbf \t\r\n")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "ENVI":
        raise ValueError(f"{url} is not an ENVI header: it starts {data[:16]!r}, not with the line 'ENVI'")
    fields: dict[str, str] = {}
    i = 1
    while i < len(lines):
        key, eq, value = lines[i].partition("=")
        i += 1
        if not eq:
            continue
        value = value.strip()
        if value.startswith("{"):
            while "}" not in value and i < len(lines):
                value += "\n" + lines[i]
                i += 1
            value = value[1:].partition("}")[0].strip()
        fields[" ".join(key.split()).lower()] = value
    offer = "the header has: " + "; ".join(f"{k} = {v[:40]!r}" for k, v in fields.items())

    def whole(key: str, least: int, default: int | None = None) -> int:
        if key not in fields and default is not None:
            return default
        try:
            value = int(fields[key])
        except (KeyError, ValueError):
            value = least - 1
        if value < least:
            raise ValueError(f"{url}: `{key}` is {fields.get(key)!r}, not a whole number of {least} or more; {offer}")
        return value

    kind = fields.get("file type", "ENVI Standard")
    if not kind.casefold().startswith("envi"):
        raise ValueError(f"{url}: file type {kind!r}; this snippet reads ENVI's own flat binary data files (file "
                         "type ENVI Standard), not a file of another format that ENVI opened")
    if fields.get("file compression", "0").strip() not in ("0", ""):
        raise ValueError(f"{url}: file compression = {fields['file compression']!r}; a compressed ENVI data file "
                         "is not read")
    code = whole("data type", 1)
    if code not in DTYPES:
        raise ValueError(f"{url}: data type {code} is not read (6 and 9 are complex); this snippet reads "
                         + ", ".join(f"{k} ({np.dtype(v).name})" for k, v in DTYPES.items()))
    order = whole("byte order", 0, 0)       # absent: least significant byte first, ENVI's 0, as GDAL reads it
    if order not in (0, 1):
        raise ValueError(f"{url}: byte order {order}, not 0 (least significant byte first) or 1")
    interleave = fields.get("interleave", "").casefold()
    if interleave not in INTERLEAVES:
        raise ValueError(f"{url}: interleave {fields.get('interleave')!r}, not one of {INTERLEAVES}; {offer}")
    return _Header(whole("samples", 1), whole("lines", 1), whole("bands", 1), whole("header offset", 0, 0),
                   np.dtype(DTYPES[code]).newbyteorder("<>"[order]), interleave)


class _Cubes:
    """One ENVI data file per z plane: (bands, lines, samples) per file, axes [z]cyx."""
    access = "plane"            # a region of a deflated member costs its file; of a stored one, its rows
    voxel_size_nm = None        # see the README: ENVI's pixel size is a map unit and is not read

    def __init__(self, io: IO, cubes: list[str], headers: list[str]):
        self._io, self._cubes, self._headers = io, cubes, headers
        self._held: tuple[int, BinaryIO, _Header] | None = None     # the last cube opened
        self._first = _header(_all(io, headers[0]), headers[0])
        h = self._first
        self.dtype = h.dtype.newbyteorder("=")
        many = len(cubes) > 1
        self.axes = ("z" if many else "") + "cyx"
        self.shape: tuple[int, ...] = ((len(cubes),) if many else ()) + (h.bands, h.lines, h.samples)

    def _cube(self, k: int) -> tuple[BinaryIO, _Header]:
        """Cube k open, with its own header, checked against the first cube's and against the file's length."""
        if self._held is not None and self._held[0] == k:
            return self._held[1], self._held[2]
        if self._held is not None:
            self._held[1].close()
            self._held = None
        url, hdr = self._cubes[k], self._headers[k]
        h, first = (self._first if hdr == self._headers[0] else _header(_all(self._io, hdr), hdr)), self._first
        if (h.bands, h.lines, h.samples, h.dtype.newbyteorder("=")) != (first.bands, first.lines, first.samples,
                                                                        self.dtype):
            raise ValueError(f"{hdr}: {h.bands} bands x {h.lines} lines x {h.samples} samples of "
                             f"{h.dtype.newbyteorder('=').name}, but the cubes of the array are {first.bands} x "
                             f"{first.lines} x {first.samples} of {self.dtype.name}, as the first header "
                             f"{self._headers[0]} says; an array has one shape. Narrow the urls to the cubes of "
                             "one size")
        fh = _open(self._io, url)
        size, want = fh.seek(0, 2), h.offset + h.bands * h.lines * h.samples * h.dtype.itemsize
        if size != want:
            fh.close()
            raise ValueError(f"{url} is {size} bytes, but its header {hdr} describes {want} (header offset "
                             f"{h.offset} + {h.bands} bands x {h.lines} lines x {h.samples} samples x "
                             f"{h.dtype.itemsize} bytes): the header does not describe this file")
        self._held = (k, fh, h)
        return fh, h

    @staticmethod
    def _block(fh: BinaryIO, at: int, shape: tuple[int, ...], dtype: np.dtype, url: str) -> np.ndarray:
        count = int(np.prod(shape)) * dtype.itemsize
        fh.seek(at)
        data = fh.read(count)
        if len(data) != count:
            raise OSError(f"{url}: {count} bytes at {at} read back as {len(data)}")
        return np.frombuffer(data, dtype).reshape(shape)

    def _region(self, k: int, bands: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """[bands][rows][cols] of cube k. The lines from the first to the last row asked for are read, CHUNK
        bytes at a time: of each band asked for (bsq), or of all bands, which bil and bip store line by line."""
        fh, h = self._cube(k)
        url = self._cubes[k]
        out = np.empty((bands.size, rows.size, cols.size), self.dtype)
        lo, hi = int(rows.min()), int(rows.max()) + 1
        per_line = h.samples * h.dtype.itemsize * (1 if h.interleave == "bsq" else h.bands)
        step = max(1, CHUNK // per_line)
        for start in range(lo, hi, step):
            stop = min(start + step, hi)
            at = (rows >= start) & (rows < stop)
            if not at.any():
                continue
            if h.interleave == "bsq":
                for i, b in enumerate(bands):
                    block = self._block(fh, h.offset + (int(b) * h.lines + start) * per_line,
                                        (stop - start, h.samples), h.dtype, url)
                    out[i, at] = block[rows[at] - start][:, cols]
            elif h.interleave == "bil":
                block = self._block(fh, h.offset + start * per_line, (stop - start, h.bands, h.samples), h.dtype,
                                    url)
                out[:, at] = block[rows[at] - start][:, bands][:, :, cols].transpose(1, 0, 2)
            else:
                block = self._block(fh, h.offset + start * per_line, (stop - start, h.samples, h.bands), h.dtype,
                                    url)
                out[:, at] = block[rows[at] - start][:, cols][:, :, bands].transpose(2, 0, 1)
        return out

    def read(self, region: Region) -> np.ndarray:
        bands, lines, samples = self.shape[-3:]
        # the indices asked for, as numpy selects them: an index out of range is an IndexError
        zi = np.arange(len(self._cubes))[region.get("z", slice(None)) if "z" in self.axes else 0]
        ci, yi, xi = (np.arange(n)[region.get(a, slice(None))] for a, n in (("c", bands), ("y", lines),
                                                                             ("x", samples)))
        out = np.empty((zi.size, ci.size, yi.size, xi.size), self.dtype)
        if out.size:
            for i, z in enumerate(zi.ravel()):
                out[i] = self._region(int(z), ci.ravel(), yi.ravel(), xi.ravel())
        return out.reshape(zi.shape + ci.shape + yi.shape + xi.shape)


def _headers(io: IO, cubes: list[str], fallback: str | None) -> list[str]:
    """Each cube's header url. A zip member's is `<stem>.hdr` or `<name>.hdr` beside it, found in the zip's
    listing with letter case ignored, and `fallback` when it has none. A plain url is not listed: its header
    is `<stem>.hdr`."""
    listed: dict[str, dict[str, str]] = {}      # zip url -> {member name, case folded: member name}
    out, missing = [], []
    for url in cubes:
        container, member = _split(url)
        name = member if member is not None else url
        stem = name[:name.rindex(".")] if "." in name.rsplit("/", 1)[-1] else name
        if member is None:
            out.append(stem + ".hdr")
            continue
        if container not in listed:
            listed[container] = {n.casefold(): n for n in io.list(container)}
        found = next((listed[container][c.casefold()] for c in (stem + ".hdr", name + ".hdr")
                      if c.casefold() in listed[container]), None)
        if found is None and fallback is None:
            missing.append(name)
        out.append(f"{container}::{found}" if found is not None else fallback)
    if missing:
        raise ValueError(f"{len(missing)} of the {len(cubes)} data files have no header beside them (<stem>.hdr "
                         f"or <name>.hdr, letter case ignored): {_some(missing)}. An ENVI data file is not read "
                         "without one. Narrow the urls to the files that have a header, or set params.header to "
                         "the url of a header that describes these files too (same instrument and export; each "
                         "file's length is checked against it)")
    return out


# -- LabelMe XML polygons

class _Polygon(NamedTuple):
    name: str
    xy: np.ndarray      # (n, 2) vertices as (x, y) in pixels; pixel (i, j) covers x [j, j+1), y [i, i+1)


def _labelme(data: bytes, url: str) -> tuple[tuple[int, int] | None, list[_Polygon]]:
    """((nrows, ncols) of <imagesize>, or None when the file leaves it empty; the polygons of the objects that
    are not deleted, in document order)."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not an XML file ({e}): header={data[:4]!r}") from None
    if root.tag != "annotation":
        raise ValueError(f"{url}: root element <{root.tag}>, not the <annotation> of a LabelMe XML")
    if root.find("imagesize") is None and root.find("size") is not None:
        raise ValueError(f"{url}: <annotation> with <size> and no <imagesize>: a Pascal VOC file, not a LabelMe "
                         "XML (<imagesize><nrows><ncols>, <object><polygon><pt>)")
    stated = [(root.findtext(f"imagesize/{key}") or "").strip() for key in ("nrows", "ncols")]
    grid = None
    if any(stated):
        if not all(s.isdigit() and int(s) > 0 for s in stated):
            raise ValueError(f"{url}: <imagesize> nrows {stated[0]!r}, ncols {stated[1]!r} is not an image size")
        grid = int(stated[0]), int(stated[1])
    polygons = []
    for n, node in enumerate(root.findall("object"), 1):
        name = (node.findtext("name") or "").strip()
        deleted = (node.findtext("deleted") or "").strip()
        if deleted == "1":
            continue
        if deleted not in ("0", ""):
            raise ValueError(f"{url}: object {n} ({name!r}) has <deleted>{deleted}</deleted>, not 0 or 1")
        if node.find("segm") is not None:
            raise ValueError(f"{url}: object {n} ({name!r}) is a <segm> mask, whose pixels are in an image file "
                             "of its own; this snippet fills <polygon> objects only")
        outline = node.find("polygon")
        if outline is None:
            raise ValueError(f"{url}: object {n} ({name!r}) has no <polygon>")
        try:
            xy = np.array([[float(pt.findtext(a) or "") for a in "xy"] for pt in outline.findall("pt")],
                          np.float64).reshape(-1, 2)
        except ValueError:
            xy = np.full((1, 2), np.nan)
        if not np.isfinite(xy).all():
            raise ValueError(f"{url}: object {n} ({name!r}) has a <pt> whose <x>, <y> are not numbers")
        polygons.append(_Polygon(name, xy))
    if len(polygons) > 65535:
        raise ValueError(f"{url}: {len(polygons)} polygons exceed uint16 ids")
    return grid, polygons


def _area(xy: np.ndarray) -> float:
    x, y = xy[:, 0], xy[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _inside(xy: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5)
    lie inside the closed polygon, by the even-odd rule. A centre exactly on an edge is inside when the polygon
    is on its right (or below it)."""
    xa, ya = xy[:, 0], xy[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb); a horizontal one never
    lo = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    count = hi - lo
    e = np.repeat(np.arange(len(xy)), count)                            # the edge of each crossing
    r = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + lo[e]     # and its row
    xc = xa[e] + (r + 0.5 - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])
    first = np.clip(np.ceil(xc - 0.5), x0, x1).astype(np.int64) - x0    # first pixel centre at or right of it
    toggles = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)                # parity survives uint8 wrap-around
    np.add.at(toggles, (r - y0, first), 1)
    return (np.cumsum(toggles[:, :-1], axis=1, dtype=np.uint8) & 1).astype(bool)


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Labels:
    """One LabelMe XML per z plane: (nrows, ncols) uint16 per file, axes [z]yx."""
    access = "plane"            # a y/x region costs its file: the XML is parsed whole
    voxel_size_nm = None        # a LabelMe XML has no pixel size
    dtype = np.dtype("uint16")

    def __init__(self, io: IO, urls: list[str], mode: str, classes: dict[str, int] | None,
                 grid: tuple[int, int] | None):
        self._io, self._urls, self._mode, self._classes, self._given = io, urls, mode, classes, grid
        self._last: tuple[int, list[_Polygon]] | None = None        # the last file parsed
        self._grid = grid
        self._polygons(0)
        many = len(urls) > 1
        self.axes = ("z" if many else "") + "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if many else ()) + self._grid

    def _polygons(self, k: int) -> list[_Polygon]:
        """The polygons of file k, its grid checked against the array's and its names against `classes`."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        grid, polygons = _labelme(_all(self._io, url), url)
        if grid is None and self._given is None:
            known = (f"; the first file {self._urls[0]} says {self._grid[0]} rows x {self._grid[1]} columns"
                     if self._grid is not None else "")
            raise ValueError(f"{url}: <imagesize> is empty, so the file does not say what grid its polygons are "
                             "on. Set params.nrows and params.ncols to the size of the image that was annotated "
                             f"(for an ENVI cube, its header's lines and samples){known}")
        if self._grid is None:
            self._grid = grid
        elif grid is not None and grid != self._grid:
            origin = "params.nrows x params.ncols" if self._given is not None else f"the first file {self._urls[0]}"
            raise ValueError(f"{url}: <imagesize> {grid[0]} rows x {grid[1]} columns differs from the "
                             f"{self._grid[0]} x {self._grid[1]} of {origin}; the files of one array are on one "
                             "grid, bind the others as another array")
        if self._classes is not None:
            unknown = sorted({p.name for p in polygons} - set(self._classes))
            if unknown:
                count: dict[str, int] = {}
                for p in polygons:
                    count[p.name] = count.get(p.name, 0) + 1
                raise ValueError(f"{url}: object name(s) {unknown} are not in params.classes "
                                 f"{sorted(self._classes)}; the file's objects are named "
                                 + ", ".join(f"{n!r} ({c})" for n, c in sorted(count.items()))
                                 + ". Add each name as a class, or beside the class it is a spelling of "
                                 "(classes: [[tumor, tumour]])")
        self._last = (k, polygons)
        return polygons

    def _paint(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The asked part of plane k: polygons filled largest first, so the smaller of two that overlap is on
        top (document order breaks ties). instance: the polygon's 1-based number among the file's objects that
        are not deleted; semantic: its class id. 0 is background. A polygon of fewer than 3 points encloses no
        pixel."""
        polygons = self._polygons(k)
        ny, nx = self._grid
        y0, y1, yk = _window(y, ny)
        x0, x1, xk = _window(x, nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for i in sorted(range(len(polygons)), key=lambda i: -_area(polygons[i].xy)):
            name, xy = polygons[i]
            if len(xy) < 3:
                continue
            (px0, py0), (px1, py1) = xy.min(axis=0), xy.max(axis=0)
            by0, by1 = int(np.clip(np.floor(py0), y0, y1)), int(np.clip(np.ceil(py1), y0, y1))
            bx0, bx1 = int(np.clip(np.floor(px0), x0, x1)), int(np.clip(np.ceil(px1), x0, x1))
            if by0 >= by1 or bx0 >= bx1:
                continue                # the polygon does not reach the asked region
            value = i + 1 if self._mode == "instance" else self._classes[name]
            out[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0][_inside(xy, by0, by1, bx0, bx1)] = value
        return out[yk, xk]

    def read(self, region: Region) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._paint(0, y, x)
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._paint(k, y, x) for k in range(len(self._urls))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._grid, bool)[y, x].shape,
                                                            self.dtype)
        return self._paint(range(len(self._urls))[z], y, x)     # IndexError when out of range, like numpy


def _classes(value: object) -> dict[str, int]:
    """{object name: class id} of params.classes: a list whose entry k (from 1) is the name of class k, or the
    list of the names that are spellings of it."""
    entries = [[e] if isinstance(e, str) else e for e in value] if isinstance(value, list) else []
    ok = bool(entries) and len(entries) <= 65535 and all(
        isinstance(e, list) and e and all(isinstance(n, str) and n for n in e) for e in entries)
    names = [n for e in entries for n in e] if ok else []
    if not ok or len(set(names)) != len(names):
        raise ValueError("params.classes must list the object names in class id order (class id = position, "
                         "from 1), each entry a name or the list of names that are spellings of one class, e.g. "
                         f"[[tumor, tumour], stroma]; every name once. Got {value!r}")
    return {n: k for k, e in enumerate(entries, 1) for n in e}


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mine = _expand(io, list(src.urls), "the binding's urls")
    form = _form(mine, "the binding's urls")
    theirs = None
    if params.get("pair_urls") is not None:
        theirs = _expand(io, params["pair_urls"], "params.pair_urls")
        if _form(theirs, "params.pair_urls") == form:
            raise ValueError(f"params.pair_urls name {'LabelMe .xml' if form == 'label' else 'ENVI data'} files, "
                             "as the binding's urls do. They are the files of the other form: the .xml files "
                             "for the cubes, the data files for the labels")
    urls = _planes(mine, theirs)
    label_only = [k for k in ("polygons", "classes", "nrows", "ncols") if params.get(k) is not None]
    if form == "cube":
        if label_only:
            raise ValueError(f"params.{label_only[0]} belongs to the labels, but the binding's urls name ENVI data "
                             f"files ({_some([_name(u) for u in urls])}); the labels are the .xml files")
        fallback = params.get("header")
        if fallback is not None and not (isinstance(fallback, str) and fallback):
            raise ValueError(f"params.header must be the url of an ENVI header (<zip url>::<member>.hdr), got "
                             f"{fallback!r}")
        return _Cubes(io, urls, _headers(io, urls, fallback))
    if params.get("header") is not None:
        raise ValueError("params.header belongs to the cubes, but the binding's urls name .xml files")
    mode = params.get("polygons")
    if mode not in MODES:
        raise ValueError(f"params.polygons must be one of {MODES} for the .xml files the urls name: 'instance' "
                         "fills each polygon with its number in its file, 'semantic' with the id of its class "
                         f"in params.classes. Got {mode!r}")
    classes = _classes(params["classes"]) if params.get("classes") is not None else None
    if mode == "semantic" and classes is None:
        raise ValueError("params.polygons semantic needs params.classes: the object names in class id order. A "
                         "name the files use and the list lacks raises when its file is read, with the names "
                         "that file has")
    size = params.get("nrows"), params.get("ncols")
    if (size[0] is None) != (size[1] is None) or any(
            v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1) for v in size):
        raise ValueError("params.nrows and params.ncols are the grid of the files whose <imagesize> is empty: "
                         f"positive integers, set together. Got nrows {size[0]!r}, ncols {size[1]!r}")
    return _Labels(io, urls, mode, classes, None if size[0] is None else (size[0], size[1]))
