"""Shards written by appending: zarr reads what the harness wrote, and an index says which chunks it holds."""
import itertools
from pathlib import Path

import numpy as np
import pytest
import zarr

from mia_harness import shard
from mia_harness.shard import ShardWriter, missing_chunks, shard_file, shard_shape

CHUNK = (1, 64, 64)


def sharded(path: Path, shape: tuple[int, ...], dtype: str) -> zarr.Array:
    """An empty zyx array at `path` laid out as a staged level is: a chunk per plane, in shards."""
    return zarr.create_array(path, shape=shape, chunks=CHUNK, shards=shard_shape("zyx", shape, CHUNK), dtype=dtype,
                             compressors=zarr.codecs.ZstdCodec(level=0), zarr_format=3)


def block_of(shape: tuple[int, ...], at: tuple[int, ...], dtype: str) -> tuple[tuple[slice, ...], np.ndarray]:
    """The region of the chunk at `at` inside an array of `shape` (cut at its edge), and values for it."""
    region = tuple(slice(i * c, min((i + 1) * c, n)) for i, c, n in zip(at, CHUNK, shape))
    size = tuple(s.stop - s.start for s in region)
    values = (np.arange(int(np.prod(size))) * 7 + sum(at) * 1000).astype(dtype).reshape(size)
    return region, values


def written_chunks(directory: Path, array: zarr.Array) -> set[tuple[int, ...]]:
    """The chunks the shards under `directory` hold, by their place in the chunk grid."""
    grid = itertools.product(*(range(-(-n // c)) for n, c in zip(array.shape, array.chunks)))
    every = list(grid)
    count = tuple(s // c for s, c in zip(array.shards, array.chunks))
    return set(every) - set(missing_chunks(directory, count, every))


def test_the_shard_of_a_staged_level_is_64_planes_by_4_by_4_chunks_of_one_channel():
    assert shard_shape("czyx", (3, 500, 4000, 4000), (1, 1, 256, 256)) == (1, 64, 1024, 1024)
    assert shard_shape("zyx", (500, 4000, 4000), (1, 256, 256)) == (64, 1024, 1024)


def test_a_shard_is_as_long_as_the_array_where_the_array_has_fewer_chunks():
    assert shard_shape("yx", (600, 700), (256, 256)) == (768, 768)          # 3 chunks a side
    assert shard_shape("zyx", (5, 200, 2000), (1, 256, 256)) == (5, 256, 1024)
    assert shard_shape("cyx", (2, 2000, 2000), (1, 256, 256)) == (1, 1024, 1024)


@pytest.mark.parametrize("dtype", ["uint8", "uint16", "float32", "int64"])
@pytest.mark.parametrize("shape", [(70, 300, 520), (3, 100, 100)])   # edges cut chunks; an array smaller than a shard
def test_zarr_reads_an_appended_shard_value_for_value(tmp_path, dtype, shape):
    array = sharded(tmp_path / "a", shape, dtype)
    grid = [range(-(-n // c)) for n, c in zip(shape, CHUNK)]
    chunks = [at for k, at in enumerate(itertools.product(*grid)) if k % 3 == 0]   # sparse, in every shard
    expected = np.zeros(shape, dtype)
    writer = ShardWriter(tmp_path / "a", array)
    for at in chunks:
        region, values = block_of(shape, at, dtype)
        expected[region] = values
        writer.write(at, values)
    writer.close()
    read = zarr.open_array(tmp_path / "a", mode="r")
    np.testing.assert_array_equal(read[...], expected)
    assert written_chunks(tmp_path / "a", read) == set(chunks)


def test_shards_written_in_turn_are_the_same_with_few_files_open_as_with_all(tmp_path, monkeypatch):
    """Chunks that go round more shards than the writer keeps open: a file is closed and opened again."""
    shape = (130, 300, 520)   # three shards along z, two along x
    chunks = sorted(itertools.product(*(range(-(-n // c)) for n, c in zip(shape, CHUNK))), key=lambda at: at[::-1])
    for name, kept in (("few", 2), ("all", 64)):
        monkeypatch.setattr(shard, "OPEN", kept)
        writer = ShardWriter(tmp_path / name, sharded(tmp_path / name, shape, "uint16"))
        for at in chunks[::2]:
            writer.write(at, block_of(shape, at, "uint16")[1])
            assert len(writer.files) <= kept
        writer.close()
        assert not writer.files
    files = sorted(path.relative_to(tmp_path / "all") for path in (tmp_path / "all" / "c").rglob("*") if path.is_file())
    assert len(files) == 18   # more shards than the two kept open
    for file in files:
        assert (tmp_path / "few" / file).read_bytes() == (tmp_path / "all" / file).read_bytes()
    np.testing.assert_array_equal(zarr.open_array(tmp_path / "few", mode="r")[...],
                                  zarr.open_array(tmp_path / "all", mode="r")[...])


def test_an_unwritten_chunk_is_missing_while_its_neighbours_in_the_shard_are_written(tmp_path):
    array = sharded(tmp_path / "a", (4, 200, 200), "uint8")
    writer = ShardWriter(tmp_path / "a", array)
    for at in [(0, 0, 0), (0, 0, 2), (1, 0, 1)]:
        writer.write(at, block_of(array.shape, at, "uint8")[1])
    writer.close()
    asked = [(0, 0, 0), (0, 0, 1), (0, 0, 2), (1, 0, 1), (3, 3, 3)]
    assert missing_chunks(tmp_path / "a", (4, 4, 4), asked) == [(0, 0, 1), (3, 3, 3)]


def test_a_second_write_of_a_chunk_is_refused(tmp_path):
    array = sharded(tmp_path / "a", (4, 200, 200), "uint8")
    writer = ShardWriter(tmp_path / "a", array)
    block = block_of(array.shape, (1, 0, 0), "uint8")[1]
    writer.write((1, 0, 0), block)
    with pytest.raises(ValueError, match=r"chunk \(1, 0, 0\) .* written twice"):
        writer.write((1, 0, 0), block)
    writer.close()


def test_a_shard_without_its_index_holds_no_chunk(tmp_path):
    """A stage job that was stopped: chunks appended, the index never written."""
    array = sharded(tmp_path / "a", (4, 200, 200), "uint8")
    writer = ShardWriter(tmp_path / "a", array)
    writer.write((0, 0, 0), block_of(array.shape, (0, 0, 0), "uint8")[1])
    assert shard_file(tmp_path / "a", (0, 0, 0)).is_file()
    assert missing_chunks(tmp_path / "a", (4, 4, 4), [(0, 0, 0)]) == [(0, 0, 0)]
    writer.close()
    assert missing_chunks(tmp_path / "a", (4, 4, 4), [(0, 0, 0)]) == []


def test_a_shard_cut_short_or_without_a_file_holds_no_chunk(tmp_path):
    array = sharded(tmp_path / "a", (70, 200, 200), "uint8")   # two shards along z
    writer = ShardWriter(tmp_path / "a", array)
    for at in [(0, 0, 0), (65, 0, 0)]:
        writer.write(at, block_of(array.shape, at, "uint8")[1])
    writer.close()
    first, second = shard_file(tmp_path / "a", (0, 0, 0)), shard_file(tmp_path / "a", (1, 0, 0))
    first.write_bytes(first.read_bytes()[:-1])
    second.unlink()
    assert missing_chunks(tmp_path / "a", (64, 4, 4), [(0, 0, 0), (65, 0, 0)]) == [(0, 0, 0), (65, 0, 0)]
