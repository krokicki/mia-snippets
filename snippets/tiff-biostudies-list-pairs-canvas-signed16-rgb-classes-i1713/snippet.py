"""Large single-page grey 16-bit TIFF montages and their RGB colour-coded mask TIFFs, as the rows of one
tab-separated BioStudies annotation list pair them (`Files` the mask, `source_image` the image it belongs to),
read as two zyx arrays: a pair per z plane, ordered by the image's path.

The url is the list. The files are found through it alone, never through a directory index, so a file that the
host's index leaves out is a plane like any other. `params.array` says which side an array is: 'images' or
'labels'. Two arrays with the same `rows`, `drop` and `count` hold the same pairs in the same order.

The files differ in height and width: every plane has `params.canvas` [height, width], the file's pixels
unchanged from the plane's origin (row 0, column 0) and 0 beyond them; an image and its mask lie at the same
place, and a mask is checked against the height and width of its image when it is read.

images: uncompressed 16-bit files of either byte order whose rows lie in the file one after another, read by the
byte range of the rows asked for. The array is int16. A file of signed samples (SampleFormat 2) is returned as
stored. An ImageJ file of unsigned samples that carries ImageJ's calibration of signed 16-bit values (cf=0,
c0=-32768, c1=1: value = stored - 32768) is returned with that calibration applied, which no value clips or
wraps. Any other file raises.

labels: 8-bit RGB files in strips, deflated or not, of which only the strips of the rows asked for are read and
inflated. The array is uint8: the place of a pixel's colour in `params.classes`. A colour that is not in it
raises with the colours of that plane counted.

`open_array` reads the list and the header of the first plane's file; `read` reads the files of the planes it
is asked for.
"""
import zlib
from collections import Counter, OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

MASKS, IMAGES = "Files", "source_image"     # the columns of a BioStudies annotation list
NAMED = 3               # cells or files an error names of many
SHAPES = 12             # shapes the error of a missing canvas lists
COLOURS = 12            # colours an error lists of a plane
PROBE = 4096            # the first bytes of a file asked for ahead of measuring (the job then holds its first block)
BATCH = 64              # files asked for at once when measuring
BAND = 1 << 22          # pixels of a mask that are inflated and turned into ids at a time
HEADS = 8               # mask headers kept (each holds a file offset and a length per strip)
SAME = 1e-3             # pixel sizes that differ by less, relatively, are one size
UNITS = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
         "mm": 1e6, "cm": 1e7}                      # ImageJ's `unit`, lower case, in nm
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
PAIRED = "on the images and on the labels alike"


class _NotHeld(ValueError):
    """The list names a file that its host does not hold (HTTP 404 or 410)."""


class _Image(NamedTuple):
    height: int
    width: int
    stored: np.dtype                    # the samples in the file, with their byte order
    offset: int                         # of the first row in the file
    signed: bool                        # stored signed; else unsigned with ImageJ's signed 16-bit calibration
    nm: dict[str, float] | None         # the pixel size the file states

    def said(self) -> str:
        kind = "int16" if self.signed else "ImageJ uint16 calibrated as signed (stored - 32768)"
        return f"{kind}, {'big' if self.stored.byteorder == '>' else 'little'}-endian"


class _Mask(NamedTuple):
    height: int
    width: int
    strip: int                          # rows per strip
    offsets: np.ndarray                 # of each strip in the file
    lengths: np.ndarray                 # of each strip in the file, in bytes
    deflated: bool


# ---- the list

def _few(values: list[str]) -> str:
    return ", ".join(repr(v) for v in values[:NAMED]) + (", ..." if len(values) > NAMED else "")


def _pairs(io: IO, url: str) -> list[tuple[str, str]]:
    """(image, mask) for every row of the annotation list at `url`, as its cells name them."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url}: this snippet takes the url of one tab-separated BioStudies annotation list (a "
                         "plain file), not a glob, a zip member or a folder")
    data = io.fetch(url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = [line.split("\t") for line in data.decode("utf-8-sig").splitlines() if line.strip()]
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r})") from None
    if not lines or (len(lines[0]) == 1 and lines[0][0].lstrip()[:1] in ("[", "{")):
        start = "\t".join(lines[0])[:40] if lines else ""
        raise ValueError(f"{url} is not a tab-separated file list (it starts {start!r}); BioStudies keeps each "
                         "list as .json and as .tsv: give the .tsv")
    header = [c.strip() for c in lines[0]]
    rows = lines[1:]
    if MASKS not in header or IMAGES not in header or len(set(header)) != len(header):
        offers = "; ".join(f"{name!r} (first {_few([r[i] for r in rows if i < len(r)])})"
                           for i, name in enumerate(header))
        raise ValueError(f"{url} is not an annotation list of pairs: this snippet takes a list with the columns "
                         f"{MASKS!r} (the mask) and {IMAGES!r} (the image it belongs to), each once. Its columns "
                         f"are {offers}")
    at, mask = header.index(IMAGES), header.index(MASKS)
    pairs = []
    for n, cells in enumerate(rows):
        if len(cells) > len(header) or len(cells) <= max(at, mask) or not cells[at] or not cells[mask]:
            raise ValueError(f"{url}: non-empty line {n + 2} has {len(cells)} cells for the columns {header}, or "
                             f"names no file in {MASKS!r} or {IMAGES!r}: {cells}")
        pairs.append((cells[at], cells[mask]))
    if not pairs:
        raise ValueError(f"{url} names no file: it holds only the column names {header}")
    return pairs


def _holds(pairs: list[tuple[str, str]]) -> str:
    """The folders of the rows' images with their row counts, and the first and last image."""
    folders = Counter(image.rsplit("/", 1)[0] + "/" if "/" in image else "" for image, _ in pairs)
    names = sorted(image for image, _ in pairs)
    return (", ".join(f"{folder!r} ({n} row{'s' * (n != 1)})" for folder, n in sorted(folders.items()))
            + f"; first {names[0]!r}, last {names[-1]!r}")


def _patterns(value: object, param: str) -> list[str]:
    value = [value] if isinstance(value, str) else value
    if not isinstance(value, list) or not value or not all(isinstance(p, str) and p for p in value):
        raise ValueError(f"params.{param} must be an fnmatch pattern over the {IMAGES!r} cells (the images' paths "
                         f"as the list names them) or a list of such patterns, got {value!r}")
    return value


def _chosen(pairs: list[tuple[str, str]], rows: object, drop: object, url: str) -> list[tuple[str, str]]:
    """The pairs that params.rows keeps and params.drop does not leave out, ordered by the image's path."""
    for param, value in (("rows", rows), ("drop", drop)):
        if value is None:
            continue
        hit = [False] * len(pairs)
        for p in _patterns(value, param):
            plain = not any(ch in p for ch in "*?[")            # a whole cell
            one = [image == p if plain else fnmatchcase(image, p) for image, _ in pairs]
            if not any(one):
                raise ValueError(f"params.{param}: no row{' left' if param == 'drop' and rows is not None else ''}"
                                 f" of {url} has an image ({IMAGES!r} cell) that matches {p!r} (fnmatch, case-"
                                 "sensitive, `*` also crosses `/`; a pattern without `*`, `?` or `[` is a whole "
                                 f"cell). The {len(pairs)} rows hold: {_holds(pairs)}")
            hit = [a or b for a, b in zip(hit, one)]
        pairs = [pair for pair, h in zip(pairs, hit) if h == (param == "rows")]
        if not pairs:
            raise ValueError(f"params.{param} leaves no row of {url}")
    for side, name in ((0, IMAGES), (1, MASKS)):
        twice = [cell for cell, n in Counter(pair[side] for pair in pairs).items() if n > 1]
        if twice:
            raise ValueError(f"{url}: {len(twice)} files are named by several rows in column {name!r} ({_few(twice)}"
                             "), and a file is one plane of one pair. Keep one row of each with params.rows or "
                             f"params.drop, {PAIRED}")
    return sorted(pairs)        # by the image's path, in code point order: 'KdGFP/' lies before 'kCALM/'


def _url(list_url: str, cell: str) -> str:
    """The url of the file a cell names: its path, percent-encoded, below the submission's Files/ folder when
    the list lies below one (a BioStudies list names its files from there), else below the list's own folder."""
    at = list_url.rfind("/Files/")
    root = list_url[:at + len("/Files/")] if at >= 0 else list_url[:list_url.rfind("/") + 1]
    parts = cell.split("/")
    if any(s in ("", ".", "..") for s in parts) or "::" in cell or ":" in parts[0]:
        raise ValueError(f"{list_url}: the cell {cell!r} is not the path of a file below {root}")
    return root + "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in cell.encode())


# ---- the files

@contextmanager
def _file(io: IO, url: str, whole: bool) -> Iterator[BinaryIO]:
    """The file at `url`, read by range. `whole`: a small file (a mask) is fetched whole where its host serves
    no ranges; an image never is."""
    try:
        try:
            fh = io.open(url)
        except NeedsFetch:
            if not whole:
                raise
            fh = open(io.fetch(url), "rb")
    except Exception as e:
        if getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
            raise _NotHeld(f"{url}: the list names this file and its host does not hold it (HTTP "
                           f"{e.response.status_code}). Leave its pair out with params.drop, {PAIRED}") from e
        raise
    with fh:
        yield fh


def _strips(page: tifffile.TiffPage) -> tuple[np.ndarray, np.ndarray]:
    return np.asarray(page.dataoffsets, np.int64), np.asarray(page.databytecounts, np.int64)


def _imagej(page: tifffile.TiffPage) -> dict[str, str] | None:
    """The key=value lines of an ImageJ file's description; None for a file ImageJ did not write."""
    text = page.tags["ImageDescription"].value if "ImageDescription" in page.tags else None
    if not isinstance(text, str) or not text.startswith("ImageJ="):
        return None
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _pixel_nm(page: tifffile.TiffPage, ij: dict[str, str] | None) -> dict[str, float] | None:
    """The pixel size a page states: pixels per ImageJ `unit`, else per centimetre or inch (ResolutionUnit)."""
    try:
        (xn, xd), (yn, yd) = page.tags["XResolution"].value, page.tags["YResolution"].value
        if ij is not None and "unit" in ij:
            per = UNITS.get(ij["unit"].strip().lower())
        else:
            per = {2: 2.54e7, 3: 1e7}.get(int(page.tags["ResolutionUnit"].value) if "ResolutionUnit" in page.tags else 2)
        if per is None or min(xn, xd, yn, yd) <= 0:
            return None
        return {"y": per * yd / yn, "x": per * xd / xn}
    except (KeyError, TypeError, ValueError):
        return None


def _image_head(fh: BinaryIO, url: str) -> _Image:
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]
        pages, shape, dtype = len(tif.pages), tuple(page.shape), np.dtype(page.dtype)
        said = f"a TIFF of {pages} page{'s' * (pages != 1)}, the first {dtype} {shape}"
        if pages != 1 or len(shape) != 2 or page.photometric != 1 or dtype.kind not in "iu" or dtype.itemsize != 2:
            raise ValueError(f"{url}: {said}, photometric {int(page.photometric)}; this snippet reads images of "
                             "one page with one 16-bit whole number a pixel (YX, MINISBLACK). Leave its pair out "
                             f"with params.drop, {PAIRED}")
        offsets, lengths = _strips(page)
        size = fh.seek(0, 2)
        if page.compression != 1 or page.fillorder != 1 or page.bitspersample != 16 or page.is_tiled \
                or (offsets[1:] != offsets[:-1] + lengths[:-1]).any() or lengths.sum() != shape[0] * shape[1] * 2 \
                or offsets[0] + lengths.sum() > size:
            raise ValueError(f"{url}: {said}, compression {int(page.compression)}, in {len(offsets)} strips or "
                             f"tiles of {int(lengths.sum())} bytes from offset {int(offsets[0])} of a file of "
                             f"{size}: this snippet reads images whose rows lie in the file uncompressed, one "
                             f"after another, by byte range. Leave its pair out with params.drop, {PAIRED}")
        ij = _imagej(page)
        if dtype.kind == "u":
            try:
                signed16 = ij is not None and int(ij["cf"]) == 0 and float(ij["c0"]) == -32768 and float(ij["c1"]) == 1
            except (KeyError, ValueError):
                signed16 = False
            if not signed16:
                keys = {k: ij.get(k) for k in ("cf", "c0", "c1")} if ij is not None else "no ImageJ description"
                raise ValueError(f"{url}: {said} of unsigned samples without ImageJ's calibration of signed 16-bit "
                                 f"values (cf=0, c0=-32768, c1=1; the file says {keys}). The array is int16: signed "
                                 "files as stored and ImageJ's calibrated ones as stored - 32768; an unsigned file "
                                 "without that calibration has values no int16 holds. Leave its pair out with "
                                 f"params.drop, {PAIRED}")
        return _Image(shape[0], shape[1], dtype.newbyteorder(tif.byteorder), int(offsets[0]), dtype.kind == "i",
                      _pixel_nm(page, ij))


def _mask_head(fh: BinaryIO, url: str) -> _Mask:
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]
        pages, shape, dtype = len(tif.pages), tuple(page.shape), np.dtype(page.dtype)
        strip = int(page.rowsperstrip) if not page.is_tiled else 0
        offsets, lengths = _strips(page)
        if pages != 1 or len(shape) != 3 or shape[2] != 3 or dtype != np.uint8 or page.photometric != 2 \
                or page.planarconfig != 1 or page.compression not in (1, 8, 32946) or page.predictor != 1 \
                or page.fillorder != 1 or strip < 1 or len(offsets) != -(-shape[0] // strip):
            raise ValueError(f"{url}: a TIFF of {pages} page{'s' * (pages != 1)}, the first {dtype} {shape}, "
                             f"photometric {int(page.photometric)}, compression {int(page.compression)}, predictor "
                             f"{int(page.predictor)}, {'tiles' if page.is_tiled else f'{len(offsets)} strips'}; "
                             "this snippet reads masks of one page of 8-bit RGB pixels (YXS, samples interleaved) "
                             "in strips, deflated or uncompressed, without a predictor. Leave its pair out with "
                             f"params.drop, {PAIRED}")
        return _Mask(shape[0], shape[1], min(strip, shape[0]), offsets, lengths, page.compression != 1)


def _keys(rgb: np.ndarray) -> np.ndarray:
    """One number a pixel for its colour: r, g and b as the three bytes of it."""
    return (rgb[..., 0].astype(np.uint32) << 16) | (rgb[..., 1].astype(np.uint32) << 8) | rgb[..., 2]


def _colour(key: int) -> str:
    return f"({key >> 16}, {(key >> 8) & 255}, {key & 255})"


def _span(sel: int | slice, size: int) -> tuple[int, int, np.ndarray | None, bool]:
    """What an index or slice asks of an axis of `size`: the range [lo, hi) that holds it, the places within
    that range it takes (None: all of it, in order), and whether it was an index. IndexError as numpy raises."""
    idx = np.arange(size)[sel]
    if idx.ndim == 0:
        return int(idx), int(idx) + 1, None, True
    if idx.size == 0:
        return 0, 0, None, False
    lo, hi = int(idx.min()), int(idx.max()) + 1
    return lo, hi, None if idx.size == hi - lo and idx[0] == lo else idx - lo, False


def _same(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(abs(a[k] - b[k]) <= SAME * b[k] for k in "yx")


def _nm(nm: dict[str, float] | None) -> str:
    return "no pixel size" if nm is None else f"{nm['y']:.4g} x {nm['x']:.4g} nm"


class _Planes:
    """The chosen pairs, one z plane each: their images (`labels` False) or their masks as class ids."""

    def __init__(self, io: IO, images: list[str], masks: list[str], labels: bool, canvas: tuple[int, int] | None,
                 classes: list[int] | None):
        self._io, self._images, self._masks, self._labels = io, images, masks, labels
        self._classes = classes                                 # the colour keys, the k-th being id k
        self._image_heads: dict[int, _Image] = {}               # plane -> the header of its image, checked
        self._mask_heads: OrderedDict[int, _Mask] = OrderedDict()   # the last masks' headers, checked
        self.axes = "zyx"
        self.dtype = np.dtype(np.uint8 if labels else np.int16)
        self.access = "chunk"       # an image costs the rows asked for, a mask the strips of those rows
        self.voxel_size_nm = None
        self.shape = (len(images), 0, 0)
        if labels:
            first = self._head(masks[0], True)
        else:
            first = self._head(images[0], False)
            self.voxel_size_nm = first.nm       # the masks state none
        if canvas is None:
            if len(images) > 1:
                raise ValueError(self._measured())
            canvas = (first.height, first.width)        # one pair is read at its own shape
        self.shape = (len(images), *canvas)
        if labels and classes is None:
            raise ValueError(self._classes_needed())
        self._plane(0)

    # -- headers

    def _head(self, url: str, mask: bool) -> _Image | _Mask:
        with _file(self._io, url, mask) as fh:
            start = fh.read(4)
            if start not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
                raise ValueError(f"{url}: not a TIFF (it starts {start!r}). Leave its pair out with params.drop, "
                                 f"{PAIRED}")
            fh.seek(0)
            return _mask_head(fh, url) if mask else _image_head(fh, url)

    def _plane(self, k: int) -> _Image | _Mask:
        """The header of plane k's file, checked against the array: it fits the canvas; an image states the
        array's pixel size; a mask has its image's height and width."""
        heads = self._mask_heads if self._labels else self._image_heads
        if k in heads:
            if self._labels:
                self._mask_heads.move_to_end(k)
            return heads[k]
        url = (self._masks if self._labels else self._images)[k]
        head = self._head(url, self._labels)
        if head.height > self.shape[1] or head.width > self.shape[2]:
            raise ValueError(f"{url}: {head.height} x {head.width} does not fit params.canvas "
                             f"{list(self.shape[1:])} (height, width): nothing is cropped. Give a canvas of at "
                             f"least [{max(head.height, self.shape[1])}, {max(head.width, self.shape[2])}], or "
                             f"leave the pair out with params.drop, {PAIRED}")
        if self._labels:
            image = self._image_heads.get(k) or self._head(self._images[k], False)
            self._image_heads[k] = image
            if (image.height, image.width) != (head.height, head.width):
                raise ValueError(f"{url}: {head.height} x {head.width}, but the image its row names, "
                                 f"{self._images[k]}, is {image.height} x {image.width}: they are not on one "
                                 f"grid. Leave the pair out with params.drop, {PAIRED}")
            self._mask_heads[k] = head
            if len(self._mask_heads) > HEADS:
                self._mask_heads.popitem(last=False)
        else:
            if not _same(head.nm, self.voxel_size_nm):
                raise ValueError(f"{url}: its header states {_nm(head.nm)} a pixel, and the first plane's "
                                 f"({self._images[0]}) {_nm(self.voxel_size_nm)}, which is the array's: an array "
                                 f"has one pixel size. Leave the pair out with params.drop, {PAIRED}, and bind it "
                                 "as arrays of its own with params.rows")
            self._image_heads[k] = head
        return head

    def _measured(self) -> str:
        """Why the open fails without a canvas: the header of every chosen file of this array's side, and the
        canvas that holds them."""
        io, n = self._io, len(self._images)
        urls = self._masks if self._labels else self._images
        many = getattr(io, "read_many", None)
        heads: list[tuple[str, _Image | _Mask]] = []
        gone: list[str] = []
        unread: list[str] = []
        for i in range(0, n, BATCH):
            batch = urls[i:i + BATCH]
            try:
                if many:                # ahead and at once: the block that holds each file's first IFD
                    try:
                        starts = many([(u, 0, PROBE) for u in batch])
                        far = []
                        for u, s in zip(batch, starts):
                            if s and s[:4] in (b"II*\x00", b"MM\x00*"):
                                at = int.from_bytes(s[4:8], "little" if s[:2] == b"II" else "big")
                                if at >= PROBE:
                                    far.append((u, at, at + 16))
                        if far:
                            many(far)
                    except NeedsFetch:
                        pass
                for url in batch:
                    try:
                        heads.append((url, self._head(url, self._labels)))
                    except _NotHeld:
                        gone.append(url)
                    except ValueError as e:
                        unread.append(str(e))
            except BudgetExceeded as e:
                held = (f"[{max(h.height for _, h in heads)}, {max(h.width for _, h in heads)}]" if heads
                        else "none")
                raise BudgetExceeded(
                    f"the job's byte cap ended the measuring of the {n} chosen files for a missing params.canvas "
                    f"after {len(heads)} of them (the canvas that holds those: {held}). A file costs the 1 MiB "
                    "block of its header (two for an image whose header lies at its end): measure on the labels, "
                    f"or choose fewer rows with params.rows. {e}") from e
        bad = ""
        if gone:
            bad += (f" {len(gone)} of them the host does not hold (HTTP 404; first {gone[0]}): leave their pairs "
                    f"out with params.drop, {PAIRED}.")
        if unread:
            bad += f" {len(unread)} of them are not read: " + " ".join(f"{e}." for e in unread[:8])
        if not heads:
            return f"{n} pairs are chosen (first {urls[0]}) and none of their files is read.{bad}"
        shapes = Counter((h.height, h.width) for _, h in heads).most_common()
        hs, ws = [h.height for _, h in heads], [h.width for _, h in heads]
        said = (f"{n} pairs are chosen (first {urls[0]}, last {urls[-1]}) and params.canvas is missing: [height, "
                "width] of the plane every pair gets, its file from the plane's origin and 0 beyond it. By their "
                f"headers the {len(heads)} {'masks' if self._labels else 'images'} are {min(hs)} to {max(hs)} high "
                f"and {min(ws)} to {max(ws)} wide, in {len(shapes)} shape{'s' * (len(shapes) != 1)}: set "
                f"params.canvas to [{max(hs)}, {max(ws)}], {PAIRED}. The shapes [Y, X], most frequent first: "
                + ", ".join(f"[{y}, {x}] ({c} file{'s' * (c != 1)})" for (y, x), c in shapes[:SHAPES])
                + (", ..." if len(shapes) > SHAPES else "") + ".")
        if not self._labels:
            kinds = Counter(h.said() for _, h in heads).most_common()
            sizes: dict[str, list[str]] = {}
            for url, h in heads:
                sizes.setdefault(_nm(h.nm), []).append(url)
            ranked = sorted(sizes.items(), key=lambda item: -len(item[1]))
            said += (" The images are " + ", ".join(f"{k} ({c})" for k, c in kinds) + ". They state "
                     + "; ".join(f"{size} a pixel ({len(us)} file{'s' * (len(us) != 1)}"
                                 + (f": {', '.join(us[:NAMED])}{', ...' * (len(us) > NAMED)}" if i else "") + ")"
                                 for i, (size, us) in enumerate(ranked)) + ".")
            if len(sizes) > 1:
                said += (" An array has one pixel size, its first plane's, and a plane whose file states another "
                         f"raises when it is read: leave the pairs of the other sizes out with params.drop, {PAIRED}"
                         ", and bind them as arrays of their own with params.rows.")
        return said + bad + " One pair alone (params.rows) is read at its own shape, without a canvas."

    # -- pixels

    def _image_box(self, k: int, lo: int, hi: int, x0: int, x1: int) -> np.ndarray:
        """Rows lo to hi, columns x0 to x1 of plane k's image, as much of them as the file has."""
        head, url = self._plane(k), self._images[k]
        hi, x1 = min(hi, head.height), min(x1, head.width)
        if lo >= hi or x0 >= x1:
            return np.zeros((0, 0), self.dtype)
        first, count = lo * head.width + x0, (hi - 1 - lo) * head.width + x1 - x0
        with _file(self._io, url, False) as fh:
            fh.seek(head.offset + 2 * first)
            data = fh.read(2 * count)
        if len(data) != 2 * count:
            raise ValueError(f"{url}: the file ends inside its rows {lo} to {hi} ({head.height} x {head.width}, "
                             f"{head.said()})")
        run = np.frombuffer(data, head.stored)      # from the first pixel asked for to the last, row after row
        box = np.lib.stride_tricks.as_strided(run, (hi - lo, x1 - x0), (2 * head.width, 2), writeable=False)
        if head.signed:
            return box.astype(np.int16)
        # ImageJ's calibration, value = stored - 32768: for every unsigned 16-bit number that is the signed
        # number with the same bits but the top one flipped, so nothing clips or wraps
        return (box.astype(np.uint16) ^ np.uint16(0x8000)).view(np.int16)

    def _rgb(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo to hi of plane k's mask as its file holds them, (rows, width, 3): the strips of those rows."""
        head, url = self._plane(k), self._masks[k]
        a, b = lo // head.strip, -(-hi // head.strip)
        start = int(head.offsets[a:b].min())
        with _file(self._io, url, True) as fh:
            fh.seek(start)
            data = fh.read(int((head.offsets[a:b] + head.lengths[a:b]).max()) - start)
        rows = np.empty(((b - a) * head.strip, head.width, 3), np.uint8)
        for s in range(a, b):
            at, n = int(head.offsets[s]) - start, min(head.strip, head.height - s * head.strip)
            piece = data[at:at + int(head.lengths[s])]
            try:
                piece = zlib.decompress(piece) if head.deflated else piece
            except zlib.error as e:
                raise ValueError(f"{url}: strip {s} (rows from {s * head.strip}) does not inflate: {e}") from None
            if len(piece) != n * head.width * 3:
                raise ValueError(f"{url}: strip {s} (rows from {s * head.strip}) holds {len(piece)} bytes, not the "
                                 f"{n * head.width * 3} of {n} rows of {head.width} RGB pixels")
            rows[(s - a) * head.strip:(s - a) * head.strip + n] = np.frombuffer(piece, np.uint8).reshape(n, head.width, 3)
        return rows[lo - a * head.strip:hi - a * head.strip]

    def _bands(self, k: int, lo: int, hi: int) -> Iterator[tuple[int, np.ndarray]]:
        """Rows lo to hi of plane k's mask, BAND pixels at a time: (first row, its rows as RGB)."""
        head = self._plane(k)
        step = max(1, BAND // head.width)
        for at in range(lo, hi, step):
            yield at, self._rgb(k, at, min(at + step, hi))

    def _counted(self, k: int) -> list[tuple[int, int]]:
        """Every colour of plane k's mask with its number of pixels, most frequent first."""
        found: dict[int, int] = {}
        for _, rgb in self._bands(k, 0, self._plane(k).height):
            keys = _keys(rgb)
            left = np.ones(keys.shape, bool)
            for key in list(found)[:16]:
                hit = keys == key
                found[key] += int(np.count_nonzero(hit))
                left &= ~hit
            values, counts = np.unique(keys[left], return_counts=True)
            for value, count in zip(values.tolist(), counts.tolist()):
                found[value] = found.get(value, 0) + count
        return sorted(found.items(), key=lambda item: (-item[1], item[0]))

    def _colours(self, k: int) -> str:
        counted = self._counted(k)
        total = sum(n for _, n in counted)
        return (f"{self._masks[k]} holds {len(counted)} colour{'s' * (len(counted) != 1)} (r, g, b) in {total} "
                "pixels: " + ", ".join(f"{_colour(key)} {n} ({100 * n / total:.3g}%)" for key, n in counted[:COLOURS])
                + (", ..." if len(counted) > COLOURS else ""))

    def _classes_needed(self) -> str:
        return ("params.classes is needed on the labels: the colours [r, g, b] of the masks' classes, the k-th "
                "being class id k; the first is id 0, which is also what a plane holds beyond its file. Every "
                "colour the masks hold must be named: a pixel of another colour raises when it is read. The first "
                f"plane's mask {self._colours(0)}")

    def _mask_box(self, k: int, lo: int, hi: int, x0: int, x1: int) -> np.ndarray:
        """Rows lo to hi, columns x0 to x1 of plane k's mask as class ids, as much of them as the file has."""
        head = self._plane(k)
        hi, x1 = min(hi, head.height), min(x1, head.width)
        if lo >= hi or x0 >= x1:
            return np.zeros((0, 0), self.dtype)
        ids = np.zeros((hi - lo, x1 - x0), np.uint8)
        for at, rgb in self._bands(k, lo, hi):
            keys = _keys(rgb[:, x0:x1])
            part = ids[at - lo:at - lo + keys.shape[0]]
            named = 0
            for i, key in enumerate(self._classes):
                hit = keys == key
                named += int(np.count_nonzero(hit))
                if i:
                    part[hit] = i
            if named != keys.size:
                raise ValueError(f"{self._masks[k]}: {keys.size - named} pixels of rows {at} to {at + keys.shape[0]}"
                                 f", columns {x0} to {x1} have a colour that params.classes does not name ("
                                 + ", ".join(f"{i} = {_colour(key)}" for i, key in enumerate(self._classes))
                                 + f"). {self._colours(k)}. Name every colour that is a class in params.classes, "
                                 "or, where the mask is not of these classes (blended edges, another colour "
                                 f"code), leave its pair out with params.drop, {PAIRED}")
        return ids

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n, height, width = self.shape
        zs = range(n)[region.get("z", slice(None))]             # IndexError when out of range, like numpy
        lo, hi, rows, one_row = _span(region.get("y", slice(None)), height)
        x0, x1, columns, one_column = _span(region.get("x", slice(None)), width)
        box = self._mask_box if self._labels else self._image_box
        planes = []
        for k in ([zs] if isinstance(zs, int) else zs):
            plane = np.zeros((hi - lo, x1 - x0), self.dtype)
            if plane.size:
                part = box(k, lo, hi, x0, x1)
                plane[:part.shape[0], :part.shape[1]] = part
            if rows is not None:
                plane = plane[rows]
            if columns is not None:
                plane = plane[:, columns]
            planes.append(plane[0 if one_row else slice(None), 0 if one_column else slice(None)])
        if isinstance(zs, int):
            return planes[0]
        if not planes:
            shape = np.empty((hi - lo, x1 - x0), bool)[slice(None) if rows is None else rows][
                :, slice(None) if columns is None else columns].shape
            return np.zeros((0, *(s for s, one in zip(shape, (one_row, one_column)) if not one)), self.dtype)
        return np.stack(planes)


def _keys_of(classes: object) -> list[int]:
    ok = isinstance(classes, list) and 0 < len(classes) <= 256 and all(
        isinstance(c, list) and len(c) == 3 and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255
                                                    for v in c) for c in classes)
    if not ok:
        raise ValueError("params.classes must be a list of 1 to 256 colours [r, g, b], whole numbers 0 to 255, the "
                         f"k-th being class id k, got {classes!r}")
    keys = [(r << 16) | (g << 8) | b for r, g, b in classes]
    if len(set(keys)) != len(keys):
        raise ValueError(f"params.classes names a colour twice, and a colour is one class: {classes!r}")
    return keys


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is needed, the tab-separated annotation list, got {len(src.urls)}")
    side, count, canvas, classes = p.get("array"), p.get("count"), p.get("canvas"), p.get("classes")
    if side not in ("images", "labels"):
        raise ValueError(f"params.array is {'needed' if side is None else f'{side!r}'}: 'images' on the array of "
                         f"the images (the files of the list's column {IMAGES!r}, int16) or 'labels' on the array "
                         f"of their masks (column {MASKS!r}, class ids by params.classes)")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a whole number above 0, got {count!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two whole numbers above 0, got {canvas!r}")
    if classes is not None and side == "images":
        raise ValueError("params.classes is for the labels (the colours of the masks' classes); the images are "
                         "returned as int16 values")
    keys = None if classes is None else _keys_of(classes)
    url = src.urls[0]
    pairs = _chosen(_pairs(io, url), p.get("rows"), p.get("drop"), url)
    if count != len(pairs):
        raise ValueError(f"params.count is {'needed' if count is None else count}: the number of pairs, which pins "
                         f"the planes against a list that changes. The list gives {len(pairs)} (params.rows "
                         f"{p.get('rows')!r}, params.drop {p.get('drop')!r}): {_holds(pairs)}")
    return _Planes(io, [_url(url, image) for image, _ in pairs], [_url(url, mask) for _, mask in pairs],
                   side == "labels", None if canvas is None else (canvas[0], canvas[1]), keys)
