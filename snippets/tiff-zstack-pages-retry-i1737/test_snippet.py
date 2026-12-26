"""Tests of this snippet (issue 1737). Not loaded by the harness: only snippet.py is.

    cd harness && pixi run python -m pytest ../snippets/tiff-zstack-pages-retry-i1737/test_snippet.py

All but the last run without a network and without waiting: the snippet is loaded through the real loader and
reads through the harness's real `IO`, whose HTTP client is answered by `Host`, a stand-in for ftp.ebi.ac.uk that
can be down (every request refused or failed) from its n-th request on for a time on a mocked clock. `Clock` is
the snippet's `time`, and `io`'s own waits move it too. The last test reads the four files the issue names from
the real host, the later pair after the ordinary one, and runs only when the job may reach it:

    MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk MIA_HARNESS_JOB_BYTES=300000000 pixi run python -m pytest -s <this file>
"""
import os
import struct
import threading
import time
from io import BytesIO
from pathlib import Path
from types import ModuleType

import httpx
import imagecodecs
import numpy as np
import pytest
import tifffile

from mia_harness.api import BudgetExceeded, HostNotAllowed, Source
from mia_harness.cache import DatasetCache
from mia_harness.io import IO, from_env
from mia_harness.loader import load_snippet
from mia_harness.meter import Meter

HERE = Path(__file__).parent
HOSTNAME = "ftp.ebi.ac.uk"
BASE = f"https://{HOSTNAME}/biostudies/fire/S-BIAD/824/S-BIAD1824/Files/KO-miR187_Phenotype_Ovary/"
PROXY = "502 Bad Gateway: connect failed: [Errno 111] Connect call failed ('193.62.193.165', 443)"
QUICK = [2, 4, 8, 16, 32, 64, 64]                       # the waits before the first eight tries
BLOCK = 1 << 20


# ---------------------------------------------------------------------------------------------------- stand-ins

class Clock:
    """The snippet's `time`: `sleep` returns at once and moves `monotonic` on. `own` lists the snippet's waits;
    `io`'s waits move the clock through `passed` and are not listed."""

    def __init__(self) -> None:
        self.now, self.own = 0.0, []
        self._lock = threading.Lock()

    def monotonic(self) -> float:
        return self.now

    def passed(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds

    def sleep(self, seconds: float) -> None:
        self.own.append(seconds)
        self.passed(seconds)


class Host:
    """An HTTP host like ftp.ebi.ac.uk: HEAD, and GET with Range. `down(n, seconds, fault)` fails every request
    from the n-th on (counted from 0) until `seconds` have passed on the clock since that request: an exception
    is raised as the client raises it, a status is answered, and "cut" answers half the body asked for. `seen`
    lists (method, file name, Range)."""

    def __init__(self, clock: Clock) -> None:
        self.clock, self.files = clock, {}
        self.seen: list[tuple[str, str, str | None]] = []
        self.ignore_range = False
        self._from, self._for, self._fault, self._until = None, 0.0, None, None
        self._lock = threading.Lock()

    def down(self, from_request: int, seconds: float, fault: Exception | int | str) -> None:
        self._from, self._for, self._fault, self._until = len(self.seen) + from_request, seconds, fault, None

    def _failing(self) -> bool:
        with self._lock:
            if self._from is None or len(self.seen) <= self._from:
                return False
            if self._until is None:
                self._until = self.clock.now + self._for
            return self.clock.now < self._until

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name, wanted = request.url.path.rsplit("/", 1)[1], request.headers.get("range")
        self.seen.append((request.method, name, wanted))
        failing = self._failing()
        if failing and isinstance(self._fault, Exception):
            raise self._fault
        if failing and isinstance(self._fault, int):
            return answer(self._fault, {}, b"no")
        if name not in self.files:
            return answer(404, {}, b"not found")
        data = self.files[name]
        said = {"ETag": f'"{len(data):x}-64d220b6a3300"', "Last-Modified": "Mon, 16 Mar 2026 10:54:36 GMT",
                "Accept-Ranges": "bytes"}
        if request.method == "HEAD":
            return answer(200, {**said, "Content-Length": str(len(data))}, b"")
        if wanted is None or self.ignore_range:
            return answer(200, said, data)
        first, last = (int(v) for v in wanted.removeprefix("bytes=").split("-"))
        body = data[first:last + 1]
        said["Content-Range"] = f"bytes {first}-{first + len(body) - 1}/{len(data)}"
        return answer(206, said, body[:len(body) // 2] if failing else body)        # "cut": a short body


def answer(code: int, headers: dict[str, str], body: bytes) -> httpx.Response:
    return httpx.Response(code, headers={"Content-Length": str(len(body)), **headers}, stream=httpx.ByteStream(body))


class World:
    """One test's clock, host and jobs. `io()` is a job's IO as the harness makes it, answered by the host."""

    def __init__(self, tmp: Path, mod: ModuleType, clock: Clock) -> None:
        self.tmp, self.mod, self.clock, self.host = tmp, mod, clock, Host(clock)
        self.made: list[IO] = []

    def io(self, hosts: tuple[str, ...] = (HOSTNAME,), cap: int = 1 << 30) -> IO:
        cache = DatasetCache(self.tmp / "shared", self.tmp / f"private{len(self.made)}", True)
        client = httpx.Client(transport=httpx.MockTransport(self.host), follow_redirects=False)
        self.made.append(IO(cache, self.tmp / f"staging{len(self.made)}", cap, set(hosts), client=client,
                            meter=Meter(self.tmp / "transfers", timer=False)))
        return self.made[-1]

    def put(self, name: str, data: bytes) -> str:
        self.host.files[name.rsplit("/", 1)[-1]] = data
        return BASE + name

    def open(self, url: str, io: IO | None = None, **params: object):
        return self.mod.open_array(Source((url,), params), io or self.io())

    def gets(self, name: str) -> list[str | None]:
        return [wanted for method, seen, wanted in self.host.seen if method == "GET" and seen == name]


@pytest.fixture
def mod() -> ModuleType:
    """The snippet as the harness loads it: through the loader, which checks snippet.yaml and the params' names."""
    return load_snippet(HERE.parent.parent, HERE.name, set(), {"axes": "zyx"})


@pytest.fixture
def world(tmp_path: Path, mod: ModuleType, monkeypatch: pytest.MonkeyPatch):
    clock = Clock()
    monkeypatch.setattr(mod, "time", clock)             # the snippet's waits and its clock
    monkeypatch.setattr(time, "sleep", clock.passed)    # io's own waits between its tries of a request
    w = World(tmp_path, mod, clock)
    yield w
    for io in w.made:
        io.close()


# ------------------------------------------------------------------------------------------------------- files

def tiff(planes: np.ndarray, description: str | None = None, order: str = ">", between: bool = False,
         compression: int = 1, rps: int | None = None, resolution: tuple[int, int] | None = None,
         chain: int | None = None) -> bytes:
    """A classic TIFF of grey pages, written here so that it is laid out as the entry's files are: the IFDs of
    pages 1.. behind all pixels as ImageJ leaves them, or (`between`) each page's strips followed by its IFD as
    the label files have them; `description` on page 0; LZW strips with `compression=5`. `chain` ends the chain
    of IFDs after that many pages."""
    nz, ny, nx = planes.shape
    stored, rps = planes.dtype.newbyteorder(order), rps or ny
    out = bytearray((b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, 0))
    link = 4                                            # where the offset of the next IFD is to be written

    def strips(plane: np.ndarray) -> tuple[list[int], list[int]]:
        offsets, counts = [], []
        for top in range(0, ny, rps):
            body = plane[top:top + rps].astype(stored).tobytes()
            body = imagecodecs.lzw_encode(body) if compression == 5 else body
            offsets.append(len(out))
            counts.append(len(body))
            out.extend(body + b"\0" * (len(body) % 2))
        return offsets, counts

    def ifd(k: int, offsets: list[int], counts: list[int]) -> None:
        nonlocal link
        kind = {"u": 1, "i": 2, "f": 3}[planes.dtype.kind]
        entries: list[tuple[int, int, int, bytes]] = [
            (256, 4, 1, struct.pack(order + "I", nx)), (257, 4, 1, struct.pack(order + "I", ny)),
            (258, 3, 1, struct.pack(order + "H", planes.dtype.itemsize * 8)),
            (259, 3, 1, struct.pack(order + "H", compression)), (262, 3, 1, struct.pack(order + "H", 1)),
            (273, 4, len(offsets), struct.pack(f"{order}{len(offsets)}I", *offsets)),
            (277, 3, 1, struct.pack(order + "H", 1)), (278, 4, 1, struct.pack(order + "I", rps)),
            (279, 4, len(counts), struct.pack(f"{order}{len(counts)}I", *counts)),
            (339, 3, 1, struct.pack(order + "H", kind))]
        if k == 0 and description is not None:
            text = description.encode() + b"\0"
            entries.append((270, 2, len(text), text))
        if k == 0 and resolution is not None:
            entries += [(tag, 5, 1, struct.pack(order + "II", *resolution)) for tag in (282, 283)]
        fields = b""
        for tag, field, count, value in sorted(entries):
            if len(value) > 4:                          # the values lie before the IFD, the field points at them
                at = len(out)
                out.extend(value + b"\0" * (len(value) % 2))
                value = struct.pack(order + "I", at)
            fields += struct.pack(order + "HHI", tag, field, count) + value.ljust(4, b"\0")
        at = len(out)
        out[link:link + 4] = struct.pack(order + "I", at)
        out.extend(struct.pack(order + "H", len(entries)) + fields + b"\0\0\0\0")
        link = len(out) - 4

    if between:
        for k in range(nz):
            placed = strips(planes[k])
            if chain is None or k < chain:
                ifd(k, *placed)
    else:
        first = strips(planes[0])
        ifd(0, *first)
        rest = [strips(plane) for plane in planes[1:]]
        for k, placed in enumerate(rest[:None if chain is None else chain - 1], 1):
            ifd(k, *placed)
    return bytes(out)


def raw_file(nz: int = 12, ny: int = 300, nx: int = 400, seed: int = 0, count: str = "channels",
             **how: object) -> tuple[bytes, np.ndarray]:
    """An ImageJ stack like B8_211_W8.tif: big-endian uint8, one raw strip a page, the pages counted as channels."""
    planes = np.random.default_rng(seed).integers(0, 256, (nz, ny, nx), np.uint8)
    named = f"{count}={nz}\n" if count else ""
    text = f"ImageJ=1.53t\nimages={nz}\n{named}unit=microns\nspacing=6.0551\nloop=false"
    return tiff(planes, text, resolution=(184614, 1000000), **how), planes


def label_file(nz: int = 12, ny: int = 300, nx: int = 400, seed: int = 1, **how: object) -> tuple[bytes, np.ndarray]:
    """A label file like B8_211_W8_lb.tif: little-endian uint16, one LZW strip a page, each page followed by its
    IFD, no ImageJ header; the ids are noise, so that the file is long (over 4 blocks from 20 planes)."""
    planes = np.random.default_rng(seed).integers(0, 65536, (nz, ny, nx), np.uint16)
    planes[:, :40] = 0
    text = "BoundingBox 0 0.00406794 0 0.00602879 0 0.00306994"
    return tiff(planes, text, order="<", between=True, compression=5, **how), planes


def written(planes: np.ndarray, **how: object) -> bytes:
    """A TIFF as tifffile writes it."""
    buffer = BytesIO()
    tifffile.imwrite(buffer, planes, **how)
    return buffer.getvalue()


BOXES = [{"z": 5, "y": slice(20, 276), "x": slice(100, 356)}, {"z": slice(3, 9), "y": slice(0, 64), "x": slice(336, 400)},
         {"z": slice(None, None, 5), "y": slice(250, 10, -7), "x": 3}, {"z": -1, "y": 299}, {"z": slice(4, 4)},
         {"y": slice(30, 31), "x": slice(None, None, 2)}]


def same(array, planes: np.ndarray) -> None:
    for box in BOXES:
        want = planes[box.get("z", slice(None)), box.get("y", slice(None)), box.get("x", slice(None))]
        got = array.read(box)
        assert got.dtype == planes.dtype.newbyteorder("=") and got.shape == want.shape and np.array_equal(got, want)


@pytest.fixture
def pairs(world: World) -> list[tuple[str, np.ndarray, str, np.ndarray]]:
    """The issue's files on the host: 104dpf/B6_104_M20 and its label, then 211dpf/B8_211_W8 and its label."""
    made = []
    for seed, stem, nz in ((0, "104dpf/B6_104_M20", 20), (2, "211dpf/B8_211_W8", 22)):
        raw, planes = raw_file(nz, seed=seed)
        label, ids = label_file(nz, seed=seed + 1)
        assert len(label) > 4 * BLOCK
        with tifffile.TiffFile(BytesIO(label)) as tif:      # what tifffile makes of the file written here
            assert len(tif.pages) == nz and tif.pages[0].compression == 5 and not tif.is_imagej
            assert np.array_equal(tif.pages[nz - 1].asarray(), ids[-1])
        made.append((world.put(f"{stem}.tif", raw), planes, world.put(f"{stem}_lb.tif", label), ids))
    return made


def job(world: World, pairs: list, io: IO | None = None) -> None:
    """What a job does with the issue's files, in the issue's order: the ordinary pair, then the later one."""
    io = io or world.io()
    for raw_url, planes, label_url, ids in pairs:
        raw, label = world.open(raw_url, io, axes="zyx"), world.open(label_url, io)
        assert raw.axes == label.axes == "zyx" and raw.shape == label.shape == planes.shape
        assert (raw.dtype, raw.access, label.dtype, label.access) == (np.uint8, "chunk", np.uint16, "plane")
        assert raw.voxel_size_nm == pytest.approx({"z": 6055.1, "y": 5416.707, "x": 5416.707}, rel=1e-6)
        assert label.voxel_size_nm is None
        same(raw, planes)
        same(label, ids)


# ------------------------------------------------------------------------------------------------------- tests

def test_reads_the_later_pair_after_the_ordinary_one(world: World, pairs: list) -> None:
    job(world, pairs)
    assert world.clock.own == []                        # nothing failed: nothing waited
    assert not any(method == "GET" and wanted is None for method, _, wanted in world.host.seen)   # never staged


def test_what_open_and_a_read_ask_for(world: World, pairs: list) -> None:
    raw_url, planes, label_url, ids = pairs[1]
    raw, label = world.open(raw_url, axes="zyx"), world.open(label_url)
    size = len(world.host.files["B8_211_W8_lb.tif"])
    # the raw: its first block, and its last, where the IFDs lie behind the pixels
    assert world.gets("B8_211_W8.tif") == ["bytes=0-1048575", f"bytes=2097152-{len(world.host.files['B8_211_W8.tif']) - 1}"]
    # the label: three blocks of IFDs between pages, then the rest of the file, whole
    assert world.gets("B8_211_W8_lb.tif") == ["bytes=0-1048575", "bytes=1048576-2097151", "bytes=2097152-3145727",
                                              f"bytes=3145728-{size - 1}"]
    asked = len(world.host.seen)
    assert np.array_equal(label.read({"z": 7}), ids[7]) and len(world.host.seen) == asked   # a read asks nothing
    assert np.array_equal(raw.read({"z": 3, "y": slice(0, 8)}), planes[3, :8]) and len(world.host.seen) == asked


@pytest.mark.parametrize("fault", [
    httpx.ProxyError(PROXY), httpx.ConnectError("[Errno 111] Connection refused"), 502, 503, 408, "cut",
    httpx.ReadTimeout("timed out"), httpx.RemoteProtocolError("peer closed connection")], ids=lambda f: str(f)[:24])
def test_survives_the_host_going_down_at_any_request(world: World, pairs: list, fault: Exception | int | str) -> None:
    """The host refuses everything for 10 minutes on the clock (longer than four of `io`'s requests wait, 141 s
    each) from its n-th request on, for every n of the job: the size requests, the headers, the IFDs behind the
    raws' pixels, the chunks of the labels taken whole, the reads of rows. The job reads the same pixels."""
    job(world, pairs)
    total = len(world.host.seen)
    assert total >= 12
    steps = range(total) if isinstance(fault, httpx.ProxyError) else (0, 1, 2, 4, total - 6, total - 1)
    for n in steps:
        world.clock.own.clear()
        world.host.down(n, 600, fault)
        job(world, pairs)                               # a new job: nothing is held from the one before
        if fault == "cut" and world.host.seen[world.host._from][0] == "HEAD":
            continue                                    # a size request has no body to cut
        assert world.clock.own[:1] == [2], n            # `io` gave up on a request, and the snippet asked again
        assert world.clock.own == (QUICK + [64] * 30)[:len(world.clock.own)]   # a 408 `io` asks twice: more waits


def test_a_host_that_stays_down_names_the_url_and_reads_again_when_it_is_back(world: World, pairs: list) -> None:
    raw_url, planes, label_url, ids = pairs[1]
    io = world.io()
    raw = world.open(raw_url, io, axes="zyx")
    world.host.down(0, 1e9, httpx.ProxyError(PROXY))
    with pytest.raises(world.mod.TransitFailure) as failure:
        raw.read({"z": 10, "y": slice(0, 64)})          # rows in the file's second block, which the open did not read
    assert raw_url in str(failure.value) and "ProxyError: 502 Bad Gateway: connect failed" in str(failure.value)
    waits = world.clock.own
    assert waits[:7] == QUICK and set(waits[7:]) == {64} and len(waits) >= 8
    assert world.clock.now >= world.mod.PATIENCE        # half an hour after the first failure, not before
    world.clock.own.clear()
    with pytest.raises(world.mod.TransitFailure, match="B8_211_W8_lb.tif"):
        world.open(label_url, io)
    world.host.down(0, 0, 503)                          # the host is back
    same(raw, planes)
    same(world.open(label_url, io), ids)


def test_what_is_not_transit_is_raised_at_once(world: World, pairs: list) -> None:
    raw_url, planes, label_url, ids = pairs[0]
    with pytest.raises(httpx.HTTPStatusError, match="404"):
        world.open(BASE + "104dpf/B6_104_M21.tif", axes="zyx")
    with pytest.raises(HostNotAllowed):
        world.open(raw_url, world.io(hosts=("www.ebi.ac.uk",)), axes="zyx")
    with pytest.raises(BudgetExceeded):
        world.open(label_url, world.io(cap=3 * BLOCK))
    assert world.clock.own == []
    for final in (FileNotFoundError(2, "no"), RuntimeError("cap"), ValueError("bad"), KeyError("k"),
                  httpx.HTTPStatusError("403", request=httpx.Request("GET", raw_url), response=httpx.Response(403))):
        with pytest.raises(type(final)):
            world.mod._retry(lambda: (_ for _ in ()).throw(final), raw_url)
    assert world.clock.own == []


def test_each_failure_in_transit_is_tried_again(world: World) -> None:
    request = httpx.Request("GET", BASE)
    for error in (httpx.ProxyError(PROXY), httpx.ConnectError("refused"), httpx.ConnectTimeout("t"),
                  httpx.ReadError("r"), httpx.RemoteProtocolError("cut"), ConnectionRefusedError(111, "refused"),
                  ConnectionResetError(104, "reset"), TimeoutError("t"), OSError("expected 8 bytes, got 4"),
                  *(httpx.HTTPStatusError(str(code), request=request, response=httpx.Response(code))
                    for code in (500, 502, 503, 504, 429, 408))):
        world.clock.own.clear()
        left = [error] * 9                              # nine failures in a row, then the answer

        def step() -> str:
            if left:
                raise left.pop()
            return "came"

        assert world.mod._retry(step, BASE) == "came", error
        assert world.clock.own == QUICK + [64, 64], error


def test_without_read_many_and_on_a_host_without_ranges(world: World, pairs: list) -> None:
    raw_url, planes, label_url, ids = pairs[1]

    class Older:                                        # a harness pinned before io.read_many
        def __init__(self, io: IO) -> None:
            self.open, self.fetch = io.open, io.fetch

    older = Older(world.io())
    same(world.open(raw_url, older, axes="zyx"), planes)
    same(world.open(label_url, older), ids)
    world.host.ignore_range = True                      # the file is fetched whole, and `access` says so
    for url, values, params in ((raw_url, planes, {"axes": "zyx"}), (label_url, ids, {})):
        staged = world.open(url, world.io(), **params)
        assert staged.access == "file" and staged.shape == values.shape
        same(staged, values)


def test_axes_param_names_what_the_file_counts(world: World) -> None:
    for count, letter in (("channels", "c"), ("frames", "t"), ("", "?")):
        url = world.put(f"counted-{count}.tif", raw_file(count=count)[0])
        for given in ({}, {"axes": "tyx"}, {"axes": "czyx"}):
            with pytest.raises(ValueError) as refused:
                world.open(url, **given)
            said = str(refused.value)
            assert f"{letter}=12" in said and "the one value that fits is 'zyx'" in said and "images=12" in said
            assert "tiff-imagej-hyperstack-palette-range-i1652" in said
        assert world.open(url, axes="zyx").axes == "zyx"
    data, planes = raw_file(count="slices")             # a header that counts slices is a z stack by itself
    url = world.put("slices.tif", data)
    for given in ({}, {"axes": "zyx"}):
        same(world.open(url, **given), planes)
    plain = world.put("plain_lb.tif", label_file()[0])  # so is a file without a header
    assert world.open(plain, axes="zyx").axes == "zyx"
    for bad, target in ((slice(None), plain), (slice(None), url)):
        with pytest.raises(ValueError, match="params.axes 'tyx' does not fit.*the array is 'zyx'"):
            world.open(target, axes="tyx")
    with pytest.raises(ValueError, match="not the string 'zyx'"):
        world.open(url, axes=["z", "y", "x"])
    one = world.put("one.tif", tiff(planes[:1], "ImageJ=1.53t\nunit=microns"))
    assert world.open(one).axes == "yx" and np.array_equal(world.open(one).read({"y": slice(5, 9)}), planes[0, 5:9])
    with pytest.raises(ValueError, match="does not fit.*the array is 'yx'"):
        world.open(one, axes="zyx")


def test_variants_of_the_two_kinds(world: World) -> None:
    rng = np.random.default_rng(7)
    for i, (dtype, order, rps) in enumerate(((np.uint16, "<", None), (np.int16, ">", 37), (np.float32, "<", 1))):
        planes = (rng.random((12, 300, 400)) * 1000).astype(dtype)
        text = "ImageJ=1.53t\nimages=12\nslices=12\nunit=nm\nspacing=10.0"
        for between in (False, True):                   # IFDs behind the pixels, and between the pages
            array = world.open(world.put(f"raw{i}{between}.tif", tiff(planes, text, order, between, rps=rps,
                                                                      resolution=(148262, 1000000))))
            assert array.access == "chunk" and array.voxel_size_nm == pytest.approx({"z": 10, "y": 6.7448, "x": 6.7448},
                                                                                    rel=1e-4)
            same(array, planes)
    ids = rng.integers(0, 3000, (12, 300, 400), np.uint16)
    strips = world.open(world.put("strips_lb.tif", tiff(ids, None, "<", True, compression=5, rps=37)))
    assert strips.access == "chunk"                     # strips of 37 rows: a read decodes those under its box
    same(strips, ids)
    for i, how in enumerate(({"compression": "zlib"}, {"compression": "packbits"}, {"compression": "lzw", "predictor": True},
                             {"compression": "zlib", "predictor": True, "byteorder": ">", "rowsperstrip": 50}, {})):
        url = world.put(f"tifffile{i}.tif", written(ids, metadata=None, **how))    # plain files, as tifffile lays them out
        same(world.open(url), ids)
    big = written(ids.astype(np.uint8), imagej=True, bigtiff=True, metadata={"axes": "ZYX"})
    same(world.open(world.put("big.tif", big)), ids.astype(np.uint8))


def test_a_walk_that_disagrees_and_files_of_other_readers(world: World) -> None:
    data, planes = raw_file()
    cases = {
        "more.tif": (raw_file(count="slices")[0].replace(b"images=12\nslices=12", b"images=13\nslices=13"),
                     "13 pages of 120000 bytes .* are more than the file's"),
        "ends.tif": (raw_file(nz=12, chain=11)[0], "12 pages, and the chain of IFDs ends after 11 .*last of 2 walks"),
        "further.tif": (raw_file(nz=13)[0].replace(b"images=13\nchannels=13", b"images=12\nchannels=12"),
                        "12 pages, and the file has more"),
        "hyper.tif": (tiff(planes, "ImageJ=1.53t\nimages=12\nchannels=3\nslices=4"), "i1652's"),
        "shaped.tif": (written(planes), "tifffile shaped TIFF.*tiff-shaped-pages-i676"),
        "ome.ome.tif": (written(planes, ome=True, metadata={"axes": "ZYX"}), "an OME-TIFF"),
        "rgb.tif": (written(planes[:3].transpose(1, 2, 0), photometric="rgb", metadata=None), "photometric RGB"),
        "tiled.tif": (written(planes, tile=(64, 64), metadata=None), "in tiles"),
        "jpeg.tif": (written(planes, compression="jpeg", metadata=None), "compression JPEG"),
        "page.tif": (b"<html><body>502 Bad Gateway</body></html>" * 3, "not a TIFF.*<html>"),
    }
    for name, (body, said) in cases.items():
        with pytest.raises(ValueError, match=said):
            world.open(world.put(name, body), axes="zyx")
    # the label file's chain cut after 5 pages is a file of 5 pages: no header states another number
    short, ids = label_file(chain=5)
    assert world.open(world.put("short_lb.tif", short)).shape == (5, 300, 400)
    with pytest.raises(ValueError, match="one file, one stack"):
        world.mod.open_array(Source((BASE + "a.tif", BASE + "b.tif"), {}), world.io())
    with pytest.raises(ValueError, match="plain http url"):
        world.open(BASE + "stacks.zip::a.tif")
    assert world.clock.own == []                        # what a file holds is never asked for again


@pytest.mark.skipif(HOSTNAME not in os.environ.get("MIA_HARNESS_ALLOWED_HOSTS", ""),
                    reason="reads the real host: MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk and MIA_HARNESS_JOB_BYTES")
def test_the_issues_files_on_the_real_host(tmp_path: Path, mod: ModuleType) -> None:
    """211dpf/B8_211_W8.tif and its label after 104dpf/B6_104_M20.tif and its label, in one job, against
    tifffile's decode of the same pages."""
    io = from_env(tmp_path)
    try:
        for stem, shape, voxel in (("104dpf/B6_104_M20", (303, 1560, 978), (2998.2, 1802.903, 1803.202)),
                                   ("211dpf/B8_211_W8", (508, 1114, 752), (6055.1, 5416.707, 5416.707))):
            before = io.bytes_fetched
            raw = mod.open_array(Source((f"{BASE}{stem}.tif",), {"axes": "zyx"}), io)
            opened = io.bytes_fetched
            label = mod.open_array(Source((f"{BASE}{stem}_lb.tif",), {}), io)
            assert raw.shape == label.shape == shape and raw.axes == label.axes == "zyx"
            assert (raw.dtype, raw.access, label.dtype, label.access) == (np.uint8, "chunk", np.uint16, "plane")
            assert raw.voxel_size_nm == pytest.approx(dict(zip("zyx", voxel)), rel=1e-6) and label.voxel_size_nm is None
            nz, ny, nx = shape
            boxes = [{"z": nz // 2, "y": slice(ny // 2 - 128, ny // 2 + 128), "x": slice(nx // 2 - 128, nx // 2 + 128)},
                     {"z": slice(nz - 2, nz), "y": slice(0, 64), "x": slice(nx - 64, nx)}]
            for array, name in ((raw, f"{stem}.tif"), (label, f"{stem}_lb.tif")):
                with tifffile.TiffFile(io.open(BASE + name)) as tif:
                    assert len(tif.pages) == nz
                    for box in boxes:
                        pages = [box["z"]] if isinstance(box["z"], int) else range(nz)[box["z"]]
                        want = np.stack([tif.pages[k].asarray()[box["y"], box["x"]] for k in pages])
                        assert np.array_equal(array.read(box), want if isinstance(box["z"], slice) else want[0])
            ids = np.unique(label.read(boxes[0]))
            print(f"\n{stem}: zyx {shape}, raw open {opened - before:,} bytes, {len(ids)} ids in the label's "
                  f"middle patch, {io.bytes_fetched - before:,} bytes with tifffile's pages")
    finally:
        io.close()
