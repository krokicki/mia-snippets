"""Single-page 8-bit RGB TIFF members of one zip, of differing height and width, one file per z plane in the
centre of a canvas, and the class that each file's name states as a label on the same planes. Written for a zip
of very many small pictures in one flat folder (219,062 members in 10.1 GB, named <set>_<class>_roi<k>.<id>.tif):
open reads the zip's directory and no member, and a plane costs its own member when it is read.

urls: `<zip url>::<member or glob>`, all of one zip, expanded with `io.expand` in binding order (a glob's matches
sorted by name); file k is plane k.

- without params.pattern and params.classes: zcyx uint8, c = the file's R, G, B; plane k is picture k unchanged
  in the centre of a canvas of params.canvas [height, width], 0 around it.
- with them: zyx uint8; params.pattern is a regular expression that matches a whole file name and captures its
  class, params.classes maps each class to an id from 1 to 255, and plane k is the id of file k's class over
  the picture's own height x width, where the raw has the picture, 0 around it.

The sizes are in the files: a picture larger than the canvas raises with its name and size when its plane is
read, and a missing canvas raises at open with the sizes of a few of the longest members.
"""
from __future__ import annotations

import re
import struct
import zipfile
import zlib
from collections import Counter

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]

ENDINGS = (".tif", ".tiff")     # what a file must be named as (any case): open looks into no file
SHOWN = 60                      # classes listed in an error
NAMED = 5                       # file names quoted in an error
SAMPLE = 16                     # members measured for the error of a missing canvas: each is fetched whole


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member or glob), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The file name of a member url: what follows the last `/` of its member (the member, in no folder)."""
    return (_split(url)[1] or "").rpartition("/")[2]


def _quoted(names: list[str]) -> str:
    return ", ".join(map(repr, names[:NAMED])) + (f" and {len(names) - NAMED} more" if len(names) > NAMED else "")


def _counted(count: dict[str, int]) -> str:
    """'name' (files), ... by name, cut after SHOWN."""
    items = sorted(count.items())
    return ", ".join(f"{k!r} ({n})" for k, n in items[:SHOWN]) + \
        (f" and {len(items) - SHOWN} more" if len(items) > SHOWN else "")


def _files(urls: list[str], io: IO) -> tuple[str, list[str]]:
    """(the zip's url, the member urls in plane order): every url expanded, in binding order. Each file must be
    in the zip, be named once and be named as a TIFF."""
    parts = [_split(u) for u in urls]
    zips = sorted({z for z, member in parts if member})
    if not urls or len(zips) != 1 or not all(member for _, member in parts):
        raise ValueError("urls: one or more of '<zip url>::<member or glob>', all of the same zip, e.g. "
                         "'https://host/pictures.zip::folder/training_*.tif' (fnmatch syntax, * also crosses /); "
                         f"got {urls}")
    files = [f for u in urls for f in io.expand(u)]     # a glob that matches nothing raises there, naming it
    held = set(io.list(zips[0]))
    absent = [_split(f)[1] or "" for f in files if _split(f)[1] not in held]
    if absent:
        raise ValueError(f"{zips[0]} has no member {_quoted(absent)}; its {len(held)} members are named like "
                         f"{_quoted(sorted(held))}")
    if len(set(files)) != len(files):
        twice = [_split(f)[1] or "" for f, n in Counter(files).items() if n > 1]
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} files more than once: {_quoted(twice)}")
    others = [_split(f)[1] or "" for f in files if not f.lower().endswith(ENDINGS)]
    if others:
        raise ValueError(f"{zips[0]}: {len(others)} of the {len(files)} files the urls stand for are not named as "
                         f"TIFF files ({_quoted(others)}); this snippet takes the endings {', '.join(ENDINGS)} in "
                         "any case and looks into no file at open, so end each glob in the pictures' ending")
    return zips[0], files


def _class_ids(zip_url: str, files: list[str], pattern: object, classes: object) -> list[int]:
    """The id of each file: the class that params.pattern captures from its name, through params.classes."""
    names = [_name(f) for f in files]
    like = f"The {len(files)} files the urls stand for are named like {_quoted(names)}"
    how = ("a regular expression (Python `re`) that matches a whole file name, the part after the last /, and "
           "captures its class with its one group or with a group named class, e.g. "
           "'[^_]+_(?P<class>.+)_roi[0-9]+[.][0-9]+[.]tif' for names like 'training_zoea_larvae_roi2.12345.tif'")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"{zip_url}: a label needs params.pattern, {how}; got {pattern!r}. {like}")
    try:
        rx = re.compile(pattern)
    except re.error as e:
        raise ValueError(f"{zip_url}: params.pattern {pattern!r} is not a regular expression ({e}). It is {how}")
    if "class" not in rx.groupindex and rx.groups != 1:
        raise ValueError(f"{zip_url}: params.pattern {pattern!r} has {rx.groups} groups and none named class, so it "
                         f"does not say which part of a name is the class. It is {how}")
    group: str | int = "class" if "class" in rx.groupindex else 1
    found: list[str] = []
    unmatched: list[str] = []
    for name in names:
        m = rx.fullmatch(name)
        if m is None or not m.group(group):
            unmatched.append(name)
        else:
            found.append(m.group(group))
    count = dict(Counter(found))
    captured = (f"From the {len(found)} name{'s' if len(found) != 1 else ''} it matches, params.pattern captures "
                f"these classes (files of each): {_counted(count)}") if found else like
    if unmatched:
        raise ValueError(f"{zip_url}: params.pattern {pattern!r} does not match the name of {len(unmatched)} of the "
                         f"{len(files)} files, or captures no class from it: {_quoted(unmatched)}. A file without "
                         "a class gets no label: widen the pattern so that it takes such names whole (re.fullmatch) "
                         f"and captures their class, or leave them out of the urls. {captured}")
    ids: dict[str, int] = {}
    fits = isinstance(classes, dict) and bool(classes)
    for k, v in classes.items() if isinstance(classes, dict) else ():
        # a class named by a number ('0', '1') comes from YAML as an int unless it is quoted: both name it
        if (not isinstance(k, (str, int)) or isinstance(k, bool) or not isinstance(v, int) or isinstance(v, bool)
                or not 1 <= v <= 255 or str(k) in ids):
            fits = False
            break
        ids[str(k)] = v
    if not fits:
        raise ValueError(f"{zip_url}: a label needs params.classes, a mapping of class names to ids from 1 to 255 "
                         f"(0 is 'no class': the canvas around a picture), such as {{'copepods': 1, 'snow': 2}}; "
                         f"got {classes!r}. {captured}")
    missing = {k: n for k, n in count.items() if k not in ids}
    if missing:
        raise ValueError(f"{zip_url}: params.classes names no id for the class{'es' if len(missing) > 1 else ''} "
                         f"{_counted(missing)}; it names {sorted(ids)}. {captured}. Give every captured class an id, "
                         "or leave its files out of the urls")
    return [ids[c] for c in found]


def _picture(io: IO, url: str, decode: bool) -> tuple[int, int, np.ndarray | None]:
    """(height, width, pixels) of a member that must be one colour picture: a TIFF of a single page with three
    unsigned 8-bit samples per pixel, photometric RGB. The member is fetched whole (a deflated member cannot be
    read from its middle, and a file is one plane). The pixels, as (3, height, width), are decoded with `decode`
    only and are then checked to have the stated height and width, so that a label lies where its picture does."""
    path = io.fetch(url)
    try:
        with tifffile.TiffFile(path) as tif:
            pages = len(tif.pages)
            if pages == 1 and tif.is_imagej:    # an ImageJ stack may keep its planes behind one IFD
                pages = int((tif.imagej_metadata or {}).get("images", 1))
            page = tif.pages[0]
            height, width, dtype = int(page.imagelength), int(page.imagewidth), page.dtype
            what = (f"{pages} page{'s' if pages != 1 else ''}, the first {height} x {width} (height x width) of "
                    f"{page.samplesperpixel} sample{'s' if page.samplesperpixel != 1 else ''} per pixel, "
                    f"{dtype if dtype is not None else str(page.bitspersample) + ' bits'}, photometric "
                    f"{getattr(page.photometric, 'name', page.photometric)}, compression "
                    f"{getattr(page.compression, 'name', page.compression)}")
            colour = (pages == 1 and page.samplesperpixel == 3 and int(page.photometric) == 2 and dtype == np.uint8
                      and page.axes in ("YXS", "SYX") and height >= 1 and width >= 1)
            planar = page.axes == "SYX"
            pixels = np.asarray(page.asarray()) if decode and colour else None
    except (tifffile.TiffFileError, ValueError, struct.error, IndexError, KeyError, OverflowError, zlib.error) as e:
        raise ValueError(f"{url}: its TIFF could not be read ({type(e).__name__}: {e}); the urls must stand for "
                         "TIFF pictures only") from e
    if not colour:
        raise ValueError(f"{url} is not one colour picture as this snippet reads it (a single page, three unsigned "
                         f"8-bit samples per pixel, photometric RGB): it has {what}. Leave such files out of the "
                         "urls, or use a snippet for them")
    if pixels is None:
        return height, width, None
    if pixels.shape != ((3, height, width) if planar else (height, width, 3)):
        raise ValueError(f"{url}: its header states {height} x {width} pixels (height x width) of three samples and "
                         f"its pixels are {' x '.join(map(str, pixels.shape))}; not read")
    return height, width, np.ascontiguousarray(pixels if planar else np.moveaxis(pixels, 2, 0))


def _sizes(io: IO, zip_url: str, files: list[str]) -> str:
    """What a canvas has to hold, for an error. The zip's directory states each member's unpacked length, and an
    uncompressed TIFF is as long as its pixels and a header, so the longest files hold the most pixels: one
    member of each of the longest lengths, and of lengths spaced through the rest, is measured here."""
    handle = io.open(zip_url)
    try:
        with zipfile.ZipFile(handle) as z:
            unpacked = {i.filename: i.file_size for i in z.infolist()}
    finally:
        handle.close()
    lengths: dict[int, list[str]] = {}
    for f in files:
        lengths.setdefault(unpacked[_split(f)[1] or ""], []).append(f)
    order = sorted(lengths, reverse=True)
    if len(order) > SAMPLE:
        top, rest = order[:SAMPLE // 2], order[SAMPLE // 2:]
        order = top + [rest[k * len(rest) // (SAMPLE - len(top))] for k in range(SAMPLE - len(top))]
    measured = [(_picture(io, lengths[n][0], False)[:2], n) for n in order]
    lines = [f"{h} x {w} ({_name(lengths[n][0])!r}; {len(lengths[n])} of {n} bytes)" for (h, w), n in measured]
    height, width = max(h for (h, _), _ in measured), max(w for (_, w), _ in measured)
    which = ("one file of each was measured" if len(order) == len(lengths) else
             f"one file of each of {len(order)} was measured (the {SAMPLE // 2} longest and {len(order) - SAMPLE // 2} "
             "spaced through the rest)")
    return (f"The {len(files)} files the urls stand for have {len(lengths)} different unpacked lengths in the zip's "
            f"directory, and {which}, longest first, as height x width (the file; how many files are that long): "
            f"{'; '.join(lines)}. The largest measured are {height} high and {width} wide, so a canvas of "
            f"[{height}, {width}] holds every file measured. That is a measurement of {len(order)} files, not of "
            "all: files of one length need not be of one size (a 50 x 55 and a 55 x 50 picture are as long), and a "
            "long narrow picture is not among the longest files. A file larger than the canvas raises with its "
            "name and size when its plane is read, and the canvas is then raised to hold it")


def _canvas(io: IO, zip_url: str, files: list[str], canvas: object) -> tuple[int, int]:
    """params.canvas as (height, width); the error of a missing or unfit one measures a few of the pictures."""
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"{zip_url}: set params.canvas to the [height, width] of every plane, at least the largest "
                         f"picture's; got {canvas!r}. {_sizes(io, zip_url, files)}")
    return canvas[0], canvas[1]


class _Planes:
    """The files as z planes on a canvas, each picture in the centre of its plane (row (H - h) // 2, column
    (W - w) // 2) and 0 around it. Without `ids` the pictures, zcyx; with `ids` the label, zyx: plane k is ids[k]
    over the height x width that file k's header states. A member is fetched when a read first asks for its
    plane; the plane built last is kept, so the three c planes of a picture cost one decode."""

    access = "plane"            # a picture is one zip member: any region of a plane costs its member whole
    voxel_size_nm = None        # the files carry no resolution tags, and a tag would be known only at read
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[str], canvas: tuple[int, int], ids: list[int] | None):
        self._io, self._files, self._canvas, self._ids = io, files, canvas, ids
        self.axes = "zcyx" if ids is None else "zyx"
        self._inner = self.axes[1:]
        self._plane_shape = (3, *canvas) if ids is None else canvas
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def _built(self, k: int) -> np.ndarray:
        url = self._files[k]
        height, width, pixels = _picture(self._io, url, self._ids is None)
        H, W = self._canvas
        if height > H or width > W:
            raise ValueError(f"{url} is {height} x {width} pixels (height x width), larger than params.canvas "
                             f"[{H}, {W}]: nothing is cut, so give the raw and its label a canvas of at least "
                             f"[{max(height, H)}, {max(width, W)}]. The sizes are not read at open; leave "
                             "params.canvas out for the sizes of a sample of the files")
        y, x = (H - height) // 2, (W - width) // 2
        plane = np.zeros(self._plane_shape, self.dtype)
        plane[..., y:y + height, x:x + width] = self._ids[k] if self._ids is not None else pixels
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._built(k))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in self._inner)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._files))[z])[index])     # IndexError out of range, as numpy
        planes = [np.array(self._plane(k)[index]) for k in range(len(self._files))[z]]
        if not planes:              # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, bool)[index].shape), self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    zip_url, files = _files(list(src.urls), io)
    label = params.get("pattern") is not None or params.get("classes") is not None
    ids = _class_ids(zip_url, files, params.get("pattern"), params.get("classes")) if label else None
    return _Planes(io, files, _canvas(io, zip_url, files, params.get("canvas")), ids)
