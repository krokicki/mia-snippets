"""One multi-page RGB or RGBA TIFF in which a label volume is painted, one flat colour per object on a black or
transparent background, from a plain URL or a zip member: every page is one z plane, and the array is one integer
id per voxel (`zyx`, uint32), never the colour samples.

A colour's id is R * 65536 + G * 256 + B, so black is 0, the background, and a colour is the same id on every
page. That is an object's id as long as a colour is one object. A painter with fewer colours than the volume has
objects uses a colour again for another object elsewhere (a 255-colour table over 828 organelles), and then it is
not: `params.same_colour` says what the pieces of one colour are, `split` (each piece an id of its own) or
`merge` (one id). Without the param the snippet finds the pieces itself and raises when a colour has several,
listing them; a file in which every colour is one piece reads as colour ids.

The file is staged whole with `io.fetch` and read from the local copy: a multi-page TIFF has no table of its
pages, and these files are small (about 1 MB of deflate for 50 planes of 800 x 800)."""
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-pages-colour-ids-i849"
SAME_COLOUR = ("split", "merge")    # params.same_colour: what the pieces of one colour are
ID_DTYPE = np.dtype("uint32")
RGB = 2                             # PhotometricInterpretation of a page that stores colours
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 34892)    # compressions whose strips are not decoded from their own bytes alone (the page's tables)
COLOURS_SHOWN = 4       # colours with several pieces that an error describes
PIECES_SHOWN = 4        # pieces described of each of them
ALPHAS_SHOWN = 8        # alpha values named in the error for a file that is not opaque colours on background


class _ColourIds:
    access = "file"         # the file is staged whole before anything is known about it

    def __init__(self, tif: tifffile.TiffFile, url: str, same_colour: str | None):
        self.tif, self._url, self._same = tif, url, same_colour
        pages = tif.pages
        self._n = len(pages)                    # walks every IFD, on disk
        first = pages[0]
        is_page = f"page 0 is {_kind(first)}"
        if first.photometric != RGB or first.dtype != np.uint8 or first.samplesperpixel not in (3, 4) \
                or first.axes not in ("YXS", "SYX"):
            raise ValueError(f"{url}: {self._n} pages, {is_page}. {NAME} reads pages of 8-bit colours: photometric "
                             "RGB, uint8, 3 samples (RGB) or 4 (RGB and alpha), y x samples. A page of one sample "
                             "per pixel (grey ids, or a palette) holds ids already and is read as stored by a "
                             "TIFF stack reader such as tiff-pages-staged-i383")
        kinds: dict[str, list[int]] = {}        # what a page is -> the pages that are it
        for k in range(self._n):
            kinds.setdefault(_kind(pages[k]), []).append(k)
        if len(kinds) > 1:
            listed = "; ".join(f"{len(ks)} pages {kind} (first: page {ks[0]})" for kind, ks in kinds.items())
            raise ValueError(f"{url}: the pages are not planes of one stack: {listed}. {NAME} stacks every page "
                             "of the file as a z plane and has no param to choose among them")
        _planes_are_z(tif, url, f"{self._n} pages, {is_page}")
        _upright(first, url)
        self._samples = int(first.samplesperpixel)
        self._plane = (int(first.imagelength), int(first.imagewidth))
        self.dtype = ID_DTYPE
        self.axes = "zyx" if self._n > 1 else "yx"          # a single page is yx: no axis is added
        self.shape = ((self._n,) if self._n > 1 else ()) + self._plane
        self.voxel_size_nm = _voxel_size(tif, self.axes)
        self._file = threading.Lock()                       # held while the staged file is read
        self._whole_lock = threading.Lock()                 # held while the whole volume is made
        self._volume: np.ndarray | None = None              # the whole volume as ids, once it was needed
        self._refused: str | None = None                    # why the volume has no ids without same_colour

    def __del__(self):          # the harness never closes arrays; the staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes!r}")
        if self._same != "merge":       # an id may depend on every voxel of the file: a new array, not a view
            return np.array(self._whole()[tuple(region.get(a, slice(None)) for a in self.axes)])
        sel = (region.get("y", slice(None)), region.get("x", slice(None)))
        if self._n == 1:
            return self._ids_of_page(0, sel)
        keys = np.arange(self._n)[region.get("z", slice(None))]      # an int: one page, and no z axis
        if keys.ndim == 0:
            return self._ids_of_page(int(keys), sel)
        if keys.size == 0:
            return np.empty((0,) + self._plane, ID_DTYPE)[(slice(None),) + sel]
        return np.stack([self._ids_of_page(int(k), sel) for k in keys])

    def _whole(self) -> np.ndarray:
        """The ids of the whole volume, with the array's shape: every page decoded and the pieces of each colour
        found, once, then kept. Without `same_colour`, raises when a colour has several pieces."""
        with self._whole_lock:
            if self._refused is not None:
                raise ValueError(self._refused)
            if self._volume is None:
                whole = (slice(None), slice(None))
                colours = np.empty((self._n,) + self._plane, ID_DTYPE)
                for k in range(self._n):
                    colours[k] = self._ids_of_page(k, whole)
                run, of_run, piece = _pieces(colours)
                if self._same == "split":
                    painted = run >= 0
                    colours[painted] = (piece + 1).astype(ID_DTYPE)[run[painted]]
                elif (several := _several(run, of_run, piece)) is not None:
                    self._refused = f"{self._url}: {several}"
                    raise ValueError(self._refused)
                self._volume = colours.reshape(self.shape)
            return self._volume

    def _ids_of_page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` (y, x) of page k as colour ids, R * 65536 + G * 256 + B. An alpha sample is checked on the
        pixels returned: each is opaque, or transparent and black."""
        px = self._samples_of_page(k, sel)
        ids = px[..., 0].astype(ID_DTYPE)
        ids <<= 8
        ids |= px[..., 1]
        ids <<= 8
        ids |= px[..., 2]
        if self._samples == 4:
            alpha = px[..., 3]
            odd = (alpha != 255) & ((alpha != 0) | (ids != 0))
            if odd.any():
                values, counts = np.unique(alpha[odd], return_counts=True)
                named = ", ".join(f"{int(v)} ({int(c)} px)" for v, c in zip(values[:ALPHAS_SHOWN], counts))
                more = f" and {len(values) - ALPHAS_SHOWN} more values" if len(values) > ALPHAS_SHOWN else ""
                raise ValueError(f"{self._url}: page {k}: {int(odd.sum())} of the {odd.size} pixels read are "
                                 f"neither opaque (alpha 255) nor transparent and black (alpha 0, colour 0 0 0); "
                                 f"their alpha values: {named}{more}. {NAME} takes an opaque colour for an object "
                                 "and black, opaque or transparent, for background; it does not decide what a "
                                 "half-transparent pixel or a transparent pixel with a colour is")
        return ids

    def _samples_of_page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` (y, x) of page k as its samples, (..., 3 or 4) uint8: from the strips that hold the rows `sel`
        covers when the page is stored in strips (`_strips`), else from the whole page as tifffile decodes it."""
        page = self.tif.pages[k]
        rps = _strips(page)
        if rps is None:
            with self._file:
                whole = page.asarray()
            if page.axes == "SYX":                      # each sample a plane of its own
                whole = np.moveaxis(whole, 0, -1)
            return whole[sel]
        height, row = self._plane[0], (self._plane[1], self._samples)
        picked = np.arange(height)[sel[0]]              # the page rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0,) + row, np.uint8)[(slice(None),) + sel[1:]]
        first, last = int(picked.min()) // rps, int(picked.max()) // rps
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with self._file:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = page.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {k} strip {i} does not decode to its {rows} rows")
            parts.append(np.asarray(segment).reshape((rows,) + row))
        block = np.concatenate(parts)
        return block[picked - first * rps][(slice(None),) * picked.ndim + sel[1:]]


def _pieces(colours: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The pieces of each colour of `colours` (z, y, x; 0 the background): the voxels of one colour that are
    joined through their faces (6 neighbours). Returns `run`, which numbers the runs of one colour along x in z,
    y, x order (the run of each voxel, -1 on the background), the colour of each run, and the piece of each run,
    the pieces numbered from 0 in the order of their first voxels (z first, then y, then x).

    The runs are the nodes. Two runs of one colour in neighbouring rows or planes that share a column are joined
    at the first column they share, which is where one of them starts, by union-find."""
    fg = colours != 0
    start = fg.copy()                               # the first voxel of each run
    start[..., 1:] &= colours[..., 1:] != colours[..., :-1]
    n = int(np.count_nonzero(start))
    number = np.int32 if colours.size < 2 ** 31 else np.int64
    run = np.cumsum(start.reshape(-1), dtype=number).reshape(colours.shape)
    run -= 1
    run[~fg] = -1
    of_run = colours[start]
    left: list[np.ndarray] = []
    right: list[np.ndarray] = []
    for axis in (0, 1):
        a = tuple(slice(0, -1) if k == axis else slice(None) for k in range(3))
        b = tuple(slice(1, None) if k == axis else slice(None) for k in range(3))
        same = fg[a] & (colours[a] == colours[b]) & (start[a] | start[b])
        left.append(run[a][same])
        right.append(run[b][same])
    lo, hi = np.concatenate(left).astype(np.int64), np.concatenate(right).astype(np.int64)
    parent = np.arange(n)                           # each tree's root is its first run
    while True:
        pa, pb = parent[lo], parent[hi]
        apart = pa != pb
        if not apart.any():
            break
        lo, hi, pa, pb = lo[apart], hi[apart], pa[apart], pb[apart]
        np.minimum.at(parent, np.maximum(pa, pb), np.minimum(pa, pb))       # the later root joins the earlier
        while True:                                 # every run points at its root again
            up = parent[parent]
            if np.array_equal(up, parent):
                break
            parent = up
    piece = np.unique(parent, return_inverse=True)[1].reshape(-1)
    return run, of_run, piece


def _several(run: np.ndarray, of_run: np.ndarray, piece: np.ndarray) -> str | None:
    """None when every colour is one piece. Else what the error says: how many colours have several pieces, and
    of the first of them each piece's size and bounding box, to choose `same_colour` by."""
    if piece.size == 0:
        return None
    pieces = int(piece.max()) + 1
    colour_of_piece = np.zeros(pieces, ID_DTYPE)
    colour_of_piece[piece] = of_run
    colours, counts = np.unique(colour_of_piece, return_counts=True)
    if int(counts.max()) == 1:
        return None
    several = colours[counts > 1]
    at = np.nonzero(run >= 0)                       # z, y, x of every painted voxel
    of_voxel = piece[run[at]]
    size = np.bincount(of_voxel, minlength=pieces)
    boxes = []
    for v in at:
        low, high = np.full(pieces, np.iinfo(np.int64).max), np.full(pieces, -1)
        np.minimum.at(low, of_voxel, v)
        np.maximum.at(high, of_voxel, v)
        boxes.append((low, high))
    shown = []
    for colour in several[:COLOURS_SHOWN].tolist():
        its = np.nonzero(colour_of_piece == colour)[0]
        parts = "; ".join(f"{int(size[p])} voxels at " + ", ".join(
            f"{name} {int(low[p])}-{int(high[p])}" for name, (low, high) in zip("zyx", boxes))
            for p in its[:PIECES_SHOWN].tolist())
        more = f"; and {len(its) - PIECES_SHOWN} more" if len(its) > PIECES_SHOWN else ""
        shown.append(f"colour {_rgb(colour)} has {len(its)} pieces: {parts}{more}")
    return (f"{len(several)} of the file's {len(colours)} colours have several pieces ({pieces} pieces in all, in "
            f"{run.shape[0]} planes of {run.shape[1]} x {run.shape[2]}; a piece is the voxels of one colour that "
            "are joined through their faces in z, y and x), so a colour is not known to be one object. Set "
            "params.same_colour: 'split' gives every piece an id of its own (a file painted with fewer colours "
            "than it has objects, where a colour comes back for another object elsewhere), 'merge' gives all "
            "pieces of one colour one id, R*65536 + G*256 + B (one object drawn in parts). The first "
            f"{len(shown)} of these colours (R G B; z, y, x from 0, ends included): " + ". ".join(shown))


def _rgb(colour: int) -> str:
    return f"({colour >> 16} {colour >> 8 & 255} {colour & 255})"


def _kind(page: tifffile.TiffPage) -> str:
    """What a page stores, for the errors and for telling pages apart."""
    photometric = getattr(page.photometric, "name", page.photometric)
    extra = [getattr(e, "name", e) for e in page.extrasamples]
    return (f"{tuple(page.shape)} {page.axes!r} {page.dtype}, photometric {photometric}, "
            f"{page.samplesperpixel} samples per pixel" + (f" (extra samples: {extra})" if extra else ""))


def _planes_are_z(tif: tifffile.TiffFile, url: str, has: str) -> None:
    """Raises ValueError when the file itself says its pages are not all z planes of one image: an ImageJ
    hyperstack with channels or frames, an OME-TIFF with channels, time points or several images, a tifffile
    shape with several axes before y and x. A plane count that differs from the page count is no such
    statement: the pages are what there is."""
    page = tif.pages[0]
    if tif.is_ome:
        images = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        images = images if isinstance(images, list) else [images]
        px = images[0]["Pixels"]
        c, t = int(px.get("SizeC", 1)), int(px.get("SizeT", 1))
        if len(images) > 1 or t > 1 or (c > 1 and c != page.samplesperpixel):
            raise ValueError(f"{url}: OME-TIFF with {len(images)} image(s), the first SizeC {c}, SizeZ "
                             f"{px.get('SizeZ')}, SizeT {t} ({has}): its pages are not all z planes of one "
                             f"image. {NAME} has no channel or time param")
    elif tif.is_imagej:
        ij = tif.imagej_metadata or {}
        c, t = int(ij.get("channels", 1)), int(ij.get("frames", 1))
        if c > 1 or t > 1:
            raise ValueError(f"{url}: ImageJ hyperstack with channels={c}, slices={ij.get('slices', 1)}, "
                             f"frames={t} ({has}): its pages are not all z planes. {NAME} has no channel or "
                             "time param")
    elif tif.is_shaped:
        stated = (tif.shaped_metadata or ({},))[0].get("shape")
        own = len(page.shape)
        if isinstance(stated, (list, tuple)) and tuple(stated[-own:]) == tuple(page.shape) \
                and sum(1 for d in stated[:-own] if d != 1) > 1:
            raise ValueError(f"{url}: tifffile wrote it with the shape {list(stated)} ({has}): several axes "
                             f"before a page's own, so its pages are not all z planes of one volume. {NAME} has "
                             "no param that says which pages are which")


def _upright(page: tifffile.TiffPage, url: str) -> None:
    """Raises for a page whose Orientation tag says that its rows or columns are not stored from the top left:
    this snippet presents them as stored, which would lay such a file mirrored or turned over its raw."""
    tag = page.tags.get("Orientation")
    try:
        value = int(tag.value) if tag is not None else 1
    except (TypeError, ValueError):
        value = 1
    if 2 <= value <= 8:
        raise ValueError(f"{url}: the TIFF Orientation tag is {value} (1, or no tag, is row 0 at the top and column "
                         f"0 at the left). {NAME} reads rows and columns in the order they are stored and does not "
                         "turn them")


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.compression in JPEG or page.planarconfig != 1:
        return None
    if page.shape[0] != page.imagelength or len(page.shape) != 3:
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
    same_colour = src.params.get("same_colour")
    if same_colour is not None and same_colour not in SAME_COLOUR:
        raise ValueError(f"params.same_colour must be 'split' (every piece of one colour is an object with an id "
                         f"of its own) or 'merge' (all pieces of one colour are one object, id R*65536 + G*256 + "
                         f"B), or be left out (the file is then refused when a colour has several pieces, with "
                         f"the pieces listed); got {same_colour!r}")
    url = src.urls[0]
    return _ColourIds(tifffile.TiffFile(io.fetch(url)), url, same_colour)
