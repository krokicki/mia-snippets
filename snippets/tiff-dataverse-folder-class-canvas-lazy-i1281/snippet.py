"""The grey TIFF files of a Dataverse dataset, which has no zip and no directory index but a JSON file listing,
of differing height and width, one single-page file per z plane on a canvas, and the class that each file's
folder stands for as a label on the same planes.

urls: the dataset's file listing, one url, e.g.
https://dataverse.harvard.edu/api/datasets/:persistentId/?persistentId=doi:10.7910/DVN/5O0SF7
It is fetched whole once (`io.fetch`). Each entry gives a file's id, its name (`label`) and its folder
(`directoryLabel`); file <id> is read from <scheme>://<host>/api/access/datafile/<id> of the listing's host.
params.glob chooses the files by `folder/name` (`*` also crosses `/`), in the order of those names with digit
runs as numbers; file k is plane k.

- without params.classes: zyx uint8; plane k is picture k unchanged at the top left of a canvas of params.canvas
  [height, width], 0 beyond it. A picture is one page of one unsigned 8-bit sample per pixel, grey (MINISBLACK)
  or palette (PALETTE) with a colormap that is a grey scale rising with the stored value; the stored values are
  returned and no colormap is applied.
- with params.classes ({folder name: id 1..255}): zyx uint8; plane k is the id of the folder directly above
  file k over the picture's own height x width, 0 beyond.

No file is asked for at open: a file is opened when a read first asks for its plane, and a picture larger than
the canvas raises with its name and size then.
"""
from __future__ import annotations

import json
import re
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]

ENDINGS = (".tif", ".tiff")     # what a matched file must be named as (any case): open looks into no file
GREY, PALETTE = 1, 3            # the photometric interpretations read: MINISBLACK and PALETTE
SHOWN = 40                      # folders or sizes listed in an error
NAMED = 5                       # file names quoted in an error
SAMPLE = 32                     # files measured for the error of a missing canvas, each read as a plane's file is
# The transport asks for a run of bytes in pieces of this size, so a file up to this long is one request when it
# is read through, and it is read through when it is opened. Read by range it is two requests for its header alone
# (its first bytes, and an IFD that many writers, this deposit's too, put behind the pixels) and more for its rows,
# and each goes through the Dataverse gateway, which redirects every request to storage and refuses a client that
# sends too many (403, seen after about 250 requests within a minute). A longer file is read by range.
RUN = 8 << 20
FORMS = ("urls is one url, the JSON file listing of a Dataverse dataset: "
         "https://<host>/api/datasets/:persistentId/?persistentId=<doi> (the latest version), "
         "https://<host>/api/datasets/:persistentId/versions/<n.m>?persistentId=<doi> (one version) or "
         "https://<host>/api/datasets/:persistentId/versions/<n.m>/files?persistentId=<doi> (its files). The files "
         "are chosen by params.glob and read from https://<host>/api/access/datafile/<id>")
READS = ("this snippet reads one grey picture per file: a single page of one unsigned 8-bit sample per pixel that "
         "is grey with 0 as black (photometric MINISBLACK) or a palette file (photometric PALETTE) whose ColorMap "
         "is a grey scale that rises with the stored value. It returns the stored values and applies no colormap")


class _File(NamedTuple):
    """One entry of the listing."""
    name: str               # `directoryLabel/label`, or `label` for a file in no folder
    id: int                 # the datafile id its bytes are served under
    size: int | None        # its length in bytes, where the listing states it
    restricted: bool        # a file the host serves to its owner only


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    offset: int | None      # where the pixels start when they are stored raw in one run, rows in order


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _ending(name: str) -> str:
    base = name.rpartition("/")[2]
    return base[base.rfind("."):] if "." in base else "(none)"


def _folder(name: str) -> str:
    """The name of the folder directly above a file: its class."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _counted(count: dict[str, int], shown: int = SHOWN) -> str:
    """'name' (n), ... in natural order, cut after `shown`."""
    items = sorted(count.items(), key=lambda kv: _natural(kv[0]))
    return ", ".join(f"{k!r} ({n})" for k, n in items[:shown]) + \
        (f" and {len(items) - shown} more" if len(items) > shown else "")


def _quoted(names: list[str]) -> str:
    return ", ".join(map(repr, names[:NAMED])) + (", ..." if len(names) > NAMED else "")


def _tally(keys: list[str]) -> dict[str, int]:
    count: dict[str, int] = {}
    for key in keys:
        count[key] = count.get(key, 0) + 1
    return count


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
                         f"{data[:16]!r}). {FORMS}") from None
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
    """What the listing names, for an error: its folders as globs with their file counts, the globs that span
    the folders of one parent, and the endings of the names."""
    if not files:
        return "the listing names no files"
    folders = _tally([f.name.rpartition("/")[0] for f in files])
    parents: dict[str, set[str]] = {}
    for folder in folders:
        if folder:
            parents.setdefault(folder.rpartition("/")[0], set()).add(folder)
    spans = {(p + "/" if p else "") + "*": sum(folders[f] for f in inside)
             for p, inside in parents.items() if len(inside) > 1}
    return (f"the listing's {len(files)} files lie in {len(folders)} folder{'s' if len(folders) > 1 else ''}: "
            + _counted({f + "/*" if f else "(no folder)": n for f, n in folders.items()})
            + ("; a glob that spans the folders of one parent: " + _counted(spans) if spans else "")
            + "; the names end in " + _counted(_tally([_ending(f.name) for f in files]), 12))


def _matching(url: str, files: list[_File], patterns: object, count: object) -> list[_File]:
    """The files that params.glob names (a glob over `folder/name` whose `*` also crosses `/`, one full name,
    or a list of them), in the order of their full names. Every one must be named as a TIFF file;
    params.count, when given, is how many there must be."""
    globs = [patterns] if isinstance(patterns, str) else patterns
    if not (isinstance(globs, list) and globs and all(isinstance(g, str) and g for g in globs)):
        raise ValueError(f"{url}: set params.glob to a glob over the files' names as folder/name (fnmatch syntax, "
                         "case-sensitive, * also crosses /) such as 'CNT-Cluster/*.tif' or '*/*.tif', to one "
                         f"file's full name, or to a list of them; got {patterns!r}. {_offer(files)}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"{url}: params.count is the number of files params.glob must match, a whole number "
                         f"from 1; got {count!r}")
    found = sorted((f for f in files if any(f.name == g or fnmatchcase(f.name, g) for g in globs)),
                   key=lambda f: _natural(f.name))
    if not found:
        raise ValueError(f"{url}: no file matches params.glob {patterns!r}; {_offer(files)}")
    for a, b in zip(found, found[1:]):
        if a.name == b.name:
            raise ValueError(f"{url}: params.glob {patterns!r} matches the name {a.name!r}, which the listing "
                             f"holds twice (file ids {a.id} and {b.id})")
    others = [f.name for f in found if not f.name.lower().endswith(ENDINGS)]
    if others:
        raise ValueError(f"{url}: {len(others)} of the {len(found)} files that params.glob {patterns!r} matches "
                         f"are not named as TIFF files ({_quoted(others)}). The matched names end in "
                         f"{_counted(_tally([_ending(f.name) for f in found]))}; this snippet takes the endings "
                         f"{', '.join(ENDINGS)} in any case and looks into no file at open. Give params.glob as "
                         "the glob of the TIFF pictures, such as '*/*.tif'")
    locked = [f.name for f in found if f.restricted]
    if locked:
        raise ValueError(f"{url}: {len(locked)} of the {len(found)} files that params.glob {patterns!r} matches "
                         f"are restricted ({_quoted(locked)}): the host serves them to their owner only. Narrow "
                         "params.glob to the files that are open")
    if count is not None and count != len(found):
        folders = _tally([f.name.rpartition("/")[0] + "/*" if "/" in f.name else "(no folder)" for f in found])
        raise ValueError(f"{url}: params.glob {patterns!r} matches {len(found)} files and params.count says "
                         f"{count}: the listing changed, or the binding is wrong. The matched files lie in: "
                         f"{_counted(folders)}")
    return found


def _class_ids(url: str, matched: list[_File], classes: object) -> list[int]:
    """The id that params.classes gives the folder directly above each file."""
    loose = [f.name for f in matched if "/" not in f.name]
    if loose:
        raise ValueError(f"{url}: {len(loose)} of the {len(matched)} files that params.glob matches lie in no "
                         f"folder, so they have no class ({_quoted(loose)}). Narrow params.glob to the files in "
                         "class folders")
    count = _tally([_folder(f.name) for f in matched])
    lie = (f"The {len(matched)} files that params.glob matches lie in these folders (the name of the folder "
           f"directly above a file is its class): {_counted(count)}")
    ids: dict[str, int] = {}
    fits = isinstance(classes, dict) and bool(classes)
    for k, v in classes.items() if fits else ():
        # a folder named by a number ('0', '1', '2') comes from YAML as an int unless it is quoted: both name it
        if (not isinstance(k, (str, int)) or isinstance(k, bool) or not isinstance(v, int) or isinstance(v, bool)
                or not 1 <= v <= 255 or str(k) in ids):
            fits = False
            break
        ids[str(k)] = v
    if not fits:
        raise ValueError(f"{url}: params.classes must map folder names to class ids from 1 to 255 (0 is 'no "
                         f"class'), each folder once, such as {{'CNT-Cluster': 1, 'NonCNT': 2}}; got {classes!r}. "
                         f"{lie}")
    missing = {k: n for k, n in count.items() if k not in ids}
    if missing:
        raise ValueError(f"{url}: params.classes names no id for the folder{'s' if len(missing) > 1 else ''} "
                         f"{_counted(missing)}; it names {sorted(ids)}. {lie}. Give every folder an id in "
                         "params.classes, or narrow params.glob to the folders that are classes")
    return [ids[_folder(f.name)] for f in matched]


def _shown(colormap: np.ndarray, value: int) -> str:
    """How a viewer that applies the colormap shows a stored value: its entry, as 8 bits a colour."""
    r, g, b = (int(c) >> 8 for c in colormap[:, value])
    return f"grey {r}" if r == g == b else f"colour ({r}, {g}, {b})"


def _raw_offset(page: tifffile.TiffPage) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, so that rows can be read by range."""
    if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    if not offsets or len(offsets) != len(counts) or sum(counts) != page.imagelength * page.imagewidth:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _layout(tif: tifffile.TiffFile, where: str) -> _Layout:
    """The layout of a file that holds one grey picture of unsigned 8-bit samples, plain or behind a grey
    palette; any other file raises with what tifffile reads in it."""
    try:
        page = tif.pages[0]
        pages = 2 if tif.pages.is_multipage else 1      # the first two IFDs at most: a long stack is not walked
        if pages == 1 and tif.is_imagej:                # an ImageJ stack may keep its planes behind one IFD
            pages = int((tif.imagej_metadata or {}).get("images", 1))
        height, width, dtype = int(page.imagelength), int(page.imagewidth), page.dtype
        photometric = int(page.photometric)
        colormap = None
        if photometric == PALETTE and page.colormap is not None:
            colormap = np.asarray(page.colormap, np.uint16).reshape(3, -1)
        what = (f"{'several pages' if pages != 1 else '1 page'}, the first {height} x {width} (height x width) of "
                f"{page.samplesperpixel} sample{'s' if page.samplesperpixel != 1 else ''} per pixel, "
                f"{dtype if dtype is not None else str(page.bitspersample) + ' bits'}, photometric "
                f"{getattr(page.photometric, 'name', page.photometric)}"
                + (f" {'with' if colormap is not None else 'without'} a ColorMap" if photometric == PALETTE else "")
                + f", compression {getattr(page.compression, 'name', page.compression)}")
        fits = (pages == 1 and page.samplesperpixel == 1 and dtype == np.uint8 and page.bitspersample == 8
                and int(page.imagedepth) == 1 and height >= 1 and width >= 1
                and (photometric == GREY or colormap is not None))
        offset = _raw_offset(page) if fits else None
    except (tifffile.TiffFileError, ValueError, struct.error, IndexError, KeyError, OverflowError) as e:
        raise ValueError(f"{where}: its TIFF could not be read ({type(e).__name__}: {e})") from e
    if not fits:
        raise ValueError(f"{where} has {what}; {READS}. Narrow params.glob to the files that are such pictures, "
                         "or use a snippet for these")
    if colormap is not None:
        last = colormap.shape[1] - 1
        shows = (f"its colormap of {last + 1} entries shows stored 0 as {_shown(colormap, 0)} and stored {last} "
                 f"as {_shown(colormap, last)}")
        if not bool((colormap[0] == colormap[1]).all() and (colormap[1] == colormap[2]).all()):
            raise ValueError(f"{where} is a palette file whose ColorMap holds colours ({shows}): its stored values "
                             f"are names of colours, not greys; {READS}. Use a snippet that reads palette indices "
                             "as labels, or one that applies the colormap")
        if not bool((np.diff(colormap[0].astype(np.int64)) >= 0).all()):
            raise ValueError(f"{where} is a palette file whose ColorMap is a grey scale that falls as the stored "
                             f"value rises ({shows}), an inverting LUT or one that is not in order, so its stored "
                             f"values are not its greys; {READS}. Use a snippet that applies the colormap")
    return _Layout(height, width, offset)


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page: only the strips or tiles that meet the box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0), np.uint8)
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, 1)
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
    return out


class _Store:
    """The files of the listing as opened TIFFs, each under its datafile id."""

    def __init__(self, io: IO, listing: str, base: str):
        self._io, self.listing, self._base = io, listing, base

    def where(self, f: _File) -> str:
        return f"{f.name} ({self._base}{f.id})"

    def open(self, f: _File, whole: bool) -> tuple[tifffile.TiffFile, BinaryIO, _Layout]:
        """The file opened, its header read and checked. A file of one transport piece (RUN) at most is read
        through first, in one request: header and pixels are then in the job's block cache, for the label of the
        same plane too. A longer file is read through with `whole` only, and else by range: its header here, its
        rows when they are asked for. A host that serves no ranges has the file staged whole."""
        url = f"{self._base}{f.id}"
        try:
            fh = self._io.open(url)
            try:
                size = fh.seek(0, 2)
                fh.seek(0)
                if whole or size <= RUN:
                    while fh.read(RUN):
                        pass
                else:
                    fh.read(8)          # a host that serves no ranges says so at the first read
                fh.seek(0)
            except BaseException:
                fh.close()
                raise
        except NeedsFetch:
            fh = open(self._io.fetch(url), "rb")
        try:
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                fh.seek(0)
                raise ValueError(f"{self.where(f)} is not a TIFF file ({e}; it starts {fh.read(8)!r}); "
                                 "params.glob must match the TIFF pictures only") from None
            try:
                return tif, fh, _layout(tif, self.where(f))
            except BaseException:
                tif.close()
                raise
        except BaseException:
            fh.close()
            raise

    def measure(self, f: _File) -> tuple[int, int]:
        """(height, width) of a file, from its header."""
        tif, fh, layout = self.open(f, False)
        tif.close()
        fh.close()
        return layout.height, layout.width


def _sizes(store: _Store, matched: list[_File]) -> str:
    """What a canvas has to hold, for an error. The listing states each file's length, and an uncompressed TIFF
    is as long as its pixels and a header: one file of each of the largest lengths, and of lengths spaced through
    the rest, is measured here (open otherwise asks for no file)."""
    lengths: dict[int, list[_File]] = {}
    for f in matched:
        lengths.setdefault(-1 if f.size is None else f.size, []).append(f)
    order = sorted(lengths, reverse=True)
    if len(order) > SAMPLE:
        top, rest = order[:SAMPLE // 2], order[SAMPLE // 2:]
        order = top + [rest[k * len(rest) // (SAMPLE - len(top))] for k in range(SAMPLE - len(top))]
    measured = [(store.measure(lengths[n][0]), n) for n in order]
    lines = [f"{h} x {w} ({lengths[n][0].name!r}; {len(lengths[n])} of "
             f"{str(n) + ' bytes' if n >= 0 else 'no stated length'})" for (h, w), n in measured]
    height, width = max(h for (h, _), _ in measured), max(w for (_, w), _ in measured)
    which = ("one file of each was measured" if len(order) == len(lengths) else
             f"one file of each of {len(order)} was measured (the {SAMPLE // 2} longest and "
             f"{len(order) - SAMPLE // 2} spaced through the rest)")
    return (f"The {len(matched)} files that params.glob matches have {len(lengths)} different lengths in the "
            f"listing, and {which}, longest first, as height x width (the file; how many files are that long): "
            f"{'; '.join(lines)}. The largest measured are {height} high and {width} wide, so a canvas of "
            f"[{height}, {width}] holds every file measured. Files of one length need not be of one size (a "
            "500 x 520 and a 520 x 500 picture are as long): a file larger than the canvas raises with its name "
            "and size when its plane is read, and the canvas is then raised to hold it")


def _canvas(store: _Store, matched: list[_File], canvas: object) -> tuple[int, int]:
    """params.canvas as (height, width); the error of a missing or unfit one measures a few of the pictures."""
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"{store.listing}: set params.canvas to the [height, width] of every plane, at least "
                         f"the largest picture's; got {canvas!r}. {_sizes(store, matched)}")
    return canvas[0], canvas[1]


class _Planes:
    """The chosen files as z planes on a canvas, each picture at the top left of its plane and 0 beyond it. With
    `ids`, the label: plane k is ids[k] over the height x width that file k's header states. Without, the
    pictures as stored. A file is opened when a read first asks for its plane; the file opened last stays open."""

    axes = "zyx"                # also for one file
    # one file per z plane: a read costs the plane's file, whatever the box (a file of up to 8 MiB is one request;
    # of a longer one, a box is served from its rows where the pixels are stored raw)
    access = "plane"
    voxel_size_nm = None        # no file is read at open, and the files of one array need not agree on a pixel size

    def __init__(self, store: _Store, files: list[_File], canvas: tuple[int, int], ids: list[int] | None):
        self._store, self._files, self._canvas, self._ids = store, files, canvas, ids
        self.shape = (len(files),) + canvas
        self.dtype = np.dtype(np.uint8)
        self._last: tuple[int, tifffile.TiffFile, BinaryIO, _Layout] | None = None

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        self._close()

    def _close(self) -> None:
        last, self._last = getattr(self, "_last", None), None
        if last is not None:
            last[1].close()
            last[2].close()

    def _file(self, k: int, whole: bool) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the canvas; it stays open until another file is read."""
        if self._last is None or self._last[0] != k:
            self._close()
            tif, fh, layout = self._store.open(self._files[k], whole)
            self._last = (k, tif, fh, layout)
        _, tif, _, layout = self._last
        if layout.height > self._canvas[0] or layout.width > self._canvas[1]:
            raise ValueError(f"{self._store.where(self._files[k])} is {layout.height} x {layout.width} pixels "
                             f"(height x width), larger than params.canvas {list(self._canvas)}: give the raw and "
                             f"its label a canvas of at least [{max(layout.height, self._canvas[0])}, "
                             f"{max(layout.width, self._canvas[1])}]. The sizes are not read at open; leave "
                             "params.canvas out for the sizes of a sample of the files")
        return tif, layout

    def _rows(self, k: int, tif: tifffile.TiffFile, layout: _Layout, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of picture k, as stored."""
        if layout.offset is None:
            try:
                return _box(tif.pages[0], y0, y1, x0, x1)
            except (tifffile.TiffFileError, ValueError, struct.error, IndexError, KeyError, OverflowError) as e:
                raise ValueError(f"{self._store.where(self._files[k])}: its pixels could not be decoded "
                                 f"({type(e).__name__}: {e})") from e
        fh = tif.filehandle
        fh.seek(layout.offset + y0 * layout.width)
        buf = fh.read((y1 - y0) * layout.width)     # whole rows: the transport reads in blocks, columns save nothing
        if len(buf) != (y1 - y0) * layout.width:
            raise ValueError(f"{self._store.where(self._files[k])}: the file ends inside its pixel data")
        return np.frombuffer(buf, np.uint8).reshape(y1 - y0, layout.width)[:, x0:x1]

    def _plane(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane k: the picture (or its class id) where the box meets it, 0 on
        the canvas beyond. The label needs the file's header only."""
        tif, layout = self._file(k, self._ids is None and (y0, y1, x0, x1) == (0, self._canvas[0], 0, self._canvas[1]))
        box = np.zeros((y1 - y0, x1 - x0), self.dtype)
        ya, xa = min(y1, layout.height), min(x1, layout.width)
        if y0 < ya and x0 < xa:
            box[:ya - y0, :xa - x0] = (self._ids[k] if self._ids is not None
                                       else self._rows(k, tif, layout, y0, ya, x0, xa))
        return box

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(zs.tolist()):
                out[i] = self._plane(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) != 1:
        raise ValueError(f"{FORMS}. Got {urls}")
    base, files = _listing(io, urls[0])
    matched = _matching(urls[0], files, src.params.get("glob"), src.params.get("count"))
    classes = src.params.get("classes")
    ids = None if classes is None else _class_ids(urls[0], matched, classes)
    store = _Store(io, urls[0], base)
    return _Planes(store, matched, _canvas(store, matched, src.params.get("canvas")), ids)
