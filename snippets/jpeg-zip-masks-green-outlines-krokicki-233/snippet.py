"""Labels that a zip holds as JPEG pictures, one member per z plane, read as uint8 0/1 (zyx).

`params.read` says which kind the members that `params.glob` picks are:

- `mask`: a two-valued mask saved as a lossy JPEG, grey or with three equal samples. A pixel is 1 where its grey
  value is 128 or more: such a file holds values near 0 and near 255, not only those two.
- `outline`, `region`: an overlay, a copy of a colour picture with the annotation drawn over it as thin green
  lines. The annotation is in no file by itself, so each overlay is read together with its picture, the member
  whose name lacks `params.suffix` before the extension (`IMGS/1GT.jpg` over `IMGS/1.jpg`). A pixel is a mark
  where the overlay is greener than the picture. `outline` gives the marks, `region` the marks and every pixel
  they close off.

`open_array` reads each zip's directory and decodes the first file for its size; `read` decodes the planes it
needs.
"""
import re
from fnmatch import fnmatchcase
from posixpath import splitext
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READS = {"mask": "a two-valued mask JPEG, 1 where its grey value is 128 or more",
         "outline": "the green marks drawn on an overlay JPEG, found against its picture",
         "region": "those marks and every pixel they close off"}

FOREGROUND = 128        # a mask pixel is 1 where its grey value is at least this
GREY_SPREAD = 8         # the samples of a three-sample mask agree within this, or it is a colour picture
MIDDLE = (64, 192)      # grey values a two-valued mask does not hold, JPEG noise included ...
MIDDLE_SHARE = 0.02     # ... on more than this share of a plane

GREENER = 40            # a mark: G - (R + B) / 2 is higher in the overlay than in the picture by more than this
CHANGED = 64            # a pixel whose sample differs by more than this between overlay and picture, and that is
CHANGED_SHARE = 0.002   # not a mark, is a change of another colour: more than this share of a plane is refused
OUTSIDE_SHARE = 0.5     # the pixels outside every outline are one connected piece of at least this share


def _kinds(names: list[str]) -> str:
    """The member names of a zip with each run of digits written <n>, counted: what a param can choose from."""
    counts: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            kind = re.sub(r"\d+", "<n>", n)
            counts[kind] = counts.get(kind, 0) + 1
    shown = [f"{kind} ({c})" for kind, c in sorted(counts.items())]
    return ", ".join(shown[:40]) + (f", ... ({len(shown) - 40} more kinds)" if len(shown) > 40 else "")


def _largest_piece(free: np.ndarray) -> np.ndarray:
    """The largest 4-connected piece of the True pixels of `free`, as a mask (all False when `free` is)."""
    h, w = free.shape
    left = np.zeros((h + 2, w + 2), bool)       # a False frame, so that no step leaves the plane
    left[1:-1, 1:-1] = free
    left = left.ravel()                         # the free pixels that are in no piece yet
    steps = np.array([1, -1, w + 2, -(w + 2)])
    best = np.empty(0, np.intp)
    remaining, at = int(left.sum()), 0
    while remaining > best.size:                # no piece still to come can be the largest
        at += int(np.argmax(left[at:]))
        front = np.array([at], np.intp)
        left[at] = False
        piece = [front]
        while front.size:
            near = (front[:, None] + steps).ravel()
            front = np.unique(near[left[near]])
            left[front] = False
            piece.append(front)
        found = np.concatenate(piece)
        remaining -= found.size
        if found.size > best.size:
            best = found
    out = np.zeros((h + 2) * (w + 2), bool)
    out[best] = True
    return out.reshape(h + 2, w + 2)[1:-1, 1:-1]


class _Labels:
    def __init__(self, files: list[tuple[ZipFile, str, str, str | None]], read: str):
        self._files = files         # (open zip, its url, member name, its picture's member name), one per z plane
        self._read = read
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its regions share it
        self._plane_shape = self._decode(0, files[0][2]).shape[:2]      # (Y, X); every file must have it
        n = len(files)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, not a pixel size
        self.access = "plane"           # one file per plane: any y/x region costs decoding that whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0)[y, x]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[y, x]     # IndexError like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self._plane_shape, np.uint8)[y, x]          # an empty z range, as numpy
        return np.empty((0, *blank.shape), np.uint8)

    def _name(self, k: int, member: str) -> str:
        return f"{self._files[k][1]}::{member}"

    def _decode(self, k: int, member: str) -> np.ndarray:
        """The decoded JPEG `member` of plane k's zip, uint8 (Y, X) or (Y, X, 3)."""
        data = self._files[k][0].read(member)       # zipfile inflates the member and checks its CRC
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{self._name(k, member)} is not a JPEG (starts {data[:4]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
            raise ValueError(f"{self._name(k, member)}: decoded as {a.dtype} {a.shape}; this snippet reads 8-bit "
                             "grey (Y, X) and three-sample (Y, X, 3) JPEGs only")
        return a

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as uint8 0/1 (Y, X)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        member, picture = self._files[k][2], self._files[k][3]
        a = self._decode(k, member)
        if a.shape[:2] != self._plane_shape:
            raise ValueError(f"{self._name(k, member)}: {a.shape[:2]} differs from the first file's "
                             f"{self._plane_shape}; all files of one array must agree")
        if picture is None:
            plane = self._mask(a, self._name(k, member))
        else:
            plane = self._marks(a, self._decode(k, picture), self._name(k, member), self._name(k, picture))
        self._last = (k, plane)
        return plane

    def _mask(self, a: np.ndarray, name: str) -> np.ndarray:
        if a.ndim == 3:
            spread = int((a.max(axis=2) - a.min(axis=2)).max())
            if spread > GREY_SPREAD:
                raise ValueError(f"{name}: its three samples differ by up to {spread}, so it is a colour picture "
                                 "and not a mask (read 'mask' takes a grey JPEG or one with three equal samples; "
                                 "an overlay drawn on a picture is read 'outline' or 'region')")
            a = ((a.sum(axis=2, dtype=np.uint16) + 1) // 3).astype(np.uint8)
        middle = int(((a >= MIDDLE[0]) & (a < MIDDLE[1])).sum())
        if middle > MIDDLE_SHARE * a.size:
            raise ValueError(f"{name}: {middle} of its {a.size} pixels ({middle / a.size:.1%}) have a grey value "
                             f"from {MIDDLE[0]} to {MIDDLE[1] - 1}, so it is not a two-valued mask: a threshold "
                             f"at {FOREGROUND} would cut through a grey picture")
        return (a >= FOREGROUND).astype(np.uint8)

    def _marks(self, over: np.ndarray, pic: np.ndarray, over_name: str, pic_name: str) -> np.ndarray:
        if over.ndim != 3 or pic.ndim != 3:
            grey = over_name if over.ndim != 3 else pic_name
            raise ValueError(f"{grey} is a grey JPEG; read {self._read!r} finds green marks, which takes a "
                             "three-sample overlay and a three-sample picture")
        if over.shape != pic.shape:
            raise ValueError(f"{over_name} is {over.shape[:2]} and its picture {pic_name} {pic.shape[:2]}: an "
                             "overlay has its picture's size")
        o, p = over.astype(np.int16), pic.astype(np.int16)
        greener = (2 * o[:, :, 1] - o[:, :, 0] - o[:, :, 2]) - (2 * p[:, :, 1] - p[:, :, 0] - p[:, :, 2])
        mark = greener > 2 * GREENER
        other = int(((np.abs(o - p).max(axis=2) > CHANGED) & ~mark).sum())
        if other > CHANGED_SHARE * mark.size:
            raise ValueError(f"{over_name} differs from {pic_name} by more than {CHANGED} at {other} pixels "
                             f"({other / mark.size:.1%}) that are not greener than the picture: it is not that "
                             "picture with green marks on it (another picture, or marks of another colour, which "
                             "this snippet does not read)")
        if self._read == "outline" or not mark.any():
            return mark.astype(np.uint8)
        outside = _largest_piece(~mark)
        if outside.sum() < OUTSIDE_SHARE * mark.size:
            raise ValueError(f"{over_name}: the largest connected piece of pixels without a mark is "
                             f"{outside.sum() / mark.size:.0%} of the plane, less than {OUTSIDE_SHARE:.0%}, so "
                             "which side of the marks is outside cannot be told; read 'outline' gives the marks "
                             "alone")
        return (~outside).astype(np.uint8)


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def open_array(src: Source, io: IO) -> Array:
    read, glob, suffix = src.params.get("read"), src.params.get("glob"), src.params.get("suffix")
    choices = "; ".join(f"{k!r}: {v}" for k, v in READS.items())
    if read not in READS:
        raise ValueError(f"params.read must be one of these, got {read!r}. {choices}")
    if not src.urls:
        raise ValueError("no url: each url names a zip that holds the JPEGs")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    zips = [(url, _open_zip(url, io)) for url in src.urls]
    offered = "; ".join(f"{url} holds {_kinds(z.namelist())}" for url, z in zips)
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'IMGS/BW_*.jpg' (fnmatch; `*` also "
                         f"crosses `/`), got {glob!r}. With each run of digits written <n>, {offered}")
    if read == "mask":
        if suffix is not None:
            raise ValueError("params.suffix names the pictures of overlays (read 'outline' or 'region'); a mask "
                             "is read by itself, drop it")
    elif not isinstance(suffix, str) or not suffix:
        raise ValueError(f"params.suffix is needed by read {read!r}: the text that an overlay's member name has "
                         f"before its extension and its picture's name lacks, e.g. 'GT' where 'IMGS/1GT.jpg' is "
                         f"drawn on 'IMGS/1.jpg'; got {suffix!r}. With each run of digits written <n>, {offered}")
    files: list[tuple[ZipFile, str, str, str | None]] = []
    for url, z in zips:
        members = {n for n in z.namelist() if not n.endswith("/")}
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}. With each run of digits written "
                             f"<n>, it holds {_kinds(z.namelist())}")
        if read == "mask":
            files += [(z, url, n, None) for n in names]
            continue
        pairs = []
        for n in names:
            stem, ext = splitext(n)
            if not stem.endswith(suffix):
                raise ValueError(f"{url}::{n} matches params.glob {glob!r} but does not end with params.suffix "
                                 f"{suffix!r} before its extension; the glob picks the overlays only. With each "
                                 f"run of digits written <n>, the zip holds {_kinds(z.namelist())}")
            picture = stem[:len(stem) - len(suffix)] + ext
            if picture not in members:
                raise ValueError(f"{url}::{n} has no picture: the zip has no member {picture!r} (the overlay's "
                                 f"name without params.suffix {suffix!r}). With each run of digits written <n>, "
                                 f"it holds {_kinds(z.namelist())}")
            pairs.append((picture, n))
        files += [(z, url, n, picture) for picture, n in sorted(pairs)]     # in the order of the pictures' names
    return _Labels(files, read)
