"""The class of each picture, from the name of a folder above it, as a label on the canvas planes of
png-rgba-palette-zip-canvas-glob-i1041: plane k holds the class id of picture k on the pixels picture k occupies,
and 0 around them (zyx, uint8).

Such a dataset is a zip of PNG crops, one per object and of very different sizes, whose only annotation is the
folder a crop lies in (Zenodo 24691935: `lung_cancer_data/<split>/<subtype>/*.png`,
`livedead_data/<split>/<subtype>/<Live|Dead>/*.png`). The raw's snippet reads one picture per z plane, unchanged in
the centre of a canvas (height, width) with fill around it, and divides the files of one glob into arrays with
tight canvases by their length in bytes. This snippet presents the class on those planes: the same members
(`params.glob` over each zip's member names, sorted by name as strings within a zip, the zips in url order), kept
by the same params (`min_bytes`, `max_bytes`, `count`), and the rectangle picture k occupies on `params.canvas`,
rows (H - h) // 2 to + h and columns (W - w) // 2 to + w, filled with the id `params.classes` gives the name of the
folder `params.folder` above the picture (1, the folder that holds it, unless given). The fill is 0: it is no
picture, so it has no class.

`open_array` reads each zip's directory and no file, as the raw's snippet does. A read takes the height and width
of the pictures of its planes from their PNG headers (the first bytes of each member, in the 1 MiB block of the zip
that the raw's read of the same plane takes); no pixel is decoded. Only a binding without `canvas` measures every
file of the array, and its error states what a canvas is chosen from.
"""
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

RAW = "png-rgba-palette-zip-canvas-glob-i1041"     # the snippet that reads the pictures on the same planes
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 24               # signature, IHDR length and tag, width, height
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
INFLATE = 1024              # bytes of a deflated member that are inflated for its first PNG_HEAD bytes
GAP = 1 << 20               # headers closer together in the zip than io's 1 MiB blocks are read in one request ...
RUN = 32 << 20              # ... of at most this many bytes
LADDER = 100_000            # the lengths an error divides the files at are this, doubled and halved (as the raw's)
MAX_ID = 255                # ids are uint8, and 0 is the fill
LISTED = 20                 # folders or folder names an error lists
LEVELS = 6                  # folders above a picture an error lists the names of
CUT = 60                    # characters of a name shown in an error

Size = tuple[int, int]      # height, width


def _show(text: str) -> str:
    """`text` as an error shows it: quoted, and cut when it is long (a zip's names are untrusted and may be)."""
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _files(n: int) -> str:
    return f"{n} file{'s'[:n != 1]}"


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _png_size(png: bytes, name: str) -> Size:
    """(height, width) from the first PNG_HEAD bytes of a file. Its bit depth and colour type are the raw's
    snippet's to judge."""
    if len(png) < PNG_HEAD or png[:8] != PNG_MAGIC or png[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (it starts {png[:8]!r}); params.glob must match the pictures only, "
                         f"as the glob of the paired raw ({RAW}) does")
    w, h = struct.unpack(">II", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    return h, w


class _Zip:
    """One zip: read by range where `io.open` can (a plain URL, a stored member of an outer zip), else staged whole
    (a deflated member of an outer zip, a server without Range). A zip in the raw cache is a local file either way."""

    def __init__(self, url: str, io: IO) -> None:
        try:
            try:
                self.f: BinaryIO = io.open(url)
            except NeedsFetch:
                self.f = open(io.fetch(url), "rb")
            self.infos = [i for i in ZipFile(self.f).infolist() if not i.is_dir()]
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); each url names a zip that holds the pictures, as the "
                             f"paired raw ({RAW}) is bound with it") from e
        self.url = url
        self.length = self.f.seek(0, 2)
        try:                    # a local file is read a header at a time; by range any read costs its 1 MiB blocks
            self.f.fileno()
            self.gap = 0
        except (OSError, AttributeError):
            self.gap = GAP

    def name(self, info: ZipInfo) -> str:
        return f"{self.url}::{info.filename}"

    def _bytes(self, start: int, end: int) -> bytes:
        self.f.seek(start)
        return self.f.read(end - start)

    def _span(self, info: ZipInfo) -> tuple[int, int]:
        """The bytes of the zip that hold the member's local header and the start of its data, in all likelihood
        (the local header's extra field may be longer than the directory's): where the raw's snippet starts its
        read of the same member, so the two share the block io has cached."""
        start = info.header_offset
        return start, min(self.length, start + 30 + len(info.filename.encode()) + len(info.extra) + SLACK + INFLATE)

    def sizes(self, infos: list[ZipInfo]) -> list[Size]:
        """(height, width) of each member, from its PNG header, in the order given; nothing is decoded. By range,
        members that lie within 1 MiB of each other in the zip are read in one run of at most RUN bytes: io fetches
        whole 1 MiB blocks anyway, and a run is a few requests where a read per header is one each."""
        order = sorted(range(len(infos)), key=lambda k: infos[k].header_offset)
        sizes: dict[int, Size] = {}
        i = 0
        while i < len(order):
            start, end = self._span(infos[order[i]])
            j = i + 1
            while j < len(order):
                s, e = self._span(infos[order[j]])
                if s - end > self.gap or e - start > RUN:
                    break
                end, j = max(end, e), j + 1
            buf = self._bytes(start, end)
            for k in order[i:j]:
                sizes[k] = self._size(infos[k], buf, infos[k].header_offset - start)
            i = j
        return [sizes[k] for k in range(len(infos))]

    def _size(self, info: ZipInfo, buf: bytes, at: int) -> Size:
        """(height, width) of one member, whose local header is at `buf[at:]`."""
        name = self.name(info)
        if info.flag_bits & 1:
            raise ValueError(f"{name} is encrypted")
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{name}: zip compression method {info.compress_type}; this snippet reads stored and "
                             "deflated members")
        local = buf[at:at + 30]
        if len(local) < 30 or local[:4] != b"PK\x03\x04":
            raise ValueError(f"{name}: no local header at offset {info.header_offset} of the zip")
        name_len, extra_len = struct.unpack("<2H", local[26:30])
        data, want = at + 30 + name_len + extra_len, min(PNG_HEAD, info.file_size)
        png = self._inflate(info, buf[data:data + min(info.compress_size, INFLATE)])
        if len(png) < want:     # a longer local header, or a deflate stream that needs more input: the member's data
            begin = info.header_offset + 30 + name_len + extra_len
            png = self._inflate(info, self._bytes(begin, begin + info.compress_size))
            if len(png) < want:
                raise ValueError(f"{name}: its data in the zip ({info.compress_size} bytes) does not give the first "
                                 f"{want} bytes of the file; the member is broken")
        return _png_size(png, name)

    @staticmethod
    def _inflate(info: ZipInfo, raw: bytes) -> bytes:
        """The first PNG_HEAD bytes of the member whose data starts with `raw`, or fewer when `raw` does not give
        them."""
        if info.compress_type == ZIP_STORED:
            return raw[:PNG_HEAD]
        try:
            return zlib.decompressobj(-15).decompress(raw, PNG_HEAD)
        except zlib.error:
            return b""


class Picture(NamedTuple):
    zip: _Zip
    info: ZipInfo

    @property
    def name(self) -> str:
        return self.zip.name(self.info)

    @property
    def folders(self) -> list[str]:
        """The names of the folders above the picture, the one that holds it first."""
        return self.info.filename.split("/")[-2::-1]

    @property
    def sidecar(self) -> bool:
        """Whether the member is what macOS adds to a zip beside the files: no picture, whatever its name ends in."""
        parts = self.info.filename.split("/")
        return parts[-1].startswith("._") or parts[-1] == ".DS_Store" or "__MACOSX" in parts[:-1]


class _ClassPlanes:
    """zyx uint8, one plane per picture: the class id of picture k on the pixels picture k occupies in the centre
    of its plane, 0 on the rest."""
    axes = "zyx"                # z is there for one picture too
    dtype = np.dtype("uint8")
    access = "plane"            # a read costs the header of each plane's file, whatever y/x region is asked for
    voxel_size_nm = None        # a class has none, and the raw's snippet states none

    def __init__(self, pictures: list[Picture], ids: np.ndarray, canvas: Size) -> None:
        self._pictures, self._ids, self._canvas = pictures, ids, canvas
        self.shape = (len(pictures), *canvas)
        self._sizes: dict[int, Size] = {}       # plane -> (height, width) of its picture, once its header was read

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        H, W = self._canvas
        ks, ys, xs = np.arange(self.shape[0])[z], np.arange(H)[y], np.arange(W)[x]     # IndexError as numpy's
        k, rows, cols = np.atleast_1d(ks), np.atleast_1d(ys), np.atleast_1d(xs)
        h, w = self._measured(k)
        top, left = ((H - h) // 2)[:, None], ((W - w) // 2)[:, None]    # where the raw's snippet puts the picture
        on_y = (rows[None, :] >= top) & (rows[None, :] < top + h[:, None])      # (planes, rows)
        on_x = (cols[None, :] >= left) & (cols[None, :] < left + w[:, None])    # (planes, columns)
        out = (on_y[:, :, None] & on_x[:, None, :]) * self._ids[k][:, None, None]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in (ks, ys, xs))]

    def _measured(self, planes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """The heights and the widths of the pictures of `planes`; the headers not read before are read now, those
        of one zip together."""
        wanted = [int(k) for k in planes]
        by_zip: dict[int, list[int]] = {}
        for k in sorted(set(wanted) - self._sizes.keys()):
            by_zip.setdefault(id(self._pictures[k].zip), []).append(k)
        for group in by_zip.values():
            sizes = self._pictures[group[0]].zip.sizes([self._pictures[k].info for k in group])
            self._sizes.update(zip(group, sizes))
        H, W = self._canvas
        for k in wanted:        # as the raw's snippet: a picture too large raises when its plane is read
            h, w = self._sizes[k]
            if h > H or w > W:
                raise ValueError(f"{self._pictures[k].name} is {h}x{w} (height x width) and does not fit "
                                 f"params.canvas {H}x{W}; nothing is cropped. The canvas is the one the paired raw "
                                 f"({RAW}) is bound with; bound without canvas once, this snippet states the sizes "
                                 "of the array's files and the canvas that holds them")
        return (np.array([self._sizes[k][0] for k in wanted], dtype=np.int64),
                np.array([self._sizes[k][1] for k in wanted], dtype=np.int64))


def _holds(z: _Zip) -> str:
    """What a glob is written from: the zip's folders, with the number of files of each extension and a first file."""
    folders: dict[str, tuple[Counter[str], str]] = {}
    for info in z.infos:
        folder, _, base = info.filename.rpartition("/")
        ext = base.rpartition(".")[2].lower() if "." in base else "(no extension)"
        folders.setdefault(folder, (Counter(), info.filename))[0][ext] += 1
    said = [f"{_show(folder + '/') if folder else '(top level)'}: "
            + ", ".join(f"{n} .{e}" for e, n in sorted(counts.items())) + f", e.g. {_show(first)}"
            for folder, (counts, first) in sorted(folders.items())[:LISTED]]
    more = f" and {len(folders) - LISTED} more folders" if len(folders) > LISTED else ""
    return (f"{z.url} holds {_files(len(z.infos))} in {len(folders)} folder{'s'[:len(folders) != 1]}: "
            f"{'; '.join(said)}{more}")


def _levels(found: list[Picture], kept: list[Picture]) -> str:
    """What `folder` and `classes` are chosen from: the names of the folders above the files the glob matches, level
    by level, each with the number of its files (and, where min_bytes or max_bytes leave files out, of those in
    this array)."""
    kept_names = {id(p.info) for p in kept}
    said = []
    for level in range(1, min(LEVELS, max(len(p.folders) for p in found)) + 1):
        every: Counter[str] = Counter()
        here: Counter[str] = Counter()
        none = 0
        for p in found:
            folders = p.folders
            if level > len(folders) or not folders[level - 1]:
                none += 1
                continue
            every[folders[level - 1]] += 1
            here[folders[level - 1]] += id(p.info) in kept_names
        names = [f"{_show(n)} (x{every[n]}" + (f", x{here[n]} in this array)" if len(kept) != len(found) else ")")
                 for n in sorted(every)]
        rest = f" and {len(names) - LISTED} more names" if len(names) > LISTED else ""
        bare = f"; {_files(none)} with no such folder" if none else ""
        what = "the folder that holds a picture" if level == 1 else f"the folder that holds folder {level - 1}"
        said.append(f"folder {level} ({what}): {', '.join(names[:LISTED])}{rest}{bare}")
    if not said:
        return f"the {_files(len(found))} that params.glob matches lie in no folder"
    return (f"The {_files(len(found))} that params.glob matches lie in, with the number of files of each name: "
            + "; ".join(said))


def _ids(classes: object, level: int, found: list[Picture], kept: list[Picture]) -> np.ndarray:
    """The class id of each picture of the array: what `classes` (folder name -> id) gives the name of the folder
    `level` above it. Refused: a mapping that is none of names to ids from 1 to MAX_ID, a file with no folder at
    that level, and a mapping that leaves out a name that a file the glob matches has (in this array or, where
    the files are divided by length, in another: the arrays of one glob then share one mapping)."""
    bare = [p for p in found if level > len(p.folders) or not p.folders[level - 1]]
    if bare:
        raise ValueError(f"params.folder is {level}, but {_files(len(bare))} that params.glob matches have no folder "
                         f"{level} above them, e.g. {bare[0].name}; a picture's class is the name of that folder (1: "
                         f"the folder that holds it, 2: the folder that holds that one, ...). {_levels(found, kept)}")
    asked = (f"params.classes is needed: a mapping of each name of folder {level} above the pictures (params.folder, "
             f"1 unless given) to its class id, a whole number from 1 to {MAX_ID} (0 is the fill around a picture), "
             "e.g. {Dead: 1, Live: 2}; quote a name that YAML would read as a number or as true or false")
    if not isinstance(classes, dict) or not classes:
        raise ValueError(f"{asked} (got {classes!r}). {_levels(found, kept)}")
    ids: dict[str, int] = {}
    for name, number in classes.items():
        if not isinstance(name, (str, int)) or isinstance(name, bool) or not _whole(number, 1) or number > MAX_ID:
            raise ValueError(f"params.classes: {name!r}: {number!r} is not a folder name with an id from 1 to "
                             f"{MAX_ID}. {asked}. {_levels(found, kept)}")
        if str(name) in ids:
            raise ValueError(f"params.classes names {str(name)!r} twice (as text and as a number)")
        ids[str(name)] = number
    counts = Counter(p.folders[level - 1] for p in found)
    unnamed = [f"{_show(n)} (x{counts[n]})" for n in sorted(counts) if n not in ids]
    if unnamed:
        rest = f" and {len(unnamed) - LISTED} more" if len(unnamed) > LISTED else ""
        raise ValueError(f"params.classes {ids} leaves out {len(unnamed)} of the names of folder {level} above the "
                         f"files that params.glob matches: {', '.join(unnamed[:LISTED])}{rest}. A picture whose "
                         "folder has no id would have no class; name every one (also a name only the files of "
                         "another array of the same glob have, so that the arrays share one mapping; a name no "
                         f"file has is allowed and keeps its id). {_levels(found, kept)}")
    return np.array([ids[p.folders[level - 1]] for p in kept], dtype=np.uint8)


def _spread(values: list[int]) -> str:
    v = sorted(values)
    at = [v[max(0, -(-len(v) * q // 100) - 1)] for q in (50, 90, 99)]
    return f"{v[0]} to {v[-1]} (half up to {at[0]}, 90% up to {at[1]}, 99% up to {at[2]})"


def _fill_share(sizes: list[Size], canvas: Size) -> int:
    return round(100 * (1 - sum(h * w for h, w in sizes) / (canvas[0] * canvas[1] * len(sizes))))


def _canvases(pictures: list[Picture], chosen: str) -> str:
    """What a canvas is chosen from, as the raw's snippet states it and from the same headers: the canvas that
    holds every file and its share of fill, the spread of the heights and widths, and the same canvas for the files
    of each length class."""
    sizes: list[Size] = []
    k = 0
    while k < len(pictures):    # the files of one zip follow each other
        n = k
        while n < len(pictures) and pictures[n].zip is pictures[k].zip:
            n += 1
        sizes += pictures[k].zip.sizes([p.info for p in pictures[k:n]])
        k = n
    canvas = (max(h for h, _ in sizes), max(w for _, w in sizes))
    tall = max(range(len(sizes)), key=lambda k: sizes[k][0])
    wide = max(range(len(sizes)), key=lambda k: sizes[k][1])
    lengths = [p.info.file_size for p in pictures]
    edge = LADDER
    while edge > max(1, min(lengths)):
        edge //= 2
    classes = []
    while edge <= max(lengths):
        inside = [s for s, n in zip(sizes, lengths) if edge <= n < 2 * edge]
        if inside:
            box = (max(h for h, _ in inside), max(w for _, w in inside))
            classes.append(f"{edge} to under {2 * edge} bytes: {_files(len(inside))}, canvas [{box[0]}, {box[1]}], "
                           f"{_fill_share(inside, box)}% fill")
        edge *= 2
    return (f"canvas: [{canvas[0]}, {canvas[1]}] is the smallest that holds the {_files(len(sizes))} {chosen}, and "
            f"{_fill_share(sizes, canvas)}% of such an array would be fill; heights "
            f"{_spread([h for h, _ in sizes])}, widths {_spread([w for _, w in sizes])}; the tallest is "
            f"{_show(pictures[tall].info.filename)} ({sizes[tall][0]}x{sizes[tall][1]}), the widest "
            f"{_show(pictures[wide].info.filename)} ({sizes[wide][0]}x{sizes[wide][1]}). A label takes the canvas, "
            f"min_bytes, max_bytes and count of the raw it pairs with ({RAW}), which divides the files of one glob "
            "into arrays with tighter canvases by the length of a file in bytes. By length: " + "; ".join(classes))


def _sidecars(found: list[Picture], glob: str) -> str:
    """What to do about a glob that matches macOS sidecars: the same glob with the file name's first character
    said not to be a dot, where that leaves out the sidecars and nothing else."""
    odd = [p for p in found if p.sidecar]
    head, slash, last = glob.rpartition("/")
    tighter = f"{head}{slash}[!.]{last}"
    still = [p for p in found if fnmatchcase(p.info.filename, tighter)]
    if last[:1] in ("*", "?") and len(still) == len(found) - len(odd) and not any(p.sidecar for p in still):
        advice = (f"params.glob {tighter!r} (a file name that does not start with a dot) matches the other "
                  f"{_files(len(still))} and none of these")
    else:
        advice = ("anchor params.glob at the pictures' top folder, and where sidecars lie beside the pictures write "
                  "the file name as '[!.]*.png': a name that does not start with a dot")
    return (f"params.glob {glob!r} matches {_files(len(odd))} that macOS added to the zip and that are no pictures "
            f"(names that start '._', '.DS_Store', members under '__MACOSX/'), e.g. {odd[0].name}: the paired raw "
            f"({RAW}) raises when it reads one. Bind the raw and this label with a glob that leaves them out: "
            f"{advice}")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, low, high = (p.get(k) for k in ("glob", "canvas", "min_bytes", "max_bytes"))
    count, level = p.get("count"), p.get("folder", 1)
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    for key, value in (("min_bytes", low), ("max_bytes", high)):
        if value is not None and not _whole(value, 0):
            raise ValueError(f"params.{key} must be a whole number of bytes, got {value!r}")
    if low is not None and high is not None and low >= high:
        raise ValueError(f"params.min_bytes {low} must be under params.max_bytes {high}: a file is in the array when "
                         "min_bytes <= its length < max_bytes")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    if not _whole(level, 1):
        raise ValueError(f"params.folder must be a whole number from 1 (1: a picture's class is the name of the "
                         f"folder that holds it, 2: of the folder that holds that one, ...), got {level!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls must name each zip once")
    found: list[Picture] = []
    for url in src.urls:
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names the zip that holds the pictures; the pattern for the pictures "
                             "inside it goes in params.glob")
        z = _Zip(url, io)
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed: the glob the paired raw ({RAW}) is bound with, a pattern over "
                             f"member names such as 'data/*/*/*.png' (`*` also crosses `/`), got {glob!r}. "
                             f"{_holds(z)}")
        matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member matches params.glob {glob!r}. {_holds(z)}")
        found += [Picture(z, i) for i in matched]
    if any(picture.sidecar for picture in found):
        raise ValueError(_sidecars(found, glob))
    pictures, chosen = found, f"that params.glob {glob!r} matches"
    if low is not None or high is not None:
        pictures = [picture for picture in found if (low is None or picture.info.file_size >= low)
                    and (high is None or picture.info.file_size < high)]
        within = (f"of {low or 0} bytes or more" if high is None else f"of {low or 0} to under {high} bytes")
        if not pictures:
            raise ValueError(f"no file {chosen} is {within}: the {_files(len(found))} are of "
                             f"{_spread([picture.info.file_size for picture in found])} bytes")
        chosen += f" and that are {within}"
    ids = _ids(p.get("classes"), level, found, pictures)
    if count is not None and count != len(pictures):
        raise ValueError(f"params.count is {count}, but the array has {_files(len(pictures))}: the ones {chosen}")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: [height, width] of every plane, the canvas the paired raw "
                         f"({RAW}) is bound with. {_canvases(pictures, chosen)}")
    return _ClassPlanes(pictures, ids, (canvas[0], canvas[1]))
