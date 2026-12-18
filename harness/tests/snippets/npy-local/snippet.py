"""TEST ONLY: a .npy array from params.path (local, bypasses io) or from urls[0] through io."""
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1


class _Npy:
    voxel_size_nm = None

    def __init__(self, data: np.ndarray, axes: str, access: str, boxes_only: bool = False, log: str | None = None,
                 scales: list | None = None):
        self.data, self.axes, self.shape, self.dtype, self.access = data, axes, data.shape, data.dtype, access
        self.boxes_only, self.log = boxes_only, log
        if scales:
            self.scales = scales

    def read(self, region):
        if self.boxes_only and all(region.get(a, slice(None)) == slice(None) for a in "yx"):
            raise ValueError("this reader serves boxes, not whole planes")
        if "t" in self.axes and not isinstance(region.get("t"), int):
            raise ValueError(f"a reader is asked for one frame a read, not {region.get('t')!r}")
        if self.log:   # the frame of every read, a line each
            with open(self.log, "a") as lines:
                lines.write(f"{region.get('t')}\n")
        return np.asarray(self.data[tuple(region.get(a, slice(None)) for a in self.axes)])


class _Planes:
    """A .npy read one z plane per request, by range: what the reader of a tiled or chunked format does."""
    voxel_size_nm = None

    def __init__(self, io: IO, url: str, axes: str | None, access: str, scales: list | None = None):
        self._io, self._url, self.access = io, url, access
        if scales:
            self.scales = scales
        with io.open(url) as fh:
            np.lib.format.read_magic(fh)
            self.shape, _, self.dtype = np.lib.format.read_array_header_1_0(fh)
            self._offset = fh.tell()
        self.axes = axes or "zyx"

    def read(self, region):
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        size = int(np.prod(self.shape[1:])) * self.dtype.itemsize
        reads = [(self._url, self._offset + k * size, self._offset + (k + 1) * size)
                 for k in (range(*z.indices(self.shape[0])) if isinstance(z, slice) else [z])]
        many = getattr(self._io, "read_many", None)   # a harness pinned before it has none (SPEC §2)
        bodies = many(reads) if many else [self._one(*read) for read in reads]
        planes = [np.frombuffer(body, self.dtype).reshape(self.shape[1:])[tuple(rest)] for body in bodies]
        return np.stack(planes) if isinstance(z, slice) else planes[0]

    def _one(self, url: str, start: int, end: int) -> bytes:
        with self._io.open(url) as fh:
            fh.seek(start)
            return fh.read(end - start)


def open_array(src: Source, io: IO) -> Array:
    axes, access, scales = src.params.get("axes"), src.params.get("access", "chunk"), src.params.get("scales")
    if src.params.get("lazy"):
        return _Planes(io, src.params.get("url") or src.urls[0], axes, access, scales)
    if "path" in src.params:   # `whole`: all of it in memory, as a reader that decodes a whole page takes it
        data = np.load(src.params["path"], mmap_mode=None if src.params.get("whole") else "r")
    else:
        try:
            with io.open(src.urls[0]) as fh:   # ponytail: reads the whole file at open; fine for a test snippet
                data = np.load(fh)
        except NeedsFetch:                     # a server that ignores Range: the file whole, as real readers do
            data = np.load(io.fetch(src.urls[0]), mmap_mode="r")
    return _Npy(data, axes or {2: "yx", 3: "zyx"}[data.ndim], access, bool(src.params.get("boxes_only")),
                src.params.get("log"), scales)
