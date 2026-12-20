"""Pictures that differ in height and width and their colour-coded class masks, members of one zip, where only
some pictures have a mask and a mask is found by its picture's file name without the extension, under any
extension (`dataset/JPEGImages/QZT_dj_042.jpg` with `dataset/SegmentationClassAug/QZT_dj_042.jpg`,
`.../JZT_gj_zg_061.png` with a `.png` or a `.jpg`). Two forms, for the raw array and the label array of a binding:

- without `params.masks`: the pictures, one per z plane with red, green and blue as the c axis (`zcyx`, uint8);
- with `params.masks`: the masks as class ids, one plane per picture (`zyx`, uint8): a pixel holds the position
  of its colour in the binding's `colours` table, counted from 1, and never the R, G, B samples.

The planes are the PICTURES `params.glob` chooses, sorted by member name as strings, that have a mask by
`params.masks` (the label form) or by `params.only_with` (the picture form, given the label's `masks`), less the
pictures `params.leave_out` names. A picture without a mask is no plane, never a plane of zeros, in either
form; `params.count` is the number of planes, so that a zip that changed is noticed.

What a file is, a PNG or a JPEG, is told by its first bytes and never by its name. A mask's colours are matched
exactly: a mask that is a lossy JPEG holds thousands of colours and raises, it is never rounded to a class.

A JPEG picture may carry an EXIF orientation: its pixels are stored turned and a viewer turns them back. Such a
picture raises until `params.orientation` says how it is read, `exif` (as displayed) or `stored`. A PNG picture
is read as stored whatever its eXIf chunk says: programs that turn a JPEG leave a PNG as it is.

An array has one shape, so every plane is `params.canvas` (height, width): a picture sits unchanged in the centre
of its plane, at row (height - h) // 2 and column (width - w) // 2, its mask the same, and the rest of the plane
is 0. A mask must have the height and width of its picture as it is read, checked at `read` on the picture's
header. Label id 0 is what no class covers: the plane around the mask, and the pixels of `params.background`.

Each url names one zip. `open_array` reads the zips' directories, and in the label form the first bytes of each
mask; nothing of a picture, once the params are given.
"""
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
PICTURE_KINDS = (0, 2, 4, 6)    # the PNG pictures read, at 8 bits
MASK_KINDS = (2, 6)     # the PNG masks read: RGB, and RGB with an alpha that is opaque everywhere
STEM = "{stem}"         # in params.masks: a picture's file name without its extension
ANY = ".*"              # at the end of params.masks: whatever extension the mask has
ORIENTATIONS = ("exif", "stored")
TURNED = (5, 6, 7, 8)   # EXIF orientations that swap height and width
MAX_CLASSES = 255       # ids are uint8 and 0 is no class
UNLISTED = 0xFFFF       # the table's value for a colour the binding does not list
SHOWN = 16              # colours named in an error; a file with more unlisted ones is not a colour-coded mask
LISTED = 12             # names or folders an error lists
HEAD = 1 << 16          # bytes of a file read first when only its header is wanted
TEXTS = (".txt", ".json", ".csv", ".yaml", ".yml", ".md")       # files that may say what the colours mean

Pair = tuple[ZipFile, str, str, str]    # (open zip, its url, picture member, mask member or ""): one z plane
# (PNG or JPEG, stored height, stored width, a JPEG's EXIF orientation 1..8, a PNG's, which is never applied)
Info = tuple[str, int, int, int, int]


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _key(colour: object, what: str) -> int:
    """One [r, g, b] colour as a 24-bit number (r << 16 | g << 8 | b)."""
    if not (isinstance(colour, list) and len(colour) == 3 and all(type(v) is int and 0 <= v <= 255 for v in colour)):
        raise ValueError(f"{what} must be [r, g, b] with integers 0..255, got {colour!r}")
    return colour[0] << 16 | colour[1] << 8 | colour[2]


def _keys(colours: object, background: object) -> tuple[list[int], int | None]:
    """(params.colours as 24-bit numbers, in id order from 1; params.background as one, or None)."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_CLASSES:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_CLASSES} [r, g, b] colours, the colour of "
                         f"class id 1 first, got {colours!r}")
    keys = [_key(c, f"params.colours[{k}]") for k, c in enumerate(colours)]
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice))
    ground = None if background is None else _key(background, "params.background")
    if ground in keys:
        raise ValueError(f"params.background {_rgb(ground)} is also params.colours[{keys.index(ground)}]; a "
                         "colour is a class or the background, not both")
    return keys, ground


def _pack(a: np.ndarray) -> np.ndarray:
    """(..., >= 3) uint8 samples as one 24-bit number per pixel, from the first three."""
    packed = a[..., 0].astype(np.uint32) << 16
    packed |= a[..., 1].astype(np.uint32) << 8
    packed |= a[..., 2]
    return packed


def _counted(packed: np.ndarray, most: int = SHOWN) -> str:
    """The colours of some pixels (24-bit numbers) with their pixel counts, the most frequent first."""
    keys, counts = np.unique(packed, return_counts=True)
    order = np.lexsort((keys, -counts))
    named = ", ".join(f"{_rgb(int(keys[k]))} ({int(counts[k])} px)" for k in order[:most])
    return named + (f", ... ({len(keys)} colours)" if len(keys) > most else "")


def _tiff_orientation(exif: bytes) -> int:
    """The Orientation (tag 0x0112) of the first IFD of an EXIF block (a TIFF header and its IFD), 1 when the
    block has none or is not readable: 1 is what a viewer takes then."""
    order = {b"II": "<", b"MM": ">"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return 1
    at = struct.unpack(order + "I", exif[4:8])[0]
    if at + 2 > len(exif):
        return 1
    for k in range(struct.unpack(order + "H", exif[at:at + 2])[0]):
        entry = exif[at + 2 + 12 * k:at + 14 + 12 * k]
        if len(entry) < 12:
            break
        if struct.unpack(order + "H", entry[:2])[0] == 0x0112:
            value = struct.unpack(order + "H", entry[8:10])[0]
            return value if 1 <= value <= 8 else 1
    return 1


def _jpeg_info(data: bytes) -> tuple[int, int, int] | None:
    """(stored height, stored width, EXIF orientation) from the segments before the image data of the JPEG whose
    first bytes are `data`, or None when its frame header (SOFn) lies past them."""
    i, turn = 2, 1
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width, turn
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            size = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\0\0":
                if i + 2 + size > len(data):
                    return None
                turn = _tiff_orientation(data[i + 10:i + 2 + size])
            i += 2 + size
    return None


def _png_info(data: bytes, name: str) -> tuple[int, int, int, int, int] | None:
    """(height, width, bit depth, colour type, EXIF orientation) of the PNG whose first bytes are `data`, from
    its chunks before the image data, or None when those go on past `data`."""
    if len(data) < 33 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    i = 33
    while True:
        if i + 8 > len(data):
            return None
        size, chunk = struct.unpack(">I4s", data[i:i + 8])
        if chunk in (b"IDAT", b"IEND"):
            return height, width, depth, kind, 1
        if chunk == b"eXIf":
            if i + 8 + size > len(data):
                return None
            return height, width, depth, kind, _tiff_orientation(data[i + 8:i + 8 + size])
        i += 12 + size


def _info(z: ZipFile, name: str, member: str) -> Info:
    """What a picture or a mask is by its first bytes, its stored size and its EXIF orientation, from its header:
    the start of the member is inflated, not the member."""
    with z.open(member) as fh:
        data = fh.read(HEAD)
        if data[:8] == PNG:
            found = _png_info(data, name) or _png_info(data + fh.read(), name)
            if found is None:
                raise ValueError(f"{name}: a PNG without image data")
            return "PNG", found[0], found[1], 1, found[4]
        if data[:3] != JPEG:
            raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r})")
        try:
            size = _jpeg_info(data) or _jpeg_info(data + fh.read())     # metadata longer than HEAD: read on
        except (ValueError, struct.error) as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return "JPEG", *size, 1


def _shown(info: Info, orientation: str | None) -> tuple[int, int]:
    """(height, width) of a picture as it is read: turned by its EXIF orientation under `exif`."""
    _, h, w, turn, _ = info
    return (w, h) if orientation == "exif" and turn in TURNED else (h, w)


def _turn(a: np.ndarray, turn: int) -> np.ndarray:
    """(Y, X, ...) stored pixels as a viewer shows them under EXIF orientation `turn`."""
    if turn == 2:
        return a[:, ::-1]
    if turn == 3:
        return a[::-1, ::-1]
    if turn == 4:
        return a[::-1]
    if turn == 5:
        return a.swapaxes(0, 1)                 # mirrored along the main diagonal
    if turn == 6:
        return a[::-1].swapaxes(0, 1)           # a quarter turn clockwise
    if turn == 7:
        return a[::-1, ::-1].swapaxes(0, 1)     # mirrored along the other diagonal
    if turn == 8:
        return a.swapaxes(0, 1)[::-1]           # a quarter turn counter-clockwise
    return a


def _undecided(name: str, info: Info) -> ValueError:
    h, w = info[1], info[2]
    return ValueError(f"{name}: the JPEG carries EXIF orientation {info[3]} (stored {h}x{w}, height x width; a "
                      f"viewer shows it {'turned, ' + str(w) + 'x' + str(h) if info[3] in TURNED else 'mirrored or upside down, same size'}"
                      f"). params.orientation says how such pictures are read: 'exif', as a viewer shows them, or "
                      "'stored', the pixels as they lie in the file; give the same to the raw and to its labels. "
                      "Which one the masks were drawn on is seen from their sizes: leave params.canvas out and "
                      "open says how many masks fit their picture under each")


def _mask_colours(z: ZipFile, name: str, member: str) -> np.ndarray:
    """A mask file decoded: (Y, X, 3 or 4) uint8, of which the first three samples are the colour. A fourth
    sample is 255 on every pixel, or this raises."""
    data = z.read(member)           # zipfile inflates the member and checks its CRC
    if data[:8] == PNG:
        depth, kind = struct.unpack(">BB", data[24:26])
        if depth != 8 or kind not in MASK_KINDS:
            raise ValueError(f"{name}: a {depth}-bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet "
                             "reads masks stored as 8-bit RGB (or RGB with an opaque alpha), one colour per class. "
                             "A palette PNG's ids are its stored indices and a grey PNG's are its values: other "
                             "snippets read those")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{name}: the PNG does not decode: {e}") from e
    elif data[:3] == JPEG:
        try:
            a = np.asarray(imagecodecs.jpeg_decode(data))
        except imagecodecs.JpegError as e:
            raise ValueError(f"{name}: the JPEG does not decode: {e}") from e
    else:
        raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r}); a mask is an 8-bit RGB picture")
    if a.ndim != 3 or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
        raise ValueError(f"{name}: decoded to {a.dtype} {a.shape}; a mask is an 8-bit RGB picture, one colour per "
                         "class")
    if a.shape[2] == 4:
        clear = a[..., 3] != 255
        if clear.any():
            raise ValueError(f"{name}: {int(clear.sum())} of the {clear.size} pixels are not opaque (alpha "
                             f"{int(a[..., 3][clear].min())}..{int(a[..., 3][clear].max())}), over the stored "
                             f"colours {_counted(_pack(a[clear]))}. An alpha sample is left out only where it is "
                             "255 on every pixel: a pixel that is not opaque is not the colour stored under it, "
                             "and no param reads it as a class")
    return a


def _picture(data: bytes, name: str, ignore_alpha: bool) -> np.ndarray:
    """The picture in `data` as uint8 (Y, X, 3) RGB as stored, a PNG or a JPEG by its first bytes. A grey picture
    is given as R = G = B. A PNG's alpha is left out when it is opaque everywhere, or when the binding says to
    ignore it."""
    if data[:8] == PNG:
        depth, kind = struct.unpack(">BB", data[24:26])
        if depth != 8 or kind not in PICTURE_KINDS:
            raise ValueError(f"{name}: a {depth}-bit {KINDS.get(kind, f'colour type {kind}')} PNG; the pictures "
                             "read are 8-bit grey, grey with alpha, RGB and RGB with alpha PNGs, and JPEGs")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{name}: the PNG does not decode: {e}") from e
        if a.ndim == 3 and a.shape[2] in (2, 4):    # grey with alpha, RGB with alpha, or a transparent colour (tRNS)
            alpha = a[:, :, -1]
            clear = alpha != 255
            if not ignore_alpha and clear.any():
                rows, cols = np.flatnonzero(clear.any(axis=1)), np.flatnonzero(clear.any(axis=0))
                raise ValueError(
                    f"{name}: {int(clear.sum())} of the picture's {alpha.size} pixels ({clear.mean():.2%}) are not "
                    f"opaque: alpha {int(alpha[clear].min())}..{int(alpha[clear].max())}, {int((alpha == 0).sum())} "
                    f"of them 0, in rows {int(rows[0])}..{int(rows[-1])} and columns {int(cols[0])}..{int(cols[-1])} "
                    f"of {alpha.shape[0]}x{alpha.shape[1]}, over stored samples "
                    f"{int(a[:, :, :-1][clear].min())}..{int(a[:, :, :-1][clear].max())}. An alpha sample is left "
                    "out only where it is 255 on every pixel. Where these pixels are few and the stored samples "
                    "under them are the picture (a sliver at the edge of a picture that was rotated or shifted), "
                    "params.alpha: ignore reads the stored samples as they are; where alpha cuts a shape out of "
                    "the picture, the stored samples under it are not the picture and this snippet does not "
                    "read it")
            a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
        what = "PNG"
    elif data[:3] == JPEG:
        try:
            a = np.asarray(imagecodecs.jpeg_decode(data))
        except imagecodecs.JpegError as e:
            raise ValueError(f"{name}: the JPEG does not decode: {e}") from e
        what = "JPEG"
    else:
        raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r})")
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the {what} decoded as {a.dtype} {a.shape}; the pictures read are 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3)")
    return np.repeat(a[:, :, None], 3, axis=2) if a.ndim == 2 else a


class _Planes:
    """One picture per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole file
    voxel_size_nm = None        # a PNG's pHYs and a JPEG's density are print sizes, and the masks state none
    dtype = np.dtype(np.uint8)
    axes: str
    shape: tuple[int, ...]

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int], orientation: str | None):
        self._pairs = pairs
        self._canvas = canvas
        self._orientation = orientation
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _corner(self, name: str, h: int, w: int) -> tuple[int, int]:
        """Row and column on the canvas of the first pixel of a file of h x w: it is centred."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{name}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                             "nothing is cropped, so give the canvas that holds the largest picture of the "
                             "array, the same to the raw and to its labels (leave params.canvas out and open "
                             "reads every header and names it)")
        return (H - h) // 2, (W - w) // 2

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # let go of the plane held before the next one is built
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx uint8: picture k, as R, G and B, in the centre of plane k and 0 around it."""
    axes = "zcyx"

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int], orientation: str | None, ignore_alpha: bool):
        super().__init__(pairs, canvas, orientation)
        self._ignore_alpha = ignore_alpha
        self.shape = (len(pairs), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        z, url, picture, _ = self._pairs[k]
        name = f"{url}::{picture}"
        data = z.read(picture)      # zipfile inflates the member and checks its CRC
        img = _picture(data, name, self._ignore_alpha)
        if data[:3] == JPEG:
            try:
                found = _jpeg_info(data)
            except (ValueError, struct.error) as e:
                raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
            turn = found[2] if found else 1
            if turn != 1 and self._orientation is None:
                raise _undecided(name, ("JPEG", img.shape[0], img.shape[1], turn, 1))
            if self._orientation == "exif":
                img = _turn(img, turn)
        h, w = img.shape[:2]
        y, x = self._corner(name, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane


class _ClassPlanes(_Planes):
    """zyx uint8: the class ids of the mask of picture k in the centre of plane k, where the picture is."""
    axes = "zyx"

    def __init__(self, pairs: list[Pair], canvas: tuple[int, int], orientation: str | None, keys: list[int],
                 ground: int | None):
        super().__init__(pairs, canvas, orientation)
        self.shape = (len(pairs), *canvas)
        self._table = np.full(1 << 24, UNLISTED, np.uint16)     # 24-bit colour -> id
        self._table[keys] = np.arange(1, len(keys) + 1, dtype=np.uint16)
        if ground is not None:
            self._table[ground] = 0

    def _build(self, k: int) -> np.ndarray:
        z, url, picture, mask = self._pairs[k]
        name = f"{url}::{mask}"
        a = _mask_colours(z, name, mask)
        h, w = a.shape[:2]
        info = _info(z, f"{url}::{picture}", picture)
        if info[3] != 1 and self._orientation is None:
            raise _undecided(f"{url}::{picture}", info)
        size = _shown(info, self._orientation)
        if size != (h, w):
            how = (f" (stored {info[1]}x{info[2]}, EXIF orientation {info[3]}, read with params.orientation "
                   f"{self._orientation})") if info[3] != 1 else ""
            raise ValueError(f"{name}: the mask is {h}x{w} (height x width), its picture {url}::{picture} is "
                             f"{size[0]}x{size[1]}{how}; a mask is put where its picture is, pixel for pixel, so "
                             "it must have the picture's size. A pair that does not fit is left out of both "
                             f"arrays by naming it in params.leave_out ({_stem(picture)!r}) and lowering "
                             "params.count; leave params.canvas out and open lists every such pair")
        y, x = self._corner(name, h, w)
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = self._ids(a, name)
        return plane

    def _ids(self, a: np.ndarray, name: str) -> np.ndarray:
        """(Y, X, 3 or 4) colours as (Y, X) ids; raises when a colour is not in the table."""
        packed = _pack(a)
        ids = self._table[packed]
        bad = ids == UNLISTED
        if bad.any():
            keys, counts = np.unique(packed[bad], return_counts=True)
            if len(keys) > SHOWN:
                raise ValueError(f"{name}: {len(keys)} colours that the binding does not list, on {int(bad.sum())} "
                                 f"of {bad.size} pixels, e.g. {_counted(packed[bad], 4)}; this is not a mask with "
                                 "one colour per class (a mask saved as a JPEG, or resampled with smoothing, holds "
                                 "such blends). Colours are matched exactly and never rounded to a class: leave "
                                 f"the picture out of both arrays with params.leave_out "
                                 f"({_stem(name.rpartition('::')[2])!r}) and "
                                 "lower params.count")
            named = ", ".join(f"{_rgb(int(k))} ({int(n)} px)" for k, n in zip(keys, counts))
            raise ValueError(f"{name}: {int(bad.sum())} of {bad.size} pixels have a colour that the binding does "
                             f"not list: {named}. A colour that is a class is appended to params.colours (the ids "
                             "already given keep their meaning); the one colour of pixels that belong to no class "
                             "is params.background, read as 0")
        return ids.astype(np.uint8)


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; a url names the zip that holds the pictures and their masks "
                         "(a plain url, or <outer zip url>::<inner zip member>), and params.glob the pictures "
                         "inside it") from None


def _files(z: ZipFile) -> list[str]:
    return sorted(n for n in z.namelist() if not n.endswith("/"))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in _files(z):
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] or file


def _fits(template: object) -> bool:
    """Whether `template` names a picture's mask: folders, `../` only leading, then a file name with {stem} once
    and no wildcard but a last `.*`, which stands for any one extension."""
    if not isinstance(template, str):
        return False
    *steps, file = template.split("/")
    if set("/".join(steps) + (file[:-len(ANY)] if file.endswith(ANY) else file)) & set("*?["):
        return False
    while steps and steps[0] == "..":
        steps = steps[1:]
    return file.count(STEM) == 1 and not any(s in ("", ".", "..") or STEM in s for s in steps)


def _mask_name(picture: str, template: str) -> str:
    """The member name `template` gives the picture `picture` (still with a last `.*`, if the template has one):
    the template's folders, from the picture's own folder, each leading `../` one folder up, then its file name
    with the picture's stem for {stem}."""
    parts = picture.split("/")[:-1]
    *steps, file = template.split("/")
    while steps and steps[0] == "..":
        if not parts:
            raise ValueError(f"the mask pattern {template!r} leads out of the zip from the picture {picture!r}: it "
                             "has more '../' than the picture has folders")
        parts, steps = parts[:-1], steps[1:]
    return "/".join(parts + steps + [file.replace(STEM, _stem(picture))])


def _exts(names: list[str]) -> str:
    """The extensions of some files with their numbers, as the names say them."""
    found = Counter("." + n.rpartition(".")[2] if "." in n.rpartition("/")[2] else "(no extension)" for n in names)
    return ", ".join(f"{c} {e}" for e, c in found.most_common(6))


def _pairs(z: ZipFile, url: str, glob: str | None, template: str | None, param: str) -> tuple[list[Pair], str]:
    """(The pictures `glob` chooses in one zip, sorted by member name as strings, that have a mask by `template`,
    each with it; or every picture, with no mask, when there is no template. What was found, for an error.)"""
    members = _files(z)
    pictures = [n for n in members if fnmatchcase(n, glob or "")]
    if not pictures:
        what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob the pattern of the PICTURES (in the label form too: the "
                         "pictures the masks were drawn on), over the member names (fnmatch; `*` also crosses "
                         f"`/`), anchored at their folder, such as '<folder>/*'. {url} holds: {_folders(z)}")
    if template is None:
        return [(z, url, p, "") for p in pictures], f"params.glob {glob!r} chooses {len(pictures)} pictures in {url}"
    by_name: dict[str, list[str]] = {}      # a member name with its extension as `.*` -> the members
    for n in members:
        if "." in n.rpartition("/")[2]:
            by_name.setdefault(n.rpartition(".")[0] + ANY, []).append(n)
    there, chosen = set(members), set(pictures)
    pairs: list[Pair] = []
    bare: list[str] = []
    twice: list[str] = []
    for p in pictures:
        name = _mask_name(p, template)
        found = by_name.get(name, []) if name.endswith(ANY) else [name] if name in there else []
        if len(found) > 1:
            twice.append(f"{p}: {_some(found, 4)}")
        elif found:
            pairs.append((z, url, p, found[0]))
        else:
            bare.append(p)
    if twice:
        raise ValueError(f"{param} {template!r} names more than one file for {len(twice)} of the pictures params.glob "
                         f"{glob!r} chooses in {url}: {'; '.join(twice[:6])}{'; ...' if len(twice) > 6 else ''}. A "
                         "picture has one mask: write the pattern with the extension, or narrow it to one folder")
    masks = [m for _, _, _, m in pairs]
    both = [m for m in masks if m in chosen]
    if both:
        raise ValueError(f"params.glob {glob!r} also chooses mask files as pictures ({_some(both, 4)}); anchor it "
                         "at the pictures' folder, so that it matches the pictures alone")
    if len(set(masks)) != len(masks):
        seen: dict[str, str] = {}
        for _, _, p, m in pairs:
            if m in seen:
                raise ValueError(f"{url}: {seen[m]!r} and {p!r} have the same mask, {m!r} (their file names "
                                 "differ in the extension only); a mask belongs to one picture, so narrow "
                                 "params.glob to one of them")
            seen[m] = p
    folders = sorted({_mask_name(p, template).rpartition("/")[0] for p in pictures})
    loose = [n for n in members if n.rpartition("/")[0] in folders and n not in chosen and n not in set(masks)]
    found = (f"of the {len(pictures)} pictures params.glob {glob!r} chooses in {url}, {len(pairs)} have a mask by "
             f"{param} {template!r}{' (' + _exts(masks) + ')' if masks else ''} and {len(bare)} have none"
             f"{' (e.g. ' + _some(bare, 3) + ')' if bare else ''}; the folder(s) of the masks, "
             f"{_some([f + '/' if f else '(top level)' for f in folders], 4)}, hold {len(loose)} other files that "
             f"are no chosen picture's mask{' (' + _exts(loose) + ': ' + _some(loose, 4) + ')' if loose else ''}")
    return pairs, found


def _texts(pairs: list[Pair]) -> str:
    """The text files of the first zip, by name: one of them may say which colour is which class."""
    names = [n for n in _files(pairs[0][0]) if n.lower().endswith(TEXTS) and not n.startswith("__MACOSX/")
             and not n.rpartition("/")[2].startswith("._")]
    return f" Files of the zip that may name the classes: {_some(names)}." if names else ""


def _offer(pairs: list[Pair]) -> str:
    """What a binding without params.colours is told: the colours of the first mask, which it is decoded for."""
    z, url, _, mask = pairs[0]
    packed = _pack(_mask_colours(z, f"{url}::{mask}", mask))
    n = len(np.unique(packed))
    if n > MAX_CLASSES + 1:
        return (f"{url}::{mask}: params.colours is missing, and this file holds {n} colours, e.g. "
                f"{_counted(packed, 4)}; this is not a mask with one colour per class (a lossy JPEG, by its "
                f"content): leave its picture out with params.leave_out ({_stem(mask)!r}) to see the next mask")
    return ("params.colours is missing: the colours of the classes, a list of [r, g, b] of which the first is "
            "read as class id 1, the next as 2, and so on (0 is kept for what no class covers: the plane around "
            "a mask, and the colour params.background names, if the masks have one for pixels of no class). The "
            f"mask of the first of the {len(pairs)} pictures, {url}::{mask}, holds {n} colour(s): "
            f"{_counted(packed, MAX_CLASSES + 1)}. Other masks may hold more; a read names every colour the "
            f"binding lacks.{_texts(pairs)}")


def _extent(sizes: list[tuple[int, int]]) -> str:
    high, wide = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * high * wide)
    return (f"{min(s[0] for s in sizes)} to {high} high and {min(s[1] for s in sizes)} to {wide} wide, in "
            f"{len(set(sizes))} sizes, so the canvas that holds them all is [{high}, {wide}], of which {fill:.0%} "
            "would be fill")


def _measured(pairs: list[Pair], orientation: str | None) -> str:
    """What the files offer `canvas` and `orientation`: the header of every picture is read, and of its mask
    where the array knows one, and the sizes, the orientations and the pairs that do not fit are said."""
    infos = [_info(z, f"{url}::{p}", p) for z, url, p, _ in pairs]
    turned = [k for k, i in enumerate(infos) if i[3] != 1]
    ways = [orientation] if orientation or not turned else list(ORIENTATIONS)
    said = [f"the {len(pairs)} pictures ({', '.join(f'{c} {k}' for k, c in Counter(i[0] for i in infos).most_common())}"
            " by their first bytes) are " + "; ".join(
                (f"with params.orientation {way}: " if turned else "") + _extent([_shown(i, way) for i in infos])
                for way in ways)]
    if turned:
        tags = Counter(infos[k][3] for k in turned)
        said.append(f"{len(turned)} JPEG pictures carry an EXIF orientation other than 1 ("
                    f"{', '.join(f'{c} with {t}' for t, c in sorted(tags.items()))}; e.g. "
                    f"{_some([pairs[k][2] for k in turned], 3)}): params.orientation 'exif' reads them as a viewer "
                    "shows them, 'stored' as their pixels lie in the file" +
                    ("" if orientation else "; it is missing, and the masks' sizes below say which the masks "
                                            "were drawn on"))
    stated = [pairs[k][2] for k, i in enumerate(infos) if i[4] != 1]
    if stated:
        said.append(f"{len(stated)} PNG pictures state an orientation other than 1 in an eXIf chunk (e.g. "
                    f"{_some(stated, 3)}); a PNG is read as its pixels lie in the file whatever params.orientation "
                    "says, and the masks' sizes below are compared with that")
    masked = [k for k, p in enumerate(pairs) if p[3]]
    if masked:
        masks = {k: _info(pairs[k][0], f"{pairs[k][1]}::{pairs[k][3]}", pairs[k][3]) for k in masked}
        lossy = [pairs[k][3] for k in masked if masks[k][0] == "JPEG"]
        said.append(f"of the {len(masked)} masks, {len(masked) - len(lossy)} are PNG files and {len(lossy)} JPEG "
                    "files by their first bytes" + (f": {_some(lossy, 40)}; a JPEG is lossy and its colours are "
                                                    "matched exactly, so such a mask raises when it is read "
                                                    "unless it holds the listed colours alone" if lossy else ""))
        for way in ways:
            off = [f"{pairs[k][2]} {'x'.join(map(str, _shown(infos[k], way)))}"
                   f"{' (EXIF ' + str(infos[k][3]) + ')' if infos[k][3] != 1 else ''} -> mask "
                   f"{masks[k][1]}x{masks[k][2]}" for k in masked if _shown(infos[k], way) != masks[k][1:3]]
            said.append((f"with params.orientation {way}, " if turned else "") +
                        f"{len(masked) - len(off)} masks have their picture's height and width and {len(off)} do "
                        "not" + (f": {_some(off, 40)}; a pair that does not fit raises when it is read, and is "
                                 "left out of both arrays with params.leave_out" if off else ""))
    return ". ".join(said)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _checked_masks(pairs: list[Pair], table: _ClassPlanes) -> None:
    """The first bytes of every mask, at open: a mask is a PNG or a JPEG, and the first JPEG among them is
    decoded, since a lossy mask is not one colour per class and every later read of it would raise."""
    lossy: list[Pair] = []
    for pair in pairs:
        z, url, _, mask = pair
        with z.open(mask) as fh:
            head = fh.read(26)
        if head[:3] == JPEG:
            lossy.append(pair)
        elif head[:8] != PNG:
            raise ValueError(f"{url}::{mask} is neither a PNG nor a JPEG (starts {head[:8]!r}); a mask is an 8-bit "
                             "RGB picture. Leave its picture out of both arrays with params.leave_out "
                             f"({_stem(mask)!r}), or write params.masks so that it names the masks alone")
    if lossy:
        z, url, _, mask = lossy[0]
        try:
            table._ids(_mask_colours(z, f"{url}::{mask}", mask), f"{url}::{mask}")
        except ValueError as e:
            raise ValueError(f"{len(lossy)} of the {len(pairs)} masks are JPEG files by their first bytes, whatever "
                             f"their names say: {_some([_stem(p[3]) for p in lossy], 60)}. The first of them does "
                             f"not hold the listed colours alone: {e}. If the others are the same, leave them all "
                             "out, in the raw array as well, and lower params.count by their number") from None


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    glob, template, only_with = params.get("glob"), params.get("masks"), params.get("only_with")
    canvas, count, leave_out = params.get("canvas"), params.get("count"), params.get("leave_out")
    colours, background, alpha = params.get("colours"), params.get("background"), params.get("alpha")
    orientation = params.get("orientation")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'JPEGImages/*', got {glob!r}")
    for param, value in (("params.masks", template), ("params.only_with", only_with)):
        if value is not None and not _fits(value):
            raise ValueError(f"{param} must be the name of a picture's mask file, from the picture's folder: "
                             "folders ('../' one folder up, only at the start), then a file name with {stem} once, "
                             "standing for the picture's file name without its extension, and no wildcard but a "
                             "last '.*' for whatever extension the mask has (a picture has one mask), such as "
                             f"'../SegmentationClassAug/{{stem}}.*' or '../Masks/{{stem}}_Mask.png'; got {value!r}")
    if template is not None and only_with is not None:
        raise ValueError("params.only_with belongs to the pictures (the form without params.masks), where it is "
                         "the label array's params.masks and keeps the pictures that have a mask; the label form "
                         "keeps those by params.masks itself")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be the number of planes, a positive whole number, got {count!r}")
    if leave_out is not None and not (isinstance(leave_out, list) and leave_out
                                      and all(isinstance(s, str) and s for s in leave_out)
                                      and len(set(leave_out)) == len(leave_out)):
        raise ValueError("params.leave_out must be a list of pictures' file names without folder and extension "
                         f"('QZT_dj_223'), none twice, got {leave_out!r}")
    if orientation is not None and orientation not in ORIENTATIONS:
        raise ValueError(f"params.orientation is 'exif' (a JPEG picture with an EXIF orientation is read as a "
                         f"viewer shows it) or 'stored' (as its pixels lie in the file), got {orientation!r}")
    if template is None and (colours is not None or background is not None):
        raise ValueError("params.colours and params.background belong to the label form, which params.masks "
                         "selects: the name of a picture's mask file, from the picture's own folder, with {stem} "
                         "for the picture's file name without its extension, such as "
                         "'../SegmentationClassAug/{stem}.*'. Without params.masks the array is the pictures")
    if alpha is not None and (template is not None or alpha != "ignore"):
        raise ValueError(f"params.alpha is 'ignore' or absent, and belongs to the pictures (the form without "
                         f"params.masks); got {alpha!r}{' with params.masks' if template is not None else ''}. A "
                         "mask's alpha must be opaque")
    keys, ground = _keys(colours, background) if colours is not None else ([], None)
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures and their masks (at most one "
                             "'::', <outer zip url>::<inner zip member>); the pattern for the pictures inside it "
                             "goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    pattern, param = (template, "params.masks") if template is not None else (only_with, "params.only_with")
    pairs: list[Pair] = []
    found: list[str] = []
    for url in urls:
        some, said = _pairs(_open_zip(url, io), url, glob, pattern, param)
        pairs += some
        found.append(said)
    if not pairs:
        raise ValueError(f"no picture has a mask: {'; '.join(found)}. Write {param} as the masks are named, from "
                         "the pictures' folder")
    if leave_out:
        stems = [_stem(p[2]) for p in pairs]
        absent = [s for s in leave_out if s not in stems]
        if absent:
            raise ValueError(f"params.leave_out names {_some(absent)}, which {'are' if len(absent) > 1 else 'is'} "
                             "no picture of the array (a picture's file name without folder and extension; one "
                             f"that has no mask is no plane anyway). The array's pictures are {_some(stems, 8)}")
        pairs = [p for p, s in zip(pairs, stems) if s not in leave_out]
        found.append(f"params.leave_out leaves out {len(stems) - len(pairs)} of them")
        if not pairs:
            raise ValueError(f"params.leave_out leaves out every picture: {'; '.join(found)}")
    if count != len(pairs) and (count is not None or pattern is not None):
        raise ValueError(f"params.count {'is missing' if count is None else f'is {count}'} and the array has "
                         f"{len(pairs)} planes: {'; '.join(found)}. params.count is the number of planes, the "
                         "same in the raw and in its labels, given so that a zip that changed is noticed: check "
                         f"that the masks counted here are all the masks there are, then give {len(pairs)}")
    if template is not None and colours is None:
        raise ValueError(_offer(pairs))
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(pairs, orientation)}. Give the canvas as "
                         "params.canvas, the same to the raw and to its labels. Open then reads no picture")
    if template is None:
        return _Pictures(pairs, (canvas[0], canvas[1]), orientation, alpha == "ignore")
    labels = _ClassPlanes(pairs, (canvas[0], canvas[1]), orientation, keys, ground)
    _checked_masks(pairs, labels)
    return labels
