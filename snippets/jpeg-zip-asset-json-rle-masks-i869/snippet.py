"""The JPEG pictures of a zip and the instance masks that one annotation JSON of the same zip holds for them as
uncompressed run-lengths, in the layout of the Cell Instance Segmentation Dataset (CISD): a list `assets`, each
with a `file_name` and, under `annotations[].data[]`, its instances {category_name, bbox, mask: {counts, size}}.

The url is the zip. `params.annotations` names the JSON member and `params.images` a folder of the zip that holds
the assets' pictures: one picture each, `<folder>/<file_name>`, or a folder of pictures each,
`<folder>/<file_name without extension>/*.jpg`, the focal planes of one field in name order. An asset is a slot
of as many z planes as it has pictures there (asset k is z = k * depth .. k * depth + depth - 1), the assets in
the order of their file names. Without `params.masks` the array is the pictures (zcyx uint8, c = R, G, B); with
it, the instance masks (zyx uint16), an asset's one mask image repeated on every plane of its slot. Both take
the same params otherwise, so they pair plane by plane and pixel by pixel.

An asset's grid is the `size` [height, width] its masks state, so open reads no picture: the zip's directory and
the JSON only. Where the chosen assets differ in size every plane is `params.canvas` (height, width), the asset's
grid in its centre, at row (H - h) // 2 and column (W - w) // 2, with 0 around it; assets of one size (one asset,
for example) are read at that size. A picture is decoded when its plane is read, and one whose size is not its
asset's raises.

A mask's `counts` are the lengths of alternating runs of background and object, background first, along the rows
(row-major): the file's `bbox` is [first row, first column, last row, last column] of the object read that way,
and open checks every instance of the chosen assets against it, so a file whose runs go another way raises.
"""
import json
from collections import Counter
from fnmatch import fnmatchcase
from typing import NamedTuple
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
JPEG_NAMES = (".jpg", ".jpeg")
SHOWN = 30          # entries an error lists before it cuts the list

Grid = tuple[int, int]      # (height, width)


class _Asset(NamedTuple):
    name: str                                       # its file_name
    grid: Grid                                      # the size its masks state
    members: tuple[str, ...]                        # its pictures in the zip, one per z plane of its slot
    masks: tuple[tuple[int, int, np.ndarray], ...]  # per instance, in file order: (value, pixels, run lengths)


def _listed(items: list, shown: int = SHOWN) -> str:
    return ", ".join(str(i) for i in items[:shown]) + (f" and {len(items) - shown} more" if len(items) > shown else "")


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _stem(file_name: str) -> str:
    return file_name.rpartition(".")[0] or file_name


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _document(data: bytes, where: str) -> tuple[list[dict], list[str]]:
    """(assets, categories) of the annotation file, each asset with a file name of its own."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"{where}: not JSON: {e}") from None
    assets, categories = (doc.get("assets"), doc.get("categories")) if isinstance(doc, dict) else (None, None)
    if not (isinstance(assets, list) and assets and all(isinstance(a, dict) for a in assets)
            and isinstance(categories, list) and all(isinstance(c, str) for c in categories)
            and len(set(categories)) == len(categories)):
        keys = _listed(sorted(map(str, doc))) if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{where}: not an annotation file of this snippet's layout: it needs a list `assets` of "
                         f"objects and a list `categories` of distinct names; the file has {keys}. An MS COCO "
                         "file (`images`, `annotations`, `categories`) is read by the coco snippets")
    for a in assets:
        if not isinstance(a.get("file_name"), str) or not _stem(a["file_name"]) or "/" in a["file_name"]:
            raise ValueError(f"{where}: an asset needs a `file_name`, a picture's name without a folder: "
                             f"{str(a)[:120]}")
    twice = [s for s, n in Counter(_stem(a["file_name"]) for a in assets).items() if n > 1]
    if twice:
        raise ValueError(f"{where}: {len(twice)} file names (extension aside) belong to more than one asset, so "
                         f"an asset's pictures and masks cannot be told: {_listed(twice, 10)}")
    return assets, categories


def _choose(assets: list[dict], where: str, patterns: list[str] | None, subset: str | None) -> list[dict]:
    """The assets of `params.set` whose file name `params.assets` matches, in the order of their file names."""
    sets = Counter(str(a.get("set")) for a in assets)
    if subset is not None:
        if subset not in sets:
            raise ValueError(f"{where}: params.set {subset!r} is the `set` of no asset; the file's sets (set: "
                             f"number of assets) are {dict(sorted(sets.items()))}")
        assets = [a for a in assets if a.get("set") == subset]
    if patterns is not None:
        def fits(a: dict, pattern: str) -> bool:
            return fnmatchcase(a["file_name"], pattern) or fnmatchcase(_stem(a["file_name"]), pattern)

        idle = [p for p in patterns if not any(fits(a, p) for a in assets)]
        if idle:
            of_set = f" of set {subset!r}" if subset is not None else ""
            raise ValueError(f"{where}: params.assets {_listed(idle)} match(es) none of the {len(assets)} assets"
                             f"{of_set}; a pattern is matched (fnmatch, case-sensitive) with an asset's file_name, "
                             "with or without its extension; the file names are e.g. "
                             f"{_listed(sorted(a['file_name'] for a in assets), 10)}")
        assets = [a for a in assets if any(fits(a, p) for p in patterns)]
    return sorted(assets, key=lambda a: a["file_name"])


def _extent(counts: np.ndarray, width: int) -> list[int] | None:
    """[first row, first column, last row, last column] of the object that `counts` states row-major on a grid
    `width` wide, from the runs alone; None when it has no pixel."""
    ends = np.cumsum(counts)
    first, last = (ends - counts)[1::2], ends[1::2] - 1       # each object run's first and last pixel
    first, last = first[counts[1::2] > 0], last[counts[1::2] > 0]
    if not len(first):
        return None
    if (first // width != last // width).any():                # a run that goes on in the next row
        x0, x1 = 0, width - 1
    else:
        x0, x1 = int((first % width).min()), int((last % width).max())
    return [int(first[0] // width), x0, int(last[-1] // width), x1]


def _masks(asset: dict, categories: list[str], ids: str, where: str) -> tuple[Grid, tuple]:
    """One asset's grid and its instances as (value, pixels, run lengths), in file order, each checked: a known
    category, runs that fill the grid its `size` states, the same grid for all, and a `bbox` that is the extent
    of the object read row-major."""
    name, annotations = asset["file_name"], asset.get("annotations")
    if not (isinstance(annotations, list)
            and all(isinstance(an, dict) and isinstance(an.get("data"), list) for an in annotations)):
        raise ValueError(f"{where}: the asset {name!r} needs a list `annotations` of objects, each with a list "
                         f"`data` of instances; got {str(annotations)[:120]}")
    grid: Grid | None = None
    out: list[tuple[int, int, np.ndarray]] = []
    for inst in (i for an in annotations for i in an["data"]):
        what = f"{where}: instance {len(out) + 1} of {name!r}"
        mask = inst.get("mask") if isinstance(inst, dict) else None
        size, runs = (mask.get("size"), mask.get("counts")) if isinstance(mask, dict) else (None, None)
        if not (isinstance(size, list) and len(size) == 2 and all(map(_whole, size))):
            raise ValueError(f"{what} needs a `mask` with `size` [height, width] and `counts`, got {str(inst)[:120]}")
        category = inst.get("category_name")
        if category not in categories:
            raise ValueError(f"{what} has category_name {category!r}, which is none of the file's categories "
                             f"{categories}")
        try:
            counts = np.array(runs) if isinstance(runs, list) else np.empty(0)
        except (ValueError, OverflowError):                     # a ragged list
            counts = np.empty(0)
        if counts.ndim != 1 or not len(counts) or counts.dtype.kind not in "iu" or (counts < 0).any():
            raise ValueError(f"{what}: mask.counts must be a list of run lengths (whole numbers, not negative): "
                             f"an uncompressed run-length mask; got {str(runs)[:80]}")
        counts = counts.astype(np.int64)
        if int(counts.sum()) != size[0] * size[1]:
            raise ValueError(f"{what}: its run lengths sum to {int(counts.sum())}, not the {size[0]} x {size[1]} "
                             f"= {size[0] * size[1]} pixels of its mask.size")
        if grid is not None and grid != (size[0], size[1]):
            raise ValueError(f"{what} states the mask size {size}, an earlier instance of the asset "
                             f"{list(grid)}; an asset has one grid")
        grid = (size[0], size[1])
        extent = _extent(counts, grid[1])
        if extent is None:
            raise ValueError(f"{what}: its mask has no object pixel")
        if inst.get("bbox") != extent:
            raise ValueError(f"{what}: its bbox is {str(inst.get('bbox'))[:80]}, but read along the rows "
                             f"(row-major runs, background first) its mask spans [first row, first column, last "
                             f"row, last column] = {extent}. This snippet reads run lengths in that order only "
                             "and takes the bbox as the proof of it; a file whose runs go down the columns, or "
                             "whose bbox is written another way, is not read")
        value = len(out) + 1 if ids == "instance" else categories.index(category) + 1
        if value > 65535:
            raise ValueError(f"{what} needs the id {value}, beyond uint16")
        out.append((value, int(counts[1::2].sum()), counts))
    if grid is None:
        raise ValueError(f"{where}: the asset {name!r} has no instance, so the file states no size for it (the "
                         "size is the masks'); leave it out with params.assets or params.set")
    return grid, tuple(out)


def _paint(asset: _Asset) -> np.ndarray:
    """The asset's instances on its grid, 0 where there is none. The instances covering more pixels are painted
    first, so where two overlap the smaller is on top (the later in the file among equals)."""
    image = np.zeros(asset.grid, np.uint16)
    flat = image.reshape(-1)                                    # a view: row-major, as the runs are
    for value, _, counts in sorted(asset.masks, key=lambda m: -m[1]):
        flat[np.repeat(np.arange(len(counts)) % 2 == 1, counts)] = value
    return image


def _folders(members: list[str], assets: list[dict]) -> dict[str, dict[str, list[str]]]:
    """folder -> file_name -> the JPEG members that are that asset's pictures there, sorted by name: the member
    `<folder>/<file_name>`, or the members `<folder>/<file_name without extension>/<any name>`."""
    names = {a["file_name"] for a in assets}
    stems = {_stem(n): n for n in names}
    out: dict[str, dict[str, list[str]]] = {}
    for member in sorted(members):
        if not member.lower().endswith(JPEG_NAMES):
            continue
        folder, _, base = member.rpartition("/")
        if base in names:
            out.setdefault(folder, {}).setdefault(base, []).append(member)
        elif folder.rpartition("/")[2] in stems:
            parent, _, stem = folder.rpartition("/")
            out.setdefault(parent, {}).setdefault(stems[stem], []).append(member)
    return out


def _offers(folders: dict[str, dict[str, list[str]]]) -> str:
    """What `params.images` is chosen from."""
    if not folders:
        return "the zip has no JPEG member named as an asset's file_name, or in a folder named as one"
    lines = []
    for folder, pictures in sorted(folders.items()):
        depths = sorted(Counter(len(m) for m in pictures.values()).items())
        lines.append(f"{folder or '(top level)'!r}: {len(pictures)} assets, "
                     + " or ".join(f"{d} picture(s) each" + (f" ({n} assets)" if len(depths) > 1 else "")
                                   for d, n in depths))
    return "the zip's folders with the assets' pictures are " + _listed(lines)


class _Slots:
    """One asset per slot of `depth` z planes: its pictures (zcyx uint8), or its mask image repeated (zyx uint16)."""
    access = "plane"            # a y/x region costs decoding its picture, or painting its asset's masks
    voxel_size_nm = None        # the file states no pixel size, and a JPEG's density is a print size

    def __init__(self, zf: ZipFile, url: str, assets: list[_Asset], depth: int, canvas: Grid | None, masks: bool,
                 where: str):
        self._zf, self._url, self._assets, self._depth, self._canvas = zf, url, assets, depth, canvas
        self._masks, self._where = masks, where
        grid = canvas or assets[0].grid         # without a canvas all assets have one grid
        self.axes = "zyx" if masks else "zcyx"
        self._plane_shape = grid if masks else (3, *grid)
        self.shape = (len(assets) * depth, *self._plane_shape)
        self.dtype = np.dtype(np.uint16 if masks else np.uint8)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])     # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(self.shape[0])[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, bool)[inner].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, z: int) -> np.ndarray:
        k, p = divmod(z, self._depth)
        key = k if self._masks else z           # an asset's mask image is the same on every plane of its slot
        if self._last is None or self._last[0] != key:
            asset = self._assets[k]
            image = _paint(asset) if self._masks else self._picture(asset, p)
            if self._canvas is not None:
                (h, w), (H, W) = asset.grid, self._canvas
                plane = np.zeros(self._plane_shape, self.dtype)
                plane[..., (H - h) // 2:(H - h) // 2 + h, (W - w) // 2:(W - w) // 2 + w] = image
                image = plane
            self._last = (key, image)
        return self._last[1]

    def _picture(self, asset: _Asset, p: int) -> np.ndarray:
        """Picture `p` of the asset, decoded: (3, height, width) uint8, of the size the asset's masks state."""
        name = f"{self._url}::{asset.members[p]}"
        data = self._zf.read(asset.members[p])              # zipfile inflates the member and checks its CRC
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.ndim == 2:                                     # a grey JPEG: R = G = B
            a = np.repeat(a[:, :, None], 3, axis=2)
        if a.ndim != 3 or a.shape[2] != 3 or a.dtype != np.uint8:
            raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}; this snippet reads 8-bit grey and "
                             "three-sample (RGB) JPEGs")
        if a.shape[:2] != asset.grid:
            raise ValueError(f"{name} is {a.shape[0]}x{a.shape[1]} (height x width), but the masks of "
                             f"{asset.name!r} in {self._where} state {asset.grid[0]}x{asset.grid[1]}: the masks "
                             "are not on this picture's pixels")
        return np.moveaxis(a, 2, 0)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    annotations, images, masks, canvas = p.get("annotations"), p.get("images"), p.get("masks", False), p.get("canvas")
    patterns, subset, ids = p.get("assets"), p.get("set"), p.get("ids")
    if not isinstance(masks, bool):
        raise ValueError(f"params.masks must be true (the instance masks) or false (the pictures), got {masks!r}")
    if ids is not None and (ids not in IDS or not masks):
        raise ValueError(f"params.ids says what a pixel of the masks holds, one of {IDS}, and goes with masks: "
                         f"true only; got ids {ids!r} with masks {masks!r}")
    if isinstance(patterns, str):
        patterns = [patterns]
    if patterns is not None and not (isinstance(patterns, list) and patterns
                                     and all(isinstance(v, str) and v for v in patterns)):
        raise ValueError("params.assets must be a pattern over the assets' file names, or a list of them, e.g. "
                         f"'0241_BB_01471' or ['*_BB_*', '*_BC_*']; got {p.get('assets')!r}")
    if subset is not None and not isinstance(subset, str):
        raise ValueError(f"params.set must be the name of one of the file's sets, e.g. 'train'; got {subset!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError("the urls must be one url, the zip that holds the pictures and the annotation JSON, got "
                         f"{list(src.urls)}; the JSON's member name goes in params.annotations and the pictures' "
                         "folder in params.images")
    url = src.urls[0]
    zf = _open_zip(url, io)
    members = [n for n in zf.namelist() if not n.endswith("/")]
    if not isinstance(annotations, str) or annotations not in members:
        jsons = sorted(n for n in members if n.lower().endswith(".json"))
        raise ValueError(f"params.annotations must be the member name of the annotation JSON in {url}; got "
                         f"{annotations!r}, which is no member; "
                         + (f"its .json members are {_listed(jsons)}" if jsons else
                            "the zip has no .json member, so this snippet cannot read it"))
    where = f"{url}::{annotations}"
    listed, categories = _document(zf.read(annotations), where)        # CRC-checked
    folders = _folders(members, listed)
    folder = images.rstrip("/") if isinstance(images, str) else None
    if folder not in folders:
        raise ValueError(f"params.images must be the folder of {url} that holds the assets' pictures, one each "
                         "(<folder>/<file_name>) or a folder of them each (<folder>/<file_name without "
                         f"extension>/*.jpg, one per z plane); got {images!r}; {_offers(folders)}")
    chosen = _choose(listed, where, patterns, subset)
    pictures = folders[folder]
    missing = [a["file_name"] for a in chosen if a["file_name"] not in pictures]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(chosen)} chosen assets of {where} have no picture in "
                         f"params.images {folder!r}: {_listed(missing, 10)}; narrow params.assets to the assets "
                         "the folder holds")
    depths = Counter(len(pictures[a["file_name"]]) for a in chosen)
    if len(depths) > 1:
        raise ValueError(f"the chosen assets differ in their number of pictures in params.images {folder!r} "
                         f"(pictures: number of assets) {dict(sorted(depths.items()))}; an array's slots have one "
                         "depth: choose the assets of one depth with params.assets")
    depth = next(iter(depths))
    assets = []
    for a in chosen:
        grid, instances = _masks(a, categories, ids or "instance", where)
        assets.append(_Asset(a["file_name"], grid, tuple(pictures[a["file_name"]]), instances))

    sizes = Counter(a.grid for a in assets)
    need = [max(h for h, _ in sizes), max(w for _, w in sizes)]
    if (canvas is None and len(sizes) > 1) or (canvas is not None and (canvas[0] < need[0] or canvas[1] < need[1])):
        fill = 1 - sum(h * w * n for (h, w), n in sizes.items()) / (len(assets) * need[0] * need[1])
        stated = (", ".join(f"{h}x{w}: {n}" for (h, w), n in sorted(sizes.items())) if len(sizes) <= SHOWN else
                  f"{len(sizes)} sizes, heights {min(h for h, _ in sizes)}..{need[0]} and widths "
                  f"{min(w for _, w in sizes)}..{need[1]}")
        raise ValueError(f"params.canvas must be [height, width] of every plane and hold the largest asset, got "
                         f"{canvas!r}; the masks of the {len(assets)} chosen assets of {where} state (height x "
                         f"width: number of assets) {stated}, so the smallest canvas is {need}, of which "
                         f"{fill:.0%} would be fill (0 around each asset, which sits in the centre of its plane). "
                         "Nothing is cropped; give the pictures and the masks the same canvas. Assets of one "
                         "size need none: params.assets with one asset's name reads it at its own size")
    return _Slots(zf, url, assets, depth, (canvas[0], canvas[1]) if canvas is not None else None, masks, where)
