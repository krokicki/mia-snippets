"""A time-lapse kept as one JPEG or PNG file per frame, as ONE array with a t axis: `tcyx` for colour frames (c =
R, G, B), `tyx` for grey ones (an 8 or 16 bit PNG mask keeps its stored ids). The series may be split over several
zips or folders (`08_Part1.zip::08_Part1/img01.jpg` ... `08_Part2.zip::08_Part2/img759.jpg`): `params.parts` says
over how many, and the frames are then the files of all of them, in one order.

`params.mask` ([0, 255]) reads the frames as a two-valued mask, `tyx`: a file is grey or grey stored as RGB, a
PNG or a JPEG whatever its name, and each pixel is the nearer of the two values, so that a mask kept lossy in
some files (a JPEG named .png, a PNG made from a JPEG) is the same two values in every frame.

The files are the members of zips that globs name (`<zip url>::08_Part1/img*.jpg`), member urls or plain urls.
Nothing in a JPEG or PNG says when it was taken, and neither a zip's member order, the order of the urls nor the
names as text are the order in time, so the order comes from the file names, as `params.order` says:

- `number`: the last run of digits of the file name before its extension (`img102.jpg` is 102), compared as a
  number. Frame i is the file with the i-th lowest one.
- `timestamp`: the date and time in the file name, `YYYY_MM_DD_HH_MM_SS` (`2024_02_25_17_45_01.jpeg`), read as a
  date and a time of day. Frame i is the file with the i-th earliest one.

The file names must be alike apart from that number or date and time, and no two files may share one, in whatever
folder they lie. The files lie in one folder (of one zip), unless `params.parts` gives the number of folders they
lie in: the parts of a split series, each a run of the series that ends before the next begins. The frames are the
files there are: the numbers need not be a run and the times need not be evenly spaced. `params.pair_urls` names
the urls of the array this one pairs with: open raises unless both have the same numbers (or times), so that
frame i of both is one time point.

`open_array` reads the zips' directories and the first file of each part (for its header; nothing is decoded).
`read` fetches and decodes the one file of the frame it is asked for.
"""
from __future__ import annotations

import re
import struct
from datetime import datetime

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

ORDERS = ("timestamp", "number")
THING = {"timestamp": "date and time", "number": "number"}      # what an order reads from a name
PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33               # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}    # IHDR colour types
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# a date and a time of day, six numbers with one separator between them, not part of a longer number
STAMP = re.compile(r"(?<!\d)(\d{4})[_.-](\d{2})[_.-](\d{2})[_.T -](\d{2})[_.:-](\d{2})[_.:-](\d{2})(?!\d)")
NUMBER = re.compile(r"\d+(?=\D*$)")     # the last run of digits
SHOWN = 8                               # names, keys or patterns an error writes out before it counts the rest

Key = datetime | int                    # what orders a frame: its date and time, or its number
Frame = tuple[Key, str]                 # a frame's key and its file's url
Header = tuple[str, int, int, int, int]  # format, height, width, samples per pixel, bits per sample


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _place(url: str) -> str:
    """Where a file lies, the url without the file's own name: a zip and the folder in it (`<zip url>::<folder>/`),
    or a plain file's url up to its last `/`. The files of one place are one part of a series."""
    container, member = _split(url)
    if member is None:
        return url[:url.rfind("/") + 1]
    return f"{container}::{member[:member.rfind('/') + 1]}"


def _base(url: str) -> str:
    """A file's own name, without its zip and folders."""
    return url[len(_place(url)):]


def _short(urls: list[str]) -> dict[str, str]:
    """What an error calls each place the urls lie in: a zip by its file name, with the folder
    (`08_Part1.zip::08_Part1/`), a plain folder by its url; every place in full where two would read alike."""
    places = sorted({_place(url) for url in urls})
    short: dict[str, str] = {}
    for place in places:
        container, folder = _split(place)
        short[place] = place if folder is None else f"{container.rsplit('/', 1)[-1]}::{folder}"
    return short if len(set(short.values())) == len(places) else {place: place for place in places}


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _say(key: Key) -> str:
    return key.isoformat(sep=" ") if isinstance(key, datetime) else str(key)


def _keyed(base: str, order: str) -> tuple[str, Key] | str:
    """(the file name with its date and time written `<time>`, or its number written `#`; that date and time or
    number), or, for a name that has none, why. The extension is not searched, and folders are no part of
    `base`."""
    stem, dot, ext = base.rpartition(".")
    if not stem:                                    # no extension, or a name that starts with its only dot
        stem, dot, ext = base, "", ""
    if order == "number":
        found = NUMBER.search(stem)
        if found is None:
            return "no digit in its file name"
        return f"{stem[:found.start()]}#{stem[found.end():]}{dot}{ext}", int(found[0])
    stamps = list(STAMP.finditer(stem))
    if len(stamps) != 1:
        return ("no date and time YYYY_MM_DD_HH_MM_SS in its file name" if not stamps
                else f"{len(stamps)} dates and times in its file name")
    found = stamps[0]
    try:
        when = datetime(*(int(part) for part in found.groups()))
    except ValueError as e:
        return f"{found[0]!r} is not a date and time ({e})"
    return f"{stem[:found.start()]}<time>{stem[found.end():]}{dot}{ext}", when


def _offers(names: list[str]) -> str:
    """What a zip holds, for an error: its names grouped by the pattern they share, every number written `#`."""
    groups: dict[str, list[str]] = {}
    for name in names:
        if name and not name.endswith("/"):
            groups.setdefault(re.sub(r"\d+", "#", name), []).append(name)
    return _some([f"{pattern!r} x{len(of)} (e.g. {min(of)!r})" if len(of) > 1 else repr(of[0])
                  for pattern, of in sorted(groups.items())]) or "no file"


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """The files the urls stand for (`io.expand`), each once; a zip glob that matches nothing says what the zip
    holds."""
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:
            container, member = _split(url)
            if member is None or container.endswith("/"):
                raise
            raise ValueError(f"{what}: {e}. The zip holds (# is a number): {_offers(io.list(container))}") from e
    if len(set(out)) != len(out):
        raise ValueError(f"{what}: the urls (after glob expansion) name the same file twice")
    return out


def _fits(urls: list[str], order: str) -> str:
    """What an order would make of the files' names, for the error that asks for `params.order`."""
    keyed = [k for k in (_keyed(_base(url), order) for url in urls) if not isinstance(k, str)]
    if not keyed:
        return f"{order!r}: no name has one"
    keys = sorted({key for _, key in keyed})
    return (f"{order!r}: {len(keyed)} of the {len(urls)} names have one, {len(keys)} different, "
            f"{_say(keys[0])} to {_say(keys[-1])}")


def _ordered(urls: list[str], order: str, what: str, parts: int | None = None,
             placed: bool = True) -> list[Frame]:
    """(key, url) of every file, in key order: the order the frames were taken in. The names must give every
    file a key, differ in nothing else and give no key twice. With `placed`, the files lie in one place, or in
    `parts` places whose runs of keys follow one another; without it (the urls of the array this one pairs with,
    whose own opening checks that) the places are not looked at."""
    thing = THING[order]
    short = _short(urls)

    def shown(url: str) -> str:
        return short[_place(url)] + _base(url)

    patterns: dict[str, list[Frame]] = {}
    ways: dict[str, int] = {}                       # place and name pattern together, for an error
    without: list[str] = []
    for url in urls:
        keyed = _keyed(_base(url), order)
        if isinstance(keyed, str):
            without.append(f"{shown(url)!r} ({keyed})")
        else:
            patterns.setdefault(keyed[0], []).append((keyed[1], url))
            ways[short[_place(url)] + keyed[0]] = ways.get(short[_place(url)] + keyed[0], 0) + 1
    if without:
        raise ValueError(f"{what}: params.order is {order!r}, and {len(without)} of the {len(urls)} files have "
                         f"no place in that order: {_some(without)}. A frame's time is read from its file name "
                         "alone; a glob that leaves such files out reads the others")
    other = ORDERS[1 - ORDERS.index(order)]             # what the other order makes of the names, for an error
    if len(patterns) > 1:
        seen = _some([f"{way!r} x{n}" for way, n in sorted(ways.items())])
        raise ValueError(f"{what}: the {len(urls)} files have {len(patterns)} different file names apart from "
                         f"their {thing} ({_some(sorted(repr(p) for p in patterns))}; by folder: {seen}): the "
                         "frames of one series are named alike, also where the series is split over several "
                         f"zips or folders. A glob for one name reads that series. Read as {_fits(urls, other)}")
    pattern, frames = next(iter(patterns.items()))
    frames.sort(key=lambda frame: frame[0])
    places: dict[str, list[Key]] = {}
    for key, url in frames:
        places.setdefault(_place(url), []).append(key)          # a place's keys, lowest first
    runs = sorted(places.items(), key=lambda run: run[1][0])    # the places, by their lowest key
    if placed and len(places) != (parts or 1):
        found = _some([f"{short[place]!r} x{len(keys)} with {thing}s {_say(keys[0])} to {_say(keys[-1])}"
                       for place, keys in runs])
        if parts is None:
            raise ValueError(f"{what}: the {len(urls)} files, named alike apart from their {thing} ({pattern!r}), "
                             f"lie in {len(places)} folders ({found}). The files of one folder are one series. "
                             "Where the record says that these folders are the parts of ONE series, split over "
                             f"several zips or folders, set params.parts to {len(places)}: the frames are then "
                             f"the files of all of them, in the order of their {thing}s. Otherwise a glob for "
                             "one folder reads that series")
        raise ValueError(f"{what}: params.parts is {parts}, but the {len(urls)} files lie in {len(places)} "
                         f"folder{'s' if len(places) > 1 else ''} ({found}). params.parts is the number of "
                         "folders (each a zip and a folder in it) that the frames of the one series lie in; "
                         "leave it out for a series in one folder")
    twice = [f"{_say(a[0])} ({shown(a[1])!r} and {shown(b[1])!r})" for a, b in zip(frames, frames[1:])
             if a[0] == b[0]]
    if twice:
        raise ValueError(f"{what}: {len(twice)} pairs of files have one {thing} ({_some(twice)}): the names do "
                         f"not give one file per time point. Read as {_fits(urls, other)}")
    if placed:
        # sorted by their lowest key, two places cross where one begins before the one before it has ended
        crossing = [f"{short[a]!r} ({_say(of_a[0])} to {_say(of_a[-1])}) and {short[b]!r} ({_say(of_b[0])} to "
                    f"{_say(of_b[-1])})" for (a, of_a), (b, of_b) in zip(runs, runs[1:]) if of_b[0] < of_a[-1]]
        if crossing:
            raise ValueError(f"{what}: the {thing}s of {len(crossing)} pairs of folders cross ({_some(crossing)}): "
                             "the parts of a split series follow one another, each ending before the next "
                             "begins. Folders whose files alternate are not parts of one series as this "
                             "snippet reads them (they may be its channels or two recordings); a glob for one "
                             "folder reads that folder")
    return frames


def _png_header(head: bytes, name: str) -> Header:
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, bits, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (0, 2, 6) or bits not in (8, 16) or not height or not width:
        raise ValueError(f"{name}: a {bits} bit {PNG_KINDS.get(kind, f'colour type {kind}')} PNG of "
                         f"{height}x{width}; this snippet reads grey PNGs (one sample per pixel as stored) and "
                         "RGB PNGs (an alpha only where it is opaque throughout) of 8 or 16 bit. A palette's "
                         "indices are not samples, and the decoder rescales 1, 2 and 4 bit values to 0..255")
    return "png", height, width, 1 if kind == 0 else 3, bits


def _jpeg_header(data: bytes, name: str) -> Header:
    """From the start-of-frame segment; nothing is decoded."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF and pos + 10 <= len(data):
            bits, height, width, samples = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                            int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or samples not in (1, 3) or not height or not width:
                raise ValueError(f"{name}: a {bits} bit JPEG of {height}x{width} with {samples} samples per "
                                 "pixel; this snippet reads 8 bit grey and three-sample (colour) JPEGs")
            return "jpeg", height, width, samples, 8
        if marker in SOF or marker == 0xDA:             # a cut frame header, or a scan before any frame header
            break
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{name}: a JPEG without a start-of-frame segment")


def _header(data: bytes, name: str) -> Header:
    """What a file is, by its first bytes and not by its name."""
    if data[:8] == PNG:
        return _png_header(data[:PNG_HEAD], name)
    if data[:2] == b"\xff\xd8":
        return _jpeg_header(data, name)
    raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {data[:8]!r})")


def _stored(header: Header) -> str:
    return f"{header[1]}x{header[2]} (height x width) with {header[3]} sample(s) of {header[4]} bit"


class _Frames:
    """One file per frame, axes t[c]yx. The last frame decoded is kept, so the boxes and the channels of one frame
    cost one decoding."""
    access = "plane"            # a file per frame, and neither format decodes in part: a box costs its frame's file
    voxel_size_nm = None        # a JFIF density and a PNG's pHYs are print sizes, not pixel sizes

    def __init__(self, io: IO, frames: list[Frame], order: str, mask: tuple[int, int] | None = None):
        self._io = io
        self.mask = mask                                        # the two values of a mask, lower first, or None
        self._urls = [url for _, url in frames]
        short = _short(self._urls)
        self.order = order
        self.names = [short[_place(url)] + _base(url) for url in self._urls]    # the files, in t order
        self.keys = [_say(key) for key, _ in frames]            # their numbers, or dates and times, in t order
        starts: dict[str, int] = {}                             # each place's first frame
        for t, url in enumerate(self._urls):
            starts.setdefault(_place(url), t)
        ends = list(starts.values())[1:] + [len(frames)]
        # the parts in t order: where each lies, and the frames [t, end) it holds
        self.parts = [{"place": short[place], "t": t, "end": end, "first": self.keys[t], "last": self.keys[end - 1]}
                      for (place, t), end in zip(starts.items(), ends)]
        self._header = _header(self._bytes(self._urls[0]), self.names[0])
        for t in list(starts.values())[1:]:                     # one size and type in every part, known at open
            header = _header(self._bytes(self._urls[t]), self.names[t])
            if self._differs(header):
                raise ValueError(f"the parts are not frames of one series: {self.names[t]} is {_stored(header)}, "
                                 f"but {self.names[0]} is {_stored(self._header)}. The frames of one array have "
                                 "one size and type; folders of different ones are different series, each read "
                                 "by a glob of its own")
        _, height, width, samples, bits = self._header
        colour = samples == 3 and mask is None                  # a mask is one plane, grey or grey stored as RGB
        self.axes = "t" + ("c" if colour else "") + "yx"
        self.shape = (len(frames),) + ((3,) if colour else ()) + (height, width)
        self.dtype = np.dtype("uint8" if bits == 8 else "uint16")
        if mask is not None and mask[1] > np.iinfo(self.dtype).max:
            raise ValueError(f"params.mask is {list(mask)}, but the files are {bits} bit ({self.names[0]}): a "
                             f"{self.dtype} mask holds values up to {np.iinfo(self.dtype).max}")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        frames = self.shape[0]
        t = region.get("t", 0 if frames == 1 else None)
        if isinstance(t, bool) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a read is of one frame: region['t'] must be an index 0..{frames - 1}, got {t!r}")
        t = range(frames)[int(t)]                       # IndexError when out of range, as numpy
        if self._last is None or self._last[0] != t:
            self._last = (t, self._decode(t))
        return np.array(self._last[1][tuple(region.get(axis, slice(None)) for axis in self.axes[1:])])

    def _differs(self, header: Header) -> bool:
        """Whether a file is of another size or type than the array: height, width and bits, and the number of
        samples where the frames are colour (the files of a mask may be grey or grey stored as RGB)."""
        mine = self._header
        return (header[1], header[2], header[4]) != (mine[1], mine[2], mine[4]) or (
            self.mask is None and header[3] != mine[3])

    def _bytes(self, url: str) -> bytes:
        """The whole file, staged by `io.fetch`: neither format decodes in part, and a zip member comes in one
        request, stored or deflated, checked against the zip's CRC and kept in the dataset cache."""
        with open(self._io.fetch(url), "rb") as fh:
            return fh.read()

    def _decode(self, t: int) -> np.ndarray:
        """Frame t as (Y, X) or (C, Y, X), checked against the header that gave the array its shape and dtype."""
        name = self.names[t]
        data = self._bytes(self._urls[t])
        header = _header(data, name)
        if self._differs(header):
            raise ValueError(f"{name} is {_stored(header)}, but the array is {_stored(self._header)}, as "
                             f"{self.names[0]} is stored: the frames of one array have one size and type. A glob "
                             "that leaves this file out reads the others")
        kind, height, width, samples, _ = header
        if kind == "jpeg" and data.rstrip(b"\0")[-2:] != b"\xff\xd9":
            # the decoder fills what a cut file lacks with grey and says nothing
            raise ValueError(f"{name}: the JPEG does not end with its end-of-image marker (its {len(data)} bytes "
                             f"end {data[-4:]!r}): it is cut short, or has bytes after the image")
        try:
            a = np.asarray(imagecodecs.png_decode(data) if kind == "png" else imagecodecs.jpeg_decode(data))
        except Exception as e:      # imagecodecs raises one error type per codec
            raise ValueError(f"{name}: the {kind.upper()} does not decode: {type(e).__name__}: {e}") from e
        if samples == 3 and a.shape == (height, width, 4) and a.dtype == self.dtype:
            alpha = a[..., 3]
            if int(alpha.min()) != np.iinfo(self.dtype).max:
                raise ValueError(f"{name}: an RGB PNG with an alpha that is not opaque throughout (minimum "
                                 f"{int(alpha.min())}): its colour samples alone are not the image")
            a = a[..., :3]
        if a.shape != ((height, width) if samples == 1 else (height, width, 3)) or a.dtype != self.dtype:
            # a grey PNG that names a transparent value (tRNS) decodes with an alpha sample
            raise ValueError(f"{name}: decoded to {a.dtype} {a.shape}, which is not the {samples} "
                             f"{self.dtype} sample(s) per pixel of {height}x{width} its header says")
        if self.mask is not None:
            return self._masked(a, name)
        return np.moveaxis(a, 2, 0) if samples == 3 else a

    def _masked(self, a: np.ndarray, name: str) -> np.ndarray:
        """A decoded file as the plane of a two-valued mask: the one value its three samples share, where it is
        grey stored as RGB, and each pixel as the nearer of the mask's two values. A file kept lossy (a JPEG, or
        a PNG made from one) holds values near the two, never half way: a pixel in the middle half between them
        is refused."""
        if a.ndim == 3:
            differ = (a[..., 0] != a[..., 1]) | (a[..., 1] != a[..., 2])
            if differ.any():
                y, x = (int(i) for i in np.argwhere(differ)[0])
                raise ValueError(f"{name}: params.mask reads a colour file as grey stored as RGB, but its three "
                                 f"samples differ on {int(differ.sum())} pixels (first at y {y}, x {x}: "
                                 f"{a[y, x].tolist()}): a colour picture is not a two-valued mask. Without "
                                 "params.mask the frames are read as colour, tcyx")
            a = a[..., 0]
        low, high = self.mask
        quarter = (high - low) / 4
        between = (a > low + quarter) & (a < high - quarter)
        if between.any():
            y, x = (int(i) for i in np.argwhere(between)[0])
            found = np.unique(a[between])
            raise ValueError(f"{name}: params.mask is {[low, high]}, but {int(between.sum())} pixels are near "
                             f"neither value (stored {int(found[0])} to {int(found[-1])}, first at y {y}, x {x}; "
                             f"the file holds {int(a.min())} to {int(a.max())}): each pixel is read as the nearer "
                             "of the two values, and one in the middle half between them is not a pixel of a "
                             "two-valued mask. params.mask names the two values the mask's files hold")
        return np.where(a >= high - quarter, high, low).astype(self.dtype)


def _urls(value: object, what: str) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not isinstance(urls, list) or not urls or not all(isinstance(url, str) and url for url in urls):
        raise ValueError(f"{what} must be a url or a list of urls, got {value!r}")
    return urls


def _mask(value: object) -> tuple[int, int] | None:
    """params.mask: absent, or the two different values of a mask, as (lower, higher)."""
    if value is None:
        return None
    if (not isinstance(value, list) or len(value) != 2 or value[0] == value[1]
            or any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in value)):
        raise ValueError("params.mask must be the two different values a two-valued mask's files hold, background "
                         f"and foreground, as a list of two whole numbers (e.g. [0, 255]), got {value!r}")
    return min(value), max(value)


def _whole(value: object, what: str) -> int | None:
    """A param that counts: absent, or a whole number from 1."""
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
        raise ValueError(f"{what}, a whole number from 1, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    params = src.params or {}
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = _expand(list(src.urls), io, "urls")
    order = params.get("order")
    if order not in ORDERS:
        raise ValueError(f"params.order must say where the order of the {len(urls)} frames is read from in "
                         f"their file names (e.g. {_base(urls[0])!r}), got {order!r}: 'number', the last run of "
                         "digits of the name before its extension, or 'timestamp', the date and time "
                         f"YYYY_MM_DD_HH_MM_SS in the name. In these names, {_fits(urls, 'number')}; "
                         f"{_fits(urls, 'timestamp')}. Nothing in a JPEG or PNG says when it was taken, and "
                         "neither the names as text nor a zip's member order are an order in time")
    parts = _whole(params.get("parts"), "params.parts must be the number of folders the series is split over")
    count = _whole(params.get("count"), "params.count must be the number of frames")
    mask = _mask(params.get("mask"))
    frames = _ordered(urls, order, "urls", parts)
    if count is not None and count != len(frames):
        raise ValueError(f"params.count is {count}, but the urls name {len(frames)} frames "
                         f"({_say(frames[0][0])} to {_say(frames[-1][0])})")
    if params.get("pair_urls") is not None:
        pair = _ordered(_expand(_urls(params["pair_urls"], "params.pair_urls"), io, "params.pair_urls"), order,
                        "params.pair_urls", placed=False)
        mine, theirs = [key for key, _ in frames], [key for key, _ in pair]
        if mine != theirs:
            in_mine, in_theirs = frozenset(mine), frozenset(theirs)
            here = [_say(key) for key in mine if key not in in_theirs]
            there = [_say(key) for key in theirs if key not in in_mine]
            raise ValueError(f"the {len(mine)} frames of the urls and the {len(theirs)} of params.pair_urls are "
                             f"not the same time points: {len(here)} only in the urls ({_some(here) or 'none'}), "
                             f"{len(there)} only in pair_urls ({_some(there) or 'none'}). Frame i of both must "
                             "be one time point, so neither is presented with frames left out; globs that name "
                             "the frames both have read those")
    return _Frames(io, frames, order, mask)
