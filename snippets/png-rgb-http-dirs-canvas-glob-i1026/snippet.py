"""8-bit RGB PNG pictures of differing height and width that an HTTP server holds one file each, in any number of
directories, chosen by globs over the directory indexes (or named by plain urls), one picture per z plane on a
canvas the binding gives.

Each url is `<dir url>/::<glob>` (the files directly in that directory whose names match, sorted by name) or the
plain url of one PNG. The urls are taken in binding order and their files one after another, so a dataset of one
folder per class is one array: a glob per folder. A directory index gives its names percent-encoded
(`Thalassiosira%20cf/`), and the url of such a folder is written the same way.

A file is one picture of 8-bit R, G, B samples (PNG colour type 2, no alpha, no palette). The array is `zcyx`
uint8 with c = R, G, B. An array has one shape and the pictures differ in size, so every plane is
`params.canvas` (height, width): the picture's samples unchanged in the centre of its plane, 0 around them.
Nothing is cropped or resampled: a picture larger than the canvas raises when its plane is read.

Every file is a request of its own, and `io` hands a file on whole (a header cannot be read apart), so nothing
is fetched before it is needed. With `canvas`, `open_array` reads the directory indexes and the first file's
header; `read` fetches and decodes the file of each plane it is asked for. Without `canvas`, the headers of at
most MEASURED files are read (every file of an array that has no more; else the same number of evenly spaced
files of every url), and the error states their heights and widths and the smallest canvas that holds them.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8 bytes) and its IHDR chunk (25)
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}    # IHDR colour types
GLOB_CHARS = "*?["
MEASURED = 1000         # files whose headers one open reads at most when params.canvas is missing
PARALLEL = 8            # files asked for at once then (io bounds the requests in flight itself)
NAMED = 5               # files, urls or names an error gives before its list is cut
TAKES = ("this snippet takes urls of two forms: '<dir url>/::<glob>', the PNG files directly in a directory of an "
         "HTTP server whose names match the glob (e.g. https://host/images/Haslea/::*.png), and the plain url of "
         "one PNG file")


class _Group(NamedTuple):
    url: str            # the url as the binding gives it
    files: list[str]    # the urls of its files, in plane order


class _Header(NamedTuple):
    height: int
    width: int
    what: str           # the picture in words, e.g. "8-bit RGB"
    rgb: bool           # 8 bits a sample, colour type 2: what this snippet reads


def _cut(items: list[str], shown: int = NAMED) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _split(url: str) -> tuple[str, str | None]:
    """(container, member or glob) of a url, split at the `::` of its path; (url, None) without one."""
    path = url.find("/", url.find("://") + 3)        # "::" in the path, not in an IPv6 host
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _offer(names: list[str]) -> str:
    """What a directory index holds, for the error of a glob that does not fit it."""
    files = sorted(n for n in names if not n.endswith("/"))
    dirs = sorted(n for n in names if n.endswith("/"))
    endings = Counter(n.rpartition(".")[2].lower() if "." in n else "(none)" for n in files)
    said = [f"{len(files)} file(s)" + (f" ({_cut(files)}; name endings: "
                                       + ", ".join(f"{e} x{n}" for e, n in sorted(endings.items())) + ")"
                                       if files else "")]
    if dirs:
        said.append(f"{len(dirs)} folder(s), each bound by a url of its own, '<dir url>/<folder>/::<glob>' ("
                    + _cut(dirs, 40) + ")")
    return " and ".join(said)


def _expand(urls: tuple[str, ...], io: IO) -> list[_Group]:
    """The files of each url, the urls in binding order: a glob's matches sorted by name, as `io.expand` gives
    them, and a plain url as itself."""
    groups: list[_Group] = []
    for url in urls:
        container, member = _split(url)
        if member is None:
            if container.endswith("/"):
                raise ValueError(f"{url} is a directory, not a file: write '{url}::*.png' for its PNG files; {TAKES}")
            groups.append(_Group(url, [url]))
            continue
        if not container.endswith("/"):
            raise ValueError(f"{url} names a member of an archive ({container}); this snippet reads PNG files "
                             f"that a server holds one each, not the members of a zip; {TAKES}")
        names = io.list(container)
        if not any(ch in member for ch in GLOB_CHARS):
            raise ValueError(f"{url}: {member!r} is no glob; the file's plain url is {container}{member}, and a "
                             f"glob such as '*.png' stands for several files. {container} holds {_offer(names)}")
        if "/" in member:
            raise ValueError(f"{url}: the glob {member!r} holds a '/', but a directory index names the files "
                             f"directly in it only. {container} holds {_offer(names)}")
        found = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, member))
        if not found:
            raise ValueError(f"no file of {container} matches the glob {member!r}; it holds {_offer(names)}")
        groups.append(_Group(url, [container + n for n in found]))
    seen = Counter(f for g in groups for f in g.files)
    if twice := sorted(f for f, n in seen.items() if n > 1):
        raise ValueError(f"the urls name the same file more than once: {_cut(twice)}; every file is one plane, so "
                         "the globs of one directory must not overlap")
    return groups


def _counts(groups: list[_Group]) -> str:
    """How many files each url names, for the error of a wrong count."""
    largest = sorted(groups, key=lambda g: -len(g.files))
    return (f"the {len(groups)} url(s) name {sum(len(g.files) for g in groups)} files"
            + (" (most in " + _cut([f"{g.url}: {len(g.files)}" for g in largest]) + ")" if len(groups) > 1 else ""))


def _header(data: bytes, url: str) -> _Header:
    """What the file states about itself in its IHDR chunk, the first 33 bytes of a PNG; nothing is decoded."""
    if data[:8] != PNG:
        raise ValueError(f"{url} is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + "; leave it out with a narrower glob")
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG signature and no IHDR chunk after it ({len(data)} bytes)")
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    bits, colour = data[24], data[25]
    if h == 0 or w == 0:
        raise ValueError(f"{url}: a PNG whose header states {h}x{w} (height x width), no picture")
    return _Header(h, w, f"{bits}-bit {COLOURS.get(colour, f'colour type {colour}')}", bits == 8 and colour == 2)


def _head(io: IO, url: str) -> _Header:
    """The header of the file at `url`. The file is fetched whole: `io` reads a plain file in blocks of 1 MiB,
    which is all of a picture like these, and the plane that reads it later finds it in the cache."""
    with open(io.fetch(url), "rb") as fh:
        return _header(fh.read(HEAD), url)


def _spread(n: int, k: int) -> list[int]:
    """k of the indexes 0..n-1, evenly spaced from the first to the last; all of them when n <= k."""
    if n <= k:
        return list(range(n))
    return [n // 2] if k == 1 else sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


def _chosen(groups: list[_Group]) -> tuple[list[str], str]:
    """(the files whose headers are read for the canvas, which they are in words): every file of an array of at
    most MEASURED, else the same number of evenly spaced files of every url (all of a url that has no more)."""
    total = sum(len(g.files) for g in groups)
    if total <= MEASURED:
        return [f for g in groups for f in g.files], f"the {total} file(s) of the array"
    if len(groups) > MEASURED:      # more urls than headers to read: evenly spaced files of the whole array
        files = [f for g in groups for f in g.files]
        chosen = [files[i] for i in _spread(total, MEASURED)]
        return chosen, (f"{len(chosen)} of the {total} files of the array (evenly spaced through it; at most "
                        f"{MEASURED} headers are read at one open, and the others were not read)")
    share = MEASURED // len(groups)
    while sum(min(len(g.files), share + 1) for g in groups) <= MEASURED:    # what small urls leave goes to the others
        share += 1
    chosen = [g.files[i] for g in groups for i in _spread(len(g.files), share)]
    whole = sum(len(g.files) <= share for g in groups)
    return chosen, (f"{len(chosen)} of the {total} files of the array (at most {MEASURED} headers are read at one "
                    f"open: every file of the {whole} url(s) that name {share} files or fewer, and {share} evenly "
                    f"spaced files of each of the other {len(groups) - whole}; the others were not read)")


def _sizes(io: IO, groups: list[_Group]) -> str:
    """What the files offer a canvas: the heights and widths that the headers of the chosen files state (each
    file is fetched for it, several at once), and the smallest canvas that holds them."""
    chosen, which = _chosen(groups)
    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(lambda url: _head(io, url), chosen))
    hs, ws = [h.height for h in heads], [h.width for h in heads]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    kinds = Counter(h.what for h in heads)
    others = [f"{url} ({h.what})" for url, h in zip(chosen, heads) if not h.rgb]
    said = (f"the headers of {which} state {', '.join(f'{k} x{n}' for k, n in sorted(kinds.items()))}, "
            f"{min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide, in {len(set(zip(hs, ws)))} "
            f"different sizes (height x width); the tallest is {chosen[kh]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{chosen[kw]} ({hs[kw]}x{ws[kw]})")
    if others:
        said += (f"; {len(others)} of them are not 8-bit RGB, which is all this snippet reads, and must be left "
                 f"out with narrower globs: {_cut(others)}")
    if len(chosen) == sum(len(g.files) for g in groups):
        return f"{said}; the smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]"
    return (f"{said}. A file that was not read may be larger: it raises when its plane is read, with its size and "
            "the canvas that holds it. To measure every file of a url, bind it alone or with few others (up to "
            f"{MEASURED} files in all). The smallest canvas that holds the files read is canvas: "
            f"[{hs[kh]}, {ws[kw]}]")


class _Stack:
    """One picture per z plane, in the centre of a canvas of zeros, its R, G, B samples as c. The file of a plane
    is fetched when the plane is read; the last plane is kept, so the three channels and the patches of one
    picture cost one decoding."""
    axes = "zcyx"
    access = "plane"            # one file per z plane: a PNG's rows are one deflate stream, so any region costs it all
    voxel_size_nm = None        # a PNG states no pixel size: its pHYs chunk, where it has one, is a print density
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, files: list[str], canvas: tuple[int, int]) -> None:
        self._io, self._files, self._canvas = io, files, canvas
        self.shape = (len(files), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in "cyx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[inner].copy()    # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0, *np.zeros(self.shape[1:], bool)[inner].shape), self.dtype)   # an empty z range, as numpy

    def fits(self, k: int, head: _Header) -> None:
        """File k must be a picture this snippet reads, no larger than the canvas."""
        url, (H, W) = self._files[k], self._canvas
        if not head.rgb:
            raise ValueError(f"{url}, plane {k}, is a {head.what} PNG of {head.height}x{head.width} (height x "
                             "width); this snippet reads 8-bit RGB PNGs only (no grey, alpha, palette or 16-bit "
                             "samples). Leave the file out with a narrower glob")
        if head.height > H or head.width > W:
            raise ValueError(f"{url}, plane {k}, is {head.height}x{head.width} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped. The smallest canvas that holds it and "
                             f"the present one is canvas: [{max(H, head.height)}, {max(W, head.width)}]")

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            url, (H, W) = self._files[k], self._canvas
            data = self._io.fetch(url).read_bytes()
            head = _header(data, url)
            self.fits(k, head)
            h, w = head.height, head.width
            tile = np.asarray(imagecodecs.png_decode(data))
            if tile.shape != (h, w, 3) or tile.dtype != self.dtype:     # a tRNS chunk gives the decoded picture alpha
                raise ValueError(f"{url}, plane {k}: an 8-bit RGB PNG of {h}x{w} by its header, decoded as "
                                 f"{tile.dtype} {tile.shape}, not uint8 ({h}, {w}, 3); this snippet reads PNGs "
                                 "without transparency only")
            plane = np.zeros(self.shape[1:], self.dtype)
            top, left = (H - h) // 2, (W - w) // 2
            plane[:, top:top + h, left:left + w] = np.moveaxis(tile, 2, 0)
            self._last = (k, plane)
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    canvas, count = src.params.get("canvas"), src.params.get("count")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error state the heights and widths of the files")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be the number of files (z planes), a positive whole number, got "
                         f"{count!r}")
    if not src.urls:
        raise ValueError(f"the binding gives no url; {TAKES}")
    groups = _expand(src.urls, io)
    files = [f for g in groups for f in g.files]
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but {_counts(groups)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(io, groups)}")
    array = _Stack(io, files, (canvas[0], canvas[1]))
    array.fits(0, _head(io, files[0]))      # the first file is a picture this snippet reads, and fits
    return array
