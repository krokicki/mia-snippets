"""PNG files named by the rows of a TSV (or CSV) table of paths, one file per z plane: `zyx`, or `zcyx` for
colour files.

The one url is the table. `params.column` is the column that holds each file's path, relative to `params.base`
(a folder url; the table's own folder unless given). `where`, `pattern` and `exclude` choose rows, and the rows
chosen, in the table's order, are the z planes. A path is percent-encoded into its file's url, so it may hold
spaces (`Dataset_C/10/20232103 ZF 15 mins 28.5 C.nd2-0-26.png`). No directory is listed.

A plane is one file, staged whole with `io.fetch` and decoded whole. Every file must have the first file's
height, width, bit depth and colour type, or its read raises naming it. `open_array` stages the table and the
first file, and reads that file's header only.

A file the host does not serve in transit (a refused, dropped or cut connection, a timeout, a 5xx answer) is
asked for again, up to ATTEMPTS times within PATIENCE seconds: this deposit's host refuses about every second
connection, in runs that outlast the four tries the harness gives one request, and a crop job of 8 needs a
dozen requests answered.
"""
import csv
import re
import time
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}             # PNG colour type -> samples per pixel (3, a palette, is refused)
COLOUR = {0: "grey", 2: "RGB", 3: "palette", 4: "grey + alpha", 6: "RGBA"}
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
BASE = re.compile(r"https?://[^/?#\s]+/(?:[^?#\s]*/)?")
DELIMITERS = {"tab": "\t", "comma": ","}
ATTEMPTS = 8                                    # times a file is asked for while the host fails in transit
PATIENCE = 300.0                                # seconds after a file's first try at which it is not tried again
LONGEST = 30.0                                  # the longest wait before a further try: 1, 2, 4, 8, 16, 30, 30 s
SHOWN = 5                                       # paths, or values, an error spells out before it counts the rest
GROUPS = 12                                     # folders an error lists when it says where the table's paths lie

Layout = tuple[int, int, int, int]              # height, width, bit depth, colour type
Rows = list[tuple[int, list[str]]]              # (line number, cells)


def _some(items: list[str]) -> str:
    """The first few of `items`, and how many more there are."""
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _table(text: str, url: str, delimiter: str) -> tuple[list[str], Rows]:
    """The table's column names and its rows as (line number, cells); a row that has not the header's number of
    cells raises."""
    if delimiter == "\t":       # a TSV has no quoting: a cell is what stands between two tabs
        reader = csv.reader(StringIO(text, newline=""), delimiter="\t", quoting=csv.QUOTE_NONE, strict=True)
    else:
        reader = csv.reader(StringIO(text, newline=""), strict=True)
    header = next(reader, None)
    if not header or len(set(header)) != len(header):
        raise ValueError(f"{url}: the first line must name the columns, each once; got {header!r}")
    rows = []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}: "
                             f"{header}{_other(header)}")
        rows.append((reader.line_num, cells))
    return header, rows


def _other(header: list[str]) -> str:
    """A hint for a table that was split at the wrong character: its whole first line is one column."""
    if len(header) == 1 and any(d in header[0] for d in DELIMITERS.values()):
        return " (one column: is params.delimiter right? it is 'tab' unless given, 'comma' for a CSV)"
    return ""


def _lie(paths: list[str]) -> str:
    """Where the paths lie: their folders at the deepest level that has at most GROUPS of them, with the number
    of rows in each and the endings of the files there. This is what `pattern` and `exclude` choose from."""
    def groups(depth: int) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for path in paths:
            parts = path.split("/")
            out.setdefault("/".join(parts[:min(depth, len(parts) - 1)]), []).append(parts[-1])
        return out

    found = groups(1)
    for depth in range(2, max((path.count("/") for path in paths), default=0) + 1):
        deeper = groups(depth)
        if len(deeper) > GROUPS:
            break
        found = deeper
    said = []
    for folder in sorted(found)[:GROUPS]:
        endings: dict[str, int] = {}
        for name in found[folder]:
            ending = "." + name.rpartition(".")[2] if "." in name else "no ending"
            endings[ending] = endings.get(ending, 0) + 1
        kinds = ", ".join(f"{n} {e}" for e, n in sorted(endings.items(), key=lambda item: (-item[1], item[0]))[:SHOWN])
        n = len(found[folder])
        said.append(f"{folder + '/' if folder else '(no folder)'} ({n} row{'s' if n != 1 else ''}: {kinds})")
    more = len(found) - GROUPS
    return "; ".join(said) + (f"; and {more} more folders" if more > 0 else "")


def _select(header: list[str], rows: Rows, url: str, column: str | None, where: dict[str, list[str]],
            pattern: list[str], exclude: list[str]) -> list[tuple[int, str]]:
    """(line, path) of the rows chosen, in the table's order. A path that several rows name is one plane, where
    its first row stands."""
    first = dict(zip(header, rows[0][1])) if rows else {}
    offers = f"the table's columns are {header}" + (f", and its first row is {first}" if first else "")
    if column is None:
        raise ValueError(f"{url}: params.column is needed, the column that holds each file's path; {offers}")
    for c in [column, *where]:
        if c not in header:
            raise ValueError(f"{url}: no column {c!r}; {offers}{_other(header)}")
    at = {c: header.index(c) for c in [column, *where]}
    every = [cells[at[column]] for _, cells in rows]
    chosen: dict[str, int] = {}
    for line, cells in rows:
        path = cells[at[column]]
        if any(cells[at[c]] not in values for c, values in where.items()):
            continue
        if pattern and not any(fnmatchcase(path, p) for p in pattern):
            continue
        if any(fnmatchcase(path, p) for p in exclude):
            continue
        chosen.setdefault(path, line)
    lie = f"column {column!r} holds paths in {_lie(every)}" if every else "the table has no rows"
    if not chosen:
        said = []
        for c, values in where.items():
            held = sorted({cells[at[c]] for _, cells in rows})
            said.append(f"column {c!r} holds {_some([repr(v) for v in held])}, params.where asks for {values}")
        raise ValueError(f"{url}: no row is chosen by params.where, pattern and exclude; the table has {len(rows)} "
                         f"rows" + "".join(f"; {s}" for s in said) + f"; {lie}; its first path is "
                         f"{first.get(column)!r}. A pattern is matched against the whole path ('*' also matches "
                         "'/')")
    other = [path for path in chosen if not path.lower().endswith(".png")]
    if other:
        raise ValueError(f"{url}: {len(other)} of the {len(chosen)} rows chosen name no .png file: "
                         f"{_some([repr(path) for path in other])}. This snippet reads PNG files, one per plane: "
                         f"choose its rows with params.pattern (e.g. '*.png', or '<folder>/*' for one array per "
                         f"folder) or leave rows out with params.exclude; {lie}")
    return [(line, path) for path, line in chosen.items()]


def _encoded(path: str, url: str, column: str, line: int) -> str:
    """The path as it stands in a url: each part between '/' percent-encoded as UTF-8, all bytes but letters,
    digits and -._~ (a space is %20). A path that could leave the base folder, or name it, raises."""
    parts = path.split("/")
    if any(part in ("", ".", "..") or "\\" in part or any(ord(ch) < 32 or ord(ch) == 127 for ch in part)
           for part in parts):
        raise ValueError(f"{url}: line {line}, column {column!r} holds {path!r}; a file's path is its folders and "
                         "its name with '/' between them: no empty, '.' or '..' part (so no leading '/' and no "
                         "url), no backslash and no control character")
    return "/".join("".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in part.encode("utf-8"))
                    for part in parts)


def _layout(head: bytes, url: str) -> Layout:
    """What the PNG's header says, checked for what this snippet reads."""
    if head[:8] != PNG or head[12:16] != b"IHDR" or len(head) < 29:
        raise ValueError(f"{url}: not a PNG file: its first bytes are {head[:8]!r}")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour not in SAMPLES or depth not in (8, 16):
        raise ValueError(f"{url}: a {COLOUR.get(colour, f'colour type {colour}')} PNG of {depth} bits; the decoder "
                         "would replace a palette's stored indices by colours and rescale 1, 2 or 4 bit values to "
                         "0..255, so this snippet reads PNGs of 8 or 16 bits without a palette only")
    return height, width, depth, colour


def _said(layout: Layout) -> str:
    height, width, depth, colour = layout
    return f"{height} x {width} (y, x), {depth} bit {COLOUR[colour]}"


def _status(error: BaseException) -> int | None:
    """The HTTP status an error of `io` carries, if it carries one."""
    return getattr(getattr(error, "response", None), "status_code", None)


def _transient(error: Exception) -> bool:
    """Whether the file may be there on another try: one of the HTTP client's transport errors (a connection
    refused, dropped or cut inside a body, a proxy's 502 for a host that did not answer it, a timeout) or a 5xx
    answer. Told by class name, since a snippet may not import the client. A 429 is not: `io` has waited as the
    host asked. Nor is a 404, `BudgetExceeded`, `HostNotAllowed` or any error that is no answer of the host."""
    names = {c.__name__ for c in type(error).__mro__}
    status = _status(error)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int) and status >= 500)


def _fetch(io: IO, url: str) -> Path:
    """`io.fetch(url)`, asked again while it fails in transit: up to ATTEMPTS times, and not after PATIENCE
    seconds. `io` has by then asked a request four times itself; a host that refuses connections in runs
    (ftp.ebi.ac.uk, about every second one) outlasts that. The last error is raised as it is."""
    began = time.monotonic()
    for attempt in range(ATTEMPTS):
        try:
            return io.fetch(url)
        except Exception as e:
            if attempt == ATTEMPTS - 1 or not _transient(e) or time.monotonic() - began > PATIENCE:
                raise
        time.sleep(min(2.0 ** attempt, LONGEST))
    raise AssertionError("unreachable")


class _Planes:
    access = "plane"            # one file per z plane: PNG has no random access, any region costs the whole file
    voxel_size_nm = None        # the table states none

    def __init__(self, io: IO, table: str, column: str, base: str, given: bool, files: list[tuple[int, str]]):
        """`files[z]` is (the table line, the percent-encoded path below `base`) of plane z."""
        self._io, self._base, self._files = io, base, files
        url = base + files[0][1]
        try:
            head = self._head(url)
        except Exception as e:      # raised again as it is, unless it says the file is not there
            if _status(e) != 404:
                raise
            raise FileNotFoundError(_not_there(url, table, column, base, given, files[0])) from e
        self._layout, self._first = _layout(head, url), url
        height, width, depth, colour = self._layout
        self._samples = SAMPLES[colour]
        self.axes = "zyx" if self._samples == 1 else "zcyx"
        self.shape = (len(files),) + (() if self._samples == 1 else (self._samples,)) + (height, width)
        self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        self._last: tuple[int, np.ndarray] | None = None        # the last file decoded: c planes are read one by one

    def _head(self, url: str) -> bytes:
        with _fetch(self._io, url).open("rb") as fh:            # the header only: no pixel is decoded at open
            return fh.read(29)

    def _plane(self, z: int) -> np.ndarray:
        """File z decoded, (Y, X) or (C, Y, X), checked against the first file."""
        if self._last is not None and self._last[0] == z:
            return self._last[1]
        url = self._base + self._files[z][1]
        data = _fetch(self._io, url).read_bytes()
        layout = _layout(data[:29], url)
        if layout != self._layout:
            raise ValueError(f"{url} (line {self._files[z][0]} of the table): {_said(layout)} differs from the "
                             f"first file's {_said(self._layout)} ({self._first}); all files of one array must have "
                             "one height, width, bit depth and colour type. Bind files of another kind as an array "
                             "of their own with params.pattern and leave them out here with params.exclude")
        a = np.asarray(imagecodecs.png_decode(data))
        want = self.shape[-2:] + (() if self._samples == 1 else (self._samples,))
        if a.shape != want or a.dtype != self.dtype:
            raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, where its header says {self.dtype} {want} "
                             "(y, x, samples); a tRNS chunk makes the decoder add an alpha sample that the header "
                             "does not count, and this snippet does not read such a file")
        if a.ndim == 3:
            a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
        self._last = (z, a)
        return a

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        sel = region.get("z", slice(None))
        zs = range(len(self._files))[sel]       # IndexError when an int is out of range, like numpy
        if isinstance(zs, int):
            return self._plane(zs)[idx]
        probe = np.empty(self.shape[1:], bool)[idx]             # the shape one plane gives; the indices checked
        out = np.empty((len(zs),) + probe.shape, self.dtype)
        for i, z in enumerate(zs):
            out[i] = self._plane(z)[idx]
        return out


def _not_there(url: str, table: str, column: str, base: str, given: bool, file: tuple[int, str]) -> str:
    """What to say when the first file answers 404: which folders the paths may be relative to instead."""
    folder = table[:table.rindex("/") + 1]
    above = [folder]
    while above[-1].count("/") > 3:             # up to the host: https://host/
        above.append(above[-1][:above[-1].rstrip("/").rindex("/") + 1])
    likely = [b for b in above[1:] if (b + file[1]).startswith(folder)]
    hint = (f"; the path begins with the name of a folder the table lies in, so params.base is probably "
            f"{likely[0]!r}") if likely and likely[0] != base else ""
    return (f"{url}: 404, there is no such file. It is line {file[0]} of the table, column {column!r}, "
            f"percent-encoded and put behind params.base, {base!r}"
            + ("" if given else " (not given, so the table's own folder)")
            + f". The paths of a table are relative to some folder: give it as params.base{hint}. The table's "
            f"folder and those above it are {', '.join(above)}")


def _names(value: object, what: str, example: str) -> list[str]:
    """A param that is one string or a list of them, as a list."""
    values = [value] if isinstance(value, str) else value
    if not (isinstance(values, list) and values and all(isinstance(v, str) and v for v in values)):
        raise ValueError(f"params.{what} must be a string or a list of strings, e.g. {example}, got {value!r}")
    return list(values)


def _where(value: object) -> dict[str, list[str]]:
    """params.where as {column: the values a row's cell may have}."""
    out: dict[str, list[str]] = {}
    if value is None:
        return out
    if isinstance(value, dict):
        for column, wanted in value.items():
            values = wanted if isinstance(wanted, list) else [wanted]
            if not (isinstance(column, str) and column and values and all(isinstance(v, str) for v in values)):
                break
            out[column] = values
        else:
            return out
    raise ValueError("params.where must map column names to a string or a list of strings (quote numbers: cells "
                     f"are compared as text, so {{HPF: \"10\"}}), got {value!r}")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0] or src.urls[0].endswith("/"):
        raise ValueError(f"this snippet takes one plain url, the table (a TSV or CSV file); got {list(src.urls)}")
    url = src.urls[0]
    delimiter = p.get("delimiter", "tab")
    if delimiter not in DELIMITERS:
        raise ValueError(f"params.delimiter must be one of {sorted(DELIMITERS)}, got {delimiter!r}")
    column = p.get("column")
    if column is not None and not (isinstance(column, str) and column):
        raise ValueError(f"params.column must be the name of a column of the table, got {column!r}")
    folder = url[:url.rindex("/") + 1]
    base = p.get("base", folder)
    if not (isinstance(base, str) and BASE.fullmatch(base)):
        raise ValueError(f"params.base must be the url of a folder, http(s) and ending in '/', with no query: the "
                         f"folder the table's paths are relative to. Got {base!r}; the table's own folder, which is "
                         f"the default, is {folder!r}")
    where = _where(p.get("where"))
    pattern = _names(p["pattern"], "pattern", "'Dataset_C/*'") if p.get("pattern") is not None else []
    exclude = _names(p["exclude"], "exclude", "'Raw/*'") if p.get("exclude") is not None else []
    count = p.get("count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a whole number, at least 1, got {count!r}")

    header, rows = _table(_fetch(io, url).read_text(encoding="utf-8-sig"), url, DELIMITERS[delimiter])
    chosen = _select(header, rows, url, column, where, pattern, exclude)
    if count is not None and len(chosen) != count:
        raise ValueError(f"{url}: {len(chosen)} files are chosen, not params.count {count}: the table changed, or "
                         f"the binding is wrong; the chosen paths lie in {_lie([path for _, path in chosen])}")
    files = [(line, _encoded(path, url, str(column), line)) for line, path in chosen]
    return _Planes(io, url, str(column), base, "base" in p, files)
