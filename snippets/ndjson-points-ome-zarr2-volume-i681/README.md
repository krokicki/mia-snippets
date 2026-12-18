# ndjson-points-ome-zarr2-volume-i681

A label only. Reads the points of one **CryoET Data Portal points file** and marks them on the grid of one level
of the **OME-Zarr v2 tomogram** they were placed on, as a `zyx` instance label of that level's shape. Written for
deposition 10310 (the CZII phantom of the CryoET Object Identification Challenge: ground-truth picks of six
particle classes on the tomograms of portal datasets 10440, 10441, 10445 and 10446), whose files are

```
10440/<run>/Reconstructions/VoxelSpacing10.012/
  Tomograms/100/<run>.zarr                        OME-Zarr v2, levels 0, 1, 2; level 0 float32, zyx 184 x 630 x 630
  Annotations/100/ferritin_complex-2.0_point.ndjson
```

and whose points file is one JSON object per line:

```
{"type": "point", "location": {"x": 583.2327007590891, "y": 39.147562924490614, "z": 124.235177786656}}
```

A points file holds positions, not voxels: it says where a particle was picked, not which voxels it covers.

`ndjson-points-mrc-volume-krokicki-35` reads the same points files but takes the grid from an MRC header only.
This snippet takes it from the tomogram's OME-Zarr copy, which is what a record names when it gives no MRC url,
and places the points by what these files show (below), which differs from that snippet in z.

## Urls

Two, in either order: the points file and one level array of the tomogram of the same run and voxel spacing,
normally the url of the raw the label pairs with. The level is written as its directory (`<store>.zarr/0`) or
as its `.zarray` object (`<store>.zarr/0/.zarray`); a binding should use the `.zarray` form for the raw and
here alike, because a directory is no object of an S3 host and the harness then has no validators to record
for the raw. Plain urls; no globs.

The two are told apart by which has a `.zarray`: the url that ends in `/.zarray` when exactly one does (nothing
is probed), otherwise each url is asked for `<url>/.zarray` and the one that answers with a JSON object is the
level (the points file's probe is one 404). Read at open, and nothing after it:

- the level's `.zarray` (399 B here): the shape;
- the group's `.zattrs`, one directory up (1,902 B): `multiscales`, for the axes, the level's voxel size and
  the scale of the image's first level;
- the points file, whole (4,838 B).

No chunk is ever read and no directory listing is needed (the portal's host has none).

## The array

- **Axes** `zyx`, shape from the level's `.zarray`, each size taken by its axis name in the multiscales, so a
  store that keeps its axes in another order gives the same grid as `ome-zarr2-http-i374` gives the raw. A `c`
  axis is ignored (a label has none) and so is a `t` axis of length 1. `uint16` (`uint32` from 65,536 points).
  Access `plane`: a plane costs no bytes once the file is open, so the harness can search a whole plane for a
  point. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; point `k` holds `k`, its 1-based number among the file's lines (blank lines are
  not counted; the tested file has none, so `k` is the line number). Ids restart in every file. Background
  means "no picked particle here": with `radius` 0 every voxel of a particle but one is background.
- **Voxel size**: the bound level's `scale` in the multiscales (times the multiscale's own, when it has one),
  converted from the axes' unit (angstrom here: 10.012 Å = 1.0012 nm); `None` when there is no scale or the
  unit is not a length this snippet knows. The points file states none.
- **Which lines.** Objects whose `type` is `point` or `orientedPoint` (the portal's two shapes that are a
  `location` and nothing else this label needs). `xyz_rotation_matrix` is not read.

## Where a point goes

| voxel index | on the first level | on a coarser level |
|---|---|---|
| plane `z` | `floor(location.z)` | `floor(location.z * f_z)` |
| row `y` | `floor(location.y)` | `floor(location.y * f_y)` |
| column `x` | `floor(location.x)` | `floor(location.x * f_x)` |

A location is counted from the volume's corner in voxels of the image's **first level** (the first dataset of
its multiscales, the full resolution: on the portal the voxel of the `VoxelSpacing` folder the file sits in),
and voxel `i` covers `[i, i + 1)`; row `y` is row `y` of the array as `ome-zarr2-http-i374` returns it, no
flip. On another level, `f` is the first level's scale divided by the bound level's (0.5 on level 1 here), so a
point lands in the coarse voxel that its fine voxel was averaged into. A coarser level without a scale in the
multiscales is refused, since the factor is unknown.

The file does not say any of this; it was measured on the tested run (below). In short: the centre of the
particle a point names is at array index `location - 0.5` in y and x, which is the middle of voxel
`floor(location)` and half a voxel from the nearest whole number; and level 1 is the 2 x 2 x 2 block mean of
level 0 from the same corner.

## Params, and how each is chosen

No param is needed to read a file, and none needs `harness describe`.

- `radius` (optional, voxels of the bound level, default 0). 0: a point is its one voxel. `r > 0`: every voxel
  whose distance to a point's voxel is `<= r` holds that point's id, a ball `2r + 1` voxels across cut at the
  volume's faces; a voxel in reach of several points takes the nearest, the lower id of two equally near. The
  file gives a position but **no size**, so a ball is the binding's choice of a mark that can be seen or
  trained on, not the particle's extent. It is chosen from what the dataset says of the particle's size, or
  from a measurement on the raw like the one below (ferritin here: 6), and differs between particle classes;
  it is in voxels, so it is round only where the voxels are cubic (they are here). A value that is not a whole
  number `>= 0` raises.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- a point outside the level (`z`, `y` or `x` index outside its shape): the points are not in voxels of this
  tomogram, e.g. the tomogram of another run or voxel spacing was bound. The error gives the grid, the first
  such point and the range of the file's locations on each axis;
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- a line of another `type` (the portal's `instancePoint`, ...): the error lists the types the file has with
  their line counts;
- urls of which neither has a `.zarray`: when one is an image group (`<store>.zarr`), the error lists the
  level urls its multiscales offer; urls that both have one;
- a level that its group's multiscales do not name (the error lists the levels they name), a `.zarray` that
  is not Zarr v2, an image without a z axis or with more than one timepoint, a points file over 256 MiB.

## Binding it

One label per points file: `urls` the ndjson and the tomogram level (the raw's url), `pairs_with` that raw,
`segmentation_type: instance` (each point its own id; the binding schema has no points type). With `radius` 0
a 256 x 256 crop rarely holds a marked voxel (46 voxels in 73 million here), and where another label is paired
with the same raw the crops placed on an annotation mostly go to that one.

## Known limits

- The half voxel rests on one run and one class: 43 ferritin particles, y and x. A file written with whole
  numbers at voxel centres would be marked one voxel off where a location's fraction is 0.5 or more.
- In z the file itself is off on the tested run: the particles' centres are at index `location.z - 1.5`
  (standard error 0.3), about one voxel below where y and x put them. The snippet marks `floor(location.z)`,
  what the file says under the convention that y and x show, and corrects nothing; a ball of the particle's
  radius covers the difference.
- Two points in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). Not seen in the tested file.
- A point just outside the volume refuses the whole file; there is no param to drop it. On a coarser level
  whose last voxel is cut off (a size that halves to a fraction, rounded down) a point in the last fine voxels
  is outside.
- Only positions. The orientation matrices are dropped; `instancePoint` files are refused, because their ids
  are not line numbers.
- Only Zarr v2 with OME multiscales gives the grid; `orientedPoint` lines, stores in another axis order, with
  other axes or with old metadata were read on synthetic files only.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of picks a tomogram has, slow for millions.

## Tested on

`examples/czcdp-10310-cryoet-phantom-particles.yaml`: run `TS_5_4` of dataset 10440, level 0 of the denoised
10.012 Å tomogram (`ome-zarr2-http-i374`, 184 x 630 x 630 float32, 1.0012 nm), its membrane mask (same
snippet) and its 46 ferritin picks with `radius: 6`. For the measurements the nine chunks of level 0 and the
chunks of levels 1 and 2 were downloaded once (292 MB decoded); the snippet never reads them.

- **Through the snippet, no radius.** 46 marked voxels, ids 1 to 46, each at `floor(location)`, on 35 of the
  184 planes; the first three on (z, y, x) = (124, 39, 583), (128, 518, 63), (119, 525, 56). 7,139 bytes
  fetched to open. Either url order and either form of the level url give the same array.
- **Frame.** The raw around the 43 points that lie 12 voxels inside the volume was averaged, each window cut
  about its point. Read as above, the mean shows a hollow sphere, as apoferritin is: by distance from the point
  the mean is -0.6 volume sd at 0 to 3 voxels, -1.7 at 4 to 6 and -0.3 from 8. In the four other frames
  there is no shell:

  | frame | mean raw 4 to 6 voxels from the point, in volume sd |
  |---|---|
  | as read (z, y, x) | **-1.73, -1.70** |
  | y mirrored | -0.26, -0.25 |
  | x mirrored | -0.02, -0.02 |
  | z mirrored | -0.02, -0.05 |
  | x and y swapped | 0.09, 0.08 |

- **The half voxel.** Each of the 43 windows was resampled about its location taken as an array index
  (trilinear), the windows averaged, and the centre of the mean shell fitted (the shift that best matches the
  mean's own radial profile; standard error from 60 bootstrap draws of the particles). The centre minus the
  location, in voxels: **y -0.36 ± 0.07, x -0.60 ± 0.08**, z -1.52 ± 0.29. So in y and x a particle's centre
  is at index `location - 0.5`: the location is counted from the corner of the volume, and its voxel is
  `floor(location)`. Were whole numbers voxel centres, the two would be 0. Cut about `floor(location)` without
  resampling, the mean ring is centred on the window's middle voxel in y and x and one plane lower in z.
- **Coarser levels.** Level 1 (92 x 315 x 315) equals the 2 x 2 x 2 block mean of level 0 exactly (largest
  difference 0.0), and level 2 (46 x 158 x 158) that of level 1 over its whole blocks; its last row and column
  come from the one row and column left over. Through the snippet on levels 1 and 2 (2.0024 and 4.0048 nm):
  46 marked voxels each, every point in the coarse voxel that holds its level-0 voxel.
- **Radius 6.** 42,348 marked voxels (0.058 % of the volume), 46 ids. The raw's mean in the balls' outer part
  (more than 3 voxels from the point) is -1.70 volume sd, inside it -0.47, outside the balls -0.08. Drawn on
  the raw, the edge of each ball's central section runs along the outside of its particle's ring (8 particles
  looked at). 11 pairs of points are less than 12 voxels apart (the nearest 9.0); their balls meet.
- **Harness.** `smoke` ok from an empty cache, 44,390,538 bytes fetched (one chunk of the raw and one of the
  mask, the metadata and the points file); shapes 184 x 630 x 630 for the raw and both labels; the one warning
  is this label's dtype, uint16, where the record gives the ndjson's as `unknown`. `crop --n 4` with seeds 1,
  2 and 3 made 4 crops each (219 to 262 MB fetched); 6 of the 12 hold a particle in the 16-bit
  `labels/unknown-ferritin_complex-points.png`, e.g. seed 2's crop on plane 124, box y 23, x 189, with ids 24
  and 26, 69 pixels each. `verify` reports only `crop.json has no licence`: the Record block of the issue has
  no licence field. With the draft's urls (the level directories) it also reported `crop.json has no source
  validators` for every crop, which is why the example names the `.zarray` objects. With no radius none of
  the 12 crops held a point.
- **Synthetic files** over the harness's local range server (46 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50 with 60 random points; both url
  orders and the three forms of the level url, and that the `.zarray` form probes nothing; that no chunk is
  requested; levels 1 and 2, anisotropic scales and a coarser level without scales; stores kept x y z, y x z,
  c z y x and t c z y x; NGFF 0.3 axis names and five axes without names; units; BOM, CRLF, blank lines and a
  missing final newline; `orientedPoint` lines; an empty points file; two points in one voxel; more than
  65,535 points; a server without Range; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
