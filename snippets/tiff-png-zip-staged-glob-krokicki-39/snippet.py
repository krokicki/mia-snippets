"""Single-plane grey images (TIFF or PNG, told apart by their first bytes) that are members of one zip, chosen by
glob and stacked along z, from a zip that is staged whole with `io.fetch(<zip url>)` and read from the local file.

The zip snippets that take globs expand them with `io.expand` and read each member through `io.open` / `io.fetch`
on the `<zip>::<member>` url. Both need the zip's central directory by range, and so the zip's size. A server
that answers HEAD without Content-Length (a Dataverse `/api/access/datafile/<id>`, a DSpace bitstream) fails
them all with NeedsFetch; only `io.fetch` of the zip itself works there. This snippet stages the zip that way
and expands the globs itself, against the staged zip's member names.

The planes are ordered by a key taken from each member's name, not by the name, so that two folders whose files
name the same field differently (`F4_02_1_100Z4_Bright Field_001.tif`, `F4_02_2_100Z4_RFP_001.tif`) give arrays
in the same order when they are bound with the same `key`. `partner` keeps only the members that have a file in
another folder of the zip (the images that have a mask), `exclude` only those that have none; a file of that
folder without a member here raises."""
import re
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PNG_HEAD = 29            # signature, IHDR length and type, and the 13 IHDR bytes
OFFER_MAX = 40           # folders listed in an error
NAMES_MAX = 8            # member names listed in an error
Key = tuple[str, ...]


def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob) of `<zip url>::<member>`; the "::" is looked for in the path, as the harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"expected <zip url>::<member or glob>, got {url!r}")
    return url[:i], url[i + 2:]


def _natural(key: Key) -> list[list[int | str]]:
    """Sort key under which digit runs compare as numbers: field 9 before field 10."""
    return [[int(t) if t.isdigit() else t for t in re.split(r"(\d+)", part)] for part in key]


def _some(names: list[str]) -> str:
    """The first few of `names`, and how many there are when that is not all."""
    shown = ", ".join(repr(n) for n in names[:NAMES_MAX])
    return shown if len(names) <= NAMES_MAX else f"{shown}, ... ({len(names)} in all)"


def _offer(files: list[str]) -> str:
    """What the zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for name in files:
        folder, _, base = name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"the zip holds {len(files)} files: " + "; ".join(lines[:OFFER_MAX] + more)


def _select(files: list[str], pattern: str, what: str) -> list[str]:
    """The zip's files that `pattern` names: a member name, or an fnmatch glob whose `*` also crosses `/`."""
    if any(ch in pattern for ch in GLOB_CHARS):
        matched = [n for n in files if fnmatchcase(n, pattern)]
    else:
        matched = [pattern] if pattern in files else []
    if not matched:
        raise ValueError(f"{what} {pattern!r} matches no member of the zip; {_offer(files)}")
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
                                "without params.key the key is the base name without its extension"))
        out[key] = name
    return out


def _bti_pixel_nm(description: str, shape: tuple[int, int]) -> tuple[float, float] | None:
    """(y, x) pixel size in nm from the BTIImageMetaData XML a BioTek Gen5 reader (Cytation) writes into the
    ImageDescription: the image's extent in whole microns over its extent in pixels. None when the description
    is anything else or is about another pixel grid."""
    if "<BTIImageMetaData" not in description:
        return None
    found: dict[str, float] = {}
    for tag in ("PixelHeight", "PixelWidth", "ImageHeightMicrons", "ImageWidthMicrons"):
        m = re.search(rf"<{tag}>\s*(\d+(?:\.\d+)?)\s*</{tag}>", description)
        if m is None:
            return None
        found[tag] = float(m.group(1))
    if (found["PixelHeight"], found["PixelWidth"]) != shape or not found["ImageHeightMicrons"] > 0 \
            or not found["ImageWidthMicrons"] > 0:
        return None
    return 1000 * found["ImageHeightMicrons"] / shape[0], 1000 * found["ImageWidthMicrons"] / shape[1]


def _tiff_layout(tif: tifffile.TiffFile, name: str) -> tuple[tuple[int, int], np.dtype]:
    """(shape, dtype) of a TIFF holding one grey plane; anything else raises and says what the file holds."""
    s = tif.series[0]
    axes = "".join(a for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX")
    if len(tif.series) != 1 or len(tif.pages) != 1 or axes != "YX":
        raise ValueError(f"{name!r}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with "
                         f"axes {s.axes!r} {tuple(s.shape)}; this snippet reads one grey (YX) plane per member")
    sizes = dict(zip(s.axes, s.shape))
    return (int(sizes["Y"]), int(sizes["X"])), np.dtype(s.dtype)


def _png_layout(head: bytes, name: str) -> tuple[tuple[int, int], np.dtype]:
    """(shape, dtype) of a PNG from its IHDR: 8 or 16 bit grey. Colour, alpha, palette and 1/2/4-bit files raise
    (the decoder turns a palette's indices into colours and rescales low bit depths to 0..255)."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name!r}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour != 0 or depth not in (8, 16):
        kind = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}.get(colour, "unknown")
        raise ValueError(f"{name!r}: a {depth}-bit {kind} PNG (colour type {colour}); this snippet reads 8 or "
                         "16 bit grey PNGs, one plane per member")
    return (height, width), np.dtype("uint8" if depth == 8 else "uint16")


class _Stack:
    """The members as z planes of one array (no z axis for a single member), each decoded when it is read."""

    access = "plane"       # one member is one plane: any region of it costs the member's inflate and decode

    def __init__(self, archive: zipfile.ZipFile, members: list[str], invert: bool):
        self._zip, self._members, self._invert = archive, members, invert
        self._last: tuple[int, np.ndarray] | None = None       # the plane decoded last
        pixels: set[tuple[float, float] | None] = set()
        for k, name in enumerate(members):                     # headers only: no pixels are decoded here
            shape, dtype, nm = self._header(name)
            if k == 0:
                self._plane_shape, self.dtype = shape, dtype
            elif shape != self._plane_shape or dtype != self.dtype:
                raise ValueError(f"{name!r} is {dtype.name} {shape}, not {self.dtype.name} {self._plane_shape} as "
                                 f"{members[0]!r}; the members of one array are planes of one grid and dtype")
            pixels.add(nm)
        if invert and self.dtype.kind != "b":
            raise ValueError(f"params.invert is for boolean (1-bit) masks; {members[0]!r} is {self.dtype.name}")
        self.axes = "zyx" if len(members) > 1 else "yx"
        self.shape = ((len(members),) if len(members) > 1 else ()) + self._plane_shape
        nm = pixels.pop() if len(pixels) == 1 else None        # only what every member states alike
        self.voxel_size_nm = None if nm is None else {"y": nm[0], "x": nm[1]}

    def __del__(self):          # the harness never closes arrays; the staged zip's handle goes with the array
        self._zip.close()

    def _header(self, name: str) -> tuple[tuple[int, int], np.dtype, tuple[float, float] | None]:
        """(shape, dtype, pixel size) of a member, from its header: a PNG's first bytes, a TIFF's tags."""
        with self._zip.open(name) as fh:
            head = fh.read(PNG_HEAD)
            if head[:8] == PNG:
                return *_png_layout(head, name), None
            if head[:4] not in TIFF:
                raise ValueError(f"{name!r} is not a TIFF or PNG file: its first bytes are {head[:8]!r}")
            data = head + fh.read()        # a TIFF's tags may follow its pixels, so the member is inflated
        with tifffile.TiffFile(BytesIO(data)) as tif:
            shape, dtype = _tiff_layout(tif, name)
            description = tif.pages[0].description
            return shape, dtype, _bti_pixel_nm(description, shape) if isinstance(description, str) else None

    def _plane(self, k: int) -> np.ndarray:
        """Member k decoded, as (Y, X) in the array's dtype."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name = self._members[k]
        data = self._zip.read(name)        # zipfile checks the member's CRC32
        if data[:8] == PNG:
            a = np.asarray(imagecodecs.png_decode(data))
        else:
            with tifffile.TiffFile(BytesIO(data)) as tif:
                a = tif.asarray(series=0).reshape(_tiff_layout(tif, name)[0])
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            raise ValueError(f"{name!r} decoded to {a.dtype.name} {a.shape}, not {self.dtype.name} "
                             f"{self._plane_shape} as its header says")
        if self._invert:
            a = np.logical_not(a)
        self._last = (k, a)
        return a

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0)[idx].copy()
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel])[idx].copy()    # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    key, partner, exclude, invert = (params.get(k) for k in ("key", "partner", "exclude", "invert"))
    for name, value in (("key", key), ("partner", partner), ("exclude", exclude)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} must be a non-empty string, got {value!r}")
    if invert is not None and not isinstance(invert, bool):
        raise ValueError(f"params.invert must be true or false, got {invert!r}")
    if partner is not None and exclude is not None:
        raise ValueError("params.partner and params.exclude are alternatives: an array holds the members that "
                         "have a file under partner, or those that have none under exclude")
    rx = None
    if key is not None:
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if not src.urls:
        raise ValueError("tiff-png-zip-staged-glob-krokicki-39 needs at least one <zip url>::<member or glob> url")
    parts = [_split(u) for u in src.urls]
    zip_urls = sorted({z for z, _ in parts})
    if len(zip_urls) != 1:
        raise ValueError(f"all urls of one array must be members of one zip, got {zip_urls}")
    archive = zipfile.ZipFile(io.fetch(zip_urls[0]))       # the whole zip, staged once per job and cached
    try:
        files = [n for n in archive.namelist() if not n.endswith("/")]
        named = sorted({n for _, pattern in parts for n in _select(files, pattern, "the url's member")})
        mine = _by_key(named, rx, "member")
        other = partner if partner is not None else exclude
        if other is not None:
            what = "params.partner" if partner is not None else "params.exclude"
            theirs = _by_key(sorted(_select(files, other, what)), rx, f"{what} file")
            alone = [theirs[k] for k in sorted(set(theirs) - set(mine), key=_natural)]
            if alone:
                raise ValueError(f"{len(alone)} of the {len(theirs)} files {what} {other!r} names have no member "
                                 f"of this array with their key: {_some(alone)}; the array's {len(mine)} members "
                                 f"start {_some([mine[k] for k in sorted(mine, key=_natural)][:3])}. Keys are "
                                 + (f"the groups of params.key {key!r}" if key is not None else
                                    "base names without extension; params.key pairs names that differ"))
            keep = set(theirs) if partner is not None else set(mine) - set(theirs)
            if not keep:
                raise ValueError(f"{what} {other!r} leaves none of the array's {len(mine)} members")
            mine = {k: mine[k] for k in keep}
        return _Stack(archive, [mine[k] for k in sorted(mine, key=_natural)], bool(invert))
    except BaseException:
        archive.close()
        raise
