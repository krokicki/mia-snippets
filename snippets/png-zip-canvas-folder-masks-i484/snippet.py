"""Colour pictures of differing height and width, chosen by glob from the members of a zip, one picture per z
plane with red, green and blue as the c axis (`zcyx`, uint8); or, with `params.masks`, the object masks of those
pictures: one file per object in a folder beside the pictures, each a binary PNG of its picture's size, merged
into one plane of instance ids per picture (`zyx`, uint16).

A picture is a PNG or a JPEG by its first bytes, never by its name. An array has one shape, so every plane is
`params.canvas` (height, width): a picture sits unchanged in the centre of its plane, at row (height - h) // 2 and
column (width - w) // 2, and the rest of the plane is 0. A mask must have the height and width of its picture and
is put where the picture is. A picture without masks is a plane of zeros. Raw and labels of one binding take the
same urls, `glob` and `canvas`, so plane k of each is the k-th picture.

Each url names one zip. `open_array` reads the zips' directories and nothing else when `canvas` is given. `read`
takes a picture with one read of the zip, and the masks with one read for every run of them that lies together in
the zip (a folder of small files is one run), so a plane's masks are not one request each.
"""
import re
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
LOCAL = b"PK\x03\x04"           # a zip member's local header starts with it
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}      # the IHDR colour types read; 3 is a palette
STEM = "{stem}"                 # in params.masks: a picture's file name without its extension
MAX_ID = 65535                  # label planes are uint16
HEAD = 1 << 18                  # bytes of a member read when only the picture's header is wanted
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
        except NeedsFetch:                                  # a server without Range, a deflated zip in a zip
            self._file = open(io.fetch(url), "rb")
        with ZipFile(self._file) as z:                      # the directory; closing leaves the file open
            entries = sorted(z.infolist(), key=lambda i: i.header_offset)
            ends = [i.header_offset for i in entries[1:]] + [z.start_dir]
        # where a member's local header starts and where the next entry (or the directory) starts
        self._span = {i.filename: (i.header_offset, end) for i, end in zip(entries, ends)}
        self._info: dict[str, ZipInfo] = {i.filename: i for i in entries if not i.is_dir()}
        self.names = sorted(self._info)
        self._run: dict[str, tuple[int, int]] = {}          # member -> the stretch it is read with (`together`)
        self._held: dict[tuple[int, int], bytes] = {}       # the stretches of the last `read` of such members

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def together(self, members: list[str]) -> None:
        """Have `members` read by the run: neighbours in the zip, at most RUN_GAP bytes apart, share one read of
        at most RUN_MAX bytes. A folder of small files written one after the other is one run."""
        runs: list[tuple[int, int, list[str]]] = []
        for lo, hi, member in sorted((*self._span[m], m) for m in members):
            if runs and lo - runs[-1][1] <= RUN_GAP and hi - runs[-1][0] <= RUN_MAX:
                runs[-1] = (runs[-1][0], max(hi, runs[-1][1]), runs[-1][2] + [member])
            else:
                runs.append((lo, hi, [member]))
        self._run = {m: (lo, hi) for lo, hi, names in runs for m in names}

    def _bytes(self, lo: int, hi: int) -> bytes:
        self._file.seek(lo)
        data = self._file.read(hi - lo)
        if len(data) != hi - lo:
            raise ValueError(f"{self.url}: bytes {lo} to {hi} read back as {len(data)} bytes")
        return data

    def _member(self, member: str, buf: bytes, base: int, limit: int | None = None) -> bytes:
        """The inflated bytes of `member`, whose local header is at its offset less `base` in `buf`: all of them,
        with size and CRC checked, or the first `limit` (of a `buf` that may end before the member does)."""
        info, at = self._info[member], self._info[member].header_offset - base
        head = buf[at:at + 30]
        if len(head) != 30 or head[:4] != LOCAL:
            raise ValueError(f"{self.name(member)}: no local header where the zip's directory says it is")
        if info.flag_bits & 1:
            raise ValueError(f"{self.name(member)} is encrypted")
        start = at + 30 + sum(struct.unpack("<2H", head[26:30]))    # past the name and the extra field
        raw = buf[start:start + info.compress_size]
        if info.compress_type == ZIP_STORED:
            data = raw if limit is None else raw[:limit]
        elif info.compress_type == ZIP_DEFLATED:
            inflate = zlib.decompressobj(-15)
            data = inflate.decompress(raw) + inflate.flush() if limit is None else inflate.decompress(raw, limit)
        else:
            raise ValueError(f"{self.name(member)}: zip compression method {info.compress_type}; stored and "
                             "deflated members are read")
        if limit is None and (len(data) != info.file_size or zlib.crc32(data) != info.CRC):
            raise ValueError(f"{self.name(member)}: its bytes do not have the size and CRC of the zip's directory")
        return data

    def read(self, members: list[str]) -> list[bytes]:
        """Each member whole. One planned with `together` comes from its run, which is kept until a read that
        does not need it; any other is one read of its own bytes."""
        spans = [self._run.get(m) for m in members]
        self._held = {s: self._held.get(s) or self._bytes(*s) for s in set(spans) if s}
        out = []
        for member, span in zip(members, spans):
            lo, hi = span or self._span[member]
            out.append(self._member(member, self._held[span] if span else self._bytes(lo, hi), lo))
        return out

    def head(self, member: str) -> bytes:
        """The first HEAD bytes of a member, from one read of no more of the zip than that needs."""
        lo, hi = self._span[member]
        return self._member(member, self._bytes(lo, min(hi, lo + HEAD)), lo, HEAD)


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] or file


def _natural(member: str) -> list[int | str]:
    """Sort key: the name with each run of digits as a number, so `a_2` is before `a_10`."""
    return [int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", member))]


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(z: _Zip) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in z.names:
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _png_header(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) of the PNG whose first bytes are `data`."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    return height, width, depth, kind


def _jpeg_header(data: bytes, name: str) -> tuple[int, int] | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError(f"{name}: not a readable JPEG header (no marker where one is due)")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError(f"{name}: not a readable JPEG header (image data before any frame header)")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _measure(f: File) -> tuple[int, int]:
    """(height, width) of picture `f` from its header: the start of the member is read, not the member, unless
    a JPEG's metadata (EXIF, a thumbnail, a colour profile) is longer than HEAD."""
    z, member = f
    for data in (z.head(member), None):
        if data is None:
            data = z.read([member])[0]
        if data[:8] == PNG:
            return _png_header(data, z.name(member))[:2]
        if data[:3] != JPEG:
            raise ValueError(f"{z.name(member)} is neither a PNG nor a JPEG (starts {data[:8]!r})")
        if (size := _jpeg_header(data, z.name(member))) is not None:
            return size
    raise ValueError(f"{z.name(member)}: a JPEG without a frame header")


def _picture(data: bytes, name: str) -> np.ndarray:
    """The picture in `data` as uint8 (Y, X, 3) RGB, a PNG or a JPEG by its first bytes. A grey picture is given
    as R = G = B; a PNG's alpha is dropped only when it is opaque everywhere."""
    if data[:8] == PNG:
        _, _, depth, kind = _png_header(data, name)
        if depth != 8 or kind not in PNG_KINDS:
            what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
            raise ValueError(f"{name}: a {depth}-bit {what} PNG; the pictures read are 8-bit grey, grey+alpha, RGB "
                             "and RGBA PNGs, and JPEGs")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim == 3 and a.shape[2] in (2, 4):    # grey+alpha, RGBA, or a transparent colour (tRNS)
            if int(a[:, :, -1].min()) != 255:
                raise ValueError(f"{name}: the PNG's alpha is not 255 everywhere (its minimum is "
                                 f"{int(a[:, :, -1].min())}), so it says something about the pixels; only an "
                                 "alpha sample that is opaque everywhere is dropped")
            a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
        what = "PNG"
    elif data[:3] == JPEG:
        a = np.asarray(imagecodecs.jpeg_decode(data))
        what = "JPEG"
    else:
        raise ValueError(f"{name} is neither a PNG nor a JPEG (starts {data[:8]!r})")
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the {what} decoded as {a.dtype} {a.shape}; the pictures read are 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3)")
    return np.repeat(a[:, :, None], 3, axis=2) if a.ndim == 2 else a


def _mask(data: bytes, name: str) -> np.ndarray:
    """One object's mask as a boolean (Y, X): a PNG of one sample per pixel, the object where the value is at
    least half the file's largest (255 of 0/255, 251 of 0/251; a faint halo around an object is not the object).
    A file with more than GREY of its pixels between 0 and its largest value is not a mask and raises."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r}); a mask file is a PNG")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim != 2:
        raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}; a mask file has one sample per pixel. Is this "
                         "a picture?")
    top = int(a.max())
    between = int(np.count_nonzero((a > 0) & (a < top)))
    if between > GREY * a.size:
        raise ValueError(f"{name}: {between} of its {a.size} pixels are between 0 and its largest value {top}; "
                         f"a mask file is one object, 0 outside it and one value inside, with at most "
                         f"{GREY:.0%} of the pixels in between. Is this a label image of several ids, or a "
                         "picture?")
    return a >= max(1, (top + 1) // 2)


class _Planes:
    """One picture per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one picture per z plane: any y/x region costs decoding that plane's files whole
    voxel_size_nm = None        # a PNG's pHYs and a JPEG's density are print sizes, and the masks state none
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, files: list[File], canvas: tuple[int, int]):
        self._files = files
        self._canvas = canvas
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _corner(self, k: int, h: int, w: int) -> tuple[int, int]:
        """Row and column of picture k's first pixel on the canvas: the picture is centred."""
        H, W = self._canvas
        if h > H or w > W:
            z, member = self._files[k]
            raise ValueError(f"{z.name(member)}: the picture is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the largest "
                             "picture of the array (leave params.canvas out and open reads every picture's "
                             "header and names it)")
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
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx uint8: picture k, as R, G and B, in the centre of plane k and 0 around it."""
    axes = "zcyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[File], canvas: tuple[int, int]):
        super().__init__(files, canvas)
        self.shape = (len(files), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        z, member = self._files[k]
        img = _picture(z.read([member])[0], z.name(member))
        h, w = img.shape[:2]
        y, x = self._corner(k, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane


class _Masks(_Planes):
    """zyx uint16: the masks of picture k merged into plane k, where the picture is. A pixel holds the 1-based
    number of the mask that covers it, counted through the picture's masks in name order (digits as numbers), and
    0 where none does; where masks overlap, the one covering fewer pixels is on top."""
    axes = "zyx"
    dtype = np.dtype(np.uint16)

    def __init__(self, files: list[File], masks: list[list[str]], canvas: tuple[int, int]):
        super().__init__(files, canvas)
        self._masks = masks
        self.shape = (len(files), *canvas)

    def _build(self, k: int) -> np.ndarray:
        plane = np.zeros(self._canvas, self.dtype)
        if not self._masks[k]:
            return plane        # a picture without masks: nothing is read
        z, member = self._files[k]
        h, w = _measure(self._files[k])
        y, x = self._corner(k, h, w)
        found = []
        for number, (name, data) in enumerate(zip(self._masks[k], z.read(self._masks[k])), 1):
            mask = _mask(data, z.name(name))
            if mask.shape != (h, w):
                raise ValueError(f"{z.name(name)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height x width), "
                                 f"its picture {z.name(member)} is {h}x{w}; a mask is put where its picture is, "
                                 "pixel for pixel, so it must have the picture's size")
            rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
            if len(rows):       # kept as its bounding box: a large picture can have many masks
                box = mask[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
                found.append((int(box.sum()), number, int(rows[0]), int(cols[0]), box.copy()))
        # the masks covering more pixels first, so a smaller one stays whole on top of a larger one it overlaps;
        # of two that cover as many, the later in name order is on top
        for _, number, top, left, box in sorted(found, key=lambda m: (-m[0], m[1])):
            plane[y + top:y + top + box.shape[0], x + left:x + left + box.shape[1]][box] = number
        return plane


def _masks_folder(member: str, template: str) -> str:
    """The folder that `template` names for the picture `member`: the template's folders, from the picture's
    own folder, each leading `../` one folder up."""
    parts = member.split("/")[:-1]
    steps = template.split("/")[:-1]
    while steps and steps[0] == "..":
        if not parts:
            raise ValueError(f"params.masks {template!r} leads out of the zip from the picture {member!r}: it has "
                             "more '../' than the picture has folders")
        parts, steps = parts[:-1], steps[1:]
    return "/".join(parts + steps)


def _masks_of(z: _Zip, images: list[str], template: str) -> tuple[list[list[str]], list[str]]:
    """(the mask members of each picture, in id order; the files of the masks' folders that are the mask of no
    picture). A file is a mask of the picture whose stem its name holds in the place of `{stem}`."""
    before, _, after = template.rpartition("/")[2].partition(STEM)
    folders: dict[str, dict[str, int]] = {}         # masks folder -> picture stem -> picture
    for k, member in enumerate(images):
        stems = folders.setdefault(_masks_folder(member, template), {})
        if stems.setdefault(_stem(member), k) != k:
            raise ValueError(f"{z.url}: {images[stems[_stem(member)]]!r} and {member!r} have the same file name "
                             f"without extension, {_stem(member)!r}, and the same masks folder, so params.masks "
                             "cannot tell their masks apart; choose pictures of one format with params.glob")
    out: list[list[str]] = [[] for _ in images]
    unclaimed, chosen = [], set(images)
    for n in z.names:
        folder, _, file = n.rpartition("/")
        if folder not in folders or n in chosen:
            continue
        stems, rest = folders[folder], file[len(before):]
        # the stems that start `rest` and leave an ending the pattern after {stem} matches
        owners = [stems[rest[:i]] for i in range(1, len(rest) + 1)
                  if rest[:i] in stems and fnmatchcase(rest[i:], after)] if file.startswith(before) else []
        if len(owners) > 1:
            raise ValueError(f"{z.name(n)} fits params.masks {template!r} for {len(owners)} pictures "
                             f"({_some([images[k] for k in owners])}); a mask belongs to one picture, so make the "
                             "pattern after {stem} fit one of them only (fnmatch: '?' is one character, '[0-9]' one digit)")
        if owners:
            out[owners[0]].append(n)
        else:
            unclaimed.append(n)
    for k, files in enumerate(out):
        files.sort(key=_natural)
        if len(files) > MAX_ID:
            raise ValueError(f"{z.name(images[k])} has {len(files)} masks; ids are uint16, at most {MAX_ID}")
    return out, unclaimed


def _measured(files: list[File]) -> str:
    """What the pictures offer `canvas`: the largest height and the largest width among their headers."""
    sizes = [_measure(f) for f in files]
    tall, wide = max(range(len(files)), key=lambda k: sizes[k][0]), max(range(len(files)), key=lambda k: sizes[k][1])
    low, narrow = min(s[0] for s in sizes), min(s[1] for s in sizes)
    return (f"the {len(files)} pictures matched are {low} to {sizes[tall][0]} high and {narrow} to "
            f"{sizes[wide][1]} wide ({len(set(sizes))} different sizes; the highest is {files[tall][1]!r}, "
            f"{sizes[tall][0]}x{sizes[tall][1]}, the widest {files[wide][1]!r}, {sizes[wide][0]}x{sizes[wide][1]}), "
            f"so the canvas that holds them all is [{sizes[tall][0]}, {sizes[wide][1]}]")


def _fits(template: object) -> bool:
    """Whether `template` is a params.masks: folders, `../` only leading, then a file name with {stem} once."""
    if not isinstance(template, str):
        return False
    *steps, file = template.split("/")
    while steps and steps[0] == "..":
        steps = steps[1:]
    return (file.count(STEM) == 1 and not set(file.partition(STEM)[0]) & set("*?[")
            and not any(s in ("", ".", "..") or STEM in s or set(s) & set("*?[") for s in steps))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    template, allowed = src.params.get("masks"), src.params.get("unclaimed")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/train/Images/*', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if template is not None and not _fits(template):
        raise ValueError("params.masks must be the pattern of a picture's mask files, from the picture's "
                         "folder: folders without wildcards ('../' one folder up, only at the start), then a "
                         "file name with {stem} once, standing for the picture's file name without extension, "
                         "and wildcards (fnmatch) only after it, such as '../Annotation/{stem}_*.png' or "
                         f"'{{stem}}_mask_*.png'; got {template!r}")
    if allowed is not None and (template is None or not _whole(allowed)):
        raise ValueError("params.unclaimed is the number of files in the masks' folders that are the mask of no "
                         f"picture, a whole number given with params.masks (the label form); got {allowed!r}"
                         f"{'' if template is not None else ' without params.masks'}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    masks: list[list[str]] = []
    unclaimed: list[str] = []
    for url in urls:
        z = _Zip(url, io)
        names = [n for n in z.names if fnmatchcase(n, glob or "")]
        if not names:
            what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob a pattern over the member names (fnmatch; `*` also "
                             f"crosses `/`), anchored at the folder of the pictures, such as '<folder>/*'. {url} "
                             f"holds: {_folders(z)}")
        files += [(z, n) for n in names]
        if template is not None:
            found, left = _masks_of(z, names, template)
            z.together([m for of_picture in found for m in of_picture])
            masks += found
            unclaimed += [z.name(n) if len(urls) > 1 else n for n in left]
    if template is not None:
        with_masks = sum(1 for m in masks if m)
        where = sorted({_masks_folder(n, template) + "/" for _, n in files})
        bare = [n for (_, n), m in zip(files, masks) if not m]
        if not with_masks:
            raise ValueError(f"params.masks {template!r} finds no mask for any of the {len(files)} pictures: it "
                             f"names the folder(s) {_some(where)}, which hold {len(unclaimed)} other files"
                             f"{': ' + _some(unclaimed) if unclaimed else ''}. The first picture is "
                             f"{files[0][1]!r}, so its masks would be "
                             f"{_masks_folder(files[0][1], template) + '/'}"
                             f"{template.rpartition('/')[2].replace(STEM, _stem(files[0][1]))!r}. "
                             f"{urls[0]} holds: {_folders(files[0][0])}")
        if len(unclaimed) != (allowed or 0):
            said = ("params.unclaimed is not given" if allowed is None else f"params.unclaimed is {allowed}")
            raise ValueError(f"{len(unclaimed)} files in the masks' folder(s) {_some(where)} are the mask of none "
                             f"of the {len(files)} pictures params.glob chooses, and {said}: "
                             f"{_some(unclaimed, 2 * LISTED)}. A mask of a picture is named "
                             f"{template.rpartition('/')[2]!r} with the picture's file name without extension as "
                             f"{{stem}}; {with_masks} pictures have masks, in all "
                             f"{sum(len(m) for m in masks)}, and {len(bare)} have none"
                             f"{' (' + _some(bare, 4) + ')' if bare else ''}. If the listed files are masks of "
                             "these pictures under names the pattern does not fit, widen it after {stem}. If they "
                             "are not (masks of pictures that are not among these, other files), set "
                             f"params.unclaimed to {len(unclaimed)}: they are then left out, and the number in "
                             "the binding says so")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(files)}. Give that as params.canvas, the same to "
                         "the raw and to its labels; open then reads no picture")
    if template is None:
        return _Pictures(files, (canvas[0], canvas[1]))
    return _Masks(files, masks, (canvas[0], canvas[1]))
