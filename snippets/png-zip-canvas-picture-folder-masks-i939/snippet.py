"""PNG pictures of differing height and width, chosen by glob from the members of a zip, one picture per z plane
with red, green and blue as the c axis (`zcyx`, uint8); or, with `params.masks`, the object masks of those
pictures: every picture has a masks folder of its own, named from the picture's folder (`../masks/*.png` for
`<id>/masks/<any name>.png` beside `<id>/images/<id>.png`), holding one binary PNG per object, each of its
picture's size. They are merged into one plane of instance ids per picture (`zyx`, uint16).

A mask belongs to a picture by the folder it is in, not by its name: the names may say nothing (a hash).

An array has one shape, so every plane is `params.canvas` (height, width): a picture sits unchanged in the centre
of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. A mask must
have the height and width of its picture and is put where the picture is. A picture without masks is a plane of
zeros. Raw and labels of one binding take the same urls, `glob` and `canvas`, so plane k of each is the k-th
picture.

Each url names one zip. `open_array` reads the zips' directories and nothing else when `canvas` is given. `read`
takes a picture with one read of the zip, and the masks of a picture with one read of the stretch of the zip they
lie in (a folder written file after file), not one request each.
"""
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
LOCAL = b"PK\x03\x04"           # a zip member's local header starts with it
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}      # the IHDR colour types read; 3 is a palette
STEM = "{stem}"                 # in the folders of params.masks: a picture's file name without its extension
MAX_ID = 65535                  # label planes are uint16
HEAD = 1 << 16                  # bytes of a member read when only the picture's header is wanted
RUN_MAX = 8 << 20               # the longest stretch of the zip read at once for the masks of one picture
LISTED = 12                     # names or folders an error lists

File = tuple["_Zip", str]       # (zip, member name)


class _Zip:
    """One zip: its directory, and its members' bytes taken from stretches of the zip."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._file: BinaryIO = io.open(url)             # read by range
            entries, ends = self._directory()
        except NeedsFetch:                                  # a server without Range, a deflated zip in a zip
            self._file = open(io.fetch(url), "rb")
            entries, ends = self._directory()
        # where a member's local header starts and where the next entry (or the directory) starts
        self._span = {i.filename: (i.header_offset, end) for i, end in zip(entries, ends)}
        self._info: dict[str, ZipInfo] = {i.filename: i for i in entries if not i.is_dir()}
        self.names = sorted(self._info)

    def _directory(self) -> tuple[list[ZipInfo], list[int]]:
        """The zip's entries in the order they lie in the file, and where the entry after each starts."""
        with ZipFile(self._file) as z:                      # closing leaves the file open
            entries = sorted(z.infolist(), key=lambda i: i.header_offset)
            return entries, [i.header_offset for i in entries[1:]] + [z.start_dir]

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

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
        """Each member whole. Members that lie within RUN_MAX bytes of the zip (a folder of small files written
        one after the other) come from one read of that stretch; members further apart are one read each."""
        spans = [self._span[m] for m in members]
        lo, hi = min((s[0] for s in spans), default=0), max((s[1] for s in spans), default=0)
        if hi - lo <= RUN_MAX:
            buf = self._bytes(lo, hi)
            return [self._member(m, buf, lo) for m in members]
        return [self._member(m, self._bytes(*span), span[0]) for m, span in zip(members, spans)]

    def head(self, member: str) -> bytes:
        """The first HEAD bytes of a member, from one read of no more of the zip than that needs."""
        lo, hi = self._span[member]
        return self._member(member, self._bytes(lo, min(hi, lo + HEAD)), lo, HEAD)


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] or file


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(z: _Zip, under: str = "") -> str:
    """What a zip offers a glob or a masks pattern: its folders (those inside `under`, when given) with the number
    of files of each extension, largest first. Folders of one name at one depth ('<id>/masks/' for every id) are
    one entry, '*/masks/', with their number and the first of them."""
    found: dict[tuple[int, str], tuple[list[str], Counter]] = {}
    for n in z.names:
        folder, _, file = n.rpartition("/")
        if under and not (folder + "/").startswith(under + "/"):
            continue
        steps = folder.split("/") if folder else []
        folders, kinds = found.setdefault((len(steps), steps[-1] if steps else ""), ([], Counter()))
        if not folders or folders[-1] != folder:        # names are sorted: a folder's files come together
            folders.append(folder)
        kinds["." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    lines = []
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    for (depth, last), (folders, kinds) in sorted(
            found.items(), key=lambda g: (g[1][0][0].startswith("__MACOSX"), -sum(g[1][1].values()), g[1][0][0])):
        files = ", ".join(f"{c} {e}" for e, c in kinds.most_common(4))
        if len(set(folders)) == 1:
            lines.append(f"{folders[0] + '/' if folders[0] else '(top level)'} ({files})")
        else:
            lines.append(f"{'*/' * (depth - 1)}{last}/ ({files} in {len(set(folders))} folders, the first "
                         f"{folders[0] + '/'!r})")
    return "; ".join(lines[:LISTED]) + (f"; and {len(lines) - LISTED} more" if len(lines) > LISTED else "")


def _png_header(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) of the PNG whose first bytes are `data`."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    return height, width, depth, kind


def _measure(f: File) -> tuple[int, int]:
    """(height, width) of picture `f` from its header: the start of the member is read, not the member."""
    z, member = f
    return _png_header(z.head(member), z.name(member))[:2]


def _picture(data: bytes, name: str) -> np.ndarray:
    """The PNG in `data` as uint8 (Y, X, 3) RGB. A grey picture is given as R = G = B; alpha is dropped only when
    it is opaque everywhere."""
    _, _, depth, kind = _png_header(data, name)
    if depth != 8 or kind not in PNG_KINDS:
        what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
        raise ValueError(f"{name}: a {depth}-bit {what} PNG; the pictures read are 8-bit grey, grey+alpha, RGB "
                         "and RGBA PNGs")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim == 3 and a.shape[2] in (2, 4):    # grey+alpha, RGBA, or a transparent colour (tRNS)
        if int(a[:, :, -1].min()) != 255:
            raise ValueError(f"{name}: the PNG's alpha is not 255 everywhere (its minimum is "
                             f"{int(a[:, :, -1].min())}), so it says something about the pixels; only an "
                             "alpha sample that is opaque everywhere is dropped")
        a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the PNG decoded as {a.dtype} {a.shape}; the pictures read are 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3)")
    return np.repeat(a[:, :, None], 3, axis=2) if a.ndim == 2 else a


def _mask(data: bytes, name: str) -> np.ndarray:
    """One object's mask as a boolean (Y, X): a PNG of one sample per pixel that holds 0 outside the object and
    one other value inside it (0 and 255). A file with more values is not one object's mask and raises."""
    _png_header(data, name)
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim != 2:
        raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}; a mask file has one sample per pixel. Is this "
                         "a picture?")
    inside = a != 0
    if inside.any() and int(a[inside].min()) != int(a.max()):
        values = np.unique(a)
        raise ValueError(f"{name}: holds {len(values)} values ({', '.join(str(v) for v in values[:LISTED])}"
                         f"{', ...' if len(values) > LISTED else ''}); a mask file is one object, 0 outside it "
                         "and one other value inside. Is this a label image of several ids, a mask with soft "
                         "edges, or a picture?")
    return inside


class _Planes:
    """One picture per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one picture per z plane: any y/x region costs decoding that plane's files whole
    voxel_size_nm = None        # a PNG's pHYs is a print size, and the masks state none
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
    number of the mask that covers it, counted through the picture's masks in name order, and 0 where none does;
    where masks overlap, the one covering fewer pixels is on top."""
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
    own folder, each leading `../` one folder up and {stem} the picture's file name without extension."""
    parts = member.split("/")[:-1]
    steps = template.split("/")[:-1]
    while steps and steps[0] == "..":
        if not parts:
            raise ValueError(f"params.masks {template!r} leads out of the zip from the picture {member!r}: it has "
                             "more '../' than the picture has folders")
        parts, steps = parts[:-1], steps[1:]
    return "/".join(parts + [s.replace(STEM, _stem(member)) for s in steps])


def _masks_of(z: _Zip, images: list[str], template: str) -> tuple[list[list[str]], list[str]]:
    """(the mask members of each picture, in name order, which is the order of their ids; the other files of the
    pictures' masks folders). A picture's masks are the files directly in its masks folder whose names the
    template's file pattern fits."""
    pattern = template.rpartition("/")[2]
    owner: dict[str, int] = {}                      # masks folder -> its picture
    for k, member in enumerate(images):
        folder = _masks_folder(member, template)
        if owner.setdefault(folder, k) != k:
            raise ValueError(f"{z.url}: params.masks {template!r} names the same masks folder, "
                             f"{folder + '/' if folder else '(top level)'!r}, for the pictures "
                             f"{images[owner[folder]]!r} and {member!r}. A mask belongs to a picture by its "
                             "folder here, so every picture needs a masks folder of its own: where the folder "
                             "carries the picture's name, write {stem} for it ('../masks/{stem}/*.png'). Masks "
                             "of several pictures in one folder, told apart by the picture's name in the file "
                             "name, are not what this snippet reads")
    out: list[list[str]] = [[] for _ in images]
    unclaimed, chosen = [], set(images)
    for n in z.names:                               # sorted, so the masks of a folder come in name order
        folder, _, file = n.rpartition("/")
        if folder in owner and n not in chosen:
            (out[owner[folder]] if fnmatchcase(file, pattern) else unclaimed).append(n)
    for k, files in enumerate(out):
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
    """Whether `template` is a params.masks: folders without wildcards, `../` only leading, then a file pattern
    without {stem}."""
    if not isinstance(template, str):
        return False
    *steps, file = template.split("/")
    while steps and steps[0] == "..":
        steps = steps[1:]
    return (file not in ("", ".", "..") and STEM not in file
            and not any(s in ("", ".", "..") or set(s) & set("*?[") for s in steps))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    template, allowed = src.params.get("masks"), src.params.get("unclaimed")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as '*/images/*.png', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if template is not None and not _fits(template):
        raise ValueError("params.masks must be the pattern of a picture's mask files, from the picture's own "
                         "folder: folders without wildcards ('../' one folder up, only at the start; {stem} in "
                         "a folder name stands for the picture's file name without extension), then a pattern "
                         "for the file names (fnmatch, without {stem}: every picture has a masks folder of its "
                         "own and the masks' names need not say whose they are), such as '../masks/*.png' for "
                         f"'<id>/masks/<any name>.png' beside '<id>/images/<id>.png'; got {template!r}")
    if allowed is not None and (template is None or not _whole(allowed)):
        raise ValueError("params.unclaimed is the number of files in the pictures' masks folders that the file "
                         f"pattern of params.masks does not fit, a whole number given with params.masks (the "
                         f"label form); got {allowed!r}{'' if template is not None else ' without params.masks'}")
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
                             f"crosses `/`) that takes the pictures and not their masks, such as "
                             f"'*/images/*.png'. {url} holds {len(z.names)} files: {_folders(z)}")
        files += [(z, n) for n in names]
        if template is not None:
            found, left = _masks_of(z, names, template)
            masks += found
            unclaimed += [z.name(n) if len(urls) > 1 else n for n in left]
    if template is not None:
        with_masks = sum(1 for m in masks if m)
        where = sorted({_masks_folder(n, template) + "/" for _, n in files})
        bare = [n for (_, n), m in zip(files, masks) if not m]
        pattern = template.rpartition("/")[2]
        if not with_masks:
            z, first = files[0]
            around = first.rpartition("/")[0].rpartition("/")[0]    # the folder that holds the picture's folder
            raise ValueError(f"params.masks {template!r} finds no mask for any of the {len(files)} pictures: it "
                             f"names the folder(s) {_some(where, 2)}, which hold {len(unclaimed)} files that "
                             f"{pattern!r} does not fit{': ' + _some(unclaimed) if unclaimed else ''}. The "
                             f"first picture is {first!r}, so its masks would be "
                             f"{_masks_folder(first, template) + '/' + pattern!r}. Around that picture "
                             f"{z.url} holds: {_folders(z, around)}")
        if len(unclaimed) != (allowed or 0):
            said = ("params.unclaimed is not given" if allowed is None else f"params.unclaimed is {allowed}")
            raise ValueError(f"{len(unclaimed)} files in the masks folder(s) {_some(where, 2)} of the {len(files)} "
                             f"pictures params.glob chooses do not fit the file pattern {pattern!r} of "
                             f"params.masks, and {said}: {_some(unclaimed, 2 * LISTED)}. {with_masks} pictures "
                             f"have masks, in all {sum(len(m) for m in masks)}, and {len(bare)} have none"
                             f"{' (' + _some(bare, 4) + ')' if bare else ''}. If the listed files are masks "
                             "under names the pattern does not fit, widen the pattern. If they are not (other "
                             f"files kept in a masks folder), set params.unclaimed to {len(unclaimed)}: they "
                             "are then left out, and the number in the binding says so")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(files)}. Give that as params.canvas, the same to "
                         "the raw and to its labels; open then reads no picture")
    if template is None:
        return _Pictures(files, (canvas[0], canvas[1]))
    return _Masks(files, masks, (canvas[0], canvas[1]))
