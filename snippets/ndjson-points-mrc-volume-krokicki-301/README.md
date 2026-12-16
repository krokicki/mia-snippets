# ndjson-points-mrc-volume-krokicki-301

A label only. Reads the points of one **CryoET Data Portal points file** and marks them on the grid of the **MRC
tomogram** they were placed on, as a `zyx` instance label of the tomogram's shape. It is
`ndjson-points-mrc-volume-krokicki-35` with one thing more: a file in which a few points lie just outside the
tomogram can be read, with those points left out (`outside: drop`). A file whose points are all on the grid is
the same label, voxel for voxel, from both snippets.

Written for deposition 10337 (NPC1-deficient HEK293T cells, portal dataset 10456), whose annotated run has

```
10456/25jul29a_Position_3/Reconstructions/VoxelSpacing14.985/
  Tomograms/100/25jul29a_Position_3.mrc     filtered,  float32, zyx 394 x 1011 x 1011, 1.4985 nm
  Tomograms/101/25jul29a_Position_3.mrc     denoised,  the same grid
  Annotations/103/cytosolic_ribosome-1.0_orientedpoint.ndjson    2300 points, all on the grid
  Annotations/104/microtubule-1.0_orientedpoint.ndjson           2366 points, 2 of them before x = 0
```

and whose points files are one JSON object per line:

```
{"type": "orientedPoint", "location": {"x": -3.2358162033759443, "y": 858.7679024517322, "z": 159.55840518659312}, "xyz_rotation_matrix": [[-0.3158, 0.8120, 0.4908], [1.1e-16, 0.5173, -0.8558], [-0.9488, -0.2702, ...]]}
```

A points file holds positions, not voxels: it says where a particle was picked, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram of the same run and voxel spacing, normally the URL of the raw the label pairs
with. Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range request of
`io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The
points file is read whole at open (761,566 B and 784,434 B here). The raw is bound with `mrc-http-3`.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when the file has 65,536 points or more). Access `plane`: a plane costs no bytes once the file is
  open, so the harness can search a whole plane for a point. `read` paints the region it is asked for and keeps
  nothing.
- **Values.** 0 for background; point `k` holds `k`, its 1-based number among the file's points (blank lines are
  not counted; the tested files have none, so `k` is the line number). Ids restart in every file. A point that
  is dropped keeps its number to itself: the others are not renumbered, so that id does not occur. Background
  means "no picked centre here": every voxel of a ribosome but one is background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it; `None` when the header's
  cell is 0. The points file states none.
- **Which lines.** Objects whose `type` is `orientedPoint` or `point`. `xyz_rotation_matrix` is not read.
- **What was left out** is on the array: `n_points` (the points of the file), `n_outside`, and `outside`, a
  tuple of `(line, x, y, z)` for each point dropped. The harness does not report these; a binding's author gets
  the same list from the error the default raises.

## Where a point goes

| voxel index | from | |
|---|---|---|
| plane `z` | `floor(location.z + 0.5)` | the nearest section |
| row `y` | `floor(location.y)` | **counted from the first row the MRC stores**, i.e. row `y` of the array `mrc-http-3` returns; no flip |
| column `x` | `floor(location.x)` | |

This is the rule of `ndjson-points-mrc-volume-krokicki-35`, kept unchanged so that the two snippets agree. The
frame (no flip, no swap) was checked on this run, below. The half voxel was not: see the first known limit.

## Points outside the tomogram

A program that traces a filament or refines a particle writes positions as numbers, and a pick at the edge of
the tomogram can come out a few voxels beyond a face. Here the microtubule file starts with a filament traced as
a straight line of points 4.4 voxels apart, and its first two points are before the `x = 0` face:

```
line 1   x -3.24   y 858.77   z 159.56      voxel column -4
line 2   x -1.08   y 855.01   z 158.84      voxel column -2
line 3   x  1.08   y 851.24   z 158.16      column 1, on the grid, as are the other 2363
```

A point is **outside** when its voxel, by the table above, is not on the grid: `z` index outside `0..nz-1`, `y`
outside `0..ny-1` or `x` outside `0..nx-1`. So `x = -0.01` is outside (column -1) and `z = -0.4` is not (plane 0).

- `outside: refuse`, the default: the file is not opened. The error says how many points are outside, how many
  voxels beyond a face at most, and lists each (the first 20) with its line, its location and how far off which
  face, e.g. `2 of its 2366 points lie outside the 1011 x 1011 x 394 voxels (x, y, z) of <tomogram>, at most 4
  voxels beyond a face: line 1 (x -3.23582, y 858.768, z 159.558: 4 before x 0); line 2 (x -1.07848, y 855.006,
  z 158.84: 2 before x 0)`, and names the param and its values.
- `outside: drop`: those points are left out; the label is the one the file would give without their lines,
  under the ids the points have in the whole file. They are left out whatever the `radius`: no part of a
  dropped point's ball is drawn.

Nothing is clamped: a point moved onto the face would mark a voxel where nothing was picked.

A file with **no** point on the grid is refused under either value: that is another tomogram's voxels, not an
edge.

## Params, and how each is chosen

No param is needed to read a file whose points are on the grid, and none needs `harness describe`.

- `outside` (optional, `refuse` or `drop`, default `refuse`). Left out first; if the file has points outside,
  the error lists them. Choose `drop` when the tomogram bound is the one of the points' run and voxel spacing
  (the same `<run>/Reconstructions/VoxelSpacing<v>/` folder) and the error shows a few points a few voxels
  beyond a face (here 2 of 2366, at most 4 voxels). Many points outside, or points far outside, say the points
  are in voxels of another tomogram (another run, another voxel spacing): bind that tomogram instead; `drop`
  would then hide the mistake. The binding's reason gives the count. Any other value raises with the two
  choices.
- `radius` (optional, voxels, default 0). 0: a point is its one voxel. `r > 0`: every voxel whose distance to a
  point's voxel is `<= r` holds that point's id, a ball `2r + 1` voxels across cut at the volume's faces; a voxel
  in reach of several points takes the nearest, the lower id of two equally near. The file gives a position and
  an orientation but **no size**, so a ball is the binding's choice of a mark that can be seen or trained on,
  not the particle's extent; it is chosen by a person or from the record, not from the file. It is measured in
  voxels, so it is round only where the voxels are cubic (they are here). A value that is not a whole number
  `>= 0` raises.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- points outside the tomogram under `outside: refuse`, and a file with no point on the grid (above);
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- a line of another `type` (the portal's `instancePoint`, a segmentation mask's metadata, ...): the error lists
  the types the file has with their line counts;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); a points file over 256 MiB.

## Binding it

One label per points file and raw: `urls` the ndjson and the tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each point its own id; the binding schema has no points type). Where a run has
several tomograms on one grid (here filtered and denoised) the same points file is bound once for each. With
`radius` 0 a 256 x 256 crop holds a few marked voxels at most and many hold none.

## Known limits

- **One voxel of uncertainty, in every axis.** Whether a location counts from a voxel's corner or its centre is
  stated by neither the file nor the portal. The rule above was argued in `krokicki-35` from six points picked
  in IMOD, whose `z` values were whole numbers. These files do not show that: the fractions of `z` are spread
  like those of `x` and `y` (within 0.02 of a whole number: 91, 94 and 96 of the 2300 ribosome values in z, y
  and x; 112, 103 and 104 of the 2366 microtubule values; 4 % is what evenly spread fractions give). So the
  nearest section in `z` beside the floor in `x` and `y` is a convention kept for agreement with `krokicki-35`,
  not something measured here, and a point may be marked one voxel (1.5 nm) off in any axis. The mean density
  around the 1014 ribosome points of a 100-plane slab does not settle it: its centre lies between 0.1 and 1.1
  voxels from the points, differently in each axis. A ribosome is about 17 voxels across.
- A dropped point is gone at every radius: up to `radius` voxels at the face its ball would have reached stay 0.
- Two points in one voxel: the lower id keeps it and the other is not in the label. Not seen in the tested
  files (2300 and 2364 distinct voxels).
- Only positions. The orientation matrices are dropped, and so is `instance_id` of an `instancePoint` file,
  which is refused: its ids are not line numbers. A filament is not one instance here: each of its points has
  its own id, because the file does not say which points make a filament.
- Only an MRC gives the grid. The portal's OME-Zarr copy of the tomogram, or a tomogram at another voxel
  spacing than the points', needs another snippet.
- `point` lines were read on synthetic files only; no portal file of that type was tested.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of picks a tomogram has, slow for millions.

## Tested on

`examples/czcdp-10337-npc1-hek293t-cryoet-annotations.yaml`: run `25jul29a_Position_3`, both tomograms
(`mrc-http-3`), the three masks (`mrc-http-3`) and the two points files, each label bound once for each
tomogram. The record names URLs for this run only; the three other runs have no annotations.

- **Ribosomes**, no params: 2300 points, none outside, 2300 marked voxels, ids 1..2300; the whole array equals
  the one `ndjson-points-mrc-volume-krokicki-35` gives.
- **Microtubules.** Without params the error quoted above. With `outside: drop`: `n_points` 2366, `n_outside`
  2 (lines 1 and 2), 2364 marked voxels on 226 of the 394 planes, ids 3..2366, ids 1 and 2 absent; the whole
  array, and a region at the face where the two were dropped, equal a painting made separately from the JSON.
- **Frame.** On planes 140..239 of the denoised tomogram, the mean of the 3 x 3 x 3 voxels at each point's
  voxel, as a distance from the slab's mean in units of its standard deviation, with the points read as above
  and in four other frames:

  | frame | ribosomes (1261 points in the slab) | microtubules (1123) |
  |---|---|---|
  | as read (z, y, x) | **-0.63** | **+0.23** |
  | y mirrored | +0.02 | +0.01 |
  | x mirrored | -0.02 | -0.05 |
  | z mirrored | -0.12 | +0.04 |
  | x and y swapped | +0.02 | +0.02 |
  | 3000 random voxels | 0.00 | +0.01 |

  Dense matter is dark in this tomogram. As read, the ribosome points sit on dark particles (the mean density rises
  back to the slab's mean 11 voxels out) and the microtubule points in the lighter lumen, with the wall as a
  darker ring 6 to 9 voxels out (-0.04 to -0.12). In every other frame the points sit on nothing.
- **Harness.** `smoke` ok, 6,788,880 bytes fetched (the headers and one patch of each MRC, and the two points
  files): 2 raws and 10 labels, all 394 x 1011 x 1011; the warnings are the points labels' dtype (the record
  gives the ndjson as float64 coordinates, the ids are uint16). `crop --n 4` with three seeds made 4 crops
  each, half of them placed on an annotation, with the masks and the two points labels (16-bit, the ids at
  their voxels: e.g. microtubule ids 85, 1543, 1544, 1562, 1563 and ribosome id 410 in one crop); `verify`
  reports only `crop.json has no licence` (the issue's Record block has no licence field); `preview` drew all
  of them.
  **All 12 crops are of the filtered tomogram.** 18 candidates were rejected as without content, and no patch
  of the denoised tomogram can pass that test: its values are of order 1e-6 (on a 256 x 256 patch a standard
  deviation near 5.8e-7 and a range near 4.3e-6), and the harness asks for a standard deviation above
  `1e-6 * (range + 1)`. That is the raw read by `mrc-http-3`, not this snippet, and nothing here works around
  it; it is reported with the pull request.
- **Synthetic files** over the harness's local range server (24 tests, not part of this directory since a
  snippet PR adds nothing outside it): an ordinary file against `krokicki-35` and an independent painting; the
  refusal and its list for a point beyond each of the six faces and beyond several; `drop` at radius 0, 1, 3
  and 50 against the painting and against the same file with the lines removed; the faces themselves as inside;
  a file with every point outside; more than 20 outside; 150 random points with any region (ints, slices,
  steps, reversed, empty); both url orders, BOM, CRLF and blank lines (line numbers count them, ids do not);
  `point` lines; a big-endian header; a server without Range; stored and deflated zip members; more than
  65,535 points; bad values of both params; and the errors kept from `krokicki-35`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
