"""One time-lapse TIFF from a zip member or a plain URL, presented whole as one array with a `t` axis: every
page a frame (tyx), or a plane or a channel of a frame (tzyx, tcyx, tzcyx).

Which pages are which frames is taken from what the file says, in this order:

1. `params.axes`, when the binding sets it;
2. the OME-XML in the first page's ImageDescription (an OME-TIFF): SizeT, SizeZ, SizeC, DimensionOrder and the
   TiffData blocks, read here and not by tifffile, so that a file of a multi-file OME-TIFF set is read for the
   planes it holds itself (one channel of two, the other channel's file not in the archive);
3. the ImageJ header (frames, slices, channels), except that a stack whose header counts its pages as slices
   only, and whose Info tag keeps the OME-XML of the file it was made from with SizeZ=1 and SizeT equal to the
   number of pages (and the same SizeY and SizeX), is the time series that OME-XML says it is;
4. any other axes tifffile names (a `T` in a shaped or other TIFF).

A file that states no time axis longer than one frame is refused with what it does state. Frame i is the page
(or pages) the file gives time index i: the page order of an ImageJ stack, FirstT of an OME-TIFF.

Of an uncompressed page only the rows a read asks for are read from the file, of a page compressed in strips
only the strips that hold those rows are decoded, and no page of another frame is read."""
from __future__ import annotations

import operator
import re
import xml.etree.ElementTree as ET

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-time-series-zip-member-i1200"
LETTER = {"T": "t", "Z": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}       # tifffile letter -> tczyx; I, Q: unnamed
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
OME = re.compile(r"<(?:\w+:)?OME\b.*</(?:\w+:)?OME\s*>", re.S)      # the OME element, without a prolog or DOCTYPE


def _tag(e: ET.Element) -> str:
    return e.tag.rsplit("}", 1)[-1]


class _Ome:
    """What an OME-XML document says of its first Image: sizes, plane order, pixel sizes and where the planes
    are (TiffData). `where` names the tag it was found in."""

    def __init__(self, text: str, where: str):
        root = ET.fromstring(text)
        images = [e for e in root.iter() if _tag(e) == "Image"]
        px = next(e for e in images[0].iter() if _tag(e) == "Pixels")
        self.where, self.uuid, self.images = where, root.get("UUID"), len(images)
        self.size = {a: int(px.get(f"Size{a}", 1)) for a in "XYZCT"}
        self.order = px.get("DimensionOrder", "XYZCT")
        if sorted(self.order) != sorted("XYZCT") or self.order[:2] != "XY" or min(self.size.values()) < 1:
            raise ValueError(f"DimensionOrder {self.order!r}, sizes {self.size}")
        self.samples = max([int(e.get("SamplesPerPixel", 1)) for e in px if _tag(e) == "Channel"] or [1])
        self.nm: dict[str, float] = {}
        for a in "zyx":         # micrometres unless the schema's unit attribute says otherwise
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v is not None and unit in NM and float(v) > 0:
                self.nm[a] = float(v) * NM[unit]
        self.blocks: list[dict] = []
        for e in (e for e in px if _tag(e) == "TiffData"):
            uuid = next((u for u in e if _tag(u) == "UUID"), None)
            self.blocks.append({
                "ifd": None if e.get("IFD") is None else int(e.get("IFD")),
                "count": None if e.get("PlaneCount") is None else int(e.get("PlaneCount")),
                "first": {a: int(e.get(f"First{a}", 0)) for a in "TZC"},
                "uuid": None if uuid is None else (uuid.text or "").strip(),
                "name": None if uuid is None else uuid.get("FileName")})

    def says(self) -> str:
        sizes = " ".join(f"Size{a}={self.size[a]}" for a in "TZCYX")
        return f"OME-XML in {self.where}: {sizes} DimensionOrder={self.order}"


def _ome(tif: tifffile.TiffFile) -> tuple[_Ome | None, str]:
    """(the file's OME-XML, what to say of it): from the first page's ImageDescription, or from the Info tag of
    an ImageJ file, where ImageJ keeps the description of the file a stack was opened from."""
    first = tif.pages.first
    for where, text in (("the first page's ImageDescription", first.description),
                        ("the ImageJ Info tag", (tif.imagej_metadata or {}).get("Info"))):
        found = OME.search(text) if isinstance(text, str) else None
        if found is None:
            continue
        try:
            ome = _Ome(found.group(0), where)
        except (ET.ParseError, ValueError, TypeError, StopIteration, IndexError) as e:
            return None, f"OME-XML in {where} that cannot be read ({type(e).__name__}: {str(e)[:120]})"
        return ome, ome.says()
    return None, "no OME-XML"


def _rows_of(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those rows."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
        stop = idx.stop - lo
        return lo, hi, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


class _Series:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None):
        self.tif, self.access, self._url = tif, access, url
        s = tif.series[0]
        self._pages = s.pages
        self._page_shape = tuple(int(v) for v in s.keyframe.shape)
        ndim = len(self._page_shape)
        if not self._page_shape or tuple(s.shape[len(s.shape) - ndim:]) != self._page_shape:
            raise ValueError(f"{url}: series shape {tuple(s.shape)} does not end in its page shape "
                             f"{self._page_shape}")
        self._native = np.dtype(s.dtype).newbyteorder("=")              # as tifffile decodes a page
        self._disk = np.dtype(s.dtype).newbyteorder(tif.byteorder)      # as an uncompressed page lies in the file
        self.dtype = self._native
        ome, ome_says = _ome(tif)
        header = {k: v for k, v in (tif.imagej_metadata or {}).items()
                  if k in ("images", "channels", "slices", "frames", "hyperstack")}
        self._has = (f"tifffile axes {s.axes!r} {tuple(s.shape)}, {self._native.name}; "
                     + (f"ImageJ header {' '.join(f'{k}={v}' for k, v in header.items())}" if tif.is_imagej
                        else "no ImageJ header") + f"; {ome_says}")
        # the pages as tifffile lays them out without OME-XML: the axes that index pages, those longer than 1
        outer = [(a, int(n)) for a, n in zip(s.axes[:len(s.shape) - ndim], s.shape) if n > 1]
        plain = np.arange(int(np.prod([n for _, n in outer]))).reshape([n for _, n in outer])
        plain_shape = plain.shape + self._page_shape
        page_letters = "".join(LETTER.get(a, "?") for a in s.axes[len(s.shape) - ndim:])
        if axes is not None:
            if not isinstance(axes, str) or not set(axes) <= set("tczyx") or len(set(axes)) != len(axes) \
                    or not {"y", "x"} <= set(axes):
                raise ValueError(f"{url}: params.axes {axes!r} must be distinct letters from 'tczyx' with y and x; "
                                 f"the file has {self._has}")
            if len(axes) != len(plain_shape):
                raise ValueError(f"{url}: params.axes {axes!r} has {len(axes)} letters for the {len(plain_shape)} "
                                 f"axes {plain_shape} of the file ({self._has})")
            if "t" not in axes[:plain.ndim]:
                raise ValueError(f"{url}: params.axes {axes!r} names no axis of pages as t, and {NAME} presents a "
                                 f"time series; the file has {self._has}, and its pages lie along "
                                 f"{plain.shape or 'no axis'}")
            self._grid, self.axes, self.axes_from = plain, axes, "params.axes"
        else:
            if ome is not None and not tif.is_imagej and ome.where.startswith("the first page"):
                self._grid, letters = self._ome_grid(ome, len(self._pages), len(tif.pages))
                self.axes_from = "the OME-XML's TiffData, DimensionOrder and sizes"
            else:
                self._grid, letters = plain, "".join(LETTER.get(a, "?") for a, _ in outer)
                self.axes_from = "the ImageJ header" if tif.is_imagej else "tifffile's series axes"
                yx = tuple(n for a, n in zip(page_letters, self._page_shape) if a in "yx")
                if (tif.is_imagej and ome is not None and [a for a, _ in outer] == ["Z"] and ome.size["Z"] == 1
                        and ome.size["T"] == outer[0][1] and (ome.size["Y"], ome.size["X"]) == yx):
                    letters = "t"       # ImageJ counts the pages of a plain stack as slices; the OME-XML says frames
                    self.axes_from = ("the OME-XML kept in the ImageJ Info tag (SizeZ=1, SizeT = the number of "
                                      "pages), over the ImageJ header's slices")
            self.axes = letters + page_letters
            if "?" in self.axes or len(set(self.axes)) != len(self.axes) or "t" not in letters:
                why = ("states no time axis longer than one frame" if "?" not in self.axes and "t" not in letters
                       else "has axes that do not map to tczyx (T -> t, Z -> z, C/S -> c, Y, X)")
                raise ValueError(
                    f"{url}: the file {why}: {self._has}. {NAME} presents a time series. If the record says its "
                    f"pages are frames, set params.axes, one letter of tczyx for each of the {len(plain_shape)} "
                    f"axes {plain_shape} (e.g. {self._example(plain.ndim, page_letters)!r}, with a reason in the "
                    "binding); a file without time is another snippet's")
        self.shape = tuple(int(n) for n in self._grid.shape) + self._page_shape
        key = s.keyframe
        self._final = bool(key.is_final and not key.is_tiled)   # uncompressed, stored as read; byte order aside
        self._slab = int(np.prod(self._page_shape[1:])) * self._disk.itemsize    # bytes of one row of a page
        self._start: int | None = None      # where the first page begins when the file has one IFD for all pages
        if s.is_truncated:                  # an ImageJ stack over 4 GB: the pages follow each other without IFDs
            n, size = int(plain.size), tif.filehandle.size
            start = s.dataoffset
            if start is None or not self._final or start + n * self._page_shape[0] * self._slab > size:
                raise ValueError(f"{url}: {self._has}, stored behind one IFD, but not as {n} uncompressed pages in "
                                 f"a row within the file's {size} bytes; {NAME} cannot find its pages")
            self._start = int(start)
        self.voxel_size_nm = self._voxel_size(ome)

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    @staticmethod
    def _example(outer: int, page_letters: str) -> str:
        """An axes string of the right length for the error that asks for params.axes: t first."""
        page = page_letters if "?" not in page_letters else "yxc"[:len(page_letters)]
        return ("tz" if "c" in page else "tzc")[:outer] + page

    def _ome_grid(self, ome: _Ome, npages: int, nifds: int) -> tuple[np.ndarray, str]:
        """(page number per [t, z, c] the file holds, the letters of those axes longer than 1), from the OME-XML:
        each TiffData block that points at this file places a run of pages, from its IFD on, at consecutive
        planes in DimensionOrder from its FirstT/FirstZ/FirstC on. Planes that the blocks put in other files are
        not in the array: a file that holds one channel of two has no c axis."""
        url, says = self._url, f"{self._has}, {len(ome.blocks)} TiffData blocks"
        if ome.images != 1 or nifds != npages:
            raise ValueError(f"{url}: {says}: the OME-XML has {ome.images} Images and the file {nifds} pages, "
                             f"{npages} of them of the first page's shape; {NAME} reads a file whose pages are all "
                             "planes of one Image. Set params.axes to read the pages in file order")
        samples = self._page_shape[-1] if len(self._page_shape) == 3 and ome.samples > 1 else 1
        if len(self._page_shape) != (3 if samples > 1 else 2) or ome.size["C"] % samples:
            raise ValueError(f"{url}: {says}: pages of shape {self._page_shape} with {ome.samples} samples per "
                             f"pixel are not planes of SizeC={ome.size['C']}; set params.axes to read the pages in "
                             "file order")
        if samples > 1 and ome.size["C"] != samples:
            raise ValueError(f"{url}: {says}: channels both as pages and as {samples} samples per pixel have no "
                             f"one c axis; {NAME} does not read this file")
        size = {"T": ome.size["T"], "Z": ome.size["Z"], "C": ome.size["C"] // samples}
        order = [a for a in ome.order if a in size]            # fastest first
        total = size["T"] * size["Z"] * size["C"]
        name = re.split(r"/|::", url)[-1]
        at: dict[tuple[int, int, int], int] = {}               # (t, z, c) -> page
        elsewhere: set[str] = set()
        for b in ome.blocks or [{"ifd": None, "count": None, "first": dict.fromkeys("TZC", 0), "uuid": None}]:
            if b["uuid"] is not None and (b["uuid"].lower() != ome.uuid.strip().lower() if ome.uuid
                                          else b["name"] != name):
                elsewhere.add(str(b["name"]))
                continue
            ifd = b["ifd"] or 0
            count = b["count"] if b["count"] is not None else 1 if b["ifd"] is not None else npages - ifd
            first, step = 0, 1
            for a in order:
                first, step = first + b["first"][a] * step, step * size[a]
            if count < 1 or ifd < 0 or ifd + count > npages or first + count > total \
                    or any(not 0 <= b["first"][a] < size[a] for a in size):
                raise ValueError(f"{url}: {says}: a TiffData block (IFD {ifd}, {count} planes from T {b['first']['T']}"
                                 f", Z {b['first']['Z']}, C {b['first']['C']}) does not fit the file's {npages} "
                                 f"pages or the {total} planes of the Image; set params.axes to read the pages in "
                                 "file order")
            for k in range(count):
                plane, index = first + k, {}
                for a in order:
                    plane, index[a] = plane // size[a], plane % size[a]
                if at.setdefault((index["T"], index["Z"], index["C"]), ifd + k) != ifd + k:
                    raise ValueError(f"{url}: {says}: two pages are placed at T {index['T']}, Z {index['Z']}, C "
                                     f"{index['C']}; set params.axes to read the pages in file order")
        other = f" (other planes are in {', '.join(sorted(elsewhere))})" if elsewhere else ""
        held = [sorted({key[i] for key in at}) for i in range(3)]
        if not at or len(at) != len(held[0]) * len(held[1]) * len(held[2]) or len(set(at.values())) != len(at):
            raise ValueError(f"{url}: {says}: the TiffData blocks place {len(at)} planes in this file{other}, which "
                             f"are not every plane of T {held[0][:1]}.., Z {held[1]}, C {held[2]}; set params.axes "
                             "to read the pages in file order")
        for i, a in ((0, "T"), (1, "Z")):
            if held[i] != list(range(size[a])):
                raise ValueError(f"{url}: {says}: this file holds {len(held[i])} of the Image's {size[a]} indices "
                                 f"along {a}{other}; {NAME} reads one file and does not join the files of a series")
        grid = np.array([[[at[(t, z, c)] for c in held[2]] for z in held[1]] for t in held[0]])
        keep = [i for i in range(3) if grid.shape[i] > 1]
        return grid.reshape([grid.shape[i] for i in keep]), "".join("tzc"[i] for i in keep)

    def _voxel_size(self, ome: _Ome | None) -> dict[str, float] | None:
        """Per spatial axis of the array: ImageJ's own calibration (unit, X/YResolution, spacing) where the
        header has one, else the OME-XML's PhysicalSize, when that describes pixels of this size. None when the
        file does not say; time has no entry."""
        tif, out = self.tif, {}
        meta = tif.imagej_metadata or {}
        if tif.is_imagej and meta.get("unit") in NM:
            scale, tags = NM[meta["unit"]], tif.pages.first.tags
            for a, tag in (("y", "YResolution"), ("x", "XResolution")):
                num, den = tags[tag].value if tag in tags else (0, 0)
                if num and den:
                    out[a] = den / num * scale
            if "z" in self.axes and isinstance(meta.get("spacing"), (int, float)) and meta["spacing"] > 0:
                out["z"] = float(meta["spacing"]) * scale
        if not out and ome is not None:
            sizes = dict(zip(self.axes, self.shape))
            if (ome.size["Y"], ome.size["X"]) == (sizes["y"], sizes["x"]):
                out = {a: v for a, v in ome.nm.items() if a in self.axes}
        return out or None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        t = region.get("t")
        if isinstance(t, (bool, slice)) or not hasattr(t, "__index__"):
            frames = self.shape[self.axes.index("t")]
            raise ValueError(f"a read names one frame: region['t'] is an index 0..{frames - 1}, got {t!r}")
        n = self._grid.ndim
        keys = self._grid[tuple(region.get(a, slice(None)) for a in self.axes[:n])]
        inner = [region.get(a, slice(None)) for a in self.axes[n:]]
        if not np.size(keys):       # no page is asked for: the shape the selection has, nothing read
            shape = np.broadcast_to(np.empty((), self.dtype), self._page_shape)[tuple(inner)].shape
            return np.empty(np.shape(keys) + shape, self.dtype)
        pages = [self._page(int(k), inner) for k in np.ravel(keys)]
        out = np.stack(pages).reshape(np.shape(keys) + pages[0].shape)
        return np.array(out, dtype=self.dtype)      # a copy, in the native byte order

    def _page(self, k: int, inner: list[int | slice]) -> np.ndarray:
        """`inner` of page k. Only the rows (indices of the page's first axis) that `inner` covers are taken
        from the file."""
        lo, hi, first = _rows_of(inner[0], self._page_shape[0])
        return self._rows(k, lo, hi)[(first, *inner[1:])]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page k along the page's first axis, whole in the others, as stored: read from the
        file as bytes when the page is one uncompressed run (`_run`), else decoded from the strips that hold them
        (`_strips`), else cut from the whole page as tifffile decodes it."""
        if hi <= lo:
            return np.empty((0,) + self._page_shape[1:], self._native)
        start = self._run(k)
        if start is not None:
            fh, n = self.tif.filehandle, (hi - lo) * self._slab
            with fh.lock:
                fh.seek(start + lo * self._slab)
                data = fh.read(n)
            if len(data) != n:
                raise OSError(f"{self._url}: page {k} ends after {len(data)} of the {n} bytes of rows "
                              f"{lo}..{hi - 1}")
            return np.frombuffer(data, self._disk).reshape((hi - lo,) + self._page_shape[1:])
        page = self._pages[k]
        rps = None if page is None else _strips(page)
        if rps is None:
            if page is None:
                raise ValueError(f"{self._url}: page {k} is not in the file")
            return np.asarray(page.asarray()).reshape(self._page_shape)[lo:hi]
        key = page.keyframe
        height = key.shape[0]
        first, last = lo // rps, (hi - 1) // rps
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = key.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape((rows,) + tuple(key.shape[1:])))
        return np.concatenate(parts)[lo - first * rps:hi - first * rps]

    def _run(self, k: int) -> int | None:
        """Where page k's pixels begin in the file when they lie there as one uncompressed run in the order they
        are read (rows of the page's first axis one after the other), else None. Byte order aside."""
        if not self._final:
            return None
        nbytes = self._page_shape[0] * self._slab
        if self._start is not None:             # one IFD for all pages
            return self._start + k * nbytes
        page = self._pages[k]
        if page is None:
            return None
        offsets, counts = page.dataoffsets, page.databytecounts       # this page's own, not its keyframe's
        if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
            return None
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
            return None
        return int(offsets[0])


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    key = page.keyframe
    if key.is_tiled or key.dtype is None or key.imagedepth != 1 or key.compression in JPEG:
        return None
    if key.samplesperpixel != 1 and key.planarconfig != 1:
        return None
    if key.shape[0] != key.imagelength or len(key.shape) != (2 if key.samplesperpixel == 1 else 3):
        return None
    rps = min(int(key.rowsperstrip), key.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-key.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, a series all of whose frames it holds, got {len(src.urls)} urls")
    url = src.urls[0]
    # is_ome=False: the OME-XML is read here (`_Ome`), and tifffile opens no other file of a multi-file set
    try:
        tif, access = tifffile.TiffFile(io.open(url), is_ome=False), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(url), is_ome=False), "file"
    return _Series(tif, access, url, src.params.get("axes"))
