"""The RGB pictures of one folder of an S3 bucket, JPEG or PNG whatever their names end in, found through the
bucket's ListObjectsV2 listing, one file per z plane on a canvas the binding gives; and, with `params.classes`,
the class its folder name stands for as a label on the same planes.

The url is the listing of a folder, `https://<host>/<bucket>/?list-type=2&prefix=<folder path>/&max-keys=1000`:
an XML document that the bucket sends without a Content-Length and in pages of at most 1000 keys, so it is read
whole with `io.fetch`, page after page (`NextContinuationToken`). Such a bucket has no directory index (a GET of
the folder is 403), so `io.list` and a glob url cannot stand for the files. The files of the array are the keys
directly in the folder (none in a folder below it) that `params.glob` matches, sorted, and file k is plane k. A
file's url is the listing's url up to its `?`, then the key.

Each file is one picture of 8-bit R, G, B samples: a 3-component JPEG or an RGB PNG, told apart by its first
bytes and not by its name (the deposit this was written for names JPEG and PNG files alike `.tif`). An RGB PNG
with alpha gives its R, G, B samples as stored; its alpha sample is left out and nothing is blended. An array
has one shape and the pictures differ in size, so every plane is `params.canvas` (height, width): the file's
pixels unchanged at the top left of its plane, 0 beyond them. Nothing is cropped or resampled: a file larger
than the canvas raises.

- without `classes`: the pictures, `zcyx` uint8, the samples R, G, B as c;
- with `classes` (folder name -> class id): a label, `zyx` uint8 on the same planes and canvas. Plane k holds the
  class id of the folder over the height x width of file k, as its header states them, and 0 beyond.

`open_array` reads the listing and the header of the first file. `read` fetches the file of each plane it is
asked for, whole (they are a few kB): the raw decodes it, the label reads its header only. Without `canvas` the
header of every file is read, several files at once, and the error states the canvas that holds them all.
"""
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
PAGES = 200         # listing pages one open reads at most (200,000 keys)
PARALLEL = 8        # files fetched at once when every header is read for the canvas
NAMED = 6           # names an error gives
LISTED = 40         # folders an error lists
TAKES = ("this snippet takes one url, the ListObjectsV2 listing of a folder of an S3 bucket, "
         "https://<host>/<bucket>/?list-type=2&prefix=<folder path>/&max-keys=1000 (no '::'; the files are "
         "chosen by params.glob)")


class _File(NamedTuple):
    name: str       # below the folder, e.g. a1011_28.tif
    url: str        # where its bytes are


class _Header(NamedTuple):
    kind: str       # "JPEG" or "PNG"
    height: int
    width: int
    what: str       # the picture in words, e.g. "a PNG of RGB with alpha, 8 bits a sample"
    samples: int    # the 8-bit samples a pixel that the decoder gives: 3 (R, G, B) or 4 (R, G, B, alpha); 0 for
    #                 a picture this snippet does not read (grey, a palette, 16 bits, CMYK)


def _quote(text: str) -> str:
    """Percent-encoded, every byte but the unreserved characters (a `/` too)."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


def _page(io: IO, url: str) -> ET.Element:
    """One page of the listing. The bucket sends it chunked, with no Content-Length, so it has no range to read."""
    data = io.fetch(url).read_bytes()
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        root = None
    if root is None or root.tag.rpartition("}")[2] != "ListBucketResult":
        raise ValueError(f"{url} is not an S3 object listing (an XML document whose root is ListBucketResult; it "
                         f"starts {data[:80]!r}); {TAKES}")
    return root


def _listing(io: IO, url: str) -> tuple[str, list[str]]:
    """(the prefix the bucket listed, every key under it), all pages of the listing."""
    keys: list[str] = []
    prefix, page, seen = "", url, set()
    while True:
        if len(seen) == PAGES:
            raise ValueError(f"the listing takes more than {PAGES} pages; bind the listing of one folder")
        seen.add(page)
        root = _page(io, page)
        if root.findtext("{*}EncodingType"):
            raise ValueError(f"{url}: the listing's keys are encoded ({root.findtext('{*}EncodingType')}); write "
                             "the url without encoding-type")
        prefix = root.findtext("{*}Prefix") or ""
        keys += [k for k in (c.findtext("{*}Key") for c in root.iterfind("{*}Contents")) if k]
        if (root.findtext("{*}IsTruncated") or "").strip() != "true":
            return prefix, keys
        token = root.findtext("{*}NextContinuationToken")
        if not token:
            raise ValueError(f"{url}: the listing is cut short (IsTruncated) and names no NextContinuationToken, "
                             f"so it is not a ListObjectsV2 listing; {TAKES}")
        page = f"{url}&continuation-token={_quote(token)}"
        if page in seen:
            raise ValueError(f"{url}: the listing's NextContinuationToken leads back to a page already read")


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _choose(url: str, prefix: str, keys: list[str], glob: str, count: int | None) -> list[_File]:
    """The array's files in plane order: the keys directly in the folder that the glob matches, sorted."""
    if prefix and not prefix.endswith("/"):
        raise ValueError(f"the url's prefix {prefix!r} does not end in '/': it must be a folder's path, so that "
                         f"the keys under it are the folder's files; {TAKES}")
    base = url.partition("?")[0]
    base += "" if base.endswith("/") else "/"
    names: list[str] = []
    below: Counter[str] = Counter()         # folders directly below this one, with the keys under each
    for key in keys:
        rest = key[len(prefix):]
        if not key.startswith(prefix) or not rest or rest.endswith("/"):
            continue                        # the folder's own marker object, or an empty one for a subfolder
        if "/" in rest:
            below[rest.partition("/")[0] + "/"] += 1
        else:
            names.append(rest)
    names.sort()
    folders = sorted(below.items())
    under = ("; below it are the folders " + ", ".join(f"{f} ({n} files)" for f, n in folders[:LISTED])
             + (f", ... ({len(folders)} folders)" if len(folders) > LISTED else "")
             + ", each bound by a url of its own with the folder's path as prefix") if folders else ""
    if not names:
        raise ValueError(f"the folder {prefix!r} holds no file itself (the listing has {len(keys)} keys){under}")
    endings = Counter(n.rpartition(".")[2].lower() if "." in n else "(none)" for n in names)
    offer = (f"the folder {prefix!r} holds {len(names)} files itself ({_some(names)}; name endings: "
             + ", ".join(f"{e} x{n}" for e, n in sorted(endings.items())) + f"){under}")
    chosen = [n for n in names if fnmatchcase(n, glob)]
    if not chosen:
        raise ValueError(f"no file matches params.glob {glob!r}; {offer}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(chosen)} files; {offer}")
    return [_File(n, base + "/".join(_quote(part) for part in (prefix + n).split("/"))) for n in chosen]


def _jpeg(data: bytes, f: _File) -> _Header:
    """A JPEG's frame header (SOFn), found by walking the segments before it; nothing is decoded."""
    pos = 2
    while True:
        if len(data) < pos + 10:
            raise ValueError(f"{f.name} ({f.url}): the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{f.name} ({f.url}): no JPEG marker at byte {pos} (found {data[pos:pos + 2]!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            bits, n = data[pos + 4], data[pos + 9]
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{f.name} ({f.url}): the JPEG's frame header gives {h}x{w} (height x width); a "
                                 "height that is defined after the scan (DNL) is not read")
            return _Header("JPEG", h, w, f"a JPEG of {n} component(s), {bits} bits a sample",
                           3 if n == 3 and bits == 8 else 0)
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{f.name} ({f.url}): the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _png(data: bytes, f: _File) -> _Header:
    """A PNG's IHDR chunk, which follows the signature; nothing is decoded."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{f.name} ({f.url}): a PNG signature and no IHDR chunk after it ({len(data)} bytes)")
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    bits, colour = data[24], data[25]
    if h == 0 or w == 0:
        raise ValueError(f"{f.name} ({f.url}): a PNG whose header states {h}x{w} (height x width), no image")
    what = f"a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample"
    return _Header("PNG", h, w, what, {2: 3, 6: 4}.get(colour, 0) if bits == 8 else 0)


def _header(data: bytes, f: _File) -> _Header:
    """What the file is, by its first bytes: its name does not say."""
    if data[:8] == PNG:
        return _png(data, f)
    if data[:2] == JPEG:
        return _jpeg(data, f)
    raise ValueError(f"{f.name} ({f.url}) is neither a JPEG nor a PNG: "
                     + (f"{len(data)} bytes that start {data[:8]!r}" if data else "it is empty (0 bytes)")
                     + "; leave it out with a narrower params.glob")


def _data(io: IO, f: _File) -> bytes:
    """The file's bytes. It is fetched whole: these are pictures of a few kB, both formats are decoded from the
    start, and a later job finds the file in the dataset cache."""
    return io.fetch(f.url).read_bytes()


def _sizes(io: IO, files: list[_File]) -> str:
    """What the files offer a canvas: their heights and widths, from every file's header (each file is fetched
    for it, PARALLEL at once), and the smallest canvas that holds them all."""
    def measure(f: _File) -> _Header:
        return _header(_data(io, f), f)

    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(measure, files))
    hs, ws = [h.height for h in heads], [h.width for h in heads]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    kinds = Counter(h.kind for h in heads)
    return (f"the {len(files)} files of the array ({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}) are "
            f"{min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide, in "
            f"{len(set(zip(hs, ws)))} different sizes (height x width); the tallest is {files[kh].name} "
            f"({hs[kh]}x{ws[kh]}), the widest {files[kw].name} ({hs[kw]}x{ws[kw]}); the smallest canvas that "
            f"holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Folder:
    """One file per z plane, each at the top left of a canvas of zeros: the picture's samples (R, G, B as c), or
    with a class id that id over the picture's height x width. The file of a plane is fetched when the plane is
    read; the last plane is kept, so the three channels and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # neither format states a pixel size: JFIF density and pHYs are print densities
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[_File], canvas: tuple[int, int], class_id: int | None):
        self._io, self._files, self._canvas, self._class = io, files, canvas, class_id
        self.axes = "zcyx" if class_id is None else "zyx"
        self._plane_shape = canvas if class_id is not None else (3, *canvas)
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def header(self, k: int, data: bytes) -> _Header:
        """The header of file k, which must be a picture of 8-bit R, G, B samples that fits the canvas."""
        f, (H, W) = self._files[k], self._canvas
        head = _header(data, f)
        if not head.samples:
            raise ValueError(f"{f.name} ({f.url}) is {head.what}, {head.height}x{head.width} (height x width); "
                             "this snippet reads pictures of 8-bit R, G, B samples only (a 3-component JPEG, an "
                             "RGB PNG with or without alpha). Leave the file out with a narrower params.glob")
        if head.height > H or head.width > W:
            raise ValueError(f"{f.name} ({f.url}), plane {k}, is {head.height}x{head.width} (height x width), "
                             f"larger than params.canvas {H}x{W}; nothing is cropped. Bind without params.canvas "
                             "once: the error then states the heights and widths of all the folder's files and "
                             "the smallest canvas that holds them")
        return head

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            data = _data(self._io, f)
            head = self.header(k, data)
            h, w = head.height, head.width
            plane = np.zeros(self._plane_shape, self.dtype)
            if self._class is not None:
                plane[:h, :w] = self._class         # the header is all a label needs of the file
            else:
                decode = imagecodecs.png_decode if head.kind == "PNG" else imagecodecs.jpeg_decode
                tile = np.asarray(decode(data))
                if tile.shape != (h, w, head.samples) or tile.dtype != self.dtype:  # e.g. an RGB PNG with tRNS
                    raise ValueError(f"{f.name} ({f.url}): {head.what} of {h}x{w} by its header, decoded as "
                                     f"{tile.dtype} {tile.shape}, not uint8 ({h}, {w}, {head.samples})")
                # R, G, B as they are stored. The alpha sample of an RGBA PNG is left out: nothing is blended
                plane[:, :h, :w] = np.moveaxis(tile[..., :3], 2, 0)
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _class_id(classes: dict, prefix: str) -> int:
    """The id that `classes` gives the folder's name, the last part of the listing's prefix."""
    folder = prefix.rstrip("/").rpartition("/")[2]
    if folder not in classes:
        raise ValueError(f"the folder this url lists is named {folder!r} (the last part of its prefix "
                         f"{prefix!r}), which params.classes does not name: it names {sorted(classes)}. The "
                         "folder's name is the class of its files; give it an id in params.classes, or bind "
                         "the folder without a label")
    return classes[folder]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, count, classes = p.get("glob", "*"), p.get("canvas"), p.get("count"), p.get("classes")
    if not isinstance(glob, str) or not glob or "/" in glob:
        raise ValueError("params.glob must be a pattern over the names of the files directly in the folder (no "
                         f"'/'), such as '*.tif', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the largest height and width among the files")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and _whole(v) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255, such as "
                         f"{{ring: 3, trophozoite: 4}}, got {classes!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{TAKES}, got {list(src.urls)}")
    url = src.urls[0]
    query = url.partition("?")[2].split("&")
    if "list-type=2" not in query or any(q.startswith(("continuation-token=", "start-after=")) for q in query):
        raise ValueError(f"{TAKES}; its query must hold list-type=2 and neither continuation-token nor "
                         f"start-after (the snippet reads every page from the first), got {url}")
    prefix, keys = _listing(io, url)
    files = _choose(url, prefix, keys, glob, count)
    class_id = None if classes is None else _class_id(classes, prefix)
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, files)}")
    array = _Folder(io, files, (canvas[0], canvas[1]), class_id)
    array.header(0, _data(io, files[0]))        # the first file is a picture this snippet reads, and fits
    return array
