"""Pairs of a grey TIFF image and the grey PNG label map drawn on a crop of it, members of one zip: the image
cut to its label map's height and width from the top-left corner, one pair per z plane (`zyx`, uint8).

The label map of an image covers the image's first rows and columns: label pixel (y, x) is image pixel (y, x), and
the rows and columns the image has beyond its label map (an instrument's info bar below, a cut strip at the right)
have no label. `params.read` says which of the two an array is: `raw`, the image's top-left height x width
pixels where height and width are its label map's, or `label`, the label map as stored. Nothing is added to a
file and nothing is resampled.

`params.raw` and `params.label` are globs over the zip's member names, and `params.key` takes from each base
name what an image and its label map share. Every image must have exactly one label map and every label map
its image. An array has one shape, so where the label maps differ in size `params.size` [height, width] takes
the pairs of one size: one array per size. `open_array` fetches the label maps (each a whole member, one
request) and reads their headers; no image is fetched and no pixel decoded until `read`.

A label map is an 8-bit grey PNG, or an 8-bit RGB PNG whose three samples are equal at every pixel (a grey map
saved as RGB); its values are returned as stored and checked against `params.values`. A file that holds other
values or colours is not read as classes: `read` raises, and `params.omit` leaves its pair out.
"""
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from zipfile import BadZipFile

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # a PNG's signature (8 bytes) and its IHDR chunk up to the colour type
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
DTYPE = np.dtype(np.uint8)  # of both arrays
LISTED = 12                 # folders or files an error lists
SIZES = 40                  # label map sizes an error lists: each is an array to bind
NUMBER = re.compile(r"\d+")
READS = ("raw", "label")
Key = tuple[str, ...]
Size = tuple[int, int]      # (height, width)


def _png_size(head: bytes, name: str) -> Size:
    """(height, width) from the IHDR of an 8-bit grey or RGB PNG whose first bytes are `head`; any other file
    raises."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (its first bytes are {head[:8]!r}); params.label picks the label "
                         "maps, which this snippet reads from 8-bit grey PNGs")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, bits, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (0, 2) or bits != 8:
        raise ValueError(f"{name} is a PNG of {PNG_KINDS.get(kind, f'colour type {kind}')}, {bits} bits a sample; "
                         "this snippet reads label maps stored as 8-bit PNGs, grey or RGB with three equal "
                         "samples (no palette, no alpha), whose samples are the label values")
    return height, width


def _label(path: Path, name: str, size: Size) -> tuple[np.ndarray, int]:
    """The label map decoded whole, (height, width) uint8, its samples as stored, and the number of its pixels
    that hold no value: those of an RGB file whose three samples differ (the first is given for them)."""
    data = path.read_bytes()
    if _png_size(data, name) != size:
        raise ValueError(f"{name}: its header states another size than the {size[0]}x{size[1]} read at open")
    img = np.asarray(imagecodecs.png_decode(data))
    # a transparent colour (tRNS) decodes with an alpha sample
    if img.dtype != DTYPE or img.shape[:2] != size or (img.ndim, img.shape[2:]) not in ((2, ()), (3, (3,))):
        raise ValueError(f"{name}: an 8-bit PNG of {size[0]}x{size[1]} decoded as {img.dtype} {img.shape}; this "
                         "snippet reads grey and RGB PNGs without transparency only")
    if img.ndim == 2:
        return img, 0
    first = np.ascontiguousarray(img[:, :, 0])     # a grey map saved as RGB: R = G = B is the value
    return first, int(np.count_nonzero((first != img[:, :, 1]) | (first != img[:, :, 2])))


def _image(path: Path, name: str) -> np.ndarray:
    """The image decoded whole, (height, width) uint8: a TIFF of one page of 8-bit grey samples."""
    try:
        tif = tifffile.TiffFile(path)
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} cannot be read as a TIFF ({e}); params.raw picks the images, which this "
                         "snippet reads from single-page 8-bit grey TIFFs") from e
    with tif:
        pages = len(tif.pages)
        if not pages:
            raise ValueError(f"{name}: a TIFF that holds no image")
        page = tif.pages[0]
        # a ColorMap beside MINISBLACK is a display table: the samples are intensities, and it is not applied
        if (pages != 1 or page.samplesperpixel != 1 or np.dtype(page.dtype) != DTYPE or int(page.photometric) != 1
                or page.imagedepth != 1):
            raise ValueError(f"{name}: a TIFF of {pages} pages, the first {page.imagelength}x{page.imagewidth} "
                             f"with {page.samplesperpixel} samples a pixel of {page.dtype}, photometric "
                             f"{page.photometric!r}; this snippet reads images of one page of 8-bit grey samples "
                             "(photometric MINISBLACK: no colour, no palette, no inverted grey)")
        return np.asarray(page.asarray()).reshape(page.imagelength, page.imagewidth)


def _counts(img: np.ndarray) -> np.ndarray:
    """How many pixels of a uint8 plane hold each value 0..255."""
    return np.bincount(img.ravel(), minlength=256)


def _held(counts: np.ndarray) -> str:
    total = int(counts.sum())
    return ", ".join(f"{v} ({int(counts[v])} pixels, {counts[v] / total:.1%})" for v in np.flatnonzero(counts))


class _Pairs:
    axes = "zyx"                # z is there for one pair too
    access = "plane"            # one file per z plane: any y/x region costs fetching and decoding that file
    voxel_size_nm = None        # the files of one array need not share a pixel size, and none is read from them
    dtype = DTYPE

    def __init__(self, io: IO, url: str, pairs: list[tuple[str, str]], size: Size, label: bool,
                 values: list[int] | None):
        self._io, self._url = io, url
        self._pairs = pairs                 # (image member, label member), one per z plane
        self._size, self._label, self._values = size, label, values
        self.shape = (len(pairs), *size)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._size, DTYPE)[idx].shape), DTYPE)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: pair k's label map as stored, or its image's top-left pixels of the label map's size."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image, label = (f"{self._url}::{n}" for n in self._pairs[k])
        h, w = self._size
        if self._label:
            plane, coloured = _label(self._io.fetch(label), label, self._size)
            if coloured:
                raise ValueError(f"{label}: an RGB PNG in which {coloured} of {plane.size} pixels have three "
                                 "different samples, a colour and not a label value; the file is not a clean "
                                 "label map (params.values [] makes open report every such file), and "
                                 "params.omit leaves its pair out")
            counts = _counts(plane)
            other = [int(v) for v in np.flatnonzero(counts) if v not in (self._values or ())]
            if other:
                raise ValueError(f"{label} holds the values {other}, which params.values {self._values} does not "
                                 f"list; the file holds {_held(counts)}. List every value the label maps store "
                                 "(params.values [] makes open report them for all files), or leave the pair of "
                                 "a file that is not a clean label map out with params.omit")
        else:
            full = _image(self._io.fetch(image), image)
            if full.shape[0] < h or full.shape[1] < w:
                raise ValueError(f"{image}: the image is {full.shape[0]}x{full.shape[1]} (height x width), smaller "
                                 f"than its label map {label} of {h}x{w}; this snippet reads a label map that "
                                 "covers the top-left pixels of its image, which is not what these two files are")
            plane = np.ascontiguousarray(full[:h, :w])
        self._last = (k, plane)
        return plane


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first. Folders
    that differ only in their numbers are one line, each number written `#`."""
    found: dict[str, Counter] = {}
    folders: dict[str, set[str]] = {}
    for n in names:
        folder, _, file = n.rpartition("/")
        line = NUMBER.sub("#", folder) + "/" if folder else "(top level)"
        folders.setdefault(line, set()).add(folder)
        found.setdefault(line, Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the images' names and are not images
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d!r} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}"
             + (f" in {len(folders[d])} folders)" if len(folders[d]) > 1 else ")") for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _some(items: list[str]) -> str:
    return "; ".join(items[:LISTED]) + (f"; and {len(items) - LISTED} more" if len(items) > LISTED else "")


def _with_key(by_key: dict[Key, str], key: Key) -> str:
    return f"{by_key[key]!r} with key {key}"


def _keyed(names: list[str], rx: re.Pattern | None, what: str) -> dict[Key, str]:
    """The matched files of one kind by key; a name the key does not match raises, and so do two files of a key."""
    by_key: dict[Key, str] = {}
    for name in names:
        base = name.rpartition("/")[2]
        if rx is None:
            key: Key = (base.rpartition(".")[0] or base,)
        else:
            m = rx.fullmatch(base)
            if m is None:
                raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of the {what} "
                                 f"{name!r}; it is matched against the whole base name of every image and every "
                                 "label map, extension included")
            key = tuple(g or "" for g in m.groups())
        if key in by_key:
            raise ValueError(f"the {what}s {by_key[key]!r} and {name!r} have the same key {key}; "
                             + ("params.key must tell the files of one kind apart" if rx is not None else
                                "without params.key the key is the base name without its extension"))
        by_key[key] = name
    return by_key


def _offered(sizes: list[Size], pairs: list[tuple[str, str]]) -> str:
    """The label map sizes of the pairs, each with its number of pairs and its first label map, most frequent
    first."""
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for s, (_, label) in zip(sizes, pairs):
        first.setdefault(s, label)
    order = sorted(count, key=lambda s: (-count[s], s))
    listed = "; ".join(f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s].rpartition('/')[2]!r})"
                       for s in order[:SIZES])
    if len(order) > SIZES:
        listed += f"; and {len(order) - SIZES} more sizes"
    return f"the {len(pairs)} pairs have label maps of {len(order)} sizes [height, width]: {listed}"


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    read, key, size, values = (src.params.get(k) for k in ("read", "key", "size", "values"))
    globs = {k: src.params.get(k) for k in READS}
    staged, omit = src.params.get("staged", False), src.params.get("omit", [])
    if read not in READS:
        raise ValueError(f"params.read must be 'raw' (each image, cut to its label map's size from the top-left "
                         f"corner) or 'label' (the label maps as stored), got {read!r}")
    for k, glob in globs.items():
        if glob is not None and (not isinstance(glob, str) or not glob):
            raise ValueError(f"params.{k} must be a member name pattern such as 'set/{k}s/*', got {glob!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v, 1) for v in size)):
        raise ValueError(f"params.size must be [height, width] of the label maps the array holds, two positive "
                         f"whole numbers, got {size!r}")
    if values is not None and not (isinstance(values, list) and all(_whole(v, 0) and v < 256 for v in values)
                                   and len(set(values)) == len(values)):
        raise ValueError(f"params.values must list the values the label maps store, different whole numbers of "
                         f"0 to 255 such as [0, 120, 240], got {values!r}")
    if read == "raw" and values is not None:
        raise ValueError("params.values is for the array with read: label; the images are returned as stored")
    if read == "label" and values is None:
        raise ValueError("params.values is needed with read: label: every value the label maps store, 0 included. "
                         "Give [] once, and open decodes the label maps and raises with their values")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    if not (isinstance(omit, list) and all(isinstance(o, str) and o for o in omit)):
        raise ValueError(f"params.omit must be a list of member name patterns such as ['*/a_07*'], got {omit!r}")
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
    if len(src.urls) != 1 or "::" in src.urls[0][src.urls[0].find("://") + 3:]:
        raise ValueError(f"the urls must be one plain zip url that holds both the images and the label maps (no "
                         f"'::'; params.raw and params.label pick the files inside it), got {list(src.urls)}")
    url = src.urls[0]
    if staged:
        io.fetch(url)       # the whole zip, once: every member below then comes from the local file
    try:
        names = [n for n in io.list(url) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the images and the label "
                         "maps") from e
    for pattern in omit:
        if not any(fnmatchcase(n, pattern) for n in names):
            raise ValueError(f"params.omit pattern {pattern!r} matches no member of {url}; it is an fnmatch "
                             f"pattern over the whole member names, which lie in: {_folders(names)}")
    names = [n for n in names if not any(fnmatchcase(n, pattern) for pattern in omit)]
    matched: dict[str, list[str]] = {}
    for k, glob in globs.items():
        matched[k] = sorted(n for n in names if fnmatchcase(n, glob or ""))
        if not matched[k]:
            what = f"no member of {url} matches params.{k} {glob!r}" if glob else f"params.{k} is missing"
            raise ValueError(f"{what}; give params.raw a pattern over the member names for the images (TIFF) and "
                             f"params.label one for their label maps (PNG), each anchored at its folder, such as "
                             f"'<folder>/*.tif'. The zip holds: {_folders(names)}")
    both = sorted(set(matched["raw"]) & set(matched["label"]))
    if both:
        raise ValueError(f"params.raw {globs['raw']!r} and params.label {globs['label']!r} both match "
                         f"{len(both)} members ({_some([repr(n) for n in both])}); a file is an image or a label map")
    by_key = {k: _keyed(matched[k], rx, "image" if k == "raw" else "label map") for k in READS}
    lone = {k: sorted(key_ for key_ in by_key[k] if key_ not in by_key[other])
            for k, other in (("raw", "label"), ("label", "raw"))}
    if lone["raw"] or lone["label"]:
        raise ValueError(
            f"every image needs one label map of the same key and every label map its image, and "
            f"{len(lone['raw'])} of the {len(matched['raw'])} images have no label map"
            + (f" ({_some([_with_key(by_key['raw'], k) for k in lone['raw']])})" if lone["raw"] else "")
            + f", {len(lone['label'])} of the {len(matched['label'])} label maps no image"
            + (f" ({_some([_with_key(by_key['label'], k) for k in lone['label']])})" if lone["label"] else "")
            + (". Give params.key a regular expression whose groups capture what an image's and its label map's "
               "base names share and leave out what differs (a suffix, the extension), or narrow the globs"
               if rx is None else f". params.key {key!r} must give an image and its label map the same key; "
               "change it, or narrow the globs to the files that pair"))
    pairs = sorted((by_key["raw"][k], by_key["label"][k]) for k in by_key["raw"])   # in the order of image names
    sizes = []
    for _, label in pairs:      # each label map whole, one request: a deflated member has no shorter read
        with open(io.fetch(f"{url}::{label}"), "rb") as fh:
            sizes.append(_png_size(fh.read(PNG_HEAD), f"{url}::{label}"))
    if values == []:            # asked for: what the label maps store, whatever their size
        pixels, files = np.zeros(256, np.int64), np.zeros(256, np.int64)
        held: dict[int, list[str]] = {}
        coloured: list[str] = []
        for (_, label), s in zip(pairs, sizes):
            plane, n = _label(io.fetch(f"{url}::{label}"), f"{url}::{label}", s)
            counts = _counts(plane)
            pixels, files = pixels + counts, files + (counts > 0)
            for v in np.flatnonzero(counts):
                held.setdefault(int(v), []).append(label.rpartition("/")[2])
            if n:
                coloured.append(f"{label.rpartition('/')[2]!r} ({n} pixels)")
        found = [int(v) for v in np.flatnonzero(pixels)]
        common = [v for v in found if files[v] > len(pairs) // 2]
        raise ValueError(
            f"params.values [] asks what the label maps store: the {len(pairs)} label maps hold "
            + "; ".join(f"{v} in {int(files[v])} files ({int(pixels[v])} pixels, {pixels[v] / pixels.sum():.2%}"
                        + (f": {', '.join(repr(n) for n in held[v])}" if files[v] <= 2 else "") + ")" for v in found)
            + (f". {len(coloured)} files are RGB with pixels whose three samples differ, colours and not values "
               f"(their first sample is counted above): {_some(coloured)}" if coloured else "")
            + f". Give params.values the values of the classes ({common} are in more than half of the files); "
              "the files do not say which class a value is. A file that holds other values or colours (a painted "
              "region, smoothed edges) is not a clean label map: params.omit leaves its pair out")
    if size is None and len(set(sizes)) > 1:
        raise ValueError(f"the label maps differ in size and an array has one shape: {_offered(sizes, pairs)}. "
                         "Bind one raw and one label array per size with params.size, which holds the pairs "
                         "whose label map has that size and adds nothing to them")
    chosen = (size[0], size[1]) if size is not None else sizes[0]
    kept = [p for p, s in zip(pairs, sizes) if s == chosen]
    if not kept:
        raise ValueError(f"no label map has params.size {size}: {_offered(sizes, pairs)}")
    return _Pairs(io, url, kept, chosen, read == "label", values)
