"""Grey or colour images (TIFF or PNG, told apart by their first bytes), one per member of a zip that lies inside
another zip, chosen by glob and stacked along z. The outer zip is staged whole with `io.fetch(<outer zip url>)`
and everything else is read from that local file.

The url is `<outer zip url>::<inner zip member>` (or a plain `<zip url>` for a zip that holds the images itself).
The snippets that read a nested zip open the inner one with `io.open` / `io.fetch` of that member url, which
need the outer zip's central directory by range and so its size. A server that sends no Content-Length (the UCI
repository's static zips) fails them with NeedsFetch; only `io.fetch` of the outer zip works there. This snippet
stages the outer zip that way, takes the inner zip out of it in memory and expands `params.glob` against the inner
zip's member names itself.

An image array is `zcyx` (colour) or `zyx` (grey). With `params.mask` the array is `zyx` whatever the files' samples
are: a pixel's value is the largest of its colour samples, so a mask saved as an RGB or RGBA picture is one integer
plane, and with `params.threshold` it is boolean. The planes are ordered by a key taken from each member's name
(`params.key`), `params.partner` keeps only the members that have a file in another folder, and `params.size` only
the members of one height and width."""
import re
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-png-nested-zip-staged-glob-i715"
GLOB_CHARS = "*?["
PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PNG_HEAD = 29            # signature, IHDR length and type, and the 13 IHDR bytes
PNG_SAMPLES = {0: (1, 0), 2: (3, 0), 4: (1, 1), 6: (3, 1)}     # colour type: (colour samples, alpha samples)
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
OFFER_MAX = 40           # folders listed in an error
NAMES_MAX = 6            # member names listed in an error
Key = tuple[str, ...]

# The inner zip taken out of the outer one last, by (staged outer zip, member, CRC, size): the arrays of one job
# are members of the same inner zip, and each would otherwise inflate it again and hold its own copy.
_INNER: dict[tuple[str, str, int, int], bytes] = {}


class _Layout(NamedTuple):
    """What a member's header says: its plane, its dtype, and how many samples a pixel has."""
    height: int
    width: int
    dtype: np.dtype
    colour: int          # samples that are the picture: 1 (grey) or 3 (RGB)
    extra: int           # samples after them: a PNG's alpha, a TIFF's extra samples

    def __str__(self) -> str:
        kind = "grey" if self.colour == 1 else f"{self.colour} colour samples"
        return f"{self.height} x {self.width} {self.dtype.name}, {kind}" + (" + alpha" if self.extra else "")


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, inner zip member or None) of `<zip url>` or `<zip url>::<inner zip member>`; the "::" is looked
    for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0:
        return url, None
    inner = url[i + 2:]
    if not inner or "::" in inner or any(ch in inner for ch in GLOB_CHARS):
        raise ValueError(f"expected <zip url> or <outer zip url>::<inner zip member>, got {url!r}: the part after "
                         "'::' names one zip inside the outer zip, and the images inside it are chosen by "
                         "params.glob, not by the url")
    return url[:i], inner


def _natural(key: Key) -> list[list[int | str]]:
    """Sort key under which digit runs compare as numbers: 9.tif before 10.tif."""
    return [[int(t) if t.isdigit() else t for t in re.split(r"(\d+)", part)] for part in key]


def _some(names: list[str]) -> str:
    """The first few of `names`, and how many there are when that is not all."""
    shown = ", ".join(repr(n) for n in names[:NAMES_MAX])
    return shown if len(names) <= NAMES_MAX else f"{shown}, ... ({len(names)} in all)"


def _offer(files: list[str]) -> str:
    """What a zip holds, folder by folder: file counts by extension and the first names. An error's reader
    chooses a glob from it, since no tool can list a zip that is reached only by staging the one around it."""
    folders: dict[str, list[str]] = {}
    for name in files:
        folder, _, base = name.rpartition("/")
        folders.setdefault(folder + "/" if folder else "(top level)", []).append(base)
    lines = []
    for folder, bases in sorted(folders.items()):
        counts: dict[str, int] = {}
        for base in bases:
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            counts[ext] = counts.get(ext, 0) + 1
        some = ", ".join(repr(b) for b in sorted(bases, key=lambda b: _natural((b,)))[:3])
        lines.append(f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(counts.items()))
                     + f" ({some}{', ...' if len(bases) > 3 else ''})")
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"it holds {len(files)} files:\n  " + "\n  ".join(lines[:OFFER_MAX] + more)


def _select(files: list[str], pattern: str, what: str, where: str) -> list[str]:
    """The zip's files that `pattern` names: a member name, or an fnmatch glob whose `*` also crosses `/`."""
    if any(ch in pattern for ch in GLOB_CHARS):
        matched = [n for n in files if fnmatchcase(n, pattern)]
    else:
        matched = [pattern] if pattern in files else []
    if not matched:
        hint = ""
        if any(n.lower().endswith(".zip") for n in files):
            hint = ("\nA zip inside this one is named in the url, <outer zip url>::<its member name>, and "
                    "params.glob then chooses among that zip's members")
        raise ValueError(f"{what} {pattern!r} matches no member of {where}; {_offer(files)}{hint}")
    return matched


def _by_key(members: list[str], rx: re.Pattern[str] | None, what: str) -> dict[Key, str]:
    """The members by their key: the capture groups of params.key matched against the whole base name, or the
    base name without its extension. A name the key does not match raises, and so do two members with one key."""
    out: dict[Key, str] = {}
    for name in members:
        base = name.rpartition("/")[2]
        if rx is None:
            key: Key = (base.rpartition(".")[0] or base,)
        else:
            m = rx.fullmatch(base)
            if m is None:
                raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of {what} "
                                 f"{name!r}; it is matched against the whole base name of every file")
            key = tuple(g or "" for g in m.groups())
        if key in out:
            raise ValueError(f"{what}s {out[key]!r} and {name!r} have the same key {key}; "
                             + ("params.key must tell the files of one array apart" if rx is not None else
                                "without params.key the key is the base name without its extension, so a glob "
                                "over several folders needs a key, or one array per folder"))
        out[key] = name
    return out


def _open_zip(url: str, io: IO) -> tuple[zipfile.ZipFile, str]:
    """The zip the url names, and what an error calls it. The outer zip is staged whole (once per job, cached);
    an inner zip is read out of it into memory, since a deflated member cannot be opened in place."""
    outer_url, inner = _split(url)
    path = io.fetch(outer_url)
    outer = zipfile.ZipFile(path)
    if inner is None:
        return outer, f"the zip {outer_url}"
    try:
        files = [n for n in outer.namelist() if not n.endswith("/")]
        if inner not in files:
            raise ValueError(f"the url's member {inner!r} is not in the zip {outer_url}; {_offer(files)}")
        info = outer.getinfo(inner)
        key = (str(path), inner, info.CRC, info.file_size)
        data = _INNER.get(key)
        if data is None:
            data = outer.read(info)            # zipfile checks the member's CRC32
            _INNER.clear()
            _INNER[key] = data
    finally:
        outer.close()
    try:
        return zipfile.ZipFile(BytesIO(data)), f"the zip {inner!r} inside {outer_url}"
    except zipfile.BadZipFile:
        raise ValueError(f"the url's member {inner!r} of {outer_url} is not a zip: its first bytes are "
                         f"{data[:8]!r}; {_offer(files)}") from None


def _png_layout(head: bytes, name: str) -> _Layout:
    """A PNG's layout from its IHDR: 8 or 16 bit, grey or RGB, with or without alpha. Palette and 1/2/4-bit files
    raise (the decoder turns a palette's indices into colours and rescales low bit depths to 0..255)."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name!r}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour not in PNG_SAMPLES or depth not in (8, 16):
        raise ValueError(f"{name!r}: a {depth}-bit {PNG_KINDS.get(colour, 'unknown')} PNG (colour type {colour}); "
                         "this snippet reads 8 or 16 bit grey and RGB PNGs, with or without alpha")
    return _Layout(height, width, np.dtype("uint8" if depth == 8 else "uint16"), *PNG_SAMPLES[colour])


def _tiff_layout(tif: tifffile.TiffFile, name: str) -> _Layout:
    """A TIFF's layout from the tags of its one page: grey (YX) or colour (YXS, or SYX stored as planes).
    Several pages, a palette, a volume and a sample format tifffile gives no dtype for raise and say what is there."""
    page = tif.pages[0]
    extra = len(page.extrasamples)
    colour = page.samplesperpixel - extra
    if len(tif.pages) != 1 or page.axes not in ("YX", "YXS", "SYX") or page.dtype is None \
            or page.photometric == tifffile.PHOTOMETRIC.PALETTE or colour not in (1, 3):
        raise ValueError(f"{name!r}: a TIFF of {len(tif.pages)} pages, the first with axes {page.axes!r} "
                         f"{tuple(page.shape)}, {page.samplesperpixel} samples a pixel ({extra} of them extra), "
                         f"photometric {page.photometric.name}, dtype {page.dtype}; this snippet reads one page a "
                         "member, grey or RGB, with or without extra samples, and no palette")
    return _Layout(int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype), colour, extra)


def _header(archive: zipfile.ZipFile, name: str) -> _Layout:
    """A member's layout from its header: a PNG's first bytes, a TIFF's tags. No pixel is decoded."""
    with archive.open(name) as fh:
        head = fh.read(PNG_HEAD)
        if head[:8] == PNG:
            return _png_layout(head, name)
        if head[:4] not in TIFF:
            raise ValueError(f"{name!r} is not a TIFF or PNG file: its first bytes are {head[:8]!r}; "
                             "params.glob should name the images only")
        data = head + fh.read()            # a TIFF's tags may follow its pixels, so the member is inflated
    with tifffile.TiffFile(BytesIO(data)) as tif:
        return _tiff_layout(tif, name)


def _samples(data: bytes, name: str, layout: _Layout) -> np.ndarray:
    """A member decoded as (samples, Y, X), checked against what its header said."""
    if data[:8] == PNG:
        a = np.asarray(imagecodecs.png_decode(data))
        a = a[None] if a.ndim == 2 else np.moveaxis(a, -1, 0)
    else:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            page = tif.pages[0]
            a = page.asarray()
            a = a[None] if page.axes == "YX" else np.moveaxis(a, -1, 0) if page.axes == "YXS" else a
    want = (layout.colour + layout.extra, layout.height, layout.width)
    if a.shape != want or a.dtype != layout.dtype:
        raise ValueError(f"{name!r} decoded to {a.dtype.name} {a.shape} (samples, y, x), not {layout.dtype.name} "
                         f"{want} as its header says (a PNG's tRNS transparency adds a sample the header does "
                         "not show)")
    return a


class _Stack:
    """The members as z planes of one array, each inflated and decoded when it is read."""

    access = "plane"       # one member is one plane: any region of it costs the member's inflate and decode
    voxel_size_nm = None   # these files state none: no resolution tags in the TIFFs, and a PNG has none to state

    def __init__(self, archive: zipfile.ZipFile, members: list[str], layouts: list[_Layout], mask: bool,
                 threshold: float | None):
        self._zip, self._members, self._layouts = archive, members, layouts
        self._mask, self._threshold = mask, threshold
        self._last: tuple[int, np.ndarray] | None = None       # the plane decoded last
        first = layouts[0]
        if mask:
            self.axes, self._plane_shape = "zyx", (first.height, first.width)
            self.dtype = np.dtype(bool) if threshold is not None else first.dtype
        else:
            self.axes = "zcyx" if first.colour > 1 else "zyx"
            self._plane_shape = ((first.colour,) if first.colour > 1 else ()) + (first.height, first.width)
            self.dtype = first.dtype
        self.shape = (len(members),) + self._plane_shape

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        self._zip.close()

    def _plane(self, k: int) -> np.ndarray:
        """Member k as the array presents it: (Y, X), or (C, Y, X) for a colour image."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name, layout = self._members[k], self._layouts[k]
        a = _samples(self._zip.read(name), name, layout)       # zipfile checks the member's CRC32
        if layout.extra:
            extra = a[layout.colour:]
            opaque = np.iinfo(a.dtype).max if a.dtype.kind in "iu" else 1
            if (extra != opaque).any():
                raise ValueError(f"{name!r}: its alpha (the {layout.extra} sample after the {layout.colour} colour "
                                 f"samples) is not {opaque} everywhere, it ranges {extra.min()} to {extra.max()}; "
                                 "this snippet drops an alpha that says nothing and does not read one that "
                                 "says something (a mask kept as transparency)")
            a = a[:layout.colour]
        if self._mask:
            a = a.max(axis=0)                                  # the object is where any colour sample is set
            if self._threshold is not None:
                a = a > self._threshold
        elif layout.colour == 1:
            a = a[0]
        a = np.ascontiguousarray(a)
        self._last = (k, a)
        return a

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(axis, slice(None)) for axis in self.axes[1:])
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel])[inner].copy()    # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[inner].shape, self.dtype)
        return np.stack(planes)


def _sizes(members: list[str], layouts: list[_Layout]) -> str:
    """The sizes among the members, each with its count and first names: what params.size chooses from."""
    by_size: dict[tuple[int, int], list[str]] = {}
    for name, layout in zip(members, layouts):
        by_size.setdefault((layout.height, layout.width), []).append(name.rpartition("/")[2])
    return "; ".join(f"[{h}, {w}]: {len(names)} ({_some(names[:3])}{', ...' if len(names) > 3 else ''})"
                     for (h, w), names in sorted(by_size.items()))


def _params(params: dict) -> tuple[str, re.Pattern[str] | None, str | None, tuple[int, int] | None, bool,
                                   float | None]:
    """The params, checked: (glob, key, partner, size, mask, threshold)."""
    glob, key, partner = (params.get(k) for k in ("glob", "key", "partner"))
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the member names of the zip the url "
                         f"names, e.g. 'folder/images/*.tif' (got {glob!r}). A glob that matches nothing raises "
                         "with the zip's folders, file counts and first names")
    for name, value in (("key", key), ("partner", partner)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} must be a non-empty string, got {value!r}")
    rx = None
    if key is not None:
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    size = params.get("size")
    if size is not None:
        if not isinstance(size, (list, tuple)) or len(size) != 2 \
                or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size):
            raise ValueError(f"params.size must be [height, width], two positive integers, got {size!r}")
        size = (size[0], size[1])
    mask, threshold = params.get("mask"), params.get("threshold")
    if mask is not None and not isinstance(mask, bool):
        raise ValueError(f"params.mask must be true or false, got {mask!r}")
    if threshold is not None:
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise ValueError(f"params.threshold must be a number, got {threshold!r}")
        if not mask:
            raise ValueError("params.threshold is for an array read with mask: true (a pixel is True where the "
                             "largest of its colour samples is above the threshold)")
    return glob, rx, partner, size, bool(mask), threshold


def open_array(src: Source, io: IO) -> Array:
    glob, rx, partner, size, mask, threshold = _params(src.params)
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, <outer zip url>::<inner zip member> or <zip url>, and chooses the "
                         f"images in that zip with params.glob; got {len(src.urls)} urls")
    archive, where = _open_zip(src.urls[0], io)
    try:
        files = [n for n in archive.namelist() if not n.endswith("/")]
        mine = _by_key(sorted(_select(files, glob, "params.glob", where)), rx, "member")
        if partner is not None:
            theirs = _by_key(sorted(_select(files, partner, "params.partner", where)), rx, "params.partner file")
            alone = [theirs[k] for k in sorted(set(theirs) - set(mine), key=_natural)]
            if alone:
                raise ValueError(f"{len(alone)} of the {len(theirs)} files params.partner {partner!r} names have "
                                 f"no member of this array with their key: {_some(alone)}; the array's "
                                 f"{len(mine)} members start {_some([mine[k] for k in sorted(mine, key=_natural)][:3])}. "
                                 "Keys are " + (f"the groups of params.key {rx.pattern!r}" if rx is not None else
                                                "base names without extension; params.key pairs names that differ"))
            mine = {k: mine[k] for k in theirs}      # every key of theirs is in mine, and there is at least one
        members = [mine[k] for k in sorted(mine, key=_natural)]
        layouts = [_header(archive, name) for name in members]         # headers only: no pixels are decoded here
        if size is not None:
            kept = [i for i, layout in enumerate(layouts) if (layout.height, layout.width) == size]
            if not kept:
                raise ValueError(f"params.size {list(size)} is the size of none of the {len(members)} members "
                                 f"params.glob {glob!r} names; their sizes [height, width]: {_sizes(members, layouts)}")
            members, layouts = [members[i] for i in kept], [layouts[i] for i in kept]

        def same(layout: _Layout) -> tuple:     # what the members of one array must share, as it presents them
            return (layout.height, layout.width, layout.dtype) + (() if mask else (layout.colour,))

        if len({(layout.height, layout.width) for layout in layouts}) > 1:
            raise ValueError(f"the {len(members)} members params.glob {glob!r} names differ in size, and an array "
                             "has one shape: bind one array per size with params.size [height, width], from "
                             + _sizes(members, layouts))
        if len({same(layout) for layout in layouts}) > 1:
            kinds: dict[str, list[str]] = {}
            for name, layout in zip(members, layouts):
                kinds.setdefault(str(layout), []).append(name.rpartition("/")[2])
            found = "; ".join(f"{len(names)} of {kind} ({_some(names[:3])}{', ...' if len(names) > 3 else ''})"
                              for kind, names in sorted(kinds.items()))
            raise ValueError(f"the {len(members)} members params.glob {glob!r} names are not of one dtype and "
                             f"number of colour samples: {found}. The members of one array are planes of one "
                             "kind: narrow the glob" + ("" if mask else ", or read masks with mask: true, which "
                                                        "gives one plane whatever a file's samples"))
        if mask and threshold is None and layouts[0].dtype.kind not in "biu":
            raise ValueError(f"{members[0]!r} is {layouts[0].dtype.name}: a label array is of an integer or boolean "
                             "type, so a mask of this dtype needs params.threshold")
        return _Stack(archive, members, layouts, mask, threshold)
    except BaseException:
        archive.close()
        raise
