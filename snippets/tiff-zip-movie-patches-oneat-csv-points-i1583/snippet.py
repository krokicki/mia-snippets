"""Small multi-page TIFFs that are members of one zip, each a short movie of its own (an event patch: a few frames
around one event, cut out of a time-lapse), presented together as `tzyx`: t the pages of a file, in file order, and
z the files, one patch per z plane in the order of their member names. Or, where the urls also name the `.csv` that
lies beside each TIFF, the event of each patch as a point on that grid (`tzyx` uint8).

The table is what oneat's training patches carry: one headerless row of numbers per patch, a one-hot class followed
by `x, y, t, h, w, c`, the position normalised to the patch. The label is 0 with the row's class id (the place of
the 1 in the one-hot part) at the event's voxel: frame `t * (frames - 1)`, row `y * height`, column `x * width`.
Class id 0 is the label's 0, so a patch of the first class holds no mark.

`open_array` reads the zip's directory and the first TIFF (and, for a label, the first table). `read` takes the
files of the z planes it is asked for, whole: they are small (83 kB here) and deflated, so a file is one request.

A table is not asked for twice, and neither are two tables that the zip's directory gives one size and one CRC-32:
they hold the same bytes, so the row of one is the row of the other. Here the 5208 tables are two rows, and a host
that counts requests (Zenodo answers 429 past its limit) is asked for two tables, not for one per patch.
"""
import json
import math
from collections import Counter
from fnmatch import fnmatchcase
from operator import index as whole
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-movie-patches-oneat-csv-points-i1583"
TIFF = (".tif", ".tiff")
TABLE = ".csv"
COLUMNS = ("x", "y", "t", "h", "w", "c")    # what follows the one-hot class in a row, in this order
SHOWN = 40                  # folders listed in an error before it is cut
NAMED = 6                   # file names listed in an error before it is cut
MAPS = 12                   # .json members read for the error that offers class names
WHOLE = 1e-6                # how far a one-hot value may be from 0 or 1

Layout = tuple[int, int, int, np.dtype]     # (pages, height, width, dtype) of a patch file
Event = tuple[int, int, int, int]           # (frame, row, column, class id) of a patch's row


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member name or pattern); the "::" is looked for in the path, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _cut(items: list[str], shown: int = NAMED) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders, with the number of files of each extension directly in each."""
    count: dict[str, Counter] = {}
    for n in names:
        folder, _, leaf = n.rpartition("/")
        ext = "." + leaf.rpartition(".")[2] if "." in leaf else "no extension"
        count.setdefault(folder + "/" if folder else "(top level)", Counter())[ext] += 1
    shown = [f"{folder} ({', '.join(f'{k} {ext}' for ext, k in sorted(exts.items()))})"
             for folder, exts in sorted(count.items())]
    return "; ".join(shown[:SHOWN]) + (f"; ... ({len(shown)} folders)" if len(shown) > SHOWN else "")


def _base(member: str) -> str:
    """A member's name without its extension, folders kept: what joins a table to its TIFF."""
    return member[:member.rindex(".")]


def _files(urls: list[str], io: IO) -> tuple[str, list[str], list[str], list[str]]:
    """(zip url, the TIFFs, the tables, every file of the zip): what the urls name, each sorted by member name.

    A url is `<zip url>::<member>` or `<zip url>::<pattern>`. A member that the zip holds under exactly that name
    is that file, whatever characters the name has ('[0, 0]' in a name is not a set of characters then); any
    other is an fnmatch pattern over the member names."""
    if not urls:
        raise ValueError(f"{NAME} needs urls: <zip url>::<pattern of the patch TIFFs>, e.g. '<zip url>::Patches/*.tif'")
    wanted: list[str] = []
    zips: list[str] = []
    for url in urls:
        container, member = _split(url)
        if not member or "::" in member:
            raise ValueError(f"{url}: {NAME} reads members of one zip, named <zip url>::<member> or <zip url>::<pattern> "
                             "(fnmatch, `*` also crosses `/`), e.g. '<zip url>::Patches/*.tif'; a zip inside a zip is "
                             "not read")
        zips.append(container)
        wanted.append(member)
    if len(set(zips)) != 1:
        raise ValueError(f"{NAME} reads the members of one zip per array, got {len(set(zips))}: {_cut(sorted(set(zips)))}")
    names = sorted(n for n in io.list(zips[0]) if not n.endswith("/"))
    have = set(names)
    chosen: dict[str, None] = {}
    for member in wanted:
        found = [member] if member in have else [n for n in names if fnmatchcase(n, member)]
        if not found:
            raise ValueError(f"no member of {zips[0]} is named {member!r} or matches it as a pattern. The zip has "
                             f"{_folders(names)}. In a pattern '[' opens a set of characters ('[0, 0]' stands for "
                             "one character), so name such a file in full or write '[[]' for a '['")
        chosen.update(dict.fromkeys(found))
    tiffs = sorted(n for n in chosen if n.lower().endswith(TIFF))
    tables = sorted(n for n in chosen if n.lower().endswith(TABLE))
    if other := sorted(set(chosen) - set(tiffs) - set(tables)):
        raise ValueError(f"the urls name {len(other)} files that are neither TIFFs (.tif, .tiff) nor tables (.csv): "
                         f"{_cut(other)}; narrow the pattern to the patches, e.g. '*.tif'")
    if not tiffs:
        raise ValueError(f"the urls name {len(tables)} tables (.csv) and no TIFF. A label is on the grid of its "
                         "patches: give it its raw's urls and the pattern of the tables beside them, e.g. "
                         "['<zip url>::Patches/*.tif', '<zip url>::Patches/*.csv']")
    return zips[0], tiffs, tables, names


def _layout(tf: tifffile.TiffFile, name: str) -> Layout:
    """(pages, height, width, dtype) of a TIFF whose pages are single-sample images of one size and type."""
    tf.pages.useframes = False      # every page with its own tags: the files are small
    pages = list(tf.pages)
    first = pages[0]
    said = f"{name}: {len(pages)} pages, the first {list(first.shape)} {first.dtype}"
    if first.samplesperpixel != 1 or len(first.shape) != 2:
        raise ValueError(f"{said} with {first.samplesperpixel} samples a pixel; {NAME} reads pages that are "
                         "single-channel images (height, width)")
    dtype = np.dtype(first.dtype)
    if dtype.kind not in "uif":
        raise ValueError(f"{said}; {NAME} reads whole-number and float pixels")
    if odd := [k for k, p in enumerate(pages) if tuple(p.shape) != tuple(first.shape) or np.dtype(p.dtype) != dtype]:
        raise ValueError(f"{said}, but page {odd[0]} is {list(pages[odd[0]].shape)} {pages[odd[0]].dtype}; the "
                         "pages of a movie are of one size and type")
    series = tf.series
    extra = [n for n in series[0].shape[:-2] if n != 1] if len(series) == 1 else None
    if extra is None or len(extra) > 1 or math.prod(series[0].shape) != len(pages) * math.prod(first.shape):
        shapes = "; ".join(f"{s.axes} {list(s.shape)}" for s in series[:4])
        raise ValueError(f"{said}, which the file's own description lays out as {shapes}: more than pages of one "
                         f"image size. {NAME} reads a file whose pages are the frames of one movie and nothing else "
                         "(no channels, no planes)")
    return len(pages), int(first.shape[0]), int(first.shape[1]), dtype.newbyteorder("=")


def _tiff(path: Path, name: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(path)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name} is not a TIFF ({e})") from None


def _row(data: bytes, name: str) -> list[float]:
    """The numbers of a table's one row. Blank lines are passed over (these files end in '\\r\\r\\n')."""
    lines = [line.strip() for line in data.decode("utf-8-sig", "replace").splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError(f"{name} has {len(lines)} rows; a patch's table is one headerless row, its class as a "
                         f"one-hot followed by {', '.join(COLUMNS)}" + (f". It starts {lines[0][:80]!r}" if lines else ""))
    try:
        values = [float(v) for v in lines[0].split(",")]
    except ValueError:
        values = [math.nan]
    if not all(math.isfinite(v) for v in values):
        raise ValueError(f"{name}: its row {lines[0][:120]!r} is not numbers separated by commas")
    return values


def _nearest(v: float) -> int:
    return math.floor(v + 0.5)


def _event(row: list[float], classes: list[str], layout: Layout, name: str) -> Event:
    """(frame, row, column, class id) of a patch's row, on a patch of `layout`."""
    k = len(classes)
    pages, height, width, _ = layout
    said = f"{name}: its row is {', '.join(f'{v:g}' for v in row)}"
    if len(row) != k + len(COLUMNS):
        raise ValueError(f"{said}, {len(row)} numbers, but params.classes names {k} classes ({', '.join(classes)}), "
                         f"which makes a row {k} one-hot numbers followed by {', '.join(COLUMNS)}: "
                         f"{k + len(COLUMNS)} numbers. Name every class of the one-hot part, in its order")
    hot = [i for i, v in enumerate(row[:k]) if abs(v - 1) <= WHOLE]
    if len(hot) != 1 or any(abs(v) > WHOLE for i, v in enumerate(row[:k]) if i != hot[0]):
        raise ValueError(f"{said}, and its first {k} numbers are not a one-hot class (a single 1 among zeros) over "
                         f"params.classes ({', '.join(classes)})")
    x, y, t = row[k:k + 3]
    frame, line, column = _nearest(t * (pages - 1)), _nearest(y * height), _nearest(x * width)
    if not (0 <= frame < pages and 0 <= line < height and 0 <= column < width):
        raise ValueError(f"{said}: x={x:g}, y={y:g}, t={t:g} put its event at frame {frame}, row {line}, column "
                         f"{column}, outside a patch of {pages} frames of {height} x {width} (frame t * (frames - 1), "
                         "row y * height, column x * width). Nothing is clipped")
    return frame, line, column, hot[0]


def _alike(io: IO, zip_url: str, tables: list[str]) -> dict[str, str]:
    """For each table, the member to read in its place: the first member of the zip, by name, that the zip's
    directory gives the table's size and CRC-32. Those are the table's bytes (two rows that differ and agree in
    both: one chance in 2**32), and `io.fetch` checks what it hands over against the same two numbers. So tables
    that are alike cost one request between them, in every array of the zip.

    {} where the directory cannot be read by range (a job reading from its cache alone, a zip without a length):
    each table is then read as itself. Only a saving is lost."""
    try:
        with io.open(zip_url) as fh, ZipFile(fh) as zf:
            held = {i.filename: (i.file_size, i.CRC) for i in zf.infolist() if not i.is_dir()}
    except (NeedsFetch, HostNotAllowed):
        return {}
    first: dict[tuple[int, int], str] = {}
    for name in sorted(held):
        first.setdefault(held[name], name)
    return {t: first[held[t]] for t in tables if t in held}


def _maps(io: IO, zip_url: str, names: list[str]) -> str:
    """What the zip's small .json files say, for the error that asks for class names: each flat name -> number
    mapping, with the files that hold it."""
    held: dict[str, list[str]] = {}
    listed = [n for n in names if n.lower().endswith(".json")]
    for n in listed[:MAPS]:
        try:
            doc = json.loads(io.fetch(f"{zip_url}::{n}").read_text("utf-8-sig"))
        except ValueError:          # not JSON, or not text
            continue
        if isinstance(doc, dict) and doc and len(doc) <= 64 and all(
                isinstance(v, int) and not isinstance(v, bool) for v in doc.values()):
            held.setdefault(json.dumps(doc)[:300], []).append(n)
    if not held:
        return (f"The zip's .json files are {_cut(listed)}" if listed else "The zip has no .json file") + \
            "; the class names come from the dataset's description"
    return "The zip's .json files hold these name -> number mappings: " + "; ".join(
        f"{doc} ({_cut(files, 3)})" for doc, files in held.items()) + (
        f" (the first {MAPS} of {len(listed)} .json files were read)" if len(listed) > MAPS else "")


def _take(key: int | slice, n: int) -> list[int]:
    """The indices along an axis of length n that a region's entry names, as numpy would."""
    return list(range(n)[key]) if isinstance(key, slice) else [range(n)[whole(key)]]


class _Patches:
    """`tzyx`: frame t of the patch at z. A raw holds the pages; a label the patch's event as one voxel."""
    axes = "tzyx"
    access = "plane"            # a read costs the file of each z plane it touches, which holds that plane's frames
    voxel_size_nm = None        # the files state no pixel size (README: Limits)

    def __init__(self, io: IO, zip_url: str, tiffs: list[str], layout: Layout, classes: list[str] | None,
                 alike: dict[str, str] | None = None):
        self._io, self._zip, self._tiffs, self._layout, self._classes = io, zip_url, tiffs, layout, classes
        self._alike = alike or {}       # a label's tables: the member that holds the bytes of each (`_alike`)
        pages, height, width, dtype = layout
        self.shape = (pages, len(tiffs), height, width)
        self.dtype = np.dtype("uint8") if classes is not None else dtype
        self._file: tuple[int, tifffile.TiffFile, dict[int, np.ndarray]] | None = None    # the last patch read
        self._events: dict[str, Event] = {}     # by the member read

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        keys = {a: region.get(a, slice(None)) for a in self.axes}
        frames, planes = _take(keys["t"], self.shape[0]), _take(keys["z"], self.shape[1])
        yx = (keys["y"], keys["x"])
        out = np.zeros((len(frames), len(planes), *np.empty(self.shape[2:], bool)[yx].shape), self.dtype)
        for j, z in enumerate(planes):
            for i, t in enumerate(frames):
                if self._classes is None:
                    out[i, j] = self._page(z, t)[yx]
                else:
                    frame, line, column, value = self.event(z)
                    if frame == t and value:
                        plane = np.zeros(self.shape[2:], self.dtype)
                        plane[line, column] = value
                        out[i, j] = plane[yx]
        return out[tuple(slice(None) if isinstance(keys[a], slice) else 0 for a in "tz")]

    def event(self, z: int) -> Event:
        """The event of patch z, from the table of its name, or from the member that holds the same bytes."""
        table = _base(self._tiffs[z]) + TABLE
        held = self._alike.get(table, table)
        if held not in self._events:
            name = f"{self._zip}::{table}"
            if held != table:
                name += f" (read as {held}, the first member of the zip with its size and CRC-32)"
            row = _row(self._io.fetch(f"{self._zip}::{held}").read_bytes(), name)
            self._events[held] = _event(row, self._classes or [], self._layout, name)
        return self._events[held]

    def _page(self, z: int, t: int) -> np.ndarray:
        """Page t of patch z. The file of the last patch read stays open, with the pages decoded from it."""
        if self._file is None or self._file[0] != z:
            if self._file is not None:
                self._file[1].close()
                self._file = None
            name = f"{self._zip}::{self._tiffs[z]}"
            tf = _tiff(self._io.fetch(name), name)
            try:
                layout = _layout(tf, name)
                if layout != self._layout:
                    first = f"{self._zip}::{self._tiffs[0]}"
                    raise ValueError(f"{name} has {layout[0]} pages of {layout[1]} x {layout[2]} {layout[3]}, but "
                                     f"the first patch {first} has {self._layout[0]} pages of {self._layout[1]} x "
                                     f"{self._layout[2]} {self._layout[3]}, and an array has one shape and type. "
                                     "Bind the patches of each size as an array of their own; nothing is padded or "
                                     "cut")
            except BaseException:
                tf.close()
                raise
            self._file = (z, tf, {})
        _, tf, pages = self._file
        if t not in pages:
            pages[t] = np.asarray(tf.pages[t].asarray()).astype(self.dtype, copy=False)
        return pages[t]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    zip_url, tiffs, tables, names = _files(list(src.urls), io)
    first = f"{zip_url}::{tiffs[0]}"
    with _tiff(io.fetch(first), first) as tf:
        layout = _layout(tf, first)
    held = f"{layout[0]} pages of {layout[1]} x {layout[2]} (height x width) {layout[3]}"
    if params.get("pages") != "t":
        raise ValueError(f"params.pages must be 't', got {params.get('pages')!r}: the pages of each file are the "
                         f"frames of a short movie of its own, in the order they were taken. The urls name "
                         f"{len(tiffs)} TIFFs, the first {first} with {held}, so with pages: t the array is tzyx "
                         f"[{layout[0]}, {len(tiffs)}, {layout[1]}, {layout[2]}], one file per z plane. That the "
                         "pages are frames is the record's word (a patch described as frames around an event), not "
                         "the file's: where they are planes or separate images, this is not the snippet")
    classes = params.get("classes")
    if not tables:
        if classes is not None:
            raise ValueError("params.classes belongs to a label, and the urls name no table (.csv): a label takes "
                             "its raw's urls and the pattern of the tables beside the patches, e.g. "
                             "['<zip url>::Patches/*.tif', '<zip url>::Patches/*.csv']")
        return _Patches(io, zip_url, tiffs, layout, None)
    want = {_base(n) + TABLE: n for n in tiffs}
    got = {_base(n) + TABLE: n for n in tables}
    if bare := [n for key, n in want.items() if key not in got]:
        raise ValueError(f"{len(bare)} of the {len(tiffs)} patches have no table among the urls' files, e.g. "
                         f"{bare[0]}: a patch's table is the member of its name with .csv for its extension "
                         f"({_base(bare[0])}{TABLE}). The urls name {len(tables)} tables, the first {tables[0]}")
    if lone := [n for key, n in got.items() if key not in want]:
        raise ValueError(f"{len(lone)} of the {len(tables)} tables have no patch among the urls' files, e.g. "
                         f"{lone[0]}: the label's urls name the TIFFs of its raw and their tables, nothing else")
    if not (isinstance(classes, list) and 0 < len(classes) <= 255 and all(isinstance(c, str) and c for c in classes)
            and len(set(classes)) == len(classes)):
        name = f"{zip_url}::{_base(tiffs[0])}{TABLE}"
        row = _row(io.fetch(name).read_bytes(), name)
        raise ValueError(f"params.classes is required for a label, got {classes!r}: the names of the classes in the "
                         "order of the one-hot numbers that start a table's row, e.g. ['Normal', 'Division']. A row "
                         f"is that one-hot followed by {', '.join(COLUMNS)}; the first table {name} holds "
                         f"{', '.join(f'{v:g}' for v in row)}: {len(row)} numbers, so {len(row) - len(COLUMNS)} "
                         f"classes. {_maps(io, zip_url, names)}. The label holds a class's place in the list (its "
                         "id), so the first class, id 0, is not marked")
    array = _Patches(io, zip_url, tiffs, layout, list(classes), _alike(io, zip_url, sorted(got)))
    array.event(0)              # the first table against params.classes; the others are read with their planes
    return array
