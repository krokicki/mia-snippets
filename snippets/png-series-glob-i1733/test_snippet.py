"""Tests of this snippet (issue 1733). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/png-series-glob-i1733/test_snippet.py

All but the last run without a network and without waiting: the snippet is loaded through the real loader and
reads through the harness's real `IO`, whose HTTP client is answered by `Host`, a stand-in for ftp.ebi.ac.uk
that keeps a cut copy beside a file and states the file from one or the other by the time on a mocked clock
(`Clock` is the snippet's `time`, and every `time.sleep` moves it). The last test reads the planes the issue
names from the real host and runs only when the job may reach it:

    MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk MIA_HARNESS_JOB_BYTES=100000000 pixi run python -m pytest -s <this file>
"""
import os
import struct
import time
import zipfile
import zlib
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Callable

import httpx
import imagecodecs
import numpy as np
import pytest

from mia_harness.api import BudgetExceeded, HostNotAllowed, Source
from mia_harness.cache import DatasetCache
from mia_harness.io import IO, from_env
from mia_harness.loader import load_snippet
from mia_harness.meter import Meter

HERE = Path(__file__).parent
HOSTNAME = "ftp.ebi.ac.uk"
DATA = f"https://{HOSTNAME}/empiar/world_availability/13356/data"
FOLDER = f"{DATA}/humanliver_cellboundary_mask/"
QUICK = [2, 4, 8, 16, 32, 64, 64]                       # the waits of the first eight asks, as png-series-glob-i1728's
WHOLE = {"y": slice(None), "x": slice(None)}
Rule = Callable[[float, int], int | None]               # (the clock, the file's size requests so far) -> cut or None


# ---------------------------------------------------------------------------------------------------- stand-ins

class Clock:
    """The snippet's `time`: `sleep` returns at once and moves `monotonic` on. `sleeps` lists the waits."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Host:
    """An HTTP host like ftp.ebi.ac.uk: an Apache index per folder, HEAD, and GET with Range. `rules[name]`
    says, for the time on the clock and the number of size requests the file has had, at which byte the copy that
    answers is cut (None: the whole file). A size request is answered from that copy and so are the reads until
    the next size request, as the real host answers in stretches. `faults` are raised or answered (a status) in
    place of the next requests. `seen` lists (time, method, file name or 'index', Range)."""

    def __init__(self, clock: Clock, files: dict[str, bytes]) -> None:
        self.clock, self.files = clock, files
        self.rules: dict[str, Rule] = {}
        self.bodies: dict[str, Rule] = {}                # the same for GETs alone, where they differ from HEAD's
        self.faults: list[Exception | int] = []
        self.seen: list[tuple[float, str, str, str | None]] = []

    def copy(self, name: str, rules: dict[str, Rule]) -> bytes:
        data = self.files[name]
        cut = rules[name](self.clock.now, len(self.heads(name)) - 1) if name in rules else None
        return data if cut is None else data[:cut]

    def heads(self, name: str) -> list[float]:
        """The times of the size requests for a file."""
        return [at for at, method, seen, _ in self.seen if method == "HEAD" and seen == name]

    def gets(self, name: str) -> list[float]:
        return [at for at, method, seen, _ in self.seen if method == "GET" and seen == name]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert b"#" not in request.url.raw_path and b"ask=" not in request.url.raw_path   # a fragment is not sent
        path, wanted = request.url.path, request.headers.get("range")
        name = path.rsplit("/", 1)[1]
        self.seen.append((self.clock.now, request.method, name or "index", wanted))
        if self.faults:
            fault = self.faults.pop(0)
            if isinstance(fault, int):
                return answer(fault, {}, b"no")
            raise fault
        if not name:
            links = "".join(f'<tr><td><a href="{n}">{n}</a></td></tr>\n' for n in self.files)
            page = ('<html><body><table><tr><th><a href="?C=N;O=D">Name</a></th></tr>\n'
                    f'<tr><td><a href="/empiar/">Parent Directory</a></td></tr>\n{links}</table></body></html>')
            if request.method == "HEAD":                 # an index page is made on request: no length is stated
                return httpx.Response(200, headers={"Content-Type": "text/html"}, stream=httpx.ByteStream(b""))
            return answer(200, {"Content-Type": "text/html"}, page.encode())
        if name not in self.files:
            return answer(404, {}, b"not found")
        data = self.copy(name, self.rules if request.method == "HEAD" else {**self.rules, **self.bodies})
        said = {"ETag": f'"{len(data):x}-64d220b6a3300"', "Last-Modified": "Mon, 16 Mar 2026 10:54:36 GMT",
                "Accept-Ranges": "bytes"}
        if request.method == "HEAD":
            return answer(200, {**said, "Content-Length": str(len(data))}, b"")
        if wanted is None:
            return answer(200, said, data)
        first, last = (int(v) for v in wanted.removeprefix("bytes=").split("-"))
        if first >= len(data):
            return answer(416, {**said, "Content-Range": f"bytes */{len(data)}"}, b"")
        body = data[first:last + 1]
        return answer(206, {**said, "Content-Range": f"bytes {first}-{first + len(body) - 1}/{len(data)}"}, body)


def answer(code: int, headers: dict[str, str], body: bytes) -> httpx.Response:
    """A response whose body is still to be read, as `io` reads it (a stream), with the length a server states."""
    return httpx.Response(code, headers={"Content-Length": str(len(body)), **headers}, stream=httpx.ByteStream(body))


def short_until(seconds: float, cut: int = 4096) -> Rule:
    """Stated from the cut copy until the clock reaches `seconds`, whole afterwards."""
    return lambda now, asked: cut if now < seconds else None


def short_on(cuts: list[int | None]) -> Rule:
    """Size request n is answered from a copy cut at `cuts[n]` (None: whole); later ones from the whole file."""
    return lambda now, asked: cuts[asked] if asked < len(cuts) else None


def always(cut: int = 4096) -> Rule:
    return lambda now, asked: cut


class World:
    """One test's clock, host and jobs. `io()` is a job's IO as the harness makes it, answered by the host."""

    def __init__(self, tmp: Path, mod: ModuleType, clock: Clock) -> None:
        self.tmp, self.mod, self.clock = tmp, mod, clock
        self.host = Host(clock, {})
        self.made: list[IO] = []

    def io(self, hosts: tuple[str, ...] = (HOSTNAME,), cap: int = 1 << 30, staging: str = "staging") -> IO:
        cache = DatasetCache(self.tmp / "shared", self.tmp / "private", True)
        client = httpx.Client(transport=httpx.MockTransport(self.host), follow_redirects=False)
        self.made.append(IO(cache, self.tmp / staging, cap, set(hosts), client=client,
                            meter=Meter(self.tmp / "transfers", timer=False)))
        return self.made[-1]

    def series(self, planes: list[np.ndarray], stem: str = "humanliver_cellboundary_mask_", first: int = 107,
               idat: int = 80000) -> list[str]:
        """Put the planes on the host as `<stem><number>.png` and return the file names, in order."""
        names = [f"{stem}{first + k:03d}.png" for k in range(len(planes))]
        self.host.files.update({name: png(plane, idat) for name, plane in zip(names, planes)})
        return names

    def open(self, urls: list[str] | None = None, io: IO | None = None, **params: object):
        return self.mod.open_array(Source(tuple(urls or [f"{FOLDER}::*.png"]), params), io or self.io())


@pytest.fixture
def mod() -> ModuleType:
    """The snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    return load_snippet(HERE.parent.parent, HERE.name, set(), {"count": 2, "patience_s": 1800})


@pytest.fixture
def world(tmp_path: Path, mod: ModuleType, monkeypatch: pytest.MonkeyPatch):
    clock = Clock()
    monkeypatch.setattr(mod, "time", clock)             # the snippet's waits and its clock
    monkeypatch.setattr(time, "sleep", clock.sleep)     # io's own waits between its tries of a request
    w = World(tmp_path, mod, clock)
    yield w
    for io in w.made:
        io.close()


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


ADAM7 = ((0, 0, 8, 8), (0, 4, 8, 8), (4, 0, 8, 4), (0, 2, 4, 4), (2, 0, 4, 2), (0, 1, 2, 2), (1, 0, 2, 1))


def png(a: np.ndarray, idat: int = 80000, colour: int = 0, extra: bytes = b"", interlace: bool = False) -> bytes:
    """A PNG of `a` (uint8 or uint16; (Y, X), or (Y, X, samples) with its colour type), written here so that its
    IDAT chunks hold `idat` data bytes each, as the host's masks do (80000), with `extra` chunks after the IHDR;
    `interlace` writes the seven Adam7 passes (first row, first column, row step, column step) in place of rows."""
    depth = a.dtype.itemsize * 8
    raw = b""
    for y0, x0, dy, dx in (ADAM7 if interlace else ((0, 0, 1, 1),)):
        part = a[y0::dy, x0::dx]
        if part.size:
            rows = part.astype(a.dtype.newbyteorder(">")).reshape(part.shape[0], -1).view(np.uint8)
            raw += np.concatenate([np.zeros((part.shape[0], 1), np.uint8), rows], axis=1).tobytes()    # filter 0
    stream = zlib.compress(raw, 1)
    head = chunk(b"IHDR", struct.pack(">IIBBBBB", a.shape[1], a.shape[0], depth, colour, 0, 0, int(interlace)))
    body = b"".join(chunk(b"IDAT", stream[i:i + idat]) for i in range(0, len(stream), idat))
    return b"\x89PNG\r\n\x1a\n" + head + extra + body + chunk(b"IEND", b"")


def mask(seed: int, shape: tuple[int, int] = (700, 900), dtype: type = np.uint8) -> np.ndarray:
    """A plane of 0 and the type's highest value, random, so that its PNG is longer than one 80000-byte IDAT."""
    top = np.iinfo(dtype).max
    return (np.random.default_rng(seed).integers(0, 2, size=shape) * top).astype(dtype)


@pytest.fixture
def pair(world: World) -> tuple[list[str], list[np.ndarray]]:
    """The issue's two files on the host: humanliver_cellboundary_mask_107.png and _108.png."""
    planes = [mask(107), mask(108)]
    return world.series(planes), planes


# ------------------------------------------------------------------------------- the issue: patience with a short file

def test_the_stand_in_files_are_what_the_decoder_reads():
    for dtype in (np.uint8, np.uint16):
        a = mask(3, (50, 70), dtype)
        data = png(a, idat=100)
        assert np.array_equal(imagecodecs.png_decode(data), a) and data[37:41] == b"IDAT" and len(data) > 500


def test_a_file_stated_short_for_ten_minutes_is_read_when_it_comes_whole(world, pair):
    names, planes = pair
    world.host.rules[names[1]] = short_until(600)
    io = world.io()
    a = world.open(io=io, count=2)
    assert (a.axes, a.shape, a.dtype, a.access) == ("zyx", (2, 700, 900), np.dtype("uint8"), "plane")
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0]) and world.clock.sleeps == []    # an ordinary file
    got = a.read({"z": 1, **WHOLE})
    assert np.array_equal(got, planes[1]) and got.dtype == np.uint8
    # the first eight asks as before, then every one to five minutes: the twelfth ask, 790 s after the first, is whole
    assert world.clock.sleeps == QUICK + [60, 120, 180, 240]
    assert world.host.heads(names[1]) == [0, 2, 6, 14, 30, 62, 126, 190, 250, 370, 550, 790]
    assert len(world.host.gets(names[1])) == 12                 # one read per ask, of the same path each time
    url = FOLDER + names[1]
    assert io.validators[url]["size"] == 4096 and io.validators[f"{url}#ask=11"]["size"] == 4096
    assert io.validators[f"{url}#ask=12"]["size"] == len(world.host.files[names[1]])
    assert io.validators[f"{url}#ask=12"]["etag"] != io.validators[url]["etag"]
    # a second read of the plane goes straight to the ask that gave it whole: no request, no wait
    before = len(world.host.seen)
    assert np.array_equal(a.read({"z": 1, "y": slice(10, 266), "x": slice(600, 856)}), planes[1][10:266, 600:856])
    assert len(world.host.seen) == before and len(world.clock.sleeps) == 11


def test_a_file_short_for_ever_raises_shortfile_with_the_url_after_the_full_patience(world, pair):
    names, planes = pair
    world.host.rules[names[1]] = always()
    a = world.open(count=2)
    with pytest.raises(world.mod.ShortFile) as raised:
        a.read({"z": 1, **WHOLE})
    e, url = raised.value, FOLDER + names[1]
    heads = world.host.heads(names[1])
    assert heads == [0, 2, 6, 14, 30, 62, 126, 190, 250, 370, 550, 790, 1090, 1390, 1690, 1990]
    assert heads[-2] < 1800 <= heads[-1]                        # the last ask is the first sent after the patience
    assert max(np.diff(heads[7:])) <= 300 and min(np.diff(heads[7:])) >= 60     # every one to five minutes
    assert e.url == url and e.sizes == (4096,) * 16 and e.size == 4096 and e.seconds == 1990
    assert (e.what, e.offset, e.end) == ("IDAT chunk (80000 data bytes)", 33, 80045)
    assert str(e) == (
        f"{url}: short file: 4096 bytes came, but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at "
        "byte 80045; the host was asked for the file 16 times over 1990 s (33 min), its size anew each time (as "
        f"{url}#ask=2 ... {url}#ask=16), and 4096 bytes came each time. The file is cut on the host, or where it "
        "is cached: compare the size with the directory listing's")
    # the array is still good for the planes whose files are whole
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0])


@pytest.mark.parametrize("patience, asks, last", [
    (0, 8, 190), (100, 8, 190), (190, 8, 190), (191, 9, 250), (600, 12, 790), (1800, 16, 1990), (3600, 22, 3790),
    (7200.5, 34, 7390)])
def test_patience_s_says_how_long_the_asks_go_on(world, pair, patience, asks, last):
    names, _ = pair
    world.host.rules[names[1]] = always()
    a = world.open(count=2, patience_s=patience)
    with pytest.raises(world.mod.ShortFile) as raised:
        a.read({"z": 1, **WHOLE})
    heads = world.host.heads(names[1])
    assert len(heads) == asks == len(raised.value.sizes) and heads[-1] == last == raised.value.seconds
    assert heads[-1] >= patience and (asks == 8 or heads[-2] < patience)
    assert f"asked for the file {asks} times over {last} s" in str(raised.value)


def test_a_longer_patience_reads_a_file_that_is_short_for_fifty_minutes(world, pair):
    names, planes = pair
    world.host.rules[names[1]] = short_until(3000)
    with pytest.raises(world.mod.ShortFile):                    # the default gives it up after 1990 s
        world.open(count=2).read({"z": 1, **WHOLE})
    world.clock.now, world.clock.sleeps = 0.0, []
    a = world.open(io=world.io(staging="staging-2"), count=2, patience_s=3600)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.now == 3190 and world.clock.sleeps[-1] == 300


def test_the_time_the_requests_take_counts_toward_the_patience(world, pair):
    names, _ = pair
    world.host.rules[names[1]] = always()
    a = world.open(count=2, patience_s=1800)
    slow = world.host.__call__

    def answer(request: httpx.Request) -> httpx.Response:      # a host that takes 100 s to state a size
        if request.method == "HEAD" and request.url.path.endswith(names[1]):
            world.clock.now += 100
        return slow(request)

    world.made[-1]._client = httpx.Client(transport=httpx.MockTransport(answer))
    with pytest.raises(world.mod.ShortFile) as raised:
        a.read({"z": 1, **WHOLE})
    sent = [at - 100 for at in world.host.heads(names[1])]     # `seen` is noted when the answer is made
    assert sent[-2] < 1800 <= sent[-1] and len(sent) == 12 and raised.value.seconds == sent[-1] + 100


@pytest.mark.parametrize("bad", ["1800", "30 min", -1, True, float("inf"), float("nan"), [1800], None])
def test_a_patience_that_is_no_number_of_seconds_is_refused_at_open(world, pair, bad):
    with pytest.raises(ValueError, match=r"params\.patience_s must be a number of seconds, 0 or more.*1800 when it "
                                         r"is left out.*got "):
        world.open(count=2, patience_s=bad)
    assert world.host.seen == []


def test_without_the_param_the_patience_is_half_an_hour(world, pair):
    names, _ = pair
    world.host.rules[names[1]] = always()
    assert world.mod.PATIENCE == 1800
    with pytest.raises(world.mod.ShortFile) as raised:
        world.open().read({"z": 1, **WHOLE})                    # no count either
    assert raised.value.seconds == 1990


def test_short_copies_of_differing_length_are_each_named_in_order(world, pair):
    names, _ = pair
    cuts = [4096, 4096, 4096, 2048, 4096, 4096, 20, 0, 4096]
    world.host.rules[names[1]] = lambda now, asked: cuts[asked] if asked < len(cuts) else 4096
    with pytest.raises(world.mod.ShortFile) as raised:
        world.open(count=2, patience_s=300).read({"z": 1, **WHOLE})
    assert raised.value.sizes == (4096, 4096, 4096, 2048, 4096, 4096, 20, 0, 4096, 4096)
    assert ("asked for the file 10 times over 370 s (6 min), its size anew each time" in str(raised.value)
            and "the bytes that came were, in order, 4096 (3 asks), 2048, 4096 (2 asks), 20, 0, 4096 (2 asks)"
            in str(raised.value))


def test_the_host_is_asked_for_the_same_path_and_io_holds_every_answer(world, pair):
    names, planes = pair
    world.host.rules[names[1]] = short_on([4096, 4096])
    io = world.io()
    a = world.open(io=io, count=2)
    used = io.bytes_fetched
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1]) and world.clock.sleeps == [2, 4]
    url = FOLDER + names[1]
    assert [io.validators[u]["size"] for u in (url, f"{url}#ask=2", f"{url}#ask=3")] == [
        4096, 4096, len(world.host.files[names[1]])]
    assert io.bytes_fetched - used == 4096 + 4096 + len(world.host.files[names[1]])    # each ask's bytes are counted
    assert {name for _, _, name, _ in world.host.seen} == {"index", *names}


@pytest.mark.parametrize("stem, first, size", [
    ("humanliver_cellboundary_mask_", 107, 622105), ("humanliver_portalvein_mask_", 514, 442227),
    ("humanliver_mito_mask_", 73, 841842)])
def test_the_three_files_the_stage_jobs_met_at_their_sizes(world, stem, first, size):
    """Files of the very lengths the host states for _108, _515 and _074, short for the 215 s the stage job saw
    and then for as long again: read on the tenth ask."""
    planes = [mask(first), mask(first + 1)]
    names = world.series(planes, stem, first)
    data = world.host.files[names[1]]
    world.host.files[names[1]] = data[:33] + chunk(b"tEXt", b"Comment\0" + bytes(size - len(data) - 20)) + data[33:]
    assert len(world.host.files[names[1]]) == size
    world.host.rules[names[1]] = short_until(430)
    a = world.open(count=2)
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0])
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.host.heads(names[1]) == [0, 2, 6, 14, 30, 62, 126, 190, 250, 370, 550]


def test_a_first_file_cut_inside_its_ihdr_is_asked_again_at_open(world, pair):
    names, planes = pair
    world.host.rules[names[0]] = short_until(400, cut=20)
    a = world.open(count=2)
    assert a.shape == (2, 700, 900) and world.clock.sleeps == QUICK + [60, 120, 180]
    world.host.rules[names[0]] = always(20)
    with pytest.raises(world.mod.ShortFile, match="IHDR chunk starts at byte 8 and ends at byte 33; the host was "
                                                  "asked for the file 16 times over 1990 s"):
        world.open(io=world.io(staging="staging-2"), count=2)


def test_a_first_file_stated_4096_opens_and_is_asked_again_when_its_plane_is_read(world, pair):
    names, planes = pair
    world.host.rules[names[0]] = short_until(100)
    a = world.open(count=2)
    assert world.clock.sleeps == [] and a.shape == (2, 700, 900)
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0]) and world.clock.sleeps == QUICK[:6]


@pytest.mark.parametrize("cut", [0, 4, 20, 36, 4096, 80045, -12, -1])
def test_every_kind_of_cut_is_asked_again_and_read(world, pair, cut):
    names, planes = pair
    size = len(world.host.files[names[1]])
    world.host.rules[names[1]] = short_on([cut % size] * 9)
    a = world.open(count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.sleeps == QUICK + [60, 120]


def test_an_answer_that_is_whole_and_damaged_is_an_error_at_once(world, pair):
    names, _ = pair
    data = world.host.files[names[1]]
    world.host.files[names[1]] = data[:5000] + bytes([data[5000] ^ 1]) + data[5001:]
    world.host.rules[names[1]] = short_on([4096])
    with pytest.raises(ValueError, match="damaged PNG: the IDAT chunk at offset 33 .* does not have the CRC"):
        world.open(count=2).read({"z": 1, **WHOLE})
    assert world.clock.sleeps == [2] and len(world.host.heads(names[1])) == 2


def test_the_size_stated_whole_and_bodies_from_the_cut_copy_for_five_minutes(world, pair):
    """The other face of the same host: `io` raises its OSError for a body of another length than the size, tries
    the request again itself, and the snippet's transit tries outlast the stretch."""
    names, planes = pair
    world.host.bodies[names[1]] = short_until(300)
    a = world.open(count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert len(world.host.heads(names[1])) == 1 and world.clock.now >= 300


def test_a_job_without_the_host_says_it_may_not_ask_again(world, pair):
    names, planes = pair
    url = FOLDER + names[1]
    world.host.rules[names[1]] = always()
    world.io().fetch(url)                                       # a fetch job stages what the host stated: 4096 bytes
    world.made[-1].close()
    offline = world.io(hosts=(), staging="staging-2")
    a = world.open([url], io=offline)
    assert a.axes == "yx" and a.shape == (700, 900)
    with pytest.raises(world.mod.ShortFile, match=r"4096 bytes came.*this job may not ask the host again "
                                                  r"\(HostNotAllowed"):
        a.read(WHOLE)
    assert world.clock.sleeps == [2]


def test_a_zip_member_is_not_asked_again(world):
    data = png(mask(1))
    packed = BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_STORED) as z:
        z.writestr("masks/mask_001.png", png(mask(0)))
        z.writestr("masks/mask_002.png", data[:4096])
    world.host.files["masks.zip"] = packed.getvalue()
    a = world.open([f"{FOLDER}masks.zip::masks/*.png"], count=2)
    with pytest.raises(world.mod.ShortFile, match=r"mask_002\.png: short file: 4096 bytes came") as raised:
        a.read({"z": 1, **WHOLE})
    assert world.clock.sleeps == [] and raised.value.sizes == (4096,)


# -------------------------------------------------------------------------------- the same array as its predecessor

def scrambled(world: World, dtype: type) -> list[np.ndarray]:
    """Five planes on the host under names whose text order is not their number order."""
    planes = [mask(k, (120, 90), dtype) for k in range(5)]
    for number, plane in zip((2, 9, 10, 11, 100), planes):
        world.host.files[f"mask_{number}.png"] = png(plane, idat=3000)
    return planes


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_it_presents_what_png_series_glob_i1728_presents(world, dtype):
    planes = scrambled(world, dtype)
    old = load_snippet(HERE.parent.parent, "png-series-glob-i1728", set(), {"count": 5})
    b = old.open_array(Source((f"{FOLDER}::*.png",), {"count": 5}), world.io(staging="staging-old"))
    a = world.open(count=5)
    for name in ("axes", "shape", "dtype", "access", "voxel_size_nm"):
        assert getattr(a, name) == getattr(b, name), name
    assert (a.axes, a.shape, a.dtype, a.access) == ("zyx", (5, 120, 90), np.dtype(dtype), "plane")
    assert a.voxel_size_nm is None
    regions = [{"z": k, **WHOLE} for k in range(5)] + [
        {"z": 3, "y": slice(7, 71), "x": slice(20, 84)}, {"z": slice(1, 4), "y": slice(0, 16), "x": slice(0, 16)},
        {"z": slice(None, None, 2), **WHOLE}, {"z": slice(None, None, -1), "y": slice(5, 9), "x": slice(None)},
        {"z": -1, **WHOLE}, {"z": slice(2, 2), **WHOLE}, {"y": slice(0, 3), "x": slice(0, 3)}]
    stack = np.stack(planes)
    for region in regions:
        got, was = a.read(region), b.read(region)
        want = stack[region.get("z", slice(None)), region["y"], region["x"]]
        assert got.dtype == was.dtype == np.dtype(dtype) and got.shape == was.shape == want.shape, region
        assert np.array_equal(got, was) and np.array_equal(got, want), region
    assert world.clock.sleeps == []


def test_values_are_the_stored_ones(world):
    plane = np.arange(256, dtype=np.uint8).reshape(16, 16)
    deep = (np.arange(600, dtype=np.uint16) * 109).reshape(20, 30)
    world.host.files.update({"ids_1.png": png(plane), "deep_1.png": png(deep)})
    assert np.array_equal(world.open([f"{FOLDER}ids_1.png"]).read(WHOLE), plane)
    got = world.open([f"{FOLDER}deep_1.png"]).read(WHOLE)
    assert got.dtype == np.uint16 and np.array_equal(got, deep)


def test_open_asks_for_the_index_and_the_first_file_only(world, pair):
    names, _ = pair
    a = world.open(count=2)
    assert a.shape == (2, 700, 900)
    assert [(method, name) for _, method, name, _ in world.host.seen] == [
        ("HEAD", "index"), ("GET", "index"), ("HEAD", names[0]), ("GET", names[0])]


def test_one_file_is_a_plane_and_urls_join_in_binding_order(world):
    planes = scrambled(world, np.uint8)
    one = world.open([f"{FOLDER}mask_9.png"])
    assert (one.axes, one.shape) == ("yx", (120, 90)) and np.array_equal(one.read(WHOLE), planes[1])
    two = world.open([f"{FOLDER}::mask_?.png", f"{FOLDER}::mask_1*.png"], count=5)
    assert np.array_equal(two.read({"z": slice(None), **WHOLE}), np.stack(planes))
    with pytest.raises(ValueError, match=r"mask_2\.png \(number 2\) follows .*mask_100\.png \(number 100\)"):
        world.open([f"{FOLDER}::mask_1*.png", f"{FOLDER}::mask_?.png"])
    box = two.read({"z": 4, "y": slice(0, 8), "x": slice(0, 8)})
    assert box.base is None and box.shape == (8, 8)             # a box is its own array, not a view of the plane


def test_an_interlaced_file_and_one_written_by_imagecodecs_read_like_the_others(world):
    plane, deep = mask(5, (67, 45)), mask(6, (67, 45), np.uint16)
    world.host.files.update({"a_1.png": png(plane, interlace=True), "b_1.png": png(deep, interlace=True),
                             "c_1.png": bytes(imagecodecs.png_encode(plane))})
    assert world.host.files["a_1.png"][28] == 1 and world.host.files["c_1.png"][28] == 0     # the IHDR's interlace
    assert np.array_equal(world.open([f"{FOLDER}a_1.png"]).read(WHOLE), plane)
    assert np.array_equal(world.open([f"{FOLDER}b_1.png"]).read(WHOLE), deep)
    assert np.array_equal(world.open([f"{FOLDER}c_1.png"]).read(WHOLE), plane)


# -------------------------------------------------------------------------------------------- count and refusals

def test_count_of_another_number_fails_at_open_and_says_what_is_there(world):
    scrambled(world, np.uint8)
    with pytest.raises(ValueError, match=r"the urls stand for 5 files \(.*mask_2\.png \.\.\. .*mask_100\.png\), "
                                         r"params\.count says 597; no file carries 94 of the numbers from 2 to 100"):
        world.open(count=597)
    for bad in (0, -3, True, "597", 2.0):
        with pytest.raises(ValueError, match="params.count must be a positive integer"):
            world.open(count=bad)


@pytest.mark.parametrize("data, says", [
    (png(np.zeros((8, 8, 3), np.uint8), colour=2), "a RGB PNG of bit depth 8, 8x8"),
    (png(np.zeros((8, 8, 2), np.uint8), colour=4), "a grey with alpha PNG of bit depth 8"),
    (png(np.zeros((8, 8), np.uint8), colour=3), "a palette PNG of bit depth 8"),
    (b"<html><body>502 Bad Gateway</body></html>" * 3, "not a PNG: the file starts with b'<html><b'"),
    (png(np.zeros((8, 9), np.uint8)), r"8-bit grey \(8, 9\) differs from the first file's 8-bit grey \(700, 900\)"),
    (png(mask(0), extra=chunk(b"tRNS", b"\0\0")), "tRNS chunk makes the decoder add an alpha"),
    (png(mask(0))[:33] + chunk(b"IEND", b""), "a PNG without pixel data"),
])
def test_a_file_this_snippet_does_not_read_is_named_and_not_asked_again(world, pair, data, says):
    names, _ = pair
    world.host.files[names[1]] = data
    a = world.open(count=2)
    with pytest.raises(ValueError, match=says) as raised:
        a.read({"z": 1, **WHOLE})
    assert names[1] in str(raised.value) and world.clock.sleeps == [] and len(world.host.heads(names[1])) == 1


def test_a_first_file_of_another_kind_fails_the_open(world):
    world.host.files["m_1.png"] = png(np.zeros((8, 8), np.uint8), colour=3)
    with pytest.raises(ValueError, match="png-series-glob-i1733 reads grey PNGs of bit depth 8 or 16"):
        world.open([f"{FOLDER}m_1.png"])


# ----------------------------------------------------------------------------------------------------- transit

class Flaky:
    """An `io` whose next calls of `open` or `expand` raise `errors` in turn, then go to the real one."""

    def __init__(self, io: IO, errors: list[Exception], on: str = "open") -> None:
        self._io, self.errors, self.on, self.calls = io, errors, on, 0

    def _call(self, name: str, url: str):
        if name == self.on:
            self.calls += 1
            if self.errors:
                raise self.errors.pop(0)
        return getattr(self._io, name)(url)

    def open(self, url: str):
        return self._call("open", url)

    def expand(self, url: str) -> list[str]:
        return self._call("expand", url)

    def fetch(self, url: str) -> Path:
        return self._io.fetch(url)


def status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", FOLDER)
    return httpx.HTTPStatusError(f"{code}", request=request, response=httpx.Response(code, request=request))


TRANSIT = [lambda: httpx.ProxyError("502 Bad Gateway"), lambda: httpx.RemoteProtocolError("Server disconnected"),
           lambda: httpx.ReadTimeout("timed out"), lambda: status(502), lambda: status(503), lambda: status(429),
           lambda: status(408), lambda: OSError("expected 841842 bytes, got 4096")]


@pytest.mark.parametrize("error", TRANSIT)
@pytest.mark.parametrize("on", ["expand", "open"])
def test_seven_transit_failures_in_a_row_are_waited_out(world, pair, error, on):
    names, planes = pair
    io = Flaky(world.io(), [], on)
    if on == "expand":
        io.errors = [error() for _ in range(7)]
    a = world.open(io=io, count=2)
    if on == "open":
        io.errors = [error() for _ in range(7)]
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.sleeps == QUICK


@pytest.mark.parametrize("on", ["expand", "open"])
def test_eight_transit_failures_in_a_row_raise_transitfailure_with_the_url(world, pair, on):
    names, _ = pair
    io = Flaky(world.io(), [httpx.ProxyError("502 Bad Gateway") for _ in range(8)], on)
    with pytest.raises(world.mod.TransitFailure) as raised:
        world.open(io=io, count=2)
    url = f"{FOLDER}::*.png" if on == "expand" else FOLDER + names[0]
    assert str(raised.value) == f"{url}: ProxyError: 502 Bad Gateway (still failing on try 8, 190 s after the first)"


@pytest.mark.parametrize("error", [status(404), status(403), BudgetExceeded("the cap"), MemoryError(),
                                   FileNotFoundError(2, "no such file"), HostNotAllowed("elsewhere.org", [])])
def test_what_is_not_transit_is_raised_at_once(world, pair, error):
    a = world.open(count=2)
    a._io = Flaky(a._io, [error])
    with pytest.raises(type(error)):
        a.read({"z": 1, **WHOLE})
    assert world.clock.sleeps == [] and a._io.calls == 1


def test_an_ask_dropped_in_transit_is_tried_again_within_the_ask(world, pair):
    names, planes = pair
    world.host.rules[names[1]] = short_on([4096])
    a = world.open(count=2)
    flaky = a._io = Flaky(a._io, [])
    real = flaky._call

    def call(name: str, url: str):
        if url.endswith("#ask=2") and not flaky.errors and flaky.calls < 4:
            flaky.errors = [httpx.ReadError("connection reset")]
        return real(name, url)

    flaky._call = call
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.sleeps == [2, 2, 4, 8] and len(world.host.heads(names[1])) == 2


def test_the_real_cap_ends_the_asks(world, pair):
    names, _ = pair
    world.host.rules[names[1]] = always()
    a = world.open(io=world.io(cap=len(world.host.files[names[0]]) + 3 * 4096 + 2000), count=2)
    with pytest.raises(BudgetExceeded):
        a.read({"z": 1, **WHOLE})
    assert world.clock.sleeps == [2, 4, 8]


def test_a_file_that_is_gone_is_the_hosts_404(world, pair):
    names, _ = pair
    a = world.open(count=2)
    del world.host.files[names[1]]
    with pytest.raises(httpx.HTTPStatusError, match="404"):
        a.read({"z": 1, **WHOLE})
    assert world.clock.sleeps == []


# --------------------------------------------------------------------------------------------------- the real host

LIVE = HOSTNAME in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", "").split(",")


@pytest.mark.skipif(not LIVE, reason=f"reads {HOSTNAME}: set MIA_HARNESS_ALLOWED_HOSTS and MIA_HARNESS_JOB_BYTES")
@pytest.mark.parametrize("folder, first, whole, pixels", [
    ("humanliver_cellboundary_mask", 107, 622105, None), ("humanliver_portalvein_mask", 514, 442227, 38300568),
    ("humanliver_mito_mask", 73, 841842, 22014876)])
def test_the_real_hosts_files(tmp_path, folder, first, whole, pixels):
    """The read of the issue: an ordinary file, then the file the host has stated short, as two file urls."""
    mod = load_snippet(HERE.parent.parent, HERE.name, set(), {"count": 2})
    urls = tuple(f"{DATA}/{folder}/{folder}_{first + k:03d}.png" for k in range(2))
    io = from_env(tmp_path)
    try:
        started = time.monotonic()
        a = mod.open_array(Source(urls, {"count": 2}), io)
        assert (a.axes, a.shape, a.dtype, a.access) == ("zyx", (2, 20000, 20000), np.dtype("uint8"), "plane")
        for z in range(2):
            plane = a.read({"z": z, **WHOLE})
            centre = plane[9488:10512, 9488:10512]
            asks = sorted((u.partition("#")[2] or "ask=1", v["size"]) for u, v in io.validators.items()
                          if u.startswith(urls[z]))
            print(f"\n{urls[z].rsplit('/', 1)[1]}: values {np.unique(plane).tolist()}, {int((plane == 255).sum())} "
                  f"pixels of 255, centre fraction_nonzero {np.count_nonzero(centre) / centre.size:.4f}, sizes "
                  f"stated {asks}, {io.bytes_fetched} bytes, {time.monotonic() - started:.0f} s", end="")
            assert set(np.unique(plane).tolist()) <= {0, 255} and plane.any()
        assert io.validators[max(u for u in io.validators if u.startswith(urls[1]))]["size"] == whole
        if pixels is None:
            assert abs(np.count_nonzero(centre) / centre.size - 0.333) < 0.002     # the issue's plane z 1
        else:
            assert int((plane == 255).sum()) == pixels                             # as png-series-glob-i1728 read it
    finally:
        io.close()
