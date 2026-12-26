"""Tests of this snippet (issue 1743). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/tiff-series-glob-wait-i1743/test_snippet.py

All but the last run without a network and without waiting: the snippet is loaded through the real loader and
reads through the harness's real `IO`, whose HTTP client is answered by `Host`, a stand-in for ftp.ebi.ac.uk
that answers a file's url, by the time on a mocked clock, from the file, from a copy cut short, or with a
redirect to the url with a trailing slash and an `Index of` page there (`Clock` is the snippet's `time`, and
every sleep, the snippet's and io's, moves it). The last test makes the read the issue names on the real host
and runs only when the job may reach it:

    MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk MIA_HARNESS_JOB_BYTES=200000000 pixi run python -m pytest -s <this file>
"""
import os
import time
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Callable

import httpx
import numpy as np
import pytest
import tifffile
import yaml

from mia_harness.api import BudgetExceeded, HostNotAllowed, Source
from mia_harness.cache import DatasetCache
from mia_harness.describe import describe_arrays
from mia_harness.io import IO, from_env
from mia_harness.loader import load_snippet
from mia_harness.meter import Meter

HERE = Path(__file__).parent
HOSTNAME = "ftp.ebi.ac.uk"
DATA = f"https://{HOSTNAME}/empiar/world_availability/13356/data"
FOLDER = f"{DATA}/humanliver_raw_images/"
QUICK = [2, 4, 8, 16, 32, 64, 64]                       # the waits of the first eight tries
WHOLE = {"y": slice(None), "x": slice(None)}
PAGE = (b'<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">\n<html>\n <head>\n  <title>Index of /empiar/'
        b"world_availability/13356/data/humanliver_raw_images/humanliver_raw_165.tif</title>\n </head>\n <body>\n"
        b"<h1>Index of ...</h1>\n" + b" " * 760 + b"</body></html>\n")
# What answers a file's url at a time on the clock: None the file; an int a copy cut at that byte; ("past", n)
# the whole size and a 416 for every range that starts at byte n or later; "page" a redirect to the url with a
# trailing slash and an index page there; "busy" a 503
Turn = Callable[[float], object]


# ---------------------------------------------------------------------------------------------------- stand-ins

class Clock:
    """The snippet's `time`: `sleep` returns at once and moves `monotonic` on. `sleeps` lists the snippet's
    waits; io's own waits between its tries of one request move the clock too (`waited`)."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def waited(self, seconds: float) -> None:
        self.now += seconds


def until(seconds: float, turn: object) -> Turn:
    """`turn` until the clock reaches `seconds`, the file afterwards."""
    return lambda now: turn if now < seconds else None


def between(start: float, end: float, turn: object) -> Turn:
    return lambda now: turn if start <= now < end else None


class Host:
    """An HTTP host like ftp.ebi.ac.uk: an Apache index per folder, HEAD, and GET with Range. `stated[name]` is
    the turn that answers a file's size request, `served[name]` the one that answers its GETs (the stated one
    where it is left out). `seen` lists (time, method, file name or 'index', Range); a request for a file's url
    with a trailing slash is seen as `<name>/`."""

    def __init__(self, clock: Clock, files: dict[str, bytes]) -> None:
        self.clock, self.files = clock, files
        self.stated: dict[str, Turn] = {}
        self.served: dict[str, Turn] = {}
        self.seen: list[tuple[float, str, str, str | None]] = []

    def asked(self, name: str, method: str, ranged: bool | None = None) -> list[tuple[float, str | None]]:
        return [(at, wanted) for at, how, seen, wanted in self.seen
                if how == method and seen == name and (ranged is None or (wanted is not None) == ranged)]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert b"#" not in request.url.raw_path and b"ask=" not in request.url.raw_path   # a fragment is not sent
        path, wanted = request.url.path, request.headers.get("range")
        slashed = path.endswith(".tif/")
        name = path.rstrip("/").rsplit("/", 1)[1] if slashed else path.rsplit("/", 1)[1]
        self.seen.append((self.clock.now, request.method, (name + "/" if slashed else name) or "index", wanted))
        html = {"Content-Type": "text/html;charset=ISO-8859-1"}
        if not name:
            links = "".join(f'<tr><td><a href="{n}">{n}</a></td></tr>\n' for n in self.files)
            page = ('<html><body><table><tr><th><a href="?C=N;O=D">Name</a></th></tr>\n'
                    f'<tr><td><a href="/empiar/">Parent Directory</a></td></tr>\n{links}</table></body></html>')
            if request.method == "HEAD":                 # an index page is made on request: no length is stated
                return httpx.Response(200, headers=html, stream=httpx.ByteStream(b""))
            return answer(200, html, page.encode())
        if name not in self.files:
            return answer(404, {}, b"not found")
        turns = self.stated if request.method == "HEAD" else {**self.stated, **self.served}
        turn = turns[name](self.clock.now) if name in turns else None
        if slashed:
            if turn != "page":                           # a file is no directory
                return answer(404, html, b"<html>Not Found</html>")
            return httpx.Response(200, headers=html, stream=httpx.ByteStream(b"" if request.method == "HEAD" else PAGE))
        if turn == "page":
            return answer(301, {"Location": str(request.url.copy_with(fragment=None)) + "/"}, b"")
        if turn == "busy":
            return answer(503, {}, b"busy")
        data = self.files[name]
        if isinstance(turn, int):
            data = data[:turn]
        end = turn[1] if isinstance(turn, tuple) else len(data)     # where the ranges the host answers end
        said = {"ETag": f'"{len(data):x}-64d220b6a3300"', "Last-Modified": "Mon, 16 Mar 2026 10:54:36 GMT",
                "Accept-Ranges": "bytes"}
        if request.method == "HEAD":
            return answer(200, {**said, "Content-Length": str(len(data))}, b"")
        if wanted is None:
            return answer(200, said, data)
        first, last = (int(v) for v in wanted.removeprefix("bytes=").split("-"))
        if first >= end:
            return answer(416, {**said, "Content-Range": f"bytes */{end}"}, b"")
        body = data[first:last + 1]
        return answer(206, {**said, "Content-Range": f"bytes {first}-{first + len(body) - 1}/{len(data)}"}, body)


def answer(code: int, headers: dict[str, str], body: bytes) -> httpx.Response:
    """A response whose body is still to be read, as `io` reads it (a stream), with the length a server states."""
    return httpx.Response(code, headers={"Content-Length": str(len(body)), **headers}, stream=httpx.ByteStream(body))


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

    def series(self, planes: list[np.ndarray], first: int = 164, **how: object) -> list[str]:
        """Put the planes on the host as `humanliver_raw_<number>.tif` and return the file names, in order."""
        names = [f"humanliver_raw_{first + k:03d}.tif" for k in range(len(planes))]
        self.host.files.update({name: tiff(plane, **how) for name, plane in zip(names, planes)})
        return names

    def open(self, urls: list[str] | None = None, io: IO | None = None, mod: ModuleType | None = None,
             **params: object):
        return (mod or self.mod).open_array(Source(tuple(urls or [f"{FOLDER}::*.tif"]), params), io or self.io())


def load(name: str = HERE.name) -> ModuleType:
    """A snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    return load_snippet(HERE.parent.parent, name, set(), {"count": 2} if name != HERE.name else
                        {"count": 2, "patience_s": 2400})


@pytest.fixture
def mod() -> ModuleType:
    return load()


@pytest.fixture
def world(tmp_path: Path, mod: ModuleType, monkeypatch: pytest.MonkeyPatch):
    clock = Clock()
    monkeypatch.setattr(mod, "time", clock)             # the snippet's waits and its clock
    monkeypatch.setattr(time, "sleep", clock.waited)    # io's own waits between its tries of a request
    w = World(tmp_path, mod, clock)
    yield w
    for io in w.made:
        io.close()


def tiff(a: np.ndarray, **how: object) -> bytes:
    """One plane as a single-page TIFF: LZW strips of 16 rows unless `how` says otherwise."""
    how = {"compression": "lzw", "rowsperstrip": 16, **how}
    out = BytesIO()
    tifffile.imwrite(out, a, **{k: v for k, v in how.items() if v is not None})
    return out.getvalue()


def plane(seed: int, shape: tuple[int, int] = (1200, 1100), dtype: type = np.uint16) -> np.ndarray:
    """Noise, so that the file is as long as its pixels (about 3 MiB: three of io's blocks)."""
    return np.random.default_rng(seed).integers(0, np.iinfo(dtype).max, shape, dtype=dtype, endpoint=True)


@pytest.fixture
def pair(world: World) -> tuple[list[str], list[np.ndarray]]:
    """Two planes on the host, the ordinary humanliver_raw_164.tif and humanliver_raw_165.tif."""
    planes = [plane(1), plane(2)]
    return world.series(planes), planes


def sizes(io: IO, name: str) -> list[int | None]:
    """The sizes io heard for a file, in the order of its spellings (the url, #ask=2, #ask=3, ...)."""
    said = {u.partition("#ask=")[2] or "1": v["size"] for u, v in io.validators.items() if f"/{name}" in u}
    return [said[n] for n in sorted(said, key=int)]


# ------------------------------------------------------------------------------------- the host's bad turns

def test_the_stand_in_files_are_longer_than_a_block_and_keep_their_tables_at_the_start(pair, world):
    names, _ = pair
    with tifffile.TiffFile(BytesIO(world.host.files[names[1]])) as tif:
        page = tif.pages[0]
        assert page.compression == 5 and len(page.dataoffsets) == 75 and len(world.host.files[names[1]]) > 2 << 20
        assert page.dataoffsets[1] > 4096       # a copy cut at 4096 holds the header and the IFD, not the strips


@pytest.mark.parametrize("turn", [("past", 4096), 4096], ids=["416 past byte 4096", "a copy cut at 4096"])
def test_416s_for_ten_minutes_after_the_whole_size_was_stated_are_waited_out(world, pair, turn):
    """The stage job's failure: the size is the file's, and for ten minutes the ranges are answered from
    something of 4096 bytes (a 416 past it; from the cut copy, also a body of 4096 bytes below it)."""
    names, planes = pair
    world.host.served[names[1]] = until(600, turn)
    io = world.io()
    a = world.open(io=io, count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.now >= 600 and world.clock.sleeps == (QUICK + [60] + [120] * 30)[:len(world.clock.sleeps)]
    assert sizes(io, names[1]) == [len(world.host.files[names[1]])]         # one size request, one spelling
    assert any(w.startswith("bytes=1048576-") for _, w in world.host.asked(names[1], "GET") if w)   # the 416s
    assert world.host.asked(names[1], "GET", ranged=False) == []            # nothing was fetched whole
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0])


def test_a_416_between_two_reads_of_a_file_keeps_its_size_and_offsets(world, pair):
    names, planes = pair
    io = world.io()
    a = world.open(io=io, count=2)
    assert np.array_equal(a.read({"z": 1, "y": slice(0, 16), "x": slice(None)}), planes[1][:16])
    world.host.stated[names[1]] = between(1, 601, 951)      # every answer from something of 951 bytes
    world.clock.now = 1.0
    assert np.array_equal(a.read({"z": 1, "y": slice(900, 1000), "x": slice(5, 50)}), planes[1][900:1000, 5:50])
    assert world.clock.now >= 601 and len(world.host.asked(names[1], "HEAD")) == 1
    assert sizes(io, names[1]) == [len(world.host.files[names[1]])]


@pytest.mark.parametrize("cut", [4096, 951, 4, 0])
def test_a_size_stated_short_at_the_first_look_is_asked_again_under_another_spelling(world, pair, cut):
    names, planes = pair
    world.host.stated[names[1]] = until(600, cut)
    io = world.io()
    a = world.open(io=io, count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    said = sizes(io, names[1])
    assert said[:-1] == [cut] * (len(said) - 1) and len(said) > 8 and said[-1] == len(world.host.files[names[1]])
    assert world.clock.now >= 600 and world.clock.sleeps == (QUICK + [60] + [120] * 30)[:len(world.clock.sleeps)]
    # the look that came good is kept: a later read asks no size and goes to its spelling
    world.host.stated[names[1]] = lambda now: cut
    heads = len(world.host.asked(names[1], "HEAD"))
    assert np.array_equal(a.read({"z": 1, "y": slice(3, 40), "x": slice(None)}), planes[1][3:40])
    assert len(world.host.asked(names[1], "HEAD")) == heads


def test_an_index_page_without_a_size_at_the_first_look_is_asked_again_and_not_fetched(world, pair):
    """The host redirects the file's url to the url with a trailing slash and answers there with a page that
    states no size. Files of the series have come by range, so nothing is fetched for it."""
    names, planes = pair
    world.host.stated[names[1]] = until(600, "page")
    io = world.io()
    a = world.open(io=io, count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.now >= 600
    assert world.host.asked(names[1], "GET", ranged=False) == [] and world.host.asked(names[1] + "/", "GET") == []
    assert sizes(io, names[1])[0] is None and sizes(io, names[1])[-1] == len(world.host.files[names[1]])


def test_an_index_page_at_the_first_look_of_the_first_file_is_judged_as_a_body_and_asked_again(world, pair):
    """Nothing says yet that the host serves ranges, so the body is fetched: 951 bytes that start with `<`."""
    names, planes = pair
    world.host.stated[names[0]] = until(600, "page")
    io = world.io()
    a = world.open(io=io, count=2)
    assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == ("zyx", (2, 1200, 1100), np.uint16, "chunk", None)
    assert world.clock.now >= 600 and io.bytes_fetched < 1 << 21
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0])


def test_a_range_answered_with_the_page_after_the_size_was_stated_is_never_taken_for_the_file(world, pair):
    names, planes = pair
    world.host.served[names[1]] = until(600, "page")
    a = world.open(count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1])
    assert world.clock.now >= 600 and world.host.asked(names[1], "GET", ranged=False) == []
    world.host.served[names[0]] = between(world.clock.now, world.clock.now + 300, "page")   # a file opened before
    assert np.array_equal(a.read({"z": 0, **WHOLE}), planes[0])
    assert world.host.asked(names[0], "GET", ranged=False) == []


def test_a_host_that_answers_416_for_ever_raises_the_naming_error_after_the_full_patience(world, pair):
    names, _ = pair
    world.host.served[names[1]] = lambda now: ("past", 4096)
    a = world.open(count=2)
    with pytest.raises(world.mod.TransitFailure) as raised:
        a.read({"z": 1, **WHOLE})
    e, said = raised.value, str(raised.value)
    assert said.startswith(f"{FOLDER}{names[1]}: still failing on try {e.tries}") and e.url == FOLDER + names[1]
    assert f"{e.tries} x the host's answer: status 416 for a range inside the size stated, from something of 4096 bytes" in said
    assert "416 Requested Range Not Satisfiable" in said and f"{e.seconds:.0f} s ({e.seconds / 60:.0f} min)" in said
    assert world.clock.sleeps == QUICK + [60] + [120] * (e.tries - 9)
    # io asks a 4xx once more itself, 16 s later: the last try began 2400 s or more after the first, the one before did not
    assert e.seconds - 16 >= 2400 > e.seconds - 16 - 120 - 16 and not isinstance(e, world.mod.ShortFile)


def test_a_file_stated_short_for_ever_raises_shortfile_with_every_kind_of_answer(world, pair):
    names, _ = pair
    world.host.stated[names[1]] = lambda now: 4096 if now < 100 else 951 if now < 1000 else "page"
    a = world.open(count=2, patience_s=1500)
    with pytest.raises(world.mod.TransitFailure) as raised:
        a.read({"z": 1, **WHOLE})
    said = str(raised.value)
    assert "x the host's answer: a size of 4096 bytes, below" in said and "a size of 951 bytes, below" in said
    assert "x the host's answer: no size stated for the file" in said and "params.patience_s 1500" in said
    world.host.stated[names[1]] = lambda now: 4096
    with pytest.raises(world.mod.ShortFile, match="short file: 4096 bytes are stated, but its strip 74 of 75") as short:
        world.open(count=2, patience_s=0).read({"z": 1, **WHOLE})
    assert short.value.size == 4096 and short.value.tries == 8


@pytest.mark.parametrize("patience, tries", [(0, 8), (190, 8), (191, 9), (600, 12), (2400, 27), (7200, 67)])
def test_patience_s_says_how_long_the_tries_go_on(world, pair, patience, tries):
    names, _ = pair
    world.host.stated[names[1]] = lambda now: 4096
    a = world.open(count=2, patience_s=patience)
    with pytest.raises(world.mod.ShortFile) as raised:
        a.read({"z": 1, **WHOLE})
    assert raised.value.tries == tries and len(world.clock.sleeps) == tries - 1


@pytest.mark.parametrize("bad", ["2400", "40 min", -1, True, float("inf"), float("nan"), [2400], None])
def test_a_patience_that_is_no_number_of_seconds_is_refused_at_open(world, pair, bad):
    with pytest.raises(ValueError, match="params.patience_s must be a number of seconds"):
        world.open(count=2, patience_s=bad)


def test_what_fails_in_transit_is_waited_out_too(world, pair):
    names, planes = pair
    world.host.served[names[1]] = until(300, "busy")
    a = world.open(count=2)
    assert np.array_equal(a.read({"z": 1, **WHOLE}), planes[1]) and world.clock.now >= 300


# ------------------------------------------------------------------------------------------ raised at once

def test_a_file_that_is_gone_is_the_hosts_404(world, pair):
    names, _ = pair
    a = world.open(count=2)
    del world.host.files[names[1]]
    with pytest.raises(httpx.HTTPStatusError, match="404"):
        a.read({"z": 1, **WHOLE})
    assert world.clock.sleeps == []


def test_the_byte_cap_and_a_host_that_is_not_allowed_are_raised_at_once(world, pair):
    names, _ = pair
    a = world.open(io=world.io(cap=(1 << 20) + (1 << 19)), count=2)
    with pytest.raises(BudgetExceeded):
        a.read({"z": 1, **WHOLE})
    with pytest.raises(HostNotAllowed):
        world.open(urls=[FOLDER + n for n in names], io=world.io(hosts=("example.org",), staging="other"), count=2)
    assert world.clock.sleeps == []


@pytest.mark.parametrize("body, says", [
    (b"\x89PNG\r\n\x1a\n" + bytes(5000), "not a TIFF, and not a page of the host's"),
    (b"GIF", "not a TIFF, and not a page of the host's"),
    (tiff(plane(5, (300, 200))), "differs from the first file's uint16"),
    (tiff(plane(5, (1200, 1100), np.uint8)), "differs from the first file's uint16"),
    (tiff(np.stack([plane(5, (60, 50))] * 2)), "single-page grey YX TIFF")])
def test_a_body_that_is_no_tiff_of_the_series_is_named_and_not_asked_again(world, pair, body, says):
    names, _ = pair
    world.host.files[names[1]] = body
    a = world.open(count=2)
    with pytest.raises(ValueError, match=says) as raised:
        a.read({"z": 1, **WHOLE})
    assert names[1] in str(raised.value) and world.clock.sleeps == []


def test_count_of_another_number_fails_at_open_and_says_what_is_there(world):
    names = world.series([plane(k, (40, 30)) for k in range(3)], first=7)
    del world.host.files[names[1]]
    with pytest.raises(ValueError) as raised:
        world.open(count=3)
    assert (f"the urls stand for 2 files ({FOLDER}{names[0]} ... {FOLDER}{names[2]}), params.count says 3; no "
            "file carries 1 of the numbers from 7 to 9: 8") in str(raised.value)
    with pytest.raises(ValueError, match="params.count must be a positive integer"):
        world.open(count="3")


# ---------------------------------------------------------------------- what tiff-series-glob-checked-i584 presents

LAYOUTS = {"LZW strips of 16 rows": {}, "LZW strips of one row": {"rowsperstrip": 1},
           "LZW with predictor": {"predictor": True}, "deflate strips": {"compression": "zlib", "rowsperstrip": 64},
           "raw strips": {"compression": None, "rowsperstrip": 100}, "raw, one strip": {"compression": None, "rowsperstrip": None},
           "tiles": {"compression": "zlib", "rowsperstrip": None, "tile": (256, 256)},
           "big-endian": {"byteorder": ">"}, "BigTIFF": {"bigtiff": True},
           "uint8": {"dtype": np.uint8}, "float32": {"dtype": np.float32}}
BOXES = [{"z": 1, **WHOLE}, {"z": 0, "y": slice(700, 760), "x": slice(10, 500)}, {"z": slice(None), "y": 33, "x": slice(None)},
         {"z": slice(1, 3), "y": slice(1100, None, 7), "x": slice(None, None, 3)}, {"z": 2, "y": slice(0, 0), "x": slice(None)}]


@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_it_presents_and_reads_what_tiff_series_glob_checked_i584_does(world, layout):
    how = dict(LAYOUTS[layout])
    dtype = how.pop("dtype", np.uint16)
    planes = ([plane(k, dtype=dtype) for k in range(3)] if dtype is not np.float32 else
              [np.random.default_rng(k).random((1200, 1100), dtype=np.float32) for k in range(3)])
    world.series(planes, first=9, **how)        # ..._009, _010, _011: number order is not name order for a glob
    volume = np.stack(planes)
    mine, theirs = world.io(), world.io(staging="i584")
    a, b = world.open(io=mine, count=3), world.open(io=theirs, mod=load("tiff-series-glob-checked-i584"), count=3)
    assert (a.axes, a.shape, a.dtype, a.access, a.voxel_size_nm) == (b.axes, b.shape, b.dtype, b.access, b.voxel_size_nm)
    assert a.access == ("plane" if layout == "tiles" else "chunk")
    index = mine.bytes_fetched - theirs.bytes_fetched       # the folder's index, which the second job finds cached
    for box in BOXES:
        got, want = a.read(box), b.read(box)
        assert got.dtype == want.dtype and got.shape == want.shape and np.array_equal(got, want)
        assert np.array_equal(got, volume[box["z"], box["y"], box["x"]])
        assert mine.bytes_fetched - index == theirs.bytes_fetched       # the same blocks of the same files
    assert world.clock.sleeps == []


def test_one_file_is_a_plane_urls_join_in_binding_order_and_open_reads_the_first_file_only(world, pair):
    names, planes = pair
    world.host.files["later_3.tif"] = tiff(plane(3))
    a = world.open(urls=[FOLDER + names[1], FOLDER + names[0][:-7] + "164.tif", FOLDER + "later_3.tif"][:1])
    assert (a.axes, a.shape) == ("yx", (1200, 1100)) and np.array_equal(a.read(WHOLE), planes[1])
    with pytest.raises(ValueError, match="the file numbers must increase along the urls"):
        world.open(urls=[FOLDER + names[1], FOLDER + names[0]])
    world.host.seen.clear()
    world.open(urls=[FOLDER + names[0], FOLDER + names[1]], io=world.io(staging="fresh"), count=2)
    assert {seen for _, _, seen, _ in world.host.seen} == {names[0]}


# --------------------------------------------------------------------------------------------------- the real host

LIVE = HOSTNAME in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", "").split(",")


@pytest.mark.skipif(not LIVE, reason=f"reads {HOSTNAME}: set MIA_HARNESS_ALLOWED_HOSTS and MIA_HARNESS_JOB_BYTES")
def test_the_real_hosts_raw_165_after_an_ordinary_file(tmp_path):
    """The read of the issue, as `harness describe --binding <this> --snippets . --planes 2` makes it:
    humanliver_raw_165.tif after humanliver_raw_164.tif, paired with the cell boundary masks of the same planes.
    The numbers are those tiff-series-glob-checked-i584 gave on the same binding."""
    binding = {"record": "empiar-13356-human-liver-vem", "record_commit": "bf85c6bfe09f905092547ffdc371e80684e2acd6",
               "snippets_commit": "921938376689f07fe5810c380e7f863c845376ec",
               "raw": [{"snippet": HERE.name, "params": {"count": 2},
                        "urls": [f"{FOLDER}humanliver_raw_{n}.tif" for n in (164, 165)]}],
               "labels": [{"snippet": "png-series-glob-i1733", "params": {"count": 2}, "pairs_with": 0,
                           "label_key": "unknown-cell_boundary-semantic", "segmentation_type": "binary",
                           "urls": [f"{DATA}/humanliver_cellboundary_mask/humanliver_cellboundary_mask_{n}.png"
                                    for n in (164, 165)]}],
               "reasons": ["the probe of issue 1743"]}
    (tmp_path / "binding.yaml").write_text(yaml.safe_dump(binding))
    io = from_env(tmp_path / "work")
    try:
        out = describe_arrays(tmp_path / "binding.yaml", HERE.parent.parent, None, io, planes=2)
        print(f"\n{yaml.safe_dump(out, width=160)}\n{io.bytes_fetched} bytes fetched")
        assert out["ok"] and out["errors"] == []
        raw, label = out["raw"][0], out["labels"][0]
        assert (raw["shape"], raw["dtype"], raw["access"]) == ([2, 20000, 20000], "uint16", "chunk")
        assert raw["plane"]["z"] == 1
        assert raw["channels"] == [{"c": 0, "min": 191, "p1": 4367.5, "p50": 32374, "p99": 60933, "max": 64593}]
        assert [p["fraction_nonzero"] for p in label["planes"]] == [0.0, 0.0]
        assert io.bytes_fetched == 52790710
        assert sizes(io, "humanliver_raw_165.tif") == [872308802]       # one size request: the host was in a good turn
    finally:
        io.close()
