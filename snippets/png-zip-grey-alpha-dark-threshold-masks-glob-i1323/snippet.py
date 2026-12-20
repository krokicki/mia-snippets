"""Grey or RGB PNG images of one height and width, chosen by glob from the members of a zip, one image per z plane;
or, with `params.masks`, the mask file of each of those images on the same planes, as a binary mask whose
foreground is the dark or the bright side of a threshold, as `params.foreground` says. A mask file may carry an
alpha sample; `params.alpha` says how one that is not opaque is read.

- Image form: a plane holds the file's samples unchanged. A grey file is one plane (`zyx`), an RGB file's samples
  are the c axis (`zcyx`, c = R, G, B). An image with an alpha sample raises.
- Mask form (`masks`, `threshold` and `foreground`): the mask of an image is the member whose name is the image's
  with a piece replaced. Its plane is 255 on the foreground and 0 elsewhere (`zyx`, uint8). With foreground
  'dark' a pixel is foreground where its stored value is BELOW the threshold: masks that draw the objects dark on
  a white background, whatever the dark values are (they need not be 0, nor one value). With 'bright' it is
  foreground where the value is at least the threshold: white objects on black. A mask file may be grey or RGB,
  with or without an alpha sample. An RGB pixel is decided by its three samples together when they are on one
  side of the threshold, whether or not they are equal. A pixel whose samples fall on both sides raises at
  `read`, with how many there are, where, and what each way of reading them gives; `params.rgb` names the way
  ('mean', 'red', 'green', 'blue').
- A mask's alpha sample (stored: grey with alpha, RGB with alpha; or made by the decoder from a transparent
  colour the file names, a tRNS chunk). The mask is always read from the colour samples, never from the alpha.
  An alpha that is opaque on every pixel says nothing and is left out. One that is not raises at `read` with what
  it holds against the colour samples, unless `params.alpha` says how it is read: 'complement' checks, on every
  pixel, that the alpha is on the other side of the threshold from the colour samples (a file that holds the
  mask twice: the objects opaque and dark on a transparent bright ground, or the reverse) and raises where it is
  not; 'ignore' leaves the alpha out whatever it holds.

`open_array` reads each zip's directory and the first file, nothing else: a zip of tens of thousands of members
is not asked for a header per file. Raw and label of one binding take the same urls, glob, skip and count, so
both choose the same images and plane k of both is the k-th of them; that every image has its mask is checked at
open, from the directory. `read` gets the files of the planes it is asked for, each with one read of the zip over
the 1 MiB blocks it lies in (the zip is read by range, never staged whole where the server allows ranges), and
checks each against the first (height, width, bit depth, and in the image form the colour type). What a file does
not satisfy is raised at `read` of its plane, with what the file holds and the params that would read it or leave
it out.
"""
import struct
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
RGB = {"red": 0, "green": 1, "blue": 2}
RULES = ("mean", *RGB)      # params.rgb: how a mask's RGB pixel is read when its samples disagree about the threshold
SIDES = ("dark", "bright")  # params.foreground: the side of the threshold that is the object
ALPHAS = ("complement", "ignore")   # params.alpha: how a mask's alpha sample that is not opaque is read
FULL = 255                  # a mask's foreground value

File = tuple[ZipFile, BinaryIO, str, str, str]      # (zip, the file it is read from, its url, the member to decode,
#                                                     the image member that params.skip names it by)


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message. The
    folders that all its files lie under are named once, in front, so that a long first folder is not repeated."""
    count: dict[str, int] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else ""
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return "no files"
    first, last = min(count), max(count)        # what the first and the last in order share, all folders share
    shared = 0
    while shared < min(len(first), len(last)) and first[shared] == last[shared]:
        shared += 1
    under = first[:first.rfind("/", 0, shared) + 1]
    shown = [f"{(folder[len(under):] or '(the files directly in it)') if under else (folder or '(top level)')} "
             f"({n} files)" for folder, n in sorted(count.items())]
    return (f"under {under!r}: " if under else "") + ", ".join(shown[:30]) + \
        (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read from: by range where the server allows, else fetched whole."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    try:
        return ZipFile(f), f
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); each url of this snippet is a zip, and params.glob chooses "
                         "the images among its members") from e


def _header(head: bytes, name: str, mask: bool) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the first HEAD bytes of a PNG that this snippet reads: grey or
    RGB, and for a mask also grey or RGB with an alpha sample."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    what = f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG"
    if kind == 3:
        raise ValueError(f"{what}. Its pixels are indices into a colour table, and whether the index or the colour "
                         "is the value is not something the file says; this snippet reads grey and RGB PNGs")
    if kind in (4, 6) and not mask:
        raise ValueError(f"{what}. Whether a pixel that is not opaque belongs to the picture is not something the "
                         "file says; this snippet reads images that are grey or RGB PNGs without an alpha sample "
                         "(a mask file may have one: params.alpha)")
    if kind not in (0, 2, 4, 6) or depth not in (8, 16):
        raise ValueError(f"{what}; this snippet reads 8 and 16 bit grey and RGB files (the decoder rescales 1, 2 and "
                         "4 bit values to 0..255, so the stored values would be lost)")
    return height, width, depth, kind


class _Planes:
    """One PNG per z plane. The last file decoded is kept, so the patches and channels of one plane cost one
    decoding."""
    access = "plane"            # one file per z plane: any region of it costs reading and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution (72, 96, 300 dpi), not a pixel size

    def __init__(self, files: list[File], threshold: int | None, rule: str | None, dark: bool = False,
                 alpha: str | None = None):
        self._files, self._threshold, self._rule, self._dark, self._alpha = files, threshold, rule, dark, alpha
        height, width, self._depth, self._kind = _header(self._bytes(0)[:HEAD], self._name(0), threshold is not None)
        top = 2 ** self._depth - 1
        if threshold is not None and threshold > top:
            raise ValueError(f"params.threshold is {threshold}, but the masks are {self._depth} bit (the first is "
                             f"{self._name(0)}), whose values are 0..{top}: every pixel would be on one side of "
                             f"it. The threshold is compared with the stored values, so it is one of 1..{top}")
        colour = self._kind == 2 and threshold is None      # an image with an alpha sample has raised above
        self.axes = "zcyx" if colour else "zyx"
        self.shape = (len(files), 3, height, width) if colour else (len(files), height, width)
        self.dtype = np.dtype("uint8" if self._depth == 8 or threshold is not None else "uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(axis, slice(None)) for axis in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _name(self, k: int) -> str:
        return f"{self._files[k][2]}::{self._files[k][3]}"

    def _bytes(self, k: int) -> bytes:
        """File k, inflated. The member's local header and data are first read from the zip in one piece, so that
        io asks for the blocks they lie in with one request where a member is its own request otherwise; zipfile
        then reads them from io's blocks, inflates the member and checks its CRC."""
        z, f, _, member, _ = self._files[k]
        info = z.getinfo(member)
        f.seek(info.header_offset)
        f.read(30 + len(info.filename.encode()) + SLACK + info.compress_size)
        try:
            return z.read(member)
        except (BadZipFile, zlib.error, NotImplementedError) as e:
            raise ValueError(f"{self._name(k)}: the zip member cannot be read: {e}") from e

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None           # the plane kept is let go before the next is decoded
            a, alpha, kind = self._decode(k)
            if self._threshold is not None:
                plane = self._mask(a, alpha, kind, k)
            elif kind == 2:
                plane = np.ascontiguousarray(np.moveaxis(a, 2, 0))      # (Y, X, 3) as stored -> (C, Y, X)
            else:
                plane = a[..., 0]
            self._last = (k, plane)
        return self._last[1]

    def _skip(self, k: int) -> str:
        """How the binding leaves plane k out, for an error message."""
        both = " (the raw and the label take the same skip)" if self._threshold is not None else \
            " (a label bound to these images takes the same skip)"
        return f"params.skip leaves an image out, e.g. ['*/{self._files[k][4].rpartition('/')[2]}']{both}"

    def _decode(self, k: int) -> tuple[np.ndarray, np.ndarray | None, int]:
        """File k checked against the first file: its colour samples as stored, (Y, X, 1) or (Y, X, 3); a mask's
        alpha sample (Y, X), None where the file has none; and its colour type."""
        name, first = self._name(k), self._name(0)
        mask = self._threshold is not None
        data = self._bytes(k)
        height, width, depth, kind = _header(data[:HEAD], name, mask)
        if (height, width) != self.shape[-2:]:
            raise ValueError(f"{name} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[-2]}x{self.shape[-1]}, the size of its first file {first}; an array has "
                             f"one shape. {self._skip(k)}")
        if depth != self._depth:
            raise ValueError(f"{name} is a {depth} bit PNG, but the first file {first} is {self._depth} bit; the "
                             f"files of one array must have one bit depth. {self._skip(k)}")
        if kind != self._kind and not mask:
            raise ValueError(f"{name} is a {KINDS[kind]} PNG, but the array is {self.axes}, as its first file "
                             f"{first} is {KINDS[self._kind]}; the images of one array must be all grey or all "
                             f"RGB. {self._skip(k)}")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{name}: the PNG does not decode: {e}") from e
        colours = 3 if kind in (2, 6) else 1
        stored = np.dtype("uint8" if depth == 8 else "uint16")
        if a.dtype != stored or a.shape[:2] != (height, width) or a.ndim > 3:
            raise ValueError(f"{name}: a {depth} bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        a = a.reshape(height, width, -1)
        # after the colours the decoder gives an alpha sample when the file stores one (colour types 4 and 6), and
        # when a file without one names a transparent colour (a tRNS chunk)
        if a.shape[2] == colours + 1 and not mask:      # an image that stores an alpha has raised in _header
            clear = int((a[..., -1] != np.iinfo(stored).max).sum())
            raise ValueError(f"{name}: a {KINDS[kind]} PNG that names a transparent colour (a tRNS chunk), which "
                             f"{clear} of its {height * width} pixels have. Whether those pixels belong to the "
                             "picture is not something the file says; this snippet reads images that are grey "
                             f"or RGB PNGs without transparency. {self._skip(k)}")
        if a.shape[2] not in (colours, colours + 1) or (kind in (4, 6) and a.shape[2] == colours):
            raise ValueError(f"{name}: a {depth} bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        return a[..., :colours], a[..., colours] if a.shape[2] > colours else None, kind

    def _opacity(self, k: int, kind: int, alpha: np.ndarray | None, low: np.ndarray,
                 high: np.ndarray) -> tuple[int, str]:
        """Of mask file k's alpha sample: the number of pixels that are not opaque, and what it holds against the
        colour samples, for an error message. `low` and `high` are the pixels whose colour samples are below the
        threshold and at or above it."""
        if alpha is None:
            return 0, ""
        clear = alpha != 2 ** self._depth - 1
        if not clear.any():
            return 0, ""
        t = self._threshold
        solid = alpha >= t
        what = "its alpha sample" if kind in (4, 6) else \
            "the alpha sample the decoder makes from the transparent colour the file names (a tRNS chunk)"
        return int(clear.sum()), (
            f"{what} is not opaque on {int(clear.sum())} of the {clear.size} pixels (alpha "
            f"{int(alpha[clear].min())}..{int(alpha[clear].max())} there). Against params.threshold {t}, "
            f"{int((low & solid).sum())} pixels are dark (colour below it) with the alpha at or above it, "
            f"{int((high & ~solid).sum())} bright with the alpha below it, {int((low & ~solid).sum())} dark with "
            f"the alpha below it and {int((high & solid).sum())} bright with the alpha at or above it")

    def _check_alpha(self, k: int, kind: int, alpha: np.ndarray | None, bright: np.ndarray) -> None:
        """Raises where mask file k's alpha sample is not what params.alpha says. `bright` is the side of the
        threshold each pixel's colour samples are read to."""
        if alpha is None or self._alpha == "ignore":
            return
        clear, holds = self._opacity(k, kind, alpha, ~bright, bright)
        if not clear:               # opaque on every pixel: the alpha says nothing, whatever params.alpha is
            return
        t = self._threshold
        if self._alpha is None:
            raise ValueError(
                f"{self._name(k)}: a {KINDS[kind]} PNG, and {holds}. Whether a pixel that is not opaque belongs to "
                "the mask is not something the file says. The mask is read from the colour samples (grey, or R, G "
                f"and B), and params.alpha says what the alpha of every mask must then be, one of {list(ALPHAS)}: "
                "'complement' checks that it is on the other side of the threshold from the colour on every pixel "
                "(a file that holds the mask twice, e.g. the objects opaque and dark on a transparent bright "
                "ground), which is so in this file when the last two of the four numbers are 0; 'ignore' leaves "
                "it out whatever it holds. Where the alpha alone draws the mask (one colour value under all of "
                f"it) this snippet does not read the file. {self._skip(k)}")
        same = (alpha >= t) == bright
        if same.any():
            ys, xs = np.nonzero(same)
            y, x = int(ys[0]), int(xs[0])
            raise ValueError(
                f"{self._name(k)}: params.alpha is 'complement', but on {len(ys)} of the {same.size} pixels the "
                f"alpha is on the same side of params.threshold {t} as the colour (in rows "
                f"{int(ys.min())}..{int(ys.max())}, columns {int(xs.min())}..{int(xs.max())}; first at y {y}, x "
                f"{x}: colour {'at or above' if bright[y, x] else 'below'} the threshold, alpha "
                f"{int(alpha[y, x])}). A {KINDS[kind]} PNG: {holds}. params.alpha 'ignore' reads the colour "
                "samples whatever the alpha holds: right where these pixels are few and lie on the objects' "
                "edges, wrong where the alpha is what draws the objects (one colour value under all of it), which "
                f"this snippet does not read. {self._skip(k)}")

    def sides(self, k: int) -> tuple[int, int, int, int, str]:
        """Of mask file k's pixels: how many are below the threshold on every colour sample, at or above it on
        every sample, and on both sides; the number of pixels; and what an alpha sample that is not opaque holds
        ('' without one). For the error that asks for params.foreground."""
        a, alpha, kind = self._decode(k)
        above = a >= self._threshold
        high, low = above.all(axis=2), (~above).all(axis=2)
        _, holds = self._opacity(k, kind, alpha, low, high)
        return int(low.sum()), int(high.sum()), low.size - int(low.sum()) - int(high.sum()), low.size, holds

    def _mask(self, a: np.ndarray, alpha: np.ndarray | None, kind: int, k: int) -> np.ndarray:
        """The binary plane (Y, X) of mask file k's colour samples: FULL where the pixel is foreground, which is
        below the threshold when the foreground is dark and at or above it when it is bright. Every way of reading
        a pixel puts it on one side of the threshold, so the dark reading is the bright one's complement. The
        alpha sample is checked against that reading (params.alpha) and is never the mask."""
        t, dark = self._threshold, self._dark
        if a.shape[2] == 1:
            bright = a[..., 0] >= t
        elif self._rule == "mean":
            bright = a.sum(axis=2, dtype=np.uint32) >= 3 * t
        elif self._rule is not None:
            bright = a[..., RGB[self._rule]] >= t
        else:
            above = a >= t
            bright = above.all(axis=2)
            mixed = above.any(axis=2) & ~bright
            if mixed.any():
                ys, xs = np.nonzero(mixed)
                y, x = int(ys[0]), int(xs[0])
                differ = int(((a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])).sum())
                high = {"mean": int((a.sum(axis=2, dtype=np.uint32) >= 3 * t)[mixed].sum()),
                        **{name: int(above[..., c][mixed].sum()) for name, c in RGB.items()}}
                gives = {name: len(ys) - n if dark else n for name, n in high.items()}
                raise ValueError(
                    f"{self._name(k)}: {len(ys)} of the {mixed.size} pixels have R, G and B on both sides of "
                    f"params.threshold {t} (in rows {int(ys.min())}..{int(ys.max())}, columns "
                    f"{int(xs.min())}..{int(xs.max())}; first at y {y}, x {x}: "
                    f"{', '.join(str(int(v)) for v in a[y, x])}), so whether they are foreground depends on how the "
                    "three samples are read. params.rgb says how, for every RGB mask of the array: 'mean' (R + G + "
                    f"B {'<' if dark else '>='} 3 x threshold is foreground, as params.foreground is "
                    f"{SIDES[0] if dark else SIDES[1]!r}) makes {gives['mean']} of them foreground, 'red' "
                    f"{gives['red']}, 'green' {gives['green']}, 'blue' {gives['blue']}. R, G and B differ on "
                    f"{differ} pixels of the file in all; on the others they agree about the threshold. "
                    f"{self._skip(k)}")
        self._check_alpha(k, kind, alpha, bright)
        return np.where(bright != dark, FULL, 0).astype(np.uint8)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, masks, threshold, rule = p.get("glob"), p.get("masks"), p.get("threshold"), p.get("rgb")
    skip, count, side, alpha = p.get("skip"), p.get("count"), p.get("foreground"), p.get("alpha")
    if glob is not None and not (isinstance(glob, str) and glob):
        raise ValueError(f"params.glob must be a pattern over the zip's member names such as 'set/images/*.png', "
                         f"got {glob!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2
                                  and all(isinstance(m, str) for m in masks) and masks[0] and masks[0] != masks[1]):
        raise ValueError("params.masks must be [old, new], two different pieces of text: the mask of an image is "
                         "the member whose name is the image's with `old` replaced by `new`, e.g. ['/images/', "
                         f"'/masks/']; got {masks!r}")
    if masks is None and (threshold is not None or rule is not None or side is not None or alpha is not None):
        raise ValueError("params.threshold, params.foreground, params.rgb and params.alpha say how masks are read "
                         "and need params.masks ([old, new], which finds each image's mask by its name); without "
                         "masks the images are read, their values unchanged")
    if masks is not None and not _whole(threshold):
        raise ValueError("params.masks needs params.threshold, a whole number from 1 (255 at most for 8 bit masks): "
                         "the stored value that parts the mask's two sides, a pixel below it being dark and one at "
                         "or above it bright, e.g. 128 for masks that are black (or dark) and white with smoothed "
                         f"edges; params.foreground then says which side is the object. Got {threshold!r}")
    if side is not None and side not in SIDES:
        raise ValueError(f"params.foreground must be one of {list(SIDES)}: 'dark' makes a mask pixel foreground "
                         "where its stored value is below params.threshold (objects drawn dark on a white "
                         "background), 'bright' where it is at least the threshold (white objects on black); got "
                         f"{side!r}")
    if rule is not None and rule not in RULES:
        raise ValueError(f"params.rgb must be one of {list(RULES)} (how an RGB mask's pixel is read when its samples "
                         f"fall on both sides of the threshold) or absent (such a pixel raises), got {rule!r}")
    if alpha is not None and alpha not in ALPHAS:
        raise ValueError(f"params.alpha must be one of {list(ALPHAS)} (what the alpha sample of a mask file must "
                         "be where it is not opaque: 'complement', on the other side of params.threshold from the "
                         "colour samples on every pixel, which is checked; 'ignore', anything, it is left out) or "
                         f"absent (a mask with a pixel that is not opaque raises), got {alpha!r}")
    if skip is not None and not (isinstance(skip, list) and skip and all(isinstance(s, str) and s for s in skip)):
        raise ValueError("params.skip must be a list of image name patterns such as ['*/img_007.png'], got "
                         f"{skip!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be the number of z planes the array is to have, got {count!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    found: list[File] = []
    for url in src.urls:
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is needed: a pattern over the zip's member names, folders included, that "
                             f"chooses the images, e.g. 'set/images/*.png' ('*' also crosses '/'). {url} has "
                             f"{_folders(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"params.glob {glob!r} matches no member of {url}, which has {_folders(z)}")
        found += [(z, f, url, n, n) for n in names]
    images = [n for *_, n in found]
    for pattern in skip or []:
        if not any(fnmatchcase(n, pattern) for n in images):
            raise ValueError(f"params.skip pattern {pattern!r} matches none of the {len(images)} images params.glob "
                             f"chooses (the first is {images[0]!r}, the last {images[-1]!r}); a pattern is matched "
                             "against an image's whole member name, folders included, and '*' also crosses '/'")
    kept = [file for file in found if not any(fnmatchcase(file[4], pattern) for pattern in skip or [])]
    if not kept:
        raise ValueError(f"params.skip leaves none of the {len(found)} images params.glob chooses")
    if count is not None and len(kept) != count:
        left = f" ({len(found)} chosen, {len(found) - len(kept)} left out by params.skip)" if skip else ""
        raise ValueError(f"params.count is {count}, but params.glob chooses {len(kept)} images{left}: the first is "
                         f"{kept[0][4]!r}, the last {kept[-1][4]!r}. Each image is one z plane")
    if masks is None:
        return _Planes(kept, None, None)
    old, new = masks
    paired: list[File] = []
    missing: list[tuple[str, str, str]] = []
    for z, f, url, image, _ in kept:
        if image.count(old) != 1:
            raise ValueError(f"params.masks replaces {old!r} in an image's member name, but it occurs "
                             f"{image.count(old)} times in {image!r}; give a piece of the name that occurs exactly "
                             "once in every image the glob chooses, e.g. the folder with its slashes")
        mask = image.replace(old, new)
        try:
            z.getinfo(mask)
        except KeyError:
            missing.append((image, mask, _folders(z)))
        else:
            paired.append((z, f, url, mask, image))
    if missing:
        raise ValueError(f"{len(missing)} of the {len(kept)} images have no mask: params.masks {masks!r} gives "
                         f"{missing[0][1]!r} for {missing[0][0]!r}, which is not a member of the zip. It has "
                         f"{missing[0][2]}. An image without a mask is left out of both arrays with params.skip")
    planes = _Planes(paired, threshold, rule, side == "dark", alpha)
    if side is None:
        low, high, mixed, size, holds = planes.sides(0)
        raise ValueError(
            f"params.masks needs params.foreground, one of {list(SIDES)}: the side of params.threshold {threshold} "
            "that is the object. 'dark': a pixel is foreground where its stored value is below the threshold "
            "(objects drawn dark on a white background); 'bright': where it is at least the threshold (white "
            "objects on black). A mask file does not say which side its publisher drew the objects on; take it "
            "from the publisher's description, or from what the dataset holds beside the masks (a picture of the "
            f"objects with the background removed shows which pixels are background). The first mask, "
            f"{planes._name(0)}, has {low} of its {size} pixels ({low / size:.3f}) below {threshold} and {high} "
            f"({high / size:.3f}) at or above it"
            + (f", and {mixed} whose R, G and B are on both sides (params.rgb)" if mixed else "")
            + (f". It is a PNG with transparency: {holds}" + ("" if alpha else f" (params.alpha, one of "
               f"{list(ALPHAS)}, says how the alpha is read)") if holds else ""))
    return planes
