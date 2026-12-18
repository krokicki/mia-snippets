"""Zarr v3 shards written by appending. A shard is a file that holds the encoded chunks of a box of the chunk
grid, in any order, and ends with its index: per chunk the offset and the length of its bytes (all ones for a
chunk it does not hold), then the CRC-32C of those. The writer adds each chunk to the end of its shard's file as
the chunk is ready and writes the indexes once, when the array is written; the index is also the one place that
says whether a chunk was staged. A shard's file stays open while chunks go into it: on a network filesystem an
open and a close are each a round trip to the server, and a stage writes hundreds of thousands of chunks."""
import struct
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

import google_crc32c
import numpy as np
import zarr
from numcodecs import Zstd

# chunks of a shard along each axis; a change restages every volume. Along t: `shard_shape`
PER_SHARD = {"c": 1, "z": 64, "y": 4, "x": 4}
EMPTY = 2**64 - 1                               # offset and length of a chunk the shard does not hold
# ponytail: the shard files one array's writer keeps open, the least recently written closed first; a stage
# writes a few levels at once and a job has about a thousand descriptors. An order of chunks that goes round more
# shards than this opens a file per chunk, as a writer that kept none open did: one cap shared by the levels, if
# a stage job's writing time shows it
OPEN = 64


def shard_shape(axes: str, shape: tuple[int, ...], chunks: tuple[int, ...]) -> tuple[int, ...]:
    """The shard of an array, in voxels: PER_SHARD chunks along each axis, or as many as the array has where it
    has fewer. Along t it is one frame in an array with z and as many frames as planes along z in one without:
    a shard holds 64 chunks along the axis before y, so a movie is laid out as a stack is."""
    per = PER_SHARD | {"t": 1 if "z" in axes else PER_SHARD["z"]}
    return tuple(chunk * min(per[axis], -(-size // chunk)) for axis, size, chunk in zip(axes, shape, chunks))


def shard_file(directory: Path, shard: tuple[int, ...]) -> Path:
    """The file of the shard at `shard` of the shard grid, under an array's directory."""
    return directory.joinpath("c", *map(str, shard))


class ShardWriter:
    """Writes the chunks of one array, created with shards and with the codecs bytes then zstd, into its shard
    files under `directory`. Holds each shard's index, at most OPEN shard files open, and no chunk beyond
    what a file's buffer keeps until it is closed."""

    def __init__(self, directory: Path, array: zarr.Array):
        self.directory = directory
        self.chunk = array.chunks
        self.count = tuple(shard // chunk for shard, chunk in zip(array.shards, array.chunks))
        self.dtype = array.dtype.newbyteorder("<")
        self.fill = array.fill_value
        self.codec = Zstd(level=0)
        self.indexes: dict[tuple[int, ...], np.ndarray] = {}
        self.files: OrderedDict[tuple[int, ...], BinaryIO] = OrderedDict()   # the open shard files, oldest first

    def _file(self, shard: tuple[int, ...]) -> BinaryIO:
        """The file of `shard`, open for appending: the one already open, or opened in place of the one written
        longest ago once OPEN are open."""
        if shard in self.files:
            self.files.move_to_end(shard)
            return self.files[shard]
        if len(self.files) >= OPEN:
            self.files.popitem(last=False)[1].close()
        file = shard_file(self.directory, shard)
        file.parent.mkdir(parents=True, exist_ok=True)
        handle = self.files[shard] = file.open("ab")
        return handle

    def write(self, at: tuple[int, ...], block: np.ndarray) -> None:
        """Add the chunk at `at` of the chunk grid. `block` is the chunk's part inside the array: a chunk on the
        array's edge is stored whole, the rest of it the fill value. A chunk is written once."""
        shard = tuple(i // n for i, n in zip(at, self.count))
        index = self.indexes.setdefault(shard, np.full(self.count + (2,), EMPTY, dtype="<u8"))
        inner = tuple(i % n for i, n in zip(at, self.count))
        if index[inner][0] != EMPTY:
            raise ValueError(f"chunk {at} of {self.directory} written twice: the plan names a chunk once")
        whole = np.full(self.chunk, self.fill, dtype=self.dtype)
        whole[tuple(slice(0, n) for n in block.shape)] = block
        data = self.codec.encode(whole.tobytes())
        handle = self._file(shard)
        index[inner] = (handle.tell(), len(data))
        handle.write(data)

    def close(self) -> None:
        """End every shard with its index and the index's checksum, and close its file. A shard is complete only
        then."""
        for shard, index in self.indexes.items():
            table = index.tobytes()
            self._file(shard).write(table + struct.pack("<I", google_crc32c.value(table)))
        while self.files:
            self.files.popitem()[1].close()
        self.indexes = {}


def read_index(file: Path, count: tuple[int, ...]) -> np.ndarray | None:
    """The index of the shard in `file`, one (offset, length) per chunk of its `count` chunks a side; None when
    there is no file or it does not end with an index that passes its checksum (a shard that was never
    completed, or was cut short)."""
    size = int(np.prod(count)) * 16 + 4
    try:
        with file.open("rb") as handle:
            if handle.seek(0, 2) < size:
                return None
            handle.seek(-size, 2)
            tail = handle.read(size)
    except FileNotFoundError:
        return None
    if google_crc32c.value(tail[:-4]) != struct.unpack("<I", tail[-4:])[0]:
        return None
    return np.frombuffer(tail[:-4], dtype="<u8").reshape(count + (2,))


def missing_chunks(directory: Path, count: tuple[int, ...], chunks: Iterable[tuple[int, ...]]) -> list[tuple[int, ...]]:
    """Those of `chunks` (places in the chunk grid) that the shards under `directory` do not hold, in the order
    asked: one read of the index per shard they lie in."""
    indexes: dict[tuple[int, ...], np.ndarray | None] = {}
    missing = []
    for at in chunks:
        shard = tuple(i // n for i, n in zip(at, count))
        if shard not in indexes:
            indexes[shard] = read_index(shard_file(directory, shard), count)
        index = indexes[shard]
        if index is None or index[tuple(i % n for i, n in zip(at, count))][0] == EMPTY:
            missing.append(at)
    return missing
