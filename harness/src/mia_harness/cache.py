"""Per-dataset cache for whole-file fetches (SPEC §6.6): work_root/_cache/<record-id>/.

Beside the entries, `files.json` records each URL's validators (the HEAD answer the key was built from, or the
size and sha256 of a file a human dropped), so a later job finds the entry without the network (buffers spec §3).
"""
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable

MANIFEST = "files.json"
BATCH_SHARE = 16         # files.json is rewritten once its unwritten rows reach 1/BATCH_SHARE of its rows ...
BATCH_SECONDS = 30.0     # ... or this long after it was last written, and when the job closes its IO


class DatasetCache:
    """Entries are files named by key (a sha256 hex digest), so names never come from URLs or members.

    Jobs running reviewed code write `shared`; the others read it and write `private` instead. files.json is parsed
    once per change on disk and its new rows are written in batches, so a job that meets many files costs about as
    many rewrites of it as a job that meets few; a killed job loses at most its last batch of rows, which the next
    job with the host records again from its HEAD.
    """

    def __init__(self, shared: Path, private: Path, writable: bool):
        self.shared, self.private, self.writable = Path(shared), Path(private), writable
        self._recording = threading.Lock()   # files.json is read, merged and rewritten: one thread at a time
        self._parsed: dict[Path, tuple[tuple[int, int], dict]] = {}   # directory -> (file's mtime and size, rows)
        self._pending: dict[str, dict] = {}   # rows of the writable directory not yet on disk
        self._flushed = time.monotonic()

    def get(self, key: str, check: Callable[[Path], bool] | None = None) -> Path | None:
        """Shared first, then private; `check` (e.g. a CRC32) skips entries that fail it."""
        for d in (self.shared, self.private):
            p = d / _checked(key)
            if p.is_file() and (check is None or check(p)):
                return p
        return None

    def put(self, key: str, write: Callable[[Path], None]) -> Path:
        """`write` fills a temp file next to the entry, which is then renamed into place."""
        dest = (self.shared if self.writable else self.private) / _checked(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".tmp-{key}-{os.getpid()}")   # created by `write`, so it gets umask permissions
        try:
            write(tmp)
            os.replace(tmp, dest)
            return dest
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise


    def manifest_get(self, url: str) -> dict | None:
        """The validators files.json records for `url` (shared first, then private), or None."""
        with self._recording:
            for d in (self.shared, self.private):
                entry = self._pending.get(url) if d == self._writable_dir() else None
                entry = entry or self._manifest(d).get(url)
                if isinstance(entry, dict) and isinstance(entry.get("validators"), dict):
                    return entry["validators"]
        return None

    def manifest_put(self, url: str, validators: dict, source: str) -> None:
        """Record `url`'s validators for the writable cache's files.json; a row it already holds writes nothing."""
        row = {"validators": validators, "source": source}
        with self._recording:
            if self._pending.get(url, self._manifest(self._writable_dir()).get(url)) == row:
                return
            self._pending[url] = row
            rows = len(self._manifest(self._writable_dir())) + len(self._pending)
            if len(self._pending) * BATCH_SHARE >= rows or time.monotonic() - self._flushed >= BATCH_SECONDS:
                self._flush()

    def flush(self) -> None:
        """Write the rows not yet on disk (atomic rewrite, merged with what files.json holds now)."""
        with self._recording:
            self._flush()

    def _flush(self) -> None:
        self._flushed = time.monotonic()
        if not self._pending:
            return
        d = self._writable_dir()
        d.mkdir(parents=True, exist_ok=True)
        self._parsed.pop(d, None)   # read afresh: another writer (a manual drop) may have added rows
        merged = {**self._manifest(d), **self._pending}
        tmp = d / f".{MANIFEST}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(merged, indent=1, sort_keys=True) + "\n")
        os.replace(tmp, d / MANIFEST)
        stat = (d / MANIFEST).stat()
        self._parsed[d] = ((stat.st_mtime_ns, stat.st_size), merged)
        self._pending = {}

    def _writable_dir(self) -> Path:
        return self.shared if self.writable else self.private

    def _manifest(self, d: Path) -> dict:
        """files.json's rows in `d`, parsed again only when the file changed on disk."""
        try:
            stat = (d / MANIFEST).stat()
        except OSError:
            return {}
        seen = (stat.st_mtime_ns, stat.st_size)
        if (known := self._parsed.get(d)) is not None and known[0] == seen:
            return known[1]
        try:
            data = json.loads((d / MANIFEST).read_text())
        except (OSError, ValueError):
            return {}
        rows = data if isinstance(data, dict) else {}
        self._parsed[d] = (seen, rows)
        return rows


def _checked(key: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError(f"cache key must be a sha256 hex digest, got {key!r}")
    return key
