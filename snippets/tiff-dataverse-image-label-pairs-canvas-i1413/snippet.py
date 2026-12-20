"""The picture and label TIFFs of a Dataverse dataset that holds them as loose files, a pair per region: an 8-bit
RGB picture `<stem>.tif` and its integer label `<stem>-1.tif`, of a height and width that differ from pair to
pair, one pair per z plane on a canvas.

urls: the dataset's JSON file listing, one url, e.g.
https://dataverse.harvard.edu/api/datasets/:persistentId/?persistentId=doi:10.7910/DVN/JGEQPS
A Dataverse dataset has no zip and no directory index; the listing names every file with the id its bytes are
served under. It is fetched whole (`io.fetch`: the API states no length for it), and file <id> is read from
<scheme>://<host>/api/access/datafile/<id> of the listing's host.

The files named as TIFFs are divided by name: one whose name, without its ending, ends in params.label_suffix
('-1') is a label, and its picture is the file named without that suffix. Every picture must have its label and
every label its picture; a file without its partner raises at open and is named. The pairs are in the order of
the pictures' names as text, and pair k is plane k of both arrays.

- params.role 'image': zcyx uint8, (pairs, 3, canvas height, canvas width); plane k is picture k (red, green and
  blue as c) unchanged at the top left of the canvas, 0 beyond it.
- params.role 'label': zyx, the same planes, in the label files' integer type; plane k is label k unchanged at the
  top left, 0 (background) beyond it. Label k must have the height and width of picture k.

Open reads the listing and the first pair's file of its role (the label's type, the picture's pixel size). Every
other file is asked for when a read first needs its plane; one larger than the canvas raises then, with its
name, its size and the canvas that holds it.
"""
from __future__ import annotations

import json
import re
import struct
from typing import BinaryIO, Iterator, NamedTuple
from contextlib import contextmanager

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]

ENDINGS = (".tif", ".tiff")     # the files that take part are named so, in any case
ROLES = ("image", "label")
SUFFIX = "-1"                   # what a label's name has behind its picture's, before the ending
RGB, GREY = 2, 1                # the photometric interpretations read: RGB pictures, MINISBLACK labels
NAMED = 5                       # names quoted in an error
SHOWN = 12                      # suffixes or sizes listed in an error
SAMPLE = 32                     # pictures measured for the error of a missing canvas
# A file up to this long is staged whole (`io.fetch`), in one request: read by range it would be a request for
# its header and more for its rows, and each goes through the Dataverse gateway, which redirects every request
# to storage and refuses a client that sends too many. A longer file is read by range.
WHOLE = 8 << 20
UNITS_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7}
BROKEN = (tifffile.TiffFileError, ValueError, struct.error, IndexError, KeyError, OverflowError)
FORMS = ("urls is one url, the JSON file listing of a Dataverse dataset: "
         "https://<host>/api/datasets/:persistentId/?persistentId=<doi> (the latest version), "
         "https://<host>/api/datasets/:persistentId/versions/<n.m>?persistentId=<doi> (one version) or "
         "https://<host>/api/datasets/:persistentId/versions/<n.m>/files?persistentId=<doi> (its files). The "
         "files are paired by name and read from https://<host>/api/access/datafile/<id>")
READS = {"image": "a picture is a TIFF of a single page of three unsigned 8-bit samples per pixel, photometric RGB",
         "label": "a label is a TIFF of a single page of one integer sample per pixel (8, 16 or 32 bits), "
                  "photometric MINISBLACK, whose values are the ids"}


class _File(NamedTuple):
    """One entry of the listing."""
    name: str               # `directoryLabel/label`, or `label` for a file in no folder
    id: int                 # the datafile id its bytes are served under
    size: int | None        # its length in bytes, where the listing states it
    restricted: bool        # a file the host serves to its owner only


class _Pair(NamedTuple):
    image: _File
    label: _File


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    samples: int
    dtype: np.dtype             # of the samples, in this machine's byte order
    stored: np.dtype | None     # as the file stores them, when the rows can be read as they are, else None
    offset: int                 # where the first row starts, when `stored` is not None
    pixel_nm: tuple[float, float] | None   # (y, x) of a pixel in nm, where the file states a calibrated unit


def _stem(name: str) -> str | None:
    """The name without its TIFF ending, or None for a file that is not named as a TIFF."""
    low = name.lower()
    return next((name[:-len(e)] for e in ENDINGS if low.endswith(e) and len(name) > len(e)), None)


def _quoted(names: list[str]) -> str:
    return ", ".join(map(repr, names[:NAMED])) + (f", ... ({len(names)} in all)" if len(names) > NAMED else "")


def _listing(io: IO, url: str) -> tuple[str, list[_File]]:
    """(the url that file ids are appended to, the files the listing names). The listing is fetched whole: the
    Dataverse API states no length for it, so it cannot be read by range."""
    host = re.match(r"https?://[^/?#]+/", url)
    if host is None or "::" in url[host.end():]:
        raise ValueError(f"{FORMS}. Got {url!r}")
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError:      # not JSON, or not text at all
        raise ValueError(f"{url} is not a Dataverse file listing: its {len(data)} bytes are not JSON (they start "
                         f"{data[:16]!r}). A page of the host's own in place of the listing (Dataverse answers "
                         "with an HTML page and status 200 while it is under maintenance) goes with a job that "
                         f"asks again later; otherwise {FORMS}") from None
    found = doc.get("data") if isinstance(doc, dict) else None
    if isinstance(found, dict) and isinstance(found.get("latestVersion"), dict):
        found = found["latestVersion"]
    entries = found.get("files") if isinstance(found, dict) else found
    if not isinstance(entries, list):
        keys = sorted(map(str, doc))[:12] if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url} is JSON but not a Dataverse file listing: it has no list of files at "
                         f"data.latestVersion.files, data.files or data (it holds {keys}). {FORMS}")
    files = []
    for n, entry in enumerate(entries):
        held = entry.get("dataFile") if isinstance(entry, dict) else None
        ident = held.get("id") if isinstance(held, dict) else None
        label = (entry.get("label") or held.get("filename")) if isinstance(held, dict) else None
        if not isinstance(ident, int) or isinstance(ident, bool) or not isinstance(label, str) or not label:
            raise ValueError(f"{url}: entry {n} of the listing's files has no dataFile.id and label "
                             f"({str(entry)[:200]!r}); not a Dataverse file listing as this snippet reads it")
        folder = entry.get("directoryLabel") or held.get("directoryLabel")
        folder = folder.strip("/") if isinstance(folder, str) else ""
        size = held.get("filesize")
        files.append(_File(f"{folder}/{label}" if folder else label, ident,
                           size if isinstance(size, int) and not isinstance(size, bool) else None,
                           entry.get("restricted") is True))
    return f"{host[0]}api/access/datafile/", files


def _offer(files: list[_File]) -> str:
    """What the listing names, for an error: how many files are named as TIFFs, some of them, the files that are
    not, and the suffixes by which one TIFF's name continues another's: what params.label_suffix can be."""
    stems = {s: f.name for f in files if (s := _stem(f.name)) is not None}
    others = sorted(f.name for f in files if _stem(f.name) is None)
    behind: dict[str, int] = {}
    for stem in stems:
        for cut in range(1, len(stem)):
            if stem[:cut] in stems:
                behind[stem[cut:]] = behind.get(stem[cut:], 0) + 1
    ranked = sorted(behind.items(), key=lambda kv: (-kv[1], kv[0]))
    return (f"The listing names {len(files)} files, {len(stems)} of them as TIFFs ({', '.join(ENDINGS)}, any case)"
            + (f": {_quoted(sorted(stems.values()))}" if stems else "")
            + (f"; {len(others)} other files take no part: {_quoted(others)}" if others else "")
            + ". " + ("The suffixes by which one TIFF's name (without its ending) continues another's, with the "
                      "number of such files: "
                      + ", ".join(f"{s!r} ({n})" for s, n in ranked[:SHOWN])
                      + (f" and {len(ranked) - SHOWN} more" if len(ranked) > SHOWN else "")
                      if ranked else "No TIFF's name continues another's, so no suffix pairs them"))


def _pairs(url: str, files: list[_File], suffix: object) -> list[_Pair]:
    """Each picture with its label, in the order of the pictures' names as text. A TIFF whose name without the
    ending ends in the suffix is a label, any other TIFF a picture; every one must have its partner."""
    if not isinstance(suffix, str) or not suffix or "/" in suffix:
        raise ValueError(f"{url}: params.label_suffix is what a label's name has behind its picture's, before the "
                         f"ending ({SUFFIX!r} when left out: a.tif and a{SUFFIX}.tif), a text without '/'; got "
                         f"{suffix!r}. {_offer(files)}")
    stems: dict[str, _File] = {}
    for f in files:
        stem = _stem(f.name)
        if stem is None:
            continue
        if stem in stems:
            raise ValueError(f"{url}: the listing names {stems[stem].name!r} (file id {stems[stem].id}) and "
                             f"{f.name!r} (file id {f.id}): two TIFFs of one name, so a pair is not one picture "
                             "and one label")
        stems[stem] = f
    labels = {s for s in stems if s.endswith(suffix)}
    images = sorted(s for s in stems if s not in labels)
    alone = [stems[s].name for s in images if s + suffix not in labels]
    orphans = sorted(stems[s].name for s in labels if s[:-len(suffix)] not in stems or s[:-len(suffix)] in labels)
    if not images or not labels or alone or orphans:
        raise ValueError(
            f"{url}: params.label_suffix {suffix!r} does not pair the listing's TIFFs: {len(images)} are pictures "
            f"(their names do not end in it) and {len(labels)} labels (their names do)"
            + (f"; {len(alone)} pictures have no label <name>{suffix}: {_quoted(alone)}" if alone else "")
            + (f"; {len(orphans)} labels have no picture named without the suffix: {_quoted(orphans)}"
               if orphans else "")
            + f". This snippet reads complete pairs only. {_offer(files)}")
    pairs = [_Pair(stems[s], stems[s + suffix]) for s in images]
    locked = [f.name for p in pairs for f in p if f.restricted]
    if locked:
        raise ValueError(f"{url}: {len(locked)} of the paired files are restricted ({_quoted(locked)}): the host "
                         "serves them to their owner only, so the pairs cannot be read")
    return pairs


def _unit_nm(unit: object) -> float | None:
    """The length in nm of an ImageJ unit, which ImageJ may write with its micro sign escaped (\\u00B5m)."""
    if not isinstance(unit, str):
        return None
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), unit).strip().lower()
    return UNITS_NM.get(text)


def _pixel_nm(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> tuple[float, float] | None:
    """(y, x) of a pixel in nm, from an ImageJ file's unit and the resolution tags, which count pixels per that
    unit. A file without a calibrated unit states a print density at most, which is not a pixel size."""
    unit = _unit_nm((tif.imagej_metadata or {}).get("unit")) if tif.is_imagej else None
    if unit is None:
        return None
    per = []
    for name in ("YResolution", "XResolution"):
        tag = page.tags.get(name)
        value = tag.value if tag is not None else None
        if not (isinstance(value, tuple) and len(value) == 2 and value[0] > 0 and value[1] > 0):
            return None
        per.append(unit * value[1] / value[0])
    return per[0], per[1]


def _plain(page: tifffile.TiffPage, itemsize: int) -> int | None:
    """File offset of the first row when the rows are stored as they are, in one run, pixel after pixel, so that
    rows can be taken from the file without decoding; else None."""
    if (page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled
            or (page.samplesperpixel > 1 and page.planarconfig != 1)):
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    if not offsets or len(offsets) != len(counts):
        return None
    if sum(counts) != page.imagelength * page.imagewidth * page.samplesperpixel * itemsize:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _layout(tif: tifffile.TiffFile, role: str, where: str) -> _Layout:
    """The layout of a file that is what its role reads (READS); any other file raises with what it holds."""
    try:
        page = tif.pages[0]
        pages = 2 if tif.pages.is_multipage else 1      # the first two IFDs at most: a long stack is not walked
        if pages == 1 and tif.is_imagej:                # an ImageJ stack may keep its planes behind one IFD
            pages = int((tif.imagej_metadata or {}).get("images", 1))
        height, width, samples = int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel)
        dtype, photometric = page.dtype, int(page.photometric)
        what = (f"{'several pages' if pages != 1 else '1 page'}, the first {height} x {width} (height x width) of "
                f"{samples} sample{'s' if samples != 1 else ''} per pixel, "
                f"{dtype if dtype is not None else str(page.bitspersample) + ' bits'}, photometric "
                f"{getattr(page.photometric, 'name', page.photometric)}, compression "
                f"{getattr(page.compression, 'name', page.compression)}")
        fits = pages == 1 and dtype is not None and int(page.imagedepth) == 1 and height >= 1 and width >= 1
        if role == "image":
            fits = fits and samples == 3 and dtype == np.uint8 and photometric == RGB
        else:
            fits = (fits and samples == 1 and dtype.kind in "ui" and dtype.itemsize in (1, 2, 4)
                    and photometric == GREY)
        if not fits:
            stored, offset, pixel = None, 0, None
        else:
            dtype = np.dtype(dtype)
            offset = _plain(page, dtype.itemsize)
            stored = None if offset is None else dtype.newbyteorder(tif.byteorder)
            pixel = _pixel_nm(tif, page)
    except BROKEN as e:
        raise ValueError(f"{where}: its TIFF could not be read ({type(e).__name__}: {e})") from e
    if not fits:
        raise ValueError(f"{where} has {what}; as params.role {role!r}, {READS[role]}. The files are divided by "
                         "name: a file whose name ends in params.label_suffix before its ending is a label, any "
                         "other TIFF a picture")
    return _Layout(height, width, samples, dtype, stored, offset or 0, pixel)


def _segments(page: tifffile.TiffPage, lay: _Layout, y0: int, y1: int) -> np.ndarray:
    """Rows y0:y1 of a page whose rows are not stored as they are: the strips or tiles that hold those rows are
    read and decoded, no others. Samples stored a plane each (three planes of red, green and blue) are decoded
    whole."""
    if lay.samples > 1 and page.planarconfig != 1:
        whole = np.asarray(page.asarray())                              # (samples, height, width)
        return np.moveaxis(whole, 0, -1)[y0:y1]
    out = np.zeros((y1 - y0, lay.width, lay.samples), lay.dtype)
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)         # where segment i lies; nothing is decoded
        ya, yb = max(y, y0), min(y + h, y1)
        if ya >= yb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                         # (1, rows, columns, samples)
        xb = min(x + w, lay.width)
        out[ya - y0:yb - y0, x:xb] = seg[0, ya - y:yb - y, :xb - x]
    return out


class _Store:
    """The files of the listing as opened TIFFs, each under its datafile id."""

    def __init__(self, io: IO, listing: str, base: str):
        self._io, self.listing, self._base = io, listing, base

    def where(self, f: _File) -> str:
        return f"{f.name} ({self._base}{f.id})"

    def _handle(self, f: _File) -> BinaryIO:
        """The file's bytes: staged whole when it is short or its host serves no ranges, else read by range. They
        must be as many as the listing states: the gateway has answered a request for a file with a page of its
        own and status 200 (seen once in 254 files, after a 502), which is then what the transport holds."""
        url = f"{self._base}{f.id}"
        try:
            fh = self._io.open(url)
            if fh.seek(0, 2) <= WHOLE:
                fh.close()
                fh = open(self._io.fetch(url), "rb")
        except NeedsFetch:
            fh = open(self._io.fetch(url), "rb")
        try:
            size = fh.seek(0, 2)
            fh.seek(0)
            if f.size is not None and size != f.size:
                raise ValueError(f"{self.where(f)}: the host served {size} bytes where the listing states "
                                 f"{f.size} (they start {fh.read(16)!r}): not the file, e.g. a page the gateway "
                                 "sent in its place. A job that asks again gets the file")
        except BaseException:
            fh.close()
            raise
        return fh

    @contextmanager
    def open(self, f: _File, role: str) -> Iterator[tuple[tifffile.TiffFile, _Layout]]:
        """The file opened, its header read and checked against its role."""
        with self._handle(f) as fh:
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                fh.seek(0)
                raise ValueError(f"{self.where(f)} is not a TIFF file ({e}; it starts {fh.read(8)!r})") from None
            with tif:
                yield tif, _layout(tif, role, self.where(f))

    def layout(self, f: _File, role: str) -> _Layout:
        with self.open(f, role) as (_, lay):
            return lay

    def rows(self, f: _File, tif: tifffile.TiffFile, lay: _Layout, y0: int, y1: int) -> np.ndarray:
        """Rows y0:y1 of the file's page, as (rows, width, samples) in the machine's byte order."""
        if lay.stored is None:
            try:
                got = _segments(tif.pages[0], lay, y0, y1)
            except BROKEN as e:
                raise ValueError(f"{self.where(f)}: its pixels could not be decoded "
                                 f"({type(e).__name__}: {e})") from e
            if got.shape != (y1 - y0, lay.width, lay.samples) or got.dtype != lay.dtype:
                raise ValueError(f"{self.where(f)}: its pixels decode as {got.dtype} {got.shape}, not the "
                                 f"{lay.dtype} {(y1 - y0, lay.width, lay.samples)} its header states")
            return got
        row = lay.width * lay.samples * lay.stored.itemsize
        fh = tif.filehandle
        fh.seek(lay.offset + y0 * row)
        buf = fh.read((y1 - y0) * row)      # whole rows: the transport reads in blocks, columns save nothing
        if len(buf) != (y1 - y0) * row:
            raise ValueError(f"{self.where(f)}: the file ends inside its pixel data")
        return np.frombuffer(buf, lay.stored).reshape(y1 - y0, lay.width, lay.samples).astype(lay.dtype, copy=False)


def _sizes(store: _Store, pairs: list[_Pair]) -> str:
    """What a canvas has to hold, for an error. Open otherwise asks for the first pair alone, and every file is
    requests to a gateway that refuses a client that sends too many, so a sample of the pictures is measured: the
    listing states each file's length, and an uncompressed picture is as long as its pixels and a header, so the
    longest files are measured and as many spaced through the rest."""
    n = len(pairs)
    order = sorted(range(n), key=lambda k: (-(pairs[k].image.size or 0), k))        # the longest first
    if n > SAMPLE:
        top, rest = order[:SAMPLE // 2], order[SAMPLE // 2:]
        order = top + [rest[i * len(rest) // (SAMPLE - len(top))] for i in range(SAMPLE - len(top))]
    sizes = [(store.layout(pairs[k].image, "image"), k) for k in order]
    height, width = max(lay.height for lay, _ in sizes), max(lay.width for lay, _ in sizes)
    lines = [f"{lay.height} x {lay.width} (plane {k}, {pairs[k].image.name!r}, "
             f"{'no stated length' if pairs[k].image.size is None else str(pairs[k].image.size) + ' bytes'})"
             for lay, k in sizes]
    return (("Every picture was measured" if len(order) == n else
             f"The pictures of {len(order)} of the {n} pairs were measured (the {SAMPLE // 2} longest files and "
             f"{len(order) - SAMPLE // 2} spaced through the rest)")
            + f", longest first, as height x width: {'; '.join(lines)}. The largest measured are {height} high and "
            f"{width} wide, so a canvas of [{height}, {width}] holds every picture measured"
            + ("" if len(order) == n else ". A picture that was not measured may be higher or wider (a file's "
               "length says how many pixels it has, not its height): it raises with its name and size when its "
               "plane is read, and the canvas is then raised to hold it"))


def _canvas(store: _Store, pairs: list[_Pair], canvas: object) -> tuple[int, int]:
    """params.canvas as (height, width); the error of a missing or unfit one measures some of the pictures."""
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"{store.listing}: set params.canvas to the [height, width] of every plane, at least "
                         f"the largest picture's; got {canvas!r}. {_sizes(store, pairs)}")
    return canvas[0], canvas[1]


class _Planes:
    """The pairs as z planes on a canvas: the pictures (role 'image', zcyx) or their labels (role 'label', zyx),
    each file unchanged at the top left of its plane and 0 beyond it. A file is asked for when a read first needs
    its plane."""

    # one file per z plane: a read costs the plane's file, whatever the box (a file of up to 8 MiB is staged in
    # one request; of a longer one, a box costs its rows where the pixels are stored as they are)
    access = "plane"

    def __init__(self, store: _Store, pairs: list[_Pair], canvas: tuple[int, int], role: str):
        self._store, self._pairs, self._canvas, self._role = store, pairs, canvas, role
        first = self._checked(0, store.layout(self._file(0), role))     # the first pair's file of this role
        self.axes = "zcyx" if role == "image" else "zyx"                # z also for one pair
        self.shape = (len(pairs), 3, *canvas) if role == "image" else (len(pairs), *canvas)
        self.dtype = first.dtype
        # the label files state no pixel size; a label is on its picture's grid, and the harness takes the raw's
        self._pixel = first.pixel_nm if role == "image" else None
        self.voxel_size_nm = None if self._pixel is None else {"y": self._pixel[0], "x": self._pixel[1]}
        self._matched: set[int] = set()     # the planes whose label was found as large as its picture

    def _file(self, k: int) -> _File:
        return self._pairs[k].image if self._role == "image" else self._pairs[k].label

    def _checked(self, k: int, lay: _Layout) -> _Layout:
        """The layout of plane k's file, which must lie within the canvas."""
        if lay.height > self._canvas[0] or lay.width > self._canvas[1]:
            raise ValueError(f"{self._store.where(self._file(k))}, plane {k}, is {lay.height} x {lay.width} pixels "
                             f"(height x width), larger than params.canvas {list(self._canvas)}: give the image "
                             f"and the label array a canvas of at least [{max(lay.height, self._canvas[0])}, "
                             f"{max(lay.width, self._canvas[1])}]. The sizes are not read at open; leave "
                             "params.canvas out for the sizes of a sample of the pictures")
        return lay

    def _agrees(self, k: int, lay: _Layout) -> None:
        """What plane k's file must share with the array, which the first pair's file gave it."""
        f = self._file(k)
        if lay.dtype != self.dtype:
            raise ValueError(f"{self._store.where(f)}, plane {k}, holds {lay.dtype} where the first label, "
                             f"{self._pairs[0].label.name}, holds {self.dtype}: the labels of one array are of "
                             "one type")
        if self._role == "image" and lay.pixel_nm != self._pixel:
            raise ValueError(f"{self._store.where(f)}, plane {k}, states a pixel of {lay.pixel_nm} nm (y, x) where "
                             f"the first picture, {self._pairs[0].image.name}, states {self._pixel}: the array "
                             "reports one voxel size, the first picture's, so it does not hold this picture")
        if self._role == "label" and k not in self._matched:
            # the label lies where its picture lies only when both are of one size: the picture's header says
            image = self._store.layout(self._pairs[k].image, "image")
            if (image.height, image.width) != (lay.height, lay.width):
                raise ValueError(f"{self._store.where(f)}, plane {k}, is {lay.height} x {lay.width} pixels "
                                 f"(height x width) and its picture {self._store.where(self._pairs[k].image)} is "
                                 f"{image.height} x {image.width}: the label is not on its picture's grid")
            self._matched.add(k)

    def _plane(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane k as (rows, columns, samples): the file where the box meets it,
        0 on the canvas beyond."""
        f = self._file(k)
        with self._store.open(f, self._role) as (tif, lay):
            self._agrees(k, self._checked(k, lay))
            box = np.zeros((y1 - y0, x1 - x0, lay.samples), self.dtype)
            ya, xa = min(y1, lay.height), min(x1, lay.width)
            if y0 < ya and x0 < xa:
                box[:ya - y0, :xa - x0] = self._store.rows(f, tif, lay, y0, ya)[:, x0:xa]
        return box

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        wanted = dict(zip(self.axes, map(np.atleast_1d, asked)))
        zs, rows, cols = wanted["z"], wanted["y"], wanted["x"]
        samples = wanted.get("c", np.zeros(1, np.intp))
        out = np.zeros((len(zs), len(samples), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(zs.tolist()):
                box = self._plane(k, y0, y1, x0, x1)
                out[i] = np.moveaxis(box, 2, 0)[np.ix_(samples, rows - y0, cols - x0)]
        if self._role == "label":
            out = out[:, 0]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) != 1:
        raise ValueError(f"{FORMS}. Got {urls}")
    url, params = urls[0], src.params
    base, files = _listing(io, url)
    pairs = _pairs(url, files, params.get("label_suffix", SUFFIX))
    held = (f"The listing pairs {len(pairs)} pictures with their labels, in the order of the pictures' names: "
            + ", ".join(f"{p.image.name} with {p.label.name}" for p in pairs[:2]) + (", ..." if len(pairs) > 2 else ""))
    role, count = params.get("role"), params.get("count")
    if role not in ROLES:
        raise ValueError(f"{url}: set params.role to 'image' (the RGB pictures, zcyx uint8) or 'label' (their "
                         f"labels, zyx, on the same planes); got {role!r}. {held}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count != len(pairs)):
        raise ValueError(f"{url}: params.count is the number of pairs, a whole number, and says {count!r}: the "
                         f"listing changed, or the binding is wrong. {held}")
    store = _Store(io, url, base)
    return _Planes(store, pairs, _canvas(store, pairs, params.get("canvas")), role)
