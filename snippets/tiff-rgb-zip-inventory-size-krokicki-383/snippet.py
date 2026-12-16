"""Single-page colour TIFF files of differing height and width, members of one zip that also holds a table of
their sizes: the files of one size as one array, one file per z plane, the samples R, G, B as c (zcyx), or one of
them (zyx).

The files of the deposit this was written for are deflated in their zip and keep their image file directory (IFD)
at the end of the file, behind the pixels, so a file's height and width cannot be read without fetching the whole
file: measuring the files at open would fetch the dataset. The deposit states them itself, in a CSV table inside
the zip (`params.inventory`: one row per file with its member name, height, width, samples per pixel and dtype).
`open_array` reads the zip's directory and that table and no TIFF. An array has one shape and this snippet adds no
pixel, so an array is the files of one height and width (`params.size`); without it open raises and lists the sizes
with the number of files of each.

`read` fetches the files of the planes it is asked for, whole (a deflated member cannot be read by range), and
checks each against its row of the table before a pixel of it is returned. A 4th sample is alpha and is dropped:
a file in which it is not 255 at every pixel raises, because its colours would not be the picture's.
"""
import csv
from collections import Counter
from fnmatch import fnmatchcase

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

INVENTORY = "preprocessing_reports/raw_inventory.csv"       # the table's member name in the deposit this reads
COLUMNS = ("path", "height", "width", "stored_channels", "dtype")
SAMPLES = ("0 (red)", "1 (green)", "2 (blue)")
LISTED = 30                 # names an error lists
RGB = 2                     # PhotometricInterpretation

File = tuple[str, int, int, int]        # (member, height, width, samples per pixel)


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member or None): the member follows the first `::` of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", ... ({len(names)} in all)" if len(names) > LISTED else "")


def _folders(members: list[str], example: bool = True) -> str:
    """What files offer a glob: the names of the folders that hold them, each with its number of files and, with
    `example`, its first file."""
    seen: dict[str, tuple[int, str]] = {}
    for m in sorted(members):
        folder = m.rsplit("/", 2)[-2] if "/" in m else "(top level)"
        seen[folder] = (seen[folder][0] + 1, seen[folder][1]) if folder in seen else (1, m)
    return _some([f"{folder} ({n} files, e.g. {first})" if example else f"{folder} ({n})"
                  for folder, (n, first) in seen.items()])


def _table(zip_url: str, inventory: str, names: list[str], io: IO) -> dict[str, tuple[str, str, str, str]]:
    """The table's rows by member name: (height, width, samples, dtype) as the table writes them."""
    if inventory not in names:
        tables = [n for n in names if n.lower().endswith(".csv") and n.count("/") <= 1]
        raise ValueError(f"params.inventory {inventory!r} is not a member of {zip_url}. It names the CSV table in the "
                         f"zip that has one row per TIFF file with the columns {', '.join(COLUMNS)}; the zip's CSV "
                         f"members at its top level and one folder down are: {_some(tables) or 'none'}")
    with open(io.fetch(f"{zip_url}::{inventory}"), encoding="utf-8-sig", newline="") as fh:    # a BOM is dropped
        reader = csv.DictReader(fh)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{zip_url}::{inventory} has no column {', '.join(missing)}; this snippet needs "
                             f"{', '.join(COLUMNS)} and the table's columns are {_some(list(reader.fieldnames or []))}")
        return {row["path"]: (row["height"], row["width"], row["stored_channels"], row["dtype"]) for row in reader}


def _sizes(files: list[File]) -> str:
    """What the files offer `size`: each height and width with its number of files and their samples per pixel."""
    count = Counter((h, w) for _, h, w, _ in files)
    parts = []
    for h, w in sorted(count):
        samples = Counter(s for _, fh, fw, s in files if (fh, fw) == (h, w))
        parts.append(f"[{h}, {w}] ({count[h, w]} files: " + ", ".join(
            f"{n} of {s} samples" for s, n in sorted(samples.items())) + ")")
    return (f"the {len(files)} files the urls match, in folders named {_folders([f[0] for f in files], False)}, "
            f"have {len(count)} size{'s' * (len(count) > 1)} [height, width]: " + ", ".join(parts))


class _Planes:
    """One file per z plane. The file of a plane is fetched and decoded when a region of the plane is read; the last
    one is kept, so the channels and patches of one file cost one fetch and one decoding."""
    access = "plane"            # a file is a deflated zip member: any region of it costs the whole file
    voxel_size_nm = None        # not in the table, and in a file only behind its pixels (README)
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, zip_url: str, files: list[File], sample: int | None):
        self._io, self._zip, self._files, self._sample = io, zip_url, files, sample
        h, w = files[0][1:3]
        self.axes = "zcyx" if sample is None else "zyx"
        self.shape = (len(files), 3, h, w) if sample is None else (len(files), h, w)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n, h, w = self.shape[0], *self.shape[-2:]
        chosen = {"c": self._sample} if self._sample is not None else {}
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(size)[chosen.get(a, region.get(a, slice(None)))] for a, size in zip("zcyx", (n, 3, h, w))]
        zs, cs, ys, xs = (np.atleast_1d(v) for v in asked)
        out = np.empty((len(zs), len(cs), len(ys), len(xs)), self.dtype)
        if out.size:
            for i, k in enumerate(zs.tolist()):
                out[i] = self._file(k)[np.ix_(ys, xs, cs)].transpose(2, 0, 1)
        keep = dict(zip("zcyx", asked))
        return out[tuple(0 if np.ndim(keep[a]) == 0 else slice(None) for a in "zcyx")]

    def _file(self, k: int) -> np.ndarray:
        """File k as stored, (height, width, samples), checked against its row of the table."""
        if self._last is None or self._last[0] != k:
            member, h, w, s = self._files[k]
            name = f"{self._zip}::{member}"
            path = self._io.fetch(name)         # io inflates the member and checks its size and CRC
            try:
                with tifffile.TiffFile(path) as tif:
                    pages = len(tif.pages)
                    page = tif.pages[0]
                    found = (page.axes, tuple(page.shape), np.dtype(page.dtype).name, int(page.photometric))
                    a = page.asarray() if pages == 1 and found == ("YXS", (h, w, s), "uint8", RGB) else None
            except Exception as e:      # tifffile raises its own errors, struct.error and others on a damaged file
                raise ValueError(f"{name}: tifffile cannot read it: {type(e).__name__}: {e}") from None
            if a is None:
                raise ValueError(f"{name}: the file has {pages} pages, the first with axes {found[0]!r}, shape "
                                 f"{list(found[1])}, dtype {found[2]} and photometric interpretation {found[3]}; "
                                 f"the table gave it height {h}, width {w} and {s} samples of uint8, and this "
                                 "snippet reads a file of one RGB page with its samples interleaved (axes 'YXS', "
                                 "photometric interpretation 2)")
            if s == 4 and a[..., 3].min() != 255:
                raise ValueError(f"{name}: the 4th sample (alpha) is {int(a[..., 3].min())} to "
                                 f"{int(a[..., 3].max())}, not 255 at every pixel. This snippet drops alpha, which "
                                 "changes nothing only in a fully opaque picture; leave this file out of the urls")
            self._last = (k, a)
        return self._last[1]


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    inventory, size, sample, count = p.get("inventory", INVENTORY), p.get("size"), p.get("sample"), p.get("count")
    if not isinstance(inventory, str) or not inventory:
        raise ValueError(f"params.inventory must be the member name of the CSV table of sizes, got {inventory!r}")
    if size is not None and not _pair(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if sample is not None and (isinstance(sample, bool) or sample not in (0, 1, 2)):
        raise ValueError(f"params.sample must be one of {', '.join(SAMPLES)}, the sample of every pixel that the "
                         f"array holds, or absent for all three as the c axis; got {sample!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("the urls name no file")
    split = [_split(url) for url in src.urls]
    plain = [url for url, member in split if member is None]
    if plain or len({url for url, _ in split}) != 1:
        raise ValueError("every url must be `<zip url>::<member name or glob>` in one and the same zip, e.g. "
                         "'https://host/deposit.zip::raw_data/*/Bright_Field/*.tif'; got "
                         + _some(list(src.urls)))
    zip_url = split[0][0]
    names = io.list(zip_url)
    table = _table(zip_url, inventory, names, io)

    members: list[str] = []
    for _, pattern in split:
        matched = [n for n in names if not n.endswith("/") and fnmatchcase(n, pattern)]
        if not matched:
            raise ValueError(f"no member of {zip_url} matches {pattern!r} (fnmatch; `*` also crosses `/`). The table "
                             f"{inventory} lists {len(table)} files, by the folder that holds them: "
                             f"{_folders(list(table))}")
        members += matched
    if len(set(members)) != len(members):
        raise ValueError("the urls name the same member twice, e.g. "
                         + _some(sorted(m for m, n in Counter(members).items() if n > 1)))
    members.sort()
    unlisted = [m for m in members if m not in table]
    if unlisted:
        raise ValueError(f"{len(unlisted)} of the {len(members)} members the urls choose have no row in the table "
                         f"{inventory}, which gives every file's size: {_some(unlisted)}. The table lists "
                         f"{len(table)} files, by the folder that holds them: {_folders(list(table))}")
    files: list[File] = []
    for m in members:
        h, w, s, dtype = table[m]
        if not (h.isdecimal() and w.isdecimal() and int(h) > 0 and int(w) > 0 and s in ("3", "4") and dtype == "uint8"):
            raise ValueError(f"{zip_url}::{m}: the table {inventory} gives it height {h!r}, width {w!r}, "
                             f"stored_channels {s!r} and dtype {dtype!r}; this snippet reads uint8 files of 3 (RGB) "
                             "or 4 (RGB and alpha) samples per pixel")
        files.append((m, int(h), int(w), int(s)))

    what = ("R, G and B are the c axis and a 4th sample (alpha) is dropped" if sample is None
            else f"the array holds sample {SAMPLES[sample]} of each pixel")
    if size is None:
        raise ValueError(f"params.size is required: [height, width] of the files of this array; {_sizes(files)}. "
                         f"An array is the files of one size, one per z plane in name order; {what}")
    chosen = [f for f in files if [f[1], f[2]] == size]
    if not chosen:
        raise ValueError(f"none of the files the urls choose is params.size {size}; {_sizes(files)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls and params.size choose {len(chosen)} files "
                         f"(of {len(files)} the urls match); {_sizes(files)}")
    return _Planes(io, zip_url, chosen, sample)
