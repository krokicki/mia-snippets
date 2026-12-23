"""A CATMAID project deposited as files, with no CATMAID server: the image stack as a folder of tiles and the
tracings as a database export.

The tile folder is a file-based image stack (CATMAID's tile source type 1): `<folder><section>/<row>_<col>_<zoom>.<ext>`,
one grey 8-bit JPEG tile per file, beside a `metadata.json` that the tile export wrote (`volume_width_px`,
`volume_height_px`, `extension`). There is no stack info document, so the grid comes from the folder itself: x and y
from `metadata.json`, z from the section folders the folder's index lists (`0/` to `<n - 1>/`). The size of a tile
is read from the first tile decoded.

The folder's own index is not needed. A host may answer it with nothing (HTTP 200 and an empty body, as
ftp.ebi.ac.uk did for EMPIAR-13030's `catmaid_tiles/` while it served everything under it); z is then
`params.sections`, the number of section folders, and `metadata.json` is fetched by its name. Where the index does
list section folders, `sections` has to agree with it. Never z from `metadata.json`'s `volume_sections`, which
counts the layers of the export, not the folders.

Without `marks` the array is the raw volume, `zyx` uint8: the zoom-0 tiles placed at (row * tile height,
col * tile width) and cut to the volume. The export writes no file for a tile that holds no image, so a tile that
its section's index does not list reads as 0, without a request; `read` lists the sections it touches and fetches
only the listed tiles its region overlaps. A section whose own index answers 404, or lists nothing, raises naming the
section: it never reads as 0, so a wrong count does not pass for an empty section.

A listed tile has to hold an image, with one exception that `params.directory_tiles` decides: a tile that the host
holds as an empty folder of the tile's own name where its file should be. It shows in one of two ways. The
section's index lists the name as a file and the tile's url answers the host's index page of a folder that lists
nothing (HTML titled `Index of <the tile's path>`; ftp.ebi.ac.uk answered so for EMPIAR-13030's
`178/28_14_0.jpg` on 2026-12-22, 915 bytes); or the section's index itself lists the name as a folder
(`<row>_<col>_0.<ext>/`). Without the param such a tile raises, naming the tile and the param. With
`directory_tiles: zero` it reads as 0, like a tile the index does not list, and the array says which tiles it read
so (`zeroed_tiles`, `description`, and a warning for each). Any other bytes that are no image (an empty or cut
file, an error page, an index page of another path or one that lists names) raise whatever the param says.

With `marks` the array is a label on that grid, drawn from the second url, a CATMAID export in Django's fixture
format (`manage.py catmaid_export_data`: one JSON list of `{model, pk, fields}` records). `nodes` marks the pixel
of every `catmaid.treenode` with its skeleton's id (uint32); `synapses` marks with 1 (uint8) the pixel of every
`catmaid.connector` that a `catmaid.treenodeconnector` links as presynaptic_to or postsynaptic_to. Locations are
project coordinates in nm; `voxel_size_nm` (which no file here states) turns them into pixels, and a point outside
the volume raises.

`open_array` reads the folder's index and `metadata.json`, and neither a section's index, a tile nor the export.
"""
import html
import json
import operator
import re
import warnings
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MARKS = ("nodes", "synapses")
SYNAPTIC = ("presynaptic_to", "postsynaptic_to")     # the link relations of CATMAID's synaptic connector
JPEG = b"\xff\xd8\xff"
KEPT_TILES = 32          # decoded tiles kept between reads (32 MiB of 1024 x 1024 tiles)
KEPT_SECTIONS = 64       # section indexes kept between reads
GONE = (404, 410)        # what a host answers for a folder or a file it does not have
DIRECTORY_TILES = ("zero",)     # what params.directory_tiles may say a tile held as an empty folder is worth


def _json(io: IO, url: str, what: str) -> object:
    data = io.fetch(url).read_bytes()
    try:
        return json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not JSON, so not {what} ({e}); it starts {data[:60]!r}") from None


def _index(sel: object, n: int, axis: str) -> tuple[np.ndarray, bool]:
    """The indices along one axis that `sel` (an int, a slice or nothing) asks for, and whether the axis is dropped."""
    if sel is None:
        return np.arange(n), False
    if isinstance(sel, slice):
        return np.arange(n)[sel], False
    i = operator.index(sel)
    if not -n <= i < n:
        raise IndexError(f"{axis} {i} is outside the array's {n}")
    return np.array([i % n]), True


def _run(idx: np.ndarray) -> bool:
    """Whether the indices are one ascending run without gaps, which is read in place."""
    return idx.size > 0 and int(idx[-1]) - int(idx[0]) + 1 == idx.size and (idx.size == 1 or int(idx[1]) > int(idx[0]))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _status(error: Exception) -> int | None:
    """The HTTP status of an error `io` raised for a host's answer (it raises its client's status error), else None."""
    return getattr(getattr(error, "response", None), "status_code", None)


def _plain(path: str) -> str:
    """A url path with its percent escapes read and no trailing /, as an index page's title states it."""
    raw = re.sub(rb"%([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), path.encode())
    return raw.decode("utf-8", "replace").rstrip("/")


def _own_index(data: bytes, url: str) -> list[str] | None:
    """The names that `data` lists if it is the host's index page of a folder at `url` itself (Apache's and
    nginx's autoindex: HTML titled `Index of <the url's path>`), else None. The links are read as `io.list` reads
    them: relative ones, so not the parent folder's or the sort links."""
    text = data.decode("utf-8", "replace")
    title = re.search(r"<title>\s*Index of\s+(.*?)\s*</title>", text, re.I | re.S)
    if not text.lstrip().startswith("<") or title is None:
        return None
    rest = url.split("://", 1)[-1]
    path = re.split(r"[?#]", rest[rest.find("/"):] if "/" in rest else "/")[0]
    if _plain(html.unescape(title[1])) != _plain(path):
        return None
    hrefs = re.findall(r'<a\s[^>]*?href="([^"]*)"', text, re.I)
    return list(dict.fromkeys(h for h in hrefs if h and not h.startswith(("?", "/", "#", ".")) and "://" not in h))


class _Grid:
    """What the tile folder says about the stack: its size in pixels and the tiles' extension."""

    def __init__(self, io: IO, folder: str, voxel: object, sections: object) -> None:
        self.folder = folder
        if sections is not None and not (_whole(sections) and sections > 0):
            raise ValueError(f"params.sections {sections!r}: a whole number above 0, the number of section folders "
                             f"of {folder} (0/ to <n - 1>/); or leave it out where the folder's index lists them")
        names = io.list(folder)
        listed = sorted(int(n[:-1]) for n in names if re.fullmatch(r"\d+/", n))
        url = folder + "metadata.json"
        no_folder = (f"{folder}: not a CATMAID tile folder, which holds metadata.json and one folder per section "
                     f"(0/, 1/, ...); its index lists {len(names)} names: {names[:20]}")
        if names and "metadata.json" not in names:      # an index that lists names lists the folder's files
            raise ValueError(no_folder)
        try:        # by its name: an index that lists nothing (an empty answer) says nothing about the file
            meta = _json(io, url, "the tile export's metadata.json")
        except Exception as e:
            if _status(e) not in GONE:
                raise
            raise ValueError(f"{no_folder}, and {url} answers {_status(e)}") from None
        if not isinstance(meta, dict):
            raise ValueError(f"{url}: not a JSON object with volume_width_px, volume_height_px and extension")
        width, height, ext = (meta.get(k) for k in ("volume_width_px", "volume_height_px", "extension"))
        if not (_whole(width) and _whole(height) and width > 0 and height > 0 and isinstance(ext, str)
                and re.fullmatch(r"\.?\w+", ext)):
            raise ValueError(f"{url}: no usable volume_width_px, volume_height_px (whole numbers > 0) and extension "
                             f"(as '.jpg'); it states {str(meta)[:300]}")
        if listed:
            if listed != list(range(len(listed))):
                absent = sorted(set(range(listed[-1] + 1)) - set(listed))
                raise ValueError(f"{folder}: {len(listed)} section folders up to {listed[-1]}/ that are not "
                                 f"0/ to {len(listed) - 1}/, one each (absent: {absent[:20]}); this snippet reads a "
                                 "folder that has every section")
            if sections is not None and sections != len(listed):
                raise ValueError(f"params.sections {sections}: the index of {folder} lists {len(listed)} section "
                                 f"folders, 0/ to {len(listed) - 1}/, and the count has to agree with an index that "
                                 f"lists them: give {len(listed)}, or leave the param out")
            count, self.counted = len(listed), "the folder's index"
        elif sections is None:
            layers = {k: meta.get(k) for k in ("volume_sections", "missing_layers")}
            raise ValueError(f"params.sections is needed: the index of {folder} lists no section folder (0/, 1/, "
                             f"...) among its {len(names)} names {names[:20]}, so the number of sections cannot be "
                             "read from it. Give the number n of the section folders 0/ to <n - 1>/, from the "
                             "deposit's description of the stack (the record); it is right when "
                             f"`harness list {folder}<n - 1>/` lists tiles and `harness list {folder}<n>/` answers "
                             f"404. {url} states {str(layers)[:300]}, which count the layers of the export "
                             "the tiles came from and need not be the number of folders")
        else:
            count, self.counted = sections, "params.sections"
        self.shape = (count, height, width)
        self.ext = ext.lstrip(".")
        stated = {k: meta.get(k) for k in ("units", "resolution_x", "resolution_y", "resolution_z")}
        if voxel is None:
            self.voxel = None
        elif (isinstance(voxel, (list, tuple)) and len(voxel) == 3
              and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float("inf") for v in voxel)):
            self.voxel = dict(zip("zyx", (float(v) for v in voxel)))
        else:
            raise ValueError(f"params.voxel_size_nm {voxel!r}: three positive numbers [z, y, x] in nm, in the "
                             f"array's axis order. {url} states {stated}, so the size of a voxel comes from "
                             "outside the tile folder (the deposit's description, the record)")
        self.stated = stated


class _Volume:
    """A stack-shaped array; subclasses fill a (y, x) box of one section, which arrives as zeros."""
    axes = "zyx"
    access = "chunk"
    dtype: np.dtype

    def __init__(self, grid: _Grid) -> None:
        self.grid = grid
        self.shape = grid.shape
        self.voxel_size_nm = None if grid.voxel is None else dict(grid.voxel)

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise KeyError(f"region names {sorted(unknown)}; the array's axes are {self.axes}")
        (zi, zd), (yi, yd), (xi, xd) = (_index(region.get(k), n, k) for k, n in zip(self.axes, self.shape))
        out = np.zeros((zi.size, yi.size, xi.size), self.dtype)
        if out.size:
            y0, x0 = int(yi.min()), int(xi.min())
            whole = _run(yi) and _run(xi)
            for k, z in enumerate(zi.tolist()):
                if whole:
                    self._fill(out[k], z, y0, x0)
                else:   # a stepped or reversed region: its bounding box, then the pixels asked for
                    box = np.zeros((int(yi.max()) - y0 + 1, int(xi.max()) - x0 + 1), self.dtype)
                    self._fill(box, z, y0, x0)
                    out[k] = box[np.ix_(yi - y0, xi - x0)]
        return out[0 if zd else slice(None), 0 if yd else slice(None), 0 if xd else slice(None)]


class _Tiles(_Volume):
    """The zoom-0 tiles of the folder as the stack's volume; a tile its section's index does not list is 0, and so
    is, where params.directory_tiles is 'zero', a tile the host holds as an empty folder."""
    dtype = np.dtype("uint8")

    def __init__(self, grid: _Grid, io: IO, directory_tiles: str | None) -> None:
        super().__init__(grid)
        self.io = io
        self.directory_tiles = directory_tiles
        self.name = re.compile(rf"(\d+)_(\d+)_0\.{re.escape(grid.ext)}(/?)")
        self.size: tuple[int, int] | None = None        # (height, width) of a tile, from the first one decoded
        self.listed: dict[int, tuple[frozenset[tuple[int, int]], frozenset[tuple[int, int]]]] = {}
        self.kept: dict[tuple[int, int, int], np.ndarray] = {}
        self.folders: set[tuple[int, int, int]] = set()     # the tiles met as an empty folder and read as 0
        self.zeroed_tiles: list[str] = []                   # their urls, in the order met

    @property
    def description(self) -> str:
        """What the array did that its shape does not say: the tiles it read as 0 because the host held a folder."""
        said = f"zoom-0 tiles of the CATMAID tile folder {self.grid.folder}; params.directory_tiles "
        if self.directory_tiles is None:
            return said + "not given: a listed tile that the host holds as an empty folder raises"
        tiles = self.zeroed_tiles
        return said + (f"{self.directory_tiles!r}: {len(tiles)} listed tiles met so far that the host held as an "
                       f"empty folder, each read as 0{': ' if tiles else ''}{', '.join(tiles)}")

    def _url(self, z: int, row: int, col: int) -> str:
        return f"{self.grid.folder}{z}/{row}_{col}_0.{self.grid.ext}"

    def _folder(self, z: int, row: int, col: int, seen: str) -> None:
        """A tile that the host holds as an empty folder: worth what params.directory_tiles says, and made known."""
        url = self._url(z, row, col)
        if self.directory_tiles is None:
            raise ValueError(f"{url}: {seen}, so the host holds an empty folder where the file of a zoom-0 tile "
                             "should be, and what the tile is worth is not this reader's to guess: it raises "
                             f"unless params.directory_tiles says so. It takes one of {list(DIRECTORY_TILES)}: "
                             "'zero' reads such a tile as 0, like a tile the section's index does not list, and "
                             "the array names each one it read so. A host may also answer so in passing "
                             "(ftp.ebi.ac.uk did for EMPIAR-13030's 178/28_14_0.jpg, a JPEG again hours later): "
                             "the tile then reads as its image in a job that asks afresh, with or without the "
                             "param")
        if (z, row, col) not in self.folders:
            self.folders.add((z, row, col))
            self.zeroed_tiles.append(url)
            warnings.warn(f"{url}: {seen}; read as 0 (params.directory_tiles {self.directory_tiles!r}), tile "
                          f"{len(self.zeroed_tiles)} read so by this array", stacklevel=2)

    def _section(self, z: int) -> tuple[frozenset[tuple[int, int]], frozenset[tuple[int, int]]]:
        """The (row, col) of the zoom-0 tiles that the section's folder holds, from its index: those it lists as
        files, and those it lists as folders (`<row>_<col>_0.<ext>/`). A section the folder does not have, or
        whose index says nothing, raises: it is not a section without image."""
        if z not in self.listed:
            url, grid = f"{self.grid.folder}{z}/", self.grid
            said = f"{grid.counted} gives {grid.shape[0]} sections, 0 to {grid.shape[0] - 1}"
            try:
                names = self.io.list(url)
            except Exception as e:
                if _status(e) not in GONE:
                    raise
                raise ValueError(f"section {z}: its folder {url} answers {_status(e)}, so the tile folder has no "
                                 f"section {z}, while {said}. The count is wrong for this folder (it is the number "
                                 "of section folders, 0/ to <n - 1>/), or the deposit lacks the section; it is not "
                                 "read as 0") from None
            if not names:
                raise ValueError(f"section {z}: the index of its folder {url} lists nothing, so it does not say "
                                 f"which tiles the section has ({said}). An empty answer is not a section without "
                                 "image, and it is not read as 0: a host may answer an index with an empty body now "
                                 "and then (ftp.ebi.ac.uk does), and the section then lists when it is asked afresh")
            found = [m for m in (self.name.fullmatch(n) for n in names) if m]
            tiles = frozenset((int(m[1]), int(m[2])) for m in found if not m[3])
            folders = frozenset((int(m[1]), int(m[2])) for m in found if m[3]) - tiles
            other = [n for n in names if re.fullmatch(r"\d+_\d+_\d+\.\w+", n)]
            if not found and other:
                raise ValueError(f"section {z}: {url} lists {len(other)} tiles and none at zoom 0 with the "
                                 f"extension of metadata.json (<row>_<col>_0.{grid.ext}), e.g. {other[:5]}; this "
                                 "snippet reads the zoom-0 tiles")
            if len(self.listed) >= KEPT_SECTIONS:
                self.listed.pop(next(iter(self.listed)), None)
            self.listed[z] = (tiles, folders)
        return self.listed[z]

    def _tile(self, z: int, row: int, col: int) -> np.ndarray | None:
        """The decoded tile, or None for one that the host holds as an empty folder and the param reads as 0."""
        key = (z, row, col)
        if key in self.folders:
            return None
        if key not in self.kept:
            url = self._url(z, row, col)
            data = self.io.fetch(url).read_bytes()
            if data[:3] != JPEG:     # bytes that are no image (an error page, a cut or empty file) are a fault
                no_image = f"{url}: {len(data)} bytes that are not a JPEG (it starts {data[:8]!r})"
                names = _own_index(data, url)
                if names is None:
                    raise ValueError(f"{no_image}; a tile the section's index lists has to hold an image")
                if names:       # a folder that holds something is no tile without a file: nothing says it is empty
                    raise ValueError(f"{no_image} but the host's index page of a folder at the tile's own url "
                                     f"that lists {len(names)} names ({names[:5]}); a tile the section's index "
                                     "lists has to hold an image, and params.directory_tiles covers only a "
                                     "folder that lists nothing")
                self._folder(z, row, col, f"the section's index lists the tile, and its url answers {len(data)} "
                                          f"bytes that are not a JPEG (it starts {data[:8]!r}) but the host's "
                                          "index page of a folder at the tile's own url that lists nothing")
                return None
            tile = imagecodecs.jpeg_decode(data)
            if tile.ndim != 2 or tile.dtype != self.dtype:
                raise ValueError(f"{url}: a tile of shape {tile.shape} {tile.dtype}; this snippet reads grey 8-bit "
                                 "tiles as zyx uint8")
            if self.size is None:
                self.size = (int(tile.shape[0]), int(tile.shape[1]))
            if tile.shape != self.size:
                raise ValueError(f"{url}: a {tile.shape[0]}x{tile.shape[1]} tile where the first tile read was "
                                 f"{self.size[0]}x{self.size[1]}; this snippet reads a folder whose tiles all have "
                                 "one size (edge tiles padded)")
            if len(self.kept) >= KEPT_TILES:
                self.kept.pop(next(iter(self.kept)), None)
            self.kept[key] = tile
        return self.kept[key]

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        tiles, folders = self._section(z)
        listed_so = "the section's index lists the tile's name as a folder (with a trailing /), not as a file"
        if self.size is None:       # any tile says the size: the nearest to the origin that holds an image
            if not any(self._tile(z, *at) is not None for at in sorted(tiles)):
                for at in sorted(folders):      # no tile of this section says the size, so none can be placed:
                    self._folder(z, *at, listed_so)     # the section reads 0, and every folder in it is why
                return      # a section folder that lists files and no tile at all holds no image
        th, tw = self.size
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        for row in range(y0 // th, (y1 - 1) // th + 1):
            for col in range(x0 // tw, (x1 - 1) // tw + 1):
                if (row, col) in folders:
                    self._folder(z, row, col, listed_so)    # known from the index: no request for it
                if (row, col) not in tiles:
                    continue      # no file: the export skipped a tile without image, and `out` is 0 there
                tile = self._tile(z, row, col)
                if tile is None:
                    continue      # an empty folder that params.directory_tiles reads as 0
                ty, tx = row * th, col * tw
                a, b = max(y0, ty), min(y1, ty + th)     # the part of the box this tile holds
                c, d = max(x0, tx), min(x1, tx + tw)
                out[a - y0:b - y0, c - x0:d - x0] = tile[a - ty:b - ty, c - tx:d - tx]


class _Marks(_Volume):
    """The treenodes or the synaptic connectors of the export as points on the stack's grid."""

    def __init__(self, grid: _Grid, io: IO, url: str, marks: str) -> None:
        super().__init__(grid)
        self.io, self.url, self.marks = io, url, marks
        self.dtype = np.dtype("uint32" if marks == "nodes" else "uint8")
        self.points: np.ndarray | None = None      # rows (z, y, x, value), sorted by z; loaded at the first read

    def _chosen(self, records: list) -> list[tuple[int, dict, int]]:
        """(pk, fields, value) of the records that are marked."""
        models = Counter(r.get("model") for r in records)
        offers = ", ".join(f"{n} {m}" for m, n in sorted(models.items(), key=lambda kv: str(kv[0])))
        if self.marks == "nodes":
            chosen = [(r["pk"], r["fields"], r["fields"]["skeleton"]) for r in records
                      if r.get("model") == "catmaid.treenode"]
            if not chosen:
                raise ValueError(f"{self.url}: no catmaid.treenode record to mark; the export holds {offers}")
            if not all(_whole(v) and 0 < v < 2 ** 32 for _, _, v in chosen):
                raise ValueError(f"{self.url}: a catmaid.treenode whose skeleton is not an id from 1 to 2^32 - 1")
            return chosen
        relations = {r["pk"]: r["fields"]["relation_name"] for r in records if r.get("model") == "catmaid.relation"}
        linked: dict[object, set] = {}
        for r in records:
            if r.get("model") == "catmaid.treenodeconnector":
                name = relations.get(r["fields"]["relation"], r["fields"]["relation"])
                linked.setdefault(name, set()).add(r["fields"]["connector"])
        synaptic = set().union(*(linked.get(name, set()) for name in SYNAPTIC))
        connectors = {r["pk"]: r["fields"] for r in records if r.get("model") == "catmaid.connector"}
        if not synaptic:
            links = ", ".join(f"{len(v)} by {k}" for k, v in sorted(linked.items(), key=lambda kv: str(kv[0])))
            raise ValueError(f"{self.url}: no connector that a catmaid.treenodeconnector links as "
                             f"{' or '.join(SYNAPTIC)}, so no synapse to mark; connectors linked: {links or 'none'}; "
                             f"the export holds {offers}")
        if not synaptic <= connectors.keys():
            raise ValueError(f"{self.url}: {len(synaptic - connectors.keys())} synaptic links name a connector "
                             f"that has no catmaid.connector record (e.g. {sorted(synaptic - connectors.keys())[:5]})")
        return [(pk, connectors[pk], 1) for pk in sorted(synaptic)]

    def _load(self) -> np.ndarray:
        records = _json(self.io, self.url, "a CATMAID export")
        if not (isinstance(records, list) and records
                and all(isinstance(r, dict) and isinstance(r.get("fields"), dict) for r in records)):
            raise ValueError(f"{self.url}: not a CATMAID export in Django's fixture format (one JSON list of "
                             "{model, pk, fields} records, as manage.py catmaid_export_data writes it)")
        what = "treenode" if self.marks == "nodes" else "connector"
        try:
            chosen = self._chosen(records)
            try:
                nm = np.array([[float(f[k]) for k in ("location_z", "location_y", "location_x")]
                               for _, f, _ in chosen])
            except ValueError as e:
                raise TypeError(e) from None
        except (KeyError, TypeError) as e:
            raise ValueError(f"{self.url}: a record without the fields a CATMAID export gives it (pk; a treenode's "
                             "skeleton, a link's relation and connector, a relation's relation_name; location_x, "
                             f"location_y, location_z as numbers): {type(e).__name__}: {e}") from None
        # the section nearest in z; in y and x the pixel the point falls in (pixel i spans [i, i + 1) stack units)
        voxel, shape = self.grid.voxel, self.grid.shape
        at = np.floor(nm / [voxel[k] for k in "zyx"] + [0.5, 0.0, 0.0]).astype(np.int64)
        outside = np.flatnonzero(((at < 0) | (at >= shape)).any(axis=1))
        if outside.size:
            i = int(outside[0])
            raise ValueError(f"{self.url}: {outside.size} of {len(chosen)} {what}s lie outside the stack "
                             f"{list(shape)} (z, y, x), e.g. {what} {chosen[i][0]} at z, y, x = {nm[i].tolist()} nm, "
                             f"which is voxel {at[i].tolist()} at params.voxel_size_nm {voxel}: the tracings are "
                             "not on this grid with that voxel size and no translation. All of them span z, y, x = "
                             f"{nm.min(axis=0).tolist()} to {nm.max(axis=0).tolist()} nm")
        points = np.column_stack([at, np.array([v for _, _, v in chosen], np.int64)])
        points = points[np.lexsort(points.T[::-1])]                  # by z, y, x, then value
        first = np.ones(len(points), bool)
        first[1:] = (points[1:, :3] != points[:-1, :3]).any(axis=1)  # one mark a pixel: the lowest id
        return points[first]

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        if self.points is None:
            self.points = self._load()
        p = self.points
        p = p[np.searchsorted(p[:, 0], z, "left"):np.searchsorted(p[:, 0], z, "right")]
        h, w = out.shape
        p = p[(p[:, 1] >= y0) & (p[:, 1] < y0 + h) & (p[:, 2] >= x0) & (p[:, 2] < x0 + w)]
        out[p[:, 1] - y0, p[:, 2] - x0] = p[:, 3]


def open_array(src: Source, io: IO) -> Array:
    marks, voxel, sections, directory_tiles = (src.params.get(k) for k in
                                               ("marks", "voxel_size_nm", "sections", "directory_tiles"))
    if marks is not None and marks not in MARKS:
        raise ValueError(f"params.marks {marks!r}: one of {list(MARKS)} for a label of the export's tracings, or "
                         "leave it out for the tile volume")
    if directory_tiles is not None and directory_tiles not in DIRECTORY_TILES:
        raise ValueError(f"params.directory_tiles {directory_tiles!r}: one of {list(DIRECTORY_TILES)}, or leave it "
                         "out. It says what a zoom-0 tile is worth that its section's index lists and the host "
                         "holds as an empty folder of the tile's name: 'zero' reads it as 0, like a tile the index "
                         "does not list; without the param such a tile raises")
    if directory_tiles is not None and marks is not None:
        raise ValueError(f"params.directory_tiles {directory_tiles!r} with params.marks {marks!r}: a label is drawn "
                         "from the export and reads no tile, so the param belongs to the raw tile volume alone; "
                         "leave it out here")
    folders = [u for u in src.urls if u.endswith("/")]
    plain = [u for u in src.urls if not u.endswith("/")]
    if len(folders) != 1 or len(plain) != (0 if marks is None else 1):
        wanted = "one, the tile folder (with its trailing /)" if marks is None else \
            "two, the CATMAID export (.json, no trailing /) and the tile folder whose grid the label is on (with " \
            "its trailing /)"
        raise ValueError(f"urls {list(src.urls)}: {'without' if marks is None else 'with'} params.marks {wanted}")
    grid = _Grid(io, folders[0], voxel, sections)
    if marks is None:
        return _Tiles(grid, io, directory_tiles)
    if grid.voxel is None:
        raise ValueError("params.voxel_size_nm is needed with params.marks: [z, y, x] in nm, which turns the "
                         f"export's project coordinates (nm) into pixels. {folders[0]}metadata.json states "
                         f"{grid.stated}, so it comes from outside the tile folder (the deposit's description, "
                         "the record)")
    return _Marks(grid, io, plain[0], marks)
