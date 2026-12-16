"""Seed overlays: RGB or RGBA PNGs that show a grey image with coloured marks burned in, one file per z plane
(`zyx`), from zip members or plain urls, read as uint8 class ids: 0 where the file shows the grey image, and on
a mark the place `classes` gives the mark's hue.

The annotator put a small square of a bright colour on every object, one colour per class, and saved the picture
with the image under it. Nothing in such a file says which pixels are marks, so they are told by colour:

- a grey pixel (R = G = B) is the image: id 0;
- a mark has every sample near 255 or near 0 (within `tolerance`), at least one of each: (255, 9, 8) and
  (255, 10, 10) are red, (10, 255, 10) green, (255, 255, 0) yellow. Its hue is which samples are high;
- a shade is a coloured pixel that is no mark, with at least one sample 0 and the others equal: (0, 47, 47) is a
  shade of cyan. It is what the image looks like where a program zeroed a sample. A shade is read as 0 only when
  `background` lists its hue;
- any other coloured pixel, (123, 119, 123) for one, is not read: its class is not guessed and the read raises.

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the files of the
planes it is asked for. What a file holds that the params do not cover is raised at `read` of its plane, with
the colours found and where they are.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
GLOB_CHARS = "*?["
TOLERANCE = 16              # default: a mark's samples are >= 239 or <= 16
SHOWN = 6                   # pixels, colours or names quoted in an error
CENSUS = 5                  # files, spread through the stack, whose colours the error for missing classes counts
Region = dict[str, int | slice]

# hue -> its code: bit 4 set for red, bit 2 for green, bit 1 for blue
HUES = {"red": 4, "green": 2, "blue": 1, "yellow": 6, "cyan": 3, "magenta": 5}
NAMES = {code: name for name, code in HUES.items()}
PURE = {"red": "(255, 0, 0)", "green": "(0, 255, 0)", "blue": "(0, 0, 255)", "yellow": "(255, 255, 0)",
        "cyan": "(0, 255, 255)", "magenta": "(255, 0, 255)"}
SHADE = {"red": "(v, 0, 0)", "green": "(0, v, 0)", "blue": "(0, 0, v)", "yellow": "(v, v, 0)",
         "cyan": "(0, v, v)", "magenta": "(v, 0, v)"}
OFFER = "the hues are " + ", ".join(f"{name} {PURE[name]}" for name in HUES)


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _sidecar(url: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/._A03_s1.png`): named like the picture it describes, and no picture."""
    name = _split(url)[1] or url
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for. A glob (`io.expand`) leaves out macOS sidecars; one that matches no picture
    says what the zip holds. A url without a glob is that file."""
    container, member = _split(url)
    if member is None or not any(ch in member for ch in GLOB_CHARS):
        return [url]
    try:
        found = [u for u in io.expand(url) if not _sidecar(u)]
    except ValueError:
        found = []
    if not found:
        if container.endswith("/"):
            raise ValueError(f"no file of {container} matches {member!r}")
        files = sorted(n for n in io.list(container) if not n.endswith("/") and not _sidecar(n))
        raise ValueError(f"no member of {container} matches {member!r}; its {len(files)} file members (macOS "
                         f"sidecars left out): {', '.join(map(repr, files[:2 * SHOWN]))}"
                         f"{', ...' if len(files) > 2 * SHOWN else ''}")
    return found


def _hues(value: object, param: str) -> list[str]:
    """A list of hue names without repeats, or an error that names the hues."""
    if not (isinstance(value, list) and value and all(isinstance(h, str) and h in HUES for h in value)):
        raise ValueError(f"params.{param}: expected a list of hues, got {value!r}; {OFFER}")
    twice = sorted({h for h in value if value.count(h) > 1})
    if twice:
        raise ValueError(f"params.{param} {value!r} lists {', '.join(twice)} more than once")
    return value


def _classes(value: object) -> list[list[str]]:
    """params.classes as the hues of class 1, 2, ..."""
    if not (isinstance(value, list) and value
            and all(isinstance(e, str) or (isinstance(e, list) and e) for e in value)):
        raise ValueError("params.classes must be a list whose k-th entry is the hue of the marks of class id k (the "
                         "first is id 1), or a list of hues that are one class, e.g. [red, green, blue] or "
                         f"[[red, yellow], green]; got {value!r}; {OFFER}")
    classes = [[e] if isinstance(e, str) else e for e in value]
    _hues([h for e in classes for h in e], "classes")
    return classes


def _header(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, colour type) from the first HEAD bytes of a PNG that this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (2, 6) or depth != 8:
        why = "its pixels have no colour, so it shows no coloured marks (a grey reader such as " \
              "png-zip-grey-glob-krokicki-92 reads it as stored)" if kind in (0, 4) else \
              "its pixels are indices into a colour table, which this snippet does not read" if kind == 3 else \
              "this snippet reads 8 bit files"
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; {why}. This snippet "
                         "reads 8 bit RGB and RGB with alpha PNGs: a grey image with coloured marks burned in")
    return height, width, kind


class _Sorted:
    """The coloured pixels of one decoded file (those whose R, G and B are not all equal), sorted into marks,
    shades and the rest."""

    def __init__(self, rgb: np.ndarray, tolerance: int):
        r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        self.total = r.size
        self.ys, self.xs = np.nonzero((r != g) | (r != b))
        self.px = px = rgb[self.ys, self.xs]                    # (n, 3)
        high, low, lit = px >= 255 - tolerance, px <= tolerance, px != 0
        self.mark = (high | low).all(axis=1) & high.any(axis=1) & low.any(axis=1)
        top = px.max(axis=1, keepdims=True) if len(px) else px[:, :1]
        self.shade = ~self.mark & ~(lit & (px != top)).any(axis=1)      # the samples that are not 0 are equal
        self.other = ~self.mark & ~self.shade
        bits = np.where(self.mark[:, None], high, lit)
        self.code = (bits[:, 0] * np.uint8(4) + bits[:, 1] * np.uint8(2) + bits[:, 2]).astype(np.uint8)

    def marks(self) -> dict[str, int]:
        """hue -> pixels, for the hues the marks have, the most frequent first."""
        codes, counts = np.unique(self.code[self.mark], return_counts=True)
        return dict(sorted(((NAMES[int(c)], int(n)) for c, n in zip(codes, counts)), key=lambda kv: -kv[1]))

    def shades(self) -> dict[str, int]:
        """hue -> pixels, for the hues the shades have, the most frequent first."""
        codes, counts = np.unique(self.code[self.shade], return_counts=True)
        return dict(sorted(((NAMES[int(c)], int(n)) for c, n in zip(codes, counts)), key=lambda kv: -kv[1]))

    def _where(self, sel: np.ndarray) -> str:
        ys, xs = self.ys[sel], self.xs[sel]
        return f"at x {int(xs.min())}..{int(xs.max())}, y {int(ys.min())}..{int(ys.max())}"

    def told(self) -> str:
        """What the file holds, for an error: the marks by hue with their colours, the shades by hue with their
        brightness and place, and how many pixels are neither."""
        parts = []
        for name, n in self.marks().items():
            sel = self.mark & (self.code == HUES[name])
            colours, counts = np.unique(self.px[sel], axis=0, return_counts=True)
            order = np.argsort(-counts, kind="stable")[:SHOWN]
            shown = ", ".join(f"({', '.join(str(int(v)) for v in colours[i])}) x {int(counts[i])}" for i in order)
            parts.append(f"{name} marks in {n} pixels: {shown}{', ...' if len(counts) > SHOWN else ''}")
        for name, n in self.shades().items():
            sel = self.shade & (self.code == HUES[name])
            v = self.px[sel].max(axis=1)
            parts.append(f"shades of {name} {SHADE[name]} in {n} pixels with v {int(v.min())}..{int(v.max())}, "
                         f"{self._where(sel)}")
        if self.other.any():
            parts.append(f"{int(self.other.sum())} coloured pixels that are neither")
        return ("; ".join(parts) if parts else "no coloured pixel") + f"; of {self.total} pixels, the others grey"


class _Planes:
    """One overlay per z plane, as class ids. The last file read is kept, so the patches of one plane cost one
    decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution (72 and 96 dpi here), not a pixel size
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, urls: list[str], classes: list[list[str]] | None, background: list[str],
                 tolerance: int):
        self._io, self._urls, self._classes, self._background = io, urls, classes, background
        self._tolerance = tolerance
        height, width, _ = _header(self._bytes(0, HEAD), urls[0])
        self.shape = (len(urls), height, width)
        self._last: tuple[int, np.ndarray] | None = None
        self._ids = np.zeros(8, np.uint8)       # hue code -> class id; a background hue keeps 0
        for k, hues in enumerate(classes or [], start=1):
            for hue in hues:
                self._ids[HUES[hue]] = k

    def read(self, region: Region) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of file k (all of it by default): by range where the file can be read so (a stored
        member, a plain url), else from the staged file (a deflated member, a server without Range)."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(self._io.fetch(self._urls[k]), "rb") as fh:
                return fh.read(n)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._class_ids(k))
        return self._last[1]

    def sorted(self, k: int) -> _Sorted:
        """File k decoded and checked against the first file, its coloured pixels sorted."""
        url, first = self._urls[k], self._urls[0]
        data = self._bytes(k)
        height, width, kind = _header(data[:HEAD], url)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {first}; an array has "
                             "one shape, so name the files of one size in the urls")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        # an alpha sample follows the colours when the file stores one (colour type 6), and when it names a
        # transparent colour in a tRNS chunk: the decoder then makes the sample, 0 on the pixels of that colour
        if a.ndim != 3 or a.shape[:2] != (height, width) or a.dtype != np.uint8 or a.shape[2] not in (3, 4):
            raise ValueError(f"{url}: an 8 bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        if a.shape[2] == 4:
            clear = a[..., 3] != 255
            if clear.any():
                alphas = a[..., 3][clear]
                raise ValueError(f"{url}: {int(clear.sum())} of the {height * width} pixels are not opaque (alpha "
                                 f"{int(alphas.min())}..{int(alphas.max())}), so the picture is not its colour "
                                 "samples alone; this snippet reads overlays whose every pixel is opaque")
        return _Sorted(a[..., :3], self._tolerance)

    def _class_ids(self, k: int) -> np.ndarray:
        """File k as class ids (Y, X): 0 for the grey image and for what `background` names, a class id on a
        mark. Anything the params do not cover raises."""
        url, s = self._urls[k], self.sorted(k)
        if s.other.any():
            i = np.nonzero(s.other)[0]
            some = ", ".join(f"({', '.join(str(int(v)) for v in s.px[j])}) at y {int(s.ys[j])}, x {int(s.xs[j])}"
                             for j in i[:SHOWN])
            raise ValueError(
                f"{url}: {len(i)} coloured pixels are neither a mark (every sample >= {255 - self._tolerance} or "
                f"<= {self._tolerance}, params.tolerance {self._tolerance}) nor a shade of one hue (a sample 0, the "
                f"others equal): {some}{', ...' if len(i) > SHOWN else ''}. Their class is not guessed. A larger "
                "params.tolerance (up to 126) reads paler or darker marks; a blended, antialiased or lossy overlay "
                f"is not for this snippet. The file holds: {s.told()}")
        loose = [h for h in s.shades() if h not in self._background]
        if loose:
            raise ValueError(
                f"{url}: {sum(s.shades()[h] for h in loose)} pixels are a shade of {', '.join(loose)}: coloured, "
                f"but not bright enough for a mark (a sample 0, the others equal and below {255 - self._tolerance}"
                f"). The file holds: {s.told()}. If they are the image with a sample zeroed and not an annotation "
                f"(a line along an edge of the picture, say), params.background {self._background + loose} reads "
                "them as 0, and with them every mark of those hues")
        unlisted = [h for h in s.marks() if not self._ids[HUES[h]] and h not in self._background]
        if unlisted:
            raise ValueError(
                f"{url}: {sum(s.marks()[h] for h in unlisted)} pixels are marks of a hue that params.classes "
                f"{self._classes!r} does not list: {', '.join(unlisted)}. The file holds: {s.told()}. Give every "
                "hue of the marks a class, the k-th entry being id k (several hues in one entry are one class), "
                "or name it in params.background to read it as 0")
        ids = np.zeros(self.shape[1:], np.uint8)
        ids[s.ys[s.mark], s.xs[s.mark]] = self._ids[s.code[s.mark]]
        return ids


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    classes = _classes(params["classes"]) if params.get("classes") is not None else None
    background = _hues(params["background"], "background") if params.get("background") is not None else []
    tolerance = params.get("tolerance", TOLERANCE)
    both = sorted({h for e in classes or [] for h in e} & set(background))
    if both:
        raise ValueError(f"params.classes and params.background both list {', '.join(both)}; a hue is a class or "
                         "background")
    if isinstance(tolerance, bool) or not isinstance(tolerance, int) or not 0 <= tolerance <= 126:
        raise ValueError(f"params.tolerance must be a whole number from 0 to 126 (a mark's samples are >= 255 - "
                         f"tolerance or <= tolerance; default {TOLERANCE}), got {tolerance!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    planes = _Planes(io, urls, classes, background, tolerance)
    if classes is None:
        # the classes are chosen from what the files hold, so say it: the colours of a few files through the stack
        count = min(CENSUS, len(urls))
        seen = [f"plane {k} ({(_split(urls[k])[1] or urls[k]).rsplit('/', 1)[-1]!r}): {planes.sorted(k).told()}"
                for k in sorted({(2 * i + 1) * len(urls) // (2 * count) for i in range(count)})]
        raise ValueError("params.classes is needed: the hue of the marks of class 1, 2, ... in turn, e.g. [red, "
                         f"green, blue] ({OFFER}; a mark's samples are >= {255 - tolerance} or <= {tolerance}). "
                         f"{len(seen)} of the {len(urls)} files hold: " + " | ".join(seen))
    return planes
