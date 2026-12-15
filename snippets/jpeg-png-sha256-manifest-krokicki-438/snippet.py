"""JPEG or PNG files named by a sha256 checksum list (`<sha256>  <path>` per line, as `sha256sum` writes it) and
chosen from it by path pattern, one file per z plane (`zcyx` for colour files, `zyx` for grey ones).

The one url is the checksum list: the table of files of a deposit whose folders cannot be listed (a Hugging Face
`resolve/<revision>/` tree is no directory index). `params.pattern` chooses the files (`data/*/images/*.jpg`; `*`
and `?` stay inside one folder) and `params.exclude` leaves some of them out; the selected paths, in string order,
are the z planes. With `params.partner` (`data/*/masks/*.png`) the array reads, in place of each selected file, the
file that the partner pattern names when its wildcards are filled with what the pattern's wildcards matched. A raw
and its label give the same `pattern` and `exclude`, the label adds `partner`, and so plane k of the label is the
mask of plane k of the raw.

The listed paths are read below the manifest's folder, or `params.up` folders above it. Every file is staged whole
with `io.fetch` and its sha256 is compared with the list's before it is decoded. `open_array` stages the list and
the first file, whose header gives the array's height, width, samples and dtype; nothing is decoded there.
"""
import hashlib
import re
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, Source

SPEC_VERSION = 1

LINE = re.compile(r"([0-9A-Fa-f]{64}) [ *](.+)")       # sha256sum: digest, a space, ' ' (text) or '*' (binary), path
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
WILD = "*?"
OFFERED = 24            # how many groups of files an error names
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_SAMPLES = {0: 1, 2: 3, 4: 1, 6: 3}      # PNG colour type -> samples kept: grey, RGB, grey + alpha, RGB + alpha
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


# -- the checksum list

def _listed(text: str, url: str) -> dict[str, str]:
    """path -> sha256 (lower-case hex) of every line, a leading `./` of the path dropped."""
    files: dict[str, str] = {}
    for n, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        m = LINE.fullmatch(line)
        if m is None:
            raise ValueError(f"{url}: line {n} is not `<64 hex digits>  <path>`, a line of a sha256 checksum list "
                             f"as sha256sum writes it: {line[:120]!r}")
        digest, path = m[1].lower(), m[2]
        path = path[2:] if path.startswith("./") else path
        if files.setdefault(path, digest) != digest:
            raise ValueError(f"{url}: line {n} lists {path!r} a second time, with another checksum")
    if not files:
        raise ValueError(f"{url}: the checksum list has no line")
    return files


def _offers(paths: list[str]) -> str:
    """What the list holds, for an error: its files as the patterns that would choose each folder and extension."""
    def group(path: str) -> str:
        folder, _, name = path.rpartition("/")
        dot = name.rfind(".")
        return (folder + "/" if folder else "") + ("*" + name[dot:] if dot > 0 else name)
    groups = Counter(group(p) for p in paths)
    shown = sorted(groups)[:OFFERED]
    more = f", ... ({len(groups) - OFFERED} more groups)" if len(groups) > OFFERED else ""
    return f"{len(paths)} files: " + ", ".join(f"{g} ({groups[g]})" for g in shown) + more


def _regex(pattern: str) -> re.Pattern[str]:
    """`*` is any run of characters of one path segment, `?` one such character; each is a group."""
    return re.compile("".join("([^/]*)" if ch == "*" else "([^/])" if ch == "?" else re.escape(ch)
                              for ch in pattern))


def _fill(partner: str, found: tuple[str, ...]) -> str:
    """The partner pattern with its wildcards replaced, in order, by what the pattern's wildcards matched."""
    parts = iter(found)
    return "".join(next(parts) if ch in WILD else ch for ch in partner)


def _select(files: dict[str, str], url: str, pattern: str, exclude: list[str], partner: str | None,
            count: int | None) -> list[str]:
    """The path read for each z plane: the selected files in string order, or their partners in that order."""
    rx = _regex(pattern)
    hits = sorted(p for p in files if rx.fullmatch(p))
    if not hits:
        raise ValueError(f"{url}: no listed path matches params.pattern {pattern!r}; the list holds "
                         f"{_offers(list(files))}")
    drop = [_regex(e) for e in exclude]
    idle = [e for e, r in zip(exclude, drop) if not any(r.fullmatch(p) for p in hits)]
    if idle:
        raise ValueError(f"{url}: params.exclude {idle} match none of the {len(hits)} files params.pattern "
                         f"{pattern!r} selects, e.g. {hits[:3]}; exclude takes paths or patterns of those files")
    rows = [p for p in hits if not any(r.fullmatch(p) for r in drop)]
    if not rows:
        raise ValueError(f"{url}: params.exclude leaves none of the {len(hits)} files params.pattern selects")
    read = rows
    if partner is not None:
        read = [_fill(partner, m.groups()) for m in map(rx.fullmatch, rows) if m is not None]
        alone = [(p, q) for p, q in zip(rows, read) if q not in files]
        if alone:
            raise ValueError(f"{url}: {len(alone)} of the {len(rows)} selected files have no partner in the list, "
                             f"e.g. {' and '.join(f'{p} -> {q}' for p, q in alone[:3])}; leave them out with "
                             "params.exclude (on the raw and on its label alike), or give another partner. The "
                             f"list holds {_offers(list(files))}")
    if count is not None and len(rows) != count:
        raise ValueError(f"{url}: {len(rows)} files are selected, not params.count {count}: the list changed, or "
                         "the binding is wrong")
    return read


# -- urls

def _base(url: str, up: int) -> str:
    """The folder url the listed paths are read below: the manifest's folder, `up` folders higher."""
    head, _, rest = url.partition("://")
    parts = rest.split("/")                     # host, the folders, the manifest's name
    if up > len(parts) - 2:
        raise ValueError(f"params.up {up} leaves the host: the manifest {url} lies {len(parts) - 2} folders deep")
    return head + "://" + "/".join(parts[:len(parts) - 1 - up]) + "/"


def _quoted(path: str, url: str) -> str:
    """A listed path as a url path, percent-encoded; a path that would leave its folder is refused."""
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{url}: the list names {path!r}; a path with an empty, '.' or '..' segment (or a leading "
                         "'/') is not read")
    return "/".join("".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in part.encode()) for part in parts)


# -- the files

def _bytes(io: IO, url: str, digest: str) -> bytes:
    """The whole file, refused when its sha256 is not the one the list gives."""
    data = io.fetch(url).read_bytes()
    found = hashlib.sha256(data).hexdigest()
    if found != digest:
        raise ValueError(f"{url}: sha256 {found} ({len(data)} bytes), the checksum list says {digest}: this is "
                         "not the file the list names (the deposit changed after the list was written, or the "
                         "download is damaged)")
    return data


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _png_header(data: bytes, url: str) -> tuple[tuple[int, ...], np.dtype, int | None]:
    if data[12:16] != b"IHDR" or len(data) < 33:
        raise ValueError(f"{url}: a PNG without an IHDR chunk first")
    nx, ny, bits, colour = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
    if bits not in (8, 16) or colour not in PNG_SAMPLES:
        raise ValueError(f"{url}: a {bits}-bit PNG of colour type {colour}; this snippet reads 8 and 16 bit grey "
                         "or RGB PNGs. A palette PNG's indices would be replaced by its colours and a 1, 2 or 4 "
                         "bit PNG's values rescaled to 0..255 by the decoder")
    pos, orientation = 33, None
    while pos + 8 <= len(data) and data[pos + 4:pos + 8] not in (b"IDAT", b"IEND"):
        length = int.from_bytes(data[pos:pos + 4], "big")
        if data[pos + 4:pos + 8] == b"eXIf":
            orientation = _orientation(data[pos + 8:pos + 8 + length])
        pos += 12 + length
    shape = (ny, nx) if PNG_SAMPLES[colour] == 1 else (3, ny, nx)
    return shape, np.dtype(np.uint8 if bits == 8 else np.uint16), orientation


def _jpeg_header(data: bytes, url: str) -> tuple[tuple[int, ...], np.dtype, int | None]:
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3):
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit grey "
                                 "or 3-component JPEGs only")
            return ((ny, nx) if ns == 1 else (3, ny, nx)), np.dtype(np.uint8), orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _header(data: bytes, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((Y, X) or (3, Y, X), dtype) of a JPEG or PNG, whichever the first bytes say the file is, whatever its
    name; nothing is decoded. A file that an Exif orientation turns is refused."""
    if data[:8] == PNG_MAGIC:
        shape, dtype, orientation = _png_header(data, url)
    elif data[:3] == JPEG_MAGIC:
        shape, dtype, orientation = _jpeg_header(data, url)
    else:
        raise ValueError(f"{url}: neither a JPEG nor a PNG file: header={data[:8]!r}")
    if orientation not in (None, 0, 1):
        raise ValueError(f"{url}: Exif orientation {orientation}: the stored pixels are not the picture as a "
                         "viewer shows it, and this snippet does not decide which of the two grids a mask was "
                         "drawn on, so it does not read a turned file")
    return shape, dtype


def _decode(data: bytes, url: str) -> np.ndarray:
    """The samples as (Y, X) or (3, Y, X), values as the decoder gives them. A PNG's alpha channel is left out
    when it is opaque everywhere; any other alpha raises, since the picture is then not its colour samples."""
    if data[:8] != PNG_MAGIC:
        a = np.asarray(imagecodecs.jpeg_decode(data))
    else:
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim == 3 and a.shape[2] in (2, 4):
            if a[..., -1].min() != np.iinfo(a.dtype).max:
                raise ValueError(f"{url}: a PNG whose alpha channel is not opaque everywhere; this snippet reads "
                                 "opaque images only")
            a = a[..., 0] if a.shape[2] == 2 else a[..., :3]
    return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, 2, 0))


class _Planes:
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # a checksum list has none, and JPEG/PNG density fields describe print size

    def __init__(self, io: IO, files: list[tuple[str, str]], first: bytes):
        self._io, self._files = io, files           # (url, sha256) per plane
        self._plane_shape, self.dtype = _header(first, files[0][0])
        self.axes = "zcyx" if len(self._plane_shape) == 3 else "zyx"
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last file decoded: c planes are read one by one

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._files))[sel])[idx].copy()    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[sel]]
        if not planes:
            return np.empty((0, *np.empty(self._plane_shape, bool)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) or (3, Y, X), checked against its checksum and against the first file's layout."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url, digest = self._files[k]
        data = _bytes(self._io, url, digest)
        shape, dtype = _header(data, url)           # refused before decoding when it is another layout
        a = _decode(data, url) if (shape, dtype) == (self._plane_shape, self.dtype) else None
        if a is None or a.shape != self._plane_shape or a.dtype != self.dtype:
            shape, dtype = (shape, dtype) if a is None else (a.shape, a.dtype)
            raise ValueError(f"{url}: {dtype} {shape} differs from the first file's {self.dtype} "
                             f"{self._plane_shape} ({self._files[0][0]}); all files of one array must have one "
                             "shape, sample count and dtype. params.exclude leaves a file out (give it to the raw "
                             "and its label alike)")
        self._last = (k, a)
        return a


# -- params

def _pattern(value: object, what: str, example: str) -> str:
    ok = (isinstance(value, str) and value and not value.startswith("/") and "**" not in value
          and not any(part in ("", ".", "..") for part in value.split("/")))
    if not ok:
        raise ValueError(f"params.{what} must be a path as the checksum list writes it, with * for any run of "
                         f"characters inside one folder or file name and ? for one of them, e.g. {example!r} (no "
                         f"'**', no leading '/', no '.' or '..' segment), got {value!r}")
    return str(value)


def _whole(value: object, what: str, least: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < least:
        raise ValueError(f"params.{what} must be a whole number of at least {least}, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    url = src.urls[0] if len(src.urls) == 1 else ""
    if "://" not in url or "::" in url or "?" in url or "#" in url or url.endswith("/"):
        raise ValueError("this snippet takes one plain url, the sha256 checksum list of the deposit (no glob, no "
                         f"zip member, no query); got {list(src.urls)}")
    up = _whole(p["up"], "up", 0) if p.get("up") is not None else 0
    count = _whole(p["count"], "count", 1) if p.get("count") is not None else None
    exclude = p.get("exclude") if p.get("exclude") is not None else []
    if not isinstance(exclude, list):
        raise ValueError(f"params.exclude must be a list of paths or patterns, got {exclude!r}")
    exclude = [_pattern(e, "exclude", "data/train/images/a_bad_file.jpg") for e in exclude]
    base = _base(url, up)
    files = _listed(io.fetch(url).read_text(encoding="utf-8-sig"), url)
    if p.get("pattern") is None:
        raise ValueError("params.pattern is required: the pattern of the listed paths this array reads, e.g. "
                         f"'data/*/images/*.jpg'. {url} holds {_offers(list(files))}")
    pattern = _pattern(p["pattern"], "pattern", "data/*/images/*.jpg")
    partner = None
    if p.get("partner") is not None:
        partner = _pattern(p["partner"], "partner", "data/*/masks/*.png")
        if [ch for ch in partner if ch in WILD] != [ch for ch in pattern if ch in WILD] or partner == pattern:
            raise ValueError(f"params.partner {partner!r} must be another path pattern with the wildcards of "
                             f"params.pattern {pattern!r}, the same ones in the same order: each is filled with "
                             "what the pattern's wildcard matched, e.g. pattern 'data/*/images/*.jpg' and partner "
                             "'data/*/masks/*.png'")
    planes = [(base + _quoted(path, url), files[path])
              for path in _select(files, url, pattern, exclude, partner, count)]
    try:
        io.fetch(planes[0][0])
    except (HostNotAllowed, BudgetExceeded, MemoryError):
        raise
    except Exception as e:
        raise ValueError(f"{planes[0][0]}: the first selected file could not be read ({type(e).__name__}: {e}). "
                         f"The list's paths are read below {base}, the folder of the list with params.up = {up} "
                         "folders taken off; when the paths start in another folder, params.up is the number of "
                         "folders between it and the list") from e
    return _Planes(io, planes, _bytes(io, *planes[0]))      # staged above: this costs no network
