# catmaid-tiles-skeletons-krokicki-23

Reads **one CATMAID image stack** from the stack's own description, the JSON that
`<catmaid>/<project id>/stack/<stack id>/info` returns, as one of three arrays on the same `zyx` grid:

| `layer` | role | what a voxel holds | urls |
|---|---|---|---|
| `tiles` (default) | raw | the stack's pixels, `uint8` | the stack info + the tile mirror's `image_base` |
| `skeletons` | label | the skeleton id of a treenode placed there, else 0 (`uint32`) | the stack info + skeleton urls |
| `connectors` | label | the connector id of a synapse connector placed there, else 0 (`uint32`) | the stack info + skeleton urls |

Written for the IAV-Robo L1 larval CNS ssTEM volume on Virtual Fly Brain: a JPEG tile pyramid with one file per
512 x 512 tile, and 43 manually traced skeletons with their synapses behind the CATMAID REST API. No file holds
the volume or a mask; `image-tiles-glob-krokicki-9` reads the tiles of a section as one z plane each.

## The grid

From the stack info alone, for every layer: shape (`dimension.z`, `dimension.y`, `dimension.x`), voxel size
`resolution` (nm), plane z = section z. Access `chunk`: a region costs only what it overlaps, so the harness
never takes a whole plane (288 M pixels here). Only XY stacks (`orientation` 0); another orientation raises.

## Urls

In any order; they are told apart by their paths.

- **The stack info**, exactly one, told by its path `.../stack/<stack id>/info`:
  `https://iav-robo.catmaid.virtualflybrain.org/2/stack/1/info`.
- **The tile mirror**, for `layer: tiles` only and exactly one: the `image_base` of one of the mirrors the stack
  info names, as the info writes it (with or without the closing `/`):
  `https://virtualflybrain.org/data/EM/IAV-Robo/`. It says which mirror is read, and it puts the tiles' host
  into the binding: the tiles are not on the API's host, and a binding that had the stack info alone (this
  snippet's first version took the mirror from it) had its crop job refused `virtualflybrain.org` at the first
  tile read. Without it, with two, or with a url that is no mirror's `image_base`, the error lists every mirror
  the stack offers (title, id, base, type, extension, tile size). A label layer given one raises.
- **Skeleton urls**, for the two label layers only, one or more of
  - a project's skeleton list `<catmaid>/<project id>/skeletons/` (a JSON list of ids): every skeleton in it is
    read from `<list url><id>/compact-detail?with_connectors=true`;
  - one skeleton's `<catmaid>/<project id>/skeletons/<id>/compact-detail?with_connectors=true`.

The tile files themselves are not urls of the binding (2,304 a section): they are
`<image_base><section>/<row>_<col>_0.<ext>`, under the mirror url. Nothing else is read from that url but its
directory index, once.

## `layer: tiles`

- **Which files.** The mirror is the one whose `image_base` is the binding's mirror url; its `file_extension`,
  `tile_width` and `tile_height` in the stack info give
  `<image_base><section>/<row>_<col>_0.<ext>` (CATMAID tile source type 1; another type or a non-JPEG extension
  raises with the stack's mirrors). Tile (row, col) covers rows `row * tile_height ...` and columns
  `col * tile_width ...` of its section's plane. Only zoom level 0 is read.
- **Only the stack's extent.** The plane is cut to `dimension`: the VFB mirror stores 48 x 48 tiles a section
  (24,576 px square) where the stack is 13,744 x 20,992, and its last tile row runs 80 px past the stack. The
  tiles beyond are black.
- **Only what a region overlaps.** A read fetches the tiles under its box (one for most 256 px crops, at most
  four), four at a time, each whole (3 to 90 kB) and decoded once; the last 64 decoded tiles are kept. A tile
  must decode to grey `uint8` of the stated size, anything else raises.
- **Sections without tiles are black planes.** At its first read the snippet lists the mirror's directory once
  (`io.list(image_base)`); a section that has no folder there reads as 0 without a request, as CATMAID shows a
  missing tile in the stack's placeholder colour (black here). The VFB mirror has 814 folders for the 825
  sections: 695-700 and 705-709 are absent, and its own `metadata.json` lists them as `missing_layers`. The
  harness's content filter rejects a crop of a constant plane. A tile missing from a section that *has* a folder
  raises (the mirror's 404), so a mirror that lacks tiles is not read as a black volume.
- **Broken sections.** The stack info lists sections 99, 349, 350 and 351 under `broken_slices`, which makes
  CATMAID's viewer step over them. Their folders are complete and hold ordinary, aligned EM (see Tested on), so
  by default they are planes like any other. `broken_sections: drop` leaves them out.

## `layer: skeletons` and `layer: connectors`

A compact-detail document is `[nodes, connectors, tags, ...]`, nodes `[id, parent, user, x, y, z, radius,
confidence]` and connector links `[treenode, connector, relation, x, y, z]`, coordinates in project nm.

- **Where.** Voxel = (coordinate - `translation`) / `resolution` of the stack info: row and column rounded down
  (pixel i spans [i, i + 1), as CATMAID draws the stack), z to the nearest section (z is always a whole section
  here). A coordinate outside the stack raises, naming the node; nothing is dropped unseen.
- **Skeletons.** Each treenode marks its one pixel with its skeleton's id (taken from the url; here 19477011 to
  19477053). The file holds points along the neurite's centre line, not its outline: 0 is "no node here", not
  background, and most pixels of a traced neurite are 0. Bind as `instance`.
- **Connectors.** Each connector that a link of relation 0 (presynaptic) or 1 (postsynaptic) names marks its
  one pixel with its connector id, once however many of the skeletons link to it. A link of another relation
  (2 gap junction, -1 other) raises with the counts: it is no synapse, and this dataset has none. Only connectors
  linked to the skeletons given are known to these documents. Bind as `instance` (each synapse its own id) or
  `binary`; `semantic` fails in the harness, the ids exceed 65,535.
- Two marks in one pixel: the lower id is kept (none here).
- The documents are read at open (43 documents, 4.1 MB here) and kept in memory; a read after that costs nothing.

## Params, and how each is chosen

None needs `harness describe`: a missing or unfitting value raises an error that lists what the stack offers.

- `layer`: `tiles` for the raw, `skeletons` / `connectors` for labels. A wrong value lists the three.
- The tile mirror is a url, not a param (see Urls): open the tiles layer with the stack info alone and the
  error lists the stack's mirrors, the default (lowest `position`; `VFB` here) first. Take the first whose host
  the job may reach; this stack's second, `neurocean.janelia.org/ssd-3-tiles/IAV-Robo/`, is on a host the job
  was not granted.
- `broken_sections`: `keep` (default) or `drop`. `drop` leaves the sections of `broken_slices` out of z for
  tiles and labels alike (marks in them are left out), so the array has fewer planes and plane z is no longer
  section z; give a raw and its labels the same value. Any other value raises with the sections listed. It does
  not touch sections that merely lack tiles.
- `radius` (labels, default 0): also mark every pixel whose centre is within that many pixels of a mark (a
  disc, on the mark's plane only; a pixel in reach of several marks takes the nearest, the lowest id when equally
  near). The documents state no outline (treenode radius is -1 on 68,610 of 68,631 nodes), so a disc is a
  drawing aid, e.g. to see the marks in a preview.
- `virtual_nodes` (skeletons, default false): also mark where a parent-child edge crosses each section between
  its two nodes, on the straight line between them. CATMAID shows a skeleton there the same way (its virtual
  nodes). 37,563 of the 68,588 edges here pass over at least one section, so this doubles the marks (137,441).
  The positions are interpolated, not placed by an annotator.

## Known limits

- Tile source type 1 with grey JPEG tiles, zoom level 0, XY orientation. Other CATMAID tile sources, colour
  tiles and the coarser zoom levels are not read.
- The mirror must serve a directory index for `image_base` (the VFB mirror does); without one the first read
  raises.
- The labels are sparse points: about 83 node pixels and 5 connector pixels a section, on 288 M pixels. The
  harness looks for an annotation only inside the box it drew when a plane has more than 2^28 pixels, so most
  crops of this dataset carry empty label images (in one test run one crop of four was placed on a node, in
  another none of eight).
- The API sends no ETag or Last-Modified, so a cached skeleton document is recognised by its url and size only.
- A whole plane is 1,107 tiles; nothing in the harness asks for one.

## Tested on

`vfb-iav-robo-larval-cns-sstem-catmaid` (examples/): stack 1 of project 2, 825 x 13,744 x 20,992 at
40 x 3.8 x 3.8 nm, translation 0; 43 skeletons, 68,631 treenodes, 5,579 connector links to 3,920 connectors
(1,577 presynaptic, 4,002 postsynaptic links).

- **Tiles.** The record's sample tile `400/10_20_0.jpg`, a box across four tiles, a run of three sections with
  a reversed stepped row range, and the stack's last 144 rows and 192 columns are identical to tiles decoded
  apart from the snippet. Folders 0, 98, 99, 349, 350, 351, 400 and 824 each list 2,304 zoom-0 tiles; at zoom 4
  the picture ends at the stack's 13,744 x 20,992 in every one of 13 sections looked at, with black corners
  inside it (1 to 9 % of the plane).
- **Broken sections.** At zoom 4, sections 99 and 349-351 show the same tissue outline as their neighbours and
  correlate with them as neighbours do with each other (0.27 to 0.47 against 0.30 to 0.34); tile 10_20 of each
  is as sharp as its neighbours' (gradient rms 22.7 to 23.6 against 18.9 to 23.4). The skeletons have 55, 87,
  99 and 103 nodes in them.
- **Absent sections.** 695-700 and 705-709 have no folder on the mirror and no treenode or connector in any
  skeleton; they read as black planes.
- **Marks.** On six whole planes (0, 99, 189, 349, 400, 824) both label layers are identical to a placement
  made apart from the snippet from the 43 documents (505 node and 32 connector pixels).
- **Frame.** On sections 100 and 400 the mean EM value in a 9 x 9 box at the 234 nodes is 158 (3 % of them
  below 110, the membranes' grey), against 138 to 146 (12 to 20 % below 110) for the same nodes moved 40 px
  either way in x or y, mirrored in x, mirrored in y, or transposed: the nodes lie in the pale interior of the
  profiles, so x is the column, y the row, with no flip. The 220 virtual nodes of those sections measure the
  same (156, 3 %). Drawn on section 388, nodes sit inside profiles and connectors at dense membrane contacts.
- **Harness.** `smoke` ok from an empty cache, 4.3 MB (warnings only: the record gives the labels no dtype).
  With `MIA_HARNESS_ALLOWED_HOSTS` set to just the hosts of the example binding's urls
  (`iav-robo.catmaid.virtualflybrain.org`, `virtualflybrain.org`), `crop --n 8` made 8 crops (1.4 MB more);
  `preview` drew them; `verify` reports only `crop.json has no licence` (the issue's Record block has no
  licence field). All 8 were placed as drawn, with empty label images: 80 boxes tried for a node held none
  (see Known limits). An earlier run of 4 had one crop on a node.
- **Synthetic files** over a stand-in `io` (tests not part of this directory since a snippet PR adds nothing
  outside it): any region against the whole array for all three layers (ints, slices, steps, reversed, empty,
  negative), only the overlapped tiles fetched and none at open, the mirror named by its url (either mirror, any
  url order, with and without the closing `/`; none, two, a url that is no mirror's, one given to a label
  layer), a section without a folder, a missing tile, non-JPEG, colour and wrong-size tiles, translation and
  anisotropic resolution, list and single-document urls, connector shared by two skeletons, ids past 2^32
  (`uint64`), `radius` (nearest mark, lowest id on a tie, cut at the plane's edge), `virtual_nodes`,
  `broken_sections`, and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
