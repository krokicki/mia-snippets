"""A time-lapse kept as one JPEG or PNG file per frame, as ONE array with a t axis: `tcyx` for colour frames (c =
R, G, B), `tyx` for grey ones (an 8 or 16 bit PNG mask keeps its stored ids).

The files are the members of a zip that a glob names (`<zip url>::petri_dish/*.jpeg`), member urls or plain
urls. Nothing in a JPEG or PNG says when it was taken, and neither the zip's member order nor the names as text
are the order in time, so the order comes from the file names, as `params.order` says:

- `timestamp`: the date and time in the file name, `YYYY_MM_DD_HH_MM_SS` (`2024_02_25_17_45_01.jpeg`), read as
  a date and a time of day. Frame i is the file with the i-th earliest one.
- `number`: the last run of digits of the file name before its extension (`new_img_102.png` is 102), compared
  as a number. Frame i is the file with the i-th lowest one.

The names must be alike apart from that date and time or that number, and no two files may share one. The frames
are the files there are: the times need not be evenly spaced and the numbers need not be a run (`new_img_0`,
`_3`, `_6`, ...). `params.pair_urls`, on a label, names its raw's urls: open raises unless both have the same
times (or numbers), so that label frame i is raw frame i.

`open_array` reads the zip's directory and the first frame's file (for its header; nothing is decoded). `read`
fetches and decodes the one file of the frame it is asked for.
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
Header = tuple[str, int, int, int, int]  # format, height, width, samples per pixel, bits per sample


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a file is called: a zip member's name with its folders, a plain file's url."""
    return _split(url)[1] or url


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _say(key: Key) -> str:
    return key.isoformat(sep=" ") if isinstance(key, datetime) else str(key)


def _keyed(name: str, order: str) -> tuple[str, Key] | str:
    """(the name with its date and time written `<time>`, or its number written `#`; that date and time or
    number), or, for a name that has none, why. Folders and the extension are not searched."""
    folder, slash, base = name.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    if not stem:                                    # no extension, or a name that starts with its only dot
        stem, dot, ext = base, "", ""
    if order == "number":
        found = NUMBER.search(stem)
        if found is None:
            return "no digit in its file name"
        return f"{folder}{slash}{stem[:found.start()]}#{stem[found.end():]}{dot}{ext}", int(found[0])
    stamps = list(STAMP.finditer(stem))
    if len(stamps) != 1:
        return ("no date and time YYYY_MM_DD_HH_MM_SS in its file name" if not stamps
                else f"{len(stamps)} dates and times in its file name")
    found = stamps[0]
    try:
        when = datetime(*(int(part) for part in found.groups()))
    except ValueError as e:
        return f"{found[0]!r} is not a date and time ({e})"
    return f"{folder}{slash}{stem[:found.start()]}<time>{stem[found.end():]}{dot}{ext}", when


def _offers(names: list[str]) -> str:
    """What a zip holds, for an error: its names grouped by the pattern they share, every number written `#`."""
    groups: dict[str, list[str]] = {}
    for name in names:
        if not name.endswith("/"):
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


def _fits(names: list[str], order: str) -> str:
    """What an order would make of the names, for the error that asks for `params.order`."""
    keyed = [k for k in (_keyed(name, order) for name in names) if not isinstance(k, str)]
    if not keyed:
        return f"{order!r}: no name has one"
    keys = sorted({key for _, key in keyed})
    return (f"{order!r}: {len(keyed)} of the {len(names)} names have one, {len(keys)} different, "
            f"{_say(keys[0])} to {_say(keys[-1])}")


def _ordered(urls: list[str], order: str, what: str) -> list[tuple[Key, str]]:
    """(key, url) of every file, in key order: the order the frames were taken in. The names must give every
    file a key, differ in nothing else and give no key twice."""
    patterns: dict[str, list[tuple[Key, str]]] = {}
    without: list[str] = []
    for url in urls:
        keyed = _keyed(_name(url), order)
        if isinstance(keyed, str):
            without.append(f"{_name(url)!r} ({keyed})")
        else:
            patterns.setdefault(keyed[0], []).append((keyed[1], url))
    if without:
        raise ValueError(f"{what}: params.order is {order!r}, and {len(without)} of the {len(urls)} files have "
                         f"no place in that order: {_some(without)}. A frame's time is read from its file name "
                         "alone; a glob that leaves such files out reads the others")
    other = ORDERS[1 - ORDERS.index(order)]             # what the other order makes of the names, for an error
    if len(patterns) > 1:
        seen = _some([f"{pattern!r} x{len(of)}" for pattern, of in sorted(patterns.items())])
        raise ValueError(f"{what}: the {len(urls)} files are named in {len(patterns)} ways apart from their "
                         f"{'date and time' if order == 'timestamp' else 'number'} ({seen}): the frames of one "
                         "series are named alike. A glob for one of them reads that series. Read as "
                         f"{_fits([_name(url) for url in urls], other)}")
    frames = sorted(next(iter(patterns.values())), key=lambda frame: frame[0])
    twice = [f"{_say(a[0])} ({_name(a[1])!r} and {_name(b[1])!r})" for a, b in zip(frames, frames[1:]) if a[0] == b[0]]
    if twice:
        raise ValueError(f"{what}: {len(twice)} pairs of files have one "
                         f"{'date and time' if order == 'timestamp' else 'number'} ({_some(twice)}): the names do "
                         f"not give one file per time point. Read as {_fits([_name(url) for url in urls], other)}")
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


class _Frames:
    """One file per frame, axes t[c]yx. The last frame decoded is kept, so the boxes and the channels of one frame
    cost one decoding."""
    access = "plane"            # a file per frame, and neither format decodes in part: a box costs its frame's file
    voxel_size_nm = None        # a JFIF density and a PNG's pHYs are print sizes, not pixel sizes

    def __init__(self, io: IO, frames: list[tuple[Key, str]], order: str):
        self._io = io
        self._urls = [url for _, url in frames]
        self.order = order
        self.names = [_name(url) for url in self._urls]         # the files, in t order
        self.keys = [_say(key) for key, _ in frames]            # their dates and times, or numbers, in t order
        self._first = self._urls[0]
        self._header = _header(self._bytes(self._first), self.names[0])
        _, height, width, samples, bits = self._header
        self.axes = "t" + ("c" if samples == 3 else "") + "yx"
        self.shape = (len(frames),) + ((3,) if samples == 3 else ()) + (height, width)
        self.dtype = np.dtype("uint8" if bits == 8 else "uint16")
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
        if header[1:] != self._header[1:]:
            raise ValueError(f"{name} is {header[1]}x{header[2]} (height x width) with {header[3]} samples of "
                             f"{header[4]} bit, but the array is {self._header[1]}x{self._header[2]} with "
                             f"{self._header[3]} of {self._header[4]} bit, as {self.names[0]} is stored: the "
                             "frames of one array have one size and type. A glob that leaves this file out "
                             "reads the others")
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
        return np.moveaxis(a, 2, 0) if samples == 3 else a


def _urls(value: object, what: str) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not isinstance(urls, list) or not urls or not all(isinstance(url, str) and url for url in urls):
        raise ValueError(f"{what} must be a url or a list of urls, got {value!r}")
    return urls


def open_array(src: Source, io: IO) -> Array:
    params = src.params or {}
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = _expand(list(src.urls), io, "urls")
    order = params.get("order")
    if order not in ORDERS:
        names = [_name(url) for url in urls]
        raise ValueError(f"params.order must say where the order of the {len(urls)} frames is read from in "
                         f"their file names (e.g. {names[0]!r}), got {order!r}: 'timestamp', the date and time "
                         "YYYY_MM_DD_HH_MM_SS in the name, or 'number', the last run of digits of the name "
                         f"before its extension. In these names, {_fits(names, 'timestamp')}; "
                         f"{_fits(names, 'number')}. Nothing in a JPEG or PNG says when it was taken, and "
                         "neither the names as text nor the zip's member order are an order in time")
    frames = _ordered(urls, order, "urls")
    count = params.get("count")
    if count is not None:
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"params.count must be the number of frames, a whole number from 1, got {count!r}")
        if count != len(frames):
            raise ValueError(f"params.count is {count}, but the urls name {len(frames)} frames "
                             f"({_say(frames[0][0])} to {_say(frames[-1][0])})")
    if params.get("pair_urls") is not None:
        pair = _ordered(_expand(_urls(params["pair_urls"], "params.pair_urls"), io, "params.pair_urls"), order,
                        "params.pair_urls")
        mine, theirs = [key for key, _ in frames], [key for key, _ in pair]
        if mine != theirs:
            here = [_say(key) for key in mine if key not in set(theirs)]
            there = [_say(key) for key in theirs if key not in set(mine)]
            raise ValueError(f"the {len(mine)} frames of the urls and the {len(theirs)} of params.pair_urls are "
                             f"not the same time points: {len(here)} only in the urls ({_some(here) or 'none'}), "
                             f"{len(there)} only in pair_urls ({_some(there) or 'none'}). Frame i of both must "
                             "be one time point, so neither is presented with frames left out; globs that name "
                             "the frames both have read those")
    return _Frames(io, frames, order)
