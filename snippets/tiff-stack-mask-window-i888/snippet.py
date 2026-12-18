"""The 20 image stacks of BioStudies S-BIAD2104 (trout adipocytes ex situ) and their 20 Cellpose mask stacks,
each pair on one grid.

A mask is a window of its image: it has the image's z planes and is 25 to 130 pixels smaller in y and in x, and
no file says where the window lies. PAIRS holds, per image file name, the mask's file name, both files' shapes
and the window's corner (dy, dx) in the image, measured from the pixels of each pair (README). One url:

- an image: its planes cut to the mask's window, image[z, dy + y, dx + x], in the file's dtype;
- a mask: its planes as they are, the whole numbers it stores as float32 presented as uint32 ids.

A file is known by its name and must have the shape the offset was measured on; any other file is refused with
the list of the pairs. Planes are read by byte offset, only the rows a region asks for.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-stack-mask-window-i888"
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
IDS = np.dtype("uint32")    # what a mask stored as floats is presented as

# image file name: (mask file name, image (z, y, x), mask (y, x), (dy, dx)): mask[z, y, x] lies on
# image[z, dy + y, dx + x]. Shapes from the 40 headers; (dy, dx) measured per pair, README "How the offsets
# were measured". Names as the server lists them, a %20 read as the space it stands for.
PAIRS: dict[str, tuple[str, tuple[int, int, int], tuple[int, int], tuple[int, int]]] = {
    "C1-2022-06-23_M12_TAvisc_559g_NR-CMdr_DAPI_Hdz.lif - TileScan_001_Merging_002.tif":
        ("C1-2022-06-23_M12_TAvisc_559g_NR-CMdr_DAPI_Hdz.lif - TileScan_001_Merging_002_cp_masks_Dia40_Filtre.tif",
         (231, 992, 1428), (955, 1403), (17, 10)),
    "C1-2022-06-29_M12_NR-CMdr-DAPI.lif - puits1_sscut559g-NR-CMdr_Merging_GaussianBlur2X.tif":
        ("C1-2022-06-29_M12_NR-CMdr-DAPI.lif - puits1_sscut559g-NR-CMdr_Merging_GaussianBlur2X_cp_masks_Filtre.tif",
         (240, 991, 1425), (954, 1400), (17, 10)),
    "C1-2022-06-29_M12_NR-CMdr-DAPI.lif - puits7_visc919g-NR-CMdr-DAPI_Merging.tif":
        ("C1-2022-06-29_M12_NR-CMdr-DAPI.lif - puits7_visc919g-NR-CMdr-DAPI_Merging_cp_masks_Filtre.tif",
         (244, 987, 1434), (950, 1409), (17, 10)),
    "C1-2022-08-30_M19.lif - TAvisc_droite_2_Merging.tif":
        ("C1-2022-08-30_M19.lif-TAvisc_droite_2_Merging_cp_masks-1-edited_Filtre.tif",
         (200, 965, 1853), (935, 1763), (20, 40)),
    "C1-2022-08-30_M19.lif - TAvisc_gauche_1_Merging.tif":
        ("C1-2022-08-30_M19.lif - TAvisc_gauche_1_Merging_cp_masks_Filtre.tif",
         (202, 960, 2298), (930, 2168), (20, 90)),
    "M13.lif - Puits9_TAsscut1407g_Bdpy-CMdr-DAPI-_Merging.tif":
        ("M13.lif - Puits9_TAsscut1407g_Bdpy-CMdr-DAPI-_Merging_cp_masks_Filtre.tif",
         (205, 981, 1415), (944, 1390), (17, 10)),
    "M13_TAVisc_874g_Bdpy-CMdr-DAPI_Merging_recadre.tif":
        ("M13_TAVisc_874g_Bdpy-CMdr-DAPI_Merging_recadre_cp_masks_Filtre.tif",
         (203, 1417, 977), (1380, 952), (17, 10)),
    "M13_TAVisc_1407g_Bdpy-CMdr_DAPI_Merging.tif":
        ("M13_TAVisc_1407g_Bdpy-CMdr_DAPI_Merging_cp_masks_Filtre.tif",
         (232, 2757, 551), (2720, 526), (17, 10)),
    "M14_TAsscut_663g_Bdpy-CMdr-DAPIla2_Merging.tif":
        ("M14_TAsscut_663g_Bdpy-CMdr-DAPIla2_Merging_cp_masks_Filtre.tif",
         (240, 1414, 969), (1377, 944), (17, 10)),
    "M14_TAsscut_1432g_Bdpy-CMdr-DAPI_Merging.tif":
        ("M14_TAsscut_1432g_Bdpy-CMdr-DAPI_Merging_cp_masks_Filtre.tif",
         (249, 1416, 973), (1386, 943), (20, 20)),
    "M14_TAvisc_663g_Bdpy-CMdr_DAPIla2_Merging.tif":
        ("M14_TAvisc_663g_Bdpy-CMdr_DAPIla2_Merging_cp_masks_Filtre.tif",
         (225, 3200, 561), (3163, 461), (17, 55)),
    "M14_TAvisc_1432g_Bdpy-CMdr_DAPIla2_Merging.tif":
        ("M14_TAvisc_1432g_Bdpy-CMdr_DAPIla2_Merging_cp_masks_Filtre.tif",
         (237, 1416, 966), (1386, 936), (20, 20)),
    "M16-TAvisc_833g_Bdpy_CMdr_DAPIla2_M.tif":
        ("M16-TAvisc_833g_Bdpy_CMdr_DAPIla2_M_cp_masks_Filtre.tif",
         (212, 3205, 561), (3175, 471), (20, 50)),
    "M16-TAvisc_1250g_Bdpy_CMdr_DAPIla2_M.tif":
        ("M16-TAvisc_1250g_Bdpy_CMdr_DAPIla2_M_cp_masks_Filtre.tif",
         (237, 2743, 555), (2713, 485), (20, 25)),
    "M16.lif - TAsscut_833g_Bdpy-CMdr-DAPI_Merging.tif":
        ("M16.lif - TAsscut_833g_Bdpy-CMdr-DAPI_Merging_cp_masks_Filtre.tif",
         (84, 2754, 552), (2724, 522), (20, 20)),
    "M16.lif - TAsscut_1250g_Bdpy-CMdr-DAPI_Merging.tif":
        ("M16.lif - TAsscut_1250g_Bdpy-CMdr-DAPI_Merging_cp_masks_Filtre.tif",
         (232, 528, 1402), (498, 1372), (20, 20)),
    "M18_TAsscut_815g_Bdpy-CMdr-DAPIla2_M.tif":
        ("M18_TAsscut_815g_Bdpy-CMdr-DAPIla2_M_cp_masks_Filtre.tif",
         (233, 974, 1412), (944, 1342), (20, 25)),
    "M18_TAsscut_1309g_Bdpy-CMdr-DAPIla2_M.tif":
        ("M18_TAsscut_1309g_Bdpy-CMdr-DAPIla2_M_cp_masks_Filtre.tif",
         (189, 1844, 532), (1814, 492), (20, 20)),
    "M18_TAvisc_815g_Bdpy-CMdr-DAPIla2_Merging.tif":
        ("M18_TAvisc_815g_Bdpy-CMdr-DAPIla2_Merging_cp_masks_Filtre.tif",
         (232, 2753, 555), (2723, 455), (20, 50)),
    "M18_TAvisc_1309g_Bdpysat-CMdrsat-DAPIla2_Merging.tif":
        ("M18_TAvisc_1309g_Bdpysat-CMdrsat-DAPIla2_Merging_cp_masks_Filtre.tif",
         (195, 3648, 567), (3618, 477), (20, 40)),
}
MASKS: dict[str, str] = {pair[0]: image for image, pair in PAIRS.items()}     # mask file name: image file name


class _Array:
    """The planes of one stack, a window of their rows and columns: array[z, y, x] is stored[z, dy + y, dx + x]."""

    def __init__(self, tif: tifffile.TiffFile, url: str, access: str, shape: tuple[int, int, int],
                 corner: tuple[int, int], dtype: np.dtype, voxel: dict[str, float] | None):
        self._tif, self._url, self._corner = tif, url, corner
        page = tif.series[0].keyframe
        self._stored = np.dtype(page.dtype)
        self._rows, self._cols = (int(n) for n in page.shape)
        self.axes, self.shape, self.dtype = "zyx", shape, dtype
        self.access, self.voxel_size_nm = access, voxel

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        r0, r1, rows = _span(region.get("y", slice(None)), self.shape[1])
        c0, c1, cols = _span(region.get("x", slice(None)), self.shape[2])
        ks = list(range(self.shape[0])[z]) if isinstance(z, slice) else [range(self.shape[0])[z]]
        if not ks or r1 == r0 or c1 == c0:      # nothing to read: the shape the selection has, empty
            cut = np.empty((r1 - r0, c1 - c0), self.dtype)[rows, cols]
            return np.empty(((len(ks),) if isinstance(z, slice) else ()) + cut.shape, self.dtype)
        dy, dx = self._corner
        planes = []
        for k in ks:
            block = self._read_rows(k, dy + r0, dy + r1)[:, dx + c0:dx + c1]
            planes.append(np.array(self._presented(block, k)[rows, cols]))     # a copy, not the rows read
        return np.stack(planes) if isinstance(z, slice) else planes[0]

    def _read_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Stored rows lo..hi (hi excluded) of plane k at their full width, in native byte order. One byte range
        where the page is plain rows one after another (every file of the deposit); any other page is decoded
        whole by tifffile and cut."""
        row = self._cols * self._stored.itemsize
        start = _page_offset(self._tif.series[0].pages[k], self._rows * row)
        if start is None:
            return np.asarray(self._tif.asarray(key=k, series=0))[lo:hi]
        fh = self._tif.filehandle
        with fh.lock:
            fh.seek(start + lo * row)
            data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self._url}: plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file ends early")
        block = np.frombuffer(data, self._stored.newbyteorder(self._tif.byteorder)).reshape(hi - lo, self._cols)
        return block.astype(self._stored, copy=False)

    def _presented(self, block: np.ndarray, k: int) -> np.ndarray:
        """`block` in the array's dtype. Floats become ids only when every one is a whole number the ids hold."""
        if block.dtype == self.dtype:
            return block
        end = float(np.iinfo(self.dtype).max) + 1.0     # a power of two, which every float type holds exactly
        ok = np.isfinite(block) & (block >= 0) & (block < end) & (block == np.floor(block))
        if not ok.all():
            y, x = (int(i) for i in np.argwhere(~ok)[0])
            raise ValueError(f"{self._url}: plane {k}: {int((~ok).sum())} of the {block.size} {block.dtype} values "
                             f"read are not whole numbers from 0 to {end - 1:.0f} (the first is {block[y, x]!r}); "
                             f"{NAME} presents a mask's stored ids as {self.dtype} and does not round")
        return block.astype(self.dtype)


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """A selection on an axis of n rows or columns as the run `lo`..`hi` (hi excluded) of them that it lies in,
    and the same selection, in the same order, on that run. An empty slice gives an empty run; an int out of
    range raises IndexError."""
    if not isinstance(sel, slice):
        i = range(n)[sel]
        return i, i + 1, 0
    r = range(n)[sel]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    # a step up starts at the run's first index and a step down at its last, which is where such a slice starts
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


def _page_offset(page: tifffile.TiffPage | tifffile.TiffFrame | None, nbytes: int) -> int | None:
    """The file offset of a page's plane when it is stored as plain rows, one after another, else None."""
    if page is None or not page.keyframe.is_final:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
        return None
    at = int(offsets[0])
    for offset, count in zip(offsets, counts):
        if int(offset) != at:
            return None
        at += int(count)
    return int(offsets[0])


def _voxel_nm(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """What an ImageJ TIFF says of its voxel, in nm per axis: `unit` with X/YResolution (pixels per unit) and
    `spacing`. None without a unit of length: a plain TIFF's resolution tags describe print size, not voxels."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    scale = NM.get(str((meta or {}).get("unit")))
    out: dict[str, float] = {}
    if scale is None:
        return None
    tags = tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    try:
        spacing = float(meta.get("spacing") or 0)
    except (TypeError, ValueError):
        spacing = 0.0
    if spacing > 0:
        out["z"] = spacing * scale
    return out or None


def _file_name(url: str) -> str:
    """The file's name: what follows the last slash of the url (of the member, in `<zip>::<member>`), a query
    left off and its %XX escapes read as the bytes they stand for (`%20` a space)."""
    raw = url.split("::")[-1].split("?")[0].split("#")[0].rstrip("/").split("/")[-1].encode()
    out, i = bytearray(), 0
    while i < len(raw):
        pair = raw[i + 1:i + 3]
        if raw[i:i + 1] == b"%" and len(pair) == 2 and all(c in b"0123456789abcdefABCDEF" for c in pair):
            out.append(int(pair, 16))
            i += 3
        else:
            out.append(raw[i])
            i += 1
    return out.decode("utf-8", "replace")


def _pairs() -> str:
    """The table as lines of an error message: what this snippet reads."""
    lines = []
    for image, (mask, (z, y, x), (my, mx), (dy, dx)) in PAIRS.items():
        lines.append(f"\n  image {image!r} {z}x{y}x{x}\n    mask {mask!r} {z}x{my}x{mx} at dy {dy}, dx {dx}")
    return "".join(lines)


def _open(url: str, io: IO) -> tuple[tifffile.TiffFile, str]:
    try:
        return tifffile.TiffFile(io.open(url)), "plane"
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        return tifffile.TiffFile(io.fetch(url)), "file"


def _check(tif: tifffile.TiffFile, url: str, want: tuple[int, int, int], role: str) -> np.dtype:
    """The stored dtype of series 0 once it is a stack of grey planes of the shape `want` (z, y, x), the one the
    pair's offset was measured on. Raises ValueError for anything else."""
    s = tif.series[0]
    page = s.keyframe
    said = f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} {s.dtype}"
    if page.axes != "YX" or len(s.shape) != 3 or s.axes[0] not in "ZIQ" or tuple(s.shape[1:]) != tuple(page.shape):
        raise ValueError(f"{said}, pages {page.axes!r} {tuple(page.shape)}: {NAME} reads z stacks of one-sample "
                         "planes (ZYX)")
    if tuple(int(n) for n in s.shape) != want:
        raise ValueError(f"{said}: the {role} of this name was {want[0]}x{want[1]}x{want[2]} (z, y, x) when the "
                         f"offset of its pair was measured. A file of another shape is another file, for which "
                         f"{NAME} knows no offset")
    return np.dtype(s.dtype)


def _check_palette(tif: tifffile.TiffFile, url: str) -> None:
    """An image stored as palette indices is read as those indices, which are intensities only where the palette
    is a ramp: every colour channel rising (or level) with the index. Raises ValueError for any other palette."""
    page = tif.pages[0]
    if page.photometric != tifffile.PHOTOMETRIC.PALETTE:
        return
    table = None if page.colormap is None else np.asarray(page.colormap, dtype=np.int64)
    if table is None or table.ndim != 2 or not bool(np.all(np.diff(table, axis=1) >= 0)):
        raise ValueError(f"{url}: the image stores palette indices and its colour map is not a ramp that rises "
                         f"with the index, so an index is not an intensity; {NAME} reads the indices as they are "
                         "and does not apply a colour map")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, an image or a mask of S-BIAD2104 (the raw is the image's url, the "
                         f"label its mask's), got {len(src.urls)}")
    url = src.urls[0]
    name = _file_name(url)
    if name not in PAIRS and name not in MASKS:
        raise ValueError(f"{url}: the file name {name!r} is none of the 20 images and 20 masks of S-BIAD2104 that "
                         f"{NAME} holds a measured offset for. It reads these pairs and no other file, each known "
                         f"by its name (a %20 read as a space):{_pairs()}")
    image = name if name in PAIRS else MASKS[name]
    _mask, (z, y, x), (my, mx), (dy, dx) = PAIRS[image]
    tif, access = _open(url, io)
    try:
        if name in PAIRS:       # an image: the mask's window of it
            dtype = _check(tif, url, (z, y, x), "image")
            _check_palette(tif, url)
            corner = (dy, dx)
        else:                   # a mask: as it is, floats as ids
            stored = _check(tif, url, (z, my, mx), "mask")
            if stored.kind not in "biuf":
                raise ValueError(f"{url}: a mask of dtype {stored} holds no ids")
            dtype = IDS if stored.kind == "f" else stored
            corner = (0, 0)
        voxel = _voxel_nm(tif)
    except Exception:
        tif.close()
        raise
    return _Array(tif, url, access, (z, my, mx), corner, dtype, voxel)
