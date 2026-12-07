# ndjson-points-mrc-volume-krokicki-35

A label only. Reads the points of one **CryoET Data Portal points file** and marks them on the grid of the **MRC
tomogram** they were placed on, as a `zyx` instance label of the tomogram's shape. Written for deposition 10316
(manual picks of type II secretion system complexes on six tomograms of portal dataset 10077), whose files are

```
10077/<run>/Reconstructions/VoxelSpacing16.800/
  Tomograms/100/<run>.mrc                                                        float32, zyx 300 x 928 x 928
  Annotations/102/type_ii_protein_secretion_system_complex-1.0_orientedpoint.ndjson
```

and whose points file is one JSON object per line:

```
{"type": "orientedPoint", "location": {"x": 771.3508911132812, "y": 628.9884033203125, "z": 142.9883575439453}, "xyz_rotation_matrix": [[-0.189, 0.982, 0.009], [-0.982, -0.189, -0.002], [0.0, -0.009, 1.0]]}
```

A points file holds positions, not voxels: it says where a complex was picked, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram of the same run and voxel spacing, normally the URL of the raw the label pairs
with. Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range request of
`io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The
points file is read whole at open (1,918 B here). The raw is bound with `mrc-http-3`.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` from 65,536 points). Access `plane`: a plane costs no bytes once the file is open, so the harness
  can search a whole plane for a point. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; point `k` holds `k`, its 1-based number among the file's lines (blank lines are
  not counted; the tested file has none, so `k` is the line number). Ids restart in every file. Background means
  "no picked centre here": every voxel of a complex but one is background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it, because the points are in
  that tomogram's voxels; `None` when the header's cell is 0. The points file states none.
- **Which lines.** Objects whose `type` is `orientedPoint` or `point` (the portal's two shapes that are a
  `location` and nothing else this label needs). `xyz_rotation_matrix` is not read.

## Where a point goes

| voxel index | from | |
|---|---|---|
| plane `z` | `floor(location.z + 0.5)` | the nearest section |
| row `y` | `floor(location.y)` | **counted from the first row the MRC stores**, i.e. row `y` of the array `mrc-http-3` returns; no flip |
| column `x` | `floor(location.x)` | |

The file does not say this; it was checked on the tested run (below): read this way all six points lie on the
cell envelope, and mirrored in y, x or z or with x and y swapped they do not.

`x` and `y` take the voxel the location lies in (voxel `i` covers `[i, i + 1)`, IMOD's convention in x and y and
that of Neuroglancer, the portal's viewer). `z` takes the nearest section because the file shows that a point
picked on section `k` is written with `z = k`, as IMOD writes its models (the portal lists these annotations as
made in IMOD): four of the six `z` values are within 0.012 of a whole number (142.988, 123.994, 47.0, 83.012;
the two others are 149.81 and 82.90), while the fractions of `x` and `y` are spread over 0.10 to 0.99. Floored,
142.988 and 123.994 would land one section below the one they were picked on.

## Params, and how each is chosen

No param is needed to read a file, and none needs `harness describe`.

- `radius` (optional, voxels, default 0). 0: a point is its one voxel. `r > 0`: every voxel whose distance to a
  point's voxel is `<= r` holds that point's id, a ball `2r + 1` voxels across cut at the volume's faces; a voxel
  in reach of several points takes the nearest, the lower id of two equally near. The file gives a position and
  an orientation but **no size**, so a ball is the binding's choice of a mark that can be seen or trained on,
  not the complex's extent; it is chosen by a person or from the record, not from the file. It is measured in
  voxels, so it is round only where the voxels are cubic (they are here: 1.68 nm). A value that is not a whole
  number `>= 0` raises.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- a point outside the tomogram (`z`, `y` or `x` index outside `nz, ny, nx`): the points are not in voxels of this
  MRC, e.g. the tomogram of another run or voxel spacing was bound. The error gives the grid and the first such
  point;
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- a line of another `type` (the portal's `instancePoint`, a segmentation mask's metadata, ...): the error lists
  the types the file has with their line counts;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); a points file over 256 MiB.

## Binding it

One label per run: `urls` the run's ndjson and the run's tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each point its own id; the binding schema has no points type). With `radius` 0 a
256 x 256 crop holds at most a few marked voxels and most planes hold none: of this run's 300 planes, 5.

## Known limits

- One voxel of uncertainty. Whether a location is counted from a voxel's corner or its centre is not stated by
  the file or the portal, and the choice above rests on six points whose complexes are many voxels across. A
  file written by another program (RELION and others put voxel centres at whole numbers in x and y too) may be
  marked one voxel off in x and y.
- Two points in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). Not seen in the tested file.
- A point just outside the volume refuses the whole file; there is no param to drop it.
- Only positions. The orientation matrices are dropped, and so is `instance_id` of an `instancePoint` file,
  which is refused: its ids are not line numbers.
- Only an MRC gives the grid. The portal's OME-Zarr copy of the tomogram, or a tomogram at another voxel
  spacing than the points', needs another snippet.
- `point` lines were read on synthetic files only; no portal file of that type was tested.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of picks a tomogram has, slow for millions.

## Tested on

`examples/czcdp-10316-t2ss-manual-picks-cryoet.yaml`: run `dga2016-01-12-1`, the 16.8 Å tomogram (`mrc-http-3`,
300 x 928 x 928 float32, 1.68 nm) and its 6 oriented points, no params. The record names URLs for this run only
and the host has no directory index, so the deposition's five other runs were not read.

- **The six points** land on (z, y, x) = (143, 628, 771), (124, 588, 766), (150, 544, 728), (47, 310, 769),
  (83, 337, 784), (83, 471, 693), ids 1 to 6.
- **Frame.** The tomogram holds two rod-shaped cells in buffer. Around each point a 200 x 200 voxel window of
  the raw (mean of 5 planes) was drawn with the point read as above and in four other frames. As above, every
  point lies on the outer membrane of a cell's envelope, where a secretion system sits. With y mirrored
  (`row = 927 - y`) points 1, 4 and 5 are in the buffer outside the cells and point 3 in the cytoplasm; with z
  mirrored (`plane = 299 - z`) points 4, 5 and 6 are on planes that hold no cell there (ice and gold beads).
  As a figure: the plane was box-blurred over 15 voxels, and the spread of the blurred values (95th minus 5th
  percentile) within 20 voxels of the point was divided by the blurred plane's standard deviation. It is large
  where cell and buffer meet and small inside either.

  | frame | point 1 | 2 | 3 | 4 | 5 | 6 | mean |
  |---|---|---|---|---|---|---|---|
  | as read (z, y, x) | 1.59 | 1.46 | 1.33 | 1.15 | 1.13 | 0.87 | **1.25** |
  | y mirrored | 1.59 | 0.68 | 0.74 | 0.45 | 1.22 | 0.70 | 0.90 |
  | z mirrored | 1.66 | 1.72 | 1.33 | 0.16 | 0.16 | 1.06 | 1.02 |
  | x mirrored | 0.90 | 0.28 | 0.26 | 0.32 | 0.39 | 0.23 | 0.40 |
  | x and y swapped | 0.75 | 0.60 | 0.49 | 0.17 | 0.32 | 0.43 | 0.46 |

  300 random voxels of the volume: median 0.39, 90th percentile 1.00. (Point 1 mirrored in y is still close to
  the other side of the same rounded cell tip, hence its 1.59.) The figure cannot tell one voxel from
  the next; that is the first known limit.
- **Harness.** `smoke` ok from an empty cache, 1,050,494 bytes fetched: one 1 MiB block of the MRC (its header,
  and the raw's patch) and the 1,918 B points file; the one warning is the label dtype, which the record gives as
  `unknown`. `crop --n 4` with three seeds made 4 crops each, one or two of them placed on a point (the harness
  searched whole label planes for it), with the point's id at its voxel in
  `labels/manual_gt-type_ii_protein_secretion_system_complex-points.png` (16-bit) and nothing in the others.
  The same with `radius: 6` drew the balls on the envelope in `preview`. `verify` reports only
  `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (19 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50 and for 200 random points; both url
  orders; BOM, CRLF, blank lines and a missing final newline; `point` lines; an empty points file; more than
  65,535 points; a big-endian header; a server without Range; stored and deflated zip members; and every error
  named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
