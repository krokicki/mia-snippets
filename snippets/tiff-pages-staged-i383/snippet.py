"""One multi-page TIFF from a plain URL or a zip member, staged whole with `io.fetch` and read from the local
copy: every page of the file is one z plane, in file order, as stored.

The other TIFF readers open a plain URL with `io.open` and let tifffile find the pages by range requests. A
plain multi-page TIFF has no table of its pages: each IFD points at the next, and they lie between the pages'
data, so finding the page count of a 724-page LZW file means one request for nearly every 1 MiB block of it,
one after another. On a host that drops requests that is dozens of chances to fail before any shape is known.
This snippet asks for the file once, whole, and walks the IFDs on disk.

The number of z planes is the number of pages the file has, never what a description says: a label stack
written by MIB carries an ImageJ description with `slices=725` and has 724 pages, as many as its raw. tifffile's
series, which believes the description, is not used."""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-pages-staged-i383"
AXIS = {"S": "c", "Y": "y", "X": "x"}       # tifffile's letters for a page's own axes -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)


class _Pages:
    access = "file"         # the file is staged whole before anything is known about it

    def __init__(self, tif: tifffile.TiffFile, url: str):
        self.tif, self._url = tif, url
        pages = tif.pages
        self._n = len(pages)                    # walks every IFD, on disk
        first = pages[0]
        if first.dtype is None or len(first.shape) not in (2, 3):
            raise ValueError(f"{url}: page 0 has shape {tuple(first.shape)}, axes {first.axes!r}, dtype "
                             f"{first.dtype}; {NAME} reads pages of y x pixels (with samples: y x c)")
        has = f"{self._n} pages, page 0 {tuple(first.shape)} {first.axes!r} {first.dtype}"
        _planes_are_z(tif, url, has)
        kinds: dict[tuple, list[int]] = {}      # (shape, dtype) -> the pages that have it
        for k in range(self._n):
            kinds.setdefault((tuple(pages[k].shape), str(pages[k].dtype)), []).append(k)
        if len(kinds) > 1:
            listed = "; ".join(f"{len(ks)} pages {shape} {dtype} (first: page {ks[0]})"
                               for (shape, dtype), ks in kinds.items())
            raise ValueError(f"{url}: the pages are not planes of one stack: {listed}. {NAME} stacks every page "
                             "of the file as a z plane and has no param to choose among them")
        axes = "".join(AXIS.get(a, "?") for a in first.axes)
        if "?" in axes or len(set(axes)) != len(axes):
            raise ValueError(f"{url}: {has}: the page axes do not map to y, x and c (samples)")
        self._page_shape = tuple(first.shape)
        self.dtype = np.dtype(first.dtype)
        self.axes = ("z" if self._n > 1 else "") + axes     # a single page is yx: no axis is added
        self.shape = ((self._n,) if self._n > 1 else ()) + self._page_shape
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self):          # the harness never closes arrays; the staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        if self._n == 1:
            return self._page(0, sel)
        keys = np.arange(self._n)[region.get("z", slice(None))]      # an int: one page, and no z axis
        if keys.ndim == 0:
            return self._page(int(keys), sel)
        if keys.size == 0:
            return np.empty((0,) + self._page_shape, self.dtype)[(slice(None),) + sel]
        return np.stack([self._page(int(k), sel) for k in keys])

    def _page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` of page k: from the strips that hold the rows `sel` covers when the page is stored in strips
        (`_strips`), else from the whole page as tifffile decodes it."""
        page = self.tif.pages[k]
        rps = _strips(page)
        if rps is None:
            return page.asarray()[sel]
        height = self._page_shape[0]
        picked = np.arange(height)[sel[0]]          # the page rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0,) + self._page_shape[1:], self.dtype)[(slice(None),) + sel[1:]]
        first, last = int(picked.min()) // rps, int(picked.max()) // rps
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = page.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {k} strip {i} does not decode to its {rows} rows")
            parts.append(np.asarray(segment).reshape((rows,) + self._page_shape[1:]))
        block = np.concatenate(parts).astype(self.dtype, copy=False)        # native byte order, as asarray gives
        return block[picked - first * rps][(slice(None),) * picked.ndim + sel[1:]]


def _planes_are_z(tif: tifffile.TiffFile, url: str, has: str) -> None:
    """Raises ValueError when the file itself says its pages are not all z planes of one image: an ImageJ
    hyperstack with channels or frames, an ImageJ stack kept behind one IFD, an OME-TIFF with channels, time
    points or several images. A plane count that differs from the page count is no such statement: the pages
    are what there is."""
    n = len(tif.pages)
    if tif.is_ome:
        images = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        images = images if isinstance(images, list) else [images]
        px = images[0]["Pixels"]
        c, t = int(px.get("SizeC", 1)), int(px.get("SizeT", 1))
        samples = tif.pages[0].samplesperpixel
        if len(images) > 1 or t > 1 or (c > 1 and c != samples):
            raise ValueError(f"{url}: OME-TIFF with {len(images)} image(s), the first SizeC {c}, SizeZ "
                             f"{px.get('SizeZ')}, SizeT {t} ({has}): its pages are not all z planes of one "
                             f"image. {NAME} has no channel or time param; tiff-zip-member-4 reads such a file")
    elif tif.is_imagej:
        ij = tif.imagej_metadata or {}
        c, t, images = int(ij.get("channels", 1)), int(ij.get("frames", 1)), int(ij.get("images", 1))
        if c > 1 or t > 1:
            raise ValueError(f"{url}: ImageJ hyperstack with channels={c}, slices={ij.get('slices', 1)}, "
                             f"frames={t} ({has}): its pages are not all z planes. {NAME} has no channel or "
                             "time param; tiff-zip-member-4 reads such a file")
        if n == 1 and images > 1:
            raise ValueError(f"{url}: ImageJ stack of images={images} planes behind one IFD ({has}; a stack over "
                             f"4 GB): {NAME} reads a page per plane, tiff-zip-member-4 reads such a stack")


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.compression in JPEG:
        return None
    if page.samplesperpixel != 1 and page.planarconfig != 1:
        return None
    if page.shape[0] != page.imagelength or len(page.shape) != (2 if page.samplesperpixel == 1 else 3):
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize*, or from an ImageJ description's unit and spacing with X/YResolution; None when the
    file doesn't say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    return _Pages(tifffile.TiffFile(io.fetch(url)), url)
