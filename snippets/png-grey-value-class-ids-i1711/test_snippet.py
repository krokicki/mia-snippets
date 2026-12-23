"""Tests of this snippet (issue 1711). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/png-grey-value-class-ids-i1711/test_snippet.py

All but the last run without a network, on PNGs made here and held in memory behind a stand-in for `io`. The last
reads the dataset the snippet was written for and runs only when the job may reach its host:

    MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk pixi run python -m pytest -s <this file>
"""
import io as bytesio
import os
import zlib
from pathlib import Path
from types import ModuleType

import imagecodecs
import numpy as np
import pytest

from mia_harness.api import NeedsFetch, Source
from mia_harness.loader import load_snippet

HERE = Path(__file__).parent
HOST = "ftp.ebi.ac.uk"
DEPOSIT = (f"https://{HOST}/pub/databases/IDR/idr0144-baskay-jawbone/20221019-Globus/idr0000-baskay-3drec/"
           "experimentF/PROCESSED")
AI = {0: 1, 128: 2, 255: 3}                             # the binding's map of PROCESSED/masks
EXPERT = {64: 1, 128: 2, 191: 2, 192: 2, 255: 3}        # and of PROCESSED/ground_truth


@pytest.fixture
def mod() -> ModuleType:
    """The snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    module = load_snippet(HERE.parent.parent, HERE.name, set(), {"class_ids": AI})
    del module._mapped[:]
    return module


class Counted(bytesio.BytesIO):
    """A file that adds what is read from it to `io.read`."""

    def __init__(self, data: bytes, io: "MemoryIO"):
        super().__init__(data)
        self._io = io

    def read(self, n: int = -1) -> bytes:
        got = super().read(n)
        self._io.read += len(got)
        return got


class MemoryIO:
    """A stand-in for `io` over files held in memory. `opened` and `fetched` list the urls asked for, `read` is the
    number of bytes read through `open`; with `ranges` False every `open` raises NeedsFetch, as for a file that
    cannot be read by range, and `fetch` stages the file under `tmp`."""

    def __init__(self, files: dict[str, bytes], tmp: Path | None = None, ranges: bool = True):
        self.files, self.tmp, self.ranges = files, tmp, ranges
        self.opened: list[str] = []
        self.fetched: list[str] = []
        self.read = 0

    def open(self, url: str) -> Counted:
        if not self.ranges:
            raise NeedsFetch(url)
        self.opened.append(url)
        return Counted(self.files[url], self)

    def fetch(self, url: str) -> Path:
        self.fetched.append(url)
        path = self.tmp / url.rsplit("/", 1)[1]
        path.write_bytes(self.files[url])
        return path


def stored(shape: tuple[int, int], values: tuple[int, ...], dtype: type = np.uint8, seed: int = 0) -> np.ndarray:
    """A map of `shape` whose pixels are drawn from `values`, each of them present."""
    a = np.random.default_rng(seed).choice(np.array(values, dtype=dtype), size=shape)
    a.reshape(-1)[:len(values)] = values
    return a


def png(a: np.ndarray) -> bytes:
    return bytes(imagecodecs.png_encode(a))


def chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")


def with_chunk(data: bytes, extra: bytes) -> bytes:
    """The PNG `data` with the chunk `extra` after its IHDR."""
    return data[:33] + extra + data[33:]


def opened(mod: ModuleType, io: MemoryIO, url: str, class_ids: object = AI):
    return mod.open_array(Source((url,), {} if class_ids is None else {"class_ids": class_ids}), io)


WHOLE = {"y": slice(None), "x": slice(None)}


def test_open_reads_the_header_only(mod):
    io = MemoryIO({"http://h/a.png": png(stored((300, 200), (0, 128, 255)))})
    a = opened(mod, io, "http://h/a.png")
    assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == ("yx", (300, 200), np.dtype("uint8"), "file", None)
    assert io.read == 33 and io.opened == ["http://h/a.png"] and not io.fetched


def test_stored_values_become_class_ids_zero_included(mod):
    s = stored((300, 200), (0, 128, 255))
    io = MemoryIO({"http://h/a.png": png(s)})
    a = opened(mod, io, "http://h/a.png")
    got = a.read(WHOLE)
    assert got.dtype == np.uint8 and got.shape == s.shape
    assert np.array_equal(got, np.select([s == 0, s == 128, s == 255], [1, 2, 3]))
    assert got.min() == 1                               # the class stored as 0 is labelled


def test_several_stored_values_share_an_id_and_an_absent_one_is_no_error(mod):
    s = stored((64, 48), (64, 128, 191, 255))           # no 192, which the map lists
    a = opened(mod, MemoryIO({"http://h/gt.png": png(s)}), "http://h/gt.png", EXPERT)
    got = a.read(WHOLE)
    assert np.array_equal(got == 2, (s == 128) | (s == 191))
    assert np.array_equal(got == 1, s == 64) and np.array_equal(got == 3, s == 255)


def test_a_value_may_be_read_as_unlabelled(mod):
    s = stored((40, 40), (0, 7, 255))
    got = opened(mod, MemoryIO({"http://h/a.png": png(s)}), "http://h/a.png", {0: 1, 7: 0, 255: 2}).read(WHOLE)
    assert np.array_equal(got == 0, s == 7) and np.array_equal(got == 1, s == 0)


def test_read_returns_the_region_asked_for_as_a_copy(mod):
    s = stored((300, 200), (0, 128, 255))
    io = MemoryIO({"http://h/a.png": png(s)})
    a = opened(mod, io, "http://h/a.png")
    want = np.select([s == 0, s == 128], [1, 2], 3)
    box = a.read({"y": slice(17, 273), "x": slice(5, 133)})
    assert box.shape == (256, 128) and np.array_equal(box, want[17:273, 5:133])
    assert np.array_equal(a.read({"y": 9, "x": slice(0, 200, 2)}), want[9, ::2])
    box[:] = 0                                          # a caller's write does not reach the kept map
    assert np.array_equal(a.read(WHOLE), want)
    assert len(io.opened) == 2                          # the header at open, the file once for three reads


def test_files_of_different_sizes_one_after_another(mod):
    """What the issue asks of the test: masks/F_40 (3200 x 6784) and then masks/F_42 (3648 x 7232), here small."""
    f40, f42 = stored((678, 320), (0, 128, 255), seed=40), stored((723, 364), (0, 128, 255), seed=42)
    io = MemoryIO({"http://h/F_40.png": png(f40), "http://h/F_42.png": png(f42)})
    a, b = opened(mod, io, "http://h/F_40.png"), opened(mod, io, "http://h/F_42.png")
    assert (a.shape, b.shape) == ((678, 320), (723, 364))
    lut = np.zeros(256, np.uint8)
    lut[[0, 128, 255]] = 1, 2, 3
    for array, s in ((a, f40), (b, f42), (a, f40)):
        assert np.array_equal(array.read(WHOLE), lut[s])


def test_the_decoded_maps_kept_are_bounded(mod):
    files = {f"http://h/{i}.png": png(stored((20, 20), (0, 128, 255), seed=i)) for i in range(5)}
    io = MemoryIO(files)
    arrays = [opened(mod, io, url) for url in files]
    for a in arrays:
        a.read(WHOLE)
    assert len(mod._mapped) == mod.KEEP
    n = len(io.opened)
    arrays[-1].read(WHOLE)                              # kept: not asked for again
    assert len(io.opened) == n
    arrays[0].read(WHOLE)                               # dropped: read again
    assert len(io.opened) == n + 1


def test_the_same_file_under_two_maps_is_not_shared(mod):
    s = stored((20, 20), (0, 128, 255))
    io = MemoryIO({"http://h/a.png": png(s)})
    a, b = opened(mod, io, "http://h/a.png"), opened(mod, io, "http://h/a.png", {0: 3, 128: 3, 255: 0})
    assert a.read(WHOLE).min() == 1
    assert np.array_equal(b.read(WHOLE) == 0, s == 255)


def test_a_value_the_map_does_not_list_raises_with_values_and_counts(mod):
    s = np.zeros((10, 10), np.uint8)
    s[:4], s[4, :3], s[5:] = 64, 191, 255               # 40 px of 64, 3 of 191, 7 of 0, 50 of 255
    a = opened(mod, MemoryIO({"http://h/gt.png": png(s)}), "http://h/gt.png", {0: 1, 128: 2, 255: 3})
    with pytest.raises(ValueError) as e:
        a.read({"y": slice(0, 2), "x": slice(0, 2)})
    text = str(e.value)
    assert "2 stored value(s) that params.class_ids does not list, on 43 of 100 pixels: 64 (40 px), 191 (3 px)" in text
    assert "stores the values 255 (50 px), 64 (40 px), 0 (7 px), 191 (3 px)" in text
    assert "class_ids lists 0, 128, 255" in text and "http://h/gt.png" in text


def test_a_smoothed_picture_names_its_most_frequent_values_and_counts_the_rest(mod):
    s = np.arange(256, dtype=np.uint8).repeat(2).reshape(16, 32)
    with pytest.raises(ValueError, match=r"253 stored value\(s\).*and 229 more values.*and 232 more values"):
        opened(mod, MemoryIO({"http://h/a.png": png(s)}), "http://h/a.png").read(WHOLE)


@pytest.mark.parametrize("given", [None, {}])
def test_a_binding_without_the_map_is_told_what_the_file_stores(mod, given):
    s = np.zeros((10, 10), np.uint8)
    s[:3], s[3] = 255, 128
    with pytest.raises(ValueError) as e:
        opened(mod, MemoryIO({"http://h/a.png": png(s)}), "http://h/a.png", given)
    assert "params.class_ids is needed" in str(e.value)
    assert "8 bit grey PNG (10 x 10) stores the values 0 (60 px), 255 (30 px), 128 (10 px)" in str(e.value)


def test_keys_written_as_text_are_the_same_map(mod):
    """A mapping's keys are strings after JSON."""
    s = stored((30, 30), (0, 128, 255))
    io = MemoryIO({"http://h/a.png": png(s)})
    assert np.array_equal(opened(mod, io, "http://h/a.png", {"0": 1, "128": 2, "255": 3}).read(WHOLE),
                          opened(mod, io, "http://h/a.png").read(WHOLE))


@pytest.mark.parametrize("given, said", [
    ([0, 128, 255], "must be a mapping"),
    ({256: 1}, "the stored value 256 is not a whole number in 0..255"),
    ({-1: 1}, "the stored value -1 is not"),
    ({"bone": 1}, "the stored value 'bone' is not"),
    ({1.5: 1}, "the stored value 1.5 is not"),
    ({0: 256}, "the class id 256 given for the stored value 0 is not a whole number in 0..255"),
    ({0: "bone tissue"}, "the class id 'bone tissue' given for the stored value 0"),
    ({0: True}, "the class id True given"),
    ({128: 1, "128": 2}, "the stored value 128 is listed twice"),
])
def test_a_map_that_is_not_one_raises_at_open(mod, given, said):
    io = MemoryIO({"http://h/a.png": png(stored((10, 10), (0, 128, 255)))})
    with pytest.raises(ValueError, match="e.g. {0: 1, 128: 2, 255: 3}") as e:
        opened(mod, io, "http://h/a.png", given)
    assert said in str(e.value) and io.read == 33       # the header only


def test_16_bit_grey(mod):
    s = stored((40, 30), (0, 300, 65535), dtype=np.uint16)
    io = MemoryIO({"http://h/a.png": png(s)})
    a = opened(mod, io, "http://h/a.png", {0: 1, 300: 2, 65535: 3})
    assert a.dtype == np.uint8
    assert np.array_equal(a.read(WHOLE), np.select([s == 0, s == 300], [1, 2], 3))
    with pytest.raises(ValueError, match=r"1 stored value\(s\).*: 300 \("):
        opened(mod, io, "http://h/a.png", {0: 1, 65535: 3}).read(WHOLE)
    with pytest.raises(ValueError, match="65536 is not a whole number in 0..65535"):
        opened(mod, io, "http://h/a.png", {65536: 1})


def test_what_is_not_a_grey_png_is_refused_at_open(mod):
    rgb = png(np.zeros((8, 8, 3), np.uint8))
    one_bit = bytearray(png(np.zeros((8, 8), np.uint8)))
    one_bit[24] = 1                                     # the bit depth of the IHDR; only the header is read
    palette = bytearray(one_bit)
    palette[24], palette[25] = 8, 3
    io = MemoryIO({"http://h/rgb.png": rgb, "http://h/1.png": bytes(one_bit), "http://h/p.png": bytes(palette),
                   "http://h/text.png": b"<html>not found</html>" + bytes(40), "http://h/short.png": b"\x89PNG"})
    for url, said in [("http://h/rgb.png", "a 8 bit RGB PNG (colour type 2), 8 x 8"),
                      ("http://h/1.png", "a 1 bit grey PNG (colour type 0)"),
                      ("http://h/p.png", "a 8 bit palette PNG (colour type 3)"),
                      ("http://h/text.png", "not a PNG file"), ("http://h/short.png", "not a PNG file")]:
        with pytest.raises(ValueError) as e:
            opened(mod, io, url)
        assert said in str(e.value) and url in str(e.value)


def test_a_transparency_chunk_is_refused_at_read(mod):
    data = with_chunk(png(stored((12, 12), (0, 128, 255))), chunk(b"tRNS", (0).to_bytes(2, "big")))
    a = opened(mod, MemoryIO({"http://h/t.png": data}), "http://h/t.png")
    with pytest.raises(ValueError, match="tRNS"):
        a.read(WHOLE)


def test_one_file_per_array(mod):
    io = MemoryIO({})
    with pytest.raises(ValueError, match="the urls name 2 files"):
        mod.open_array(Source(("http://h/a.png", "http://h/b.png"), {"class_ids": AI}), io)
    assert not io.opened


def test_a_file_that_ranges_cannot_read_is_staged_whole(mod, tmp_path):
    s = stored((50, 40), (0, 128, 255))
    io = MemoryIO({"http://h/a.png": png(s)}, tmp=tmp_path, ranges=False)
    a = opened(mod, io, "http://h/a.png")
    assert a.shape == (50, 40) and io.fetched == ["http://h/a.png"]
    assert np.array_equal(a.read(WHOLE), np.select([s == 0, s == 128], [1, 2], 3))


@pytest.mark.skipif(HOST not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", "").split(","),
                    reason=f"reads {HOST}: set MIA_HARNESS_ALLOWED_HOSTS to it")
def test_the_maps_of_the_dataset(mod, tmp_path):
    """masks/F_40.png and then masks/F_42.png, of another size, and the expert map of F_40; the pixel counts are
    those of the stored values (masks/F_40: 0, 128, 255; ground_truth/F_40: 64, 128 + 191, 255)."""
    from mia_harness.cache import DatasetCache
    from mia_harness.io import IO

    io = IO(DatasetCache(tmp_path / "shared", tmp_path / "private", True), tmp_path / "staging",
            int(os.environ.get("MIA_HARNESS_JOB_BYTES", 50_000_000)), {HOST})
    f40 = opened(mod, io, f"{DEPOSIT}/masks/F_40.png")
    f42 = opened(mod, io, f"{DEPOSIT}/masks/F_42.png")
    gt40 = opened(mod, io, f"{DEPOSIT}/ground_truth/F_40.png", EXPERT)
    assert [(a.axes, a.shape, a.dtype, a.access) for a in (f40, f42, gt40)] == [
        ("yx", (6784, 3200), np.dtype("uint8"), "file"), ("yx", (7232, 3648), np.dtype("uint8"), "file"),
        ("yx", (6784, 3200), np.dtype("uint8"), "file")]
    assert np.bincount(f40.read(WHOLE).reshape(-1)).tolist() == [0, 5159681, 1516070, 15033049]
    assert np.bincount(f42.read(WHOLE).reshape(-1)).tolist() == [0, 5316641, 1423299, 19642396]
    assert np.bincount(gt40.read(WHOLE).reshape(-1)).tolist() == [0, 5333154, 510232 + 1039844, 14825570]
    centre = f40.read({"y": slice(2880, 3904), "x": slice(1088, 2112)})     # the central 1024 x 1024
    assert centre.shape == (1024, 1024) and centre.min() == 1               # png-image: 0.46 nonzero there
    with pytest.raises(ValueError, match=r"stored value\(s\) that params.class_ids does not list.*: 64 \(5333154 px\), "
                                         r"191 \(1039844 px\)"):
        opened(mod, io, f"{DEPOSIT}/ground_truth/F_40.png", AI).read(WHOLE)
    with pytest.raises(ValueError, match=r"stores the values 255 \(15033049 px\), 0 \(5159681 px\), 128 \(1516070 px\)"):
        opened(mod, io, f"{DEPOSIT}/masks/F_40.png", None)
    print(f"\n{io.bytes_fetched} bytes fetched")
