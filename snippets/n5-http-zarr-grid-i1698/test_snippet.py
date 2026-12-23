"""Tests of this snippet's block cache (issue 1698). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/n5-http-zarr-grid-i1698/test_snippet.py

All but the last run without a network, on N5 stores held in memory behind a stand-in for `io`. The last reads the
dataset the snippet was written for and runs only when the job may reach its host:

    MIA_HARNESS_ALLOWED_HOSTS=janelia-cosem-datasets.s3.amazonaws.com pixi run python -m pytest -s <this file>

MIA_SNIPPET_PY names another snippet.py to run the same tests on. On n5-http-zarr-grid-i1282's the tests marked
"fails on i1282" raise KeyError, the defect this snippet corrects.
"""
import importlib.util
import io as bytesio
import json
import os
import struct
from pathlib import Path
from types import ModuleType
from typing import Callable, Iterator

import numpy as np
import pytest

from mia_harness.api import Source

SNIPPET = Path(os.environ.get("MIA_SNIPPET_PY") or Path(__file__).with_name("snippet.py"))
N5, GRID = "http://store/label.n5/s0", "http://store/raw.zarr/em/s0"
HOST = "janelia-cosem-datasets.s3.amazonaws.com"
BUCKET = f"https://{HOST}/jrc_dauer-larva"


@pytest.fixture
def mod() -> ModuleType:
    spec = importlib.util.spec_from_file_location("snippet_under_test", SNIPPET)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NotThere(Exception):
    """What `io` raises for a 404: its HTTP client's status error, told by `response.status_code`."""

    def __init__(self, url: str):
        super().__init__(f"404 for {url}")
        self.response = type("Response", (), {"status_code": 404})()


class MemoryIO:
    """A stand-in for `io` over objects held in memory: `files` by url, else `make(url)`, None for a 404.
    `asked` lists every object asked for, in order."""

    def __init__(self, files: dict[str, bytes], make: Callable[[str], bytes | None] | None = None):
        self.files, self.make, self.asked = files, make, []

    def _get(self, url: str) -> bytes | None:
        self.asked.append(url)
        return self.files[url] if url in self.files else self.make(url) if self.make else None

    def open(self, url: str) -> bytesio.BytesIO:
        data = self._get(url)
        if data is None:
            raise NotThere(url)
        return bytesio.BytesIO(data)

    def read_many(self, reads: list[str]) -> list[bytes | None]:
        return [self._get(url) for url in reads]


class OneAtATimeIO(MemoryIO):
    """A harness pinned before `io.read_many`."""
    read_many = None


def value(z: np.ndarray, y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """The stored voxel at (z, y, x) of every synthetic dataset here: never 0, and no two neighbours alike."""
    return ((z * 131 + y * 31 + x * 7) % 65500 + 1).astype(np.uint16)


def block(name: str, size: tuple[int, int, int]) -> bytes:
    """The N5 block object `name` (x/y/z) of blocks of `size` (z, y, x): header, then big-endian voxels, x fastest."""
    bx, by, bz = (int(k) for k in name.split("/"))
    z, y, x = np.ogrid[bz * size[0]:(bz + 1) * size[0], by * size[1]:(by + 1) * size[1], bx * size[2]:(bx + 1) * size[2]]
    return struct.pack(">HH3I", 0, 3, *reversed(size)) + value(z, y, x).astype(">u2").tobytes()


def store(stored: tuple[int, int, int], size: tuple[int, int, int], grid: tuple[int, int, int],
          holes: frozenset[str] = frozenset(), kind: type = MemoryIO) -> MemoryIO:
    """An N5 dataset of `stored` (z, y, x) voxels at 40 x 40 x 70 nm in blocks of `size`, every block but `holes`
    made when it is asked for, and the OME-Zarr v2 level array of `grid` (z, y, x) voxels at 4 x 4 x 70 nm it is
    placed on, with the transforms of jrc_dauer-larva: grid (z, y, x) reads stored (z + 1, (y + 3) // 10,
    (x + 3) // 10)."""
    group = GRID.rpartition("/")[0]
    axes = [{"name": a, "type": "space", "unit": "nanometer"} for a in "zyx"]
    files = {
        f"{N5}/attributes.json": json.dumps({
            "dimensions": list(reversed(stored)), "blockSize": list(reversed(size)), "dataType": "uint16",
            "compression": {"type": "raw"},
            "transform": {"axes": ["z", "y", "x"], "scale": [70.0, 40.0, 40.0], "translate": [-70.0, 4.5, 4.5],
                          "units": ["nm", "nm", "nm"]}}).encode(),
        f"{GRID}/.zarray": json.dumps({"zarr_format": 2, "shape": list(grid), "chunks": [64, 64, 64], "dtype": "|u1",
                                       "compressor": None, "fill_value": 0, "order": "C", "filters": None}).encode(),
        f"{group}/.zattrs": json.dumps({"multiscales": [{"version": "0.4", "axes": axes, "datasets": [{
            "path": "s0", "coordinateTransformations": [{"type": "scale", "scale": [70.0, 4.0, 4.0]},
                                                        {"type": "translation", "translation": [0.0, 0.0, 0.0]}]}]}]}
                                       ).encode()}

    def make(url: str) -> bytes | None:
        name = url[len(N5) + 1:]
        return None if not url.startswith(N5 + "/") or name in holes else block(name, size)

    return kind(files, make)


def placed(mod: ModuleType, io: MemoryIO):
    return mod.open_array(Source((f"{N5}/attributes.json",), {"grid": f"{GRID}/.zarray", "residual": 0.375}), io)


def expected(a, region: dict, stored: tuple[int, int, int], size: tuple[int, int, int],
             holes: frozenset[str] = frozenset()) -> np.ndarray:
    """What `region` of the placed array holds, computed voxel by voxel from the placement the issue states."""
    picks = [np.arange(n)[region[axis]].reshape(-1) for axis, n in zip("zyx", a.shape)]
    z, y, x = np.meshgrid(picks[0] + 1, (picks[1] + 3) // 10, (picks[2] + 3) // 10, indexing="ij", sparse=True)
    inside = (z < stored[0]) & (y < stored[1]) & (x < stored[2])
    for name in holes:
        bx, by, bz = (int(k) for k in name.split("/"))
        inside = inside & ~((z // size[0] == bz) & (y // size[1] == by) & (x // size[2] == bx))
    out = np.where(inside, value(z, y, x), 0).astype(np.uint16)
    return out[tuple(slice(None) if isinstance(region[axis], slice) else 0 for axis in "zyx")]


def held(a) -> int:
    return sum(b.nbytes for b in a._cache.values())


def blocks_asked(io: MemoryIO) -> list[str]:
    return [url[len(N5) + 1:] for url in io.asked if url.startswith(N5 + "/") and not url.endswith(".json")]


def one_block(bz: int, by: int, bx: int, size: tuple[int, int, int]) -> dict:
    """A region of the placed grid that lies in the stored block (bz, by, bx) alone."""
    return {"z": bz * size[0] + 1, "y": slice(by * size[1] * 10 + 20, by * size[1] * 10 + 40),
            "x": slice(bx * size[2] * 10 + 20, bx * size[2] * 10 + 40)}


# a small dataset of many blocks: stored z 20, y 24, x 40 in blocks of 4 x 8 x 8 (75 blocks of 512 bytes)
STORED, SIZE, SHAPE = (20, 24, 40), (4, 8, 8), (19, 245, 405)
CAP = 4 * 512       # the cache keeps four blocks: far below the blocks of two reads
HOLES = frozenset({"1/1/1", "3/2/2"})


@pytest.mark.parametrize("kind", [MemoryIO, OneAtATimeIO])
def test_a_block_held_from_an_earlier_read_is_there_for_the_whole_batch(mod, monkeypatch, kind):
    """Fails on i1282 (KeyError: '2/1/2'). Region A leaves block 2/1/2 in the cache, three more blocks fill it to
    the cap, and the next read's batch lists 2/1/1, which is not held, before 2/1/2, the least recently used."""
    monkeypatch.setattr(mod, "CACHE_BYTES", CAP)
    io = store(STORED, SIZE, SHAPE, kind=kind)
    a = placed(mod, io)
    assert (a.axes, a.shape, a.dtype) == ("zyx", SHAPE, np.dtype("uint16"))
    first = {"z": 7, "y": slice(77, 157), "x": slice(157, 237)}                 # stored z 8, y 8..15, x 16..23
    assert np.array_equal(a.read(first), expected(a, first, STORED, SIZE))
    for bx in (3, 4, 0):
        region = one_block(2, 1, bx, SIZE)
        assert np.array_equal(a.read(region), expected(a, region, STORED, SIZE))
        assert held(a) <= CAP
    assert list(a._cache) == ["2/1/2", "3/1/2", "4/1/2", "0/1/2"] and held(a) == CAP
    box = {"z": slice(3, 11), "y": slice(77, 157), "x": slice(157, 237)}        # stored z 4..11: blocks 2/1/1, 2/1/2
    assert np.array_equal(a.read(box), expected(a, box, STORED, SIZE))
    assert held(a) <= CAP
    assert blocks_asked(io) == ["2/1/2", "3/1/2", "4/1/2", "0/1/2", "2/1/1"]    # 2/1/2 was held: not read again


def test_the_failed_read_as_numbers(mod):
    """Fails on i1282 (KeyError: '53/6/2'). The dataset's dimensions, blocks and cap: block 53/6/2 is held, 127
    more make 128 decoded blocks, then the box of 32 planes over stored z 60..91, y 768..895, x 6784..6911."""
    stored, size, shape = (581, 2203, 14018), (32, 128, 128), (581, 22032, 140184)
    io = store(stored, size, shape)
    a = placed(mod, io)
    assert a.shape == shape and a.voxel_size_nm == {"z": 70.0, "y": 4.0, "x": 4.0}
    first = {"z": 63, "y": slice(7677, 8957), "x": slice(67837, 69117)}
    assert np.array_equal(a.read(first), expected(a, first, stored, size))
    for by, bx in [(by, bx) for by in (6, 7) for bx in range(1, 100) if (by, bx) != (6, 53)][:127]:
        region = one_block(2, by, bx, size)
        assert np.array_equal(a.read(region), expected(a, region, stored, size))
    assert len(a._cache) == 128 and next(iter(a._cache)) == "53/6/2" and held(a) == mod.CACHE_BYTES
    box = {"z": slice(59, 91), "y": slice(7677, 8957), "x": slice(67837, 69117)}
    got = a.read(box)
    assert got.shape == (32, 1280, 1280) and np.array_equal(got, expected(a, box, stored, size))
    assert blocks_asked(io)[-1] == "53/6/1" and blocks_asked(io).count("53/6/2") == 1
    assert held(a) <= mod.CACHE_BYTES
    for k in (0, 4, 5, 31):                                                     # 63 is the first plane of 53/6/2
        assert np.array_equal(a.read(box | {"z": 59 + k}), got[k])


def fill(a, stored: tuple[int, int, int], size: tuple[int, int, int]) -> None:
    """Reads until the cache has been filled and blocks dropped from it, some under the boxes of BOXES."""
    for bz, by, bx in [(1, 1, 2), (2, 0, 1), (0, 1, 1), (3, 2, 4), (4, 2, 0), (2, 1, 3), (1, 0, 4), (2, 1, 2)]:
        region = one_block(bz, by, bx, size)
        assert np.array_equal(a.read(region), expected(a, region, stored, size, HOLES))
    assert held(a) == CAP


BOXES = {
    "across a z block boundary": {"z": slice(6, 9), "y": slice(90, 150), "x": slice(170, 230)},
    "across block boundaries in z, y and x": {"z": slice(2, 12), "y": slice(60, 200), "x": slice(100, 331)},
    "the whole grid": {"z": slice(None), "y": slice(None), "x": slice(None)},
    "a step of 2 along z": {"z": slice(1, 17, 2), "y": slice(60, 200), "x": slice(100, 331)},
    "a step of 3 along z, y and x": {"z": slice(0, 19, 3), "y": slice(5, 240, 3), "x": slice(11, 400, 3)},
    "a step of 4 along z, a block apart": {"z": slice(3, 19, 4), "y": slice(77, 157), "x": slice(0, 405)},
}


@pytest.mark.parametrize("kind", [MemoryIO, OneAtATimeIO])
@pytest.mark.parametrize("cache", ["cold", "filled and evicted", "after its planes"])
@pytest.mark.parametrize("box", BOXES)
def test_a_box_of_planes_is_its_planes_read_one_at_a_time(mod, monkeypatch, box, cache, kind):
    """With grid set (factors z 1, y 10, x 10), a cap of four blocks and two blocks that were never written: the
    box, the same planes read alone, and the placement computed voxel by voxel are the same. The boxes that span
    more than four blocks fail on i1282 (KeyError), in the box or in a plane after it."""
    monkeypatch.setattr(mod, "CACHE_BYTES", CAP)
    region = BOXES[box]
    io = store(STORED, SIZE, SHAPE, HOLES, kind)
    a = placed(mod, io)
    if cache == "filled and evicted":
        fill(a, STORED, SIZE)
    planes = range(SHAPE[0])[region["z"]]
    alone = [a.read(region | {"z": z}) for z in planes] if cache == "after its planes" else None
    got = a.read(region)
    assert held(a) <= CAP
    assert got.shape[0] == len(planes) > 1 and got.any()
    assert np.array_equal(got, expected(a, region, STORED, SIZE, HOLES))
    alone = alone or [a.read(region | {"z": z}) for z in planes]
    for k in range(len(planes)):
        assert np.array_equal(got[k], alone[k]), f"plane {planes[k]} read alone is not plane {k} of the box"
    assert held(a) <= CAP
    assert not HOLES & set(a._cache) and all(blocks_asked(io).count(name) <= 1 for name in HOLES)


def test_the_bound_holds_between_reads_and_a_dropped_block_is_read_again(mod, monkeypatch):
    monkeypatch.setattr(mod, "CACHE_BYTES", CAP)
    io = store(STORED, SIZE, SHAPE, HOLES)
    a = placed(mod, io)
    whole = {"z": slice(None), "y": slice(None), "x": slice(None)}
    assert np.array_equal(a.read(whole), expected(a, whole, STORED, SIZE, HOLES))
    assert held(a) <= CAP and len(a._cache) == 4
    asked = blocks_asked(io)
    assert sorted(asked) == sorted({f"{x}/{y}/{z}" for x in range(5) for y in range(3) for z in range(5)})
    region = one_block(0, 0, 0, SIZE)                       # dropped long since: fetched and decoded again
    assert "0/0/0" not in a._cache
    assert np.array_equal(a.read(region), expected(a, region, STORED, SIZE))
    assert blocks_asked(io)[len(asked):] == ["0/0/0"] and held(a) <= CAP
    hole = one_block(1, 1, 1, SIZE)                         # known not to be there: 0 at no request
    assert not a.read(hole).any() and blocks_asked(io)[len(asked):] == ["0/0/0"]


def test_a_block_neither_held_nor_fetched_is_read_instead_of_raising(mod, monkeypatch):
    """The lookup of one block, given a batch's fetch that does not hold it (it was dropped in between)."""
    monkeypatch.setattr(mod, "CACHE_BYTES", CAP)
    io = store(STORED, SIZE, SHAPE, HOLES)
    a = placed(mod, io)
    z, y, x = np.ogrid[8:12, 8:16, 16:24]
    assert np.array_equal(a._block((2, 1, 2), "2/1/2", {}), value(z, y, x))
    assert a._block((1, 1, 1), "1/1/1", {}) is None and blocks_asked(io) == ["2/1/2", "1/1/1"]
    assert list(a._cache) == ["2/1/2"]


def test_a_batch_is_no_more_blocks_than_the_cache_keeps(mod, monkeypatch):
    """What a read holds at once is bounded too: the cache and one batch of at most as many blocks."""
    monkeypatch.setattr(mod, "CACHE_BYTES", CAP)
    io = store(STORED, SIZE, SHAPE)
    a = placed(mod, io)
    batches: list[int] = []
    many = io.read_many
    io.read_many = lambda reads: batches.append(len(reads)) or many(reads)
    whole = {"z": slice(None), "y": slice(None), "x": slice(None)}
    assert np.array_equal(a.read(whole), expected(a, whole, STORED, SIZE))
    assert sum(batches) == 75 and max(batches) == 4
    monkeypatch.setattr(mod, "CACHE_BYTES", 100)            # less than one block: one at a time, the last one kept
    assert np.array_equal(a.read(whole), expected(a, whole, STORED, SIZE))
    assert len(a._cache) == 1


def _nuclei(mod: ModuleType, io, shape: tuple[int, int, int], wanted: int,
            notes: list[str]) -> Iterator[tuple[int, int, int]]:
    """Grid positions (z, y, x) on `wanted` nuclei spread over the animal: a voxel of every k-th id of the label's
    coarsest level (s4, read whole), placed by that level's own transform."""
    url = f"{BUCKET}/jrc_dauer-larva.n5/labels/nucleus_seg/s4"
    with io.open(f"{url}/attributes.json") as fh:
        transform = json.load(fh)["transform"]
    coarse = mod.open_array(Source((f"{url}/attributes.json",), {}), io)
    ids = coarse.read({})
    found, at = np.unique(ids.reshape(-1), return_index=True)
    at = at[found != 0]
    notes.append(f"s4 {coarse.axes} {coarse.shape}: {len(at)} ids")
    for flat in at[np.linspace(0, len(at) - 1, wanted).astype(int)]:
        index = np.unravel_index(flat, ids.shape)
        world = [t + i * s for t, i, s in zip(transform["translate"], index, transform["scale"])]   # nm, z y x
        yield tuple(min(max(int(round(w / g)), 0), n - 1) for w, g, n in zip(world, (70, 4, 4), shape))


@pytest.mark.skipif(HOST not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", "").split(","),
                    reason=f"reads {HOST}: set MIA_HARNESS_ALLOWED_HOSTS to it")
def test_the_failed_read_on_the_dataset(mod, tmp_path, capfd):
    """Fails on i1282 (KeyError). One opened label array of figshare-22304002-celegans-dauer-tem-nuclei: 200 crops
    of 256 x 256 x 32 at level 1 (the full resolution: 32 planes of 256 x 256 grid voxels) on nuclei, each equal to
    its planes read alone, every eighth also read as a coarser level's box is (512 x 512 over 64 planes, one plane
    in two); then block 53/6/2 is read, single blocks follow until it is the least recently used of a full cache,
    and the box that failed (grid planes 59-90, y 7677-8956, x 67837-69116) is read directly and as the harness
    reads it."""
    from mia_harness.cache import DatasetCache
    from mia_harness.io import IO
    from mia_harness.pyramid import read_run

    io = IO(DatasetCache(tmp_path / "shared", tmp_path / "private", True), tmp_path / "staging",
            int(os.environ.get("MIA_HARNESS_JOB_BYTES", 5_000_000_000)), {HOST})
    decoded: set[str] = set()
    notes: list[str] = []       # printed at the end (pytest -s): capfd holds what is printed before
    decode = mod._decode
    mod._decode = lambda data, d, grid, url: decoded.add(url) or decode(data, d, grid, url)
    try:
        label = f"{BUCKET}/jrc_dauer-larva.n5/labels/nucleus_seg/s0"
        a = mod.open_array(Source((f"{label}/attributes.json",), {
            "grid": f"{BUCKET}/jrc_dauer-larva.zarr/recon-1/em/tem-uint8/s0/.zarray", "residual": 0.375}), io)
        assert (a.axes, a.shape, a.dtype, a.access) == ("zyx", (581, 22032, 140184), np.dtype("uint16"), "chunk")
        centres = list(_nuclei(mod, io, a.shape, 200, notes))
        decoded.clear()
        labelled, most = 0, 0
        for n, centre in enumerate(centres):
            z, y, x = (min(max(c - half, 0), size - 2 * half) for c, half, size in zip(centre, (16, 128, 128), a.shape))
            crop = {"z": slice(z, z + 32), "y": slice(y, y + 256), "x": slice(x, x + 256)}
            box = a.read(crop)
            assert box.shape == (32, 256, 256) and held(a) <= mod.CACHE_BYTES
            for k in range(32):
                assert np.array_equal(a.read(crop | {"z": z + k}), box[k]), f"crop {n}: plane {z + k} differs"
            if n % 8 == 0:      # a coarser level's box around the same centre: twice the extent, one plane in two
                z, y, x = (min(max(c - half, 0), size - 2 * half)
                           for c, half, size in zip(centre, (32, 256, 256), a.shape))
                wide = {"z": slice(z, z + 64, 2), "y": slice(y, y + 512), "x": slice(x, x + 512)}
                coarse = a.read(wide)
                for k in (0, 15, 16, 31):
                    assert np.array_equal(a.read(wide | {"z": z + 2 * k}), coarse[k]), f"crop {n}: step 2 differs"
            labelled += bool(box.any())
            most = max(most, len(a._cache))
        present = len(decoded)
        notes.append(f"{len(centres)} crops, {labelled} with a nucleus, {present} distinct blocks decoded, "
              f"{len(a._missing)} never written, at most {most} blocks held")
        assert labelled > 0.9 * len(centres) and present > 2 * 128

        assert a.read({"z": 63, "y": slice(7677, 8957), "x": slice(67837, 69117)}).shape == (1280, 1280)
        assert f"{label}/53/6/2" in decoded and "53/6/2" in a._cache
        singles = ((by, bx) for by in range(6, 17) for bx in range(1, 109) if (by, bx) != (6, 53))
        while next(iter(a._cache)) != "53/6/2":
            by, bx = next(singles)
            a.read({"z": 63, "y": slice(by * 1280 + 20, by * 1280 + 40), "x": slice(bx * 1280 + 20, bx * 1280 + 40)})
        notes.append(f"53/6/2 is the least recently used of {len(a._cache)} blocks held, {held(a)} of "
                     f"{mod.CACHE_BYTES} bytes")
        assert "53/6/1" not in a._cache and held(a) == mod.CACHE_BYTES

        rows, cols = slice(7677, 8957), slice(67837, 69117)
        got = a.read({"z": slice(59, 91), "y": rows, "x": cols})
        assert got.shape == (32, 1280, 1280) and held(a) <= mod.CACHE_BYTES
        assert {f"{label}/53/6/1", f"{label}/53/6/2"} <= decoded
        for k in range(32):
            assert np.array_equal(a.read({"z": 59 + k, "y": rows, "x": cols}), got[k]), f"plane {59 + k} differs"
        capfd.readouterr()
        as_harness = np.stack(list(read_run(a, {}, range(59, 91), rows, cols)))
        assert "plane by plane" not in capfd.readouterr().err and np.array_equal(as_harness, got)
        step = np.stack(list(read_run(a, {}, range(58, 122, 2), rows, cols)))
        assert np.array_equal(step[1:17], got[1::2])
        notes.append(f"the box of grid planes 59-90 equals its 32 planes read alone: {np.count_nonzero(got)} "
                     f"labelled voxels; {len(decoded)} distinct blocks decoded, {io.bytes_fetched} bytes fetched")
    finally:
        print("\n" + "\n".join(notes))
        mod._decode = decode
        io.close()
