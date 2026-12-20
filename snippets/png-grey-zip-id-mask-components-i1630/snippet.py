"""Grey PNGs of one height and width, 8 and 16 bits mixed, chosen by glob from the members of a zip, one file per
z plane (zyx); and id masks among them read as one instance id per connected component.

Every file is a grey PNG (colour type 0) of 8 or 16 bits, and open reads every file's header (29 bytes), so the
array is what the files are: uint8 where every file has 8 bits, uint16 where one has 16, values unchanged.

- `components: true` is for id masks whose stored values are not one id per object: 8-bit files that hold more
  objects than they have values, so that one value covers several objects. Each plane is then one id per
  4-connected component of one stored nonzero value, 1..n in the order of each component's first pixel (row, then
  column), and 0 stays 0. Ids are per plane, as the stored ones are per file. Objects that touch and share a value
  stay one component: the files do not tell them apart.
- `values` lists every value the files store, and a file that holds another raises when it is read, so a binary
  mask is known to hold its two values and nothing else. `values: []` makes open decode every file and list their
  values, and how many 4-connected components the values lie in, which says whether `components` is needed.
- `pictures` names the pictures the masks were drawn on: open fails unless both have the same keys, and a mask
  that is not of its picture's height and width raises when it is read.

Each url names one zip; `params.glob` picks the files inside it. The planes are ordered by a key taken from each
member's name (`params.key`; by default the base name without its extension), digit runs comparing as numbers, so
arrays bound with this snippet over folders of the same file names pair plane for plane. No pixel is decoded at
open (but with `values: []`); `read` inflates and decodes the files it needs and returns the region asked for.
"""
import re
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
OFFER_MAX = 40              # folders, names or values listed in an error
LISTED_MAX = 16             # values that `values: []` lists one by one: a mask of classes has no more
Key = tuple[str, ...]
Header = tuple[int, int, int]   # height, width, bits a sample


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the PNGs, and "
                             "params.glob the files inside it") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]


class _File:
    """One PNG: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self._header: Header | None = None

    def header(self, grey: bool = True) -> Header:
        """(height, width, bits) from the file's first 29 bytes, read once; `grey`: a file that is not a grey PNG
        of 8 or 16 bits raises."""
        if self._header is None:
            with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
                self._header = _png_header(member.read(PNG_HEAD), self.name, grey)
        return self._header

    def pixels(self) -> np.ndarray:
        """The file decoded whole: (height, width) of uint8 or uint16, as its header says."""
        data = self.zip.zf.read(self.info)      # zipfile inflates the member and checks its CRC
        h, w, bits = _png_header(data[:PNG_HEAD], self.name, True)
        img = np.asarray(imagecodecs.png_decode(data))
        # a file that names a transparent colour (tRNS) decodes with one sample more than its header says
        if img.shape != (h, w) or img.dtype != (np.uint8 if bits == 8 else np.uint16):
            raise ValueError(f"{self.name}: a grey PNG of {h}x{w}, {bits} bits, decoded as {img.dtype} "
                             f"{img.shape}; a grey PNG with a transparent colour is not read")
        return img


def _png_header(head: bytes, name: str, grey: bool) -> Header:
    """A PNG's IHDR. With `grey`, only grey of 8 or 16 bits passes: palette, colour, grey with alpha and 1/2/4-bit
    files raise (the decoder turns a palette's indices into colours and rescales low bit depths)."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG: its first bytes are {head[:8]!r}. Anchor params.glob at the folder "
                         "of the PNGs: a bare '*.png' also matches macOS sidecars such as '__MACOSX/masks/._a.png'")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if grey and not (colour == 0 and bits in (8, 16)):
        raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         "sample; this snippet reads grey PNGs (colour type 0) of 8 or 16 bits, one plane a file")
    return height, width, bits


def _components(img: np.ndarray) -> tuple[np.ndarray, int]:
    """An id per 4-connected component of one nonzero value of `img` (two pixels are joined when they share an
    edge and hold the same value), 0 where it is 0, and the number of components. Ids are 1..n in the order of
    each component's first pixel: row first, then column."""
    mask = img != 0
    count = int(np.count_nonzero(mask))
    node = np.full(img.shape, -1, np.int64)
    node[mask] = np.arange(count)                   # the pixels that hold a value, numbered row by row
    first: list[np.ndarray] = []
    second: list[np.ndarray] = []
    for a, b in (((slice(0, -1), slice(None)), (slice(1, None), slice(None))),      # a pixel and the one below
                 ((slice(None), slice(0, -1)), (slice(None), slice(1, None)))):     # a pixel and the one to its right
        same = mask[a] & (img[a] == img[b])
        first.append(node[a][same])
        second.append(node[b][same])
    left, right = np.concatenate(first), np.concatenate(second)
    parent = np.arange(count)                       # union-find: each tree's root is its first pixel
    while True:
        pa, pb = parent[left], parent[right]
        apart = pa != pb
        if not apart.any():
            break
        left, right, pa, pb = left[apart], right[apart], pa[apart], pb[apart]
        np.minimum.at(parent, np.maximum(pa, pb), np.minimum(pa, pb))       # the higher root joins the lower
        while True:                                 # every pixel points at its root again
            up = parent[parent]
            if np.array_equal(up, parent):
                break
            parent = up
    roots, ids = np.unique(parent, return_inverse=True)
    out = np.zeros(img.shape, np.int64)
    out[mask] = ids.reshape(-1) + 1
    return out, int(roots.size)


def _tally(img: np.ndarray) -> dict[int, int]:
    """The values a grey image stores and the number of pixels of each."""
    if img.dtype == np.uint8:
        counts = np.bincount(img.ravel(), minlength=256)
        return {int(v): int(counts[v]) for v in np.flatnonzero(counts)}
    return {int(v): int(n) for v, n in zip(*np.unique(img, return_counts=True))}


def _some(items: list, limit: int = OFFER_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Planes:
    axes = "zyx"                # z is there for one file too
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that file
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], size: tuple[int, int], bits: int, values: list[int] | None,
                 components: bool, pictures: list[_File] | None):
        self._files, self._pictures = files, pictures       # one per z plane
        self._values, self._components = values, components
        self.shape = (len(files), *size)
        if components:
            # a plane holds at most a component on every other pixel, so its ids fit uint16 up to 131,070 pixels
            self.dtype = np.dtype("uint16" if (size[0] * size[1] + 1) // 2 <= 65535 else "uint32")
        else:
            self.dtype = np.dtype("uint8" if bits == 8 else "uint16")
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (i.ravel() for i in index)
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            out[i] = self._plane(k)[_run(rows)][:, _run(cols)]      # decoded whole: a PNG is one deflate stream
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _plane(self, k: int) -> np.ndarray:
        """Plane k decoded whole and checked, as the array presents it."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img = file.pixels()
        h, w = img.shape
        if (h, w, img.dtype.itemsize * 8) != file.header():
            raise ValueError(f"{file.name} decodes as {h}x{w} of {img.dtype.itemsize * 8} bits and its header said "
                             f"{file.header()} (height, width, bits) at open: the file changed since open")
        if self._pictures is not None:
            picture = self._pictures[k]
            ph, pw, _ = picture.header(grey=False)
            if (ph, pw) != (h, w):
                raise ValueError(f"{file.name} is {h}x{w} (height x width) and its picture {picture.name} is "
                                 f"{ph}x{pw}: the files do not say how a mask of another size lies on its picture")
        if self._values is not None:
            found = _tally(img)
            other = sorted(set(found) - set(self._values))
            if other:
                raise ValueError(
                    f"{file.name} stores {_some([f'{v} ({n} pixels)' for v, n in found.items()])}, and "
                    f"{_some(other)} is not in params.values {self._values}. List every value the files store; "
                    "params.values [] lists the values of every file")
        if self._components:
            img = _components(img)[0]
        img = img.astype(self.dtype, copy=False)
        self._last = (k, img)
        return img


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (roi_1_2_5 before roi_16_0_6), and before other text."""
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
    return f"it holds {len(infos)} files: " + _some(lines, sep="; ")


def _keyed(zips: list[_Zip], glob: str, rx: re.Pattern | None, param: str) -> dict[Key, _File]:
    """The files a glob chooses in the zips, by key; no match, a name the key does not fit and two files of one
    key raise."""
    by_key: dict[Key, _File] = {}
    for z in zips:
        matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {z.url} matches params.{param} {glob!r}; {_offer(z.infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    names = [i.filename.rpartition("/")[2] for i in matched]
                    raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of "
                                     f"{file.name}; it is matched against the whole base name of every file, "
                                     f"extension included. params.{param} matches: {_some(names, 12)}")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    return by_key


def _survey(files: list[_File]) -> str:
    """Every file decoded: the values they store, with the files and pixels that hold each, and how the nonzero
    values of a file lie in 4-connected components."""
    held: dict[int, list[str]] = {}
    pixels: dict[int, int] = {}
    split: list[tuple[int, int, str]] = []      # files where a value lies in several components
    most_values = most_parts = 0
    for f in files:
        img = f.pixels()
        found = _tally(img)
        for v, n in found.items():
            held.setdefault(v, []).append(f.info.filename)
            pixels[v] = pixels.get(v, 0) + n
        ids, parts = len(found) - (0 in found), _components(img)[1]
        most_values, most_parts = max(most_values, ids), max(most_parts, parts)
        if parts > ids:
            split.append((parts - ids, ids, f.info.filename))
    if len(held) > LISTED_MAX:
        text = (f"the {len(files)} files store {len(held)} different values, {min(held)}..{max(held)}: more than "
                "the classes of a mask, so they are ids or intensities, and params.values is not for them (leave it "
                "out). ")
    else:
        lines = [f"{v} in {len(held[v])} files, {pixels[v]} pixels"
                 + (f" ({_some(held[v], 3)})" if len(held[v]) < len(files) else "") for v in sorted(held)]
        text = (f"the {len(files)} files store these values: " + "; ".join(lines)
                + f". params.values lists every one of them: {sorted(held)}. ")
    text += (f"A file holds at most {most_values} nonzero values and at most {most_parts} 4-connected components of "
             "one value; ")
    if not split:
        return text + "in every file each nonzero value is one component, as instance ids are"
    extra, ids, name = max(split)
    return text + (f"in {len(split)} files a nonzero value lies in several components (most in {name}: {ids} values "
                   f"in {ids + extra} components). Two or three values in many components each are classes; many "
                   "values, some of them in several components, are ids used for more than one object, and "
                   "params.components: true gives every component its own id")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, key, values, pictures = (p.get(k) for k in ("glob", "key", "values", "pictures"))
    components = p.get("components", False)
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the PNGs, and params.glob the files inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the PNGs (at most one '::'); the pattern "
                             "for the files inside it goes in params.glob")
    if not isinstance(components, bool):
        raise ValueError(f"params.components must be true or false (the default: the stored values), got "
                         f"{components!r}")
    if values is not None and not (isinstance(values, list) and len(set(values)) == len(values) and all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 65536 for v in values)):
        raise ValueError(f"params.values must be a list of different whole numbers from 0 to 65535, got {values!r}")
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
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    zips = [_Zip(url, io) for url in urls]
    for name, given in (("glob", glob), ("pictures", pictures)):
        if (given is not None or name == "glob") and (not isinstance(given, str) or not given):
            offer = "; ".join(f"{z.url}: {_offer(z.infos)}" for z in zips)
            raise ValueError(f"params.{name} must be a member name pattern such as 'masks/*.png', got {given!r}. "
                             f"{offer}")
    by_key = _keyed(zips, glob, rx, "glob")
    order = sorted(by_key, key=_natural)
    files = [by_key[k] for k in order]
    partners = None
    if pictures is not None:
        theirs = _keyed(zips, pictures, rx, "pictures")
        lone = [by_key[k].info.filename for k in order if k not in theirs]
        bare = [theirs[k].info.filename for k in sorted(theirs, key=_natural) if k not in by_key]
        if lone or bare:
            raise ValueError(
                f"params.glob chooses {len(files)} masks and params.pictures {len(theirs)} pictures, and their keys "
                f"differ: {len(lone)} masks have no picture" + (f" ({_some(lone, 5)})" if lone else "")
                + f", {len(bare)} pictures have no mask" + (f" ({_some(bare, 5)})" if bare else "")
                + ". Both globs must choose the same images, and params.key hold what a mask and its picture share")
        partners = [theirs[k] for k in order]
    # every file's header, in the order the files lie in their zip: a range-read zip is then read front to back
    by_size: dict[tuple[int, int], list[str]] = {}
    bits = 8
    for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset)):
        h, w, b = f.header()
        by_size.setdefault((h, w), []).append(f.info.filename)
        bits = max(bits, b)
    if len(by_size) > 1:
        sizes = [f"{h}x{w} in {len(names)} files (e.g. {names[0]})" for (h, w), names in sorted(by_size.items())]
        raise ValueError(f"params.glob {glob!r} chooses files of {len(by_size)} sizes (height x width): "
                         f"{_some(sizes, sep='; ')}. An array has one shape and this snippet places nothing on a "
                         "canvas: it reads files of one height and width, so choose them apart with params.glob")
    if values is not None and not values:
        raise ValueError(f"params.values is empty, so every file was decoded: {_survey(files)}")
    return _Planes(files, next(iter(by_size)), bits, values, components, partners)
