"""Pictures of differing height and width in one zip and their binary masks, paired by file stem, where not
every picture has a mask and not every mask a picture.

The pictures are the members `params.glob` matches, whatever folders they lie in. The mask of a picture is the
member `params.masks` names with the picture's file name without extension as `{stem}`
(`masks/{stem}_imag_res_fill.png`). The planes of both arrays are the pictures that have a mask, in member name
order: `params.array` 'pictures' gives them as `zcyx` uint8 with R, G, B as c, 'masks' gives their masks as `zyx`
uint8, 1 inside and 0 outside. A picture without a mask is no plane, and a mask without a picture is not read; the
binding states how many of each there are, and open raises with their names when the numbers differ.

Pictures and masks are 8-bit PNGs, grey or RGB. A mask stored as RGB must have three equal samples and is read as
one. An array has one shape, so every plane is `params.canvas` (height, width): a picture sits unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, its mask at the same place, and the rest
of the plane is 0.

`open_array` reads the zip's directory and nothing else when `canvas` is given.
"""
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey+alpha", 6: "RGBA"}     # a PNG's colour types; 0 and 2 are read
STEM = "{stem}"                 # in params.masks: a picture's file name without its extension
ARRAYS = ("pictures", "masks")  # params.array
HEAD = 64                       # bytes of a member that hold a PNG's signature and IHDR chunk
LISTED = 12                     # names or folders an error lists


class _Zip:
    """One zip read by range: its directory, and members inflated and CRC-checked by `zipfile`."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._zip = ZipFile(io.open(url))               # read by range, in io's cached blocks
        except NeedsFetch:                                  # a server without Range, a deflated zip in a zip
            self._zip = ZipFile(io.fetch(url))
        self.names = sorted(i.filename for i in self._zip.infolist() if not i.is_dir())

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def read(self, member: str) -> bytes:
        return self._zip.read(member)

    def head(self, member: str) -> bytes:
        """The first HEAD bytes of a member; of a deflated one no more is inflated than that takes."""
        with self._zip.open(member) as f:
            return f.read(HEAD)


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] or file


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(z: _Zip) -> str:
    """What a zip offers a glob and a masks pattern: its folders, each with its number of files by extension and
    one file name, the folders with most files first."""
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


def _header(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) of the PNG whose first bytes are `data`, which must be 8-bit grey or RGB."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in (0, 2):
        raise ValueError(f"{name} is a PNG of {depth} bits, {KINDS.get(kind, f'colour type {kind}')}; the pictures "
                         "and masks read are 8-bit grey and 8-bit RGB PNGs")
    return height, width


def _decode(data: bytes, name: str) -> np.ndarray:
    """The 8-bit grey or RGB PNG in `data` as uint8 (Y, X) or (Y, X, 3)."""
    size = _header(data, name)
    a = np.asarray(imagecodecs.png_decode(data))
    if a.dtype != np.uint8 or a.shape not in (size, (*size, 3)):    # a tRNS chunk decodes to an alpha sample
        raise ValueError(f"{name}: its header says {size[0]}x{size[1]} 8-bit grey or RGB and it decoded as "
                         f"{a.dtype} {a.shape} (a transparent colour makes an alpha sample, which is not read)")
    return a


def _mask(data: bytes, name: str) -> np.ndarray:
    """A binary mask as a boolean (Y, X), True where the file is not 0. An RGB file must be grey stored as RGB,
    its three samples equal at every pixel, and a mask holds at most 0 and one other value."""
    a = _decode(data, name)
    if a.ndim == 3:
        differ = (a[:, :, 0] != a[:, :, 1]) | (a[:, :, 1] != a[:, :, 2])
        if differ.any():
            y, x = (int(v[0]) for v in np.nonzero(differ))
            raise ValueError(f"{name}: an RGB PNG whose three samples differ at {int(differ.sum())} of {differ.size} "
                             f"pixels (row {y}, column {x} holds {a[y, x].tolist()}); a mask stored as RGB is grey, "
                             "the samples equal. Is this a picture?")
        a = a[:, :, 0]
    values = np.unique(a)
    if len(values) > 2 or (len(values) == 2 and values[0] != 0):
        raise ValueError(f"{name} holds {len(values)} different values ({', '.join(str(v) for v in values[:8])}"
                         f"{', ...' if len(values) > 8 else ''}); a binary mask holds 0 and one other value. Is "
                         "this a picture, or a label image of several ids?")
    return a != 0


class _Planes:
    """One paired picture per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the
    patches (and the c planes) of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that file whole
    voxel_size_nm = None        # the PNGs hold IHDR and IDAT only; no file states a pixel size
    axes: str
    shape: tuple[int, ...]
    dtype = np.dtype(np.uint8)

    def __init__(self, z: _Zip, pairs: list[tuple[str, str]], canvas: tuple[int, int]):
        self._zip = z
        self._pairs = pairs     # (picture member, mask member) of each plane
        self._canvas = canvas
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _corner(self, k: int, h: int, w: int) -> tuple[int, int]:
        """Row and column of picture k's first pixel on the canvas: the picture is centred."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._zip.name(self._pairs[k][0])}: the picture is {h}x{w} (height x width), "
                             f"larger than params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds "
                             "the largest picture of the array (leave params.canvas out and open reads every "
                             "picture's header and names it)")
        return (H - h) // 2, (W - w) // 2

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx uint8: picture k, as R, G and B, in the centre of plane k and 0 around it. A grey PNG is given as
    R = G = B; the samples of an RGB one are given as stored, equal or not."""
    axes = "zcyx"

    def __init__(self, z: _Zip, pairs: list[tuple[str, str]], canvas: tuple[int, int]):
        super().__init__(z, pairs, canvas)
        self.shape = (len(pairs), 3, *canvas)

    def _build(self, k: int) -> np.ndarray:
        member = self._pairs[k][0]
        img = _decode(self._zip.read(member), self._zip.name(member))
        h, w = img.shape[:2]
        y, x = self._corner(k, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, y:y + h, x:x + w] = img if img.ndim == 2 else np.moveaxis(img, 2, 0)
        return plane


class _Masks(_Planes):
    """zyx uint8: the mask of picture k where the picture is on plane k, 1 inside, 0 outside and around."""
    axes = "zyx"

    def __init__(self, z: _Zip, pairs: list[tuple[str, str]], canvas: tuple[int, int]):
        super().__init__(z, pairs, canvas)
        self.shape = (len(pairs), *canvas)

    def _build(self, k: int) -> np.ndarray:
        picture, member = self._pairs[k]
        z = self._zip
        h, w = _header(z.head(picture), z.name(picture))
        y, x = self._corner(k, h, w)
        mask = _mask(z.read(member), z.name(member))
        if mask.shape != (h, w):
            raise ValueError(f"{z.name(member)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height x width), its "
                             f"picture {z.name(picture)} is {h}x{w}; a mask is put where its picture is, pixel for "
                             "pixel, so it must have the picture's size")
        if not mask.any():
            raise ValueError(f"{z.name(member)}: the mask is 0 everywhere. The planes of this array are pictures "
                             "with an object marked, and a plane of zeros would say this picture shows none. If "
                             f"the picture shows one, leave the pair out: add {picture!r} to params.leave_out, "
                             "on the raw and on the label")
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = mask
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
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _measured(z: _Zip, pictures: list[str]) -> str:
    """What the pictures offer `canvas`: the largest height and the largest width among their headers."""
    sizes = [_header(z.head(p), z.name(p)) for p in pictures]
    tall = max(range(len(sizes)), key=lambda k: sizes[k][0])
    wide = max(range(len(sizes)), key=lambda k: sizes[k][1])
    return (f"the {len(pictures)} pictures of the array are {min(s[0] for s in sizes)} to {sizes[tall][0]} high and "
            f"{min(s[1] for s in sizes)} to {sizes[wide][1]} wide ({len(set(sizes))} different sizes; the highest "
            f"is {pictures[tall]!r}, {sizes[tall][0]}x{sizes[tall][1]}, the widest {pictures[wide]!r}, "
            f"{sizes[wide][0]}x{sizes[wide][1]}), so the canvas that holds them all is "
            f"[{sizes[tall][0]}, {sizes[wide][1]}]")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, glob, template, canvas = p.get("array"), p.get("glob"), p.get("masks"), p.get("canvas")
    no_mask, no_picture, leave_out = p.get("unpaired_pictures"), p.get("unpaired_masks"), p.get("leave_out", [])
    if array not in ARRAYS:
        raise ValueError(f"params.array says which array this is: 'pictures' (the raw: the pictures that have a "
                         f"mask, zcyx) or 'masks' (the label: their masks, zyx); got {array!r}")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'dataset/*.png', got {glob!r}")
    if template is not None and not _fits(template):
        raise ValueError("params.masks must be the member name of a picture's mask, from the zip's root: folders "
                         "without wildcards, then a file name with {stem} once, standing for the picture's file "
                         f"name without extension, and no wildcard, such as 'masks/{{stem}}_mask.png'; got "
                         f"{template!r}")
    for key, value in (("unpaired_pictures", no_mask), ("unpaired_masks", no_picture)):
        if value is not None and not _whole(value):
            raise ValueError(f"params.{key} is a number of files, a whole number; got {value!r}")
    if not isinstance(leave_out, list) or not all(isinstance(n, str) for n in leave_out):
        raise ValueError(f"params.leave_out is a list of pictures' member names; got {leave_out!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if len(src.urls) != 1 or set(src.urls[0].partition("::")[2]) & set("*?["):
        raise ValueError(f"the urls name one zip, which holds the pictures and the masks; the patterns for the "
                         f"files inside it go in params.glob and params.masks. Got {list(src.urls)}")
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
                         f"'<folder>/{{stem}}_mask.png'. {z.url} holds: {_folders(z)}")

    # pairing by stem: picture -> the member its mask would be
    stems: dict[str, str] = {}
    for n in pictures:
        if stems.setdefault(_stem(n), n) != n:
            raise ValueError(f"{z.url}: {stems[_stem(n)]!r} and {n!r} have the same file name without extension, "
                             f"{_stem(n)!r}, so params.masks names one mask for both; choose pictures with "
                             "different stems with params.glob")
    mask_of = {n: template.replace(STEM, _stem(n)) for n in pictures}
    members, chosen = set(z.names), set(pictures)
    both = sorted(chosen & set(mask_of.values()))
    if both:
        raise ValueError(f"params.glob {glob!r} also matches {len(both)} files that params.masks {template!r} "
                         f"names as the masks of other matches ({_some(both, 4)}); make the glob choose the "
                         "pictures only")
    pairs = [(n, mask_of[n]) for n in pictures if mask_of[n] in members]
    bare = [n for n in pictures if mask_of[n] not in members]
    folder = template.rpartition("/")[0]
    claimed = {m for _, m in pairs}
    spare = [n for n in z.names if n.rpartition("/")[0] == folder and n not in claimed and n not in chosen]
    where = f"{folder}/" if folder else "the zip's top level"
    if not pairs:
        raise ValueError(f"params.masks {template!r} finds no mask for any of the {len(pictures)} pictures "
                         f"params.glob {glob!r} chooses: the first picture is {pictures[0]!r}, so its mask would "
                         f"be {mask_of[pictures[0]]!r}. {where} holds {len(spare)} files"
                         f"{': ' + _some(spare) if spare else ''}. {z.url} holds: {_folders(z)}")
    if len(bare) != (no_mask or 0) or len(spare) != (no_picture or 0):
        said = ", ".join(f"params.{key} is {'not given' if value is None else value}"
                         for key, value in (("unpaired_pictures", no_mask), ("unpaired_masks", no_picture)))
        raise ValueError(f"of the {len(pictures)} pictures params.glob {glob!r} chooses, {len(pairs)} have the mask "
                         f"params.masks {template!r} names and {len(bare)} have none"
                         f"{' (' + _some(bare) + ')' if bare else ''}; {len(spare)} other files in {where} are "
                         f"the mask of none of them{' (' + _some(spare) + ')' if spare else ''}; and {said}. The "
                         f"planes of this array are the {len(pairs)} pictures that have a mask: a picture without "
                         "one is left out, not given a plane of zeros, and a mask without a picture is not read. "
                         "If the files listed are masks of the pictures listed under names the pattern does not "
                         "fit, params.masks is wrong. If they are not, state what is left out: set "
                         f"params.unpaired_pictures to {len(bare)} and params.unpaired_masks to {len(spare)}, on "
                         "the raw and on the label")
    paired = {n for n, _ in pairs}
    wrong = [n for n in leave_out if n not in paired] or [n for n in leave_out if leave_out.count(n) > 1]
    if wrong:
        raise ValueError(f"params.leave_out names pictures that have a mask, by member name, each once; not so: "
                         f"{_some(wrong)}. A picture without a mask is left out already. The {len(pairs)} paired "
                         f"pictures params.glob chooses are {_some([n for n, _ in pairs], 4)}")
    pairs = [pair for pair in pairs if pair[0] not in set(leave_out)]
    if not pairs:
        raise ValueError("params.leave_out leaves out every paired picture; no plane remains")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(z, [n for n, _ in pairs])}. Give that as "
                         "params.canvas, the same to the raw and to its label; open then reads no picture")
    return (_Pictures if array == "pictures" else _Masks)(z, pairs, (canvas[0], canvas[1]))
