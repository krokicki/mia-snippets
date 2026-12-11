"""8 or 16 bit grey PNG images of differing height and width, members of a plain (uncompressed) tar chosen by a
glob over their names, one image per z plane; or, with `class_files` and `classes`, the class of each of those
images, read from a small text member beside it and painted on the image's pixels.

An array has one shape and the images do not, so every plane is a canvas of `params.canvas` (height, width): an
image's pixels sit unchanged in the centre of its plane and the rest of the plane is 0, which is not data.
Nothing is cropped or resampled.

A tar has no index. `open_array` walks its headers (pax and GNU long names included) through `io.open`, reads
the 29-byte PNG header of every image the glob matches, and in the label form the class file of every image it
keeps; no pixel is decoded there. The sizes and the classes are therefore known at open: the array can be limited
to a size class (`skip_larger`, `skip_fitting`), and a param that is missing or does not fit raises with what
the tar holds (its name patterns, the images' sizes, the class files' texts).

The label form presents a per-image classification as a semantic map: plane k holds, on the pixels of image k,
the 1-based position in `params.classes` of the text in that image's class file, and 0 around the image. The ids
start at 1 because 0 is taken by the canvas: a class whose file says `0` gets an id like any other."""
import io as stdio
import struct
import tarfile
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-tar-canvas-glob-krokicki-116"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # the PNG signature (8), the IHDR chunk's length and type (8) and its 13 bytes
WINDOW = 4 << 20        # bytes the header walk asks `io` for at a time: headers lie a few KiB apart
CLASS_BYTES = 64        # a class file is a word or a number; a longer member is not one
MAX_CLASSES = 255       # class ids are uint8, 0 being the canvas
SHOWN = 12              # name patterns, names or texts quoted in an error
COLOUR = {0: "grey", 2: "RGB", 3: "palette", 4: "grey + alpha", 6: "RGB + alpha"}


def _patterns(files: dict[str, tuple[int, int]]) -> str:
    """What the tar holds, for an error: its regular files by folder and by what follows the first dot of the
    file name, most frequent first, e.g. `*.image.png (563), *.label.cls (563)`."""
    counts: Counter[str] = Counter()
    for name in files:
        folder, _, leaf = name.rpartition("/")
        _, dot, ending = leaf.partition(".")
        counts[f"{folder + '/' if folder else ''}*{dot}{ending}"] += 1
    shown = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    more = f", ... ({len(shown)} patterns in all)" if len(shown) > SHOWN else ""
    return (f"the tar's {len(files)} files by name pattern: "
            + ", ".join(f"{k} ({n})" for k, n in shown[:SHOWN]) + more + f"; e.g. {min(files)!r}")


def _files(base: BinaryIO, url: str) -> dict[str, tuple[int, int]]:
    """{name: (offset of its bytes, their length)} of the tar's regular members, a leading ./ aside. Every header
    is read, in archive order: a name written twice is its later entry, as tar reads it."""
    try:
        with tarfile.open(fileobj=base, mode="r:") as tar:
            files = {m.name.removeprefix("./"): (m.offset_data, m.size)
                     for m in tar if m.isreg() and not m.issparse()}
            end = tar.offset        # where the walk stopped: at the zero blocks that end a tar, or at its last byte
        base.seek(end)
        if base.read(1024).strip(b"\0"):      # tarfile ends its listing without a word at a header it cannot read
            raise tarfile.ReadError(f"no member header at byte {end}, after {len(files)} files: the tar is cut "
                                    "off or damaged")
    except tarfile.TarError as e:
        base.seek(0)
        raise ValueError(f"{url} is not read as a plain tar ({e}; it starts {base.read(8)!r}): this snippet reads "
                         "a whole, uncompressed tar; a tar.gz or a zip needs another snippet") from None
    if not files:
        raise ValueError(f"{url} is a tar without a regular file")
    return files


def _header(base: BinaryIO, url: str, name: str, offset: int, size: int) -> tuple[int, int, int]:
    """(height, width, bit depth) of the PNG member `name`, from its first bytes; raises when it is not an 8 or
    16 bit grey PNG."""
    base.seek(offset)
    head = base.read(min(size, HEAD))
    if len(head) < HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"member {name!r} of {url} is not a PNG (it starts {head[:8]!r}); params.members is to "
                         "match the images only")
    w, h, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour != 0 or depth not in (8, 16) or not h or not w:
        raise ValueError(f"member {name!r} of {url} is a {w}x{h} (width x height) {depth}-bit "
                         f"{COLOUR.get(colour, f'colour type {colour}')} PNG; this snippet reads 8 and 16 bit grey "
                         "PNGs")
    return h, w, depth


def _size(value: object) -> bool:
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in value))


def _sizes(dims: list[tuple[int, int]]) -> str:
    """The heights and widths of the images, for an error: their ranges and how many fit each square."""
    hs, ws = [h for h, _ in dims], [w for _, w in dims]
    fit, edge = [], 32
    while True:
        n = sum(h <= edge and w <= edge for h, w in dims)
        fit.append(f"{n} fit {edge}x{edge}")
        if n == len(dims):
            break
        edge *= 2
    return (f"the {len(dims)} images that params.members matches are {min(hs)} to {max(hs)} pixels high and "
            f"{min(ws)} to {max(ws)} wide (height x width; {', '.join(fit)}), so [{max(hs)}, {max(ws)}] is the "
            "smallest canvas that holds them all")


def _fits(dim: tuple[int, int], box: list[int] | None) -> bool:
    return box is not None and dim[0] <= box[0] and dim[1] <= box[1]


def _quoted(counts: Counter[str]) -> str:
    shown = sorted(counts.items())
    more = f", ... ({len(shown)} texts in all)" if len(shown) > SHOWN else ""
    return ", ".join(f"{t!r} ({n} file{'s' if n > 1 else ''})" for t, n in shown[:SHOWN]) + more


def _class_texts(base: BinaryIO, url: str, files: dict[str, tuple[int, int]], images: list[str],
                 pair: object) -> list[str]:
    """The text of each image's class file, in the images' order. The class file of an image is the member
    whose name is the image's with its ending `pair[0]` replaced by `pair[1]`."""
    if not (isinstance(pair, (list, tuple)) and len(pair) == 2 and all(isinstance(t, str) and t for t in pair)
            and pair[0] != pair[1]):
        raise ValueError(f"params.class_files must be [old, new], the ending of an image's member name and the "
                         f"ending of its class file's (e.g. ['.image.png', '.label.cls']), got {pair!r}; "
                         f"{_patterns(files)}")
    old, new = pair
    texts = []
    for name in images:
        if not name.endswith(old):
            raise ValueError(f"params.class_files {list(pair)!r}: the image {name!r} does not end with {old!r}; "
                             f"{_patterns(files)}")
        member = name[:len(name) - len(old)] + new
        if member not in files:
            raise ValueError(f"params.class_files {list(pair)!r}: the image {name!r} of {url} has no class file "
                             f"{member!r}; {_patterns(files)}")
        offset, size = files[member]
        base.seek(offset)
        data = base.read(min(size, CLASS_BYTES + 1))
        try:
            text = data.decode("ascii").strip()
        except UnicodeDecodeError:
            text = ""
        if size > CLASS_BYTES or len(data) != size or not text or not text.isprintable():
            raise ValueError(f"member {member!r} of {url} ({size} bytes, starting {data[:16]!r}) is not a class "
                             f"file: one is at most {CLASS_BYTES} bytes of ASCII text, a class's number or name")
        texts.append(text)
    return texts


def _class_ids(texts: list[str], classes: object, url: str) -> list[int]:
    """The class id of each image: the 1-based position of its class file's text in `classes`."""
    found = f"the class files of the {len(texts)} images of this array hold: {_quoted(Counter(texts))}"
    names = [str(c) for c in classes] if isinstance(classes, (list, tuple)) else []
    if (not names or len(names) > MAX_CLASSES or len(set(names)) != len(names)
            or not all(isinstance(c, (str, int)) and not isinstance(c, bool) for c in classes)):
        raise ValueError(f"params.classes must list the texts of the class files in class id order (id = position, "
                         f"from 1; at most {MAX_CLASSES}, none twice; a number is read as its text), got "
                         f"{classes!r}; {found} ({url})")
    missing = Counter(t for t in texts if t not in names)
    if missing:
        raise ValueError(f"params.classes {names} lacks {_quoted(missing)}; {found} ({url}). Every text needs an "
                         "id: 0 is the canvas around an image, not a class")
    return [names.index(t) + 1 for t in texts]


class _Stack:
    """One image per z plane, each in the centre of a canvas of 0: the image's pixels, or its class id on every
    one of them. An image is decoded when a region that meets it is read; the last one decoded is kept."""
    axes = "zyx"
    access = "plane"            # a y/x region that meets an image costs decoding that image whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size

    def __init__(self, base: BinaryIO, url: str, planes: list[tuple[str, int, int, int, int]],
                 canvas: tuple[int, int], dtype: np.dtype, ids: list[int] | None):
        self._base, self._url, self._canvas, self._ids = base, url, canvas, ids
        self._planes = planes   # (member name, offset of its bytes in the tar, their length, height, width)
        self.shape = (len(planes), *canvas)
        self.dtype = np.dtype(np.uint8) if ids is not None else dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x, z = region.get("y", slice(None)), region.get("x", slice(None)), region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, bool)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: image k's pixels, or its class id, where the region meets the image and
        0 elsewhere."""
        (H, W), (h, w) = self._canvas, self._planes[k][3:]
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]                   # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if on_y.any() and on_x.any():
            at = np.ix_(np.flatnonzero(on_y), np.flatnonzero(on_x))
            if self._ids is not None:
                out[at] = self._ids[k]
            else:
                out[at] = self._image(k)[np.ix_(rows[on_y] - top, cols[on_x] - left)]
        return out[0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]

    def _image(self, k: int) -> np.ndarray:
        """Image k decoded, (h, w)."""
        if self._last is None or self._last[0] != k:
            name, offset, size, h, w = self._planes[k]
            self._base.seek(offset)
            data = self._base.read(size)
            if len(data) != size:
                raise OSError(f"member {name!r} of {self._url}: {size} bytes at {offset} read back as {len(data)}")
            a = np.asarray(imagecodecs.png_decode(data))
            if a.shape != (h, w) or a.dtype != self.dtype:
                raise ValueError(f"member {name!r} of {self._url} decodes as {a.dtype} {list(a.shape)}, its header "
                                 f"says {self.dtype} [{h}, {w}] (a grey PNG with a transparent colour decodes with "
                                 "an alpha sample)")
            self._last = (k, a)
        return self._last[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME} takes one url, the tar's own (the images are chosen by params.members, not by a "
                         f"::<glob> part of the url), got {list(src.urls)}")
    url = src.urls[0]
    try:
        base = io.open(url)
    except NeedsFetch:          # a server that states no length: the tar whole, once
        base = open(io.fetch(url), "rb")
    scan = stdio.BufferedReader(base, WINDOW)       # the walk's 512-byte reads, served WINDOW bytes at a time
    try:
        files = _files(scan, url)
        glob = p.get("members")
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.members must be a glob over the tar's member names that matches the images "
                             f"(fnmatch syntax, * also crosses /), got {glob!r}; {_patterns(files)}")
        names = sorted(n for n in files if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"params.members {glob!r} matches no member of {url}; {_patterns(files)}")
        heads = {n: _header(scan, url, n, *files[n]) for n in sorted(names, key=lambda n: files[n][0])}
        depth = heads[names[0]][2]
        for n in names:
            if heads[n][2] != depth:
                raise ValueError(f"member {n!r} of {url} is a {heads[n][2]}-bit PNG and {names[0]!r} a {depth}-bit "
                                 "one; the images of one array have one bit depth, so narrow params.members")
        dims = [heads[n][:2] for n in names]
        canvas, fitting = p.get("canvas"), p.get("skip_fitting")
        if not _size(canvas):
            raise ValueError(f"params.canvas must be [height, width] of the planes, two whole numbers >= 1, got "
                             f"{canvas!r}; {_sizes(dims)} ({url})")
        if fitting is not None and not (_size(fitting) and _fits(tuple(fitting), canvas)
                                        and tuple(fitting) != tuple(canvas)):
            raise ValueError(f"params.skip_fitting must be [height, width], no larger than params.canvas {canvas} "
                             f"and not equal to it, got {fitting!r}")
        skip = p.get("skip_larger", False)
        if not isinstance(skip, bool):
            raise ValueError(f"params.skip_larger must be true or false, got {skip!r}")
        wanted = [n for n in names if not _fits(heads[n][:2], fitting)]
        large = [n for n in wanted if not _fits(heads[n][:2], canvas)]
        if large and not skip:
            h, w = heads[large[0]][:2]
            raise ValueError(f"params.canvas {canvas} does not hold {len(large)} of the images, e.g. {large[0]!r} "
                             f"({h}x{w}); {_sizes(dims)} ({url}). Give a larger canvas, or skip_larger: true to "
                             "leave them out of this array")
        kept = [n for n in wanted if _fits(heads[n][:2], canvas)]
        if not kept:
            raise ValueError(f"no image is left for canvas {canvas}, skip_larger {skip}, "
                             f"skip_fitting {fitting}; {_sizes(dims)} ({url})")
        count = p.get("count")
        if count is not None and count != len(kept):
            raise ValueError(f"params.count is {count!r}, but the array has {len(kept)} planes: {len(names)} "
                             f"members of {url} match {glob!r}, {len(names) - len(wanted)} are left out by "
                             f"skip_fitting and {len(large)} by skip_larger")
        ids = None
        if p.get("class_files") is not None or p.get("classes") is not None:
            ids = _class_ids(_class_texts(scan, url, files, kept, p.get("class_files")), p.get("classes"), url)
    finally:
        scan.detach()           # the buffer goes, the file stays open for the reads
    planes = [(n, *files[n], *heads[n][:2]) for n in kept]
    return _Stack(base, url, planes, (int(canvas[0]), int(canvas[1])), np.dtype("uint8" if depth == 8 else "uint16"),
                  ids)
