"""The images that LabelMe JSON annotation files embed (one `<stem>.json` per image, as the labelme tool saves
them with the image stored inside), chosen by glob from zip members or an HTTP directory (or listed one by one),
one file per z plane.

A LabelMe file holds its image as text: `imageData` is the base64 of an image file, a JPEG or a PNG. Which of the
two is decided by the first bytes of the decoded data, never by `imagePath` or by what a README says. A grey image
is one plane (zyx); a colour image's samples R, G, B become the c axis (czyx), all of them or the ones
`params.samples` names. `imageHeight` x `imageWidth` of the file, which its polygons are drawn on, must be the
size of the embedded image.

The files of a glob are sorted by stem (the url without its extension, then the extension), exactly as
labelme-json-polygons-rectangles-i545 sorts them, so plane i of this array is the image of the file whose shapes
are plane i of that snippet's label over the same urls.

`open_array` reads the first file and the header of its embedded image and decodes no pixel; `read` decodes the
images of the planes it is asked for and returns the region.
"""
import base64
import binascii
import json
import struct
from pathlib import Path
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SAMPLES = "rgb"             # the letters of params.samples, in the decoded image's sample order
JPEG = b"\xff\xd8"
PNG = b"\x89PNG\r\n\x1a\n"
ZIP = b"PK\x03\x04"
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "a palette", 4: "grey with alpha", 6: "RGB with alpha"}
OFFER_MAX = 40              # folders listed in an error
READS = ("this snippet reads an embedded image that is a JPEG of 8 bits a sample with one component (grey) or "
         "three (colour), or a PNG of colour type 0 (grey) or 2 (RGB) with 8 or 16 bits a sample")

Layout = tuple[int, int, int, str, str]     # height, width, samples a pixel (1 or 3), sample type, format


def _offer(names: list[str]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader writes a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    files = [n for n in names if not n.endswith("/")]
    for name in files:
        folder, _, base = name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = f"; ... ({len(lines)} folders in all)" if len(lines) > OFFER_MAX else ""
    return f"it holds {len(files)} files: " + "; ".join(lines[:OFFER_MAX]) + more


def _all_bytes(io: IO, url: str) -> bytes:
    """The whole file. A url that names a zip, not a file inside it, raises with what the zip holds before the
    zip is read."""
    try:
        src: BinaryIO | Path = io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        src = io.fetch(url)
    with (open(src, "rb") if isinstance(src, Path) else src) as fh:
        fh.seek(0)
        head = fh.read(len(ZIP))
        if head == ZIP:
            try:
                holds = _offer(io.list(url))
            except Exception:   # a zip inside a zip, which io does not list
                holds = "its members are not listed here"
            raise ValueError(f"{url} is a zip, not a LabelMe JSON file: name the files inside it with a member "
                             f"glob url, `<zip url>::<pattern>` such as `<zip url>::*/*.json`; {holds}")
        return head + fh.read()


def _document(data: bytes, url: str) -> dict:
    try:
        doc = json.loads(data)
    except ValueError as e:     # also bytes that are not UTF-8
        raise ValueError(f"{url}: not a JSON file ({e}): it starts {data[:8]!r}") from None
    if not isinstance(doc, dict) or "imageData" not in doc:
        keys = sorted(doc)[:20] if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url}: a JSON file without an imageData key, not a LabelMe annotation that embeds "
                         f"its image; it holds {keys}")
    return doc


def _embedded(doc: dict, url: str) -> bytes:
    """The image file a LabelMe document embeds: its `imageData`, base64-decoded."""
    text = doc["imageData"]
    if text is None:
        raise ValueError(f"{url}: imageData is null, so the file embeds no image; its image is the separate file "
                         f"imagePath {doc.get('imagePath')!r}, which an image snippet reads")
    if not isinstance(text, str) or not text:
        raise ValueError(f"{url}: imageData is {type(text).__name__} {str(text)[:40]!r}, not the base64 text of "
                         "an image file")
    try:
        return base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"{url}: imageData is not base64 ({e}); it starts {text[:40]!r}") from None


def _jpeg_layout(data: bytes, name: str) -> Layout:
    """A JPEG's frame header (SOF): its size, its components and the bits of a sample."""
    at = 2
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            break
        marker = data[at + 1]
        if marker == 0xFF:                              # a fill byte before a marker
            at += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a segment
            at += 2
            continue
        if marker in (0xD9, 0xDA):                      # the image ends or its scan starts: no frame header before
            break
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):     # SOF0..SOF15
            if at + 10 > len(data):
                break
            bits, height, width, parts = struct.unpack_from(">BHHB", data, at + 4)
            if bits == 8 and parts in (1, 3) and height and width:
                return height, width, parts, "uint8", "JPEG"
            raise ValueError(f"{name} is a JPEG of {height}x{width} (height x width), {parts} components, {bits} "
                             f"bits a sample; {READS}")
        at += 2 + struct.unpack_from(">H", data, at + 2)[0]
    raise ValueError(f"{name} starts like a JPEG but has no frame header in its {len(data)} bytes")


def _png_layout(data: bytes, name: str) -> Layout:
    """A PNG's IHDR: grey or RGB, 8 or 16 bits a sample. Palette, alpha and 1/2/4-bit files raise (the decoder
    turns a palette's indices into colours and rescales low bit depths)."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name} starts like a PNG but has no IHDR chunk")
    width, height, bits, colour = struct.unpack_from(">IIBB", data, 16)
    if colour in (0, 2) and bits in (8, 16) and height and width:
        return height, width, 1 if colour == 0 else 3, f"uint{bits}", "PNG"
    raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                     f"sample, {height}x{width} (height x width); {READS}")


def _layout(data: bytes, name: str) -> Layout:
    """What an embedded image is, from its first bytes and its header; nothing is decoded."""
    if data[:2] == JPEG:
        return _jpeg_layout(data, name)
    if data[:8] == PNG:
        return _png_layout(data, name)
    raise ValueError(f"{name} is not a JPEG or a PNG: its first bytes are {data[:8]!r}; {READS}")


def _says(layout: Layout) -> str:
    h, w, parts, dtype, fmt = layout
    return f"a {'grey' if parts == 1 else 'colour'} {fmt} of {h}x{w} (height x width) {dtype} samples"


def _declared(doc: dict, key: str, url: str) -> int | None:
    """imageHeight or imageWidth: a positive whole number, or None where the file does not state it."""
    value = doc.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{url}: {key} is {value!r}, not an image size in pixels")
    return value


def _image_file(io: IO, url: str) -> tuple[bytes, Layout]:
    """The image a LabelMe file embeds and its layout, its size checked against the size the file declares."""
    doc = _document(_all_bytes(io, url), url)
    data = _embedded(doc, url)
    name = f"{url}: the image in imageData"
    layout = _layout(data, name)
    for key, size in (("imageHeight", layout[0]), ("imageWidth", layout[1])):
        declared = _declared(doc, key, url)
        if declared is not None and declared != size:
            raise ValueError(f"{name} is {layout[0]}x{layout[1]} (height x width) and the file declares "
                             f"imageHeight x imageWidth {doc.get('imageHeight')!r} x {doc.get('imageWidth')!r}: "
                             "its shapes are not drawn on the image it embeds")
    return data, layout


def _decode(data: bytes, layout: Layout, name: str) -> np.ndarray:
    """The image decoded whole, (height, width, samples), checked against its header."""
    h, w, parts, dtype, fmt = layout
    try:
        img = np.asarray(imagecodecs.jpeg_decode(data) if fmt == "JPEG" else imagecodecs.png_decode(data))
    except Exception as e:      # the codec's own error types: data cut short, a variant it does not decode
        raise ValueError(f"{name}, {_says(layout)} by its header, does not decode: {type(e).__name__}: {e}") from e
    # a PNG that names a transparent colour (tRNS) decodes with one sample more than its header says
    if img.shape != ((h, w) if parts == 1 else (h, w, 3)) or img.dtype.name != dtype:
        raise ValueError(f"{name}, {_says(layout)} by its header, decoded as {img.dtype} {img.shape}, which this "
                         "snippet does not read")
    return img.reshape(h, w, parts)


class _Planes:
    """One LabelMe file per plane: the image it embeds, axes [c][z]yx."""

    access = "plane"            # one image file per plane: any y/x region costs parsing the JSON and decoding it
    voxel_size_nm = None        # a LabelMe file has no pixel size; a JPEG's JFIF density is a print size

    def __init__(self, io: IO, urls: list[str], samples: str | None):
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded image: its c planes share it
        _, self._layout = _image_file(io, urls[0])          # the first file says what the array is
        h, w, parts, dtype, _ = self._layout
        if parts == 1:
            if samples is not None:
                raise ValueError(f"{urls[0]}: the image in imageData is {_says(self._layout)} with no sample "
                                 "axis; drop params.samples")
            self._sel = [0]
        else:
            self._sel = [SAMPLES.index(ch) for ch in samples or SAMPLES]
        nc, nz = len(self._sel), len(urls)
        self.axes = ("c" if nc > 1 else "") + ("z" if nz > 1 else "") + "yx"
        self.shape = ((nc,) if nc > 1 else ()) + ((nz,) if nz > 1 else ()) + (h, w)
        self.dtype = np.dtype(dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        h, w = self._layout[:2]
        sizes = {"c": len(self._sel), "z": len(self._urls), "y": h, "x": w}
        keys = {a: region.get(a, slice(None)) if a in self.axes else 0 for a in "czyx"}
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = {a: np.arange(sizes[a])[keys[a]] for a in "czyx"}
        rows, cols = (k if isinstance(k, slice) else slice(int(index[a]), int(index[a]) + 1)
                      for a, k in (("y", keys["y"]), ("x", keys["x"])))
        chans = [self._sel[c] for c in index["c"].ravel().tolist()]
        planes = index["z"].ravel().tolist()
        out = np.empty((len(chans), len(planes), index["y"].size, index["x"].size), self.dtype)
        for i, k in enumerate(planes):
            out[:, i] = np.moveaxis(self._image(k)[rows, cols][:, :, chans], 2, 0)
        return out.reshape(tuple(n for a in self.axes for n in index[a].shape))

    def _image(self, k: int) -> np.ndarray:
        """The image of file k decoded whole, (height, width, samples), checked against the first file's."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        data, layout = _image_file(self._io, url)
        if layout[:4] != self._layout[:4]:
            raise ValueError(f"{url}: the image in imageData is {_says(layout)}, and the first file's "
                             f"({self._urls[0]}) is {_says(self._layout)}; all files of one array must agree, bind "
                             "the others as another array")
        img = _decode(data, layout, f"{url}: the image in imageData")
        self._last = (k, img)
        return img


def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: the order labelme-json-polygons-rectangles-i545
    gives the same files, so an image plane and a label plane of one glob are one file."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by stem; other urls
    pass through, in binding order."""
    out = [u for url in urls for u in sorted(io.expand(url), key=_stem_key)]
    if not out:
        raise ValueError("the urls match no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    samples = src.params.get("samples")
    if samples is not None and (not isinstance(samples, str) or not samples or len(set(samples)) != len(samples)
                                or not set(samples) <= set(SAMPLES)):
        raise ValueError(f"params.samples must be distinct letters of {SAMPLES!r} such as 'g' or 'rg' (the samples "
                         f"of a colour image that become the c axis, in that order), got {samples!r}")
    return _Planes(io, _expand(src.urls, io), samples)
