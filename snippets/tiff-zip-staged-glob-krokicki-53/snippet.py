"""Single-page TIFF members of zips that are staged whole with `io.fetch(<zip url>)` and read from the local
file, one member per z plane in the order of a key taken from each member's name, so that a raw and a label
array whose names share that key pair plane for plane. A grey page is one plane (`zyx`), a page with samples
(RGB) has a `c` axis (`zcyx`), or the samples `channels` / `channel` choose; with one member there is no z axis.

The other zip snippets read a member through `io.open` / `io.fetch` / `io.expand` of `<zip>::<member>`, which
ask the server for byte ranges of the zip. A server that ignores Range (RODARE answers 200 with the whole
file) fails all three with NeedsFetch; only `io.fetch` of the zip itself works there, and the member globs are
expanded here, against the staged zip's own directory.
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
SHOWN = 6                   # names or keys quoted per group in an error
FOLDERS = 8                 # folders, or layouts, quoted in an error
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob) of `<zip url>::<member or glob>`; the "::" is looked for in the path, as the
    harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"expected <zip url>::<member or glob>, got {url!r}: the members of an array are chosen "
                         "by the part behind '::', e.g. <zip url>::images/*.tif")
    return url[:i], url[i + 2:]


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _offer(files: list[str]) -> str:
    """What a zip holds, for an error: per folder the number of file members and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(files, key=_natural):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(map(repr, v[:SHOWN])) + (", ..." if len(v) > SHOWN else "")
             for k, v in sorted(folders.items())[:FOLDERS]]
    return f"its {len(files)} file members: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _expression(params: dict, name: str) -> re.Pattern | None:
    """The regular expression param of that name, compiled and checked; None when it is not set."""
    value = params.get(name)
    if value is None:
        return None
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{name} must be a regular expression over the zip member names, got {value!r}")
    try:
        expression = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{name} {value!r} is not a regular expression: {e}") from None
    if expression.groups > 1:
        raise ValueError(f"params.{name} {value!r} has {expression.groups} groups; the key is what its one group "
                         "matches (the whole match without a group), write the others as (?:...)")
    return expression


def _staged(io: IO, urls: list[str]) -> list[tuple[str, zipfile.ZipFile, list[str]]]:
    """(zip url, the zip staged whole and opened, the members or globs asked of it) per zip the urls name, the
    zips in the order the urls first name them."""
    wanted: dict[str, list[str]] = {}
    for url in urls:
        zip_url, member = _split(url)
        wanted.setdefault(zip_url, []).append(member)
    out = []
    for zip_url, patterns in wanted.items():
        path = io.fetch(zip_url)        # the whole zip, once per job and then from the dataset cache
        try:
            out.append((zip_url, zipfile.ZipFile(path), patterns))
        except zipfile.BadZipFile as e:
            with open(path, "rb") as fh:
                raise ValueError(f"{zip_url} is not a zip file ({e}); its first bytes: {fh.read(16)!r}") from None
    return out


def _chosen(zip_url: str, archive: zipfile.ZipFile, patterns: list[str], key: re.Pattern | None,
            param: str) -> list[tuple[str, str]]:
    """(key, member name) of the file members of one zip that the patterns name (a plain member name, or an
    fnmatch glob whose `*` crosses `/`), once each, in the order of their keys."""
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
    keyed: dict[str, str] = {}
    for name in names:
        if key is None:
            k = name.rsplit("/", 1)[-1]
        else:
            m = key.search(name)
            k = m.group(1 if key.groups else 0) if m is not None else None
            if not k:
                raise ValueError(f"{zip_url}: member {name!r} is chosen by the urls but params.{param} "
                                 f"{key.pattern!r} gives it no key; narrow the glob or widen {param}")
        if k in keyed:
            how = "the file name without its folders, the default" if key is None else repr(key.pattern)
            raise ValueError(f"{zip_url}: {keyed[k]!r} and {name!r} both have the key {k!r} (params.{param}: {how}); "
                             f"a key names one member of a zip. Narrow the glob to one folder, or set params.{param} "
                             "to an expression that tells them apart")
        keyed[k] = name
    return [(k, keyed[k]) for k in sorted(keyed, key=_natural)]


class _Layout(NamedTuple):
    samples: int                # 0: a grey page (yx); otherwise the samples of each pixel (cyx)
    height: int
    width: int
    dtype: str
    photometric: str

    def __str__(self) -> str:
        shape = ((self.samples,) if self.samples else ()) + (self.height, self.width)
        return f"{self.dtype} {'cyx' if self.samples else 'yx'} {shape} ({self.photometric})"


def _page(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, _Layout]:
    """The one page of a single-image TIFF and its layout; anything else raises."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads members of one page (one image "
                         "per member)")
    page = tif.pages[0]
    if page.dtype is None or page.axes not in ("YX", "YXS", "SYX"):
        raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, "
                         f"{page.bitspersample} bits per sample is not read by this snippet")
    series = tif.series[0]
    if len(tif.series) != 1 or int(np.prod(series.shape)) != int(np.prod(page.shape)):
        raise ValueError(f"{where}: {len(tif.series)} series, the first of axes {series.axes!r} {tuple(series.shape)}, "
                         f"behind one page of {tuple(page.shape)}; this snippet reads one image per member")
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF: its stored values are indices into a colour "
                         "map, which this snippet does not read")
    if page.axes == "YX":
        samples, (height, width) = 0, page.shape
    elif page.axes == "YXS":
        height, width, samples = page.shape
    else:
        samples, height, width = page.shape
    dtype = np.dtype(page.dtype).newbyteorder("=")
    return page, _Layout(int(samples), int(height), int(width), dtype.name, page.photometric.name)


class _Stack:
    """The chosen members as one array. A member is inflated and decoded when a read first asks for its plane, and
    the one decoded last is kept: the c planes of one image, and the crops of one plane, are read one by one."""

    voxel_size_nm = None        # not read from the TIFF: see the README
    access = "plane"            # a member is one plane; the zip is local, so a read costs one member's decode

    def __init__(self, members: list[tuple[str, zipfile.ZipFile, str]], layout: _Layout,
                 pick: int | list[int] | None):
        self._members, self._layout, self._pick = members, layout, pick
        self._last: tuple[int, np.ndarray] | None = None
        kept = layout.samples if pick is None else len(pick) if isinstance(pick, list) else 0
        self._plane_axes = ("c" if kept else "") + "yx"
        self._plane_shape = ((kept,) if kept else ()) + (layout.height, layout.width)
        self.axes = ("z" if len(members) > 1 else "") + self._plane_axes
        self.shape = ((len(members),) if len(members) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(layout.dtype)

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as yx, or cyx with the chosen samples."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        zip_url, archive, name = self._members[k]
        where = f"{zip_url} member {name!r}"
        with tifffile.TiffFile(BytesIO(archive.read(name))) as tif:    # zipfile checks the member's CRC-32
            page, layout = _page(tif, where)
            if layout != self._layout:
                raise ValueError(f"{where} is {layout}, not {self._layout} as at open")
            a = page.asarray()
        if page.axes == "YXS":
            a = np.moveaxis(a, -1, 0)
        if self._pick is not None:
            a = a[self._pick]
        a = np.ascontiguousarray(a, self.dtype)
        if a.shape != self._plane_shape:
            raise ValueError(f"{where} decodes to shape {a.shape}, {self._plane_shape} expected")
        self._last = (k, a)
        return a

    def _plane(self, k: int, region: Region) -> np.ndarray:
        return self._decoded(k)[tuple(region.get(a, slice(None)) for a in self._plane_axes)].copy()

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel], region)    # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._members))[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in self._plane_axes)
            return np.empty((0,) + np.broadcast_to(np.False_, self._plane_shape)[idx].shape, self.dtype)
        return np.stack(planes)


def _picked(params: dict) -> int | list[int] | None:
    """The samples the binding chose: `channel` (one, no c axis), `channels` (several, the c axis), or None."""
    channel, channels = params.get("channel"), params.get("channels")
    if channel is not None and channels is not None:
        raise ValueError("params.channel (one sample, no c axis) and params.channels (the samples of the c axis) "
                         "exclude each other")
    if channel is not None:
        if isinstance(channel, bool) or not isinstance(channel, int):
            raise ValueError(f"params.channel must be the 0-based index of one sample, got {channel!r}")
        return channel
    if channels is not None:
        if not (isinstance(channels, list) and channels and len(set(channels)) == len(channels)
                and all(isinstance(c, int) and not isinstance(c, bool) for c in channels)):
            raise ValueError("params.channels must be a list of different 0-based sample indices, e.g. [0, 2], "
                             f"got {channels!r}")
        return list(channels)
    return None


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    key, pair_key = _expression(params, "key"), _expression(params, "pair_key")
    pick, pair_urls = _picked(params), params.get("pair_urls")
    if pair_urls is None and pair_key is not None:
        raise ValueError("params.pair_key gives the keys of the members of params.pair_urls, which is not set")
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls
                                      and all(isinstance(u, str) and u for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be a list of <zip url>::<member or glob> urls, got {pair_urls!r}")
    if not src.urls:
        raise ValueError("no url: give <zip url>::<member or glob>, e.g. <zip url>::images/*.tif")

    found = [(k, zip_url, archive, name) for zip_url, archive, patterns in _staged(io, list(src.urls))
             for k, name in _chosen(zip_url, archive, patterns, key, "key")]
    if pair_urls is not None:
        # the keys of the array this one is bound to pair with, taken from its zips as it takes them itself
        keys = [k for k, _, _, _ in found]
        other = [k for zip_url, archive, patterns in _staged(io, pair_urls)
                 for k, _ in _chosen(zip_url, archive, patterns, pair_key, "pair_key")]
        if keys != other:
            here, there = [k for k in keys if k not in set(other)], [k for k in other if k not in set(keys)]
            at = next((i for i, (a, b) in enumerate(zip(keys, other)) if a != b), min(len(keys), len(other)))
            raise ValueError(f"the {len(keys)} keys of this array and the {len(other)} of params.pair_urls do not "
                             f"pair plane for plane: {len(here)} only here {here[:SHOWN]}, {len(there)} only there "
                             f"{there[:SHOWN]}; the first plane that differs is {at} "
                             f"({keys[at:at + 1]} here, {other[at:at + 1]} there)")

    # every member's TIFF header, so that a member of another shape is found before any read; no pixels are decoded
    layouts: dict[_Layout, list[str]] = {}
    for _, zip_url, archive, name in found:
        where = f"{zip_url} member {name!r}"
        try:
            with archive.open(name) as fh, tifffile.TiffFile(fh, name=name.rsplit("/", 1)[-1]) as tif:
                layouts.setdefault(_page(tif, where)[1], []).append(where)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{where} is not a TIFF file ({e}); narrow the url's glob") from None
    if len(layouts) > 1:
        groups = sorted(layouts.items(), key=lambda kv: -len(kv[1]))
        seen = "; ".join(f"{len(v)} of {k}, e.g. {v[0]}" for k, v in groups[:FOLDERS]) + \
            (f"; and {len(groups) - FOLDERS} more layouts" if len(groups) > FOLDERS else "")
        raise ValueError("the chosen members do not have one shape, dtype and photometric interpretation, so they "
                         f"are not one stack: {seen}. Choose the members of one layout with the urls' globs, one "
                         "array per layout")
    layout = next(iter(layouts))
    if pick is not None:
        param = "channel" if isinstance(pick, int) else "channels"
        if not layout.samples:
            raise ValueError(f"params.{param} is set, but the members are grey pages without samples ({layout}); "
                             f"leave {param} out")
        bad = [c for c in ([pick] if isinstance(pick, int) else pick) if not 0 <= c < layout.samples]
        if bad:
            raise ValueError(f"params.{param}: no sample {bad} in the members, which are {layout}: their samples "
                             f"are {list(range(layout.samples))} in file order (0, 1, 2 = red, green, blue for RGB)")
    return _Stack([(zip_url, archive, name) for _, zip_url, archive, name in found], layout, pick)
