"""A run of the numbered single-page grey TIFF members of a zip that is staged whole with `io.fetch(<zip url>)`,
one member per z plane in the order of the number in each member's file name, as zyx, with a choice of axes
whose index is reversed.

It is for a volume deposited as one zip of slice files next to a second zip that holds its labels as slice
files of another count and another naming, on a server that cannot serve a zip member by range (so that
`io.open`, `io.fetch`, `io.list` and `io.expand` of `<zip>::<member>` raise NeedsFetch, and only `io.fetch` of
the zip itself works). Two things about such a pair are in no document of the deposit, and the binding states
them on evidence:

- which slices the two stacks share: `first` / `last` keep the members between two file numbers, and `count`
  says how many that must be;
- whether one stack is mirrored against the other: `flip` names the axes, of z, y and x, along which index i
  reads the stored n-1-i.

A stack that ImageJ saved slice by slice may state the first of the two itself: each member then carries, in
its ImageJ metadata, the slice label of its plane, which is the name of the file the plane was opened from
(`TIFF_processed/0000.tif` is labelled `0109.tiff`). `slice_label_offset` says what these labels say, label
number = member number + offset, and open checks it on every member of the run and refuses anything else with
the offsets the members do state. It is the one thing this reader adds to tiff-zip-staged-run-flip-i804; with
the param absent the labels are not looked at and the reader is that one, unchanged.

The pixels are returned as the file stores them, row 0 of the strips first. The TIFF Orientation tag is read
and checked to be the same in every member, and it is not applied: `flip` is the one place where a mirroring
is chosen, see the README.

The stack may lie in several zips (a volume deposited in parts): the urls name them in series order, the file
numbers go on rising from one zip to the next, and a run chosen with `first` / `last` may cross from one into
the next.
"""
import re
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
COUNTER = re.compile(r"\d+(?=\D*$)")    # the last run of digits of a file name
SHOWN = 6                   # names or numbers quoted per group in an error
FOLDERS = 8                 # folders, or layouts, quoted in an error
AXES = "zyx"                # the letters `flip` takes
Region = dict[str, int | slice]


class _Member(NamedTuple):
    number: int             # the number in the file name: what orders the stack and what first / last name
    zip_url: str
    archive: zipfile.ZipFile
    name: str

    @property
    def where(self) -> str:
        return f"{self.zip_url} member {self.name!r}"


class _Layout(NamedTuple):
    height: int
    width: int
    dtype: str
    photometric: str
    orientation: int        # the Orientation tag's value, 1 (rows from the top, the TIFF default) without one

    def __str__(self) -> str:
        return (f"{self.dtype} yx {(self.height, self.width)} ({self.photometric}, Orientation tag "
                f"{self.orientation})")


def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob) of `<zip url>::<member or glob>`; the "::" is looked for in the path, as the
    harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"expected <zip url>::<member or glob>, got {url!r}: the members of an array are chosen "
                         "by the part behind '::', e.g. <zip url>::TIFF/*.tiff")
    return url[:i], url[i + 2:]


def _number(name: str) -> int | None:
    """The number of a member in its series: the last run of digits of its file name (folders left out)."""
    m = COUNTER.search(name, name.rfind("/") + 1)
    return int(m.group()) if m else None


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _offer(files: list[str]) -> str:
    """What a zip holds, for an error: per folder the number of file members and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(files):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(map(repr, v[:SHOWN])) + (", ..." if len(v) > SHOWN else "")
             for k, v in sorted(folders.items())[:FOLDERS]]
    return f"its {len(files)} file members: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _numbers(members: list[_Member]) -> str:
    """The numbers a list of members offers, for an error: their count, their range and the gaps in it."""
    if not members:
        return "no members"
    numbers = [m.number for m in members]
    present = set(numbers)
    missing = [n for n in range(numbers[0], numbers[-1] + 1) if n not in present] \
        if numbers[-1] - numbers[0] < 10_000_000 else None
    gaps = "a range too wide to look for gaps in" if missing is None else "every number between them present" \
        if not missing else (f"{len(missing)} numbers between them missing: " + ", ".join(map(str, missing[:SHOWN]))
                             + (", ..." if len(missing) > SHOWN else ""))
    return (f"{len(members)} members numbered {numbers[0]} ({members[0].name!r}) to {numbers[-1]} "
            f"({members[-1].name!r}), {gaps}")


def _chosen(io: IO, urls: list[str]) -> list[_Member]:
    """The file members the urls name (a plain member name, or an fnmatch glob whose `*` crosses `/`), once each:
    the members of one zip in the order of their numbers, the zips in the order the urls first name them. Each
    zip is staged whole, once per job and then from the dataset cache."""
    wanted: dict[str, list[str]] = {}
    for url in urls:
        zip_url, member = _split(url)
        wanted.setdefault(zip_url, []).append(member)
    out: list[_Member] = []
    for zip_url, patterns in wanted.items():
        path = io.fetch(zip_url)
        try:
            archive = zipfile.ZipFile(path)
        except zipfile.BadZipFile as e:
            with open(path, "rb") as fh:
                raise ValueError(f"{zip_url} is not a zip file ({e}); its first bytes: {fh.read(16)!r}") from None
        files = [n for n in dict.fromkeys(archive.namelist()) if not n.endswith("/")]
        present = set(files)
        names: dict[str, None] = {}
        for pattern in patterns:
            if any(ch in pattern for ch in GLOB_CHARS):
                matched = [n for n in files if fnmatchcase(n, pattern) and not _sidecar(n)]
            else:
                matched = [pattern] if pattern in present else []
            if not matched:
                raise ValueError(f"{zip_url}: no member matches {pattern!r}; {_offer(files)}")
            names.update(dict.fromkeys(matched))
        numbered: dict[int, str] = {}
        for name in names:
            number = _number(name)
            if number is None:
                if len(names) == 1 and len(wanted) == 1:
                    number = 0      # one member is one plane: there is nothing to order
                else:
                    raise ValueError(f"{zip_url}: member {name!r} is chosen by the urls and has no number in its "
                                     "file name to order the stack by; narrow the glob to the numbered slices")
            if number in numbered:
                raise ValueError(f"{zip_url}: {numbered[number]!r} and {name!r} both have the number {number} (the "
                                 "last run of digits of the file name); a number names one plane. Narrow the glob "
                                 "to one series")
            numbered[number] = name
        run = [_Member(n, zip_url, archive, numbered[n]) for n in sorted(numbered)]
        if out and run[0].number <= out[-1].number:
            raise ValueError(f"{run[0].where} (number {run[0].number}) follows {out[-1].where} (number "
                             f"{out[-1].number}): the numbers must increase along the urls; put the zips in "
                             "series order")
        out += run
    return out


def _int(params: dict, name: str) -> int | None:
    value = params.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(f"params.{name} must be an integer, got {value!r}")
    return value


def _run(members: list[_Member], params: dict) -> list[_Member]:
    """The members numbered first..last, checked against count."""
    first, last, count = _int(params, "first"), _int(params, "last"), _int(params, "count")
    present = {m.number for m in members}
    for name, bound in (("first", first), ("last", last)):
        if bound is not None and bound not in present:
            raise ValueError(f"params.{name} is {bound}, but no member the urls choose has that number: they are "
                             f"{_numbers(members)}. The number is the last run of digits of the file name")
    if first is not None and last is not None and last < first:
        raise ValueError(f"params.last {last} is before params.first {first}; the urls choose {_numbers(members)}")
    run = [m for m in members if (first is None or m.number >= first) and (last is None or m.number <= last)]
    if count is not None and len(run) != count:
        bounds = "" if first is None and last is None else (
            f" between params.first {members[0].number if first is None else first} and params.last "
            f"{members[-1].number if last is None else last}")
        raise ValueError(f"params.count says {count} members, the run{bounds} has {len(run)}: {_numbers(run)}. "
                         f"The urls choose {_numbers(members)}")
    return run


def _slice_label(page: tifffile.TiffPage) -> str | None:
    """The ImageJ slice label of a one-page member: the property `Slice_Label` that ImageJ writes for a single
    image, or the one entry of `Labels`, in the IJMetadata tag. ImageJ sets it to the name of the file a plane
    was opened from, and keeps it through a substack and through filters."""
    tag = page.tags.get("IJMetadata")
    meta = tag.value if tag is not None else None
    if not isinstance(meta, dict):
        return None
    properties, labels = meta.get("Properties"), meta.get("Labels")
    label = properties.get("Slice_Label") if isinstance(properties, dict) else None
    if label is None:       # tifffile gives the one entry of a one-page file's `Labels` as a plain string
        label = labels[0] if isinstance(labels, (list, tuple)) and len(labels) == 1 else labels
    return label if isinstance(label, str) and label else None


def _check_slice_labels(members: list[_Member], labels: list[str | None], offset: int) -> None:
    """Every member of the run carries a slice label whose number is the member's number plus `offset`; anything
    else raises with what the members' labels do say."""
    groups: dict[int, list[str]] = {}
    unlabelled: list[str] = []
    unnumbered: list[str] = []
    for member, label in zip(members, labels):
        number = _number(label) if label is not None else None
        if label is None:
            unlabelled.append(repr(member.name))
        elif number is None:
            unnumbered.append(f"{member.name!r} is labelled {label!r}")
        else:
            groups.setdefault(number - member.number, []).append(f"{member.name!r} is labelled {label!r}")
    if not unlabelled and not unnumbered and list(groups) == [offset]:
        return

    def some(items: list[str]) -> str:
        return ", ".join(items[:SHOWN // 2]) + (f", ... , {items[-1]}" if len(items) > SHOWN // 2 else "")

    if not groups and not unnumbered:
        raise ValueError(f"params.slice_label_offset is {offset}, but none of the run's {len(members)} members "
                         f"carries an ImageJ slice label (IJMetadata `Slice_Label` or `Labels`), e.g. "
                         f"{members[0].where}: these files do not say which file a plane was made from. Drop the "
                         "param, and choose first / last on other evidence (README)")
    said = [f"{len(v)} with label number = member number {'+' if o >= 0 else '-'} {abs(o)} ({some(v)})"
            for o, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:FOLDERS]]
    if len(groups) > FOLDERS:
        said.append(f"{len(groups) - FOLDERS} more offsets")
    if unnumbered:
        said.append(f"{len(unnumbered)} whose label has no number ({some(unnumbered)})")
    if unlabelled:
        said.append(f"{len(unlabelled)} without a slice label ({some(unlabelled)})")
    one = "; that one offset is the value the param takes" if len(said) == 1 and len(groups) == 1 else \
        "; they do not state one offset, so drop the param or narrow the run to the members that share one"
    raise ValueError(f"params.slice_label_offset is {offset}, but the ImageJ slice labels of the run's "
                     f"{len(members)} members say: " + "; ".join(said) + one + ". A number is the last run of "
                     "digits of a file name or a label")


def _page(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, _Layout]:
    """The one page of a single-image grey TIFF and its layout; anything else raises."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads members of one page (one plane "
                         "per member)")
    page = tif.pages[0]
    if page.dtype is None or page.axes != "YX":
        raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, "
                         f"{page.bitspersample} bits per sample is not read by this snippet, which reads grey "
                         "pages (YX)")
    series = tif.series[0]
    if len(tif.series) != 1 or tuple(series.shape) != tuple(page.shape):
        raise ValueError(f"{where}: {len(tif.series)} series, the first of axes {series.axes!r} {tuple(series.shape)}, "
                         f"behind one page of {tuple(page.shape)}; this snippet reads one plane per member")
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF: its stored values are indices into a colour "
                         "map, which this snippet does not read")
    tag = page.tags.get("Orientation")
    orientation = int(tag.value) if tag is not None else 1
    dtype = np.dtype(page.dtype).newbyteorder("=")
    return page, _Layout(int(page.shape[0]), int(page.shape[1]), dtype.name, page.photometric.name, orientation)


class _Stack:
    """The run's members as one array. A member is inflated and decoded when a read first asks for its plane, and
    the one decoded last is kept, so the boxes that the harness asks of one plane decode it once."""

    voxel_size_nm = None        # the slice files carry no calibration: see the README
    access = "plane"            # a member is one plane; the zip is local, so a read costs one member's decode

    def __init__(self, members: list[_Member], layout: _Layout, flip: str) -> None:
        self._members, self._layout, self._flip = members, layout, flip
        self._last: tuple[int, np.ndarray] | None = None
        self._plane_shape = (layout.height, layout.width)
        self.axes = "zyx" if len(members) > 1 else "yx"
        self.shape: tuple[int, ...] = ((len(members),) if len(members) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(layout.dtype)

    def _stored(self, k: int) -> np.ndarray:
        """Member k of the run as the file stores it, yx."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        member = self._members[k]
        with tifffile.TiffFile(BytesIO(member.archive.read(member.name))) as tif:   # zipfile checks the CRC-32
            page, layout = _page(tif, member.where)
            if layout != self._layout:
                raise ValueError(f"{member.where} is {layout}, not {self._layout} as at open")
            a = np.ascontiguousarray(page.asarray(), self.dtype)
        if a.shape != self._plane_shape:
            raise ValueError(f"{member.where} decodes to shape {a.shape}, {self._plane_shape} expected")
        self._last = (k, a)
        return a

    def _plane(self, k: int, region: Region) -> np.ndarray:
        """The region of plane k of the array. A flipped axis reads index i from the stored n-1-i: z names
        another member, y and x reverse the decoded plane before it is sliced."""
        a = self._stored(len(self._members) - 1 - k if "z" in self._flip else k)
        if "y" in self._flip:
            a = a[::-1]
        if "x" in self._flip:
            a = a[:, ::-1]
        return np.array(a[region.get("y", slice(None)), region.get("x", slice(None))])

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        n = len(self._members)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(n)[sel], region)       # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(n)[sel]]
        if not planes:
            box = np.empty((0,) + self._plane_shape, self.dtype)
            return box[:, region.get("y", slice(None)), region.get("x", slice(None))]
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if not src.urls:
        raise ValueError("no url: give <zip url>::<member or glob>, e.g. <zip url>::TIFF/*.tiff")
    flip = params.get("flip")
    if flip is not None and not (isinstance(flip, str) and flip and set(flip) <= set(AXES)
                                 and len(set(flip)) == len(flip)):
        raise ValueError(f"params.flip must name axes of the array, letters of {AXES!r} with each at most once "
                         "('y', 'zy', ...: along each, index i reads the stored n-1-i), or be absent for the "
                         f"stored order; got {flip!r}")
    label_offset = _int(params, "slice_label_offset")
    members = _run(_chosen(io, list(src.urls)), params)
    if flip and "z" in flip and len(members) < 2:
        raise ValueError(f"params.flip {flip!r} names z, but the run is one member ({members[0].where}) and the "
                         "array has the axes yx; flip takes 'y', 'x' or 'yx' there")

    # every member's TIFF header, so that a member of another layout is found before any read; no pixels are decoded
    layouts: dict[_Layout, list[str]] = {}
    slice_labels: list[str | None] = []
    for member in members:
        try:
            with member.archive.open(member.name) as fh, \
                    tifffile.TiffFile(fh, name=member.name.rsplit("/", 1)[-1]) as tif:
                page, layout = _page(tif, member.where)
                layouts.setdefault(layout, []).append(member.where)
                if label_offset is not None:
                    slice_labels.append(_slice_label(page))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{member.where} is not a TIFF file ({e}); narrow the url's glob") from None
    if len(layouts) > 1:
        groups = sorted(layouts.items(), key=lambda kv: -len(kv[1]))
        seen = "; ".join(f"{len(v)} of {k}, e.g. {v[0]}" for k, v in groups[:FOLDERS]) + \
            (f"; and {len(groups) - FOLDERS} more layouts" if len(groups) > FOLDERS else "")
        raise ValueError("the run's members do not have one shape, dtype, photometric interpretation and "
                         f"Orientation tag, so they are not one stack: {seen}. Choose the members of one layout "
                         "with the urls' globs and params.first / params.last, one array per layout")
    if label_offset is not None:
        _check_slice_labels(members, slice_labels, label_offset)
    return _Stack(members, next(iter(layouts)), flip or "")
