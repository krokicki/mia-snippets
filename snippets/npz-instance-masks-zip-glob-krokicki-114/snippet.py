"""Instance masks kept as NumPy `.npz` files, one file per image, chosen by glob from the members of a zip: the
masks of one class merged into one plane of instance ids per file, one file per z plane.

Each `.npz` holds `masks`, a stack (instances, height, width) with one binary mask per object, and
`class_labels`, one string per instance. `params.class` names the class to read: the pixels of instance k of the
stack (counted from 0) get the id k + 1 where its class is the one asked for, and 0 is background. A file with no
instance of the class, or with none at all (an empty `masks`), is a plane of zeros.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another);
`params.glob` picks the `.npz` members inside it, sorted by name. `open_array` reads each zip's directory and the
files up to the first one that holds the class (their `class_labels` and the header of `masks`, no mask);
`read` inflates the masks of the planes it is asked for.
"""
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MASKS, LABELS = "masks", "class_labels"     # the two arrays of a file; an .npz member is `<key>.npy`
MAX_ID = 65535                              # ids are uint16
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0}

File = tuple[ZipFile, str, str]     # (open zip, its url, member name)


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _header(fp: BinaryIO) -> tuple[tuple[int, ...], bool, np.dtype]:
    """(shape, fortran order, dtype) of the .npy stream `fp`, which is left at the first byte of its data."""
    version = np.lib.format.read_magic(fp)
    if version not in HEADERS:
        raise ValueError(f"is .npy version {version[0]}.{version[1]}; this snippet reads 1.0 and 2.0")
    shape, fortran, dtype = HEADERS[version](fp)
    return tuple(int(n) for n in shape), bool(fortran), np.dtype(dtype)


def _offers(npz: ZipFile) -> str:
    """What an .npz holds, for an error: each array's key, dtype and shape."""
    out = []
    for member in npz.namelist():
        try:
            with npz.open(member) as fp:
                shape, _, dtype = _header(fp)
            out.append(f"{member.removesuffix('.npy')!r} ({dtype} {shape})")
        except Exception:               # not an .npy member: named as it is
            out.append(repr(member))
    return ", ".join(out) or "nothing"


class _Npz:
    """One file: its class labels and the shape of its masks, read without inflating a mask."""

    def __init__(self, f: File):
        self.name = _name(f)
        data = f[0].read(f[2])          # zipfile inflates the member and checks its CRC
        try:
            self._zip = ZipFile(BytesIO(data))
        except BadZipFile:
            raise ValueError(f"{self.name} is not an .npz file (a zip of .npy arrays); it starts "
                             f"{data[:8]!r}") from None
        missing = [k for k in (MASKS, LABELS) if f"{k}.npy" not in self._zip.namelist()]
        if missing:
            raise ValueError(f"{self.name} has no array {' or '.join(map(repr, missing))}; this snippet reads "
                             f"{MASKS!r} (instances, height, width) and {LABELS!r} (one string per instance). "
                             f"The file holds: {_offers(self._zip)}")
        try:
            with self._zip.open(f"{LABELS}.npy") as fp:
                labels = np.lib.format.read_array(fp, allow_pickle=False)
            with self._zip.open(f"{MASKS}.npy") as fp:
                self.shape, self._fortran, self._dtype = _header(fp)
        except ValueError as e:         # an object array (pickled), a damaged header
            raise ValueError(f"{self.name}: {e}") from None
        if labels.size and (labels.ndim != 1 or labels.dtype.kind not in "US"):
            raise ValueError(f"{self.name}: {LABELS!r} is {labels.dtype} {labels.shape}, not one string per "
                             "instance")
        # a file without objects holds two empty arrays (np.array([]): float64, shape (0,))
        self.labels: list[str] = [v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
                                  for v in labels.tolist()] if labels.size else []
        count = int(np.prod(self.shape)) if self.shape else 1
        if not self.labels:
            if count:
                raise ValueError(f"{self.name}: {MASKS!r} is {self._dtype} {self.shape} but {LABELS!r} is empty")
            self.plane: tuple[int, int] | None = None       # no object, and no height and width either
            return
        if len(self.shape) != 3 or self.shape[0] != len(self.labels):
            raise ValueError(f"{self.name}: {MASKS!r} is {self._dtype} {self.shape} and {LABELS!r} has "
                             f"{len(self.labels)} entries; expected (instances, height, width) with one label per "
                             "instance")
        if self._dtype.kind not in "bui":
            raise ValueError(f"{self.name}: {MASKS!r} is {self._dtype}, not a boolean or integer mask stack")
        if len(self.labels) > MAX_ID:
            raise ValueError(f"{self.name}: {len(self.labels)} instances, more than the {MAX_ID} ids of uint16")
        self.plane = (self.shape[1], self.shape[2])

    def ids(self, cls: str) -> np.ndarray:
        """(height, width) uint16: k + 1 on the pixels of mask k, for the masks whose label is `cls`; where masks
        overlap, the one covering fewer pixels is on top (of two that cover as many, the later one)."""
        assert self.plane is not None
        h, w = self.plane
        out = np.zeros((h, w), np.uint16)
        want = [k for k, label in enumerate(self.labels) if label == cls]
        if not want:
            return out
        if self._fortran:
            raise ValueError(f"{self.name}: {MASKS!r} is stored in Fortran order; this snippet reads C-ordered "
                             "stacks, one mask after the other")
        area = np.zeros((h, w), np.int64)   # how many pixels the mask on top of each pixel covers
        size = h * w * self._dtype.itemsize
        with self._zip.open(f"{MASKS}.npy") as fp:
            _header(fp)
            for k in range(want[-1] + 1):   # a deflate stream has no index: the masks before a wanted one are
                buf = fp.read(size)         # inflated too, the ones after the last wanted are not
                if len(buf) != size:
                    raise ValueError(f"{self.name}: {MASKS!r} ends inside mask {k} of {len(self.labels)}")
                if self.labels[k] != cls:
                    continue
                mask = np.frombuffer(buf, self._dtype).reshape(h, w) != 0
                rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
                if not rows.size:
                    continue                # a mask that covers nothing
                box = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
                mask, n = mask[box], int(np.count_nonzero(mask))
                top = mask & ((area[box] == 0) | (area[box] >= n))
                out[box][top] = k + 1
                area[box][top] = n
        return out


class _Planes:
    def __init__(self, files: list[File], cls: str | None):
        self._files, self._cls = files, cls or ""
        self._last: tuple[int, np.ndarray] | None = None    # the last plane merged: patches of one plane follow
        self._plane_shape = self._find(cls)     # raises without a class, or with one that no file holds
        self.axes = ("z" if len(files) > 1 else "") + "yx"
        self.shape = ((len(files),) if len(files) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint16)
        self.voxel_size_nm = None       # an .npz of masks has no calibration
        self.access = "plane"           # one file per plane: any y/x region costs inflating that file's masks

    def _find(self, cls: str | None) -> tuple[int, int]:
        """(height, width) of the first file that holds an instance of `cls`. Files are read in order up to that
        one; when none holds it (or no class was given) all were read, and the error lists their classes."""
        held: dict[str, list[int]] = {}     # class -> [instances, files]
        empty = 0
        for f in self._files:
            npz = _Npz(f)
            if cls is not None and cls in npz.labels:
                assert npz.plane is not None
                return npz.plane
            empty += not npz.labels
            for label in dict.fromkeys(npz.labels):
                n = held.setdefault(label, [0, 0])
                n[0], n[1] = n[0] + npz.labels.count(label), n[1] + 1
        offers = ", ".join(f"{label!r} ({n[0]} instances in {n[1]} files)" for label, n in sorted(held.items()))
        what = (f"params.class {cls!r} labels no instance in the {len(self._files)} files of this array. They"
                if cls is not None else "params.class is required: the class whose masks to read, as class_labels "
                f"spells it. The {len(self._files)} files of this array")
        raise ValueError(f"{what} hold: {offers or 'no class'}; {empty} files hold no instance")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[idx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) ids, checked against the array's height and width."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        npz = _Npz(self._files[k])
        if npz.plane is None:           # a file without objects: nothing says its size, the plane is empty
            a = np.zeros(self._plane_shape, self.dtype)
        elif npz.plane != self._plane_shape:
            raise ValueError(f"{npz.name}: its masks are {npz.plane} (height, width), the array's are "
                             f"{self._plane_shape}; all files of one array must agree")
        else:
            a = npz.ids(self._cls)
        self._last = (k, a)
        return a


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(names: list[str]) -> str:
    """What a zip holds, for an error: its members as `<folder>/*.<extension>` patterns with their counts."""
    counts: dict[str, int] = {}
    for n in names:
        folder, _, base = n.rpartition("/")
        pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
        counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    return ", ".join(shown[:20]) + (f", ... ({len(shown) - 20} more)" if len(shown) > 20 else "")


def open_array(src: Source, io: IO) -> Array:
    glob, cls = src.params.get("glob"), src.params.get("class")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'masks/*.npz', got {glob!r}")
    if cls is not None and (not isinstance(cls, str) or not cls):
        raise ValueError(f"params.class must be a class name as the files' class_labels spell it, got {cls!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the .npz files (at most one '::'); the "
                             "pattern for the files inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches {glob!r}; the zip holds: {_folders(members)}")
        files += [(z, url, n) for n in names]
    if not files:
        raise ValueError("the binding names no zip")
    return _Planes(files, cls)
