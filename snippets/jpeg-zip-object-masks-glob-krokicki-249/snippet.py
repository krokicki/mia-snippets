"""The instance masks of the images that `params.glob` chooses from the members of a zip: one JPEG mask file per
object, each as large as its image, merged into one plane of instance ids per image.

The images are the ones `jpeg-zip-glob` stacks along z from the same urls and glob, in the same order, so plane k
here labels its plane k; this snippet reads none of them. The masks of an image are the members that match one of
`params.masks`, a member name pattern in which `{stem}` stands for the image's file name without extension and
`{dir}` for the folder the image is in; wildcards may stand before `{stem}` as well as after it
(`{dir}/../mask/m*_{stem}.jpg`). A mask is JPEG, so its edge is not clean: a pixel belongs to the object where
the decoded value is at least `params.threshold`.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another).
`open_array` reads each zip's directory and decodes one mask for the height and width; `read` decodes the masks
of the planes it is asked for.
"""
import re
from fnmatch import fnmatchcase, translate
from posixpath import normpath
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEM = "{stem}"                 # in a masks pattern: the image's file name without folders and extension
DIR = "{dir}"                   # in a masks pattern: the folder the image is in, without a trailing slash
THRESHOLD = 128                 # a decoded mask value from here on is the object
MAX_ID = 65535                  # label planes are uint16

File = tuple[ZipFile, str, str]     # (open zip, its url, member name)


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    name = member.rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _natural(member: str) -> list[tuple[int, int | str]]:
    """A sort key that orders names with their digit runs as numbers: m2_a before m10_a."""
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", member) if p]


def _literal(text: str) -> str:
    """`text` as an fnmatch pattern that matches only itself."""
    return re.sub(r"([*?\[])", r"[\1]", text)


def _folders(z: ZipFile) -> str:
    """What a zip offers a pattern: its folders with the number of files directly in each and one file's name,
    for an error message."""
    count: dict[str, int] = {}
    first: dict[str, str] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
            first.setdefault(folder, n.rpartition("/")[2])
    shown = [f"{folder} ({n} files, e.g. {first[folder]})" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _pattern_of(template: str, image: str) -> str:
    """A masks pattern for one image, `{dir}` filled in and `..` resolved, `{stem}` still in it."""
    folder = image.rpartition("/")[0] or "."
    return normpath(template.replace(DIR, _literal(folder)))


def _masks_of(z: ZipFile, url: str, images: list[str], templates: list[str]) -> list[list[File]]:
    """The mask members of each image of one zip, in natural name order: those matching one of `templates` with
    `{stem}` and `{dir}` standing for that image. A member that fits two images raises."""
    by_stem: dict[str, list[int]] = {}
    for k, member in enumerate(images):
        by_stem.setdefault(_stem(member), []).append(k)
    lengths = sorted({len(s) for s in by_stem})
    # per image folder, each pattern as (what must match before the stem, what must match after it)
    parts: dict[str, list[tuple[re.Pattern, re.Pattern]]] = {}
    for member in images:
        folder = member.rpartition("/")[0]
        if folder not in parts:
            halves = [_pattern_of(t, member).partition(STEM) for t in templates]
            parts[folder] = [(re.compile(translate(before)), re.compile(translate(after)))
                             for before, _, after in halves]
    out: list[list[str]] = [[] for _ in images]
    for n in z.namelist():
        if n.endswith("/"):
            continue
        owners: set[int] = set()
        for length in lengths:              # every place in the name where the stem of an image stands
            for i in range(len(n) - length + 1):
                for k in by_stem.get(n[i:i + length], ()):
                    if k not in owners and any(
                            before.fullmatch(n, 0, i) and after.fullmatch(n, i + length)
                            for before, after in parts[images[k].rpartition("/")[0]]):
                        owners.add(k)
        if len(owners) > 1:
            raise ValueError(f"{url}::{n} matches params.masks for {len(owners)} images "
                             f"({', '.join(images[k] for k in sorted(owners)[:3])}); a mask belongs to one image. "
                             "Name the masks' folder with {dir} (the image's folder, '{dir}/../mask/...') or "
                             "choose one folder of images with params.glob")
        for k in owners:
            if n == images[k]:
                raise ValueError(f"params.masks matches the image {url}::{n} itself; it must name the mask files")
            out[k].append(n)
    for k, names in enumerate(out):
        if len(names) > MAX_ID:
            raise ValueError(f"{url}::{images[k]} has {len(names)} masks; ids are uint16, at most {MAX_ID}")
    return [[(z, url, n) for n in sorted(names, key=_natural)] for names in out]


class _Masks:
    """uint16 instance ids, one plane per image (zyx; yx when there is one image, as jpeg-zip-glob has it). A
    pixel holds the 1-based number of the mask that covers it among its image's masks in natural name order, 0
    where none does; where masks overlap, the one covering fewer pixels is on top. The last plane built is kept,
    so the patches of one image cost one decoding of its masks."""
    access = "plane"            # one image per plane: any y/x region costs decoding all the masks of that image
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size
    dtype = np.dtype("uint16")

    def __init__(self, masks: list[list[File]], threshold: int):
        self._masks = masks
        self._threshold = threshold
        self._last: tuple[int, np.ndarray] | None = None
        first = next(f for files in masks for f in files)
        self._canvas: tuple[int, int] = self._mask(first).shape     # a mask of another size raises at read
        self._first = first
        n = len(masks)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + self._canvas

    def _mask(self, f: File) -> np.ndarray:
        """One object's mask as a boolean (Y, X): the decoded JPEG at or above the threshold. A colour JPEG's
        pixel counts when any of its samples does (a grey mask saved as RGB has three equal samples)."""
        data = f[0].read(f[2])                  # zipfile inflates the member and checks its CRC
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{_name(f)} is not a JPEG (starts {data[:8]!r}); this snippet reads JPEG masks")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
            raise ValueError(f"{_name(f)}: decoded as {a.dtype} {a.shape}; a mask is an 8 bit grey (Y, X) or "
                             "three-sample (Y, X, 3) JPEG")
        return (a if a.ndim == 2 else a.max(axis=2)) >= self._threshold

    def _build(self, k: int) -> np.ndarray:
        found = []
        for number, f in enumerate(self._masks[k], 1):
            mask = self._mask(f)
            if mask.shape != self._canvas:
                raise ValueError(f"{_name(f)}: the mask is {mask.shape[0]}x{mask.shape[1]} (height x width), but "
                                 f"{_name(self._first)} is {self._canvas[0]}x{self._canvas[1]}; the masks of one "
                                 "array must all have the height and width of its images")
            pixels = np.flatnonzero(mask)
            found.append((len(pixels), number, pixels))
        plane = np.zeros(self._canvas, self.dtype)
        flat = plane.reshape(-1)
        # the masks covering more pixels first, so a smaller one stays whole on top of a larger one it overlaps;
        # of two that cover as many, the later in name order is on top
        for _, number, pixels in sorted(found, key=lambda m: (-m[0], m[1])):
            flat[pixels] = number
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        count = len(self._masks)
        if "z" not in self.axes:
            return self._plane(0)[idx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(count)[z])[idx]        # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(count)[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, templates = src.params.get("glob"), src.params.get("masks")
    count, threshold = src.params.get("count"), src.params.get("threshold", THRESHOLD)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'data/img/*.jpg', got {glob!r}")
    if isinstance(templates, str):
        templates = [templates]
    if templates is not None:
        for t in templates if isinstance(templates, list) else [None]:
            if (not isinstance(t, str) or t.count(STEM) != 1 or t.count(DIR) > 1
                    or (DIR in t and not t.startswith(DIR + "/"))):
                raise ValueError("params.masks must be one or more member name patterns of an image's masks, each "
                                 "with {stem} once, standing for the image's file name without extension, and "
                                 "optionally starting with {dir}/, the image's folder ('..' steps out of it), "
                                 f"such as '{{dir}}/../mask/m*_{{stem}}.jpg'; got {src.params.get('masks')!r}")
        if not templates or len(set(templates)) != len(templates):
            raise ValueError(f"params.masks must be one or more different patterns, got {templates!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not _whole(threshold) or threshold > 255:
        raise ValueError(f"params.threshold must be a whole number from 1 to 255, got {threshold!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images and masks (at most one '::'); the "
                             "pattern for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    masks: list[list[File]] = []
    for url in urls:
        z = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the IMAGES whose masks are "
                             f"read, the glob of the raw array, such as 'data/img/*.jpg'; {url} has {_folders(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        if templates is None:
            raise ValueError("params.masks is required: the member name pattern of one image's mask files, with "
                             "{stem} for the image's file name without extension and optionally {dir} for its "
                             f"folder, such as '{{dir}}/../mask/m*_{{stem}}.jpg'. The first image is {names[0]}; "
                             f"{url} has {_folders(z)}")
        found = _masks_of(z, url, names, templates)
        if not any(found):
            tried = ", ".join(repr(_pattern_of(t, names[0]).replace(STEM, _literal(_stem(names[0]))))
                              for t in templates)
            raise ValueError(f"no member of {url} matches params.masks {templates!r} for any of the {len(names)} "
                             f"images; for the first image, {names[0]}, that is {tried}. The zip has {_folders(z)}")
        masks += found
    if count is not None and count != len(masks):
        raise ValueError(f"params.count is {count}, but the urls and params.glob choose {len(masks)} images")
    return _Masks(masks, threshold)
