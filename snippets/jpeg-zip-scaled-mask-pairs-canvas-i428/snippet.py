"""Grey pictures saved as JPEGs in a zip, and their binary masks, JPEGs of the same zip that are stored smaller
than the picture they were drawn on: one pair per z plane, the mask on its picture's grid.

The urls are member urls, `<zip url>::<member or glob>`, resolved by `io.expand`; every file is taken whole with
`io.fetch`, one request for a member, its CRC checked. `read: image` gives the pictures (zyx, uint8) and `read:
mask` the masks as 0/1 (zyx, uint8), with `images` naming the pictures the masks belong to.

- A picture is a grey image: a JPEG of one component as it is, a JPEG of three as its green sample, provided that
  the three samples are the same in nearly every pixel (a grey picture saved as colour, with a caption drawn in
  colour at most). A colour picture raises.
- A mask is thresholded at 128, so the greys JPEG leaves around black and white are no classes. A first or last
  row or column that is white from end to end, next to one that is not, is the frame of the export and is read
  as 0.
- A mask smaller than its picture is put on the picture's grid by nearest neighbour: picture pixel (y, x) takes
  mask pixel ((2y + 1) h // 2H, (2x + 1) w // 2W). That is done only where height and width are scaled by one
  factor (the mask shows the whole picture); any other pair raises, with both sizes.
- The pictures differ in size, so every plane is a canvas: the picture, or its mask, unchanged in the centre and
  0 around it. The canvas is the largest height and width among the pictures, read from every header at open, or
  the one the binding gives.
"""
import struct
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

THRESHOLD = 128         # a mask pixel is 1 where the stored grey is at least this
MID = (64, 192)         # the greys [64, 192) that a black and white mask keeps next to none of through JPEG
MAX_MID = 0.05          # a file with a larger share of them is a picture, not a binary mask
MAX_COLOUR = 0.02       # a three-component picture with a larger share of pixels whose samples differ is colour
GREEN = 1               # the sample a grey picture saved as colour is read from
FRAME_LINE = 0.99       # an edge line at least this white ...
FRAME_NEXT = 0.5        # ... beside a line less white than this is the export's frame
TOLERANCE = 2           # mask pixels by which height and width may disagree about the factor (rounded sizes)
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # the markers of a frame header (SOF0 ... SOF15)
BARE = frozenset(range(0xD0, 0xD9)) | {0x01}                # markers with no length after them
SHOWN = 5               # names an error quotes of each kind
FOLDERS = 30            # folders an error lists
NAMES = 3               # names an error gives of each folder


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member or glob), or (url, None) for a url that names no member."""
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _frame(data: bytes, what: str) -> tuple[int, int, int]:
    """(height, width, components) of an 8-bit JPEG, from its frame header. Nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (starts {data[:8]!r})")
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                  # a fill byte before the marker
            i += 1
        elif marker in BARE:
            i += 2
        elif marker in FRAME and i + 10 <= len(data):
            bits, height, width, parts = struct.unpack_from(">BHHB", data, i + 4)
            if bits != 8 or parts not in (1, 3) or height == 0 or width == 0:
                raise ValueError(f"{what} is a {bits}-bit JPEG of {parts} components, {height} x {width} (height "
                                 "x width); this snippet reads 8-bit JPEGs of one component (grey) or three")
            return height, width, parts
        elif marker in (0xDA, 0xD9) or marker in FRAME:     # the scan, or the end, before any whole frame header
            break
        else:
            i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    raise ValueError(f"{what}: no JPEG frame header in its {len(data)} bytes (cut short or damaged)")


def _decode(data: bytes, what: str) -> np.ndarray:
    """The decoded samples, (h, w) or (h, w, 3), checked against the frame header."""
    h, w, parts = _frame(data, what)
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or a.shape != ((h, w) if parts == 1 else (h, w, 3)):
        raise ValueError(f"{what}: decoded as {a.dtype} {a.shape}, but its frame header gives {h} x {w} (height x "
                         f"width) with {parts} components of 8 bits")
    return a


def _picture(data: bytes, what: str) -> np.ndarray:
    """A grey picture, (h, w): the one component of a grey JPEG, or the green sample of a three-component JPEG
    whose samples are the same in nearly every pixel."""
    a = _decode(data, what)
    if a.ndim == 2:
        return a
    differ = int(np.count_nonzero((a != a[..., GREEN:GREEN + 1]).any(axis=2)))
    if differ > MAX_COLOUR * a.shape[0] * a.shape[1]:
        raise ValueError(f"{what} is a colour picture: its red, green and blue samples differ in "
                         f"{differ / (a.shape[0] * a.shape[1]):.1%} of its pixels. This snippet reads grey "
                         f"pictures, also those saved as colour (samples that differ in at most {MAX_COLOUR:.0%} "
                         "of the pixels, a caption drawn in colour), and no colour. Do the urls name the pictures?")
    return np.ascontiguousarray(a[..., GREEN])


def _mask(data: bytes, what: str) -> np.ndarray:
    """A mask as 0/1, (h, w), at the size it is stored in: thresholded, its frame lines taken off."""
    a = _decode(data, what)
    if a.ndim == 3:
        differ = int(np.count_nonzero((a != a[..., GREEN:GREEN + 1]).any(axis=2)))
        if differ > MAX_COLOUR * a.shape[0] * a.shape[1]:
            raise ValueError(f"{what} is a colour image: its red, green and blue samples differ in "
                             f"{differ / (a.shape[0] * a.shape[1]):.1%} of its pixels; a black and white mask "
                             "saved as a colour JPEG has three samples that are the same. This snippet reads no "
                             "masks painted in colours. Do the urls name the masks?")
        a = a[..., GREEN]
    mid = int(np.count_nonzero((a >= MID[0]) & (a < MID[1])))
    if mid > MAX_MID * a.size:
        raise ValueError(f"{what}: {mid / a.size:.1%} of its pixels are greys from {MID[0]} to {MID[1] - 1} "
                         f"(stored values {int(a.min())} to {int(a.max())}); a binary mask saved as JPEG has "
                         f"next to none (at most {MAX_MID:.0%} are taken), so this is a picture or a mask of "
                         "several classes, which this snippet does not threshold. Do the urls name the masks?")
    mask = (a >= THRESHOLD).astype(np.uint8)
    if mask.shape[0] > 1 and mask.shape[1] > 1:
        lines = ((mask[0], mask[1]), (mask[-1], mask[-2]), (mask[:, 0], mask[:, 1]), (mask[:, -1], mask[:, -2]))
        frame = [line.mean() >= FRAME_LINE and inner.mean() < FRAME_NEXT for line, inner in lines]
        for (line, _), is_frame in zip(lines, frame):   # judged first: a corner belongs to two lines
            if is_frame:
                line[:] = 0                 # a view: the line of the mask itself
    return mask


def _same_view(picture: tuple[int, int], mask: tuple[int, int]) -> bool:
    """Whether a mask of this size can be the whole picture scaled by one factor of 1 or more: no larger than the
    picture, and height and width scaled alike, to within TOLERANCE mask pixels (sizes are rounded)."""
    (H, W), (h, w) = picture, mask
    return h <= H and w <= W and abs(h * W - w * H) <= TOLERANCE * min(H, W)


def _refusal(picture_url: str, picture: tuple[int, int], mask_url: str, mask: tuple[int, int]) -> str:
    (H, W), (h, w) = picture, mask
    return (f"{mask_url} is {h} x {w} (height x width) and its picture {picture_url} is {H} x {W}: the picture is "
            f"{H / h:.4f} times as high as the mask and {W / w:.4f} times as wide. This snippet puts a mask on "
            "its picture's grid only where the mask is the whole picture made smaller, or of the same size (the "
            f"two factors at least 1 and the same to within {TOLERANCE} mask pixels over the image); a mask that "
            "is larger, or that shows another part of the picture, cannot be placed without knowing where it "
            "lies, which no file says")


def _fixed(glob: str) -> tuple[str, str]:
    """The text of a pattern before its first wildcard and after its last one: what every match starts and ends
    with."""
    first = min((glob.index(ch) for ch in "*?[" if ch in glob), default=len(glob))
    if first == len(glob):
        return glob, ""
    return glob[:first], glob[max(first, *(glob.rfind(ch) for ch in "*?]")) + 1:]


def _key(name: str, glob: str) -> str:
    """What is left of a name between its pattern's fixed start and end: the part that pairs a mask with its
    picture."""
    start, end = _fixed(glob)
    return name[len(start):len(name) - len(end)]


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _offers(url: str, members: list[str]) -> str:
    """The folders of a zip that hold members named as JPEGs, for an error: the choices of a pattern."""
    folders: dict[str, list[str]] = {}
    for n in sorted(members):
        if n.lower().endswith((".jpg", ".jpeg")):
            folders.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    if not folders:
        return f"{url} has no member named .jpg or .jpeg among its {len(members)}: {_quote(sorted(members))}"
    rows = [f"{(folder + '/') if folder else '(top level)'!r} {len(names)} (e.g. "
            f"{', '.join(repr(n) for n in names[:NAMES])})" for folder, names in list(folders.items())[:FOLDERS]]
    more = f"; ... ({len(folders)} folders in all)" if len(folders) > FOLDERS else ""
    return f"{url} holds .jpg/.jpeg members in these folders: " + "; ".join(rows) + more


class _Planes:
    """One pair per z plane, each in the centre of a canvas of 0. A file is fetched and decoded when a region that
    meets it is read; the last one decoded is kept, so the patches of one plane cost one decoding."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, io: IO, pictures: list[str], masks: list[str] | None, canvas: tuple[int, int] | None):
        self._io, self._pictures, self._masks = io, pictures, masks
        self._sizes: dict[int, tuple[int, int]] = {}        # plane -> (height, width) of its picture
        self._last: tuple[int, np.ndarray] | None = None
        if canvas is None:      # measure: every picture's header, and for masks every pair's two sizes
            for k in range(len(pictures)):
                self._size(k)
                if masks is not None:
                    self._check(k, _frame(self._bytes(masks[k]), masks[k])[:2])
            canvas = (max(s[0] for s in self._sizes.values()), max(s[1] for s in self._sizes.values()))
        self._canvas = canvas
        self.shape = (len(pictures), *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self._canvas)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _bytes(self, url: str) -> bytes:
        return self._io.fetch(url).read_bytes()     # the member whole, inflated and CRC-checked by io

    def _size(self, k: int) -> tuple[int, int]:
        """(height, width) of picture k, from its frame header."""
        if k not in self._sizes:
            self._sizes[k] = _frame(self._bytes(self._pictures[k]), self._pictures[k])[:2]
        return self._sizes[k]

    def _check(self, k: int, mask: tuple[int, int]) -> None:
        if not _same_view(self._size(k), mask):
            raise ValueError(_refusal(self._pictures[k], self._size(k), self._masks[k], mask))

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: picture k's pixels, or its mask's, where the region meets the picture,
        and 0 elsewhere."""
        (H, W), (h, w) = self._canvas, self._size(k)
        if h > H or w > W:
            raise ValueError(f"{self._pictures[k]} is {h} x {w} (height x width), larger than params.canvas "
                             f"{H} x {W}. Nothing is cropped: leave params.canvas out and the snippet measures "
                             "the canvas that holds every picture")
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]                   # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if on_y.any() and on_x.any():
            image = self._image(k)
            ih, iw = image.shape                    # the picture's size, or the smaller one its mask is stored in
            out[np.ix_(on_y, on_x)] = image[np.ix_(((2 * (rows[on_y] - top) + 1) * ih) // (2 * h),
                                                   ((2 * (cols[on_x] - left) + 1) * iw) // (2 * w))]
        return out[0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]

    def _image(self, k: int) -> np.ndarray:
        """Picture k as grey (h, w), or its mask as 0/1 at the size the mask is stored in."""
        if self._last is None or self._last[0] != k:
            if self._masks is None:
                image = _picture(self._bytes(self._pictures[k]), self._pictures[k])
            else:
                image = _mask(self._bytes(self._masks[k]), self._masks[k])
                self._check(k, image.shape)
            self._last = (k, image)
        return self._last[1]


def _members(url: str, io: IO) -> tuple[str, str, list[str], list[str]]:
    """(zip url, the url's member or glob, the members it stands for, every member of the zip)."""
    zip_url, member = _split(url)
    if member is None:
        raise ValueError(f"{url} names a file, not its members: the urls of this snippet are member urls, "
                         "'<zip url>::<member name or glob>' (fnmatch; `*` also crosses `/`), e.g. "
                         f"'<zip url>::data/*_image.jpg'. {_offers(url, io.list(url))}")
    if "::" in member:
        raise ValueError(f"{url}: a zip inside a zip is not read; a url is '<zip url>::<member name or glob>'")
    names = [n for n in io.list(zip_url) if not n.endswith("/")]
    matched = sorted(n for n in names if fnmatchcase(n, member))    # what io.expand gives, a plain name included
    if not matched:
        raise ValueError(f"no member matches {member!r}. {_offers(zip_url, names)}")
    return zip_url, member, matched, names


def open_array(src: Source, io: IO) -> Array:
    read, images, canvas = src.params.get("read"), src.params.get("images"), src.params.get("canvas")
    if read not in ("image", "mask"):
        raise ValueError(f"params.read is needed, got {read!r}: 'image' for the pictures the urls name (zyx, grey) "
                         "or 'mask' for the masks the urls name, as 0/1 on the grid of their pictures (zyx), "
                         "which params.images then names")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if images is not None and (not isinstance(images, str) or not images or "::" in images):
        raise ValueError("params.images must be a member name pattern such as 'data/*_image.jpg' (no zip url: the "
                         f"pictures are in the zip of the masks), got {images!r}")
    if not src.urls:
        raise ValueError("no urls: this snippet reads the members its urls name, '<zip url>::<member or glob>'")
    found = [_members(url, io) for url in src.urls]
    urls = [f"{zip_url}::{n}" for zip_url, _, matched, _ in found for n in matched]
    if len(set(urls)) != len(urls):
        twice = sorted({u for u in urls if urls.count(u) > 1})
        raise ValueError(f"the urls name the same member twice: {_quote(twice)}")
    size = None if canvas is None else (canvas[0], canvas[1])
    if read == "image":
        if images is not None:
            raise ValueError("params.images belongs to the mask array (read: mask), where it names the pictures; "
                             "the image array's pictures are its urls")
        return _Planes(io, urls, None, size)

    offers = "; ".join(_offers(z, names) for z, names in dict((f[0], f[3]) for f in found).items())
    if images is None:
        raise ValueError("params.images is needed with read: mask: the pattern of the pictures the masks were "
                         "drawn on, members of the same zip (fnmatch; `*` also crosses `/`), i.e. the glob of the "
                         f"raw array's url, e.g. 'data/*_image.jpg'. {offers}")
    masks: dict[tuple[str, str], str] = {}          # (zip url, key) -> the mask's url
    for zip_url, member, matched, _ in found:
        for n in matched:
            pair = (zip_url, _key(n, member))
            if pair in masks:
                raise ValueError(f"{masks[pair]} and {zip_url}::{n} are both the mask of {pair[1]!r}, the part of "
                                 "a name between its pattern's fixed start and end (the text before its first "
                                 "and after its last wildcard), which names the picture. Give the masks as a glob "
                                 "url whose wildcards stand for what the picture's name has too, e.g. "
                                 "'<zip url>::data/*_mask.jpg' with images 'data/*_image.jpg'")
            masks[pair] = f"{zip_url}::{n}"
    pictures: dict[tuple[str, str], str] = {}       # (zip url, key) -> the picture's url, in plane order
    for zip_url, names in dict((f[0], f[3]) for f in found).items():
        matched = sorted(n for n in names if fnmatchcase(n, images))
        if not matched:
            raise ValueError(f"no member matches params.images {images!r}. {_offers(zip_url, names)}")
        for n in matched:
            pair = (zip_url, _key(n, images))
            if pair in pictures:
                raise ValueError(f"{pictures[pair]} and {zip_url}::{n} are both the picture {pair[1]!r} of "
                                 f"params.images {images!r} (the part of a name between the pattern's fixed "
                                 "start and end)")
            pictures[pair] = f"{zip_url}::{n}"
    both = set(masks.values()) & set(pictures.values())
    if both:
        raise ValueError(f"the urls and params.images {images!r} name the same members ({_quote(sorted(both))}); "
                         "images names the pictures the masks were drawn on, the urls the masks")
    lone_masks = [u for pair, u in masks.items() if pair not in pictures]
    lone_pictures = [u for pair, u in pictures.items() if pair not in masks]
    if lone_masks or lone_pictures:
        raise ValueError(f"the {len(masks)} masks of the urls and the {len(pictures)} pictures of params.images "
                         f"{images!r} do not pair. A mask belongs to the picture whose name is the same between "
                         "its pattern's fixed start and end (the text before its first and after its last "
                         f"wildcard; {_fixed(images)[0]!r} ... {_fixed(images)[1]!r} for the pictures): "
                         f"{len(lone_masks)} masks have no picture"
                         + (f" ({_quote(lone_masks)})" if lone_masks else "")
                         + f" and {len(lone_pictures)} pictures no mask"
                         + (f" ({_quote(lone_pictures)})" if lone_pictures else "") + f". {offers}")
    return _Planes(io, list(pictures.values()), [masks[pair] for pair in pictures], size)
