"""Pictures of differing height and width in one zip, their binary masks, and the one box a JSON gives for each
picture's file name, all on one canvas.

The pictures are the members `params.glob` matches. The mask of a picture is the member `params.masks` names with
the picture's file name without extension as `{stem}` (`pt01/masks/{stem}.png`). `params.boxes` is the member that
holds one JSON object {picture file name: [x1, y1, x2, y2]}, the box of that picture in its own pixels, the far
corner exclusive. One picture per z plane, in member name order: `params.array` 'pictures' gives them as `zcyx`
uint8 with R, G, B as c, 'masks' their masks as `zyx` uint8 (1 inside, 0 outside), 'boxes' their boxes as `zyx`
uint8 (1 in the box, 0 outside).

An array has one shape, so every plane is `params.canvas` (height, width): a picture sits unchanged in the centre
of its plane, at row (height - h) // 2 and column (width - w) // 2, its mask and its box moved by the same offset,
and the rest of the plane is 0.

`open_array` reads the zip's directory, and for 'boxes' the JSON. Without `canvas` it measures one: from the header
of every mask, not of every picture, because a mask has its picture's size and the masks are small and lie together
in the zip. A plane fetches the members it needs, each in one request.
"""
import json
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey+alpha", 6: "RGBA"}     # a PNG's colour types
STEM = "{stem}"                 # in params.masks: a picture's file name without its extension
ARRAYS = ("pictures", "masks", "boxes")     # params.array
HEAD = 64                       # bytes of a PNG that hold its signature and IHDR chunk
BLOCK = 1 << 20                 # io keeps what it reads of a file by range in blocks of this size
LISTED = 12                     # names, folders or sizes an error lists


class _Zip:
    """The files of one zip. A member is fetched by itself: one request for its bytes, inflated and checked
    against the directory's CRC by io, and kept in the dataset cache."""

    def __init__(self, url: str, io: IO):
        self.url, self._io = url, io
        self.names = sorted(n for n in io.list(url) if not n.endswith("/"))

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def read(self, member: str) -> bytes:
        return self._io.fetch(self.name(member)).read_bytes()

    def head(self, member: str) -> bytes:
        """The first HEAD bytes of a member that a plane needs whole anyway (a picture)."""
        with self._io.fetch(self.name(member)).open("rb") as f:
            return f.read(HEAD)

    def heads(self, members: list[str]) -> list[bytes]:
        """The first HEAD bytes of each of many members, without fetching them one by one: the zip is read by
        range in io's blocks, the blocks the members start in are asked for together, and no more of a deflated
        member is inflated than its start."""
        io, url = self._io, self.url
        raw = io.open(url)
        size = raw.seek(0, 2)
        z = ZipFile(BufferedReader(raw, 1 << 16))       # zipfile reads a few bytes at a time; io answers in blocks
        many = getattr(io, "read_many", None)           # absent from a harness pinned before it (SPEC §2)
        if many is not None:
            blocks: set[int] = set()
            for m in members:                           # local header, name, extra field and the first data
                i = z.getinfo(m)
                end = min(size, i.header_offset + 30 + len(i.filename.encode()) + 256 + min(i.compress_size, 4096))
                blocks.update(range(i.header_offset // BLOCK, (end - 1) // BLOCK + 1))
            many([(url, b * BLOCK, b * BLOCK + 1) for b in sorted(blocks)])     # adjacent blocks share a request
        found = []
        for m in members:
            with z.open(m) as f:
                found.append(f.read(HEAD))
        return found


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] or file


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(z: _Zip) -> str:
    """What a zip offers a glob, a masks pattern and a boxes member: its folders, each with its number of files
    by extension and one file name, the folders with most files first."""
    found: dict[str, tuple[Counter, str]] = {}
    for n in z.names:
        folder, _, file = n.rpartition("/")
        counts, _ = found.setdefault(folder + "/" if folder else "(top level)", (Counter(), file))
        counts["." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d][0].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d][0].most_common(4))}, e.g. {found[d][1]!r})"
             for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _header(data: bytes, name: str, kinds: tuple[int, ...]) -> tuple[int, int]:
    """(height, width) of the PNG whose first bytes are `data`, which must be 8-bit and of one of the colour
    types `kinds`."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in kinds:
        raise ValueError(f"{name} is a PNG of {depth} bits, {KINDS.get(kind, f'colour type {kind}')}; read here are "
                         f"8-bit {' and 8-bit '.join(KINDS[k] for k in kinds)} PNGs"
                         f"{' (a mask is one sample per pixel)' if kinds == (0,) else ''}")
    return height, width


def _decode(data: bytes, name: str, kinds: tuple[int, ...]) -> np.ndarray:
    """The 8-bit PNG in `data` as uint8 (Y, X) or, an RGB one, (Y, X, 3)."""
    size = _header(data, name, kinds)
    a = np.asarray(imagecodecs.png_decode(data))
    if a.dtype != np.uint8 or a.shape not in (size, (*size, 3)):    # a tRNS chunk decodes to an alpha sample
        raise ValueError(f"{name}: its header says {size[0]}x{size[1]} 8-bit grey or RGB and it decoded as "
                         f"{a.dtype} {a.shape} (a transparent colour makes an alpha sample, which is not read)")
    return a


def _is_box(value: object) -> bool:
    """Whether `value` is [x1, y1, x2, y2]: four whole numbers, none negative, x1 < x2 and y1 < y2."""
    return (isinstance(value, list) and len(value) == 4
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value)
            and value[0] < value[2] and value[1] < value[3])


def _table(z: _Zip, member: str, pictures: list[str]) -> list[tuple[int, int, int, int]]:
    """The box [x1, y1, x2, y2] of each picture, from the JSON object {picture file name: box}."""
    name = z.name(member)

    def once(pairs: list[tuple[str, object]]) -> dict[str, object]:
        twice = [k for k, n in Counter(k for k, _ in pairs).items() if n > 1]
        if twice:           # json would keep the last one: a picture with two boxes, one of them dropped unseen
            raise ValueError(f"{name}: {len(twice)} keys appear more than once ({_some(twice, 4)}); this snippet "
                             "reads one box per picture file name")
        return dict(pairs)

    try:
        doc = json.loads(z.read(member).decode("utf-8-sig"), object_pairs_hook=once)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{name} is not a JSON document: {e}") from None
    shape = ("this snippet reads one JSON object keyed by picture file name, each value the picture's one box "
             "[x1, y1, x2, y2] in pixels of that picture, e.g. {\"000001.png\": [238, 96, 320, 207], ...}")
    if not isinstance(doc, dict) or not doc:
        raise ValueError(f"{name} holds a JSON {type(doc).__name__}{' without entries' if doc == {} else ''}, "
                         f"starting {json.dumps(doc)[:120]}; {shape}")
    files = [p.rpartition("/")[2] for p in pictures]
    without = [p for p, f in zip(pictures, files) if f not in doc]
    if without:
        raise ValueError(f"{name} has no box for {len(without)} of the {len(pictures)} pictures params.glob chooses "
                         f"({_some(without)}). A picture's key is its file name with its extension, without "
                         f"folders; the file's {len(doc)} keys are {_some(list(doc))}. A picture without a box is "
                         "not given a plane of zeros, which would say it shows nothing: choose the pictures that "
                         "have a box with params.glob, on the raw and on its labels alike; " + shape)
    bad = [f for f in files if not _is_box(doc[f])]
    if bad:
        raise ValueError(f"{name}: the values of {len(bad)} of the {len(files)} pictures are not a box "
                         f"[x1, y1, x2, y2] of four whole numbers, none negative, with x1 < x2 and y1 < y2: "
                         f"{', '.join(f'{f!r}: {json.dumps(doc[f])[:80]}' for f in bad[:4])}"
                         f"{', ...' if len(bad) > 4 else ''}; {shape}")
    return [(doc[f][0], doc[f][1], doc[f][2], doc[f][3]) for f in files]


class _Planes:
    """One picture per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the patches
    (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs fetching and decoding that file whole
    voxel_size_nm = None        # no file states a pixel size
    axes = "zyx"
    shape: tuple[int, ...]
    dtype = np.dtype(np.uint8)

    def __init__(self, z: _Zip, pictures: list[str], canvas: tuple[int, int]):
        self._zip = z
        self._pictures = pictures       # the picture member of each plane
        self._canvas = canvas
        self.shape = (len(pictures), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _size(self, k: int) -> tuple[int, int]:
        """(height, width) of picture k, from its header."""
        return _header(self._zip.head(self._pictures[k]), self._zip.name(self._pictures[k]), (0, 2))

    def _corner(self, k: int, h: int, w: int) -> tuple[int, int]:
        """Row and column of picture k's first pixel on the canvas: the picture is centred."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._zip.name(self._pictures[k])}: the picture is {h}x{w} (height x width), "
                             f"larger than params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds "
                             "the largest picture of the array (leave params.canvas out and open measures one "
                             "from the masks, which have their pictures' sizes)")
        return (H - h) // 2, (W - w) // 2

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z])[idx]  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx uint8: picture k, as R, G and B, in the centre of plane k and 0 around it. A grey PNG is given as
    R = G = B; the samples of an RGB one are given as stored."""
    axes = "zcyx"

    def __init__(self, z: _Zip, pictures: list[str], canvas: tuple[int, int]):
        super().__init__(z, pictures, canvas)
        self.shape = (len(pictures), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        member = self._pictures[k]
        img = _decode(self._zip.read(member), self._zip.name(member), (0, 2))
        h, w = img.shape[:2]
        y, x = self._corner(k, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, y:y + h, x:x + w] = img if img.ndim == 2 else np.moveaxis(img, 2, 0)
        return plane


class _Masks(_Planes):
    """zyx uint8: the mask of picture k where the picture is on plane k, 1 where the file is not 0."""

    def __init__(self, z: _Zip, pictures: list[str], canvas: tuple[int, int], masks: list[str]):
        super().__init__(z, pictures, canvas)
        self._masks = masks

    def _build(self, k: int) -> np.ndarray:
        z, picture, member = self._zip, self._pictures[k], self._masks[k]
        h, w = self._size(k)
        y, x = self._corner(k, h, w)
        mask = _decode(z.read(member), z.name(member), (0,))
        if mask.shape != (h, w):
            raise ValueError(f"{z.name(member)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height x width), its "
                             f"picture {z.name(picture)} is {h}x{w}; a mask is put where its picture is, pixel for "
                             "pixel, so it must have the picture's size")
        values = np.unique(mask)
        if len(values) > 2 or (len(values) == 2 and values[0] != 0):
            raise ValueError(f"{z.name(member)} holds {len(values)} different values "
                             f"({', '.join(str(v) for v in values[:8])}{', ...' if len(values) > 8 else ''}); a "
                             "binary mask holds 0 and one other value. Is this a picture, or a label image of "
                             "several ids?")
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = mask != 0
        return plane


class _Boxes(_Planes):
    """zyx uint8: the box of picture k, filled with 1, where the picture is on plane k."""

    def __init__(self, z: _Zip, pictures: list[str], canvas: tuple[int, int], member: str,
                 table: list[tuple[int, int, int, int]]):
        super().__init__(z, pictures, canvas)
        self._member, self._table = member, table

    def _build(self, k: int) -> np.ndarray:
        h, w = self._size(k)
        y, x = self._corner(k, h, w)
        x1, y1, x2, y2 = self._table[k]
        if x2 > w or y2 > h:
            z, picture = self._zip, self._pictures[k]
            raise ValueError(f"{z.name(self._member)}: the box of {picture.rpartition('/')[2]!r} is "
                             f"[x1, y1, x2, y2] = {[x1, y1, x2, y2]}, which reaches beyond its picture "
                             f"{z.name(picture)} of {h}x{w} (height x width); a box is in pixels of its picture, "
                             "columns x1 to x2 - 1 and rows y1 to y2 - 1, and nothing is clipped")
        plane = np.zeros(self._canvas, self.dtype)
        plane[y + y1:y + y2, x + x1:x + x2] = 1
        return plane


def _fits(template: object) -> bool:
    """Whether `template` is a params.masks: a member name from the zip's root, folders without wildcards, then a
    file name with {stem} once and no wildcard."""
    if not isinstance(template, str):
        return False
    *steps, file = template.split("/")
    return (file.count(STEM) == template.count(STEM) == 1 and not set(template.replace(STEM, "")) & set("*?[{}")
            and not any(s in ("", ".", "..") for s in steps))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _measured(z: _Zip, masks: list[str]) -> str:
    """What the files offer `canvas`: the sizes in the masks' headers and the canvas that holds them all."""
    sizes = [_header(head, z.name(m), (0,)) for m, head in zip(masks, z.heads(masks))]
    counts = Counter(sizes).most_common()
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(masks)} masks have {len(counts)} different sizes [height, width]: "
            f"{', '.join(f'[{h}, {w}] has {n}' for (h, w), n in counts[:LISTED])}"
            f"{', ...' if len(counts) > LISTED else ''} (the first, {masks[0]!r}, is {sizes[0][0]}x{sizes[0][1]}). "
            f"A mask has its picture's height and width, which every read of a mask plane checks, and a picture "
            f"larger than the canvas raises when it is read. The canvas that holds them all is [{H}, {W}], of "
            f"which {fill:.0%} would be fill")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, glob, template, boxes, canvas = (p.get(k) for k in ("array", "glob", "masks", "boxes", "canvas"))
    if array not in ARRAYS:
        raise ValueError("params.array says which array this is: 'pictures' (the raw, zcyx with R, G, B as c), "
                         "'masks' (a label: each picture's mask, zyx, 1 inside) or 'boxes' (a label: each "
                         f"picture's one box filled with 1, zyx); got {array!r}")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'pt01/images/*.png', got {glob!r}")
    if template is not None and not _fits(template):
        raise ValueError("params.masks must be the member name of a picture's mask, from the zip's root: folders "
                         "without wildcards, then a file name with {stem} once, standing for the picture's file "
                         f"name without extension, and no wildcard, such as 'pt01/masks/{{stem}}.png'; got "
                         f"{template!r}")
    if boxes is not None and (not isinstance(boxes, str) or not boxes):
        raise ValueError(f"params.boxes must be the member name of the JSON of boxes, such as "
                         f"'pt01/bboxes_pt1.json', got {boxes!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError("the urls name one zip, which holds the pictures, the masks and the JSON of boxes; the "
                         "names of the files inside it go in params.glob, params.masks and params.boxes. Got "
                         f"{list(src.urls)}")
    z = _Zip(src.urls[0], io)
    pictures = [n for n in z.names if fnmatchcase(n, glob or "")]
    if not pictures or template is None:
        if not glob:
            what = "params.glob is missing"
        elif not pictures:
            what = f"no member of {z.url} matches params.glob {glob!r}"
        else:
            what = (f"params.masks is missing (params.glob matches {len(pictures)} files, the first "
                    f"{pictures[0]!r} with the stem {_stem(pictures[0])!r})")
        raise ValueError(f"{what}. params.glob is a pattern over the member names for the pictures (fnmatch; `*` "
                         "also crosses `/`), such as '<folder>/*.png'; params.masks is the member name of a "
                         "picture's mask with {stem} for the picture's file name without extension, such as "
                         f"'<folder>/{{stem}}.png'. Every array takes both. {z.url} holds: {_folders(z)}")

    # pairing by stem: every picture has the mask the pattern names
    stems: dict[str, str] = {}
    for n in pictures:
        if stems.setdefault(_stem(n), n) != n:
            raise ValueError(f"{z.url}: {stems[_stem(n)]!r} and {n!r} have the same file name without extension, "
                             f"{_stem(n)!r}, so params.masks names one mask for both; choose pictures with "
                             "different stems with params.glob")
    masks = [template.replace(STEM, _stem(n)) for n in pictures]
    members = set(z.names)
    both = sorted(set(pictures) & set(masks))
    if both:
        raise ValueError(f"params.glob {glob!r} also matches {len(both)} files that params.masks {template!r} "
                         f"names as the masks of other matches ({_some(both, 4)}); make the glob choose the "
                         "pictures only")
    bare = [n for n, m in zip(pictures, masks) if m not in members]
    if bare:
        folder = template.rpartition("/")[0]
        held = [n for n in z.names if n.rpartition("/")[0] == folder]
        raise ValueError(f"params.masks {template!r} names no member of the zip for {len(bare)} of the "
                         f"{len(pictures)} pictures params.glob {glob!r} chooses ({_some(bare)}): the mask of "
                         f"{bare[0]!r} would be {template.replace(STEM, _stem(bare[0]))!r}. "
                         f"{folder + '/' if folder else 'The top level of the zip'} holds {len(held)} files"
                         f"{': ' + _some(held) if held else ''}. Every picture of this snippet's arrays has a "
                         "mask: a picture without one is not given a plane of zeros, which would say it shows "
                         "nothing. If the masks have other names, params.masks is wrong; if some pictures have "
                         f"none, choose the others with params.glob. {z.url} holds: {_folders(z)}")
    if boxes is None and array == "boxes" or boxes is not None and boxes not in members:
        offered = [n for n in z.names if n.lower().endswith(".json")]
        raise ValueError(f"params.boxes {'is missing' if boxes is None else f'{boxes!r} is not a member of the zip'}"
                         ": it is the member name of the JSON object {picture file name: [x1, y1, x2, y2]}, "
                         "needed by array 'boxes' (the other arrays do not read it). The zip's .json members: "
                         f"{_some(offered) if offered else 'none'}. {z.url} holds: {_folders(z)}")
    table = _table(z, boxes, pictures) if array == "boxes" else None
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(z, masks)}. Give that as params.canvas, the same "
                         "to the raw and to its labels; open then reads no header")
    size = (canvas[0], canvas[1])
    if array == "pictures":
        return _Pictures(z, pictures, size)
    if table is None:
        return _Masks(z, pictures, size, masks)
    return _Boxes(z, pictures, size, boxes, table)
