"""A z stack whose planes are the files of a Dataverse dataset: one single-page TIFF per plane, named with the
plane's number, in a deposit that has no zip and no directory index but a JSON file listing.

urls: the dataset's file listing, one url, e.g.
https://dataverse.harvard.edu/api/datasets/:persistentId/?persistentId=doi:10.7910/DVN/MMAGMC
It is fetched whole once (`io.fetch`: the API states no length for it). Each entry gives a file's id, its name
(`label`) and its folder (`directoryLabel`); file <id> is read from <scheme>://<host>/api/access/datafile/<id> of
the listing's host. params.glob chooses the files by `folder/name` (`*` also crosses `/`).

The planes come in the order of the number in their names, not of the names: the matched names must be one
series, alike but for one run of digits (`gel-BSA-FITC_TPFM0000.tif` ... `0499.tif`), and that run is the plane's
number. The numbers must be evenly spaced, so that a missing file is noticed instead of shifting z.
params.planes [first, last] keeps the planes of those numbers only: a raw stack is bound that way to a label
stack that covers a part of it.

What a page holds decides the array:

- a colour page (photometric RGB, or several samples per pixel): zcyx, every stored sample a channel, or, with
  params.sample, that one sample as zyx;
- a grey page (MINISBLACK, one sample): zyx, the stored values;
- a palette page (PALETTE): zyx, the stored indices. The colormap is never applied: the indices are the label.

`open_array` reads the listing and the header of the first plane's file. `read` takes the file of each plane it
is asked for and checks it against the first.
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

GREY, RGB, PALETTE, YCBCR = 1, 2, 3, 6      # the photometric interpretations read (YCBCR: a JPEG page, as RGB)
JPEG = (6, 7, 33003, 33004, 33005, 33007, 34712, 34892, 34933, 34934, 50001, 50002, 52546)   # decoded as a page
SHOWN = 30                      # series or numbers listed in an error
NAMED = 5                       # file names quoted in an error
# A file of up to this length is taken whole (`io.fetch`): the transport gets it in one request, and it then lies
# in the dataset cache, where the next job finds it. A longer file is read by range. Every request for a file
# goes through the Dataverse gateway, which redirects it to storage and refuses a client that sends too many.
RUN = 8 << 20
NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "mm": 1e6, "cm": 1e7,
      "m": 1e9}                 # the ImageJ units of length that are read, in nanometres
FORMS = ("urls is one url, the JSON file listing of a Dataverse dataset: "
         "https://<host>/api/datasets/:persistentId/?persistentId=<doi> (the latest version), "
         "https://<host>/api/datasets/:persistentId/versions/<n.m>?persistentId=<doi> (one version) or "
         "https://<host>/api/datasets/:persistentId/versions/<n.m>/files?persistentId=<doi> (its files). The files "
         "are chosen by params.glob and read from https://<host>/api/access/datafile/<id>")
READS = ("this snippet reads one plane per file: a TIFF of a single page whose samples are whole bytes, that is "
         "colour (photometric RGB, MINISBLACK with several samples per pixel, or the YCBCR of a JPEG page, which "
         "is decoded to RGB; presented as zcyx), grey "
         "(MINISBLACK with one sample; zyx) or palette (PALETTE; zyx, the stored indices, no colormap applied)")
ERRORS = (tifffile.TiffFileError, ValueError, struct.error, IndexError, KeyError, OverflowError, TypeError)


class _File(NamedTuple):
    """One entry of the listing."""
    name: str               # `directoryLabel/label`, or `label` for a file in no folder
    id: int                 # the datafile id its bytes are served under
    size: int | None        # its length in bytes, where the listing states it
    restricted: bool        # a file the host serves to its owner only


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    kind: str                           # "colour", "grey" or "palette"
    height: int
    width: int
    samples: int                        # stored samples per pixel
    dtype: np.dtype                     # of a sample, in the native byte order
    colormap: bytes | None              # a palette page's ColorMap, as bytes: compared between files
    voxel: tuple[float, ...] | None     # nm per pixel along y and x, and the plane spacing where ImageJ states it

    def says(self) -> str:
        return (f"{self.kind}, {self.height} x {self.width} (height x width), {self.samples} "
                f"sample{'s' if self.samples != 1 else ''} per pixel, {self.dtype}")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _quoted(names: list[str]) -> str:
    return ", ".join(map(repr, names[:NAMED])) + (", ..." if len(names) > NAMED else "")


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
        if not _whole(ident) or not isinstance(label, str) or not label:
            raise ValueError(f"{url}: entry {n} of the listing's files has no dataFile.id and label "
                             f"({str(entry)[:200]!r}); not a Dataverse file listing as this snippet reads it")
        folder = entry.get("directoryLabel") or held.get("directoryLabel")
        folder = folder.strip("/") if isinstance(folder, str) else ""
        size = held.get("filesize")
        files.append(_File(f"{folder}/{label}" if folder else label, ident, size if _whole(size) else None,
                           entry.get("restricted") is True))
    return f"{host[0]}api/access/datafile/", files


def _series(files: list[_File]) -> dict[tuple[str, ...], list[tuple[_File, list[str]]]]:
    """The files by the text of their names around the runs of digits: the files of one series lie under one
    key, each with its runs of digits."""
    groups: dict[tuple[str, ...], list[tuple[_File, list[str]]]] = {}
    for f in files:
        parts = re.split(r"(\d+)", f.name)
        groups.setdefault(tuple(parts[::2]), []).append((f, parts[1::2]))
    return groups


def _differing(members: list[tuple[_File, list[str]]]) -> list[int]:
    """Which runs of digits differ between the names of one series."""
    return [j for j in range(len(members[0][1])) if len({runs[j] for _, runs in members}) > 1]


def _pattern(key: tuple[str, ...], runs: list[str], differ: list[int], mark: str) -> str:
    """A name of a series with `mark` in place of the runs of digits that differ between its files."""
    return "".join(text + (mark if j in differ else runs[j]) if j < len(runs) else text
                   for j, text in enumerate(key))


def _offer(files: list[_File]) -> str:
    """What the listing names, for an error: its series as ready globs, with their file counts and numbers."""
    if not files:
        return "the listing names no files"
    lines = []
    groups = sorted(_series(files).items(), key=lambda kv: (-len(kv[1]), kv[0]))
    for key, members in groups[:SHOWN]:
        differ = _differing(members)
        line = f"{_pattern(key, members[0][1], differ, '*')!r} ({len(members)} file{'s' if len(members) > 1 else ''}"
        if len(differ) == 1:
            numbers = sorted(int(runs[differ[0]]) for _, runs in members)
            line += f", numbered {numbers[0]} to {numbers[-1]}"
        elif len(differ) > 1:
            line += f", which differ in {len(differ)} numbers"
        lines.append(line + ")")
    more = f" and {len(groups) - SHOWN} more" if len(groups) > SHOWN else ""
    return (f"the listing names {len(files)} files in {len(groups)} series (names alike but for their numbers), "
            f"as globs: {', '.join(lines)}{more}")


def _numbered(url: str, files: list[_File], glob: object, count: object) -> list[tuple[int, _File]]:
    """The files that params.glob names (a glob over `folder/name` whose `*` also crosses `/`, or one full name)
    as (plane number, file), in the order of the numbers. The matches must be one series: names alike but for one
    run of digits, which is the plane's number. params.count, when given, is how many files there must be."""
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"{url}: set params.glob to a glob over the files' names as folder/name (fnmatch syntax, "
                         "case-sensitive, * also crosses /) that matches the files of one stack, such as "
                         f"'gel-BSA-FITC_TPFM*.tif'; got {glob!r}. {_offer(files)}")
    if count is not None and (not _whole(count) or count < 1):
        raise ValueError(f"{url}: params.count is the number of files params.glob must match, a whole number "
                         f"from 1; got {count!r}")
    found = [f for f in files if f.name == glob or fnmatchcase(f.name, glob)]
    if not found:
        raise ValueError(f"{url}: no file matches params.glob {glob!r}; {_offer(files)}")
    if count is not None and count != len(found):
        raise ValueError(f"{url}: params.glob {glob!r} matches {len(found)} files and params.count says {count}: "
                         "the listing changed, or the binding is wrong (count is the number of files the glob "
                         f"matches, before params.planes chooses among them). Of the matches, {_offer(found)}")
    locked = [f.name for f in found if f.restricted]
    if locked:
        raise ValueError(f"{url}: {len(locked)} of the {len(found)} files that params.glob {glob!r} matches are "
                         f"restricted ({_quoted(locked)}): the host serves them to their owner only. Narrow "
                         "params.glob to the files that are open")
    groups = _series(found)
    if len(groups) > 1:
        raise ValueError(f"{url}: params.glob {glob!r} matches {len(found)} files of {len(groups)} series, and one "
                         "array is one series, files named alike but for the plane's number. Narrow params.glob "
                         f"to one of them: {_offer(found)}")
    (key, members), = groups.items()
    if not members[0][1]:
        raise ValueError(f"{url}: params.glob {glob!r} matches {_quoted([f.name for f in found])}, a name without "
                         "a number: this snippet orders the planes by the number in their names. "
                         f"{_offer(files)}")
    differ = _differing(members)
    if len(differ) > 1:
        took = "; ".join(f"number {j + 1} takes {len({runs[j] for _, runs in members})} values "
                         f"({min(int(runs[j]) for _, runs in members)} to {max(int(runs[j]) for _, runs in members)})"
                         for j in differ)
        raise ValueError(f"{url}: the {len(found)} files that params.glob {glob!r} matches are named "
                         f"{_pattern(key, members[0][1], differ, '<n>')!r} and differ in {len(differ)} numbers "
                         f"({took}). A plane is told by one number: narrow params.glob so that the others are "
                         f"fixed. The first names: {_quoted(sorted(f.name for f in found))}")
    at = differ[0] if differ else len(members[0][1]) - 1    # one file: the last number of its name
    numbered = sorted(((int(runs[at]), f) for f, runs in members), key=lambda nf: (nf[0], nf[1].name))
    for (a, fa), (b, fb) in zip(numbered, numbered[1:]):
        if a == b:
            raise ValueError(f"{url}: params.glob {glob!r} matches two files of plane number {a}: {fa.name!r} "
                             f"(file id {fa.id}) and {fb.name!r} (file id {fb.id}); a plane is one file")
    return numbered


def _runs(numbers: list[int], step: int) -> str:
    """Numbers as the runs they form at `step`, for an error: '0 to 127, 130 to 286'."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + step:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    text = [str(a) if a == b else f"{a} to {b}" for a, b in runs]
    return ", ".join(text[:SHOWN]) + (f" and {len(text) - SHOWN} more runs" if len(text) > SHOWN else "")


def _chosen(url: str, numbered: list[tuple[int, _File]], planes: object) -> list[tuple[int, _File]]:
    """The planes the array holds: those numbered params.planes [first, last], or all. Their numbers must be
    evenly spaced: a file that is missing would otherwise move every plane after it."""
    numbers = [n for n, _ in numbered]
    step = min((b - a for a, b in zip(numbers, numbers[1:])), default=1)
    have = (f"the {len(numbers)} files that params.glob matches are numbered {_runs(numbers, step)}"
            + (f" in steps of {step}" if step != 1 else ""))
    if planes is not None:
        if not (isinstance(planes, list) and len(planes) == 2 and all(_whole(v) for v in planes)
                and planes[0] <= planes[1]):
            raise ValueError(f"{url}: params.planes is [first, last], the numbers (as in the file names) of the "
                             f"first and the last plane to present, both included; got {planes!r}. {have}")
        first, last = planes
        if first not in numbers or last not in numbers:
            raise ValueError(f"{url}: params.planes {planes!r} names plane numbers that no file has: both ends "
                             f"must be numbers of files. {have}")
        numbered = [(n, f) for n, f in numbered if first <= n <= last]
        numbers = [n for n, _ in numbered]
    step = min((b - a for a, b in zip(numbers, numbers[1:])), default=1)
    if any(b - a != step for a, b in zip(numbers, numbers[1:])):
        raise ValueError(f"{url}: the plane numbers are not evenly spaced, so files are missing or the matches "
                         f"are not one stack: {have}. An array holds a run of planes without a gap: narrow "
                         "params.planes [first, last] to one run (and bind another array for the next)")
    return numbered


def _voxel(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> tuple[float, ...] | None:
    """nm per pixel along y and x, and the spacing of the planes where it is stated, from an ImageJ calibration
    (a unit of length and pixels per unit); None for a file that states none."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    scale = NM.get(str((meta or {}).get("unit", "")).strip().lower())
    if scale is None:
        return None
    sizes = []
    for tag in ("YResolution", "XResolution"):
        value = page.tags.get(tag)
        value = value.value if value is not None else None
        if not (isinstance(value, tuple) and len(value) == 2 and value[0] > 0 and value[1] > 0):
            return None
        sizes.append(scale * value[1] / value[0])
    spacing = meta.get("spacing")
    if isinstance(spacing, (int, float)) and not isinstance(spacing, bool) and spacing > 0:
        sizes.append(scale * float(spacing))
    return tuple(sizes)


def _layout(tif: tifffile.TiffFile, where: str) -> _Layout:
    """The layout of a file that holds one plane; any other file raises with what tifffile reads in it."""
    try:
        page = tif.pages[0]
        pages = 2 if tif.pages.is_multipage else 1      # the first two IFDs at most: a long stack is not walked
        if pages == 1 and tif.is_imagej:                # an ImageJ stack may keep its planes behind one IFD
            pages = int((tif.imagej_metadata or {}).get("images", 1))
        height, width, samples = int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel)
        dtype, photometric = page.dtype, int(page.photometric)
        colormap = None
        if photometric == PALETTE and page.colormap is not None:
            colormap = np.ascontiguousarray(page.colormap, np.uint16).tobytes()
        what = (f"{'several pages' if pages != 1 else '1 page'}, the first {height} x {width} (height x width) of "
                f"{samples} sample{'s' if samples != 1 else ''} per pixel, "
                f"{dtype if dtype is not None else 'no dtype'} in {page.bitspersample} bits, photometric "
                f"{getattr(page.photometric, 'name', page.photometric)}"
                + (f" {'with' if colormap is not None else 'without'} a ColorMap" if photometric == PALETTE else "")
                + f", compression {getattr(page.compression, 'name', page.compression)}")
        kind = ("palette" if photometric == PALETTE and samples == 1 and colormap is not None else
                "grey" if photometric == GREY and samples == 1 else
                "colour" if samples > 1 and photometric in (GREY, RGB) else
                "colour" if samples == 3 and photometric == YCBCR and page.compression in JPEG else None)
        fits = (kind is not None and pages == 1 and int(page.imagedepth) == 1 and height >= 1 and width >= 1
                and dtype is not None and np.dtype(dtype).kind in "uif"
                and int(page.bitspersample) == np.dtype(dtype).itemsize * 8)
        if kind == "palette" and fits:
            fits = np.dtype(dtype).kind == "u"
        voxel = _voxel(tif, page) if fits else None
    except ERRORS as e:
        raise ValueError(f"{where}: its TIFF could not be read ({type(e).__name__}: {e})") from e
    if not fits:
        raise ValueError(f"{where} has {what}; {READS}. Narrow params.glob to the files that are such planes, or "
                         "use a snippet for these")
    return _Layout(kind, height, width, samples, np.dtype(dtype).newbyteorder("="), colormap, voxel)


def _raw_offset(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, rows in order and the samples of a pixel
    together, so that rows can be read from it directly."""
    if (page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled
            or (page.samplesperpixel > 1 and page.planarconfig != 1)):
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    row = page.imagewidth * page.samplesperpixel * np.dtype(page.dtype).itemsize
    if not offsets or len(offsets) != len(counts) or sum(counts) != page.imagelength * row:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _decoded(page: tifffile.TiffPage, lay: _Layout, y0: int, y1: int) -> np.ndarray:
    """Rows y0:y1 of a page that is not stored raw, as (samples, rows, width): the strips or tiles that hold the
    rows are read and decoded, the whole page where it is JPEG."""
    if page.compression in JPEG:
        planar = page.samplesperpixel > 1 and page.planarconfig != 1        # samples stored as planes
        whole = np.asarray(page.asarray()).reshape(
            (lay.samples, lay.height, lay.width) if planar else (lay.height, lay.width, lay.samples))
        return (whole if planar else np.moveaxis(whole, 2, 0))[:, y0:y1]
    out = np.zeros((lay.samples, y1 - y0, lay.width), lay.dtype)
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (s, _, y, x, _), (_, h, w, n) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xb = max(y, y0), min(y + h, y1), min(x + w, lay.width)
        if ya >= yb or x >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, samples)
        if seg is None:
            raise ValueError(f"segment {i} of the page does not decode")
        out[s:s + n, ya - y0:yb - y0, x:xb] = np.moveaxis(seg[0, ya - y:yb - y, :xb - x], -1, 0)
    return out


class _Store:
    """The files of the listing as opened TIFFs, each under its datafile id."""

    def __init__(self, io: IO, listing: str, base: str):
        self._io, self.listing, self._base = io, listing, base

    def where(self, f: _File) -> str:
        return f"{f.name} ({self._base}{f.id})"

    def open(self, f: _File) -> tuple[tifffile.TiffFile, BinaryIO, _Layout]:
        """The file opened, its header read and checked. A file that the listing says is one transport piece
        (RUN) at most is taken whole; a longer one, or one of no stated length, is read by range, and staged
        whole where its host serves no ranges."""
        url = f"{self._base}{f.id}"
        if f.size is not None and f.size <= RUN:
            fh = open(self._io.fetch(url), "rb")
        else:
            try:
                fh = self._io.open(url)
                try:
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
                                 "params.glob must match the TIFF planes only") from None
            try:
                return tif, fh, _layout(tif, self.where(f))
            except BaseException:
                tif.close()
                raise
        except BaseException:
            fh.close()
            raise


class _Planes:
    """The chosen files as the z planes of one stack, in the order of their numbers. The file read last stays
    open, and the rows last taken from it are kept: the channels of a plane are asked for one by one."""

    # one file per z plane: a read costs the plane's file, whatever the box (a file of up to 8 MiB is taken whole;
    # of a longer one, a box is served from its rows where the pixels are stored raw)
    access = "plane"

    def __init__(self, store: _Store, files: list[_File], numbers: list[int], sample: object):
        self._store, self._files, self._numbers = store, files, numbers
        self._last: tuple[int, tifffile.TiffFile, BinaryIO, _Layout] | None = None
        self._rows: tuple[int, int, int, np.ndarray] | None = None      # (plane, first row, end row, the rows)
        self._first = lay = self._file(0)[1]
        if sample is not None:
            offers = (f"{store.where(files[0])} is {lay.says()}: its samples are numbered 0 to {lay.samples - 1} "
                      "in file order (of an RGB page 0 red, 1 green, 2 blue)")
            if lay.kind != "colour":
                raise ValueError(f"{store.listing}: params.sample {sample!r} chooses one sample of a colour page, "
                                 f"and {store.where(files[0])} is {lay.says()}: leave params.sample out")
            if not _whole(sample) or not 0 <= sample < lay.samples:
                raise ValueError(f"{store.listing}: params.sample is the number of the one sample to present as "
                                 f"zyx; got {sample!r}. {offers}. Leave it out for every sample as a c axis")
        self._sample: int | None = sample if sample is None else int(sample)
        channels = lay.kind == "colour" and sample is None
        self.axes = "zcyx" if channels else "zyx"       # also for one file
        self.shape: tuple[int, ...] = (len(files),) + ((lay.samples,) if channels else ()) + (lay.height, lay.width)
        self.dtype = lay.dtype
        self.voxel_size_nm: dict[str, float] | None = None
        if lay.voxel is not None:       # the first file's calibration; the plane spacing only where it is stated
            self.voxel_size_nm = dict(zip(("y", "x", "z"), lay.voxel))

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        self._close()

    def _close(self) -> None:
        last, self._last = getattr(self, "_last", None), None
        if last is not None:
            last[1].close()
            last[2].close()

    def _file(self, k: int) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the first; it stays open until another file is read."""
        if self._last is None or self._last[0] != k:
            self._close()
            self._last = (k, *self._store.open(self._files[k]))
            first = getattr(self, "_first", None)
            lay = self._last[3]
            if first is not None and lay[:6] != first[:6]:
                same = lay[:5] == first[:5]
                self._close()
                raise ValueError(f"{self._store.where(self._files[k])} (plane number {self._numbers[k]}) "
                                 + ("is a palette file with another ColorMap than" if same else
                                    f"is {lay.says()}, which differs from")
                                 + f" the first plane's file, {self._store.where(self._files[0])}"
                                 + ("" if same else f", {first.says()}")
                                 + ": the files of one array must agree. Narrow params.glob or params.planes to "
                                 "the files of one kind")
        return self._last[1], self._last[3]

    def _take(self, k: int, y0: int, y1: int) -> np.ndarray:
        """Rows y0:y1 of plane k as (samples, rows, width), as stored."""
        kept = self._rows
        if kept is not None and kept[0] == k and kept[1] <= y0 and y1 <= kept[2]:
            return kept[3][:, y0 - kept[1]:y1 - kept[1]]
        tif, lay = self._file(k)
        where = self._store.where(self._files[k])
        try:
            page = tif.pages[0]
            offset = _raw_offset(tif, page)
            if offset is None:
                rows = np.ascontiguousarray(_decoded(page, lay, y0, y1), lay.dtype)
            else:
                stored = lay.dtype.newbyteorder(tif.byteorder)
                row = lay.width * lay.samples * stored.itemsize
                fh = tif.filehandle
                fh.seek(offset + y0 * row)
                buf = fh.read((y1 - y0) * row)      # whole rows: the transport reads in blocks, columns save nothing
                if len(buf) != (y1 - y0) * row:
                    raise ValueError("the file ends inside its pixel data")
                rows = np.frombuffer(buf, stored).reshape(y1 - y0, lay.width, lay.samples)
                rows = np.ascontiguousarray(np.moveaxis(rows, 2, 0), lay.dtype)
        except ERRORS as e:
            raise ValueError(f"{where}: its pixels could not be read ({type(e).__name__}: {e})") from e
        self._rows = (k, y0, y1, rows)
        return rows

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        zs, rows, cols = (np.atleast_1d(asked[a]) for a in "zyx")
        if "c" in asked:
            samples = np.atleast_1d(asked["c"])
        else:
            samples = np.array([self._sample or 0])
        out = np.zeros((len(zs), len(samples), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1 = int(rows.min()), int(rows.max()) + 1
            for i, k in enumerate(zs.tolist()):
                out[i] = self._take(k, y0, y1)[np.ix_(samples, rows - y0, cols)]
        if "c" not in asked:
            out = out[:, 0]
        return out[tuple(0 if asked[a].ndim == 0 else slice(None) for a in self.axes)]


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) != 1:
        raise ValueError(f"{FORMS}. Got {urls}")
    base, files = _listing(io, urls[0])
    numbered = _numbered(urls[0], files, src.params.get("glob"), src.params.get("count"))
    numbered = _chosen(urls[0], numbered, src.params.get("planes"))
    return _Planes(_Store(io, urls[0], base), [f for _, f in numbered], [n for n, _ in numbered],
                   src.params.get("sample"))
