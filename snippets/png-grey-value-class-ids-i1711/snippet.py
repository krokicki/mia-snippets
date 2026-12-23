"""One greyscale PNG whose stored grey values are classes, read as a `yx` label of class ids.

A semantic map saved as a grey picture stores one grey value per class, and may store a real class as 0 (black),
which a label reader that returns the stored values presents as unlabelled. `params.class_ids` maps each stored
value to the class id the array presents for it: 0 included, several stored values to one id where they are one
class. `open_array` reads the file's first 33 bytes (the IHDR chunk: size, bit depth, colour type), so files of
different sizes are bound one entry each; `read` gets and decodes the whole file, counts its stored values and
raises on one the map does not list, naming every value the file holds with its pixel count.
"""
import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PARAM = "class_ids"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                 # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # PNG colour types
DEPTHS = (8, 16)            # bits per sample of the grey files read: the decoder returns their stored values
TOP_ID = 255                # the largest class id: the array is uint8
SHOWN = 24                  # values an error names; a file with more is no class map, and the rest are counted
KEEP = 2                    # mapped files kept: the two label maps of one image, whatever the number of arrays

# the last KEEP files read, shared by every array of the job: (io, url, the map, the ids)
_mapped: list[tuple[IO, str, tuple[tuple[int, int], ...], np.ndarray]] = []


def _whole(v: object) -> int | None:
    """`v` as a whole number when it is one: an int, or a string of digits (a mapping's keys after JSON)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def _class_ids(given: object, top: int, url: str) -> dict[int, int]:
    """The binding's map as {stored value: class id}, checked against what a file of this bit depth can store."""
    form = (f"params.{PARAM} must be a mapping from each grey value the file stores (0..{top}) to the class id "
            f"read for it (0..{TOP_ID}, 0 = unlabelled), e.g. {{0: 1, 128: 2, 255: 3}}")
    if not isinstance(given, dict):
        raise ValueError(f"{url}: {form}; got {given!r}")
    ids: dict[int, int] = {}
    for key, value in given.items():
        stored, class_id = _whole(key), _whole(value)
        if stored is None or not 0 <= stored <= top:
            raise ValueError(f"{url}: {form}; the stored value {key!r} is not a whole number in 0..{top}")
        if class_id is None or not 0 <= class_id <= TOP_ID:
            raise ValueError(f"{url}: {form}; the class id {value!r} given for the stored value {stored} is not a "
                             f"whole number in 0..{TOP_ID}")
        if stored in ids:
            raise ValueError(f"{url}: {form}; the stored value {stored} is listed twice")
        ids[stored] = class_id
    return ids


def _listed(counts: np.ndarray, values: np.ndarray) -> str:
    """`values` with their pixel counts, most pixels first, at most SHOWN of them."""
    order = sorted((int(v) for v in values), key=lambda v: (-int(counts[v]), v))
    text = ", ".join(f"{v} ({int(counts[v])} px)" for v in order[:SHOWN])
    return text + (f" and {len(order) - SHOWN} more values" if len(order) > SHOWN else "")


class _ClassMap:
    def __init__(self, io: IO, url: str, given: object):
        self._io, self._url = io, url
        head = self._header()
        if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
            raise ValueError(f"{url}: not a PNG file: its first bytes are {head[:8]!r}")
        width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        depth, colour = head[24], head[25]
        if colour != 0 or depth not in DEPTHS or not width or not height:
            raise ValueError(f"{url}: a {depth} bit {KINDS.get(colour, 'unknown')} PNG (colour type {colour}), "
                             f"{width} x {height}; this snippet reads 8 and 16 bit grey PNGs (colour type 0) "
                             "only, whose stored grey values it maps to class ids")
        self._file_dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self._top = (1 << depth) - 1
        self.axes = "yx"
        self.shape = (height, width)
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a pHYs chunk is a print density more often than a pixel size
        self.access = "file"            # one deflate stream: any region costs fetching and decoding the file
        if given is None or given == {}:
            counts = self._counts(self._stored())
            raise ValueError(
                f"{url}: params.{PARAM} is needed: a mapping from each grey value the file stores to the class "
                f"id read for it (0 = unlabelled; several values may share an id). This {depth} bit grey PNG "
                f"({width} x {height}) stores the values {_listed(counts, np.flatnonzero(counts))}. What each "
                "value means is in the record's classes, not in the file")
        self._ids = _class_ids(given, self._top, url)
        self._key = tuple(sorted(self._ids.items()))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes)
        return np.array(self._image()[idx])         # a copy: the caller may write to it, the kept map stays

    def _header(self) -> bytes:
        """The first HEADER bytes of the file, without the rest of it where the server reads by range."""
        try:
            with self._io.open(self._url) as fh:
                return fh.read(HEADER)
        except NeedsFetch:              # a file that ranges cannot read: staged whole
            with open(self._io.fetch(self._url), "rb") as fh:
                return fh.read(HEADER)

    def _bytes(self) -> bytes:
        """The whole file as it is stored."""
        try:
            with self._io.open(self._url) as fh:
                return fh.read()
        except NeedsFetch:
            return self._io.fetch(self._url).read_bytes()

    def _stored(self) -> np.ndarray:
        """The decoded file, (Y, X) of its stored grey values."""
        a = np.asarray(imagecodecs.png_decode(self._bytes()))
        if a.shape != self.shape or a.dtype != self._file_dtype:
            raise ValueError(f"{self._url}: decoded as {a.dtype} {a.shape}, its header says {self._file_dtype} "
                             f"{self.shape}; a tRNS chunk (transparency the decoder turns into an alpha sample) "
                             "does that, and this snippet does not read such a file")
        return a

    def _counts(self, stored: np.ndarray) -> np.ndarray:
        """Pixels per stored value, for every value a file of this bit depth can hold."""
        return np.bincount(stored.reshape(-1), minlength=self._top + 1)

    def _image(self) -> np.ndarray:
        """The file as class ids, (Y, X) uint8; raises on a stored value the map does not list."""
        for io, url, key, ids in _mapped:
            if io is self._io and url == self._url and key == self._key:
                return ids
        stored = self._stored()
        counts = self._counts(stored)
        lut = np.zeros(self._top + 1, dtype=np.uint8)
        known = np.zeros(self._top + 1, dtype=bool)
        for value, class_id in self._ids.items():
            lut[value], known[value] = class_id, True
        unlisted = np.flatnonzero((counts > 0) & ~known)
        if unlisted.size:
            raise ValueError(
                f"{self._url}: {unlisted.size} stored value(s) that params.{PARAM} does not list, on "
                f"{int(counts[unlisted].sum())} of {stored.size} pixels: {_listed(counts, unlisted)}. The file "
                f"stores the values {_listed(counts, np.flatnonzero(counts))}; {PARAM} lists "
                f"{', '.join(str(v) for v in sorted(self._ids))}. Add each to {PARAM} with the class id it "
                "stands for (0 = unlabelled); nothing is thresholded or rounded to a listed value")
        ids = lut[stored]
        _mapped.append((self._io, self._url, self._key, ids))
        del _mapped[:-KEEP]
        return ids


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"the urls name {len(src.urls)} files; this snippet reads one PNG per array, so bind each "
                         "map as its own label entry (maps of different sizes cannot share an array)")
    return _ClassMap(io, src.urls[0], src.params.get(PARAM))
