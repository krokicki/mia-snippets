"""Outlines kept one per line in headerless CSV files that sit beside the images they annotate, in a zip: each
CSV's outlines filled on its image's pixel grid as instance ids, one CSV per z plane.

Each url names one zip; `params.glob` picks the CSVs inside it. A line of a CSV is one closed outline,
`x1,y1,x2,y2,...` in pixels of the image `<same folder>/<same stem>.<params.image>`, x to the right and y down
from the image's top-left corner; lines are padded with empty fields to the longest line of their file. Only the
image's header is read (JPEG or BMP, told apart by its first bytes), for the plane's (Y, X); the planes are in
the order of the image names, which is the order a reader of those images stacks them in. `open_array` reads
each zip's directory and the first image's header; `read` parses and fills the CSVs of the planes it needs.
"""
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HEAD = 1 << 16      # bytes of an image inflated for its header before the whole member is read
SHOWN = 8           # names listed in an error before it is cut

File = tuple[ZipFile, str, str, str]    # an open zip, its url, the CSV member, the image member beside it


def _some(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _jpeg_frame(data: bytes) -> tuple[int, int] | None:
    """(Y, X) from the frame header in a JPEG's leading bytes; None when `data` holds none."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 9 > len(data):
                break
            return int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
        elif marker == 0xDA:                                        # start of scan: no frame header before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _grid(f: File) -> tuple[int, int]:
    """(Y, X) of the image beside a CSV, from its header; no pixel is decoded."""
    where = f"{f[1]}::{f[3]}"
    with f[0].open(f[3]) as fh:
        data = fh.read(HEAD)
        if data[:2] == b"\xff\xd8":
            yx = _jpeg_frame(data) or _jpeg_frame(data + fh.read())
        elif data[:2] == b"BM" and len(data) >= 26 and int.from_bytes(data[14:18], "little") >= 40:
            # BITMAPINFOHEADER or later: width, then height (negative for a top-down file), as int32
            yx = (abs(int.from_bytes(data[22:26], "little", signed=True)),
                  int.from_bytes(data[18:22], "little", signed=True))
        else:
            raise ValueError(f"{where} is not a JPEG or a BMP with a 40-byte or later header (starts "
                             f"{data[:4]!r}); this snippet takes the grid from those two only")
    if yx is None or yx[0] <= 0 or yx[1] <= 0:
        raise ValueError(f"{where}: no usable height and width in its header ({yx})")
    return yx


def _outlines(text: str, where: str, yx: tuple[int, int]) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """(1-based line number, xs, ys) of every line of a CSV that holds an outline."""
    found: list[tuple[int, np.ndarray, np.ndarray]] = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = [t.strip() for t in line.split(",")]
        while fields and not fields[-1]:        # the padding to the file's longest line
            fields.pop()
        if not fields:                          # an empty line, or one that is all padding: no outline
            continue
        try:
            v = np.array([float(t) for t in fields])
        except ValueError:
            bad = next(t for t in fields if not _is_number(t))
            raise ValueError(f"{where} line {number}: field {bad!r} is not a number. This snippet reads files "
                             "without a header row whose every line is x1,y1,x2,y2,... of one outline, padded "
                             f"at its end only; the line starts {line[:60]!r}") from None
        if not np.isfinite(v).all():
            raise ValueError(f"{where} line {number}: a coordinate that is not finite")
        if len(v) % 2 or len(v) < 6:
            raise ValueError(f"{where} line {number}: {len(v)} numbers; an outline is three or more x,y pairs")
        xs, ys = v[0::2], v[1::2]
        if xs.min() < 0 or ys.min() < 0 or xs.max() > yx[1] or ys.max() > yx[0]:
            raise ValueError(f"{where} line {number}: x {xs.min():g}..{xs.max():g}, y {ys.min():g}..{ys.max():g} "
                             f"leave the image's {yx[1]} x {yx[0]} pixels (X x Y); the numbers must be pixels "
                             "of the image beside the CSV, x first")
        if number > 65535:
            raise ValueError(f"{where}: more than 65535 lines do not fit uint16 ids")
        found.append((number, xs, ys))
    return found


def _is_number(t: str) -> bool:
    try:
        float(t)
    except ValueError:
        return False
    return True


def _fill(xs: np.ndarray, ys: np.ndarray, yx: tuple[int, int]) -> tuple[int, int, np.ndarray]:
    """(y0, x0, mask) of the pixels whose centre the closed outline encloses (even-odd rule); xs, ys in pixels
    from the image's top-left corner, pixel (r, c) spanning [c, c + 1) x [r, r + 1)."""
    x0, y0 = int(np.floor(xs.min())), int(np.floor(ys.min()))
    x1, y1 = min(int(np.ceil(xs.max())), yx[1]), min(int(np.ceil(ys.max())), yx[0])
    py, px = np.mgrid[y0:y1, x0:x1] + 0.5
    mask = np.zeros(py.shape, bool)
    for xa, ya, xb, yb in zip(xs, ys, np.roll(xs, -1), np.roll(ys, -1)):    # the last vertex joins the first
        if ya != yb:
            mask ^= ((ya > py) != (yb > py)) & (px < xa + (xb - xa) * (py - ya) / (yb - ya))
    return y0, x0, mask


class _Outlines:
    def __init__(self, files: list[File], yx: tuple[int, int]):
        self._files, self._yx = files, yx
        self._last: tuple[int, np.ndarray] | None = None    # the last plane filled
        n = len(files)
        self.axes = "zyx" if n > 1 else "yx"
        self.shape = ((n,) if n > 1 else ()) + yx
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # neither the CSVs nor the image headers read here give a pixel size
        self.access = "plane"           # one CSV per plane: any y/x region costs filling that whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0)[y, x]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[y, x]    # IndexError like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        return np.empty((0, *np.empty(self._yx, self.dtype)[y, x].shape), self.dtype)   # an empty z range

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._ids(k))
        return self._last[1]

    def _ids(self, k: int) -> np.ndarray:
        """The outlines of CSV k filled on its image's grid, uint16 (Y, X); 0 where there is none."""
        f = self._files[k]
        if k and _grid(f) != self._yx:              # the coordinates are pixels of THIS image
            raise ValueError(f"{f[1]}::{f[3]} is {_grid(f)} (Y, X), not the array's {self._yx}; all images of "
                             "one array must agree")
        where = f"{f[1]}::{f[2]}"
        try:
            text = f[0].read(f[2]).decode("utf-8-sig")      # zipfile inflates the member and checks its CRC
        except UnicodeDecodeError as e:
            raise ValueError(f"{where} is not text ({e})") from None
        out = np.zeros(self._yx, np.uint16)
        masks = [(number, *_fill(xs, ys, self._yx)) for number, xs, ys in _outlines(text, where, self._yx)]
        for number, y0, x0, mask in sorted(masks, key=lambda m: -int(m[3].sum())):  # largest first: the smaller
            out[y0:y0 + mask.shape[0], x0:x0 + mask.shape[1]][mask] = number        # outline is on top
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(names: list[str], suffix: str) -> str:
    """The folders of the members that end in `suffix`, with how many each holds: what a glob can choose from."""
    count = Counter(n.rsplit("/", 1)[0] + "/" if "/" in n else "" for n in names if n.lower().endswith(suffix))
    if not count:
        return f"the zip has no {suffix} member"
    shown = sorted(count.items())[:20]
    return (f"its {suffix} members are in: " + ", ".join(f"{d!r} ({k})" for d, k in shown)
            + (f" and {len(count) - 20} more folders" if len(count) > 20 else ""))


def _beside(names: list[str], csvs: list[str]) -> str:
    """The extensions of the members that share a CSV's folder and stem, with how many CSVs have each."""
    stems = {n[:-4] for n in csvs}
    count = Counter(n.rsplit(".", 1)[1] for n in names if "." in n and n.rsplit(".", 1)[0] in stems and n not in csvs)
    return ", ".join(f"{e!r} ({k})" for e, k in sorted(count.items())) or "nothing"


def open_array(src: Source, io: IO) -> Array:
    glob, image, pair_glob = src.params.get("glob"), src.params.get("image"), src.params.get("pair_glob")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a pattern over the CSV members such as 'set/train/*.csv', got {glob!r}")
    if not isinstance(image, str) or not image or "." in image or "/" in image:
        raise ValueError("params.image must be the extension, without the dot, of the image beside each CSV whose "
                         f"grid the outlines are filled on, such as 'jpg' or 'bmp'; got {image!r}")
    if pair_glob is not None and (not isinstance(pair_glob, str) or not pair_glob):
        raise ValueError(f"params.pair_glob must be the member pattern of the paired images, got {pair_glob!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the CSVs (at most one '::'); the pattern for "
                             "the CSVs inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io)
        names = [n for n in z.namelist() if not n.endswith("/")]
        csvs = [n for n in names if fnmatchcase(n, glob)]
        if not csvs:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(names, '.csv')}")
        other = [n for n in csvs if not n.endswith(".csv")]
        if other:
            raise ValueError(f"params.glob {glob!r} must pick the CSVs only (names ending '.csv'); in {url} it also "
                             f"matches {_some(other)}")
        have = set(names)
        images = {n[:-3] + image: n for n in csvs}              # image member -> its CSV
        missing = sorted(c for i, c in images.items() if i not in have)
        if missing:
            raise ValueError(f"{len(missing)} of the {len(csvs)} CSVs that {glob!r} matches in {url} have no "
                             f"'<stem>.{image}' beside them (params.image): {_some(missing)}. Beside the CSVs, "
                             f"by extension: {_beside(names, csvs)}")
        if pair_glob is not None:
            paired = {n for n in names if fnmatchcase(n, pair_glob)}
            if paired != set(images):
                raise ValueError(f"params.pair_glob {pair_glob!r} matches {len(paired)} members of {url} and the "
                                 f"CSVs' images are {len(images)}; they must be the same members. Matched without "
                                 f"a CSV: {_some(sorted(paired - set(images))) or 'none'}; images of a CSV not "
                                 f"matched: {_some(sorted(set(images) - paired)) or 'none'}")
        files += [(z, url, images[i], i) for i in sorted(images)]   # in the order of the image names
    return _Outlines(files, _grid(files[0]))
