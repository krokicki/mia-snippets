# catmaid-tile-folder-export-json-i1661

Reads **a CATMAID project deposited as files, with no CATMAID server**: the aligned image stack as a folder of
tiles (raw), and the manual tracings of a CATMAID database export marked on the same grid (labels). Written for
EMPIAR-13030, the serial-section SEM volume of the aboral organ of a 5-day-old *Mnemiopsis leidyi*: 620 sections
of 17767 x 30563 pixels at 2.8 x 2.8 x 50 nm, held as 1024 x 1024 JPEG tiles, with 1,124 traced skeletons and 597
connectors in one 65 MB JSON export.

It supersedes `catmaid-tile-folder-export-json-i689` and differs from it in one thing: **it does not depend on
the index of the tile folder itself.** i689 took z from the section folders that index lists. On 2026-12-19 the
index of `.../catmaid_tiles/` came to the jobs as HTTP 200 with an empty body (0 names) while everything under
the folder was served (`metadata.json`, each section's own index, the tiles, the export), so i689 raised before
any read. Here the number of sections can be given as `sections`, which is used when the folder's index lists
no section folder, and `metadata.json` is fetched by its name. What a read does, the labels, `marks` and
`voxel_size_nm` are i689's, unchanged; the arrays are the same (compared below), with one more check: a section
whose own index answers 404 or lists nothing raises instead of reading as 0.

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
  (the empty answer the folder's index gave) raises `section <z>: the index of its folder ... lists nothing`: an
  empty answer does not say which tiles the section has. This happens on this host (Known limits): i689 read
  such a section as a plane of zeros. So a `sections` that is too large cannot pass as empty
  sections at the end of the stack. Neither failure is kept: a later read of the section asks `io` again. Any
  other failure of the listing (a refused host, the byte cap, a 5xx) is `io`'s own error, passed on.
- A section whose index lists tiles (`<row>_<col>_<zoom>.<ext>`) and none at zoom 0 with `metadata.json`'s
  extension raises with the first of them: the snippet would otherwise read every such section as 0. Only a
  section whose index lists files and no tile at all (a `small.jpg` alone) holds no image and reads as 0.
- **`read`** fetches only the listed tiles its region overlaps, each whole with `io.fetch` (12 to 170 kB here; a
  256 x 256 crop costs one to four), and keeps the last 32 decoded. The first read of an array also fetches the
  tile of its section nearest the origin, to learn the tile size. Ints, slices, steps and negative indices are
  taken; a stepped or reversed region reads its bounding box.
- **What raises.** A listed tile the host does not serve (its 404), a listed file that is not a JPEG (an error
  page, an empty or cut file; the message gives its length and first bytes), a colour or 16-bit tile, a tile of
  another size.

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
  folder are not exposed.
- **The host answers an index with nothing now and then, and a read of that section then raises.** Listing all
  620 section folders once through `io` on 2026-12-19, 609 listed their tiles and 11 (16, 18, 20, 30, 116, 160,
  183, 260, 278, 289, 415) came back as HTTP 200 with no names and no error; asked again from an empty cache
  minutes later, all 11 listed (463 to 535 zoom-0 tiles each), and 30 plain requests for `16/` in a row all gave
  its 138 kB. So about one index in fifty is answered empty, which is what happened to the index of the folder
  itself. The answer is chunked, with no Content-Length, ETag or Last-Modified, so `io` has nothing to hold it
  against, takes it as a listing of no names and keeps it under the folder's validators, which are all absent:
  the job that got the empty answer has it until its end, and a cache that outlives the job has it for the next
  one (that is how the smoke below was given the empty index). This reader cannot ask again, since `io.list`
  answers from what it kept, and it does not guess: it raises naming the section, where i689 returned zeros. A
  job that reads many sections will meet such a section sooner or later; the remedy is not in this directory
  (the listing asked afresh, or a reader that asks for a section's tiles by name when its index says nothing).
- `sections` is not tested when the array is opened. Testing it would take the index of `<n - 1>/` and a 404 from
  `<n>/`, and a job that reads from the dataset cache without the host (a re-stage) has neither unless a read
  put it there, so the test would fail jobs whose reads all succeed. A count that is too small is therefore not
  seen by the raw (Params, above).
- A section with no image whose folder is empty cannot be told from an index answered with nothing, and raises.
  This deposit has no such folder: each of its 620 sections lists 185 to 540 zoom-0 tiles and a `small.jpg`.
- The grid is trusted to `metadata.json` and the index (or `sections`). The deposit's `INFO_Mnemiopsis.yaml`
  gives the stack as
  17761 x 30563 x 620; the tiles and `metadata.json` say 17767 wide (the tiles of column 17 hold image up to their
  column 358, x 17766, on section 81), so the array is 17767 wide. The six columns are the white fill of the
  section's frame, and no tracing lies beyond x 16669.
- The tiles are returned as stored. Inside a section's (slightly rotated) frame the export filled what has no
  image with white (255); outside the frame, and in unlisted tiles, the array is 0. Neither is tissue, and the
  array has no way to say which pixels are fill; the harness's content filter drops a crop that is all fill.
- Translation between project and stack space is taken as zero and orientation as XY. A deposit whose CATMAID
  stack had a translation would need it stated, which this snippet has no param for; the outside-the-volume check
  catches a large one, not a small one.
- The labels are points and sparse: 145,742 node pixels and 428 synapse pixels in 337 gigavoxels (2 to 587 node
  pixels a section, median 233; synapses on 238 of the 620 sections). A label plane has 543 M pixels, more than
  the harness reads whole to find an annotation, so a crop is tested only on the box it drew and most crops hold
  no mark.
- Treenode `radius` (1,199 of 145,814 nodes state one, 52 to 2093 nm) is not drawn, and the 168 `abutting`
  connectors, the annotations, the neuron names and the two meshes (`mesh_volumes/*.stl`) are not read.
- The `relation` of a link is resolved through the export's own `catmaid.relation` records; an export without
  them has no synapse to mark and raises.

## Tested on

`empiar-13030-ctenophore-aboral-organ-ssem` (examples/), on 2026-12-19, through the loader and the job's `io`.
On that day, from the test sandbox, the host listed the folder: `harness list .../catmaid_tiles/` gave 621
names, `0/` to `619/` and `metadata.json`. The empty index was therefore put in front of the reader in two
ways, with every other byte coming from the host.

- **`harness smoke` of the example binding, index as the host listed it**, from an empty cache: ok, raw and
  both labels `[620, 30563, 17767]`, 65.6 MB fetched (the export), warnings only (`label 0: dtype uint32 is not
  the record's ['unknown']`, `label 1: dtype uint8 ...`: the record states no dtype for the tracings). Here
  `sections: 620` is checked against the 620 folders the index lists.
- **`harness smoke`, the read that failed.** A job's cache was given the folder's listing as the jobs had it, an
  entry with no names under the folder's validators (the host states none for it: no ETag, no Last-Modified, no
  size), so that `harness list .../catmaid_tiles/` printed nothing. In that workspace the issue's draft binding
  (i689, at the commit before this one) fails as reported: `ValueError: .../catmaid_tiles/: not a CATMAID tile
  folder, which holds metadata.json and one folder per section (0/, 1/, ...); its index lists 0 names: []`,
  `bytes_fetched` 0. The example binding of this snippet smokes ok there: raw and both labels
  `[620, 30563, 17767]`, 65.5 MB fetched, the same two warnings.
- **The same arrays as i689**, read side by side from one `io`: this snippet with the index listed and
  `sections: 620`, with the index listed and no `sections`, with the index answered empty (an `io` whose `list`
  of the tile folder returns no names and passes everything else on) and `sections: 620`, and i689 where it
  opens. All are `zyx` `[620, 30563, 17767]`, uint8, `chunk`, voxel size z 50, y 2.8, x 2.8 nm, and equal on
  every region read: section 81 over the corner of tiles `13_8`, `13_9`, `14_8`, `14_9` (400 x 400, values 36 to
  218); section 0 over the unlisted tile `28_8` (512 x 512 zeros) and over the corner of `27_7`, `27_8`, `28_7`
  and `28_8`; sections 368 to 370
  as one box; sections 507 and 619; the 300 x 300 corner at the far end of y and x on section 300 (zeros). With
  the index answered empty, the open asks for that index and `metadata.json` only.
- **The labels**, the same three ways: `nodes` uint32 and `synapses` uint8, `[620, 30563, 17767]`, equal to
  i689's on every box read (one of 40 sections among them, and a stepped plane) and in the points they hold:
  145,742 node pixels of 1,124 skeletons on z 0 to 619, every section holding some (y up to 25972, x up to
  16669), and 428 synapse pixels on 238 sections, z 102 to 572. The issue's sample node reads back as 2457032 at
  z 370, y 18397, x 10335; the synaptic connector at z 415, y 18137, x 14304 reads 1.
- **A wrong count**, on the host. `sections: 624` (`metadata.json`'s `volume_sections`) with the index listed
  raises at the open: `params.sections 624: the index of ... lists 620 section folders, 0/ to 619/ ... give 620,
  or leave the param out`. With the index answered empty it opens as `[624, ...]`, section 619 reads its image,
  and sections 620 and 623 raise `section 620: its folder .../catmaid_tiles/620/ answers 404, so the tile folder
  has no section 620, while params.sections gives 624 sections, 0 to 623 ...`. `sections: 600` with `marks:
  nodes` raises at the first read: 164 of 145,814 treenodes lie outside the stack `[600, 30563, 17767]`. No
  `sections` and an empty index raises `params.sections is needed: ... lists no section folder (0/, 1/, ...)
  among its 0 names [] ... metadata.json states {'volume_sections': 624, 'missing_layers': [82, 109, 469, 507]},
  which count the layers of the export ...`.
- **The section folders**, each listed through `io`: all of 0 to 619 hold 185 to 540 zoom-0 tiles, coarser
  tiles and one `small.jpg` (609 at the first asking, the 11 that were answered empty at the second: Known
  limits); 620, 621, 622 and 623 answer 404. So the count is 620 by the folders themselves.
- **Synthetic stacks** over the harness's local range server (34 tests, not part of this directory since a
  snippet PR adds nothing outside it): the volume against tiles decoded by hand over nine kinds of region (ints,
  slices, steps, reversed, empty, past the edge, a missing axis), with the folder's index listing its sections
  (with and without `sections`), answered empty, and listing other names only; the same whole volume from an
  empty index as from one that lists, with unlisted tiles, which are never requested; that `open_array` asks
  only for the index and `metadata.json`, and a read only for its section's index and tiles, once; z not taken
  from `volume_sections`; `sections` against an index that lists another count, missing where the index lists
  no section, and six values that are no whole number above 0 (raised before any request); a count too large,
  which reads the sections that exist and raises at each that does not, again at a second read; a listed
  section folder that answers 404; a section whose index is empty, under both kinds of folder index, with no
  tile of it requested; a section with a `small.jpg` alone (0, no tile requested) and sections with only
  coarser tiles or tiles of another extension (raise); a listed tile that is missing (404), no image, colour,
  or of another size; a gap in the section folders, folders that are no tile folder, a `metadata.json` without
  sizes or that is no JSON; an error of `io.list` that is no 404, passed on unchanged; treenodes and synaptic
  connectors against points placed by hand (rounding in z, flooring in y and x, two skeletons on one pixel,
  connectors linked as abutting or not at all left out) under each kind of index; a count too small for the
  tracings; wrong combinations of urls and params, and a param the snippet does not declare; exports without
  treenodes or synaptic links and a file that is no export; and that the loader offers this snippet and no
  longer i689.
- The harness's own suite passes with the snippet in the tree.

What i689 established about the pixels and the tracings holds for this reader, whose reads are the same code and
give the same arrays: the placement of the tiles (first number the row), the edges, the unlisted tiles against
each section's overview, and the frame of the tracings on the tissue. See its README.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
