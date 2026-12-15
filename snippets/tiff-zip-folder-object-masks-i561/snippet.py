"""TIFF images chosen by glob from the members of a zip, one image per z plane, and the object masks that lie in
a subfolder of each image's own folder: one binary PNG per object, of its image's size, named by a number
(`<image folder>/cell_masks/1.png`, `2.png`, ...), merged into one plane of instance ids per image.

Two forms, which take the same urls, `glob`, `shape` and `count`, so plane k of each is the k-th image:

- with `params.masks` (labels): `zyx` uint16, plane k holding the masks of image k as ids, 0 where no mask is;
- with `params.sample` (raw): `zyx` uint8, plane k being that sample (0 = red, 1 = green, 2 = blue) of image k.

The masks hold nothing of their image's name: a mask belongs to the image in whose folder its subfolder lies, and
`params.masks` is the pattern of the mask files from there (`cell_mask*/*.png`). An image for which the pattern
finds no file raises at open with the subfolders its folder does hold, so a folder under another name is noticed
and not read as background.

Each url names one zip. `open_array` reads the zips' directories and nothing else when `shape` is given. `read`
takes an image with one read of the zip, and the masks of an image with one read of the stretch of the zip they
lie in (a folder of small files, written one after the other), not with one request each.
"""
import re
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
LOCAL = b"PK\x03\x04"           # a zip member's local header starts with it
WILD = "*?["                    # fnmatch's wildcards
MAX_ID = 65535                  # label planes are uint16
RUN_MAX = 8 << 20               # the longest stretch of the zip read at once for masks that lie together
RUN_GAP = 1 << 16               # bytes of other members between two masks that are read along with them
GREY = 0.05                     # the most of a mask's pixels that may be neither 0 nor its largest value
LISTED = 12                     # names or folders an error lists

File = tuple["_Zip", str]       # (zip, member name)


class _Zip:
    """One zip: its directory, and its members' bytes taken from stretches of the zip, each one read."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._file: BinaryIO = io.open(url)             # read by range
        except NeedsFetch:                                  # a server without Range
            self._file = open(io.fetch(url), "rb")
        with ZipFile(self._file) as z:                      # the directory; closing leaves the file open
            entries = sorted(z.infolist(), key=lambda i: i.header_offset)
            ends = [i.header_offset for i in entries[1:]] + [z.start_dir]
        # where a member's local header starts and where the next entry (or the directory) starts
        self._span = {i.filename: (i.header_offset, end) for i, end in zip(entries, ends)}
        self._info: dict[str, ZipInfo] = {i.filename: i for i in entries if not i.is_dir()}
        self.names = sorted(self._info)                     # as strings, the order io.expand gives a glob url

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def _bytes(self, lo: int, hi: int) -> bytes:
        self._file.seek(lo)
        data = self._file.read(hi - lo)
        if len(data) != hi - lo:
            raise ValueError(f"{self.url}: bytes {lo} to {hi} read back as {len(data)} bytes")
        return data

    def _member(self, member: str, buf: bytes, base: int) -> bytes:
        """The inflated bytes of `member`, whose local header is at its offset less `base` in `buf`, with size
        and CRC checked against the zip's directory."""
        info, at = self._info[member], self._info[member].header_offset - base
        head = buf[at:at + 30]
        if len(head) != 30 or head[:4] != LOCAL:
            raise ValueError(f"{self.name(member)}: no local header where the zip's directory says it is")
        if info.flag_bits & 1:
            raise ValueError(f"{self.name(member)} is encrypted")
        start = at + 30 + sum(struct.unpack("<2H", head[26:30]))    # past the name and the extra field
        raw = buf[start:start + info.compress_size]
        if info.compress_type == ZIP_STORED:
            data = raw
        elif info.compress_type == ZIP_DEFLATED:
            inflate = zlib.decompressobj(-15)
            data = inflate.decompress(raw) + inflate.flush()
        else:
            raise ValueError(f"{self.name(member)}: zip compression method {info.compress_type}; stored and "
                             "deflated members are read")
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{self.name(member)}: its bytes do not have the size and CRC of the zip's directory")
        return data

    def read(self, members: list[str]) -> list[bytes]:
        """Each member whole, in the order asked. Neighbours in the zip, at most RUN_GAP bytes of other members
        apart, share one read of at most RUN_MAX bytes: a folder of small files written one after the other is
        one read, and a single member is one read from its local header to the next member's."""
        runs: list[tuple[int, int, list[str]]] = []
        for lo, hi, member in sorted((*self._span[m], m) for m in set(members)):
            if runs and lo - runs[-1][1] <= RUN_GAP and hi - runs[-1][0] <= RUN_MAX:
                runs[-1] = (runs[-1][0], max(hi, runs[-1][1]), runs[-1][2] + [member])
            else:
                runs.append((lo, hi, [member]))
        found: dict[str, bytes] = {}
        for lo, hi, names in runs:
            buf = self._bytes(lo, hi)
            found.update((m, self._member(m, buf, lo)) for m in names)
        return [found[m] for m in members]


def _natural(name: str) -> list[int | str]:
    """Sort key: the name with each run of digits as a number, so `2.png` is before `10.png`."""
    return [int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", name))]


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _ext(file: str) -> str:
    return "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"


def _counts(found: dict[str, Counter], limit: int = LISTED) -> str:
    """Folders with the number of files of each extension, the folders with most files first."""
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:limit]]
    return "; ".join(lines) + (f"; and {len(order) - limit} more folders" if len(order) > limit else "")


def _offers(z: _Zip) -> str:
    """What a zip offers a glob: each extension with its number of files and one of them, then its folders."""
    by_ext: dict[str, list[str]] = {}
    folders: dict[str, Counter] = {}
    for n in z.names:
        folder, _, file = n.rpartition("/")
        by_ext.setdefault(_ext(file), []).append(n)
        folders.setdefault(folder + "/" if folder else "(top level)", Counter())[_ext(file)] += 1
    kinds = sorted(by_ext, key=lambda e: (len(by_ext[e]), e))       # the rare kinds first: the images, mostly
    return (f"{len(z.names)} files: "
            + "; ".join(f"{len(by_ext[e])} {e}, such as {by_ext[e][0]!r}" for e in kinds[:LISTED])
            + f". Folders: {_counts(folders)}")


def _under(z: _Zip, image: str) -> str:
    """What lies in and below the folder of `image`, the image aside: its subfolders with their files."""
    folder = image.rpartition("/")[0]
    prefix = folder + "/" if folder else ""
    found: dict[str, Counter] = {}
    for n in z.names:
        if n != image and n.startswith(prefix):
            sub, _, file = n[len(prefix):].rpartition("/")
            found.setdefault(sub + "/" if sub else "(the folder itself)", Counter())[_ext(file)] += 1
    return _counts(found) if found else "nothing but the image"


def _mask(data: bytes, name: str) -> np.ndarray:
    """One object's mask as a boolean (Y, X): a PNG of one sample per pixel, the object where the value is at
    least half the file's largest (255 of 0/255, 1 of 0/1; a faint halo around an object is not the object). A
    file of zeros is an empty mask. A file with more than GREY of its pixels between 0 and its largest value is
    not a mask and raises."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r}); a mask file is a PNG")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim != 2:
        raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}; a mask file has one sample per pixel (a grey "
                         "PNG). Is this a picture, or a mask drawn in colour?")
    top = int(a.max())
    between = int(np.count_nonzero((a > 0) & (a < top)))
    if between > GREY * a.size:
        raise ValueError(f"{name}: {between} of its {a.size} pixels are between 0 and its largest value {top}; "
                         f"a mask file is one object, 0 outside it and one value inside, with at most "
                         f"{GREY:.0%} of the pixels in between. Is this a label image of several ids, or a "
                         "picture?")
    return a >= max(1, (top + 1) // 2)


def _png_size(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) from the IHDR of the PNG `data`."""
    if data[:8] != PNG or len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG with an IHDR chunk (starts {data[:8]!r}); a mask file is a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return height, width


def _page(data: bytes, name: str) -> np.ndarray:
    """The one page of the TIFF `data`, decoded: (Y, X, S) for a page with samples (RGB), (Y, X) for one
    without."""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            series = tif.series
            axes = series[0].axes if series else ""
            if len(series) != 1 or axes not in ("YXS", "SYX", "YX"):
                raise ValueError(f"{name}: tifffile finds {len(series)} series, the first with axes {axes!r} "
                                 f"{tuple(series[0].shape) if series else ()}; an image here is a TIFF of one "
                                 "page, with samples (YXS, an RGB image) for the raw form")
            a = np.asarray(series[0].asarray())
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name} is not a TIFF that tifffile reads ({e}); params.glob must choose the images "
                         "only") from e
    return np.moveaxis(a, 0, 2) if axes == "SYX" else a     # samples stored as separate planes


def _samples(page: np.ndarray) -> str:
    """What a decoded page offers `sample` and `shape`."""
    size = f"{page.shape[0]}x{page.shape[1]} (height x width) {page.dtype}"
    if page.ndim == 2:
        return f"{size} with one sample per pixel and no sample axis"
    per = "; ".join(f"sample {i}: values {int(page[:, :, i].min())} to {int(page[:, :, i].max())}, "
                    f"{np.count_nonzero(page[:, :, i]) / page[:, :, i].size:.1%} of the pixels nonzero"
                    for i in range(min(page.shape[2], 8)))
    return f"{size} with {page.shape[2]} samples per pixel, counted from 0 ({per})"


class _Planes:
    """One image per z plane. Subclasses build a plane; the last one built is kept, so the patches of one image
    cost one decoding."""
    axes = "zyx"
    access = "plane"            # one image per z plane: any y/x region costs decoding that plane's files whole
    voxel_size_nm = None        # the masks state no size, and one read at open would be needed for the TIFF's
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, files: list[File], size: tuple[int, int]):
        self._files = files
        self._size = size
        self.shape = (len(files), *size)
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # let go of the plane held before the next one is built
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._size, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Planes):
    """zyx uint8: plane k is one sample of image k."""
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[File], size: tuple[int, int], sample: int):
        super().__init__(files, size)
        self._sample = sample

    def _build(self, k: int) -> np.ndarray:
        z, member = self._files[k]
        name = z.name(member)
        page = _page(z.read([member])[0], name)
        if page.ndim != 3 or not self._sample < page.shape[2]:
            raise ValueError(f"params.sample {self._sample} does not fit {name}: it is {_samples(page)}")
        if page.shape[:2] != self._size or page.dtype != self.dtype:
            raise ValueError(f"{name} is {_samples(page)}; the images of one array are uint8 and have "
                             f"params.shape, {self._size[0]}x{self._size[1]}. Nothing is resized or rescaled")
        return np.ascontiguousarray(page[:, :, self._sample])


class _Masks(_Planes):
    """zyx uint16: the masks of image k merged into plane k. A pixel holds the 1-based number of the mask that
    covers it, counted through the image's masks in name order (digits as numbers), and 0 where none does; where
    masks overlap, the one covering fewer pixels is on top."""
    dtype = np.dtype(np.uint16)

    def __init__(self, files: list[File], size: tuple[int, int], masks: list[list[str]]):
        super().__init__(files, size)
        self._masks = masks

    def _build(self, k: int) -> np.ndarray:
        z, member = self._files[k]
        plane = np.zeros(self._size, self.dtype)
        found = []
        for number, (name, data) in enumerate(zip(self._masks[k], z.read(self._masks[k])), 1):
            mask = _mask(data, z.name(name))
            if mask.shape != self._size:
                raise ValueError(f"{z.name(name)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height x width), "
                                 f"params.shape is {self._size[0]}x{self._size[1]}; a mask of {member!r} lies on "
                                 "its image pixel for pixel, so it must have the image's size")
            rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
            if len(rows):       # kept as its bounding box: an image can have a few hundred masks
                box = mask[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
                found.append((int(box.sum()), number, int(rows[0]), int(cols[0]), box.copy()))
        # the masks covering more pixels first, so a smaller one stays whole on top of a larger one it overlaps;
        # of two that cover as many, the later in name order is on top
        for _, number, top, left, box in sorted(found, key=lambda m: (-m[0], m[1])):
            plane[top:top + box.shape[0], left:left + box.shape[1]][box] = number
        return plane


def _fits(pattern: object) -> bool:
    """Whether `pattern` is a params.masks: one or more folder patterns, then a file pattern, '/' between."""
    return (isinstance(pattern, str) and "/" in pattern
            and not any(step in ("", ".", "..") for step in pattern.split("/")))


def _masks_of(z: _Zip, images: list[str], pattern: str) -> list[list[str]]:
    """The mask members of each image, in id order: the files below the image's folder whose path from there
    fits `pattern` step by step (a wildcard does not cross '/')."""
    steps = pattern.split("/")
    owner: dict[str, int] = {}          # image folder -> image
    for k, member in enumerate(images):
        folder = member.rpartition("/")[0]
        if owner.setdefault(folder, k) != k:
            raise ValueError(f"{z.url}: {images[owner[folder]]!r} and {member!r} lie in the same folder. The "
                             "masks are tied to an image only by lying below its folder, so params.glob must "
                             f"choose one image per folder; {folder + '/' if folder else 'the top level'} holds: "
                             f"{_under(z, member)}")
    out: list[list[str]] = [[] for _ in images]
    chosen = set(images)
    for n in z.names:
        parts = n.split("/")
        at = len(parts) - len(steps)    # the member's path from an image folder has as many steps as the pattern
        k = owner.get("/".join(parts[:at])) if at >= 0 else None
        if k is not None and n not in chosen and all(fnmatchcase(p, s) for p, s in zip(parts[at:], steps)):
            out[k].append(n)
    bare = [images[k] for k, files in enumerate(out) if not files]
    if bare:
        raise ValueError(f"params.masks {pattern!r} finds no file for {len(bare)} of the {len(images)} images "
                         f"params.glob chooses in {z.url}. An image without masks is not read as background: "
                         "widen the pattern so that it fits the folder's name there ('cell_mask*/*.png' fits "
                         "cell_mask/ and cell_masks/), or leave an image that has no masks out of params.glob, "
                         "in the raw as well. "
                         + " ".join(f"The folder of {m!r} holds: {_under(z, m)}." for m in bare[:3])
                         + (f" The others without: {_some(bare[3:])}." if len(bare) > 3 else ""))
    for k, files in enumerate(out):
        folders = sorted({n.rpartition("/")[0] for n in files})
        if len(folders) > 1:
            raise ValueError(f"params.masks {pattern!r} fits files in {len(folders)} folders of the image "
                             f"{images[k]!r}: {_some([f + '/' for f in folders])}. One label array is one folder "
                             "of masks per image (one kind of object); narrow the folder's pattern to one of "
                             "them, and bind the other as an array of its own")
        if len(files) > MAX_ID:
            raise ValueError(f"{z.name(images[k])} has {len(files)} masks; ids are uint16, at most {MAX_ID}")
        files.sort(key=_natural)
    return out


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    glob, pattern, sample = src.params.get("glob"), src.params.get("masks"), src.params.get("sample")
    shape, count = src.params.get("shape"), src.params.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'scans/*/*/*.tif', got {glob!r}")
    if pattern is not None and not _fits(pattern):
        raise ValueError("params.masks must be the pattern of an image's mask files, from the image's own "
                         "folder: the masks' folder, then the file names, each step an fnmatch pattern that "
                         "stays within its step, such as 'cell_mask*/*.png' for '<image folder>/cell_masks/1.png' "
                         f"(no leading '/', no '..'); got {pattern!r}")
    if pattern is not None and sample is not None:
        raise ValueError("params.masks (the label form: the masks of each image as ids) and params.sample (the "
                         "raw form: one sample of each image) are two arrays; give one of them")
    if sample is not None and not _whole(sample, 0):
        raise ValueError(f"params.sample must be the index of one sample of the images, counted from 0 (of an "
                         f"RGB image 0 is red, 1 green, 2 blue), got {sample!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2 and all(_whole(v, 1) for v in shape)):
        raise ValueError(f"params.shape must be [height, width], two positive whole numbers, got {shape!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be the number of images, a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("the urls name no zip")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    for url in src.urls:
        if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
            raise ValueError(f"{url}: a url names the zip that holds the images and their masks, without '::'; "
                             "the pattern for the images inside it goes in params.glob")
    files: list[File] = []
    masks: list[list[str]] = []
    for url in src.urls:
        z = _Zip(url, io)
        names = [n for n in z.names if fnmatchcase(n, glob or "")]
        if not names:
            what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob a pattern over the member names that fits the images "
                             "and nothing else (fnmatch; `*` also crosses `/`), such as '<folder>/*/*.tif'. "
                             f"{url} holds {_offers(z)}")
        files += [(z, n) for n in names]
        if pattern is not None:
            masks += _masks_of(z, names, pattern)
    if count is not None and count != len(files):
        raise ValueError(f"params.glob {glob!r} chooses {len(files)} images, params.count says {count}: the zip "
                         f"is not the one the binding was written for, or the glob is another. The first is "
                         f"{files[0][1]!r}, the last {files[-1][1]!r}")
    first, member = files[0]
    if pattern is not None:
        if shape is None:
            height, width = _png_size(first.read([masks[0][0]])[0], first.name(masks[0][0]))
            raise ValueError(f"params.shape is missing: the first mask, {masks[0][0]!r}, is {height}x{width} "
                             f"(height x width), so give params.shape [{height}, {width}], the same to the raw "
                             "and to its labels; open then reads the zip's directory only. Every mask is "
                             "checked against it when read")
        return _Masks(files, (shape[0], shape[1]), masks)
    if sample is None or shape is None:
        page = _page(first.read([member])[0], first.name(member))
        missing = " and ".join(f"params.{p}" for p, v in (("sample", sample), ("shape", shape)) if v is None)
        raise ValueError(f"{missing} missing (the raw form; the label form takes params.masks instead of "
                         f"params.sample). The first of the {len(files)} images, {member!r}, is "
                         f"{_samples(page)}. Give params.shape [{page.shape[0]}, {page.shape[1]}], the same to "
                         "the raw and to its labels, and as params.sample the index of the sample that shows "
                         "what the labels mark; open then reads the zip's directory only")
    return _Images(files, (shape[0], shape[1]), sample)
