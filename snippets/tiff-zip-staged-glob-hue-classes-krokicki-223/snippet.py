"""Single-page TIFF members of zips that are staged whole with `io.fetch(<zip url>)` and read from the local
file, one member per z plane in the order of a key taken from each member's name, so that a raw and a label
array whose names share that key pair plane for plane. A grey page is one plane as stored (`zyx`). An RGB page
that is a rendered overlay of classes, every pixel black or a shade of one pure hue, is one plane of class ids
(`zyx` uint8): 0 for black, and for the others the place `classes` gives the pixel's hue.

A hue is which of a pixel's samples are not 0, and a shade of it has those samples equal: (181, 181, 0) and
(93, 93, 0) are yellow, (0, 93, 93) is cyan, (224, 0, 0) is red. The shade is how the renderer lit the object
and says nothing about the class, so it is dropped. A pixel that is no shade of one hue, or whose hue no class
lists, raises: its class is not guessed.

A server that states no size for the zip (OPARA's DSpace answers HEAD without Content-Length) or ignores Range
fails `io.open`, `io.list`, `io.expand` and `io.fetch` of `<zip>::<member>` with NeedsFetch; only `io.fetch`
of the zip itself works there, and the member globs are expanded here, against the staged zip's own directory.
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
SHOWN = 6                   # names, keys or pixels quoted per group in an error
FOLDERS = 8                 # folders, or layouts, quoted in an error
CENSUS = 5                  # planes, spread through the stack, whose hues an error at open counts
Region = dict[str, int | slice]

# hue -> its code: bit 4 set when red is not 0, bit 2 green, bit 1 blue; code 0 is black
HUES = {"red": 4, "green": 2, "blue": 1, "yellow": 6, "cyan": 3, "magenta": 5, "white": 7}
NAMES = {code: name for name, code in HUES.items()}
SHADE = {"red": "(v, 0, 0)", "green": "(0, v, 0)", "blue": "(0, 0, v)", "yellow": "(v, v, 0)",
         "cyan": "(0, v, v)", "magenta": "(v, 0, v)", "white": "(v, v, v)"}
OFFER = "the hues are " + ", ".join(f"{name} {SHADE[name]}" for name in HUES) + ", v > 0; black (0, 0, 0) is id 0"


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
    """Sort key: runs of digits compare as numbers (Z999 before Z1000), ties by the text itself."""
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


def _classes(params: dict) -> list[list[str]] | None:
    """params.classes as the hues of class 1, 2, ...; None when it is not set."""
    value = params.get("classes")
    if value is None:
        return None
    wrong = ValueError(f"params.classes must be a list whose k-th entry is the hue of class id k (the first is id "
                       f"1), or a list of hues that are one class, e.g. [yellow, cyan] or [[yellow, red], cyan]; "
                       f"got {value!r}. {OFFER[0].upper()}{OFFER[1:]}")
    if not (isinstance(value, list) and value):
        raise wrong
    classes = [[entry] if isinstance(entry, str) else entry for entry in value]
    if not all(isinstance(entry, list) and entry and all(isinstance(h, str) and h in HUES for h in entry)
               for entry in classes):
        raise wrong
    hues = [h for entry in classes for h in entry]
    twice = sorted({h for h in hues if hues.count(h) > 1})
    if twice:
        raise ValueError(f"params.classes {value!r} lists {', '.join(twice)} more than once; a hue is one class")
    return classes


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
        matched = [n for n in files if fnmatchcase(n, pattern) and not _sidecar(n)]
        if pattern in present:      # a full member name is taken as it is, whatever characters it has
            matched = [pattern]
        elif not any(ch in pattern for ch in GLOB_CHARS):
            matched = []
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
    samples: int                # 0: a grey page (yx); otherwise the samples of each pixel
    height: int
    width: int
    dtype: str
    photometric: str

    def __str__(self) -> str:
        shape = (self.height, self.width) + ((self.samples,) if self.samples else ())
        return f"{self.dtype} {'yxs' if self.samples else 'yx'} {shape} ({self.photometric})"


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


def _pixels(archive: zipfile.ZipFile, name: str, where: str, expected: _Layout) -> np.ndarray:
    """A member's page decoded: yx for a grey page, yxs for one with samples."""
    with tifffile.TiffFile(BytesIO(archive.read(name))) as tif:    # zipfile checks the member's CRC-32
        page, layout = _page(tif, where)
        if layout != expected:
            raise ValueError(f"{where} is {layout}, not {expected} as at open")
        a = page.asarray()
    return np.moveaxis(a, 0, -1) if page.axes == "SYX" else a


def _codes(rgb: np.ndarray, where: str) -> np.ndarray:
    """The hue code of every pixel of a yxs page of 3 samples (0 black, else as HUES). A pixel whose samples that
    are not 0 differ is no shade of one hue and raises."""
    lit = rgb != 0
    top = rgb.max(axis=-1)
    mixed = (lit & (rgb != top[..., None])).any(axis=-1)
    if mixed.any():
        ys, xs = np.nonzero(mixed)
        some = ", ".join(f"({', '.join(str(int(v)) for v in rgb[y, x])}) at y {y}, x {x}"
                         for y, x in zip(ys[:SHOWN].tolist(), xs[:SHOWN].tolist()))
        raise ValueError(f"{where}: {len(ys)} of {mixed.size} pixels are not a shade of one hue (their samples that "
                         f"are not 0 differ): {some}{', ...' if len(ys) > SHOWN else ''}. This snippet reads an "
                         "overlay whose every pixel is black or one pure hue at some brightness, and does not guess "
                         "the class of a blend")
    return (lit[..., 0] * np.uint8(4) + lit[..., 1] * np.uint8(2) + lit[..., 2]).astype(np.uint8)


def _census(rgb: np.ndarray, codes: np.ndarray) -> dict[str, tuple[int, int, int]]:
    """hue -> (pixels, lowest shade, highest shade) of the hues a page holds, the most frequent first."""
    top = rgb.max(axis=-1)
    found = {NAMES[c]: (int(n), int(top[codes == c].min()), int(top[codes == c].max()))
             for c, n in zip(*np.unique(codes, return_counts=True)) if c}
    return dict(sorted(found.items(), key=lambda kv: -kv[1][0]))


def _told(census: dict[str, tuple[int, int, int]], total: int) -> str:
    """A census as text."""
    if not census:
        return f"only black in {total} pixels"
    return ", ".join(f"{name} {SHADE[name]} in {n} pixels with v {lo}..{hi}"
                     for name, (n, lo, hi) in census.items()) + f", of {total} pixels"


class _Stack:
    """The chosen members as one array. A member is read from the local zip and decoded when a read first asks for
    its plane, and the plane decoded last is kept: the crops of one plane are read one by one."""

    voxel_size_nm = None        # not read from the TIFF: see the README
    access = "plane"            # a member is one plane; the zip is local, so a read costs one member's decode

    def __init__(self, members: list[tuple[str, zipfile.ZipFile, str]], layout: _Layout,
                 classes: list[list[str]] | None):
        self._members, self._layout, self._classes = members, layout, classes
        self._last: tuple[int, np.ndarray] | None = None
        self._plane_shape = (layout.height, layout.width)
        self.axes = ("z" if len(members) > 1 else "") + "yx"
        self.shape = ((len(members),) if len(members) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(layout.dtype if classes is None else "uint8")
        self._ids = np.zeros(8, np.uint8)       # hue code -> class id
        self._listed = np.zeros(8, bool)
        self._listed[0] = True                  # black is id 0
        for k, hues in enumerate(classes or [], start=1):
            for hue in hues:
                self._ids[HUES[hue]], self._listed[HUES[hue]] = k, True

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as yx: the stored values of a grey page, the class ids of an overlay page."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        zip_url, archive, name = self._members[k]
        where = f"{zip_url} member {name!r}"
        a = _pixels(archive, name, where, self._layout)
        if self._classes is not None:
            codes = _codes(a, where)
            if not self._listed[codes].all():
                census = _census(a, codes)
                missing = [name for name in census if not self._listed[HUES[name]]]
                raise ValueError(f"{where}: {sum(census[m][0] for m in missing)} pixels have a hue that "
                                 f"params.classes {self._classes!r} does not list: {', '.join(missing)}. This plane "
                                 f"holds {_told(census, codes.size)}. Give every hue of the files a class, the k-th "
                                 "entry being id k, or name several hues in one entry to read them as one class")
            a = self._ids[codes]
        a = np.ascontiguousarray(a, self.dtype)
        if a.shape != self._plane_shape:
            raise ValueError(f"{where} decodes to shape {a.shape}, {self._plane_shape} expected")
        self._last = (k, a)
        return a

    def _plane(self, k: int, region: Region) -> np.ndarray:
        return self._decoded(k)[tuple(region.get(a, slice(None)) for a in "yx")].copy()

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel], region)    # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._members))[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in "yx")
            return np.empty((0,) + np.broadcast_to(np.False_, self._plane_shape)[idx].shape, self.dtype)
        return np.stack(planes)


def _unclassed(members: list[tuple[str, zipfile.ZipFile, str]], layout: _Layout) -> ValueError:
    """The error for overlay members without params.classes: the hues of a few planes spread through the stack,
    which is what the classes are chosen from."""
    count = min(CENSUS, len(members))
    seen = []
    for k in sorted({(2 * i + 1) * len(members) // (2 * count) for i in range(count)}):
        zip_url, archive, name = members[k]
        rgb = _pixels(archive, name, f"{zip_url} member {name!r}", layout)
        seen.append(f"plane {k} ({name.rsplit('/', 1)[-1]!r}): "
                    f"{_told(_census(rgb, _codes(rgb, f'{zip_url} member {name!r}')), rgb.shape[0] * rgb.shape[1])}")
    return ValueError(f"the members are colour pages ({layout}), which this snippet reads as class ids and so needs "
                      f"params.classes: the hue of class 1, 2, ... in turn, e.g. [yellow, cyan] ({OFFER}). "
                      f"{len(seen)} of the {len(members)} planes hold: " + "; ".join(seen))


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    key, pair_key = _expression(params, "key"), _expression(params, "pair_key")
    classes, pair_urls = _classes(params), params.get("pair_urls")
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
    members = [(zip_url, archive, name) for _, zip_url, archive, name in found]
    if layout.samples:
        if layout.samples != 3 or layout.photometric != "RGB" or np.dtype(layout.dtype).kind != "u":
            raise ValueError(f"the members are {layout}; of pages with samples this snippet reads RGB overlays of 3 "
                             "unsigned samples only, as class ids")
        if classes is None:
            raise _unclassed(members, layout)
    elif classes is not None:
        raise ValueError(f"params.classes is set, but the members are grey pages without colours ({layout}), which "
                         "are read as stored; leave classes out")
    return _Stack(members, layout, classes)
