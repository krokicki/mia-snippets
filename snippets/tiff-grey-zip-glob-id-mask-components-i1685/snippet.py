"""Single-page grey TIFFs of one height and width, chosen by glob from the members of a zip, one file per z plane
(zyx); files of 8 and 16 bits mixed in one folder; and id masks among them read as one instance id per connected
component.

Each url is `<zip url>::<member glob>` (or one member). Open reads the zip's directory and the first file, nothing
else: the directory gives every file's name and size, the first file the height, width and type.

- `pair: [this, other]` names the partner folder, as two parts of the url (masks in `/output/`, their images in
  `/input/`). Both arrays are ordered by what is left of a name without that part, so plane k of one is the
  same-named file of plane k of the other.
- A file of 0 bytes, a file whose partner has 0 bytes and a file without a partner fail the open, which names them.
  `leave_out: [empty, unpaired]` leaves those out instead, on both arrays alike, and `count` pins what remains.
- Without `dtype` every file must have the first file's type. `dtype` names the array's type for a folder that
  mixes 8 and 16 bits: files of fewer bits are returned in it, values unchanged.
- `components: true` is for id masks whose stored values are not one id per object (8-bit files that hold more
  objects than they have values): each plane is then one id per 4-connected component of one stored nonzero value,
  1..n in the order of each component's first pixel (row, then column), and 0 stays 0.

`read` fetches the member of each plane it is asked for (one request, inflated and CRC-checked by `io`) and decodes
the strips under the rows asked for; with `components` the whole plane, since a component may reach anywhere.
"""
from fnmatch import fnmatchcase
from io import BytesIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
GLOB_CHARS = "*?["
DTYPES = ("uint8", "uint16", "uint32")
LEAVE_OUT = ("empty", "unpaired")
OFFER_MAX = 40              # folders listed in an error
NAMES_MAX = 5               # file names listed in an error
Key = tuple[str, str]       # a file's url before and after the `pair` part: what it shares with its partner


class _File:
    """One zip member: its url, its size in the zip's directory, and the key it is ordered and paired by."""

    def __init__(self, zip_url: str, info: ZipInfo, part: str | None):
        self.url = f"{zip_url}::{info.filename}"
        self.name, self.size = info.filename, info.file_size
        if part is None:
            self.key: Key = (self.url, "")
        elif self.url.count(part) != 1:
            raise ValueError(f"{self.url}: the params.pair part {part!r} must occur exactly once in the url of every "
                             f"file, found {self.url.count(part)} times")
        else:
            before, _, after = self.url.partition(part)
            self.key = (before, after)


def _some(items: list, limit: int = NAMES_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension, with the 0-byte files counted: an error's reader
    chooses a glob from it."""
    counts: dict[str, dict[str, list[int]]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        n = counts.setdefault(folder + "/" if folder else "(top level)", {}).setdefault(ext, [0, 0])
        n[0] += 1
        n[1] += info.file_size == 0
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" + (f" ({e} of 0 bytes)" if e else "")
                                         for ext, (n, e) in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    return f"it holds {len(infos)} files: " + _some(lines, OFFER_MAX, "; ")


def _split(url: str) -> tuple[str, str]:
    """(zip url, member pattern) of `<zip url>::<pattern>`; the pattern is '' when the url names no member."""
    path = url.find("/", url.find("://") + 3)       # "::" in the path, not in an IPv6 host
    i = url.find("::", max(path, 0))
    return (url, "") if i < 0 else (url[:i], url[i + 2:])


class _Zips:
    """The directories of the zips the urls name, each read once."""

    def __init__(self, io: IO):
        self._io = io
        self._infos: dict[str, list[ZipInfo]] = {}

    def infos(self, url: str) -> list[ZipInfo]:
        if url not in self._infos:
            try:
                fh = self._io.open(url)             # the directory by range reads of the zip's tail
            except NeedsFetch:                      # a server without Range: the zip whole
                fh = open(self._io.fetch(url), "rb")
            try:
                with fh, ZipFile(fh) as zf:
                    self._infos[url] = [i for i in zf.infolist() if not i.is_dir()]
            except BadZipFile as e:
                raise ValueError(f"{url} is not a zip ({e}); a url is `<zip url>::<member glob>`") from e
        return self._infos[url]

    def files(self, urls: tuple[str, ...] | list[str], part: str | None, what: str) -> dict[Key, _File]:
        """The files the urls choose, by key. A url without a member pattern, a pattern that matches nothing, a
        file chosen twice and two files of one key raise."""
        by_key: dict[Key, _File] = {}
        for url in urls:
            zip_url, pattern = _split(url)
            infos = self.infos(zip_url)
            if not pattern:
                raise ValueError(f"{what} {url} names no member: a url is `<zip url>::<member glob>`, e.g. "
                                 f"'{zip_url}::set/masks/*.tif'. {zip_url}: {_offer(infos)}")
            if any(ch in pattern for ch in GLOB_CHARS):
                matched = [i for i in infos if fnmatchcase(i.filename, pattern)]
            else:
                matched = [i for i in infos if i.filename == pattern]
            if not matched:
                raise ValueError(f"no member of {zip_url} matches {pattern!r} ({what}); {_offer(infos)}")
            for info in matched:
                file = _File(zip_url, info, part)
                if file.key in by_key:
                    raise ValueError(f"{what}: {file.url} is chosen twice, or shares what is left of its url without "
                                     f"the params.pair part with {by_key[file.key].url}")
                by_key[file.key] = file
        return by_key


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The one page of a single-page grey TIFF of 8 or 16 unsigned bits; any other file raises with what it is."""
    page = tif.pages.first
    kind = (f"{len(tif.pages)} page(s), the first {'x'.join(str(n) for n in page.shape)} of {page.dtype}, "
            f"{page.samplesperpixel} sample(s) a pixel, photometric {page.photometric.name}")
    if (len(tif.pages) != 1 or page.samplesperpixel != 1 or len(page.shape) != 2 or page.photometric.name != "MINISBLACK"
            or page.dtype not in (np.uint8, np.uint16)):
        raise ValueError(f"{url} is a TIFF of {kind}; this snippet reads single-page grey TIFFs (one sample a pixel, "
                         "photometric MINISBLACK) of 8 or 16 unsigned bits, one z plane a file")
    return page


def _rows(page: tifffile.TiffPage, data: bytes, url: str, r0: int, r1: int) -> np.ndarray:
    """Rows [r0, r1) of the page as stored. Of a file in strips only the strips under those rows are decoded."""
    height, width = page.shape
    rps, offsets, counts = page.rowsperstrip, page.dataoffsets, page.databytecounts
    if page.is_tiled or rps <= 0 or len(offsets) != -(-height // rps) or len(counts) != len(offsets):
        return np.asarray(page.asarray())[r0:r1]
    out = np.empty((r1 - r0, width), page.dtype)
    for i in range(r0 // rps, (r1 - 1) // rps + 1):
        if offsets[i] + counts[i] > len(data):
            raise ValueError(f"{url}: strip {i} ends at byte {offsets[i] + counts[i]} of a file of {len(data)} bytes")
        strip, _, shape = page.decode(data[offsets[i]:offsets[i] + counts[i]], i)
        strip = np.asarray(strip).reshape(shape[1], shape[2])       # (rows of the strip, width)
        top = i * rps
        a, b = max(top, r0), min(top + shape[1], r1)
        out[a - r0:b - r0] = strip[a - top:b - top]
    return out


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


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Planes:
    axes = "zyx"                # z is there for one file too; it is the order of the names, not depth
    access = "plane"            # one deflated member per z plane: any region of it costs the member
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, io: IO, files: list[_File], components: bool, dtype: str | None):
        self._io, self._files, self._components, self._declared = io, files, components, dtype
        tif, _ = self._tiff(0)                      # the first file: the height, width and type of the array
        with tif:
            page = _page(tif, files[0].url)
            height, width = page.shape
            stored = np.dtype(page.dtype)
        self.shape = (len(files), height, width)
        if dtype is not None:
            self.dtype = np.dtype(dtype)
        elif components:
            # a plane holds at most a component on every other pixel, so its ids fit uint16 up to 131,070 pixels
            self.dtype = np.dtype("uint16" if (height * width + 1) // 2 <= 65535 else "uint32")
        else:
            self.dtype = stored
        self._last: tuple[int, int, int, np.ndarray] | None = None      # the last plane: k, its rows [r0, r1)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (i.ravel() for i in index)
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        if rows.size and cols.size:
            r0, r1 = int(rows.min()), int(rows.max()) + 1
            for i, k in enumerate(planes.tolist()):
                out[i] = self._plane(k, r0, r1)[_run(rows - r0)][:, _run(cols)]
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _tiff(self, k: int) -> tuple[tifffile.TiffFile, bytes]:
        """File k, fetched whole (`io` inflates the member and checks its size and CRC against the directory): its
        tags, and the bytes its strips are cut from."""
        file = self._files[k]
        data = self._io.fetch(file.url).read_bytes()
        if data[:4] not in TIFF:
            raise ValueError(f"{file.url} is not a TIFF: its first bytes are {data[:8]!r}. Anchor the glob at the "
                             "folder of the TIFFs: a bare '*.tif' also matches macOS sidecars such as "
                             "'__MACOSX/masks/._a.tif'")
        return tifffile.TiffFile(BytesIO(data)), data

    def _plane(self, k: int, r0: int, r1: int) -> np.ndarray:
        """Rows [r0, r1) of plane k as the array presents them, from the last plane decoded when it holds them."""
        last = self._last
        if last is None or last[0] != k or not (last[1] <= r0 and r1 <= last[2]):
            a, b = (0, self.shape[1]) if self._components else (r0, r1)     # a component may reach any row
            last = self._last = (k, a, b, self._decoded(k, a, b))
        return last[3][r0 - last[1]:r1 - last[1]]

    def _decoded(self, k: int, r0: int, r1: int) -> np.ndarray:
        """Rows [r0, r1) of file k, checked, in the array's type; with `components`, as ids."""
        file = self._files[k]
        tif, data = self._tiff(k)
        with tif:
            page = _page(tif, file.url)
            if tuple(page.shape) != self.shape[1:]:
                raise ValueError(f"{file.url} is {page.shape[0]}x{page.shape[1]} (height x width) and the array "
                                 f"{self.shape[1]}x{self.shape[2]}, the size of its first file {self._files[0].url}: "
                                 "an array has one shape and this snippet places nothing on a canvas, so choose "
                                 "files of one size with the glob")
            img = _rows(page, data, file.url, r0, r1)
        if self._components:
            ids, n = _components(img)
            if n > np.iinfo(self.dtype).max:
                raise ValueError(f"{file.url} holds {n} components, more than params.dtype {self.dtype} can number; "
                                 f"choose one of {DTYPES} that holds them, or leave params.dtype out")
            img = ids.astype(self.dtype)
        elif img.dtype != self.dtype:
            if self._declared is None or img.dtype.itemsize > self.dtype.itemsize:
                why = (f"params.dtype {self.dtype}" if self._declared is not None else
                       f"{self.dtype}, the type of its first file {self._files[0].url}")
                raise ValueError(
                    f"{file.url} is of {img.dtype} and the array of {why}. The folder mixes 8 and 16 bits: "
                    "params.dtype: uint16 returns the files of fewer bits in that type, values unchanged; for id "
                    "masks whose values are not one id per object, params.components: true returns an id per "
                    "connected component of one stored value instead")
            img = img.astype(self.dtype)            # fewer bits than the array: the same numbers
        return img


def _chosen(own: dict[Key, _File], partner: dict[Key, _File] | None, leave_out: list[str], count: int | None,
            pair: tuple[str, str] | None) -> list[_File]:
    """The array's files in plane order: those the urls choose, by key, without what `leave_out` names. A file of
    0 bytes, the partner of one, or a file without a partner raises when `leave_out` does not name its kind."""
    order = sorted(own)
    kinds: dict[str, list[_File]] = {"empty": [], "partner": [], "unpaired": []}
    kept: list[_File] = []
    for key in order:
        file = own[key]
        if file.size == 0:
            kinds["empty"].append(file)
        elif partner is not None and key in partner and partner[key].size == 0:
            kinds["partner"].append(file)
        elif partner is not None and key not in partner:
            kinds["unpaired"].append(file)
        else:
            kept.append(file)
    other = f"the params.pair folder ({pair[1]!r})" if pair else ""
    found = []
    if kinds["empty"]:
        found.append(f"{len(kinds['empty'])} of 0 bytes in the zip's directory: "
                     f"{_some([f.name for f in kinds['empty']])}")
    if kinds["partner"]:
        found.append(f"{len(kinds['partner'])} whose same-named file in {other} has 0 bytes: "
                     f"{_some([f.name for f in kinds['partner']])}")
    if kinds["unpaired"]:
        found.append(f"{len(kinds['unpaired'])} without a same-named file in {other}: "
                     f"{_some([f.name for f in kinds['unpaired']])}")
    said = f"the urls choose {len(own)} files: " + "; ".join(found) + f"; {len(kept)} files remain"
    needed = [kind for kind, key in (("empty", "empty"), ("empty", "partner"), ("unpaired", "unpaired"))
              if kinds[key] and kind not in leave_out]
    if needed:
        needed = list(dict.fromkeys(needed))
        raise ValueError(
            f"{said}. A file that cannot be read, or has no partner, is not a plane: params.leave_out: "
            f"{sorted(set(leave_out) | set(needed))} leaves these out ('empty': the 0-byte files and the files whose "
            "partner has 0 bytes; 'unpaired': the files without a partner). Give the array it pairs with the same "
            "params.leave_out and the mirrored params.pair, and both the same params.count")
    if not kept:
        raise ValueError(f"no file is left: {said}" if found else "the urls choose no file")
    if count is not None and len(kept) != count:
        raise ValueError(f"the array has {len(kept)} planes, not params.count {count}"
                         + (f": {said}" if found else f": the urls choose {len(own)} files")
                         + ". The listing changed, or the binding is wrong")
    return kept


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    components, dtype, count, pair, leave_out = (p.get(k) for k in ("components", "dtype", "count", "pair",
                                                                    "leave_out"))
    if components is not None and not isinstance(components, bool):
        raise ValueError(f"params.components must be true or false (the default: the stored values), got "
                         f"{components!r}")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {DTYPES}, got {dtype!r}")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if pair is not None and not (isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                                 and all(isinstance(v, str) and v for v in pair)):
        raise ValueError(f"params.pair must be [this, other], two different parts of the url such as "
                         f"['/output/', '/input/'], got {pair!r}")
    if leave_out is None:
        leave_out = []
    if not (isinstance(leave_out, list) and len(set(map(str, leave_out))) == len(leave_out)
            and all(v in LEAVE_OUT for v in leave_out)):
        raise ValueError(f"params.leave_out must be a list of {LEAVE_OUT}, got {leave_out!r}")
    if "unpaired" in leave_out and pair is None:
        raise ValueError("params.leave_out names 'unpaired', which needs params.pair: the partner folder")
    if not src.urls:
        raise ValueError("no urls: a url is `<zip url>::<member glob>`")
    zips = _Zips(io)
    partner = None
    if pair is not None:
        for url in src.urls:
            if url.count(pair[0]) != 1:
                raise ValueError(f"{url}: params.pair[0] {pair[0]!r} must occur exactly once in the url, found "
                                 f"{url.count(pair[0])} times; the url with params.pair[1] {pair[1]!r} in its place "
                                 "is the partner folder")
        partner = zips.files([url.replace(pair[0], pair[1]) for url in src.urls], pair[1],
                             "the partner that params.pair names")
    own = zips.files(src.urls, pair[0] if pair else None, "the url")
    files = _chosen(own, partner, leave_out, count, (pair[0], pair[1]) if pair else None)
    return _Planes(io, files, bool(components), dtype)
