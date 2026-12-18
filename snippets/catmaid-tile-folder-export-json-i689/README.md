# catmaid-tile-folder-export-json-i689

Reads **a CATMAID project deposited as files, with no CATMAID server**: the aligned image stack as a folder of
tiles (raw), and the manual tracings of a CATMAID database export marked on the same grid (labels). Written for
EMPIAR-13030, the serial-section SEM volume of the aboral organ of a 5-day-old *Mnemiopsis leidyi*: 620 sections
of 17767 x 30563 pixels at 2.8 x 2.8 x 50 nm, held as 1024 x 1024 JPEG tiles, with 1,124 traced skeletons and 597
connectors in one 65 MB JSON export.

The two CATMAID snippets before it (`catmaid-stack-empty-tiles-i586`, `catmaid-tiles-skeletons-krokicki-23`)
read the grid from the server's stack info document and the tracings from its REST API. This deposit has
neither, so here the grid comes from the tile folder itself and the tracings from the export file.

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
- **z**: the number of section folders the folder's index lists, which must be `0/` to `<n - 1>/`, one each (a gap
  raises, naming the absent ones). `volume_sections` is *not* used: here it is 624 with four `missing_layers`,
  which count layers of the TrakEM2 project the tiles were exported from, while the folder holds 620 sections
  numbered 0 to 619 without a gap (folders 82, 109, 469 and 507 hold tiles like their neighbours), and the
  tracings count in those 620.
- **Tile size**: from the first tile decoded (1024 x 1024 here). Every tile must have that size (edge tiles are
  padded with 0); another size raises.
- `offset_*`, `resolution_*` and `units` are not used: they describe the export in pixels, not the stack in nm.

A folder without `metadata.json` or without section folders raises with the names its index lists; a
`metadata.json` without usable width, height and extension raises with what it states.

`open_array` reads the folder's index and `metadata.json` (118 kB here) and no tile.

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
  stray `small.jpg` overview of each section are ignored. A section folder with no zoom-0 tile reads as 0.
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

Neither needs `harness describe`; a wrong value raises with the choices.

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
- The grid is trusted to `metadata.json` and the index. The deposit's `INFO_Mnemiopsis.yaml` gives the stack as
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

`empiar-13030-ctenophore-aboral-organ-ssem` (examples/), on 2026-12-15 and 16, through the loader and the job's
`io`:

- **Harness.** `smoke` ok from an empty cache: raw and both labels `[620, 30563, 17767]`, 65.3 MB fetched (the
  export; warnings only: the record gives the label dtype `unknown`).
  `crop --n 4`, run twice, wrote 1 and 2 crops (0.8 and 1.3 MB; three draws dropped by the content filter, all
  40 aimed draws of each run held no point, one crop holds a treenode by chance) before a `502 Bad Gateway` from
  the test sandbox's proxy, which `io` does not ask again, ended each run; plain requests to the host got the
  same answer at that time. `verify` reports only `crop.json has no licence` for the crops written (the issue's
  Record block has no licence field).
- **Placement of the tiles** (section 81). A 400 x 400 region over the corner of tiles `13_8`, `13_9`, `14_8`,
  `14_9` equals the four tiles decoded and joined by hand. The image runs on across both borders (mean absolute
  step 4.3 grey levels across the vertical border against 3.5 inside the tiles, 9.9 against 5.1 across the
  horizontal one); with row and column exchanged the steps at the borders are 33 and 39. Rows run to 29
  (29 * 1024 < 30563) and columns to 17, so the first number is the row.
- **Edges.** The last 50 columns at y 1000 to 1100 are the white fill (255) up to x 17766; the 300 x 300 corner at
  the far end of y and x is 0; z 620 is an `IndexError`.
- **Unlisted tiles.** Section 0, y 28672:29184, x 8192:8704 (tile `28_8`, not in the index) is a 512 x 512 block
  of zeros, read at the cost of the section's index alone (139 kB, no tile). A region across `28_7 | 28_8`
  equals the listed tile on the left (itself black there, outside the section's frame) and is 0 on the right;
  the same region stepped and reversed agrees. Against the section's own
  overview (`small.jpg`, 112 x 192, not read by the snippet): on section 507 the 276 unlisted tiles cover overview
  pixels of at most 14 of 255 (JPEG noise on black) while the 264 listed ones have a median maximum of 255; on
  section 300, at most 7 over the 60 unlisted tiles.
- **Tracings.** 145,814 treenodes of 1,124 skeletons (ids 2436142 to 2568687) on 145,742 pixels (72 nodes share
  a pixel with a node of their own skeleton), z 0 to 619 with nodes on every section, y 3291 to 25972, x 94 to
  16669; every z is a whole multiple of 50 nm. 428 synaptic connectors on 428 pixels, z 102 to 572. The issue's
  sample node (pk 7379567 at x 28938, y 51513, z 18500 nm, skeleton 2457032) reads back as 2457032 at z 370,
  y 18397, x 10335. On section 370 the box around all of its 279 node pixels reads back 279 marks with the same
  ids.
- **Frame of the tracings**, on the pixels. Of 80 treenodes drawn at random, all 80 lie in the volume and 99 %
  on textured tissue (17 x 17 pixels around the mark with mean 15 to 240 and std above 2; mean 96, std 24); with
  y and x exchanged only 44 lie in the volume and 19 % on tissue (mean 181, std 6: the white fill). Mirroring
  in x or y is not told apart by that measure (95 %, 94 %: the tissue fills the middle of the frame), nor by
  brightness: the pixels at a mark are no lighter or darker than the 81 x 81 around them (+0.9 +- 3.8 grey levels
  over 30 synapses as placed, against +4.4 +- 5.4 moved 60 px, -2.1 +- 6.2 and -4.1 +- 4.6 mirrored in x and y;
  -1.3 +- 6.1 over 40 treenodes). The pictures tell it: drawn on the raw, six synaptic connectors (z 415,
  y 18137, x 14304; z 134, y 22351, x 12489; z 507, y 17577, x 11634; z 443, y 22931, x 11760; z 500, y 13861,
  x 6205; z 452, y 13203, x 6498) each sit in the middle of a dark, membrane-bound organelle with internal folds,
  100 to 200 pixels across (a mitochondrion by its look, which is where a ctenophore's presynaptic triad has one),
  and the last four mirrored in x fall on plain cytoplasm, a membrane and featureless ground, none in such an
  organelle. Three treenodes at z 360 around y 14181, x 4820 lie inside cell profiles, off their membranes.
- **Synthetic stacks** over the harness's local range server (49 tests, not part of this directory since a
  snippet PR adds nothing outside it): every kind of region (ints, slices, steps, reversed, empty, past the edge,
  a missing axis) against the volume, with all tiles and with unlisted tiles in several places, which are never
  requested; a section without tiles; a tile size of 32 learnt from the tiles; that `open_array` asks only for
  the index and `metadata.json`, and a read only for its section's index and tiles, once; a listed tile that is
  missing (404), no image, colour, or of another size; a gap in the section folders, a folder that is no tile
  folder, a `metadata.json` without sizes; nine wrong combinations of urls and params; treenodes and synaptic
  connectors against points placed by hand (rounding in z, flooring in y and x, two skeletons on one pixel,
  connectors linked as abutting or not at all left out); points outside the volume, also from a voxel size in
  x, y, z order; exports without treenodes or synaptic links, with a link to a connector that has no record, and
  files that are no export.
- The harness's own suite (381 tests) passes with the snippet in the tree.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
