"""All snippet network I/O (SPEC §2): range files, whole-file fetches, byte cap, validators, host checks.

Generic transport, the same for every host (SPEC §0): a server it cannot serve is a finding of the debugging round,
decided by a person, not a new branch here. The three branches it has for single hosts are listed there."""
from __future__ import annotations

import hashlib
import io
import itertools
import json
import math
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, Callable, Iterator, TypeVar
from urllib.parse import urlsplit

import httpx

from . import remotezip
from .api import BudgetExceeded, HostNotAllowed, NeedsFetch
from .cache import DatasetCache
from .meter import Meter, failed

BLOCK = 1 << 20          # range reads are aligned to, and cached in, 1 MiB blocks
PIECE = 8 * BLOCK        # anything longer (a run of missing blocks, a file, a zip member) is asked for in pieces
PARALLEL = 4             # requests a job has in flight at once: a slow host limits each connection, not the client;
#                          a host that states its rate limit is sent one at a time
MAX_REDIRECTS = 10
DRAIN = 1 << 16          # an answer's unread body is read up to this far when it ends, so that its connection is kept
HEAD_REFUSED = (400, 403, 404, 405)   # what a host answers a HEAD it does not take, though it serves the file to a GET
GLOB_CHARS = "*?["
# seconds before each further attempt of a request a server dropped, 28 minutes in all: hosts fail in bursts, and
# a job that waits one out keeps what it read. In an outage a request is sent once every five minutes.
RETRY_WAIT = (1.0, 4.0, 16.0, 60.0, 120.0, 300.0, 300.0, 300.0, 300.0, 300.0)
REPEAT_WAIT = 16.0       # seconds before the one repeat of a 4xx that names no wait
RATE_RESERVE = 8         # requests left in a host's rate limit window at which a job waits for the window's reset
RATE_WAIT_MAX = 120.0    # the longest one wait for a rate limit, whatever the server asks for
RATE_PATIENCE = 900.0    # seconds one request waits on 429s in all before the 429 is final
HEADER_SLACK = 1024      # bytes asked for past a member's local header as guessed: its extra field is not in the directory
S = TypeVar("S")
T = TypeVar("T")


class IO:
    def __init__(self, cache: DatasetCache, staging_dir: Path, byte_cap: int, allowed_hosts: set[str],
                 client: httpx.Client | None = None, meter: Meter | None = None, user_agent: str = ""):
        self.cache, self.staging_dir, self.byte_cap = cache, Path(staging_dir), byte_cap
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self._own_client = client is None
        self._client = client or httpx.Client(follow_redirects=False, timeout=60)
        self.meter = meter or Meter()            # what each host was asked and answered, per minute
        self.bytes_fetched = 0
        self._counting = threading.Lock()        # pieces and files are fetched on threads
        self._listing = threading.Lock()         # one thread reads a zip's directory or an index page
        self._slots = threading.BoundedSemaphore(PARALLEL)
        self.validators: dict[str, dict] = {}   # url -> {"etag", "last_modified", "size"}
        self._zips: dict[str, dict] = {}         # zip url -> members by name
        self._dirs: dict[str, list[str]] = {}    # directory url -> the names its index links to
        self._resume: dict[str, float] = {}      # host -> the time its next request may be sent, by its rate limit
        self._turns: dict[str, threading.RLock] = {}   # host that states its rate limit -> its one request in flight
        # the User-Agent of every request, as the deployment set it, in the printable ASCII a header carries; with
        # none set, nothing is said of the deployment and the HTTP library's own goes out
        self.agent = "".join(char for char in user_agent if " " <= char <= "~").strip() or None
        self._request = threading.local()        # `failures`: this thread's request's failed attempts
        # where blocks outlast the job, for a later attempt at the same work (`stage --blocks`); None: every block
        # is the job's own, under its staging directory
        self.blocks_dir: Path | None = None
        self.bytes_kept = 0                      # of bytes_fetched, what was read from blocks an earlier job kept
        self._counted: set[tuple[Path, int]] = set()   # the blocks (directory, number) this job counted to its cap

    def close(self) -> None:
        try:
            self.cache.flush()
        finally:
            if self._own_client:
                self._client.close()
            self.meter.close()

    def open(self, url: str) -> BinaryIO:
        """Seekable file whose reads are range GETs, cached on disk in 1 MiB blocks; a long read is several
        requests at once."""
        url, member = _split(url)
        if member is None:
            if (local := self._local(url)) is not None:   # fetched before, or dropped by hand: no network
                return open(local, "rb")
            return _RangeFile(self, url, 0, self._size(url))
        if self._offline(url) and (local := self.cache.get(_member_key(url, member, self._head(url)))) is not None:
            return open(local, "rb")   # a fetch extracted it: no directory read, which an offline job cannot make
        info = self._member(url, member)
        if info.compress_type == remotezip.ZIP_DEFLATED:
            raise NeedsFetch(f"{member!r} is compressed; use io.fetch")
        return _RangeFile(self, url, self._data_offset(url, info), info.file_size)

    def fetch(self, url: str) -> Path:
        """Local path of the whole file, through the dataset cache; a hit costs 0 bytes. A file or zip member
        longer than PIECE comes by range requests, several at once."""
        url, member = _split(url)
        if member is None:
            key = _key(url, self._head(url))
            return self.cache.get(key) or self.cache.put(key, lambda p: self._whole(url, p))
        key = _member_key(url, member, self._head(url))
        if self._offline(url) and (local := self.cache.get(key)) is not None:
            return local   # written whole and CRC-checked by the fetch; the zip's directory is out of reach anyway
        info = self._member(url, member)

        def write(p: Path) -> None:
            if info.compress_size <= PIECE or self._local(url) is not None:
                self._retry(lambda: remotezip.extract(self._member_bytes(url, info), info, p))
                return
            offset = self._data_offset(url, info)
            end = offset + info.compress_size
            stored = p.with_name(f"{p.name}.stored")   # the member as the zip holds it; inflated and checked from here
            try:
                self._download(url, offset, end, stored)
                with open(stored, "rb") as fh:
                    remotezip.extract(iter(lambda: fh.read(BLOCK), b""), info, p)
            finally:
                stored.unlink(missing_ok=True)

        return self.cache.get(key, check=lambda p: remotezip.crc_ok(p, info)) or self.cache.put(key, write)

    def fetch_all(self, urls: list[str]) -> list[Path]:
        """`fetch` of each url, side by side; the paths in the urls' order."""
        return self._together(self.fetch, urls)

    def list(self, url: str) -> list[str]:
        """The entries of a container: a zip's member names, or the names an HTTP directory index (a url ending
        in `/`) links to, subdirectories with their trailing `/`."""
        url, member = _split(url)
        if member is not None:
            raise ValueError(f"io.list takes a zip or directory url, not a member: {member!r}")
        return list(self._index(url)) if url.endswith("/") else list(self._directory(url))

    def expand(self, url: str) -> list[str]:
        """A `<zip>::<glob>` url as its matching member urls, a `<dir>/::<glob>` url as the matching files' plain
        urls, sorted by name (fnmatch syntax; `*` crosses `/`); any other url as itself."""
        container, member = _split(url)
        if member is None or not any(ch in member for ch in GLOB_CHARS):
            return [url]
        names = sorted(n for n in self.list(container) if not n.endswith("/") and fnmatchcase(n, member))
        if not names:
            raise ValueError(f"no member of {container} matches {member!r}")
        return [container + n if container.endswith("/") else f"{container}::{n}" for n in names]

    # -- directory indexes

    def _index(self, url: str) -> list[str]:
        """The names an HTTP directory index links to, from the dataset cache when a fetch stored them (an offline
        stage job expands a glob from it), else one GET of the page, stored for the next job."""
        with self._listing:
            if url not in self._dirs:
                key = _key(f"{url}::", self._head(url))   # the listing's entry, under the directory's validators
                if (local := self.cache.get(key)) is None:
                    names = _index_names(self._retry(lambda: b"".join(self._get(url))).decode("utf-8", "replace"))
                    local = self.cache.put(key, lambda p: p.write_text(json.dumps(names)))
                self._dirs[url] = json.loads(local.read_text())
            return self._dirs[url]

    # -- zip members

    # ponytail: member access needs Range; on a server that ignores it, even fetch(member) raises NeedsFetch.
    # The fallback is downloading the whole zip into the dataset cache and reading members locally.

    def _directory(self, url: str) -> dict:
        """Members by name, from the dataset cache when a fetch stored the directory there (an offline stage job
        can expand a member glob from it), else one tail read of the zip, stored for the next job."""
        with self._listing:
            if url not in self._zips:
                key = _key(f"{url}::", self._head(url))   # the directory's entry, under the zip's validators
                if (local := self.cache.get(key)) is not None:
                    self._zips[url] = remotezip.directory_from_json(local.read_bytes())
                else:
                    members = remotezip.read_directory(_RangeFile(self, url, 0, self._size(url)))
                    self.cache.put(key, lambda p: p.write_bytes(remotezip.directory_to_json(members)))
                    self._zips[url] = members
            return self._zips[url]

    def note_fetched(self, url: str) -> None:
        """Record in files.json that every member `url` names (`<zip>::<member or glob>`) is in the cache, so a
        worker can tell a zip whose validators are known from one whose members are there."""
        zip_url, member = _split(url)
        if member is not None and self.cache.writable:
            self.cache.manifest_put(f"{zip_url}::{member}", self._head(zip_url), "members")

    def _member(self, url: str, member: str):
        info = self._directory(url).get(member)
        if info is None:
            raise KeyError(f"no member {member!r} in {url}")
        return info

    def _data_offset(self, url: str, info) -> int:
        """One 30-byte range request for the local header, not a 1 MiB block."""
        head = self._retry(lambda: b"".join(self._bytes(url, info.header_offset, info.header_offset + 30)))
        return remotezip.data_offset(head, info)

    def _member_bytes(self, url: str, info) -> Iterator[bytes]:
        """The member's bytes as the zip holds them, its local header and data in one range request: a host that
        limits requests counts each. A header longer than guessed costs a second request for the data."""
        start = info.header_offset
        end = min(self._size(url), start + 30 + len(info.filename.encode()) + HEADER_SLACK + info.compress_size)
        chunks = self._bytes(url, start, end)
        head = b""
        for chunk in chunks:
            head += chunk
            if len(head) >= 30:
                break
        drop, left = remotezip.data_offset(head[:30], info) - start, info.compress_size
        if drop + left > end - start:
            chunks.close()
            yield from self._bytes(url, start + drop, start + drop + left)
            return
        for chunk in itertools.chain([head], chunks):   # to the end, so a body cut short is noticed
            chunk, drop = chunk[drop:], max(0, drop - len(chunk))
            if chunk and left:
                yield chunk[:left]
                left -= len(chunk[:left])

    def _local(self, url: str) -> Path | None:
        """The whole file in the dataset cache (fetched before, or dropped by hand), or None."""
        return self.cache.get(_key(url, self._head(url)))

    def _offline(self, url: str) -> bool:
        """No request may go to this URL: a manual:// one, or a host the job is not allowed (a stage from the raw
        cache). It resolves from files.json and the cache entries alone."""
        return url.startswith("manual://") or not self.allows((urlsplit(url).hostname or "").lower())

    def allows(self, host: str) -> bool:
        """Whether the job may ask this host (lowercase): it is in the list, or under the domain of an entry
        `*.<domain>`, which a person approved for a host that names a server per download."""
        return host in self.allowed_hosts or any(
            entry.startswith("*.") and host.endswith(entry[1:]) for entry in self.allowed_hosts)

    def _bytes(self, url: str, start: int, end: int) -> Iterator[bytes]:
        """Bytes [start, end): from the cached whole file when there is one, else a range GET."""
        if (local := self._local(url)) is not None:
            with open(local, "rb") as fh:
                fh.seek(start)
                yield fh.read(end - start)
            return
        yield from self._get(url, start, end)

    # -- HTTP

    def _retry(self, attempt: Callable[[], T]) -> T:
        """`attempt` again after a failure, by the first of these rules that the failure fits:
        1. A 404 or 410, or a status below 400 (a 3xx that is no followed redirect), is final at once, whatever
           else the answer carries.
        2. An answer that names a wait (a Retry-After above 0, on any status of 400 or more; for a 429 also
           X-RateLimit-Reset), or a 429 (Zenodo's rate limit is per address, so every job of a deployment shares
           it), is asked again after the wait it names, at least 1 second and at most RATE_WAIT_MAX each, and
           RATE_PATIENCE seconds in all; a 429 that names no wait backs off by RETRY_WAIT, no wait longer than
           RATE_WAIT_MAX, within the same patience.
        3. Any other 4xx is asked once more after REPEAT_WAIT, and is final at its second.
        4. A 5xx, a dropped connection, a timeout or a body cut short (EBI does all of these, to about one request
           in seven, often several in a row) is asked again after each RETRY_WAIT in turn, then is final.
        Anything else (the cap, a host, Range ignored) is final. The repeat of rule 3, the waits of rule 4 and the
        patience of rule 2 are the request's own, used up over all its attempts in whatever order they fail.
        When it ends, each failed attempt is counted once more as recovered (served) or final (not). A request
        that is given up under rule 2 or 4 with a last attempt the host never served is marked on its error
        (`unserved`): the host and the outcome the meter counted. Every error a request ends on says the same
        of its last attempt, whatever the host answered (`ended_on`)."""
        # ponytail: the whole request again, not a resume; what is lost is one piece at most (PIECE)
        outer, failures = getattr(self._request, "failures", None), []
        self._request.failures = failures
        waits, refusals, waited, repeated, served = iter(RETRY_WAIT), 0, 0.0, False, False
        try:
            while True:
                seen = len(failures)
                try:
                    result = attempt()
                    served = True
                    return result
                except (httpx.TransportError, httpx.HTTPStatusError, OSError) as e:
                    status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
                    named, asked = 0.0, False
                    if status is not None and (status < 400 or status in (404, 410)):
                        _mark_ended(e, failures[seen:])
                        raise
                    if status is not None:
                        headers = e.response.headers
                        named = _until(headers.get("retry-after")) or (
                            _until(headers.get("x-ratelimit-reset")) if status == 429 else 0.0)
                    if status == 429 or named:
                        backoff = min(RETRY_WAIT[min(refusals, len(RETRY_WAIT) - 1)], RATE_WAIT_MAX)
                        pause, asked = named or backoff, bool(named)
                        refusals, waited = refusals + 1, waited + pause
                        if waited > RATE_PATIENCE:
                            _mark_ended(e, failures[seen:], gave_up=True)
                            raise
                    elif status is not None and status < 500:
                        if repeated:
                            _mark_ended(e, failures[seen:])
                            raise
                        repeated, pause = True, REPEAT_WAIT
                    else:
                        pause = next(waits, None)
                        if pause is None:
                            _mark_ended(e, failures[seen:], gave_up=True)
                            raise
                    if len(failures) > seen:   # a failure that was no attempt (a local OSError) counts no wait
                        self.meter.waited(failures[-1][0], pause, asked)
                time.sleep(pause)
        finally:
            self._request.failures = outer
            self.meter.settled(failures, served)

    def _head(self, url: str) -> dict:
        """The URL's validators: asked of the host when it is allowed (so a changed upstream file is noticed),
        recorded in files.json for later; otherwise files.json, which is how an offline job (no hosts: a dataset a
        human dropped, or a re-stage from the cache) and every `manual://` URL resolve."""
        if url not in self.validators:
            if self._offline(url) and (known := self.cache.manifest_get(url)) is not None:
                self.validators[url] = known
            elif url.startswith("manual://"):
                raise FileNotFoundError(f"{url}: not in the raw cache's files.json; a human has to drop this file "
                                        "(buffers spec §3)")
            else:   # for a host that is not allowed, _send raises HostNotAllowed
                self.validators[url] = self._retry(lambda: self._head_once(url))
                if self.cache.writable:
                    self.cache.manifest_put(url, self.validators[url], "download")
        return self.validators[url]

    def _head_once(self, url: str) -> dict:
        """The validators from a HEAD request. A host that refuses HEAD (403 from storage whose redirect is signed
        for GET alone, as figshare's and Dataverse's are; 404 from Kaggle's download API and 400 from the GDC's,
        whatever the file; 405) is asked for its first byte instead: the Content-Range of that answer gives the
        size (with or without the `bytes` unit: the GDC leaves it out), and its body is not read. An empty file has
        no first byte: its 416 names a length of 0, and that is its size. A file that is not there answers that GET
        with its 404."""
        with self._slots, self._answer("HEAD", url) as (r, _):
            if r.status_code not in HEAD_REFUSED:
                r.raise_for_status()
                return _validators(r, r.headers.get("content-length"))
        with self._slots, self._answer("GET", url, {"Range": "bytes=0-0"}) as (r, _):
            if r.status_code == 416 and re.fullmatch(r"(?:bytes )?\*/0", r.headers.get("content-range", "")):
                return _validators(r, "0")
            r.raise_for_status()
            if r.status_code == 206:
                total = re.fullmatch(r"(?:bytes )?\d+-\d+/(\d+)", r.headers.get("content-range", ""))
                return _validators(r, total[1] if total else None)
            return _validators(r, r.headers.get("content-length"))   # Range ignored: the whole file's length

    def _size(self, url: str) -> int:
        size = self._head(url)["size"]
        if size is None:
            raise NeedsFetch(f"{url} has no Content-Length; use io.fetch")
        return size

    def _get(self, url: str, start: int | None = None, end: int | None = None) -> Iterator[bytes]:
        """Body chunks of the whole file, or of bytes [start, end); counted against the cap. A body the server
        drops or cuts short is not charged: nothing of it is kept."""
        size = self._head(url)["size"] if start is None else end - start
        self._afford(url, size or 0)
        headers = {}
        if start is not None:
            headers["Range"] = f"bytes={start}-{end - 1}"
        with self._slots, self._answer("GET", url, headers) as (r, host):
            r.raise_for_status()
            if start is not None and r.status_code != 206:
                raise NeedsFetch(f"{url}: server ignored Range (status {r.status_code}); "
                                 "io.fetch can get a whole file, but not a zip member")
            if start is not None:
                cr = r.headers.get("content-range", "")
                m = re.match(r"(?:bytes )?(\d+)-", cr)
                if not m or int(m[1]) != start:
                    raise OSError(f"{url}: Content-Range {cr!r} does not start at {start}")
            got = 0
            try:
                for chunk in r.iter_raw():  # the bytes as stored: a Content-Encoding the server sends unasked stays on
                    got += len(chunk)
                    self.meter.received(host, len(chunk))
                    self._charge(len(chunk))
                    if self.bytes_fetched > self.byte_cap:
                        raise BudgetExceeded(f"{url}: passed the cap of {self.byte_cap} bytes")
                    yield chunk
                if size is not None and got != size:
                    raise OSError(f"{url}: expected {size} bytes, got {got}")
            except (httpx.TransportError, OSError):
                self._charge(-got)
                raise

    def _charge(self, count: int) -> None:
        with self._counting:
            self.bytes_fetched += count

    def _afford(self, url: str, count: int) -> None:
        """Refuse, before anything is asked for, what would pass the byte cap."""
        if self.bytes_fetched + count > self.byte_cap:
            raise BudgetExceeded(f"{url}: {count} more bytes would pass the cap "
                                 f"({self.bytes_fetched} of {self.byte_cap} used)")

    def _together(self, work: Callable[[S], T], items: list[S]) -> list[T]:
        """`work` on each item, on PARALLEL threads when there are several; `_slots` bounds the requests in flight,
        however such calls nest. An item that fails for good fails the call; those not yet started are dropped."""
        if len(items) < 2:
            return [work(item) for item in items]
        with ThreadPoolExecutor(PARALLEL) as pool:
            return list(pool.map(work, items))

    # -- whole files and long ranges

    def _whole(self, url: str, path: Path) -> None:
        """The file at url into `path`: by pieces when it is longer than one and the server answers Range, else
        as one request."""
        size = self._head(url)["size"]
        if size is not None and size > PIECE:
            try:
                return self._download(url, 0, size, path)
            except NeedsFetch:
                pass
        self._retry(lambda: _write(path, self._get(url)))

    def _download(self, url: str, start: int, end: int, path: Path) -> None:
        """Bytes [start, end) of url into `path`, in range requests of PIECE, each retried on its own."""
        self._afford(url, end - start)
        with open(path, "wb") as fh:
            fh.truncate(end - start)

        def keep(offset: int) -> None:
            def attempt() -> None:
                with open(path, "r+b") as fh:
                    fh.seek(offset - start)
                    fh.writelines(self._get(url, offset, min(end, offset + PIECE)))
            self._retry(attempt)

        self._together(keep, list(range(start, end, PIECE)))

    def _send(self, method: str, url: str, headers: dict | None = None) -> tuple[httpx.Response, str]:
        """A streamed response and the host it was metered under; redirects are followed here so every hop's host
        is checked first."""
        # identity on every request, HEAD included, so validators and sizes describe the bytes we get; a server that
        # stores a file coded sends it coded all the same, and `_get` hands those bytes on undecoded
        headers = {**(headers or {}), "Accept-Encoding": "identity"}
        if self.agent:
            headers["User-Agent"] = self.agent
        # ponytail: every request starts at the url it was given, so a file behind a redirect costs two requests a
        # read, and a gateway that refuses some of them (one refused a request in three, while the storage it
        # redirects to read fine) fails reads its target would serve. Keeping a url's target while its link lasts,
        # and going back to the url when the target refuses, would halve the requests to every redirecting host;
        # each hop's host is checked either way.
        chain, sent_by = [url], None   # sent_by: the host whose redirect led here, and the status it answered
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            if parts.scheme not in ("http", "https") or not self.allows(host):
                refused = HostNotAllowed(host or url, chain)
                if sent_by is not None:   # a url that was refused as it was given ended on no request
                    refused.ended_on = {"host": sent_by[0], "outcome": sent_by[1]}   # type: ignore[attr-defined]
                raise refused
            if (pause := self._resume.pop(host, 0.0) - time.time()) > 0:
                self.meter.waited(host, pause, asked=True)
                time.sleep(pause)   # the host's last answer said how many requests its rate limit window has left
            self.meter.sent(host)
            try:
                r = self._client.send(self._client.build_request(method, url, headers=headers),
                                      stream=True, follow_redirects=False)
            except BaseException as error:
                self._ended(host, _unanswered(error))
                raise
            remaining = r.headers.get("x-ratelimit-remaining", "")
            if remaining.isdigit():
                # the requests left, less a reserve, are spread over the time left, and at the reserve a job waits
                # for the reset. The count is the host's, over every job at this address: each job spaces its
                # requests by it, so jobs slow down together, unasked, and the reserve takes what they send at once
                self._turns.setdefault(host, threading.RLock())
                left, spare = _until(r.headers.get("x-ratelimit-reset"), most=math.inf), int(remaining) - RATE_RESERVE
                self._resume[host] = time.time() + min(left / spare if spare > 0 else left, RATE_WAIT_MAX)
            if not r.is_redirect:
                return r, host   # `_answer` ends the attempt when its block does
            try:
                _drain(r)
                r.close()
            finally:
                self._ended(host, str(r.status_code))
            sent_by = (host, str(r.status_code))
            url = str(r.url.join(r.headers["location"]))
            chain.append(url)
        raise httpx.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects: {' -> '.join(chain)}")

    @contextmanager
    def _answer(self, method: str, url: str, headers: dict | None = None) -> Iterator[tuple[httpx.Response, str]]:
        """The response of `_send` and its host, closed when the block ends; the meter hears how the attempt ended.
        A body the block left unread is read first where it is short (a HEAD's, a refusal's, the one byte asked of
        a file for its size), unless the block failed on the connection itself. A url whose host states its rate
        limit (`x-ratelimit-remaining`) waits here until the job's request to that host before it has ended."""
        with self._turns.get((urlsplit(url).hostname or "").lower()) or nullcontext():
            r, host = self._send(method, url, headers)
            outcome, intact = str(r.status_code), True
            try:
                yield r, host
            except BaseException as error:
                outcome, intact = _failed_body(error, outcome), isinstance(error, httpx.HTTPStatusError)
                raise
            finally:
                try:
                    if intact:
                        _drain(r)
                    r.close()
                finally:
                    self._ended(host, outcome)

    def _ended(self, host: str, outcome: str) -> None:
        """An attempt closed: the meter hears it, and a failed one is kept for the request's end, or counted as
        final at once when no request is being retried."""
        self.meter.ended(host, outcome)
        if failed(outcome):
            if (failures := getattr(self._request, "failures", None)) is not None:
                failures.append((host, outcome))
            else:
                self.meter.settled([(host, outcome)], served=False)

    # -- block cache (per job, under staging; distinct from the dataset cache)

    def _read(self, url: str, start: int, end: int) -> bytes:
        """Bytes [start, end) of url via 1 MiB blocks. Adjacent missing blocks share one request up to PIECE;
        a longer run is several requests at once, each piece retried and kept on its own. A whole file already
        in the dataset cache (fetched before, or dropped by hand) is read in place."""
        size = self._size(url)
        if self._local(url) is not None:
            return b"".join(self._bytes(url, start, end))
        d = self._blocks(url)
        first, last = start // BLOCK, (end - 1) // BLOCK
        # a block another thread counted and has not written yet is asked for again, as one that is absent
        new = [i for i in range(first, last + 1) if (d, i) not in self._counted or not self._held(url, i)]
        self._afford(url, sum(min(size, (i + 1) * BLOCK) - i * BLOCK for i in new))
        if new:
            d.mkdir(parents=True, exist_ok=True)   # a piece that fails for good fails the read; the others' blocks stay
            self._together(lambda piece: self._keep(url, piece), _pieces(new))
        data = b"".join((d / str(i)).read_bytes() for i in range(first, last + 1))
        return data[start - first * BLOCK:end - first * BLOCK]

    def _blocks(self, url: str) -> Path:
        """Where the blocks of url are, under the file's validators: in the job's staging directory, or where
        blocks outlast the job (`blocks_dir`) for a file whose host named a version of it, an ETag or a
        Last-Modified. Without either a file of the same size could take its place between two jobs, and what
        the second writes would hold blocks of both; such a file's blocks are the job's own."""
        head = self._head(url)
        lasting = self.blocks_dir is not None and (head.get("etag") or head.get("last_modified"))
        return (self.blocks_dir if lasting else self.staging_dir / "blocks") / _key(url, head)

    def _held(self, url: str, i: int) -> bool:
        """Whether block i of url is on disk whole: a file of another length than the block's is no block."""
        try:
            return (self._blocks(url) / str(i)).stat().st_size == min(self._size(url), (i + 1) * BLOCK) - i * BLOCK
        except OSError:
            return False

    def _keep(self, url: str, piece: list[int]) -> None:
        """A run of adjacent blocks of url that this job has not counted yet: those an earlier job kept are
        counted toward the byte cap as fetched bytes are (`bytes_kept`: a job that is run again ends its reads
        where the first would have), the others are asked for, one request for each run of them, and kept."""
        d, size = self._blocks(url), self._size(url)
        held = [i for i in piece if self._held(url, i)]
        with self._counting:
            for i in held:
                if (d, i) not in self._counted:
                    self._counted.add((d, i))
                    length = min(size, (i + 1) * BLOCK) - i * BLOCK
                    self.bytes_fetched, self.bytes_kept = self.bytes_fetched + length, self.bytes_kept + length
        for run in _pieces([i for i in piece if i not in held]):
            data = self._retry(lambda: b"".join(self._get(url, run[0] * BLOCK, min(size, (run[-1] + 1) * BLOCK))))
            with self._counting:   # before a block is on disk: another thread never takes it for an earlier job's
                self._counted.update((d, i) for i in run)
            for i in run:
                tmp = d / f".{i}.tmp"
                tmp.write_bytes(data[(i - run[0]) * BLOCK:(i - run[0] + 1) * BLOCK])
                os.replace(tmp, d / str(i))

    def read_many(self, reads: list[str | tuple[str, int, int]]) -> list[bytes | None]:
        """Several reads at once, answered in the order asked: each a url (the whole file) or (url, start, end),
        its bytes [start, end). None for a file its host says is not there (404, 410): a chunk that was never
        written. The reads share the job's PARALLEL connections, its byte cap and its meter.

        A batch is turned into the distinct 1 MiB blocks the job has not counted: reads that overlap or lie in one
        block are one fetch, and a block the job read before costs nothing. The requests (runs of adjacent blocks,
        PIECE at most) are admitted in order while they fit under the cap; one that does not fit and those after it
        are not started, and the call then raises BudgetExceeded with what it fetched kept and counted. A block an
        earlier job kept is admitted and counted as one that is fetched, and is not asked for. A file with
        no length, or a server that ignores Range, raises NeedsFetch as `open` does; a zip member is not taken."""
        asked = [(read, 0, None) if isinstance(read, str) else read for read in reads]
        if any(_split(url)[1] is not None for url, _, _ in asked):
            raise ValueError("io.read_many takes file urls, not zip members")
        urls = list(dict.fromkeys(_split(url)[0] for url, _, _ in asked))
        sizes = dict(zip(urls, self._together(self._there, urls)))
        spans: list[tuple[str, int, int] | None] = []
        missing: dict[str, set[int]] = {}   # url -> the blocks of it that the batch needs and the job has not counted
        for url, start, end in asked:
            url = _split(url)[0]
            if (size := sizes[url]) is None:
                spans.append(None)
                continue
            end = size if end is None else min(end, size)
            spans.append((url, start, end))
            if end > start and self._local(url) is None:
                d = self._blocks(url)
                missing.setdefault(url, set()).update(
                    i for i in range(start // BLOCK, (end - 1) // BLOCK + 1) if (d, i) not in self._counted)
        left, admitted, refused = self.byte_cap - self.bytes_fetched, [], None
        for url, piece in ((url, piece) for url, blocks in missing.items() for piece in _pieces(sorted(blocks))):
            left -= min(sizes[url], (piece[-1] + 1) * BLOCK) - piece[0] * BLOCK
            if left < 0:
                refused = url
                break
            admitted.append((url, piece))
        for url in {url for url, _ in admitted}:
            self._blocks(url).mkdir(parents=True, exist_ok=True)
        self._together(lambda one: self._keep(*one), admitted)
        if refused is not None:
            raise BudgetExceeded(f"{refused}: the rest of {len(asked)} reads would pass the cap "
                                 f"({self.bytes_fetched} of {self.byte_cap} used)")
        return [None if span is None else self._read(*span) if span[2] > span[1] else b"" for span in spans]

    def _there(self, url: str) -> int | None:
        """The file's size, or None when its host says it is not there (404, 410)."""
        try:
            return self._size(url)
        except httpx.HTTPStatusError as answer:
            if answer.response.status_code in (404, 410):
                return None
            raise


class _RangeFile(io.RawIOBase):
    """Bytes [offset, offset + length) of url: a whole file, or a stored zip member's data."""

    def __init__(self, owner: IO, url: str, offset: int, length: int):
        self._io, self._url, self._offset, self._length, self._pos = owner, url, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        data = self._io._read(self._url, self._offset + self._pos, self._offset + end)
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")     # len and slicing in bytes, whatever b's item type (numpy arrays)
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _pieces(blocks: list[int]) -> list[list[int]]:
    """Sorted block numbers as the requests that fetch them: runs of adjacent blocks, PIECE long at most."""
    runs = ([i for _, i in run] for _, run in itertools.groupby(enumerate(blocks), lambda t: t[1] - t[0]))
    return [run[k:k + PIECE // BLOCK] for run in runs for k in range(0, len(run), PIECE // BLOCK)]


def _mark_ended(error: BaseException, failures: list[tuple[str, str]], gave_up: bool = False) -> None:
    """Note on the error a request ends on the host its last attempt met and how that attempt ended
    (`failures`: what the attempt met), as `ended_on`; a last attempt that met no host failed on this side and
    notes nothing. `gave_up`: the request was given up after its waits, so the same pair is also noted as
    `unserved` when the host never served it: an outcome that is no status, a 5xx, or a 429. Any other last
    outcome is about the request."""
    if not failures:
        return
    host, outcome = failures[-1]
    error.ended_on = {"host": host, "outcome": outcome}   # type: ignore[attr-defined]
    if gave_up and (not outcome.isdigit() or outcome[0] == "5" or outcome == "429"):
        error.unserved = {"host": host, "outcome": outcome}   # type: ignore[attr-defined]


def _noted(error: BaseException | None, note: str) -> dict | None:
    """What `error`, or the first error it was raised from or while handling, carries as `note`; None when none
    does. An error raised after another was caught and handled is not from it."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if (found := getattr(error, note, None)) is not None:
            return found
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return None


def unserved(error: BaseException) -> dict | None:
    """The request a host never served that `error` is, or was raised from or while handling: {host, outcome},
    as `_retry` marked it; None for any other error."""
    return _noted(error, "unserved")


def ended_on(error: BaseException) -> dict | None:
    """The request that `error` is the end of, or was raised from or while handling: {host, outcome}, the host
    its last attempt met and what the meter counted for it, whatever the host answered. For a redirect to a
    host the job may not reach it is the host that sent the redirect and the redirect's status. None for an
    error that no request ended on."""
    return _noted(error, "ended_on")


def _unanswered(error: BaseException) -> str:
    """The outcome of an attempt that got no status: `timeout`, `connect` or `dropped`."""
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    return "connect" if isinstance(error, httpx.ConnectError) else "dropped"


def _drain(r: httpx.Response) -> None:
    """Read what is left of a short body, DRAIN bytes at most. httpx hands a connection on to the next request
    only when the answer on it was read to its end; one closed before that is dropped, and the next request to the
    host pays a new connection and handshake."""
    if r.is_stream_consumed or r.is_closed:
        return
    try:
        left = DRAIN
        for piece in r.iter_raw(DRAIN):
            if (left := left - len(piece)) < 0:
                break
    except (httpx.HTTPError, httpx.StreamError):
        pass   # the connection is gone either way; the close that follows drops it


def _failed_body(error: BaseException, status: str) -> str:
    """The outcome of an attempt whose block failed: the kind of failure of a body, else the status as text."""
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, (httpx.RemoteProtocolError, OSError)):
        return "truncated"
    return "dropped" if isinstance(error, httpx.TransportError) else status


def _validators(r: httpx.Response, size: str | None) -> dict:
    """What identifies the file behind an answer: its ETag, its Last-Modified and its size in bytes."""
    return {"etag": r.headers.get("etag"), "last_modified": r.headers.get("last-modified"),
            "size": int(size) if size is not None else None}


def _until(value: str | None, most: float = RATE_WAIT_MAX) -> float:
    """Seconds to wait from a Retry-After or X-RateLimit-Reset header: seconds from now, or an epoch time (Zenodo
    and GitHub send the reset so); at least 1 and at most `most` for a wait over 0, and 0 for a header that
    is missing, not a finite number, or anything else."""
    # ponytail: an epoch reset is compared with this host's clock; use the answer's Date header if clocks drift
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(seconds):
        return 0.0
    if seconds > 1e9:
        seconds -= time.time()
    return 0.0 if seconds <= 0 else min(max(seconds, 1.0), most)


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None); `s3://bucket/key` becomes https://bucket.s3.amazonaws.com/key."""
    if url.startswith("s3://"):
        bucket, _, key = url[5:].partition("/")
        url = f"https://{bucket}.s3.amazonaws.com/{key}"   # public buckets only
    path = url.find("/", url.find("://") + 3)               # "::" in the path, not in an IPv6 host
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _index_names(html: str) -> list[str]:
    """The relative hrefs of an index page, in page order, once each: not the parent link, the sort links or
    anything absolute. Names stay percent-encoded, so `<dir url> + name` is the file's url."""
    # ponytail: Apache and nginx autoindex pages; a JSON listing or an S3 bucket index needs its own parser
    hrefs = re.findall(r'<a\s[^>]*?href="([^"]*)"', html, re.I)
    return list(dict.fromkeys(h for h in hrefs if h and not h.startswith(("?", "/", "#", ".")) and "://" not in h))


def _write(path: Path, chunks: Iterator[bytes]) -> None:
    with open(path, "wb") as fh:
        fh.writelines(chunks)


def drop_blocks(blocks: Path) -> None:
    """Remove the blocks kept under `blocks`, the directories `_key` names, and `blocks` itself once it is empty:
    whatever else the directory holds is not the harness's."""
    for kept in blocks.iterdir() if blocks.is_dir() else ():
        if kept.is_dir() and re.fullmatch(r"[0-9a-f]{64}", kept.name):
            shutil.rmtree(kept, ignore_errors=True)
    try:
        blocks.rmdir()
    except OSError:
        pass


def _key(url: str, validators: dict) -> str:
    return hashlib.sha256(f"{url}\n{json.dumps(validators, sort_keys=True)}".encode()).hexdigest()


def _member_key(url: str, member: str, validators: dict) -> str:
    """A zip member's cache key: the member URL under the zip's validators."""
    return _key(f"{url}::{member}", validators)


def from_env(work: Path) -> IO:
    """The job's IO from the worker's MIA_HARNESS_* variables; `work` is the job's workspace."""
    env = os.environ
    if not env.get("MIA_HARNESS_JOB_BYTES"):
        raise RuntimeError("MIA_HARNESS_JOB_BYTES is not set: every job needs a byte cap")
    work = Path(work)
    private = work / "cache-private"
    shared = Path(env["MIA_HARNESS_CACHE_DIR"]) if env.get("MIA_HARNESS_CACHE_DIR") else private
    hosts = {h.strip() for h in env.get("MIA_HARNESS_ALLOWED_HOSTS", "").split(",") if h.strip()}
    writable = env.get("MIA_HARNESS_CACHE_WRITABLE", "0") == "1"
    transfers = Path(env["MIA_HARNESS_TRANSFERS_DIR"]) if env.get("MIA_HARNESS_TRANSFERS_DIR") else work / "transfers"
    return IO(DatasetCache(shared, private, writable), work / "staging", int(env["MIA_HARNESS_JOB_BYTES"]), hosts,
              meter=Meter(transfers), user_agent=env.get("MIA_HARNESS_USER_AGENT", ""))
