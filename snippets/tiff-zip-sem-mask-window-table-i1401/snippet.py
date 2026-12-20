"""The FIB-SEM slices and the two paired HR-SEM cross-sections of Zenodo 8350566 (NVP/C sodium-ion battery
particles, `ResearchData.zip`) with their segmentations, each pair on one grid.

A segmentation is a window of its image at a place no file states, so the snippet holds what was measured
on the pixels (README). One array per binding entry, chosen by the member(s) its urls name:

- the 200 slices `FIB-SEM-tomography-imagestack/NVP_8_SV_001..200.tif` (884 x 1024, uint8), as zyx
  (200, 576, 865): plane k is slice k + 1 cut to where the mask's plane k lies on it,
  slice[306 + SHIFT_Y[k] + y, 158 + SHIFT_X[k] + x]. The mask is the slices' bottom-right 578 x 866 corner,
  and from plane to plane it sits up to 2 rows and 1 column off that corner (the slices jitter, the mask
  does not), so the window is held per plane;
- `FinalSegmentation/FIB-SEM_segmented_image_data_3D.tif` (200 x 578 x 866, float32 0 / 127.5 / 255), as zyx
  (200, 576, 865) uint8: 1 where the file holds 255 (NVP), else 0, its last 2 rows and last column left out
  (a shifted window would need them from beyond the slices' edge);
- `HR-SEM-x-sections/NVP2_6500VSz_007.tif` or `..._008.tif` (943 x 1024 RGB with three equal samples, a
  data bar below row 884), as yx uint8: one sample, cut to its segmentation's window;
- `FinalSegmentation/NVP2_6500VSz_007_segmented.tif` or `..._008_segmented.tif` (uint8 255 NVP / 128 pores /
  0 carbon), as yx uint8: 1 where the file holds the value of `params.class`, else 0.

The zip is staged whole with `io.fetch(<zip url>)` and its members are read from the local file: every member
is deflated, and zenodo.org limits requests, so 200 slices are not 200 member reads. A member is known by its
name and must have the shape its window was measured on; anything else is refused with what the snippet reads.
"""
import re
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-zip-sem-mask-window-table-i1401"
Region = dict[str, int | slice]
GLOB_CHARS = "*?["
MASK = np.dtype("uint8")        # what a segmentation is presented as: 1 in the class, 0 outside

# -- the FIB-SEM stack ------------------------------------------------------------------------------------
STACK_DIR = "FIB-SEM-tomography-imagestack/"
STACK_SLICE = re.compile(re.escape(STACK_DIR) + r"NVP_8_SV_(\d{3})\.tif")
STACK_GLOB = STACK_DIR + "NVP_8_SV_*.tif"
STACK_LABEL = "FinalSegmentation/FIB-SEM_segmented_image_data_3D.tif"
PLANES = 200                    # slice files NVP_8_SV_001 ... 200; z index k is file number k + 1
SLICE_YX = (884, 1024)
LABEL_YX = (578, 866)
CORNER = (306, 158)             # mask[k, y, x] lies on slice[CORNER + SHIFT[k] + (y, x)]: the bottom-right corner
STACK_VALUES = (0.0, 127.5, 255.0)      # all the mask file holds; 255 is NVP (FinalSegmentation/Readme.txt)
NVP = 255.0
# Rows and columns by which plane k's window is off CORNER, measured per plane (README, "The per-plane
# shift"). Planes 0 to 4 hold too little NVP to measure (87 to 4,739 voxels) and are bound at the corner.
SHIFT_Y = (
     0,  0,  0,  0,  0,  0,  0,  0,  0,  1, -1,  0,  0,  1,  0, -1,  0,  0,  0,  1,
     0,  0,  0,  0,  1,  0, -1,  1, -1,  1, -1,  1, -1,  1,  0,  0,  0,  0,  0,  0,
     0,  0,  0,  0,  0,  0, -1,  0,  0,  0,  1, -1,  0,  1,  0,  0,  0,  1, -1,  0,
     0,  0,  0,  1,  0,  0,  0,  0,  0, -1,  0,  0,  0,  0,  0,  0,  0,  0, -1,  1,
    -1,  1, -1,  1,  0,  0,  0,  1,  0, -1,  0,  1, -1,  1,  0,  1, -1,  1,  0, -1,
     1,  0,  1,  0,  0,  0,  0,  0,  0,  0, -1,  1, -2,  1, -1,  0,  0,  0,  0,  0,
     0,  1,  0,  0,  0, -1,  1,  0,  0,  0,  1,  0,  0,  0,  2,  0,  0,  0,  0,  0,
     0,  0,  0,  0,  0,  0,  1, -1,  1,  0,  0,  0,  0,  0,  0, -1,  0,  2, -1,  0,
     1,  0,  0,  1,  0, -1,  0,  0,  0,  0,  0,  0,  0,  0, -1,  0,  0,  0,  0,  0,
     0,  0,  0, -1,  0,  0,  0,  0,  1,  0,  1, -1,  0,  1,  0, -1,  0,  0,  1,  0,
)
SHIFT_X = (
     0,  0,  0,  0,  0,  0,  0,  0,  0,  1, -1,  0,  1,  0,  0, -1,  0,  0,  0,  1,
     0,  0,  0,  0,  0,  0, -1,  0,  0,  0,  0,  0, -1,  0,  0,  0,  0,  0,  1, -1,
     0,  1, -1,  0,  0,  0,  0,  0,  0,  0, -1,  0,  0,  0,  0, -1,  1, -1,  0,  0,
     0,  0,  0,  0,  1, -1,  1,  0,  0,  0,  0,  0,  0,  0,  0,  0,  1,  0,  0, -1,
     0,  0,  0,  0,  0,  0,  0, -1,  0,  0,  1, -1,  0,  1,  0,  0,  0, -1,  1,  1,
    -1,  1, -1,  0,  0,  0,  0,  1,  0,  0,  0,  0,  0,  0,  0,  0, -1,  0,  0,  0,
     0,  0,  0,  0,  0,  0,  0,  0,  1,  0,  1,  0, -1,  0,  1,  0,  0,  0,  0,  0,
     0,  1,  0,  0,  0,  0,  0,  0,  1, -1,  1,  0,  0,  0,  0,  0,  0,  0,  0,  0,
     0,  0,  0,  0,  0,  0,  0,  0,  1, -1,  1,  0,  0,  0,  0,  0,  0,  0,  0,  0,
     0,  0,  0,  0,  0, -1,  1,  0, -1,  1,  0,  0, -1,  1,  0,  0,  0,  0,  1,  0,
)
# the rows and columns every plane's window has inside its slice: the mask's, less the largest shift
BOX_YX = (LABEL_YX[0] - max(SHIFT_Y), LABEL_YX[1] - max(SHIFT_X))       # (576, 865)

# -- the HR-SEM cross-sections ----------------------------------------------------------------------------
# image member: (segmentation member, image (y, x), segmentation (y, x), (dy, dx)): segmentation[y, x] lies
# on image[dy + y, dx + x]. Measured (README, "The HR-SEM pairs"); a segmentation has its image's number.
PAIRS: dict[str, tuple[str, tuple[int, int], tuple[int, int], tuple[int, int]]] = {
    "HR-SEM-x-sections/NVP2_6500VSz_007.tif":
        ("FinalSegmentation/NVP2_6500VSz_007_segmented.tif", (943, 1024), (722, 670), (154, 354)),
    "HR-SEM-x-sections/NVP2_6500VSz_008.tif":
        ("FinalSegmentation/NVP2_6500VSz_008_segmented.tif", (943, 1024), (852, 1010), (0, 0)),
}
PAIR_LABELS = {v[0]: k for k, v in PAIRS.items()}
CLASSES = {"nvp": 255, "pores": 128, "carbon": 0}       # FinalSegmentation/Readme.txt
STRAY = 127                     # in 24 and 51 pixels of the two files; no document names it, so it is no class

OFFER = (f"this snippet reads, of Zenodo 8350566's ResearchData.zip: (1) '<zip url>::{STACK_GLOB}', the {PLANES} "
         f"FIB-SEM slices as one zyx stack cut to their mask; (2) '<zip url>::{STACK_LABEL}', that mask (NVP); "
         "(3) one HR-SEM image, " + " or ".join(f"'<zip url>::{k}'" for k in PAIRS) + ", cut to its "
         "segmentation; (4) one HR-SEM segmentation, " + " or ".join(f"'<zip url>::{k}'" for k in PAIR_LABELS)
         + ", with params.class one of " + ", ".join(f"'{k}' (value {v})" for k, v in CLASSES.items())
         + ". HR-SEM-x-sections/NVP2_6500VSz_006.tif has no segmentation in the zip and "
         "FinalSegmentation/NVP2_6500VSz_009_segmented.tif no image, so neither is read")


def _split(url: str) -> tuple[str, str]:
    """(zip url, member or glob) of `<zip url>::<member or glob>`; the "::" is looked for in the path, as the
    harness does."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    if i < 0 or not url[i + 2:]:
        raise ValueError(f"expected <zip url>::<member or glob>, got {url!r}; {OFFER}")
    return url[:i], url[i + 2:]


def _chosen(io: IO, urls: list[str]) -> tuple[str, zipfile.ZipFile, list[str]]:
    """The zip (staged whole, once per job and then from the dataset cache) and the members the urls name,
    sorted: a plain member name, or an fnmatch glob whose `*` crosses `/`."""
    zips = {_split(url)[0] for url in urls}
    if len(zips) != 1:
        raise ValueError(f"the urls name {len(zips)} zips ({sorted(zips)}); an array's members lie in one. {OFFER}")
    zip_url = zips.pop()
    path = io.fetch(zip_url)
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        with open(path, "rb") as fh:
            raise ValueError(f"{zip_url} is not a zip file ({e}); its first bytes: {fh.read(16)!r}") from None
    files = [n for n in archive.namelist() if not n.endswith("/")]
    names: set[str] = set()
    for url in urls:
        pattern = _split(url)[1]
        if any(ch in pattern for ch in GLOB_CHARS):
            matched = [n for n in files if fnmatchcase(n, pattern)]
        else:
            matched = [pattern] if pattern in files else []
        if not matched:
            raise ValueError(f"{zip_url}: no member matches {pattern!r}. {OFFER}")
        names.update(matched)
    return zip_url, archive, sorted(names)


def _decode(archive: zipfile.ZipFile, name: str, where: str, yx: tuple[int, int], samples: int) -> np.ndarray:
    """The one uint8 page of a member, inflated whole (zipfile checks its CRC-32): (y, x), or (y, x, samples)
    for an RGB one. A member of another layout than the one its window was measured on is refused."""
    with tifffile.TiffFile(BytesIO(archive.read(name))) as tif:
        page = tif.pages[0]
        want = yx + ((samples,) if samples > 1 else ())
        if len(tif.pages) != 1 or tuple(page.shape) != want or page.dtype != np.uint8:
            raise ValueError(f"{where} has {len(tif.pages)} pages, the first {page.dtype} {tuple(page.shape)} "
                             f"({page.axes}); uint8 {want} in one page is what its window was measured on. {OFFER}")
        return np.ascontiguousarray(page.asarray())


def _pixel_nm(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size the microscope wrote into the file (FEI tag, [Scan] PixelHeight / PixelWidth, metres)."""
    scan = (tif.fei_metadata or {}).get("Scan") or {}
    try:
        y, x = float(scan["PixelHeight"]) * 1e9, float(scan["PixelWidth"]) * 1e9
    except (KeyError, TypeError, ValueError):
        return None
    return {"y": y, "x": x} if y > 0 and x > 0 else None


def _box(a: np.ndarray, region: Region) -> np.ndarray:
    return np.array(a[region.get("y", slice(None)), region.get("x", slice(None))])


class _Planes:
    """A zyx array read a plane at a time: `_plane(k)` is plane k whole, y by x."""

    axes = "zyx"
    shape: tuple[int, ...] = (PLANES,) + BOX_YX

    def _plane(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: Region) -> np.ndarray:
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return _box(self._plane(range(PLANES)[sel]), region)    # IndexError when out of range, like numpy
        planes = [_box(self._plane(k), region) for k in range(PLANES)[sel]]
        if not planes:
            return np.empty((0,) + BOX_YX, self.dtype)[:, region.get("y", slice(None)), region.get("x", slice(None))]
        return np.stack(planes)


class _Slices(_Planes):
    """The FIB-SEM slices, each cut to its plane's window. The slice decoded last is kept, so the boxes the
    harness asks of one plane decode it once."""

    dtype = np.dtype("uint8")
    access = "plane"            # a slice file is one plane; the zip is local, so a read costs one member's decode

    def __init__(self, zip_url: str, archive: zipfile.ZipFile, names: list[str]) -> None:
        self._zip_url, self._archive, self._names = zip_url, archive, names
        self._last: tuple[int, np.ndarray] | None = None
        self.voxel_size_nm: dict[str, float] | None = None
        for k, name in enumerate(names):    # every slice's header, no pixels: a changed file is found at open
            with archive.open(name) as fh, tifffile.TiffFile(fh, name=name.rsplit("/", 1)[-1]) as tif:
                page = tif.pages[0]
                if len(tif.pages) != 1 or tuple(page.shape) != SLICE_YX or page.dtype != np.uint8:
                    raise ValueError(f"{zip_url} member {name!r} has {len(tif.pages)} pages, the first {page.dtype} "
                                     f"{tuple(page.shape)}; one uint8 page of {SLICE_YX} is what the windows were "
                                     f"measured on. {OFFER}")
                if k == 0:
                    self.voxel_size_nm = _pixel_nm(tif)     # y and x; no file states the slice thickness

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            where = f"{self._zip_url} member {self._names[k]!r}"
            self._last = (k, _decode(self._archive, self._names[k], where, SLICE_YX, 1))
        y, x = CORNER[0] + SHIFT_Y[k], CORNER[1] + SHIFT_X[k]
        return self._last[1][y:y + BOX_YX[0], x:x + BOX_YX[1]]


class _StackMask(_Planes):
    """The FIB-SEM mask. Its member is one deflated stream of 400 MB, which has no way in but from its start:
    the first read inflates it once, plane by plane, and keeps the planes as uint8 (100 MB)."""

    dtype = MASK
    voxel_size_nm = None
    access = "file"

    def __init__(self, zip_url: str, archive: zipfile.ZipFile, name: str) -> None:
        self._where, self._archive, self._name = f"{zip_url} member {name!r}", archive, name
        self._volume: np.ndarray | None = None
        with archive.open(name) as fh:
            head = fh.read(1 << 16)     # the first IFD and ImageJ's description; the other IFDs follow the pixels
        with tifffile.TiffFile(BytesIO(head)) as tif:
            page = tif.pages[0]
            images = (tif.imagej_metadata or {}).get("images")
            self._layout = (tuple(page.shape), np.dtype(page.dtype).newbyteorder(tif.byteorder), images)
            want = (LABEL_YX, np.dtype("float32").newbyteorder(tif.byteorder), PLANES)
            self._offset = int(page.dataoffsets[0])
            if self._layout != want or page.compression != 1 or not page.is_contiguous:
                raise ValueError(f"{self._where}: first page {self._layout[1]} {self._layout[0]}, compression "
                                 f"{int(page.compression)}, ImageJ images={images}; an uncompressed ImageJ stack "
                                 f"of {PLANES} float32 planes of {LABEL_YX} is what the windows were measured on. "
                                 f"{OFFER}")
        self._plane_bytes = LABEL_YX[0] * LABEL_YX[1] * 4
        size = archive.getinfo(name).file_size
        if size < self._offset + PLANES * self._plane_bytes:
            raise ValueError(f"{self._where} is {size} bytes, too short for {PLANES} planes of {LABEL_YX} float32 "
                             f"behind offset {self._offset}")

    def _load(self) -> np.ndarray:
        """An ImageJ stack's planes lie one behind the other from the first page's data offset on."""
        volume = np.empty(self.shape, MASK)
        with self._archive.open(self._name) as fh:
            fh.read(self._offset)
            for k in range(PLANES):
                raw = fh.read(self._plane_bytes)
                if len(raw) != self._plane_bytes:
                    raise ValueError(f"{self._where} ends inside plane {k}")
                plane = np.frombuffer(raw, self._layout[1]).reshape(LABEL_YX)
                known = np.zeros(LABEL_YX, bool)
                for value in STACK_VALUES:
                    known |= plane == value
                if not known.all():
                    other = np.unique(plane[~known])[:6].tolist()
                    raise ValueError(f"{self._where} plane {k} holds values other than {STACK_VALUES} ({other}): it "
                                     "is not the mask this snippet was written on, where 255 is NVP and the 11,564 "
                                     "voxels of 127.5 are in no class")
                volume[k] = (plane == NVP)[:BOX_YX[0], :BOX_YX[1]]
            while fh.read(1 << 20):     # to the member's end, where zipfile checks its CRC-32
                pass
        return volume

    def _plane(self, k: int) -> np.ndarray:
        if self._volume is None:
            self._volume = self._load()
        return self._volume[k]


class _Picture:
    """One HR-SEM image cut to its segmentation's window, or that segmentation as the mask of one class."""

    axes = "yx"
    access = "plane"

    def __init__(self, zip_url: str, archive: zipfile.ZipFile, name: str, value: int | None) -> None:
        self._where, self._archive, self._name, self._value = f"{zip_url} member {name!r}", archive, name, value
        self._picture: np.ndarray | None = None
        image = name if value is None else PAIR_LABELS[name]
        _, self._image_yx, self.shape, self._corner = PAIRS[image]
        self.dtype = np.dtype("uint8") if value is None else MASK
        self.voxel_size_nm: dict[str, float] | None = None
        with archive.open(name) as fh, tifffile.TiffFile(fh, name=name.rsplit("/", 1)[-1]) as tif:
            page = tif.pages[0]     # the header, no pixels
            want = self._image_yx + (3,) if value is None else self.shape
            if len(tif.pages) != 1 or tuple(page.shape) != want or page.dtype != np.uint8:
                raise ValueError(f"{self._where} has {len(tif.pages)} pages, the first {page.dtype} "
                                 f"{tuple(page.shape)}; one uint8 page of {want} is what its window was measured "
                                 f"on. {OFFER}")
            if value is None:
                self.voxel_size_nm = _pixel_nm(tif)

    def _load(self) -> np.ndarray:
        if self._value is not None:
            a = _decode(self._archive, self._name, self._where, self.shape, 1)
            known = np.isin(a, list(CLASSES.values()) + [STRAY])
            if not known.all():
                raise ValueError(f"{self._where} holds values other than {sorted(CLASSES.values()) + [STRAY]} "
                                 f"({np.unique(a[~known])[:6].tolist()}): it is not the segmentation this snippet "
                                 f"was written on ({CLASSES})")
            return (a == self._value).astype(MASK)
        a = _decode(self._archive, self._name, self._where, self._image_yx, 3)
        if not (np.array_equal(a[..., 0], a[..., 1]) and np.array_equal(a[..., 0], a[..., 2])):
            raise ValueError(f"{self._where}: the three samples of its RGB pixels differ, so it is not the grey "
                             "image saved as RGB that its window was measured on")
        (dy, dx), (h, w) = self._corner, self.shape
        return np.ascontiguousarray(a[dy:dy + h, dx:dx + w, 0])

    def read(self, region: Region) -> np.ndarray:
        if self._picture is None:
            self._picture = self._load()
        return _box(self._picture, region)


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"no url. {OFFER}")
    zip_url, archive, names = _chosen(io, list(src.urls))
    cls = src.params.get("class")
    if all(STACK_SLICE.fullmatch(n) for n in names):
        numbers = [int(STACK_SLICE.fullmatch(n).group(1)) for n in names]
        if numbers != list(range(1, PLANES + 1)):
            missing = sorted(set(range(1, PLANES + 1)) - set(numbers))
            raise ValueError(f"{zip_url}: the urls choose {len(numbers)} FIB-SEM slices, numbered {numbers[0]} to "
                             f"{numbers[-1]}" + (f", without {missing[:6]}" + ("..." if len(missing) > 6 else "")
                                                 if missing else "")
                             + f"; the stack is all {PLANES}, NVP_8_SV_001.tif to NVP_8_SV_{PLANES}.tif, because "
                             f"the window is held per plane: give '<zip url>::{STACK_GLOB}'")
        kind = "the FIB-SEM slices"
    elif len(names) == 1 and names[0] == STACK_LABEL:
        kind = "the FIB-SEM mask"
    elif len(names) == 1 and names[0] in PAIRS:
        kind = "an HR-SEM image"
    elif len(names) == 1 and names[0] in PAIR_LABELS:
        if cls not in CLASSES:
            raise ValueError(f"{zip_url} member {names[0]!r} holds three classes and params.class is {cls!r}: "
                             "give one of " + ", ".join(f"'{k}' (the pixels of value {v})" for k, v in CLASSES.items())
                             + f", one binding entry per class; its {STRAY}s (under 60 pixels) are in none")
        return _Picture(zip_url, archive, names[0], CLASSES[cls])
    else:
        shown = ", ".join(map(repr, names[:4])) + (f", ... ({len(names)} members)" if len(names) > 4 else "")
        raise ValueError(f"{zip_url}: the urls choose {shown}, which is not one of the arrays this snippet reads. "
                         f"{OFFER}")
    if cls is not None and not (kind == "the FIB-SEM mask" and cls == "nvp"):
        raise ValueError(f"params.class is {cls!r}, but the urls choose {kind}: class chooses among the three "
                         "values of an HR-SEM segmentation (the FIB-SEM mask has the one class 'nvp'). Leave it out")
    if kind == "the FIB-SEM slices":
        return _Slices(zip_url, archive, names)
    if kind == "the FIB-SEM mask":
        return _StackMask(zip_url, archive, names[0])
    return _Picture(zip_url, archive, names[0], None)
