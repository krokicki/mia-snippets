# obj-surface-mrc-grid-krokicki-140

A label only. Draws a triangle surface kept as a **Wavefront OBJ** file onto the grid of the **MRC/REC volume**
it was modelled on, as a `zyx` `uint8` mask: 1 in every voxel a face passes through, 0 elsewhere, and with
`fill: true` also 1 in every voxel whose centre the faces enclose. Written for a MemBrain-seg membrane mesh
deposited beside its cryo-ET tomogram (Zenodo 10837519):

```
TS_004_dose-filt_lp50_bin8.rec                  MRC mode 1, 480 x 464 x 112, 12.256 A a voxel
TS_004_dose-filt_lp50_bin8_membrain_model.obj   4,812 `v x y z` lines, then 9,617 `f a b c` lines, CRLF
```

```
v 252.09282752624134 240.81054956996903 52.13681226599614
f 4 2 1
```

## Urls

Two, told apart by what they hold, so in either order; plain urls or zip members, no globs:

- **the OBJ**: text (no zero byte in its first 1024 bytes). Read whole at open (446 kB here).
- **the MRC volume**: binary. Only its 1024-byte header is read, as `mrc-http-3` reads it (`nx ny nz`, mode 0, 1,
  2, 6 or 12, `mapc mapr maps` 1 2 3, either byte order), for the shape and the voxel size (cell / m). The label
  has the shape `mrc-http-3` gives the same file. No voxel of it is read.

The error of a wrong set says how each url was read.

## The mapping

```
column, row, section = x, y, z of a `v` line;   voxel i of an axis spans [i - 0.5, i + 0.5]
```

A vertex coordinate is an index into the volume as stored, a voxel's centre at the whole number. The MRC header's
origin and start fields are **not** applied, nothing is scaled and no axis is flipped; no param changes this.
Neither file states it (an OBJ has no units and names no volume). It was measured on the tested dataset (below),
and every open checks the one thing it can: **a face that reaches outside the grid refuses the file**, which is
what a mesh in nm or Å, with an origin added, or of another volume usually gives. A mesh in other units that
happens to fit inside the grid is not caught: lay the label over the raw before trusting a new dataset.

## What is marked

- **The faces.** A voxel is 1 when a triangle touches its closed cube. Every triangle is tested against every
  voxel of its bounding box with the separating-axis test of a triangle and a box, so the result does not depend
  on a sampling step and no voxel is missed, however large the triangle: on the tested mesh (edges of 1.9 voxels
  on average) sampling the triangles every 0.5 voxel finds 18,635 of the 20,673 voxels, every 0.1 voxel 20,163.
  A triangle lying exactly on the face between two voxels marks both. A triangle without area is drawn as the
  segment or the point it is.
- **`fill: true`: the enclosed voxels as well.** A voxel is enclosed when a straight line from its centre crosses
  the triangles an odd number of times. Lines along x, y and z are each counted and two of the three decide, so
  a flaw of the surface (a hole, a face too many) changes a few voxels beside it instead of drawing a streak
  along one axis. The winding of the faces is not used. A cavity inside a closed shell is outside the surface and
  stays 0, and an open sheet encloses nothing.

## The OBJ lines

- `v x y z`: a vertex; further numbers on the line (a weight, a colour) are ignored. Three finite numbers or the
  file is refused.
- `f a b c ...`: a face of vertex numbers, counted from 1, or negative and counted back from the last vertex
  given so far. `a/t`, `a/t/n` and `a//n` are read for `a`. A face of more than three corners is cut into the
  triangles (first, k, k + 1).
- `vn vt vp g o s usemtl mtllib` and `#` comments (also after a statement) are passed over; groups and objects
  are not told apart, every face is drawn as 1. A `\` at the end of a line continues the statement.
- Any other statement (`l`, `p`, free-form curves and surfaces) refuses the file: it would be geometry that is
  not drawn.
- CRLF line ends and a BOM are accepted. A vertex that no face uses is not drawn and may lie anywhere.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, `uint8`, values 0 and 1. Access `plane`: the OBJ is
  read at open and a plane costs no bytes.
- `read` tests the triangles whose bounding box reaches the region it is asked for (with `fill`, those that
  cross the lines through it) and keeps nothing between reads: one section of the tested mesh takes 0.02 s, the
  whole volume 0.3 s (0.5 s with `fill`).
- **Voxel size**: that of the MRC header (1.2256 nm here), `None` when its cell is 0.
- 0 means "no face here", not "no membrane": a mesh covers what was segmented.

## The param, and how it is chosen

`fill` is `true` or `false` and has to be given. It needs no `harness describe`: opened without it, the snippet
refuses with an error that says what the surface is, for the tested file

```
... has 9617 triangles with 14426 edges, of which 6 belong to one triangle only (an open border) and 5 to more
than two; area 14141 voxel faces, and the signed volumes of the triangles add up to 27782 voxels, so a closed
surface here would bound a layer about 3.9 voxels thick
```

- **`false`** when the surface is itself the structure: a sheet along the middle of a membrane, whether open
  (many border edges) or closed around a compartment (the layer it would bound is as thick as the compartment).
  Filling such a surface would label the compartment as membrane.
- **`true`** when the surface is the outline of the structure, as the mesh made from a segmentation is: (almost)
  no border edges, and a bounded layer a few voxels thick, the thickness of the structure itself. Here that is
  3.9 voxels = 4.8 nm, a lipid bilayer, so the faces run along the two sides of the membrane and the membrane is
  what they enclose. With `false` such a mesh gives two lines with the membrane's middle left 0.

## Refused, at open

Each error names the file and, where there is one, the line.

- **A face outside the grid** (a corner below -0.5 or above n - 0.5): the error gives the grid, how many
  triangles reach outside, the line of the first, and the range the faces span.
- Urls that are not one text file and one binary file; a binary file whose header is not an MRC this snippet
  reads (dimensions, mode, axis order 1 2 3).
- An OBJ without `v` or without `f` lines (a point cloud; the error counts what it has), a malformed `v` or `f`
  line, a face of fewer than three corners, a vertex number that does not exist, a statement that is not read, a
  file that is not UTF-8 text or is over 256 MiB.
- `fill` missing or not a boolean.

## Known limits

- **One mapping**: voxel indices of the volume as stored. Meshes in nm or Å, with the MRC origin applied, or
  with an axis flipped need another snippet.
- **One class.** Every face is 1; OBJ groups, objects and materials are not separate labels.
- **`fill` trusts the surface to be closed.** A hole lets the count of crossings go wrong on the lines through
  it; the vote of three directions repairs single flaws (below), not a surface that is open over a wide area.
- The crossing test is done per voxel centre and per triangle of the bounding box, 2^18 pairs at a time; a mesh
  of very large triangles on a very large grid is slow to read whole (the time grows with the volume of each
  triangle's bounding box), a section or a crop of it is not.
- The mask is as thick as the mesh makes it: one voxel along a sheet, the segmented thickness with `fill`. It
  is not widened or thinned.

## Tested on

`examples/zenodo-10837519-sars-cov-2-virion-membrane-seg.yaml`: the tomogram as raw (`mrc-http-3`, zyx
112 x 464 x 480 int16) and the mesh as its label, `fill: true`. Both files were fetched once through `io`; each
figure compares what this snippet paints with the tomogram (volume mean 7190; membranes are dark).

- **The frame.** The deposit does not say whether the coordinates are voxels or nm, nor which way y runs. Raw
  intensity on the voxels the faces pass through (`fill: false`), against a shell 3 to 6 voxels away from them:

  | read as | voxels | on the mask | shell | difference (in sd of the shell) |
  |---|---|---|---|---|
  | **voxel indices, y as stored (this snippet)** | 20,673 | **5216** | 7234 | **-2018 (-0.86)** |
  | voxel indices, y flipped | 20,673 | 6893 | 6876 | +17 (+0.01) |
  | nm (divided by 1.2256), y as stored | 13,724 | 6660 | 7028 | -368 (-0.15) |
  | nm, y flipped | 13,724 | 6945 | 7028 | -84 (-0.04) |
  | x flipped / z flipped / x and y swapped | 20,673 | 7078 / 6169 / 7057 | | +100 / -785 / -53 |
  | shifted by the header origin (-8.1, +7.9 voxels in x, y) / by its negative | | 6745 / 6699 | | +59 / -50 |
  | shifted 4 voxels in x, y (either way) | | 6260 to 6473 | | -416 to -724 |

  The origin's z (-62.7 voxels) would put the mesh outside the 112 sections either way. Laid over the tomogram,
  the mask follows the outline of one virion on every section it has (32 to 74; rows 206 to 282, columns 252 to
  332), a ring in the xy plane at z 53.
- **Centres at whole numbers.** Shifting the mesh weakens the contrast in every direction: -2018 as it is,
  -1837 and -1894 at +0.5 and -0.5 voxel on all axes (the first is what "voxel i spans [i, i + 1]" would be),
  -1646 to -1967 at one voxel on one axis, -917 to -1785 at two. With the raw interpolated at 200,000 points
  spread over the faces, the translation of lowest intensity is (0.03, -0.08, -0.12) voxels.
- **What the mesh is.** Not an open sheet through the membrane, which the issue expected: 14,415 of its 14,426
  edges join exactly two triangles (the 6 border edges and the 5 edges of three triangles lie in one spot, x 309
  to 317, y 268 to 277, z 60 to 65, and give the odd face count), the triangles are wound one way across 14,364
  of them, and the surface bounds 27,782 voxels under an area of 14,141: a layer 3.9 voxels = 4.8 nm thick. It
  is the closed outline of the segmented membrane, with gaps where the segmentation has them.
- **Faces and fill.**

  | | voxels | mean of the raw | shell 3 to 6 voxels away |
  |---|---|---|---|
  | `fill: false`, the faces | 20,673 | 5216 | 7234 |
  | the voxels `fill: true` adds | 16,782 | **4633** | 7564 |
  | `fill: true`, both | 37,455 | 4955 | 7237 (-2282, -0.98 sd) |

  The enclosed voxels are the darkest: the membrane's middle. The virion's interior is not filled. An
  independent fill (every voxel that no face-to-face path through unmarked voxels joins to the outside of the
  mesh's box; right here because the gaps open the virion's interior to the outside) gives the same mask but for
  one voxel. Lines along one axis alone disagree with it in 126 (z), 608 (x) and 784 (y) voxels, streaks from the
  spot of flawed edges; the vote of the three leaves the one.
- **Harness.** `smoke` ok from an empty cache, 1,494,540 bytes fetched (one 1 MiB block of the .rec, which holds the
  header the label reads too, and the 445,964 bytes of the OBJ); the one warning is the label dtype, which the
  record gives as float64 (the OBJ's vertex table). `crop --n 4` made 4 crops with each of two seeds, no errors
  (5,688,844 bytes fetched each); crops placed on the annotation (sections 41, 48, 50 and 62) carry the label,
  drawn on the membrane of the virion in the preview (section 62, box y 75 x 212). `verify` reports only
  `crop.json has no licence` for each crop: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (25 tests, not part of this directory since a
  snippet PR adds nothing outside it): random triangles of every size and direction against an independent test
  (each triangle cut by the six faces of each voxel's cube), a triangle spanning the grid, a triangle without
  area and a point on a corner of the cubes; x, y, z as column, row, section and the half-voxel border; a filled
  box with a cavity against the centres inside it, either winding, an open sheet, a spare face inside and a
  missing face; any region (ints, negative ints, numpy ints, slices, steps, reversed, empty, out of range)
  against the same part of the whole array, with and without `fill`; the urls in either order, deflated zip
  members, a server without Range; a big-endian header, the voxel size and a header without one; OBJ dialects
  (CRLF, BOM, comments, `a/t/n`, negative numbers, a quad, a continued line, `vn vt g o s usemtl mtllib`); and
  every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
