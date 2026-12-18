# catmaid-tile-zips-export-json-i776

Reads **a CATMAID project deposited as files, with no CATMAID server, whose image stack is packed one zip per
section**: the aligned stack as zips of tiles (raw), and the manual tracings of a CATMAID database export marked
on the same grid (labels). Written for EMPIAR-13714, the serial-section SEM volume of a whole 2-day-old
*Platynereis dumerilii* larva: 6,400 sections of 45,000 x 71,000 pixels at 3 x 3 x 30 nm, held as 1024 x 1024
JPEG tiles in 6,398 zips, with 1,083 traced skeletons and 1,529 connectors in one 53 MB JSON export.

`catmaid-tile-folder-export-json-i689` reads the same kind of deposit where each section is a *folder* of tile
files (EMPIAR-13030); here each section is a zip, two sections have none, and one skeleton is drawn off the
image. `catmaid-stack-empty-tiles-i586` and `catmaid-tiles-skeletons-krokicki-23` need a CATMAID server's stack
info and REST API, which a deposit does not have.

## Urls

- **Raw**: one url, the **folder of the section zips**, with its trailing `/` (`.../catmaid/catmaid_image_tiles/`).
- **Label** (`marks`): two urls in either order, the **export** (a `.json` file, no trailing `/`) and the **zip
  folder** (with one), which gives the grid the label is on.

Any other combination raises and says which urls are wanted. No globs and no `<zip>::<member>` urls: the snippet
builds each tile's member url itself.

## The zip folder and its grid

A file-based image stack, CATMAID's tile source type 1 (`catmaid_instructions.txt` says so), a section to a zip:
`<folder><section>.zip` with members `<section>/<row>_<col>_<zoom>.<ext>`, one grey 8-bit JPEG per tile, and
beside the zips a `metadata.json` written by the tile export:

```
{"volume_width_px": 71000, "volume_height_px": 45000, "volume_sections": 6400, "extension": ".jpg",
 "resolution_x": 1.0, "resolution_y": 1.0, "resolution_z": 1.0, "units": "pixel",
 "offset_x_px": 0, "offset_y_px": 0, "offset_z_px": 0.0, "missing_layers": [3132,3532]}
```

- **x, y**: `volume_width_px`, `volume_height_px`. **Extension**: `extension`.
- **z**: the highest section number among the `<n>.zip` names of the folder's index, plus 1. **Plane z is section
  z**, CATMAID's z index, which the tracings count in. A number without a zip is a plane of 0: here the index
  lists `0.zip` to `6399.zip` without `3132.zip` and `3532.zip`, the two sections `metadata.json` names as
  `missing_layers` and `INFO-Ben-EMPIAR.yaml` among its lost ones, so z is 6400. `volume_sections` and
  `missing_layers` agree with the index here but are not used (in EMPIAR-13030 they count layers of the TrakEM2
  project, not sections).
- **Tile size**: from the first tile decoded (1024 x 1024 here). Every tile must have that size; another raises.
- `offset_*`, `resolution_*` and `units` are not used: they describe the export in pixels, not the stack in nm.

A folder without `metadata.json` or without a `<n>.zip` raises with the names its index lists; a `metadata.json`
without usable width, height and extension raises with what it states.

`open_array` reads the folder's index and `metadata.json`, and neither a zip nor the export.

## The raw array (no `marks`)

- **Axes** `zyx`, shape (highest section + 1, `volume_height_px`, `volume_width_px`), `uint8`, access `chunk`.
  Voxel size `voxel_size_nm` if the binding gives it, else `None`.
- **Placement.** The zoom-0 tile `<row>_<col>` has its top-left pixel at (y = row * tile height, x = col * tile
  width), and the volume is cut out of the tile grid. Every zip here holds 80 x 80 zoom-0 tiles (81,920 pixels
  square) where the volume needs 44 x 70; the tiles past row 43 and column 69 are black and never read.
- **A section without a zip is a plane of 0, and so is a tile its zip does not list**, with no request for
  either. (Every zip looked at here lists all 6,400 zoom-0 tiles; a tile with no image is a 12,620-byte black
  JPEG, 391 bytes in the zip.) Only members named `<section>/<row>_<col>_0.<ext>` count, so the coarser zoom
  levels (1 to 4) and the `small.jpg` overview of each section are ignored. A zip with no such member raises with
  the members it holds: it is not a section of this stack.
- **`read`** takes, for each section it touches, the zip's directory (`io.list`: one read of the zip's tail,
  0.9 to 1.7 MB for the 8,527 members here; the last 16 are kept) and then only the member tiles its region
  overlaps, each by range with `io.fetch` of `<zip>::<member>` (the tiles are deflated in the zips; `io` inflates
  the member and checks its CRC; 0.4 to 300 kB each; a 256 x 256 crop costs one to four). The zips themselves
  (5 MB to 730 MB a section, 37 TB in all with the raw data) are never fetched whole. The last 32 decoded tiles
  are kept. The first read of an array also takes the tile of its section nearest the origin, to learn the tile
  size. Ints, slices, steps and negative indices are taken; a stepped or reversed region reads its bounding box.
- **What raises.** A listed member that is not a JPEG (the message gives its length and first bytes), a colour or
  16-bit tile, a tile of another size.

## The labels (`marks`)

On the zip folder's grid: same axes and shape, access `chunk`. The export is fetched whole at the first `read`
(53 MB here, about 250 MB of memory while parsing) and its points are then kept; a label reads no zip.

The export is what `manage.py catmaid_export_data` writes: one JSON list of Django fixture records
`{"model", "pk", "fields"}`. A `catmaid.treenode` has `location_x`, `location_y`, `location_z` (project
coordinates, nm), `parent`, `radius`, `skeleton`; a `catmaid.connector` has the three locations; a
`catmaid.treenodeconnector` links a treenode to a connector by a `relation`, whose name is in the
`catmaid.relation` record of that pk.

A point is placed at voxel `nm / voxel_size_nm`: the nearest section in z, and in y and x the pixel the point
falls in.

**No translation is applied.** The export carries no stack record (no `catmaid.stack` or
`catmaid.projectstack`), so the snippet assumes CATMAID's default, a stack whose first voxel is at project
coordinate 0, and x along the columns, y along the rows. That is an assumption of the snippet, not something the
files state; "Tested on" gives the evidence that it holds for this deposit. A deposit whose stack had a
translation would need a new snippet with a param for it.

- **`marks: nodes`**: the pixel holding a treenode has its **skeleton's id** (`uint32`), every other pixel 0. Bind
  as `instance`. Only the stored nodes are marked; the edge between a node and its parent is not drawn. Where
  nodes of several skeletons share a pixel the lowest id is kept (no such pixel here).
- **`marks: synapses`**: the pixel holding a **synaptic connector** has **1** (`uint8`), every other pixel 0. Bind
  as `binary`. A connector is synaptic when at least one `catmaid.treenodeconnector` links it by the relation
  `presynaptic_to` or `postsynaptic_to`, CATMAID's synaptic connector type. Connectors linked only by other
  relations, or by none, are not marked: here 1,497 of the 1,529 connectors are synaptic (1,425 presynaptic and
  1,431 postsynaptic links), 31 are linked only as `desmosome_with` (cell junctions) and one has no link.

0 means "no point here", not background.

**Points outside the volume.** A synaptic connector outside raises (none here). A treenode outside raises too,
at the first read, and the error lists every skeleton that has one: its id, the name of its neuron, how many of
its treenodes are outside and where, and the `drop_skeletons` list that would leave them out. Here:

```
11 of 124699 treenodes, of 1 skeletons, lie outside the stack [6400, 45000, 71000] (z, y, x) at
params.voxel_size_nm {'z': 30.0, 'y': 3.0, 'x': 3.0} with no translation: skeleton 2048306 (neuron 'neuron
2048307 RS'): 11 of its 11 treenodes, at z, y, x = [96000.0, -3654.9062, -5146.8438] to [96000.0, -1302.9062,
-2602.8438] nm. A tracing drawn off the image is left out, whole, by params.drop_skeletons: [2048306]; ...
```

With `drop_skeletons` naming exactly those skeletons they are left out, whole; nothing is moved or clipped.

An export with no treenode (for `nodes`) or no synaptic link (for `synapses`) raises at the first read with the
models it holds and their counts, and for synapses the relations its connectors are linked by. A file that is
not such a list, or a record without the fields named above, raises saying so.

## Params, and how each is chosen

None needs `harness describe`; a wrong or missing value raises with the choices.

- `marks` (optional): `nodes` or `synapses` for a label, absent for the raw volume. It also decides how many urls
  are wanted.
- `voxel_size_nm` (required with `marks`, optional for the raw): `[z, y, x]` in nm, the array's axis order. No file
  the snippet reads states it: `metadata.json` counts in pixels, and the error for a missing or malformed value
  quotes its `units` and `resolution_*`. Take it from the deposit's description of the processed stack or from
  the record (here `INFO-Ben-EMPIAR.yaml`, `processed_image_metadata.voxel_size`: x 3, y 3, z 30 nm/px, which is
  the record's `voxel_size_nm`), and give the raw and its labels the same value. A wrong value or a wrong order
  (x, y, z) is caught where it puts points outside the volume (many skeletons in the error, not one); one that
  keeps every point inside is not, so say where the value is from.
- `drop_skeletons` (optional, `marks: nodes` only): the ids of the skeletons that have a treenode outside the
  stack, which are left out of the label. Read it from the error of a first smoke without it, and look at what
  it names before giving it: the list is for a tracing that is not on the image (here one skeleton of 11 nodes,
  all outside, all on one section; see Tested on), not for a label that does not fit its grid. Exactly the
  skeletons with a treenode outside can be named: a named skeleton that has none raises, and so does one with a
  treenode outside that is not named, so a binding drops what it says and nothing else.

## Known limits

- Tile source type 1 only, grey 8-bit JPEG tiles of one size only, zoom level 0 only: the coarser levels in the
  zips are not exposed.
- The grid is trusted to `metadata.json` and the index. A lost section at the very end of the stack would have
  no zip and so would not be counted.
- Translation between project and stack space is taken as zero and orientation as XY, with no param for another
  (see The labels). The outside-the-volume check catches a large translation, not a small one.
- The tiles are returned as stored. Inside a section's (slightly rotated) frame the export filled what has no
  image with white (255); outside the frame, on the two lost sections and in unlisted tiles the array is 0.
  Neither is tissue, and the array has no way to say which pixels are fill; the harness's content filter drops a
  crop that is all fill. The first and last sections hold little tissue (section 10: about 8,400 x 10,300 pixels
  of the 45,000 x 71,000).
- The labels are points and sparse: 124,683 node pixels and 1,497 synapse pixels in 20 teravoxels (nodes on
  6,141 of the 6,400 sections, 12 a section in the median, at most 293; synapses on 1,105 sections). A label
  plane has 3.2 gigapixels, more than the harness reads whole to find an annotation, so a crop is tested only on
  the box it drew and most crops hold no mark.
- Not every skeleton is a neuron: the project's annotations name muscles, epithelial cells, aciculae and a few
  outlines among them. The label gives each skeleton's id and does not tell them apart.
- Treenode `radius` (379 of 124,699 nodes state one) is not drawn, and the 47 desmosome links, the annotations,
  the neuron names and the body outline mesh (`catmaid_mesh_volumes/Ben-outline.stl`) are not read.
- The `relation` of a link is resolved through the export's own `catmaid.relation` records; an export without
  them has no synapse to mark and raises.
- A read lists a zip per section, about 1 MB each here, so a crop 32 sections deep costs some 30 MB of
  directories before its tiles.

## Tested on

`empiar-13714-platynereis-2dpf-full-body-ssem` (examples/), on 2026-12-16, through the loader and the job's `io`:

- **Harness.** `smoke` ok from an empty cache: raw and both labels `[6400, 45000, 71000]`, 55.8 MB fetched (the
  export, the folder's index, one zip's directory and tiles; warnings only: the record gives the label dtype
  `unknown`). Without `drop_skeletons` smoke fails with the error quoted above. `crop --n 4` wrote 4 crops
  (10.4 MB more; four draws dropped by the content filter, all 40 draws aimed at a label held no point, so the
  four crops have empty label images: see Known limits); a first run ended on a `502 Bad Gateway` from the test
  sandbox's proxy, which `io` does not ask again, and plain requests to the host got the same answer on and off
  through the session. `verify` reports only `crop.json has no licence` (the issue's Record block has no licence
  field).
- **Placement of the tiles** (section 3200). A 400 x 400 region over the corner of tiles `20_30`, `20_31`,
  `21_30`, `21_31` equals the four tiles decoded and joined by hand, and the same region stepped and reversed
  agrees. The image runs on across both borders (mean absolute step 5.0 grey levels across the vertical border
  against 5.1 inside the tiles, 4.3 against 4.0 across the horizontal one); with row and column exchanged the
  steps at the borders are 65 and 61. On section 3200 the zoom-0 tiles that are not the blank one have first
  numbers 0 to 43 and second numbers 0 to 69 (44 x 1024 > 45000, 70 x 1024 > 71000), and the zoom-4 tiles hold
  image up to y 44,992 and x 70,992, so the first number is the row and the volume is `metadata.json`'s. Each
  section's `small.jpg` is 122 x 192, the same proportions.
- **Edges and lost sections.** The 300 x 300 corner at the far end of y and x on section 3200 is the white fill
  (255); a region past the edge is cut to the volume; z 6400 is an `IndexError`. Sections 3132 and 3532 read as
  512 x 512 blocks of zeros with no request at all.
- **The zips.** `10.zip` (13 MB), `663.zip` (404 MB) and `3200.zip` (709 MB) each hold 8,527 members: the folder
  entry, `small.jpg` and 6,400 + 1,600 + 400 + 100 + 25 tiles of zoom 0 to 4, all deflated. 75, 1,359 and 2,599
  of their zoom-0 tiles are not the blank one (the larva is cut across its long axis: little tissue at the ends).
- **Tracings.** 124,699 treenodes of 1,083 skeletons; without skeleton 2048306, 124,688 treenodes of 1,082
  skeletons (ids 2036337 to 2583180) on 124,683 pixels, z 0 to 6399 on 6,141 sections, y 3955 to 42739, x 2507
  to 69803. 1,497 synaptic connectors on 1,497 pixels, z 464 to 5478. The issue's sample node (x 109402.5,
  y 63942.7, z 19890 nm, skeleton 2281336) reads back as 2281336 at z 663, y 21314, x 36467. On section 1150
  the box around all of its 293 node pixels reads back 293 marks with the same ids.
- **Skeleton 2048306**, the one outside: neuron `neuron 2048307 RS`, 11 nodes in one chain, placed within a
  minute on 2020-04-05 by one user, all at z 96000 nm (section 3200), at -1716 to -868 px in x and -1218 to -434
  px in y: straight segments that spell the letters R and S above and left of the image's first pixel. It has
  no tag and no annotation. It is the reason for `drop_skeletons`.
- **Translation 0, the snippet's assumption**, on this deposit:
  - *z.* Every treenode's z is a whole multiple of 30 nm, from 0 to 191,970 nm: sections 0 to 6399, exactly the
    numbers of the zips. No treenode is on 3132 or 3532, which have no zip (37 and 52 are on 3131 and 3133). A
    translation in z of even one section would put nodes on a lost section or past an end.
  - *x and y, on the pixels.* On the first four of eight sections drawn for this (65 and 69, where the tissue is
    a small patch off the middle of the frame, 663 and 1150; up to 10 nodes each, 28 in all; the job was stopped
    at its time limit before the other four) all 28 nodes lie on textured tissue as placed (33 x 33 pixels
    around the mark with mean 15 to 240 and std above 2), 13 mirrored in y, 18 with y and x exchanged and 21
    mirrored in x (1 of the 8 on sections 65 and 69, 20 of 20 on the two larger sections, where tissue fills the
    frame's middle). That rules out a flip or a transposition and a translation of the size of the tissue; it
    does not tell a small shift (27 and 25 of 28 still lie on tissue moved 3,000 px in x or y).
  - *x and y, the pictures.* Drawn on the raw of section 1150 (640 x 640 around y 16736, x 31380), of the
    nine nodes of seven skeletons eight sit inside a membrane-bound profile and one at a profile's edge, none
    in the gaps between profiles, which are 100 to 300 pixels across there; a synaptic connector on section
    1491 (y 15459, x 27273) sits at the membrane where two profiles touch. That bounds a shift to well under a profile's
    width, on two places; it is what a person can check further.
  - 30 % of the treenodes have x, and 32 % y, at a whole number of pixels (25 % both), as nodes placed at full
    zoom on a stack without a fractional translation do. The letters of skeleton 2048306 end 868 px left of and
    434 px above pixel (0, 0): written beside the image's corner, in a stack that starts at 0.
- **Not read by this job**: `README-Ben.txt` (the host answered 403 to it here; the draft binding quotes it).
  `INFO-Ben-EMPIAR.yaml` gives the processed stack as 71000 x 45000 x 6400 px at 3 x 3 x 30 nm, stitched and
  aligned in TrakEM2 and traced in CATMAID, with sections 3132 and 3532 among the lost ones.
- **Synthetic stacks** over the harness's local range server (46 tests, not part of this directory since a
  snippet PR adds nothing outside it): every kind of region (ints, slices, steps, reversed, empty, past the edge,
  a missing axis) against the volume, with stored and deflated members, a section without a zip and tiles a zip
  does not list, neither of which is requested; z from the highest zip; a tile size of 16 learnt from the tiles;
  that `open_array` asks only for the index and `metadata.json`, and a read only for its section's zip, once; a
  member that is no image, colour, or of another size; a zip without tiles, a folder that is no zip folder, a
  `metadata.json` without sizes; twelve wrong combinations of urls and params; treenodes and synaptic
  connectors against points placed by hand (rounding in z, flooring in y and x, three skeletons on one pixel, an
  id past 2^31, connectors linked as desmosome or not at all left out); treenodes outside the volume listed by
  skeleton with the neuron's name, `drop_skeletons` leaving a skeleton out whole and refusing a skeleton that is
  inside or unknown; a connector outside; a voxel size in x, y, z order; exports without treenodes or synaptic
  links, and files that are no export.
- The harness's own suite (381 tests) passes with the snippet in the tree.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
