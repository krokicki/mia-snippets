"""Tests of this snippet (issue 1718). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/jpeg-png-frame-files-split-zips-time-series-i1718/test_snippet.py

All but the last run without a network: the snippet is loaded through the harness's loader and reads zips made
here through the harness's own `io`, over its local range server (harness/tests/rangeserver.py). The last reads the
dataset the snippet was written for and runs only when the job may reach its host:

    MIA_HARNESS_ALLOWED_HOSTS=raw.githubusercontent.com pixi run python -m pytest -s <this file>
"""
import io as stdio
import os
import sys
import zipfile
from pathlib import Path

import imagecodecs
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "harness" / "tests"))
from rangeserver import server  # noqa: E402,F401  (fixture)

from mia_harness.api import Source, check_array  # noqa: E402
from mia_harness.cache import DatasetCache  # noqa: E402
from mia_harness.io import IO  # noqa: E402
from mia_harness.loader import load_snippet  # noqa: E402

HOST = "raw.githubusercontent.com"
DATA = f"https://{HOST}/Xiao-ying/moving-zebrafish-larvae-segmentation-and-tracking-dataset-/master/Data"
H, W = 24, 32


@pytest.fixture
def io(tmp_path):
    i = IO(DatasetCache(tmp_path / "shared", tmp_path / "private", True), tmp_path / "staging", 1 << 30,
           {"127.0.0.1"})
    yield i
    i.close()


def open_(io, urls, **params):
    mod = load_snippet(ROOT, HERE.name, set(), params)
    a = mod.open_array(Source(tuple([urls] if isinstance(urls, str) else urls), params), io)
    check_array(a)
    return a


def frame(k: int, shape: tuple[int, ...] = (H, W, 3)) -> np.ndarray:
    """A picture that only frame number k has."""
    return np.random.default_rng(k).integers(0, 256, shape, dtype=np.uint8)


def png(a: np.ndarray) -> bytes:
    return bytes(imagecodecs.png_encode(a))


def jpeg(a: np.ndarray) -> bytes:
    return bytes(imagecodecs.jpeg_encode(a, level=90))


def zipped(members: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    b = stdio.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in members.items():
            z.writestr(name, data, compress_type=method)
    return b.getvalue()


def split(server, first: range = range(1, 8), second: range = range(8, 13), name: str = "img{:02d}.png",
          second_name: str | None = None, at: str = "s") -> list[str]:
    """A series in two zips, each with its own folder, the members not in number order. Returns the two globs.
    `at` is the directory the zips are served from: one `io` reads a zip's directory once, so a test that makes
    the zips again serves them elsewhere."""
    for part, numbers, pattern in (("P1", first, name), ("P2", second, second_name or name)):
        members = {f"{part}/": b""}
        members.update({f"{part}/{pattern.format(k)}": png(frame(k)) for k in sorted(numbers, key=lambda k: -k)})
        server.files[f"/{at}/{part}.zip"] = zipped(members)
    return [server.url(f"/{at}/P1.zip") + "::P1/*", server.url(f"/{at}/P2.zip") + "::P2/*"]


def test_a_series_split_over_two_zips_is_one_array_in_number_order(server, io):
    # 2-digit padding, as the dataset: img99 before img100, and the second part begins where the first ends
    urls = split(server, range(95, 101), range(101, 106))
    a = open_(io, urls[::-1], order="number", parts=2, count=11)        # the order of the urls is not the order
    assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == ("tcyx", (11, 3, H, W), np.dtype("uint8"),
                                                                    "plane", None)
    assert a.keys == [str(k) for k in range(95, 106)]
    assert a.names[5:7] == ["P1.zip::P1/img100.png", "P2.zip::P2/img101.png"]
    assert [(p["place"], p["t"], p["end"], p["first"], p["last"]) for p in a.parts] == [
        ("P1.zip::P1/", 0, 6, "95", "100"), ("P2.zip::P2/", 6, 11, "101", "105")]
    for t, k in enumerate(range(95, 106)):
        assert np.array_equal(a.read({"t": t}), np.moveaxis(frame(k), 2, 0))
    box = {"t": 7, "c": 2, "y": slice(3, 20), "x": slice(5, 30, 2)}
    assert np.array_equal(a.read(box), frame(102)[3:20, 5:30:2, 2])


def test_opening_reads_the_directories_and_one_file_of_each_part(server, io, tmp_path):
    urls = split(server)
    open_(io, urls, order="number", parts=2)
    staged = sorted(p.name for p in (tmp_path / "staging").rglob("*") if p.is_file())
    assert len(staged) == 2, staged                 # the first frame of each part, for its header


def test_files_in_two_folders_are_refused_until_parts_says_so(server, io):
    urls = split(server)
    with pytest.raises(ValueError, match=r"lie in 2 folders \('P1.zip::P1/' x7 with numbers 1 to 7, "
                                         r"'P2.zip::P2/' x5 with numbers 8 to 12\).*set params.parts to 2"):
        open_(io, urls, order="number")
    with pytest.raises(ValueError, match="params.parts is 3, but the 12 files lie in 2 folders"):
        open_(io, urls, order="number", parts=3)
    with pytest.raises(ValueError, match="params.parts is 2, but the 7 files lie in 1 folder "):
        open_(io, urls[:1], order="number", parts=2)
    assert open_(io, urls[:1], order="number", parts=1).shape[0] == 7      # one part alone is a series of its own
    for bad in (0, True, "2", 1.5):
        with pytest.raises(ValueError, match="params.parts must be the number of folders"):
            open_(io, urls, order="number", parts=bad)


def test_a_number_in_both_parts_is_refused(server, io):
    urls = split(server, range(1, 8), range(7, 12))
    with pytest.raises(ValueError, match=r"1 pairs of files have one number \(7 \('P1.zip::P1/img07.png' and "
                                         r"'P2.zip::P2/img07.png'\)\)"):
        open_(io, urls, order="number", parts=2)
    urls = split(server, range(1, 4), range(1, 4), at="again")      # the second part numbered from 1 again
    with pytest.raises(ValueError, match="3 pairs of files have one number"):
        open_(io, urls, order="number", parts=2)
    urls = split(server, range(1, 4), range(1, 2), second_name="img{:d}.png", at="padded")    # img01 and img1
    with pytest.raises(ValueError, match="1 pairs of files have one number"):
        open_(io, urls, order="number", parts=2)


def test_parts_whose_numbers_cross_are_refused(server, io):
    urls = split(server, range(1, 12, 2), range(2, 12, 2))
    with pytest.raises(ValueError, match=r"cross \('P1.zip::P1/' \(1 to 11\) and 'P2.zip::P2/' \(2 to 10\)\)"):
        open_(io, urls, order="number", parts=2)


def test_parts_named_differently_are_refused(server, io):
    urls = split(server, second_name="frame{:02d}.png")
    with pytest.raises(ValueError, match=r"2 different file names apart from their number \('frame#.png', "
                                         r"'img#.png'; by folder: 'P1.zip::P1/img#.png' x7, "
                                         r"'P2.zip::P2/frame#.png' x5\)"):
        open_(io, urls, order="number", parts=2)


def test_parts_of_another_frame_size_are_refused_at_open(server, io):
    urls = split(server)
    server.files["/s/P2.zip"] = zipped({f"P2/img{k:02d}.png": png(frame(k, (H, W + 2, 3))) for k in range(8, 13)})
    with pytest.raises(ValueError, match=r"the parts are not frames of one series: P2.zip::P2/img08.png is "
                                         r"24x34 .* but P1.zip::P1/img01.png is 24x32"):
        open_(io, urls, order="number", parts=2)


def test_two_folders_of_one_zip_and_two_zips_with_one_folder_name(server, io):
    members = {f"a/img{k}.png": png(frame(k)) for k in (1, 2, 3)}
    members.update({f"b/img{k}.png": png(frame(k)) for k in (4, 5)})
    server.files["/one.zip"] = zipped(members)
    a = open_(io, server.url("/one.zip") + "::*/img*.png", order="number", parts=2)
    assert a.keys == ["1", "2", "3", "4", "5"] and [p["place"] for p in a.parts] == ["one.zip::a/", "one.zip::b/"]
    for part, numbers in (("x", (1, 2)), ("y", (3, 4))):
        server.files[f"/{part}/s.zip"] = zipped({f"f/img{k}.png": png(frame(k)) for k in numbers})
    urls = [server.url(f"/{part}/s.zip") + "::f/img*.png" for part in "xy"]
    with pytest.raises(ValueError, match="lie in 2 folders"):       # two zips are two places, whatever the folder
        open_(io, urls, order="number")
    a = open_(io, urls, order="number", parts=2)
    assert a.shape[0] == 4 and a.names[2] == urls[1].replace("img*", "img3")   # named in full: both are s.zip::f/
    assert np.array_equal(a.read({"t": 3}), np.moveaxis(frame(4), 2, 0))


def test_one_zip_reads_as_before_by_number_and_by_timestamp(server, io):
    numbers = (0, 3, 6, 12, 102, 99)
    members = {f"s/new_img_{k}.jpg": jpeg(frame(k)) for k in numbers}
    members["s/output/plot_1.jpg"] = jpeg(frame(1))
    stamps = ("2024_02_25_17_45_01", "2024_02_24_21_50_01", "2024_02_26_08_45_01")
    members.update({f"g/{stamp}.png": png(frame(i, (H, W))) for i, stamp in enumerate(stamps)})
    server.files["/z.zip"] = zipped(members)
    a = open_(io, server.url("/z.zip") + "::s/new_img_*.jpg", order="number")
    assert a.keys == ["0", "3", "6", "12", "99", "102"] and a.shape == (6, 3, H, W) and len(a.parts) == 1
    stored = np.moveaxis(imagecodecs.jpeg_decode(members["s/new_img_99.jpg"]), 2, 0)
    assert np.array_equal(a.read({"t": 4}), stored)
    g = open_(io, server.url("/z.zip") + "::g/*.png", order="timestamp", count=3)
    assert (g.axes, g.shape) == ("tyx", (3, H, W)) and g.keys[0] == "2024-02-24 21:50:01"
    assert np.array_equal(g.read({"t": 0}), frame(1, (H, W)))
    with pytest.raises(ValueError, match=r"params.order must say .*'number': 6 of the 6 names have one, 6 "
                                         r"different, 0 to 102; 'timestamp': no name has one"):
        open_(io, server.url("/z.zip") + "::s/new_img_*.jpg")
    with pytest.raises(ValueError, match="params.count is 7, but the urls name 6 frames"):
        open_(io, server.url("/z.zip") + "::s/new_img_*.jpg", order="number", count=7)
    with pytest.raises(ValueError, match=r"The zip holds \(# is a number\): 'g/#_#_#_#_#_#.png' x3"):
        open_(io, server.url("/z.zip") + "::t/*.jpg", order="number")


def noisy(mask: np.ndarray, seed: int) -> np.ndarray:
    """A 0/255 mask with what a JPEG leaves of it: values up to 46 for 0 and from 207 for 255."""
    noise = np.random.default_rng(seed).integers(0, 47, mask.shape)
    return np.where(mask > 0, 255 - noise, noise).astype(np.uint8)


def masks(server) -> tuple[str, dict[int, np.ndarray]]:
    """A label of five frames as the dataset keeps it: grey stored as RGB PNGs, one of them with an opaque alpha
    and a JPEG's noise, one a JPEG named .png, one grey, and a duplicate named img2(2).png."""
    truth = {k: np.where(frame(k, (H, W)) > 127, 255, 0).astype(np.uint8) for k in range(1, 6)}
    rgb = {k: np.repeat(m[..., None], 3, 2) for k, m in truth.items()}
    lossy = np.repeat(noisy(truth[2], 2)[..., None], 3, 2)
    blocks = np.kron(truth[3][::8, ::8], np.ones((8, 8), np.uint8))     # 8x8 blocks: a JPEG keeps them near 0/255
    truth[3] = blocks
    members = {"GT/img01.png": png(rgb[1]),
               "GT/img02.png": png(np.dstack([lossy, np.full((H, W, 1), 255, np.uint8)])),
               "GT/img03.png": jpeg(np.repeat(blocks[..., None], 3, 2)),
               "GT/img04.png": png(truth[4]),
               "GT/img05.png": png(rgb[5]),
               "GT/img2(2).png": png(rgb[2])}
    server.files["/GT.zip"] = zipped(members)
    return server.url("/GT.zip") + "::GT/img*[0-9].png", truth


def test_mask_reads_two_values_from_grey_rgb_and_lossy_files(server, io):
    url, truth = masks(server)
    raw = split(server, range(1, 4), range(4, 6))
    lab = open_(io, url, order="number", mask=[0, 255], count=5, pair_urls=raw)
    assert (lab.axes, lab.shape, lab.dtype) == ("tyx", (5, H, W), np.dtype("uint8"))
    for t in range(5):
        assert np.array_equal(lab.read({"t": t}), truth[t + 1]), t
    assert np.array_equal(lab.read({"t": 1, "y": slice(2, 9), "x": slice(0, 5)}), truth[2][2:9, :5])
    assert open_(io, url, order="number", mask=[255, 0]).mask == (0, 255)
    # without mask the same files are colour as stored, and the grey one is refused by name
    plain = open_(io, url, order="number")
    assert plain.axes == "tcyx" and len(np.unique(plain.read({"t": 1}))) > 2
    with pytest.raises(ValueError, match=r"GT.zip::GT/img04.png is 24x32 .* with 1 sample"):
        plain.read({"t": 3})
    with pytest.raises(ValueError, match="1 only in pair_urls"):
        open_(io, url, order="number", mask=[0, 255], pair_urls=split(server, range(1, 4), range(4, 7), at="longer"))
    for bad in ([0], [0, 0], [0, 255, 1], "0,255", [0, 2.5], [-1, 255], [False, True]):
        with pytest.raises(ValueError, match="params.mask must be the two different values"):
            open_(io, url, order="number", mask=bad)
    with pytest.raises(ValueError, match=r"params.mask is \[0, 4095\], but the files are 8 bit"):
        open_(io, url, order="number", mask=[0, 4095])


def test_mask_refuses_a_picture_that_is_not_a_mask(server, io):
    grey = np.full((H, W), 255, np.uint8)
    grey[3, 4:7] = (64, 128, 191)                   # the middle half between 0 and 255
    grey[5, 5] = 63                                 # read as 0
    grey[5, 6] = 192                                # read as 255
    colour = np.zeros((H, W, 3), np.uint8)
    colour[2, 9] = (255, 0, 0)
    server.files["/m.zip"] = zipped({"m/f1.png": png(grey), "m/f2.png": png(colour)})
    a = open_(io, server.url("/m.zip") + "::m/*.png", order="number", mask=[0, 255])
    with pytest.raises(ValueError, match=r"m.zip::m/f1.png: params.mask is \[0, 255\], but 3 pixels are near "
                                         r"neither value \(stored 64 to 191, first at y 3, x 4"):
        a.read({"t": 0})
    with pytest.raises(ValueError, match=r"three samples differ on 1 pixels \(first at y 2, x 9: \[255, 0, 0\]\)"):
        a.read({"t": 1})
    grey[3, 4:7] = 0
    server.files["/n.zip"] = zipped({"m/f1.png": png(grey)})
    plane = open_(io, server.url("/n.zip") + "::m/*.png", order="number", mask=[0, 255]).read({"t": 0})
    assert (plane[5, 5], plane[5, 6]) == (0, 255) and set(np.unique(plane).tolist()) == {0, 255}


def test_plain_urls_in_two_directories_are_parts(server, io):
    for k in (1, 2):
        server.files[f"/a/f{k}.png"] = png(frame(k))
    server.files["/b/f3.png"] = png(frame(3))
    urls = [server.url(f"/a/f{k}.png") for k in (2, 1)] + [server.url("/b/f3.png")]
    with pytest.raises(ValueError, match="lie in 2 folders"):
        open_(io, urls, order="number")
    a = open_(io, urls, order="number", parts=2)
    assert a.keys == ["1", "2", "3"] and np.array_equal(a.read({"t": 2}), np.moveaxis(frame(3), 2, 0))


@pytest.mark.skipif(HOST not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", ""), reason=f"needs {HOST}")
def test_sequence_8_of_the_dataset(tmp_path):
    io = IO(DatasetCache(tmp_path / "shared", tmp_path / "private", True), tmp_path / "staging", 200_000_000, {HOST})
    raw = [f"{DATA}/08_Part1.zip::08_Part1/img*.jpg", f"{DATA}/08_Part2.zip::08_Part2/img*.jpg"]
    a = open_(io, raw, order="number", parts=2, count=759)
    lab = open_(io, f"{DATA}/GroundTruth/08_GT.zip::08_GT/img*[0-9].png", order="number", mask=[0, 255], count=759,
                pair_urls=raw)
    assert (a.axes, a.shape, lab.axes, lab.shape) == ("tcyx", (759, 3, 960, 1280), "tyx", (759, 960, 1280))
    assert a.keys == lab.keys == [str(k) for k in range(1, 760)]
    assert (a.names[399], a.names[400]) == ("08_Part1.zip::08_Part1/img400.jpg", "08_Part2.zip::08_Part2/img401.jpg")
    for t in (0, 7, 399, 400, 758):         # img01 is a PNG with an alpha and a JPEG's noise, img08 a JPEG
        f, m = a.read({"t": t}).astype(np.float32).mean(0), lab.read({"t": t})
        assert set(np.unique(m).tolist()) == {0, 255} and 5000 < (m > 0).sum() < 9000
        assert f[m > 0].mean() < f[m == 0].mean() - 30      # the fish is darker than the well
    io.close()
