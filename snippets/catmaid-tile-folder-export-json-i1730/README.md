# catmaid-tile-folder-export-json-i1730

Reads **a CATMAID project deposited as files, with no CATMAID server**: the aligned image stack as a folder of
tiles (raw), and the manual tracings of a CATMAID database export marked on the same grid (labels). Written for
EMPIAR-13030, the serial-section SEM volume of the aboral organ of a 5-day-old *Mnemiopsis leidyi*: 620 sections
of 17767 x 30563 pixels at 2.8 x 2.8 x 50 nm, held as 1024 x 1024 JPEG tiles, with 1,124 traced skeletons and 597
connectors in one 65 MB JSON export.

It supersedes `catmaid-tile-folder-export-json-i1661` and differs from it in one thing: **a listed zoom-0 tile
that the host holds as an empty folder of the tile's own name**, where its file should be. i1661 raises on it
(`... 915 bytes that are not a JPEG (it starts b'<!DOCTYP'); a tile the section's index lists has to hold an
image`) and has no param for it. Here the param `directory_tiles` says what such a tile is worth: without it the
read raises, naming the tile and the param; with `directory_tiles: zero` the tile reads as 0, like a tile the
index does not list, and the array says which tiles it read so. Everything else is i1661's, unchanged: the grid,
`sections`, the unlisted tiles, the sections that are not there, the labels, `marks` and `voxel_size_nm`; the
arrays are the same (compared below).

**Read this before binding `directory_tiles`.** The answer that made i1661 fail was a passing one. On 2026-12-22
06:51 UTC `.../catmaid_tiles/178/28_14_0.jpg` answered the host's 915-byte index page of an empty folder; from
09:21 UTC the same url served an 18,037-byte JPEG last modified in October 2025, and the folder was gone (the url
with a trailing `/` answered 404). The deposit holds that tile. So on this host `zero` does not describe a tile
without a file: it decides whether a job that meets the host's fault fails (no param) or goes on with a named
tile of 0 where the deposit holds an image (`zero`). See "A listed tile held as a folder" and Known limits.

The other CATMAID snippets (`catmaid-stack-empty-tiles-i586`, `catmaid-tiles-skeletons-krokicki-23`) read the
grid from the server's stack info document and the tracings from its REST API, and
`catmaid-tile-zips-export-json-i776` reads one zip per section. This deposit has none of these, so here the
grid comes from the tile folder itself and the tracings from the export file.

## Urls

- **Raw**: one url, the **tile folder**, with its trailing `/`
  (`.../catmaid_reconstructions/catmaid_tiles/`).
- **Label** (`marks`): two urls in either order, the **export** (a `.json` file, no trailing `/`) and the **tile
  folder** (with one), which gives the grid the label is on.

Any other combination raises and says which urls are wanted. No globs: the snippet builds each tile's url itself.

## The tile folder and its grid

A file-based image stack, CATMAID's tile source type 1: `<folder><section>/<row>_<col>_<zoom>.<ext>`, one grey
8-bit JPEG per tile, and beside the section folders a `metadata.json` written by the tile export:

```
{"volume_width_px": 17767, "volume_height_px": 30563, "volume_sections": 624, "extension": ".jpg",
 "resolution_x": 1.0, "resolution_y": 1.0, "resolution_z": 1.0, "units": "pixel",
 "offset_x_px": 0, "offset_y_px": 0, "offset_z_px": 1.0, "missing_layers": [82,109,469,507]}
```

- **x, y**: `volume_width_px`, `volume_height_px`. **Extension**: `extension`.
- **z**: the number of section folders, `0/` to `<n - 1>/`.
  - Where the folder's index lists section folders, z is their count; they must be `0/` to `<n - 1>/`, one each
    (a gap raises, naming the absent ones), and a `sections` that differs from the count raises with it.
  - Where the index lists no section folder (an empty answer, or only other names), z is `sections`, and without
    the param the open raises with the names the index lists and what `metadata.json` states.
  - `volume_sections` is *never* used: here it is 624 with four `missing_layers`, which count layers of the
    TrakEM2 project the tiles were exported from, while the folder holds 620 sections numbered 0 to 619 without
    a gap (folders 82, 109, 469 and 507 hold 540, 536, 305 and 264 zoom-0 tiles, like their neighbours), and the
    tracings count in those 620. The error for a missing `sections` quotes both numbers and says so.
- **Tile size**: from the first tile decoded (1024 x 1024 here). Every tile must have that size (edge tiles are
  padded with 0); another size raises.
- `offset_*`, `resolution_*` and `units` are not used: they describe the export in pixels, not the stack in nm.

`metadata.json` is fetched by its name, whatever the index lists. A folder whose index lists names and no
`metadata.json`, or lists nothing while `metadata.json` answers 404, raises as no tile folder, with the names
its index lists; a `metadata.json` without usable width, height and extension raises with what it states.

`open_array` reads the folder's index and `metadata.json` (118 kB here), and no section's index and no tile. It
does not test `sections` against the host (see Known limits for why not): a count that is too large is found by
the read that reaches a section the folder does not have.

## The raw array (no `marks`)

- **Axes** `zyx`, shape (sections, `volume_height_px`, `volume_width_px`), `uint8`, access `chunk`. Voxel size
  `voxel_size_nm` if the binding gives it, else `None`.
- **Placement.** The zoom-0 tile `<row>_<col>` has its top-left pixel at (y = row * tile height, x = col * tile
  width); the volume is cut out of the tile grid (30 rows x 18 columns here, padded past y 30563 and x 17767).
- **z is the section folder's number**, CATMAID's z index, which the tracings count in.
- **A tile the section's index does not list reads as 0**, with no request for it. The export writes no file for
  a tile that holds no image, so the folders are ragged: section 0 lists 509 of the 540 zoom-0 tiles (no row 29,
  row 28 only up to column 7), section 507 lists 264, and `0/28_8_0.jpg` answers 404. The canvas around a
  section is 0 (black) in the tiles that do exist, so 0 is what the missing tiles would hold. `read` lists each
  section it touches once (`io.list` of `<folder><section>/`, about 140 kB a section here; the last 64 are kept)
  and decides from the index alone: only names `<row>_<col>_0.<ext>` count, so the coarser zoom levels and the
  stray `small.jpg` overview of each section are ignored.
- **A section that is not there never reads as 0.** A section whose own index answers 404 (or 410) raises
  `section <z>: its folder ... answers 404`, with the count and where it came from (`params.sections` or the
  folder's index): the count is wrong, or the deposit lacks the section. A section whose index lists nothing
  raises `section <z>: the index of its folder ... lists nothing`: an empty answer does not say which tiles the
  section has, and this host gives one now and then (Known limits). Neither failure is kept: a later read of the
  section asks `io` again. Any other failure of the listing (a refused host, the byte cap, a 5xx) is `io`'s own
  error, passed on.
- A section whose index lists tiles (`<row>_<col>_<zoom>.<ext>`) and none at zoom 0 with `metadata.json`'s
  extension raises with the first of them: the snippet would otherwise read every such section as 0. Only a
  section whose index lists files and no tile at all (a `small.jpg` alone) holds no image and reads as 0.
- **`read`** fetches only the listed tiles its region overlaps, each whole with `io.fetch` (12 to 170 kB here; a
  256 x 256 crop costs one to four), and keeps the last 32 decoded. The first read of an array also fetches the
  tile of its section nearest the origin, to learn the tile size (with `directory_tiles: zero`, the nearest that
  is not a folder). Ints, slices, steps and negative indices are taken; a stepped or reversed region reads its
  bounding box.
- **What raises.** A listed tile the host does not serve (its 404, or whatever error `io` raises for a 5xx), a
  listed file whose first bytes are not a JPEG's (an empty file, a file cut inside its first three bytes, an
  error page, any other format; the message gives its length and first bytes), a colour or 16-bit tile, a tile
  of another size, and, without `directory_tiles`, a tile held as a folder (next section). A JPEG cut further on
  is the decoder's to judge, as in i1661 (libjpeg decodes what is there); `io` itself refuses a body shorter than
  the length the host stated.

## A listed tile held as a folder (`directory_tiles`)

A tile is **held as a folder** when the section's folder has, under the tile's name, an empty folder and not a
file. The reader knows it in one of two ways, both from what the host itself says:

1. **By the tile's url.** The section's index lists `<row>_<col>_0.<ext>` as a file, and the bytes that
   `io.fetch` brings for it (`io` follows the host's redirect to the url with a trailing `/`) are not a JPEG but
   the host's index page of a folder at the tile's own url that lists no name: HTML whose `<title>` is
   `Index of <the tile's url path>` (Apache's and nginx's autoindex; percent escapes and a trailing `/` do not
   matter), with no link but the parent's and the sort links, read as `io.list` reads an index. This is the
   915-byte page of the failed stage:

   ```
   <!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">
   <html>
    <head>
     <title>Index of /empiar/world_availability/13030/data/catmaid_reconstructions/catmaid_tiles/178/28_14_0.jpg</title>
    ...
   <tr>...<a href="/empiar/world_availability/13030/data/catmaid_reconstructions/catmaid_tiles/178/">Parent Directory</a>...</tr>
   ```

   The page is its own evidence: no second request is made (listing the url with a trailing `/` would only fetch
   the same page again), and a job that reads from the cache without the host decides the same.
2. **By the section's index.** The index lists the name as a folder, `<row>_<col>_0.<ext>/`. The tile is then
   not requested. (i1661 took such a name for no tile at all and read 0 without a word; it is the same state of
   the host seen in the other document, so it gets the same treatment.)

What happens then is the binding's choice:

- **No `directory_tiles`**: the read that reaches the tile raises `ValueError`, e.g.
  `<tile url>: the section's index lists the tile, and its url answers 915 bytes that are not a JPEG (it starts
  b'<!DOCTYP') but the host's index page of a folder at the tile's own url that lists nothing, so the host holds
  an empty folder where the file of a zoom-0 tile should be ... it raises unless params.directory_tiles says so.
  It takes one of ['zero'] ...`. The failure is not kept as a value: the same read raises again, and reads that
  do not reach the tile (its neighbours, other sections) are not affected.
- **`directory_tiles: zero`**: the tile reads as 0, like a tile the index does not list, the tiles beside it read
  as their images, and the array makes the tile known three ways:
  - `array.zeroed_tiles`: the urls of the tiles read so, in the order met, each once;
  - `array.description`: one sentence with their number and urls (without the param it says that such a tile
    raises);
  - a Python warning (`UserWarning`) at the first meeting of each: `<tile url>: ... read as 0
    (params.directory_tiles 'zero'), tile <n> read so by this array`.

  The verdict is kept for the array's life (the tile is fetched once), as `io` keeps the file for the job's.

**Nothing else is covered**, with the param as without: an empty file, an error page (HTML with another title, a
proxy's or the host's `503 Service Unavailable` page served as the file), an index page of another path (the
section's own, say), text that merely holds such a title, a PNG, and a 404 or 5xx all raise as in i1661. A folder
at the tile's url that **lists names** raises too, with the names: only a folder that lists nothing is taken for
a tile without a file.

Where a section's size-giving first tile is a folder: without the param the first read of the array raises on it
(as i1661 raises on any first tile that is no image); with `zero` the next listed tile is asked, and the folder
is named although the region may not reach it. If no tile of a section decodes before the tile size is known,
the section reads 0 and every folder in it is named.

## The labels (`marks`)

On the tile folder's grid: same axes and shape, access `chunk`. The export is fetched whole at the first `read`
(65 MB here, parsed in under a second, about 250 MB of memory while parsing) and its points are then kept.

The export is what `manage.py catmaid_export_data` writes: one JSON list of Django fixture records
`{"model", "pk", "fields"}`. A `catmaid.treenode` has `location_x`, `location_y`, `location_z` (project
coordinates, nm), `parent`, `radius`, `skeleton`; a `catmaid.connector` has the three locations; a
`catmaid.treenodeconnector` links a treenode to a connector by a `relation`, whose name is in the
`catmaid.relation` record of that pk.

A point is placed at voxel `nm / voxel_size_nm`: the nearest section in z, and in y and x the pixel the point
falls in. **No translation is applied**: the export carries no stack record, and none is needed here (see Tested
on). If any point falls outside the volume the read raises, with the count, the first such point, the voxel it
came to and the nm extent of all points: the voxel size or the grid is then wrong for these tracings.

- **`marks: nodes`**: the pixel holding a treenode has its **skeleton's id** (`uint32`), every other pixel 0. Bind
  as `instance`. Only the stored nodes are marked; the edge between a node and its parent is not drawn. Where
  nodes of several skeletons share a pixel the lowest id is kept (no such pixel here).
- **`marks: synapses`**: the pixel holding a **synaptic connector** has **1** (`uint8`), every other pixel 0. Bind
  as `binary`. A connector is synaptic when at least one `catmaid.treenodeconnector` links it by the relation
  `presynaptic_to` or `postsynaptic_to`, CATMAID's synaptic connector type. Connectors linked only by other
  relations, or by none, are not marked: here 428 of the 597 connectors are synaptic, 168 are linked only as
  `abutting` (contacts between cells) and one has no link.

0 means "no point here", not background.

An export with no treenode (for `nodes`) or no synaptic link (for `synapses`) raises at the first read with the
models it holds and their counts, and for synapses the relations its connectors are linked by. A file that is
not such a list, or a record without the fields named above, raises saying so.

## Params, and how each is chosen

None needs `harness describe`; a wrong value raises with the choices.

- `sections` (needed where the folder's index lists no section folder, optional otherwise): the number n of
  section folders, `0/` to `<n - 1>/`, a whole number above 0. No file the snippet can read without the index
  states it: `metadata.json`'s `volume_sections` counts something else (above), and the error for a missing
  `sections` quotes it with `missing_layers` and the names the index lists. Take n from the deposit's
  description of the stack or the record (here `INFO_Mnemiopsis.yaml`, `processed_image_metadata.dimensions`
  z 620, and the record's 620 sections of 50 nm) and check it with the harness's listing, which is not a format
  parser: `harness list <folder><n - 1>/` lists tiles and `harness list <folder><n>/` answers 404 (here `619/`
  lists 421 names and `620/` answers 404). Give the raw and its labels the same value. It may stay in a binding
  whose index lists the folders: it then has to equal their count, and a value that differs raises with the
  count. What a wrong value does where the index lists nothing: too large, the first read of a section from n
  on raises naming it; too small, the raw is the first sections of the stack and does not show it, and a label
  raises at its first read if any tracing lies on a section beyond (here every section holds treenodes, so
  `nodes` raises for any count below 620).

- `directory_tiles` (optional, raw only): `zero`, or absent. It is chosen from the reader's own error, never
  ahead of one: leave it out until a read raises `... it raises unless params.directory_tiles says so`, which
  names the tile and quotes what its url answered. Then decide whether the answer stays, with the harness's
  listing (not a format parser) or by running the read again later: `harness list <section folder>/` shows the
  tile's name with a trailing `/` when the host holds a folder there, and without one when it holds a file;
  `harness list <tile url>/` lists nothing for an empty folder and answers 404 for a file.
  - The folder stays (the deposit has no file for the tile): `zero` is what the tile is worth, the same as a
    tile the export did not write.
  - The folder goes (this host, 2026-12-22: gone within three hours): the deposit holds the image. Without the
    param a job that meets the fault fails and reads the image when it is run again; with `zero` it goes on and
    keeps a tile of 0, named in `zeroed_tiles` and a warning, where the deposit has an image. Give `zero` only
    if that is accepted, and say so in the binding's reasons.
  - With `marks` the param raises (a label reads no tile): give it to the raw alone. Any other value raises with
    the choice `['zero']`, before any request.
- `marks` (optional): `nodes` or `synapses` for a label, absent for the raw volume. It also decides how many urls
  are wanted.
- `voxel_size_nm` (required with `marks`, optional for the raw): `[z, y, x]` in nm, the array's axis order. No file
  the snippet reads states it: `metadata.json` counts in pixels, and the error for a missing or malformed value
  quotes its `units` and `resolution_*`. Take it from the deposit's description of the processed stack or from
  the record (here `INFO_Mnemiopsis.yaml`, `processed_image_metadata.voxel_size`: x 2.8, y 2.8, z 50 nm/px,
  which is the record's `voxel_size_nm`), and give the raw and its labels the same value. A wrong value or a
  wrong order (x, y, z) is caught where it puts a point outside the volume; one that keeps every point inside is
  not, so say where the value is from.

## Known limits

- Tile source type 1 only, grey 8-bit JPEG tiles of one size only, zoom level 0 only: the coarser levels in the
  folder are not exposed. A tile held as a folder is not filled from the coarser level (`178/14_7_1.jpg`
  enlarged twice would put half-resolution pixels into a raw array).
- **`zero` cannot tell a deposit without the file from a host that answers wrongly for a while**, and on this
  host the one case seen was the second. The reader has one answer per job to go on: `io` keeps a file and its
  validators for the job, so asking again brings the same bytes. What the tile `178/28_14_0.jpg` holds, for
  scale: 86.5 % canvas (0) and 13.1 % of the white fill (255) of the section's frame, no tissue; with `zero` a
  job that met the fault would have had 0 for that fill.
- **Who sees the notice.** The harness reads neither `zeroed_tiles` nor `description` and has no place in its
  reports for a reader's note, so of the three only the warning leaves the process, on the job's stderr (once a
  tile). A harness run with warnings turned into errors (`-W error`) raises on it.
- **The host answers an index with nothing now and then, and a read of that section then raises.** Listing all
  620 section folders once through `io` on 2026-12-19, 609 listed their tiles and 11 came back as HTTP 200 with
  no names and no error; asked again from an empty cache minutes later, all 11 listed. The answer is chunked,
  with no Content-Length, ETag or Last-Modified, so `io` takes it as a listing of no names and keeps it under
  the folder's validators, which are all absent: the job that got the empty answer has it until its end, and a
  cache that outlives the job has it for the next one. This reader cannot ask again, since `io.list` answers
  from what it kept, and it does not guess: it raises naming the section. The remedy is not in this directory.
- `sections` is not tested when the array is opened. Testing it would take the index of `<n - 1>/` and a 404 from
  `<n>/`, and a job that reads from the dataset cache without the host (a re-stage) has neither unless a read
  put it there, so the test would fail jobs whose reads all succeed. A count that is too small is therefore not
  seen by the raw (Params, above).
- A section with no image whose folder is empty cannot be told from an index answered with nothing, and raises.
  This deposit has no such folder: each of its 620 sections lists 185 to 540 zoom-0 tiles and a `small.jpg`.
- The grid is trusted to `metadata.json` and the index (or `sections`). The deposit's `INFO_Mnemiopsis.yaml`
  gives the stack as 17761 x 30563 x 620; the tiles and `metadata.json` say 17767 wide (the tiles of column 17
  hold image up to their column 358, x 17766, on section 81), so the array is 17767 wide. The six columns are
  the white fill of the section's frame, and no tracing lies beyond x 16669.
- The tiles are returned as stored. Inside a section's (slightly rotated) frame the export filled what has no
  image with white (255); outside the frame, in unlisted tiles and in tiles read as 0 by `directory_tiles`, the
  array is 0. Neither is tissue, and the array has no way to say which pixels are fill; the harness's content
  filter drops a crop that is all fill.
- Translation between project and stack space is taken as zero and orientation as XY. A deposit whose CATMAID
  stack had a translation would need it stated, which this snippet has no param for; the outside-the-volume check
  catches a large one, not a small one.
- The labels are points and sparse: 145,742 node pixels and 428 synapse pixels in 337 gigavoxels (2 to 587 node
  pixels a section, median 233; synapses on 238 of the 620 sections). A label plane has 543 M pixels, more than
  the harness reads whole to find an annotation, so a crop is tested only on the box it drew and most crops hold
  no mark.
- Treenode `radius` is not drawn, and the 168 `abutting` connectors, the annotations, the neuron names and the
  two meshes (`mesh_volumes/*.stl`) are not read.
- The `relation` of a link is resolved through the export's own `catmaid.relation` records; an export without
  them has no synapse to mark and raises.

## Tested on

`empiar-13030-ctenophore-aboral-organ-ssem` (examples/), on 2026-12-22 from 09:21 UTC, through the loader and the
job's `io`.

**What the host answered that day.** The stage that failed ran at 06:51 UTC. From 09:21 UTC:
`harness describe .../catmaid_tiles/178/28_14_0.jpg` gave format jpeg, 18,037 bytes, 1024 x 1024 grey (ETag
`"4675-64131cfa27f40"`, Last-Modified 2025-10-15 12:40:53 GMT); `harness list` of that url with a trailing `/`
failed with the host's 404; `harness list .../catmaid_tiles/178/` gave 692 names with `28_14_0.jpg` among them
and no folder (the index page dates it 2025-10-15 13:40, 18K); `harness list .../catmaid_tiles/` gave 621 names.
Of 40 plain requests for the tile in a row, 27 were answered, each with the same JPEG, and 13 were not (the
sandbox's proxy could not connect to one of the host's addresses, 193.62.193.165, or got an empty reply). So the
folder the match agent saw was not there any more, and **the read that failed could not be repeated on the
host**. It was repeated with the page the host had served, put in front of the reader by an `io` that answers
that one url with it and passes everything else on to the host. The page was built from the host's own index
page of `178/` (its rows removed, the path replaced by the tile's): it comes to exactly the 915 bytes reported,
with the reported title.

- **`harness smoke` of the example binding**, from an empty cache: ok, raw and both labels `[620, 30563, 17767]`,
  65.6 MB fetched (the export), no errors, warnings only (`label 0: dtype uint32 is not the record's
  ['unknown']`, `label 1: dtype uint8 ...`: the record states no dtype for the tracings). Smoke reads plane 0,
  so the reads below are the test of what this snippet adds.
- **An ordinary read**: raw `zyx` `[620, 30563, 17767]` uint8 `chunk`, voxel z 50, y 2.8, x 2.8 nm, with
  `sections: 620`, `voxel_size_nm: [50, 2.8, 2.8]`, `directory_tiles: zero`. z 177, y 28672:29696, x 14336:15360
  (tile `177/28_14_0.jpg`, 13,897 bytes) comes back as its image, not zeros: values 0 to 255, 0.7 % of the
  pixels not 0 (a corner of the section's frame; the rest of that tile is canvas). The same without the param
  and through i1661: equal.
- **z 178, same y and x, as the host served it that day**: the image of the 18,037-byte tile (13.5 % not 0),
  equal with the param, without it and through i1661; `zeroed_tiles` empty, no warning.
- **z 178, the tile answered with the 915-byte page.** i1661 raises as reported (`... 915 bytes that are not a
  JPEG (it starts b'<!DOCTYP'); a tile the section's index lists has to hold an image`). This snippet without
  the param raises naming the tile and the param (the message quoted above). With `directory_tiles: zero` the
  read returns 1024 x 1024 zeros; the same plane under `178/28_13_0.jpg` (x 13312:14336, 18,535 bytes) is still
  its image (45.1 % not 0, equal to the read through the unchanged host); one read over both tiles equals the
  two side by side; z 177 through the same array is its image; a box of z 176:180 across the tile's left edge
  reads. One warning, `zeroed_tiles` holds the tile's url, `description` names it.
- **The labels**, with the example's params: `nodes` uint32 and `synapses` uint8, `[620, 30563, 17767]`,
  `chunk`, equal to i1661's on a 12000 x 12000 box of z 176:180 (1,087 node pixels of 471 skeletons; no
  synapse on those four sections). `directory_tiles` with `marks` raises as described.
- **Synthetic stacks** over the harness's local range server (49 tests, not part of this directory since a
  snippet PR adds nothing outside it), the index pages written as this host's Apache writes them:
  - a stack without folders read side by side with i1661 over nine kinds of region (ints, slices, steps,
    reversed, empty, past the edge, a missing axis), with and without `directory_tiles`, `sections` and
    `voxel_size_nm`, the folder's index listing its sections or answered empty: equal, no warning, unlisted tiles
    and coarser tiles never requested; `open_array` asks for the index and `metadata.json` only and a read for
    its section's index and tiles once; `sections` against an index that lists another count and missing where
    the index is empty; a section that answers 404 or lists nothing raises, with `zero` too;
  - a folder at a listed tile's url, reached by the host's redirect or answered at the url itself: without the
    param raises naming the tile and the param, again at a second read, while the tiles beside it and the other
    sections read; with `zero` the tile is zeros and the tiles left, right, above and below are their images,
    one warning with the exact text, `zeroed_tiles` and `description` name it, later reads (the box again, a
    stepped and reversed plane, the whole volume) neither warn nor request it again; a read that does not reach
    the folder neither asks for it nor names it;
  - a name the section's index lists as a folder: raises without the param, zeros and a warning with it, the
    tile never requested;
  - the tile size learnt past a folder at the origin; a section whose listed tiles are all folders (0, each
    named; without the param it raises);
  - bytes that are no image raise with the param as without, and name no tile: an empty file, an error page,
    the index page of another path with and without names, an index page without a title, text that holds the
    title, a PNG, a JPEG cut after two bytes, a 404, a colour tile, a 5xx from `io`; a JPEG cut in the middle is
    read as i1661 reads it; a folder that lists names raises with them;
  - six values of `directory_tiles` that are not `zero` raise with the choice before any request; the labels
    (nodes, synapses) equal i1661's and take no `directory_tiles`; wrong urls, a param the snippet does not
    declare; the loader offers this snippet and no longer i1661 or i689.
- The harness's own suite passes with the snippet in the tree.

What i689 and i1661 established about the pixels and the tracings holds for this reader, whose reads of tiles
that are files and of the export are the same code and give the same arrays: the placement of the tiles (first
number the row), the edges, the unlisted tiles against each section's overview, the frame of the tracings on the
tissue, and the count of 620 sections by the folders themselves. See their READMEs.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
