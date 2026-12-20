# ndjson-points-drop-outside-mrc-volume-i1225

A label only. Reads the points of one **CryoET Data Portal points file** and marks them on the grid of the **MRC
tomogram** they were placed on, as a `zyx` instance label of the tomogram's shape. It reads the two files exactly
as `ndjson-points-mrc-volume-krokicki-35` does (the parser, the voxel a point goes to, the ids, `radius` and the
painting are that snippet's), and does one thing it cannot:

- **points that lie just outside the volume can be left out** (`drop_outside`), where krokicki-35 and
  `ndjson-points-scaled-mrc-volume-i680` refuse the whole file for one point outside.

Written for portal deposition 10358 (Octopi and TopCup particle picks on 1,056 runs of 11 portal datasets), whose
files are

```
10440/TS_69_2/Reconstructions/VoxelSpacing10.012/
  Tomograms/100/TS_69_2.mrc                                      float32, zyx 184 x 630 x 630, 10.012 A
  Annotations/107/ferritin_complex-1.0_orientedpoint.ndjson      61 TopCup picks
  Annotations/108/beta_amylase-1.0_orientedpoint.ndjson          26 Octopi picks   (... 117: 11 files, 363 picks)
```

and whose points files are one JSON object per line:

```
{"type": "orientedPoint", "location": {"x": 630.8137100713518, "y": 232.0739848509913, "z": 89.62183383479862}, "xyz_rotation_matrix": [[...], [...], [...]]}
```

That line is line 5 of the 107 file: `x` 630.814 on a volume of 630 columns (valid 0 to 629). Line 41 has `y`
630.057 on 630 rows. The other 59 picks of the file, and all 302 picks of the ten other files, are inside. The
sidecar JSON says the TopCup coordinates were "validated by subtomogram averaging with py2rely (RELION-5)": a
refined centre is not held to the volume, and a particle cut by a face can have its centre a fraction of a voxel
past it. The tomogram shows exactly that at both points (see "Tested on").

A points file holds positions, not voxels: it says where a particle was picked, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram of the same run and voxel spacing, normally the URL of the raw the label pairs
with. Plain URLs; no globs. Of the MRC only the 1024-byte header is read (one range request of `io`'s 1 MiB block;
a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The points file is read
whole at open (20,152 B for the 107 file). The raw is bound with an MRC reader (`mrc-http-float-ids-i778` here).

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header. `uint16` (`uint32` when a marked point's number passes
  65,535). Access `plane`: a plane costs no bytes once the file is open, so the harness can search a whole plane
  for a point. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; point `k` holds `k`, its 1-based number among the file's points (blank lines are
  not counted; the tested files have none, so `k` is the line number). **A dropped point's number is simply not
  in the label, and the other points keep theirs**: the 107 label holds 1 to 61 without 5 and 41. Ids restart in
  every file. Background means "no picked centre here".
- **Voxel size**: the MRC header's (cell / m, Å to nm; 1.0012 nm here), because the points are in that
  tomogram's voxels. `None` when the header's cell is 0.
- **Which lines.** Objects whose `type` is `orientedPoint` or `point`. `xyz_rotation_matrix` is not read.
- `n_points` is the number of points marked and `dropped` the points left out, each with its number, line,
  location and `voxels_outside` (attributes of the opened array; the harness does not show them. The error of
  the same file without the param does, and a binding quotes it in its `reasons`).

## Where a point goes

| voxel index | from | the volume along that axis |
|---|---|---|
| plane `z` | `floor(location.z + 0.5)`, the nearest section | `-0.5 <= z < nz - 0.5` |
| row `y` | `floor(location.y)`, **counted from the first row the MRC stores**; no flip | `0 <= y < ny` |
| column `x` | `floor(location.x)` | `0 <= x < nx` |

This is krokicki-35's reading, whose README has the evidence for it on manual IMOD picks; on this deposition's
detector picks it was checked again (below): read this way the picks lie on particles, and mirrored in x, y or
z or with x and y swapped they do not.

A point is **outside** when one of its three indices is not in the volume. **How far outside** is measured on
the location, in voxels: along x and y how far it is below 0 or at or above `nx`, `ny`; along z how far it is
below -0.5 or at or above `nz - 0.5`; the largest of the three. `x` 630.814 on 630 columns is 0.814 outside; a
location exactly on a far face (`x` = 630.0) is outside by 0.

## Params, and how each is chosen

No param is needed to read a file whose points are all inside, and none needs `harness describe`.

- `drop_outside` (optional, voxels, a number > 0). **Open the label without it first.** A file with a point
  outside is refused, and the error says everything the choice needs:

  ```
  .../Annotations/107/ferritin_complex-1.0_orientedpoint.ndjson: 2 of its 61 points lie outside the 630 x 630 x
  184 voxels (x, y, z) of .../Tomograms/100/TS_69_2.mrc: point 5 on line 5 (x 630.814, y 232.074, z 89.6218:
  0.814 voxels past the last column (x >= 630)); point 41 on line 41 (x 454.346, y 630.057, z 120.38: 0.0568
  voxels past the last row (y >= 630)). The file's locations span x 10.6869 to 630.814, y 3.66587 to 630.057, z
  62.2775 to 132.527. The points file's url is under VoxelSpacing10.012 (the portal counts a location in units of
  that spacing, 10.012 A) and the tomogram's voxels are 10.012 A by its header: the same spacing, so the
  locations are in voxels of a tomogram of this spacing. Either the points are not in voxels of this tomogram
  (the tomogram of another run or another voxel spacing was bound: bind the one of the same run and spacing), or
  the file is of this tomogram and these are positions a picker or a refinement put past its faces. Only in the
  last case, leave them out with params.drop_outside: 0.82 or more, the distance in voxels past a face up to
  which a point is left out (the furthest here is 0.814); 59 points are then marked, each still with its own
  number, and none is moved
  ```

  Give it only when the other cause is ruled out: the two files are of the same run and voxel spacing (the
  error compares the points file's `VoxelSpacing<A>` directory with the tomogram's header where both are known),
  and the points outside are few and a fraction of a voxel to a few voxels out. A round bound that covers them
  (1 here) says what the binding accepts; the binding's `reasons` name the points and their distances. With it:
  - every point outside by **no more than** `drop_outside` is left out; a point inside is never left out, and no
    point is moved onto the volume;
  - a point **further out** refuses the file, and the error lists those points (a picked centre a fraction of a
    voxel past a face is a stray, one 40 voxels out is another grid);
  - **half of the file's points or more outside refuse the file whatever the value** (a file in voxels of
    another spacing or of a larger tomogram), and the error says no value reads it;
  - on a file with no point outside it changes nothing.
- `radius` (optional, voxels, default 0), as in krokicki-35. 0: a point is its one voxel. `r > 0`: every voxel
  within `r` voxels of a point's voxel holds its id, a ball cut at the volume's faces; a voxel in reach of
  several points takes the nearest, the lower id of two equally near. The file gives a position and an
  orientation but no size, so a ball is the binding's choice of mark, chosen by a person or from the record. A
  dropped point marks nothing, with any radius.

## Refused, at open

Each error names the file and the line:

- a point outside the volume without `drop_outside`, or further out than it; half the points or more outside;
- a `drop_outside` that is not a number > 0, a `radius` that is not a whole number >= 0;
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- a line of another `type` (the portal's `instancePoint`, ...): the error lists the types with their line counts;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3; a points file over 256 MiB.

## Binding it

One label per points file: `urls` the ndjson and its run's tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each point its own id; the binding schema has no points type). `params: {}` unless
the open error shows points just outside; then `drop_outside`, with the points and distances in `reasons`.

## Known limits

- **A dropped point is lost, not approximated.** Its particle may lie partly in the volume (both do here); the
  label has no voxel for it. Moving it to the nearest voxel would mark a centre the file does not state.
- **The bound is by distance, not by name.** A file changed upstream is read again with the same bound: other
  points within it are dropped without a new error. `dropped` on the opened array says which; `io` records the
  file's validators.
- **It cannot tell a wrong tomogram whose grid holds the points.** Points of a smaller grid, or of the same grid
  of another run, are all inside and read without error, as with every reader of these files. The `VoxelSpacing`
  comparison is only shown in the error for points outside; it refuses nothing by itself.
- One voxel of uncertainty in x and y, as in krokicki-35: whether a location counts from a voxel's corner or
  its centre is not stated. Read with centres at whole numbers the two points here would be 1.31 and 0.56 voxel
  outside instead of 0.81 and 0.06: outside either way.
- Two points in one voxel: the lower id keeps it. Not seen in the tested files.
- Only positions; the orientation matrices are dropped. An `instancePoint` file is refused.
- Only an MRC gives the grid, and only at the points' own voxel spacing (no `scale`; i680 has that).
- `point` lines, a negative coordinate and the z faces were read on synthetic files only.
- The points are kept in memory and a read looks at each point near its region in a Python loop.

## Tested on

`examples/czcdp-10358-octopi-topcup-particle-picks-cryoet.yaml`: run TS_69_2 of dataset 10440 (tomogram 184 x
630 x 630 float32, 1.0012 nm) with its 11 pick files through this snippet, and run AQB1tomo001 of dataset 10431
with its membrane mask (`mrc-http-float-ids-i778`, as in the issue's draft). The record names URLs for these
runs only and the host has no directory index.

- **Harness.** `harness smoke`: ok, raws 184 x 630 x 630 and 390 x 1440 x 1022, the 11 point labels at 184 x
  630 x 630 and the mask at 390 x 1440 x 1022, 3,265,609 bytes fetched, no errors; the 11 warnings are the label
  dtype (`uint16`, where the record gives `int8` and `unknown`). `harness crop --n 4` with seeds 1 and 2 made 4
  crops each (20 and 22 MB), on both raws, with the 11 point label PNGs in a crop of raw 0; `harness verify`
  reports only `crop.json has no licence` (the issue's Record block has no licence field).
- **An ordinary file, then the 107 file** (one test, real files, read through the loader):
  `108/beta_amylase` without params: 26 points, nothing dropped, the whole array equal to krokicki-35's. Then
  `107/ferritin_complex`: refused by krokicki-35 as in the issue; refused by this snippet without the param with
  the error quoted above; refused with `drop_outside: 0.5` ("1 of them further out than params.drop_outside 0.5:
  point 5 on line 5 ..."); with `drop_outside: 1` it opens, 59 points on 59 voxels, ids 1 to 61 without 5 and
  41, each at the voxel its own line gives, `dropped` = points 5 and 41 (0.8137 and 0.0568 voxel outside), and
  nothing on the last column or the last row (no point was moved there).
- **The ten files with every point inside** (108 to 117: 26, 19, 19, 19, 31, 34, 67, 68, 10 and 9 points): the
  whole array is equal, voxel for voxel, to krokicki-35's, without params and with `drop_outside: 1`.
- **The file is of this tomogram, and the frame is right.** The tomogram was read whole (292 MB) and a blob
  score taken at each pick's voxel: the mean of the raw within 5 voxels minus the mean at 8 to 11 voxels, in sd
  of that score over 4,000 random voxels of the sample slab (protein is dark, so a particle is negative; 5 % of
  random voxels are below -1.65 sd).

  | file | picks | as read | x mirrored | y mirrored | z mirrored | x and y swapped |
  |---|---|---|---|---|---|---|
  | 107 ferritin (the 59 kept) | 59 | **-2.95** (78 % below -1 sd) | +0.04 | +0.10 | -0.16 | +0.10 |
  | 108 beta-amylase | 26 | **-5.29** (100 %) | +0.43 | +0.06 | -1.35 | +0.27 |
  | 112 ribosome | 31 | **-2.62** (77 %) | -0.43 | -0.34 | -1.36 | -0.54 |

  (z mirrored keeps some signal because the particles lie in a slab about the volume's middle.) So the 59
  picks are in voxels of this tomogram, and the two outside are strays of a file that fits.
- **What is at the two dropped points.** Point 5 has voxel index (z, y, x) = (90, 232, 630) and point 41 (120,
  630, 454). At the nearest voxels of the volume, (90, 232, 629) and (120, 629, 454), the score is -3.87 and
  -4.72 sd: a particle cut by the face lies at each, its refined centre just past it. They are real picks whose
  centre voxel does not exist in the volume, not picks of another grid.
- **Synthetic files** over the harness's local range server (54 tests with the real-file ones above; not part
  of this directory, since a snippet PR adds nothing outside it): without `drop_outside`, the whole array and 7
  regions (ints, slices, steps, reversed, empty) equal to krokicki-35's and to an independent painting, radius
  0, 1, 3 and 50, 200 random points, both url orders; two strays of seven refused with each listed, then dropped
  with `drop_outside` 0.82, 1 and 25, radius 0 and 4, against the painting without them; a bound too small; a
  point 45 voxels out; half the points or more outside (5 of 7, 1 of 2, 1 of 1) refused with any bound and 1 of
  3 dropped; every face (x and y below 0 and at or past n, z below -0.5 and at or past nz - 0.5, a location
  exactly on a far face, a point outside on two axes) with the distance in the error, refused just below it and
  dropped at it; points on the faces' inner side kept; an unneeded `drop_outside`; values that are not a
  distance or a radius; BOM, CRLF, blank lines and a missing final newline (numbers count points, errors give
  both number and line); `point` lines; an empty file; a big-endian header; a header without voxel size; a
  points url under another `VoxelSpacing`; more than 65,535 points; a server without Range; and the files
  krokicki-35 refuses, refused alike.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
