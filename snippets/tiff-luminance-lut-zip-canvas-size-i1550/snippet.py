"""Single-plane TIFFs chosen by glob from the members of a zip, one image per z plane, where the files are not of
one kind and not of one size: 8-bit grey, 16-bit grey and palette files (PhotometricInterpretation 3), as ImageJ
saves an 8-bit image that is shown in a LUT.

A palette file's stored indices are returned as they are. The colormap is never applied; it only decides whether
the file is read:

- without `palette`, a palette file is read when the luminance its colormap shows never falls as the index rises,
  and rises from the first entry to the last: a larger index is then never shown darker, so the indices are the
  intensities and the colormap is a display LUT. That holds for a ramp of one hue and for a grey ramp, where no
  channel falls, and for the perceptual LUTs (inferno, plasma, viridis, magma), where single channels fall;
- `palette: intensities` reads a palette file whatever its colormap: the binding says the array is an intensity
  image saved while shown in a display LUT whose luminance does not rise all the way;
- `palette: ids` reads a palette file whatever its colormap: the binding says the stored values are label values,
  0 the background, and a LUT of many colours or an inverting one is how a mask is shown.

An array has one shape. Without `size` every plane is a canvas (the largest height, the largest width): an image's
pixels sit unchanged in the centre of its plane and the rest of the plane is 0. With `size` the array holds the
files of exactly that height and width and nothing is added. Nothing is cropped, resampled or rescaled: an 8-bit
file in a uint16 array keeps its values 0..255.

Each url names one zip; `params.glob` picks the images inside it and a key taken from each member's name
(`params.key`) orders the planes. Open reads every matched file's header, so it knows every file's kind and size:
the files it does not read are all named in one error, with the kinds, sizes and colormaps of the whole set. That
reads every matched member, a request each by range, so a zip that comes whole in no more requests than that is
taken whole (`io.fetch`). No pixel is decoded at open.
"""
import re
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
MINISBLACK, PALETTE = 1, 3                                  # TIFF PhotometricInterpretation
DTYPES = ("uint8", "uint16")                                # of an array, and of the files it reads
HEAD = 1 << 16              # bytes of a member tried first for its tags: they lead the file as ImageJ lays it out
BLOCK = 1 << 20             # what a range read of a small part of a member costs at least: `io` reads 1 MiB blocks
PIECE = 8 * BLOCK           # `io.fetch` takes a file in pieces of 8 MiB, one request each (SPEC §0)
OFFER_MAX = 40              # folders listed in an error
NAMED_MAX = 20              # files, and colormaps, named in a list of an error
LEVEL = 1e-9                # a difference of luminance (0..1) below this is none: two entries equally bright
PALETTES = ("intensities", "ids")                           # params.palette
Key = tuple[str, ...]


def _luminance(cm: np.ndarray) -> np.ndarray:
    """The relative luminance (CIE Y, 0..1) of each entry of a colormap of 16-bit sRGB (r, g, b) rows: what
    lightness is a rising function of."""
    c = cm / 65535.0
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _lut(colormap: np.ndarray | None) -> tuple[bool, str]:
    """Whether a palette's colormap is a rising display LUT, and what the colormap is, in words. It is one when
    the luminance of its entries never falls as the index rises and the last entry's is above the first's: a
    larger index is then never shown darker. A colormap in which no channel falls and one rises is one. The
    entries are 16-bit."""
    if colormap is None:
        return False, "no colormap"
    cm = np.asarray(colormap).astype(np.int64)
    if cm.ndim != 2 or cm.shape[0] != 3 or cm.shape[1] < 2:
        return False, f"a colormap of shape {cm.shape}"
    n = cm.shape[1]
    entries = [str(tuple(int(v) for v in cm[:, i])) for i in (*range(min(3, n - 1)), n - 1)]
    said = []
    for name, ch in zip(("red", "green", "blue"), cm):
        down = np.flatnonzero(np.diff(ch) < 0)
        if len(down):
            i = int(down[0])
            said.append(f"{name} falls at {len(down)} of the {n - 1} steps (first from {int(ch[i])} at index {i} to "
                        f"{int(ch[i + 1])} at index {i + 1})")
        elif ch[-1] > ch[0]:
            said.append(f"{name} rises from {int(ch[0])} to {int(ch[-1])} and never falls")
        else:
            said.append(f"{name} stays {int(ch[0])}")
    lum = _luminance(cm)
    down = np.flatnonzero(np.diff(lum) < -LEVEL)
    rising = not len(down) and lum[-1] - lum[0] > LEVEL
    if len(down):
        i = int(down[0])
        said.append(f"the luminance falls at {len(down)} of the {n - 1} steps (first from {lum[i]:.4f} at index {i} "
                    f"to {lum[i + 1]:.4f} at index {i + 1}; it is {lum[0]:.4f} at the first entry and {lum[-1]:.4f} "
                    "at the last)")
    elif rising:
        said.append(f"the luminance rises from {lum[0]:.4f} to {lum[-1]:.4f} and never falls")
    else:
        said.append(f"the luminance stays {lum[0]:.4f}")
    return rising, (f"{n} entries (r, g, b) of 16 bits, the first {', '.join(entries[:-1])}, the last "
                    f"{entries[-1]}: {'; '.join(said)}")


class _Head(NamedTuple):
    """What a file's header says. `problem` is why this snippet does not read the file, else None."""
    height: int
    width: int
    dtype: np.dtype | None      # None for a file that is not read
    kind: str                   # 'uint16 grey', 'uint8 palette', ...
    lut: str | None             # a palette file's colormap, in words
    problem: str | None


def _examine(data: bytes, stored: bool, picture: bool, head: bool = False) -> _Head | None:
    """The header of one member, from the member or (`head`) from its first bytes; None when those do not hold it.
    A file this snippet does not read is returned with its `problem`, not raised: open names every such file at
    once. Of a `picture` (params.pictures) only the height and width are wanted, whatever its samples are."""
    if data[:4] not in TIFF:
        return _Head(0, 0, None, "no TIFF", None, f"not a TIFF: its first bytes are {data[:8]!r}; params.glob must "
                     "match the images only")
    try:
        if head:    # the first page's tags alone: ImageJ's series would be checked against the length of the file
            if _more_pages(data):
                return None
            with tifffile.TiffFile(BytesIO(data), is_imagej=False) as tif:
                if "images=" in (tif.pages[0].description or ""):   # an ImageJ stack has one page for all its images
                    return None
                found = _look(tif, stored, picture)
                # tifffile leaves out a tag whose value lies past these bytes: a palette without its colormap
                return None if found.lut == "no colormap" else found
        with tifffile.TiffFile(BytesIO(data)) as tif:
            return _look(tif, stored, picture)
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        return None if head else _Head(0, 0, None, "no TIFF", None,
                                       f"starts like a TIFF but cannot be read as one: {e}")
    except Exception:       # tags or their values past the head: the whole member says what it is
        if head:
            return None
        raise


def _more_pages(head: bytes) -> bool:
    """Whether the first IFD of a TIFF names another after it, or does not end within these first bytes."""
    bo = "<" if head[:2] == b"II" else ">"
    try:
        if head[2:4] in (b"*\x00", b"\x00*"):       # classic: 4-byte offsets, 12-byte entries
            (at,) = struct.unpack(bo + "I", head[4:8])
            (n,) = struct.unpack(bo + "H", head[at:at + 2])
            (nxt,) = struct.unpack(bo + "I", head[at + 2 + 12 * n:at + 6 + 12 * n])
        else:                                       # BigTIFF: 8-byte offsets, 20-byte entries
            (at,) = struct.unpack(bo + "Q", head[8:16])
            (n,) = struct.unpack(bo + "Q", head[at:at + 8])
            (nxt,) = struct.unpack(bo + "Q", head[at + 8 + 20 * n:at + 16 + 20 * n])
    except struct.error:
        return True
    return nxt != 0


def _look(tif: tifffile.TiffFile, stored: bool, picture: bool) -> _Head:
    """What an opened TIFF is to this snippet. `stored`: the binding says what a palette file's indices are
    (params.palette), so the colormap does not decide."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        return _Head(0, 0, None, "no TIFF", None, "starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    if picture:
        return _Head(int(page.imagelength), int(page.imagewidth), None, "picture", None, None)
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, photometric = np.dtype(series.dtype), int(page.photometric)
    if (len(tif.pages) != 1 or len(tif.series) != 1 or axes != "YX" or dtype.name not in DTYPES
            or photometric not in (MINISBLACK, PALETTE)):
        return _Head(0, 0, None, "another TIFF", None,
                     f"a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes "
                     f"{series.axes!r} {tuple(series.shape)}, {dtype.name} samples, photometric "
                     f"{page.photometric!r}; this snippet reads one plane of one sample per pixel (YX) per "
                     "file, of 8 or 16 unsigned bits, grey (MINISBLACK) or palette: no stack, no RGB, no "
                     "inverted grey (MINISWHITE)")
    sizes = dict(zip(series.axes, series.shape))
    h, w = int(sizes["Y"]), int(sizes["X"])
    if photometric == MINISBLACK:   # a ColorMap beside MINISBLACK is ImageJ's display LUT; it is not looked at
        return _Head(h, w, dtype, f"{dtype.name} grey", None, None)
    rising, lut = _lut(page.colormap)
    problem = None if stored or rising else (
        "a palette TIFF whose colormap does not show a larger index brighter all the way, so its indices are not "
        f"known to be intensities; colormap: {lut}")
    return _Head(h, w, dtype, f"{dtype.name} palette", lut, problem)


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # read by range; the staged file when the zip was fetched before
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        self.size = self._fh.seek(0, 2)         # of the zip, in bytes

    def whole(self, io: IO) -> None:
        """Take the zip whole: one download in large pieces, staged once and kept for the jobs that follow, where
        range reads are a request for every member."""
        self._fh = open(io.fetch(self.url), "rb")
        self.zf = ZipFile(self._fh)


class _File:
    """One image: its zip, its member, the name errors call it by and, once open has read it, its header."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.head = _Head(0, 0, None, "not looked at", None, None)

    def data(self) -> bytes:
        """The member, inflated and CRC-checked by `zipfile`."""
        return self.zip.zf.read(self.info)      # raises for an encrypted member

    def look(self, stored: bool, picture: bool) -> None:
        """Read the header. A member that lies within one block of the zip is read whole: by range that is the
        request its first bytes cost. Of a longer one the TIFF's tags are looked for in the first 64 KiB, and
        where they are not all there (they may follow the pixels, a stack has more pages) it is read, and
        inflated, whole."""
        if self.info.compress_size <= BLOCK:
            self.head = _examine(self.data(), stored, picture)
            return
        with self.zip.zf.open(self.info) as member:
            first = member.read(HEAD)
        found = _examine(first, stored, picture, head=True) if len(first) == HEAD and first[:4] in TIFF else None
        self.head = found or _examine(first if len(first) < HEAD else self.data(), stored, picture)

    def pixels(self) -> np.ndarray:
        """The image decoded whole, (height, width), uint8 or uint16: grey values, or a palette file's indices."""
        with tifffile.TiffFile(BytesIO(self.data())) as tif:
            img = np.asarray(tif.asarray(series=0))     # tifffile applies no colormap: a palette's stored indices
        h, w, dtype = self.head[:3]
        if img.size != h * w or img.dtype != dtype:
            raise ValueError(f"{self.name}: decoded as {img.dtype} {img.shape}, not the {dtype} ({h}, {w}) its "
                             "header gave at open")
        return img.reshape(h, w)


def _sizes(files: list[_File]) -> str:
    """The sizes of the files that are read, each with its count and its first file, as params.size takes them."""
    sizes: dict[tuple[int, int], list[_File]] = {}
    for f in files:
        if f.head.dtype is not None:
            sizes.setdefault(f.head[:2], []).append(f)
    return "; ".join(f"[{h}, {w}]: {len(fs)} file{'s' * (len(fs) > 1)}, the first {fs[0].info.filename}"
                     for (h, w), fs in sorted(sizes.items()))


def _census(files: list[_File]) -> str:
    """The files by kind and by size, and the palette files by colormap, each with its count and its first file."""
    kinds: dict[str, int] = {}
    luts: dict[str, list[_File]] = {}
    for f in files:
        kinds[f.head.kind] = kinds.get(f.head.kind, 0) + 1
        if f.head.lut is not None:
            luts.setdefault(f.head.lut, []).append(f)
    said = f"{len(files)} files: " + ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items()))
    if any(f.head.dtype is not None for f in files):
        said += f"; their sizes [height, width]: {_sizes(files)}"
    if luts:
        each = [f"[{len(fs)} file{'s' * (len(fs) > 1)}, the first {fs[0].info.filename}] {lut}"
                for lut, fs in luts.items()]
        more = [f"... ({len(each)} colormaps in all)"] if len(each) > NAMED_MAX else []
        said += f"; the colormaps of the palette files, {len(each)} distinct: " + " | ".join(each[:NAMED_MAX] + more)
    return said


class _Canvas:
    axes = "zyx"                # z is there for one image too
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that image
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], canvas: tuple[int, int], dtype: np.dtype, kinds: str):
        self._files = files                             # one per z plane
        self._canvas = canvas                           # the files' own size where params.size chose them
        self.shape = (len(files), *canvas)
        self.dtype = dtype
        self.kinds = kinds                              # what the matched files are, in words, as open found them
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k, decoded whole, in the centre of a canvas of zeros (the whole plane where the canvas is
        the image's size)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        img = self._files[k].pixels()
        (h, w), (H, W) = img.shape, self._canvas
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = img           # an 8-bit file's values, unchanged, in the array's dtype
        self._last = (k, plane)
        return plane


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more)


def _some(names: list[str]) -> str:
    """The first names of a list, and how many there are when not all are shown."""
    return ", ".join(names[:NAMED_MAX]) + (f", ... ({len(names)} in all)" if len(names) > NAMED_MAX else "")


def _match(zips: list[_Zip], glob: str, param: str, key: str | None, rx: re.Pattern[str] | None) -> dict[Key, _File]:
    """The members `glob` (the value of `param`) matches in every zip, by key."""
    by_key: dict[Key, _File] = {}
    for z in zips:
        infos = [i for i in z.zf.infolist() if not i.is_dir()]
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {z.url} matches {param} {glob!r}; {_offer(infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    raise ValueError(f"params.key {key!r} does not match the base name {base!r} of {file.name}; "
                                     "it is matched against the whole base name of every file, extension included")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension, so "
                                    f"{param} must not take in two folders that name a file alike"))
            by_key[k] = file
    return by_key


def open_array(src: Source, io: IO) -> Array:
    glob, key, palette, pictures, size = (src.params.get(k) for k in ("glob", "key", "palette", "pictures", "size"))
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'train/images/*.tif', got {glob!r}")
    if palette is not None and palette not in PALETTES:
        raise ValueError(f"params.palette must be one of {', '.join(repr(p) for p in PALETTES)} or left out, got "
                         f"{palette!r}. Left out, a palette file is read when the luminance of its colormap never "
                         "falls as the index rises; 'intensities' says the array is an intensity image saved in a "
                         "display LUT and 'ids' that it is label values, and either reads a palette file's stored "
                         "indices whatever its colormap")
    if pictures is not None and (not isinstance(pictures, str) or not pictures):
        raise ValueError(f"params.pictures must be the member name pattern of the images these masks belong to, "
                         f"such as 'train/images/*.tif', got {pictures!r}")
    if size is not None and not (isinstance(size, (list, tuple)) and len(size) == 2
                                 and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width] in pixels, such as [500, 500], got {size!r}; the "
                         "array is then the matched files of exactly that size. Left out, every file is a plane of "
                         "a canvas of the largest height and width")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    zips = []
    for url in src.urls:
        if "::" in url:
            raise ValueError(f"{url}: a url names the zip that holds the images, with no '::' part; the pattern for "
                             "the images inside it goes in params.glob")
        try:
            zips.append(_Zip(url, io))
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
    by_key = _match(zips, glob, "params.glob", key, rx)
    files = [by_key[k] for k in sorted(by_key, key=_natural)]
    partners: dict[Key, _File] = {}
    if pictures is not None:
        partners = _match(zips, pictures, "params.pictures", key, rx)
        alone = [by_key[k].info.filename for k in sorted(by_key.keys() - partners.keys(), key=_natural)]
        unused = [partners[k].info.filename for k in sorted(partners.keys() - by_key.keys(), key=_natural)]
        if alone or unused:
            raise ValueError(f"params.glob {glob!r} and params.pictures {pictures!r} do not match the same keys"
                             + (f"; {len(alone)} files without a picture: {_some(alone)}" if alone else "")
                             + (f"; {len(unused)} pictures without a file: {_some(unused)}" if unused else "")
                             + ". A file's key is " + ("what params.key captures from its base name" if rx else
                                                       "its base name without the extension (give params.key "
                                                       "when the two folders name an image differently)"))
    # Every header is read: by range that is a request for each member, of a block of the zip or of the member
    # when it is smaller. A zip is taken whole, in pieces, when that is no more requests (a host that limits
    # requests, as Zenodo does, answers few a minute), or when the blocks are half of it or more.
    looked = files + list(partners.values())
    for z in zips:
        mine = [f for f in looked if f.zip is z]
        if -(-z.size // PIECE) <= len(mine) or 2 * sum(min(f.info.compress_size, BLOCK) for f in mine) >= z.size:
            z.whole(io)
    # in the order the members lie in their zip: a range-read zip is then read front to back
    for f in sorted(looked, key=lambda f: (zips.index(f.zip), f.info.header_offset)):
        f.look(palette is not None, f not in files)
    refused: dict[str, list[str]] = {}      # each reason once, with the files it holds for
    for f in looked:
        if f.head.problem is not None:
            refused.setdefault(f.head.problem, []).append(f.info.filename if len(zips) == 1 else f.name)
    if refused:
        hint = ""
        if any(f.head.problem is not None and f.head.lut is not None for f in looked):
            hint = (" Without params.palette a palette file is read only when the luminance of its colormap never "
                    "falls as the index rises and rises from the first entry to the last. Where these files are "
                    "label masks whose stored indices are the label values (0 the background), say so with "
                    "params.palette 'ids'; where they are intensity images saved while shown in a display LUT "
                    "(the file's ImageJ metadata or the record says the samples are intensities), say so with "
                    "params.palette 'intensities'. Either reads them whatever their colormap, and no colormap is "
                    "ever applied.")
        raise ValueError(f"{sum(len(names) for names in refused.values())} of the {len(looked)} files"
                         + (f" of {zips[0].url}" if len(zips) == 1 else "") + " are not read. "
                         + " ".join(f"[{len(names)}: {_some(names)}] {problem}." for problem, names in refused.items())
                         + f"{hint} The files params.glob {glob!r} matches: {_census(files)}")
    apart = [f"{by_key[k].name} is {by_key[k].head.height}x{by_key[k].head.width} and {p.name} "
             f"{p.head.height}x{p.head.width}" for k, p in sorted(partners.items(), key=lambda kp: _natural(kp[0]))
             if by_key[k].head[:2] != p.head[:2]]
    if apart:
        raise ValueError(f"{len(apart)} of the {len(files)} files params.glob {glob!r} matches are not of the height "
                         "and width of their picture, so they do not lie on their picture's grid (height x width): "
                         f"{_some(apart)}")
    kinds = _census(files)
    if size is not None:
        files = [f for f in files if f.head[:2] == tuple(size)]
        if not files:
            raise ValueError(f"no file params.glob {glob!r} matches is of params.size {list(size)} [height, width]. "
                             f"The files it matches: {kinds}")
        canvas = (int(size[0]), int(size[1]))
    else:
        canvas = (max(f.head.height for f in files), max(f.head.width for f in files))
    dtype = max((f.head.dtype for f in files), key=lambda d: d.itemsize)
    return _Canvas(files, canvas, np.dtype(dtype), kinds)
