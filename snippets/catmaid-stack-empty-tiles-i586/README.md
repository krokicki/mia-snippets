# catmaid-stack-empty-tiles-i586

Reads **one CATMAID image stack** as its stack info document describes it: the tile volume of one of its
mirrors as a raw array, or the project's manual tracings (treenodes, connectors) as a label on the same grid.
Written for the IAV-TNT first-instar larval CNS ssTEM volume on Virtual Fly Brain: 599 sections of 15072 x 23736
pixels at 3.8 x 3.8 x 40 nm, held as 512 x 512 JPEG tiles (one file per tile, section and zoom level, about
1.7 M files), with 40 traced skeletons behind the CATMAID REST API. There is no archive and no chunked store.

It supersedes `catmaid-stack-krokicki-24` and is that snippet in everything (urls, params, arrays, label
semantics, errors) except one rule: **a tile file of no bytes reads as 0** over its tile's area instead of
raising (see "Empty tiles" below). A binding written for the old snippet carries over with the name changed.

Everything about the grid comes from the stack info, `<catmaid>/<project>/stack/<stack>/info`, a small JSON:

```
"dimension": {"x": 23736, "y": 15072, "z": 599},  "resolution": {"x": 3.8, "y": 3.8, "z": 40.0},
"translation": {"x": 0.0, "y": 0.0, "z": 0.0},    "broken_slices": {"289": 1},  "orientation": 0,
"mirrors": [{"image_base": "https://virtualflybrain.org/data/EM/IAV-TNT/", "title": "VFB", "tile_source_type": 1,
             "tile_width": 512, "tile_height": 512, "file_extension": "jpg"}, ...]
```

## Urls

Two, in either order: the **stack info** (the url without a trailing `/`) and a **folder** (with one).

- Without `marks` the folder is the `image_base` of one of the info's mirrors, exactly as the info writes it.
  A url that is not a mirror's, or a missing second url, raises with the mirrors the info offers (image_base,
  title, tile source type, tile size, extension).
- With `marks` the folder is the project's skeleton list, `<catmaid>/<project>/skeletons/`, which answers a JSON
  list of skeleton ids. Every listed skeleton is marked.

No globs: the snippet builds each tile's and each skeleton's url itself.

## The raw array (no `marks`)

- **Axes** `zyx`, shape (`dimension.z`, `dimension.y`, `dimension.x`), `uint8`, voxel size the info's
  `resolution` (nm). Access `chunk`.
- **Tiles.** A tile source of type 1: `<image_base><section>/<row>_<col>_<zoom>.<file_extension>`, one grey 8-bit
  JPEG or PNG per file (told apart by the first bytes). The zoom-0 tile `<row>_<col>` is placed with its top-left
  pixel at (y = row * tile_height, x = col * tile_width). The tile grid is larger than the stack (48 x 48 tiles
  here, of which 30 rows and 47 columns touch it; the rest is padding), so the array is cut to the info's
  dimension and tiles outside it are never requested.
- **`read`** fetches only the tiles its region overlaps, each whole with `io.fetch` (a tile is one small file,
  about 95 kB here; a 256 x 256 crop costs one to four), and keeps the last 64 decoded. Ints, slices, steps and
  negative indices are taken; a stepped or reversed region reads its bounding box.
- **z is the section number**, CATMAID's z index, which is also the folder name and what the tracings count in.
- **Broken sections.** A section the info lists under `broken_slices` (289 here) reads as 0, without a request:
  CATMAID shows no image for it and the mirror has no folder for it. It keeps its plane, so the planes after it
  keep their section numbers; the harness's content filter drops a crop drawn there.
- **Empty tiles.** A zoom-0 tile file that the mirror serves successfully with **no bytes at all** (HTTP 200,
  `Content-Length: 0`) holds no image, and its `tile_height` x `tile_width` area (512 x 512 here, cut to the
  stack at its edge) reads as **0**. A region that straddles such a tile has 0 inside the tile's area and the
  neighbouring tiles' pixels outside it. **Such a block is missing data, not dark tissue**: the image of that
  tile does not exist on the mirror. 0 is what the stack already uses where it has no image: the stack info's
  `placeholder_color` is black (r 0, g 0, b 0), the colour CATMAID draws where a tile does not load, and a
  broken section reads as 0. Nothing is filled in from the coarser zoom levels, which the mirror may hold for
  the same place (upsampling would invent resolution), nor from the neighbouring sections.
  It is a rule, not a list of tiles: any empty tile file of any section reads this way, since the mirror's
  directory indexes give no sizes and the empty tiles cannot be listed without asking for each of the stack's
  about 840,000 zoom-0 tiles. The one known here is `60/10_35_0.jpg` (z 60, y 5120:5632, x 17920:18432).
- **What still raises.** A tile file *with* bytes that is neither a JPEG nor a PNG (an error page, a cut file)
  raises, naming the url, its length and its first bytes: that is a fault of the host or the file, not a gap in
  the data. A tile the mirror does not have at all (the host's 404) in a section that is not broken raises too:
  no such tile has been seen, so reading it as 0 is not evidenced. A truncated transfer is not an empty tile:
  `io` checks each body against the length the server states and asks again.
- **`open_array`** reads the stack info (1.8 kB) and no tile.

## The labels (`marks`)

On the stack's grid: same axes, shape and voxel size, access `chunk`. Every listed skeleton's
`<skeleton list><id>/compact-detail?with_connectors=true` is fetched whole at the first `read` (the API answers
no range request; 40 files, 2.7 MB and about 45 s here, then kept in memory and in the job's cache). `open_array`
reads the stack info and the skeleton list only.

A compact-detail answer is `[nodes, connectors, ...]`; a node is `[id, parent, user, x, y, z, radius, confidence]`
and a connector link `[treenode, connector, relation, x, y, z]`, coordinates in project nm. A point is placed at
voxel `(nm - translation) / resolution`, both from the stack info: the nearest section in z, and in y and x the
pixel the point falls in. A point outside the stack raises, naming it: the tracings are then not on this grid.

- **`marks: nodes`**: the pixel holding a treenode has its **skeleton's id** (`uint32`), every other pixel 0.
  Bind as `instance`. Only the stored nodes are marked: an edge between a node and its parent, which usually lie
  several sections apart, is not drawn and not interpolated onto the sections between.
- **`marks: connectors`**: the pixel holding a connector, CATMAID's synapse point, has **1** (`uint8`). Bind as
  `binary`. A connector linked from several treenodes or skeletons is one point; the relation of a link
  (0 presynaptic, 1 postsynaptic) is not in the label.

0 means "no point here", not background. Where two skeletons' nodes share a pixel, the later in the list is kept.

## Params, and how each is chosen

Neither needs `harness describe`; a wrong value raises with the choices.

- `marks` (optional): `nodes` or `connectors` for a label, absent for the raw volume. It also decides what the
  folder url is, so a tile mirror given with `marks` (or a skeleton list without) raises and says which is wanted.
- `radius` (optional, default 0, only with `marks`): also mark every pixel of the same section whose centre is
  within that many pixels of a point's pixel (a disc; a pixel in reach of several points takes the nearest). Most
  treenodes here state no size (radius -1; a few give one of about 1.8 to 2 um, the cell bodies, which is not
  drawn), so a disc is a drawing aid, not the extent of a neurite or synapse.

## Known limits

- Tile source type 1 only (the others raise, naming the type), XY stacks only (`orientation` 0), grey 8-bit tiles
  only (a colour tile raises at `read`), zoom level 0 only: the coarser levels the mirror holds are not exposed.
- The stack info is trusted for the grid. Here the mirror holds a folder `599`, one more than the info's 599
  sections (0 to 598), and its own `metadata.json` says `volume_sections: 600`; the array ends at 598 as the stack
  does, and no tracing lies beyond.
- The tiles are returned as stored. Here the first pixel row of every tile is nearly a copy of its second (mean
  absolute difference 4 to 5 grey levels, against 13 to 17 between other neighbouring rows, with a step of 23 to
  25 from the tile above), on all four sections looked at: a trace of how the tiles were cut, one row in 512. The
  columns show nothing of the kind.
- A broken section is 0, which a consumer that does not filter on content would take for an image. So is an
  empty tile, and less visibly: the harness's content filter drops a crop that lies wholly in one, but a crop
  that straddles one keeps a black rectangle with a straight edge on the tile border (a multiple of 512 px in y
  or x), and the array has no way to say which pixels are missing. Real tissue is not 0 over such an area (the
  tiles next to the known empty one have 0.1 to 0.2 % of their pixels at 0), so a block of exact zeros that ends
  on tile borders is a gap.
- How many tiles are empty is not known. Asked by HEAD for all 1,410 zoom-0 tiles that touch the stack,
  section 60 has the one empty tile and sections 59 and 61 have none (every other tile is 3,404 B or more,
  median 86 to 91 kB); the other 596 sections were not surveyed.
- The labels are points and sparse: 48,045 node pixels and 3,352 connector pixels in 214 gigavoxels. A label plane
  has 358 M pixels, more than the harness reads whole to find an annotation, so `harness crop` tests only the box
  it drew: in the test run all 40 aimed draws held no point and the four crops were placed at random with empty
  labels.
- The tracings are read through the live API: the label is the project's state when the job first fetches it
  (the answers carry no ETag or Last-Modified).
- A radius is drawn pixel by pixel in Python; it is meant for a few pixels.

## Tested on

`vfb-iav-tnt-larval-cns-sstem-catmaid` (examples/): `https://iav-tnt.catmaid.virtualflybrain.org/4/stack/2/info`,
tiles from `https://virtualflybrain.org/data/EM/IAV-TNT/`.

- **Placement of the tiles.** The row is the first number: of section 300, tiles `30_20`, `40_10` and `10_47` are
  all 0, `29_20` holds an image in its first 224 rows (29 * 512 + 224 = 15072) and `10_46` in its first 184
  columns (46 * 512 + 184 = 23736). A 400 x 400 region over four tiles equals the tiles joined by hand. Across the
  vertical border between two tiles the image runs on (mean absolute step 18.0 grey levels, 17.4 inside the
  tiles); with row and column exchanged the step at both borders is 44.
- **Sections.** Folders 0 to 288 and 290 to 599 exist; 289 answers 404. Planes 0, 288, 290, 300 and 598 hold
  tissue (mean 120 to 143, std 37 to 40); plane 289 reads as 0 with no request; z 599 is an `IndexError`.
- **Tracings.** 40 skeletons (ids 19474647 to 19474686), 48,046 nodes on 48,045 pixels, z 0 to 598 on 598
  sections (none on 289), y 2237 to 10388, x 1431 to 18861; 4,716 connector links naming 3,352 connectors.
- **Frame of the tracings**, on the pixels. A treenode sits inside a neurite, which is lighter than the
  membranes around it. Over 80 nodes drawn at random, the 5 x 5 pixels at the mark are 19.3 +- 2.1 grey levels
  above the 81 x 81 pixels around them as placed (142.2 against 123.0), and -0.5 +- 3.7 moved 60 px in y and x,
  -1.9 +- 2.9 transposed, -0.6 +- 2.7 mirrored in x, -0.8 +- 2.8 mirrored in y. Fifteen sections away at the
  same y and x they are still 6.5 +- 3.2 above, as neurites run on through the sections, so this test does not
  settle z; the values do: every node and connector z is a whole multiple of 40 nm, the nodes' from 0 to
  23920 nm, which is sections 0 to 598 of the stack's 599. Drawn on the raw, a node of skeleton 19474654
  (z 252, y 6594, x 14102) lies in the middle of a neurite profile, and a connector (z 248, y 6298, x 13510) in
  a vesicle-filled profile beside two dark densities.
- **Connectors** have no such signature (9.0 +- 2.5 as placed against 5.7 +- 4.0 moved 60 px, over 50
  connectors; -1.0 to 1.8 transposed or mirrored), so their frame rests on the nodes': they go through the same
  transform, and a connector lies a median 253 nm in the plane (90 % within 475 nm) and a median 0 sections
  (90 % within 3) from the treenode its link names. Of the 4,716 links 1,403 are presynaptic and 3,313
  postsynaptic.
- **The empty tile** (this snippet's own tests, 2026-12-15). `https://virtualflybrain.org/data/EM/IAV-TNT/60/10_35_0.jpg`
  answers 200 with `Content-Length: 0`, ETag `"607138dd-0"`, last modified 2021-04-10: stored empty on the mirror,
  not cut short in transfer. Its neighbour `60/10_34_0.jpg` is a 512 x 512 grey JPEG of 82,621 B. Through the
  loader and the job's `io`, in this order: z 60, y 5120:5632, x 17408:17920 (tile `10_34`) equals that JPEG
  decoded (mean 126.8); z 60, y 5120:5632, x 17920:18432 (tile `10_35`) is a 512 x 512 `uint8` block of zeros,
  where `catmaid-stack-krokicki-24` raises `neither a JPEG nor a PNG (it starts b'')`; the straddling read z 60,
  y 5000:5300, x 17800:18100 equals the three neighbouring tiles `9_34`, `9_35`, `10_34` decoded by hand outside
  the empty tile's area (means 102, 112, 103; 99.8 % of the pixels nonzero) and is 0 inside it (rows 120 on,
  columns 120 on); the same region stepped and reversed agrees. At the same y and x, sections 59 and 61 hold
  an image (means 124.6 and 126.7), so the gap is one tile of one section.
- **Harness** (2026-12-15). `smoke` ok from an empty cache (3.07 MB; warnings only: the record gives the label
  dtype `unknown`). `crop --n 4` made 4 crops (0.63 MB; one draw dropped by the content filter, all 40 aimed
  draws held no point), `verify` reports only `crop.json has no licence` (the issue's Record block has no licence
  field). Smoke reads plane 0 and so does not reach the empty tile; the reads above do.
- **Synthetic stacks** over the harness's local range server (22 tests, not part of this directory since a
  snippet PR adds nothing outside it): an empty tile file among PNG and among JPEG tiles reads as 0 and every
  region around and across it equals the volume with that block zeroed (ints, slices, steps, reversed, empty,
  past the edge); several empty tiles in one read and one at the stack's edge, with unpadded edge tiles; an
  empty tile is asked for once however often it is read; bodies of 1 to 28 bytes that are no image raise with
  the url and the length; a tile the mirror lacks raises its 404; a transfer cut short is asked again and reads
  as the image; a broken section reads as 0 without a request; treenodes and connectors against points placed
  by hand with a translation; and, against `catmaid-stack-krokicki-24` loaded beside it, the same arrays for the
  raw, both `marks` and `radius` on every region, and the same message for each of eight wrong params or urls.

The placement, section, tracing and frame measurements above were made for `catmaid-stack-krokicki-24` and were
not repeated: this snippet places tiles and points with the same code, which the comparison against it confirms
on synthetic stacks.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
