"""The instance masks of the images in a zip, painted in colours and found by the image's file name: 8-bit RGB
PNGs in which every object is filled with one flat colour on black, the colours chosen file by file, and which
are named after their image and the person who drew them (`annotations/<image>_<annotator>.png`). One z plane
per IMAGE (`zyx`, `uint16` instance ids), so the planes pair with a raw that reads the same image urls even
where an image has masks of several annotators or the masks of an annotator cover only some images.

The urls are the raw's: the images, which are not read; only their names are used. `masks` says how a mask is
named after its image, `annotators` whose mask an image gets (the first in the list that it has), and
`without_mask` what an image without one becomes.

A colour means nothing beyond its own file, so the ids of a plane are made from its file alone, with no colour
table:

- black `[0, 0, 0]` is 0, the background;
- the pixels of one colour that touch, by an edge or a corner, are one piece;
- `same_colour: split` gives every piece its own id; `same_colour: merge` gives the pieces of one colour one id.
  Without the param a file in which some colour has several pieces raises at `read`, listing them, because the
  file does not say whether they are several objects or one;
- ids run from 1 in the order in which their first pixel is met reading the file row by row, so they are unique
  within a plane and say nothing across planes.

`open_array` expands the urls, lists the zips and reads the first mask's PNG header; `read` fetches and decodes
the masks of the planes it is asked for, whole, since an id depends on every pixel of its file.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
SAME = ("split", "merge")   # params.same_colour
WITHOUT = ("empty", "leave_out")    # params.without_mask
STEM, WHO = "{stem}", "{annotator}"
MAX_IDS = 65535             # ids are uint16
SHOWN = 6                   # colours with several pieces that an error describes
PIECES = 4                  # pieces of one colour that an error describes
NAMES = 12                  # images or names that an error lists


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a zip offers: its folders with the number of files directly in each and one of their names."""
    count: dict[str, int] = {}
    one: dict[str, str] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
            one.setdefault(folder, n.rpartition("/")[2])
    shown = [f"{folder} ({n} files, e.g. {one[folder]})" for folder, n in sorted(count.items())]
    return "; ".join(shown[:30]) + (f"; ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:NAMES]) + (f", ... ({len(names)} in all)" if len(names) > NAMES else "")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e


def _stem(member: str) -> str:
    """A member's file name without folders and without its extension."""
    name = member.rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _offers(members: list[str], masks: str, stems: set[str]) -> dict[str, dict[str, str]]:
    """What a zip's members offer each image under the pattern `masks`: image stem -> {annotator: member}. A
    pattern without `{annotator}` offers one mask, under the annotator ''. A member is tried at every place where
    it can be cut into a stem and an annotator, and counts where the stem is an image's."""
    offers: dict[str, dict[str, str]] = {s: {} for s in stems}
    if WHO not in masks:
        have = set(members)
        for s in stems:
            if masks.replace(STEM, s) in have:
                offers[s][""] = masks.replace(STEM, s)
        return offers
    stem_first = masks.index(STEM) < masks.index(WHO)
    first, second = (STEM, WHO) if stem_first else (WHO, STEM)
    pre, _, rest = masks.partition(first)
    mid, _, post = rest.partition(second)
    for m in members:
        if len(m) < len(pre) + len(mid) + len(post) + 2 or not (m.startswith(pre) and m.endswith(post)):
            continue
        s = m[len(pre):len(m) - len(post)]
        i = s.find(mid, 1)
        while 0 < i <= len(s) - len(mid) - 1:
            left, right = s[:i], s[i + len(mid):]
            stem, who = (left, right) if stem_first else (right, left)
            if stem in offers:
                offers[stem][who] = m
            i = s.find(mid, i + 1)
    return offers


def _tally(offers: dict[str, dict[str, str]], stems: list[str]) -> str:
    """The annotators that the masks of these images name, with the number of images each has a mask of."""
    count: dict[str, int] = {}
    for s in stems:
        for who in offers[s]:
            count[who] = count.get(who, 0) + 1
    if not count:
        return "none"
    shown = [f"{who!r} ({n} image{'s' if n != 1 else ''})"
             for who, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} names)" if len(shown) > 30 else "")


def _header(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEAD bytes of an 8-bit RGB PNG; any other file raises, saying what it is."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 2 or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "8 bit RGB masks in which each object has a colour of its own. A grey or palette mask "
                         "stores its ids as its values, and an alpha sample is not something this snippet reads")
    return height, width


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _pieces(packed: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The pieces of a (Y, X) plane of 24-bit colours: every set of pixels of one colour other than 0 that hang
    together by edges or corners. Returns (piece, colour): the piece number of every pixel, from 1 in the order
    in which a row by row reading first meets each piece and 0 on colour 0, and each piece's colour (colour[0]
    is 0).

    The plane is cut into runs, a row's stretches of one colour; runs of one colour that touch in neighbouring
    rows are joined (union-find, the earlier run the root), so the work grows with the runs, not the pixels."""
    inside = packed != 0
    start = inside.copy()
    start[:, 1:] &= packed[:, 1:] != packed[:, :-1]
    n = int(np.count_nonzero(start))
    if n == 0:
        return np.zeros(packed.shape, np.int64), np.zeros(1, np.uint32)
    run = np.cumsum(start.ravel(), dtype=np.int64).reshape(packed.shape) - 1     # of every pixel that is inside
    joins = []
    for upper, lower in (((slice(None, -1), slice(None)), (slice(1, None), slice(None))),              # above
                         ((slice(None, -1), slice(None, -1)), (slice(1, None), slice(1, None))),       # above left
                         ((slice(None, -1), slice(1, None)), (slice(1, None), slice(None, -1)))):      # above right
        same = inside[lower] & (packed[lower] == packed[upper])
        joins.append(np.unique(run[upper][same] * n + run[lower][same]))
    parent = list(range(n))
    for upper, lower in (divmod(j, n) for j in np.unique(np.concatenate(joins)).tolist()):
        while parent[upper] != upper:
            parent[upper] = upper = parent[parent[upper]]
        while parent[lower] != lower:
            parent[lower] = lower = parent[parent[lower]]
        if upper != lower:
            parent[max(upper, lower)] = min(upper, lower)
    root = np.asarray(parent, np.int64)
    while True:                 # every run to its root: the first run of its piece
        up = root[root]
        if np.array_equal(up, root):
            break
        root = up
    first, number = np.unique(root, return_inverse=True)        # roots ascend, so pieces are in reading order
    piece = np.where(inside, (number.reshape(-1) + 1)[run], 0)
    colour = np.zeros(len(first) + 1, np.uint32)
    colour[1:] = packed[start][first]
    return piece, colour


class _Planes:
    """One z plane per image: its mask as ids, or zeros where `mask` is None (an image without a mask). The last
    mask read is kept as ids, so the patches of one plane cost one file."""
    axes = "zyx"
    dtype = np.dtype("uint16")
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, masks: list[str | None], same: str | None):
        self._io, self._masks, self._same = io, masks, same
        self._first = next(k for k, m in enumerate(masks) if m is not None)
        self.shape = (len(masks), *_header(self._bytes(self._first, HEAD), masks[self._first]))
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._masks))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._masks))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of mask k (all of it by default): by range where the file can be read so (a stored
        member), else from the staged file (a deflated member)."""
        try:
            with self._io.open(self._masks[k]) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(self._io.fetch(self._masks[k]), "rb") as fh:
                return fh.read(n)

    def _plane(self, k: int) -> np.ndarray:
        if self._masks[k] is None:      # an image without a mask, under without_mask 'empty'
            return np.zeros(self.shape[1:], self.dtype)
        if self._last is None or self._last[0] != k:
            self._last = (k, self._ids(k))
        return self._last[1]

    def _ids(self, k: int) -> np.ndarray:
        """Mask k as (Y, X) instance ids, checked against the first mask and params.same_colour."""
        url = self._masks[k]
        data = self._bytes(k)
        height, width = _header(data[:HEAD], url)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first mask "
                             f"{self._masks[self._first]}; an array has one shape. Name the images of one size "
                             "as urls of their own, here and in the raw this array pairs with")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        if a.shape != (height, width, 3) or a.dtype != np.uint8:
            raise ValueError(f"{url}: an 8 bit RGB PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                             "is not what its header says (a tRNS chunk, which names a transparent colour, adds "
                             "an alpha sample that this snippet does not read)")
        packed = a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]
        piece, colour = _pieces(packed)
        keys, first, of_piece, count = np.unique(colour[1:], return_index=True, return_inverse=True,
                                                 return_counts=True)
        ids = piece
        if len(keys) < len(colour) - 1:         # some colour has several pieces
            if self._same is None:
                raise ValueError(self._several(url, piece, colour, keys, count))
            if self._same == "merge":           # one id per colour, in the order of each colour's first piece
                rank = np.empty(len(keys), np.int64)
                rank[np.argsort(first)] = np.arange(1, len(keys) + 1)
                ids = np.concatenate(([0], rank[of_piece.reshape(-1)]))[piece]
        if int(ids.max()) > MAX_IDS:
            raise ValueError(f"{url}: {int(ids.max())} objects ({len(keys)} colours other than black), more than "
                             f"the {MAX_IDS} ids of uint16; this does not look like a mask in which each object "
                             "is filled with one flat colour (a photograph, or a mask with blended edges?)")
        return ids.astype(np.uint16)

    def _several(self, url: str, piece: np.ndarray, colour: np.ndarray, keys: np.ndarray,
                 count: np.ndarray) -> str:
        """The error for a file in which a colour has several pieces, with what the choice is judged by."""
        size = np.bincount(piece.ravel())
        shown = []
        for key in keys[count > 1][:SHOWN].tolist():
            parts = []
            for p in (np.nonzero(colour[1:] == key)[0] + 1)[:PIECES].tolist():
                ys, xs = np.nonzero(piece == p)
                parts.append(f"{int(size[p])} px at y {int(ys.min())}..{int(ys.max())}, x {int(xs.min())}.."
                             f"{int(xs.max())}")
            more = int(count[keys == key][0]) - len(parts)
            shown.append(f"{_rgb(key)}: " + "; ".join(parts) + (f"; and {more} more" if more > 0 else ""))
        several = int(np.count_nonzero(count > 1))
        # what the choice is and what it is judged by come first: a report may keep only the start of an error
        return (f"{url}: params.same_colour 'split' or 'merge' is needed: {several} of the {len(keys)} colours "
                "have several pieces, " + " | ".join(shown)
                + (f" | and {several - len(shown)} more colours" if several > len(shown) else "")
                + f". A piece is the pixels of one colour that touch by an edge or a corner; the file has "
                f"{len(colour) - 1} pieces and does not say whether the pieces of a colour are several objects "
                "that were given the same colour ('split': every piece gets its own id) or one object drawn in "
                "parts ('merge': the pieces of a colour get one id)")


def _params(params: dict) -> tuple[str | None, list[str] | None, str | None, str | None]:
    """(masks, annotators, without_mask, same_colour), each checked for its form."""
    masks, who, without, same = (params.get(k) for k in ("masks", "annotators", "without_mask", "same_colour"))
    if masks is not None and (not isinstance(masks, str) or masks.count(STEM) != 1 or masks.count(WHO) > 1
                              or "{" in masks.replace(STEM, "").replace(WHO, "")
                              or "}" in masks.replace(STEM, "").replace(WHO, "")):
        raise ValueError("params.masks must be the member name of an image's mask with {stem} once, for the "
                         "image's file name without folders and extension, and {annotator} at most once, e.g. "
                         f"'train/annotations/{{stem}}_{{annotator}}.png'; got {masks!r}")
    if who is not None and (not isinstance(who, list) or not who or len(set(map(str, who))) != len(who)
                            or not all(isinstance(w, str) and w for w in who)):
        raise ValueError("params.annotators must be a list of distinct names in the order of preference, e.g. "
                         f"['SK', 'MA'], got {who!r}")
    if without not in (None, *WITHOUT):
        raise ValueError(f"params.without_mask must be one of {list(WITHOUT)} ('empty': an image without a mask "
                         "of the annotators is a plane of zeros; 'leave_out': it is no plane at all) or absent "
                         f"(such an image raises, naming it), got {without!r}")
    if same not in (None, *SAME):
        raise ValueError(f"params.same_colour must be one of {list(SAME)} ('split': every piece of a colour that "
                         "has several pieces in one file gets its own id; 'merge': they get one id) or absent (such "
                         f"a file raises, listing the pieces), got {same!r}")
    return masks, who, without, same


def open_array(src: Source, io: IO) -> Array:
    masks, who, without, same = _params(src.params)
    if not src.urls:
        raise ValueError("the binding gives no url; the urls are the images whose masks are read, as the raw "
                         "array names them")
    images = [u for url in src.urls for u in _expand(url, io)]
    if len(set(images)) != len(images):
        raise ValueError("the urls (after glob expansion) name the same image twice")
    listed: dict[str, list[str]] = {}       # zip url -> its members
    stems: dict[str, list[str]] = {}        # zip url -> the stems of its images, in the urls' order
    where = []                              # of every image: (zip url, stem)
    for u in images:
        container, member = _split(u)
        if member is None or container.endswith("/"):
            raise ValueError(f"{u} is not a member of a zip: this snippet looks for an image's mask among the "
                             "members of the zip that holds the image (urls '<zip url>::<image member or glob>')")
        if container not in listed:
            listed[container] = io.list(container)
        if member not in listed[container]:
            raise ValueError(f"{container} has no member {member!r}; it has {_folders(listed[container])}")
        stem = _stem(member)
        if stem in stems.setdefault(container, []):
            raise ValueError(f"two of the images in {container} have the file name {stem!r} (without folders and "
                             f"extension), {member} being one: {STEM} could not tell their masks apart. Bind the "
                             "folders as arrays of their own")
        stems[container].append(stem)
        where.append((container, stem))
    if masks is None:
        # what the zip offers comes first: a report may keep only the start of an error
        raise ValueError("params.masks is needed, the member name of an image's mask. "
                         + " ".join(f"{c} has {_folders(m)}." for c, m in listed.items())
                         + f" Write the name with {STEM} for the image's file name without folders and extension "
                         f"and {WHO} for the name of who drew the mask, e.g. 'train/annotations/{STEM}_{WHO}.png' "
                         "(the mask of train/images/a.png drawn by RA is then train/annotations/a_RA.png). The "
                         f"urls name {len(images)} images, the first {_split(images[0])[1]}")
    if WHO not in masks and who is not None:
        raise ValueError(f"params.annotators {who!r} is given, but params.masks {masks!r} has no {WHO} for it "
                         "to stand in")
    offers: dict[tuple[str, str], dict[str, str]] = {}
    for container, members in listed.items():
        for stem, found in _offers(members, masks, set(stems[container])).items():
            offers[container, stem] = found
    flat = {f"{c}::{s}": o for (c, s), o in offers.items()}     # by one name, for the errors
    names = [f"{c}::{s}" for c, s in where]
    if not any(flat.values()):
        raise ValueError(f"params.masks {masks!r} names no member for any of the {len(images)} images (for the "
                         f"first, {where[0][1]!r}: {masks.replace(STEM, where[0][1])!r}). "
                         + " ".join(f"{c} has {_folders(m)}." for c, m in listed.items()))
    if WHO in masks and who is None:
        several = [n for n in names if len(flat[n]) > 1]
        none = [n for n in names if not flat[n]]
        raise ValueError(f"params.annotators is needed: the names whose masks are read, in the order of "
                         f"preference (an image gets the mask of the first of them that it has). The masks of the "
                         f"{len(images)} images name {_tally(flat, names)}; {len(several)} images have masks of "
                         "several"
                         + (" (" + _some([f"{_stem_of(n)}: {sorted(flat[n])}" for n in several]) + ")"
                            if several else "")
                         + f" and {len(none)} have none" + (f" ({_some([_stem_of(n) for n in none])})" if none else ""))
    order = who if who is not None else [""]
    unknown = [w for w in order if not any(w in flat[n] for n in names)]
    if unknown:
        raise ValueError(f"params.annotators names {unknown!r}, of whom none of the {len(images)} images has a "
                         f"mask under params.masks {masks!r}; their masks name {_tally(flat, names)}")
    chosen: list[str | None] = []
    for (container, stem), n in zip(where, names):
        member = next((flat[n][w] for w in order if w in flat[n]), None)
        chosen.append(None if member is None else f"{container}::{member}")
    bare = [n for n, c in zip(names, chosen) if c is None]
    if bare and without is None:
        raise ValueError(f"{len(bare)} of the {len(images)} images have no mask"
                         + (f" of params.annotators {who!r}" if who is not None else f" named as params.masks "
                            f"{masks!r} says")
                         + f": {_some([_stem_of(n) + (f' (has {sorted(flat[n])})' if flat[n] else '') for n in bare])}."
                         + (f" The masks of all the images name {_tally(flat, names)}; add names to "
                            "params.annotators, or" if who is not None else " Correct params.masks, or")
                         + " set params.without_mask: 'leave_out' makes such an image no plane (the raw must then "
                         "leave the same images out), 'empty' makes it a plane of zeros, which says that the "
                         "image shows no object")
    used = [c for c in chosen if c is not None]
    if len(set(used)) != len(used):
        twice = next(c for c in used if used.count(c) > 1)
        raise ValueError(f"{twice} is the mask of two images under params.masks {masks!r} and params.annotators "
                         f"{who!r}: an image's name followed by an annotator's is another image's name followed "
                         "by another annotator's. Leave one of the two annotators out")
    if without == "leave_out":
        chosen = [c for c in chosen if c is not None]
    return _Planes(io, chosen, same)


def _stem_of(name: str) -> str:
    """The image stem of a '<zip url>::<stem>' name used in the errors."""
    return name.rpartition("::")[2]
