# xyz-points-mrc-volume-krokicki-118

A label only. Reads the points of one **headerless text table, `x y z` per line**, and marks them on the grid of
the **3D MRC tomogram** they were picked in, as a `zyx` instance label of the tomogram's shape. Written for Zenodo
22960491 (cryo-ET of the axon initial segment, immunogold-labelled): 16 tomograms, each with a table of gold
particle positions "as outputted by IMOD",

```
TS_3_2_rec.mrc   mode 0, zyx 160 x 720 x 512, cell 26.8 Å a voxel, last label 'clip: rotx - rotation by -90 around X'
TS_3_2_rec.xyz   3,441 B, 93 lines of 36 bytes
```

whose table is

```
       46.12      284.94       64.30
       55.85      301.11       65.86
       43.98      301.11       66.77
```

three numbers in fields of 12 characters with two decimals, the layout of IMOD's `model2point -float`. A table
holds positions, not voxels: it says where a particle's centre was found, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes (Zenodo's URLs end in `?download=1`, so no extension is
relied on): the table (text) and the MRC volume (binary: its header has NUL bytes), normally the URL of the raw the
label pairs with. Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range
request of `io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel
size. The table is read whole at open. The raw is bound with `mrc-http-3`.

## The table

Every line that is not blank is one point: exactly **three finite numbers `x y z`**, separated by spaces or tabs,
in **voxels of the bound volume**, with or without fractions. Blank lines, a BOM, CRLF line ends and a missing
final newline are accepted. There is no header and nothing else is read: a line with another number of values (a
header, `model2point`'s object and contour columns, a value column, commas) refuses the file.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read, so the
  harness can search a whole plane for a point. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a point holds its **1-based number in the file**, blank lines not counted (the
  line number in the tested files; ids restart in every file). Background means "no point here": with `radius` 0
  every voxel of a particle but one is background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it, because the coordinates are
  in that volume's voxels; `None` when the header's cell is 0.

## Where a point goes

```
column  x = floor(X - xy_first_voxel + 0.5)
row     y = floor(Y - xy_first_voxel + 0.5)     y_origin last_row:     ny - 1 - that
section z = floor(Z - z_first_section + 0.5)    z_origin last_section: nz - 1 - that
```

Rows and sections are those of the MRC as stored, i.e. of the array `mrc-http-3` returns. `xy_first_voxel` and
`z_first_section` are the coordinate of the **centre of the first voxel**, so voxel `k` of an axis holds the
coordinates from `first - 0.5 + k` up to, not including, `first + 0.5 + k`, and a point marks the voxel it lies in.

## Params, and how each is chosen

None needs `harness describe`. The four conventions are **required**, because a table of numbers states none of
them and **each wrong choice still gives a label of the right shape that passes every shape check**, mirrored or
up to a voxel off. The binding decides them on the data and says how in its `reasons`. A value that is not one of
the choices raises an error that lists them; a missing one is refused by the loader, by name.

- `xy_first_voxel`: `0`, `0.5` or `1`, the X and Y coordinate of the centre of column 0 and row 0.
  `0.5`: a whole number is a voxel's edge, the first voxel reaching from 0 to 1; `0`: a whole number is a voxel's
  centre and the table holds array indices; `1`: the same, counted from 1. Measure it (below): find where each
  particle's density sits, as an index with voxel `k` centred on `k`, and average *index minus coordinate*: -0.5
  means `0.5`, 0 means `0`, -1 means `1`.
- `z_first_section`: `0`, `0.5` or `1`, the same for Z and the sections, chosen apart from X and Y: in the tested
  files Z is not counted as X and Y are.
- `y_origin`: `first_row` or `last_row`. `first_row`: Y counts from the first row the MRC stores. `last_row`: Y
  counts from the last (`row = ny - 1 - index`), a table written against a display that draws the rows the other
  way up. Decide it by averaging the raw around the points both ways: the right way shows the particle, the other
  is flat.
- `z_origin`: `first_section` or `last_section`, the same for Z and the stored sections.
- `radius` (optional, voxels, default 0). 0: a point is its one voxel. `r > 0`: every voxel whose distance to a
  point's voxel is `<= r` holds that point's id, a ball `2r + 1` voxels across cut at the volume's faces; a voxel
  in reach of several points takes the nearest, the lower id of two equally near. The table gives a position and
  **no size**, so a ball is the binding's choice of a mark that can be seen or trained on, not a segmentation; it
  is in voxels, so round only where the voxels are cubic.

## Refused, at open

The whole table is checked at open; each error names the file and the line.

- **A point outside the volume**: the table is not in voxels of this volume (another tomogram, another binning),
  or `xy_first_voxel` / `z_first_section` is wrong. The error gives the grid, the coordinate range the volume
  holds on each axis with these params, how many points are outside and the first of them.
- A line that is not three finite numbers (the error shows it and how many values it has); a table that is not
  UTF-8 text or is over 64 MiB.
- Urls that are not exactly one text file and one MRC (the error shows how each starts); an MRC whose mode is not
  0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads).

## Binding it

One label per tomogram: `urls` the tomogram's table and the tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each point its own id; the binding schema has no points type). With `radius` 0 a
256 x 256 crop holds at most a few marked voxels and most planes hold none.

## Known limits

- **Z, to half a section.** In the tested tomograms the gold sits 0.1 to 0.5 section above its Z coordinate read
  with `z_first_section: 0` (table below), nearer that choice than `0.5` or `1` in every figure but not on it. No
  choice of this snippet moves the marks up by half a section (`section = floor(Z) + 1`): no convention known to
  the author writes that, and the gold is 5 to 8 sections long in Z (the missing wedge), so the mark is inside it
  either way.
- One convention for the whole table. In the three tables measured against their tomogram a tenth to a sixth of
  the rows share one fraction of Y (.66 in 15 of the 93 rows of `TS_3_2_rec.xyz`); their density sits 0.1 to 0.2
  voxel from where the other rows' does in x and y. How they were placed is not known; they are read like the
  others and land on their particle.
- The conventions were measured, not read from IMOD's documentation (its host is not among those this work may
  reach). "IMOD model coordinates" in the params' docs is the author's knowledge of them, which the measurement
  agrees with.
- Two points in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). Not seen in the 16 tables of the tested record.
- A point just outside the volume refuses the whole file; there is no param to drop it.
- Only `x y z`. A table with object, contour or value columns, or scaled coordinates (`model2point -scaled`:
  not voxels), needs another snippet.
- Only an MRC gives the grid. One table and one volume per label: no globs, and a dataset whose tables and
  tomograms are separate downloads needs each pair's URLs in the binding.
- `last_row`, `last_section`, `xy_first_voxel` 0 and 1, `z_first_section` 0.5 and 1 and `radius` were tested on
  synthetic files and by reading the tested table with them; the published binding uses none of them.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  hundreds of picks a tomogram has, slow for millions.

## Tested on

`examples/zenodo-22960491-ankyrin-g-ais-cryo-et.yaml`: `TS_3_2_rec.mrc` (`mrc-http-3`: 160 x 720 x 512, `uint8`,
the file's IMOD stamp saying its mode 0 bytes are stored - 128) and its 93 points, `xy_first_voxel: 0.5`,
`z_first_section: 0`, `y_origin: first_row`, `z_origin: first_section`. The record names URLs for this pair only.

The tomogram was fetched once (58,983,424 B) and the label read whole through this snippet; each figure below
compares the painted voxels, or the coordinates, with the raw. Gold is the darkest thing in these tomograms: the
raw averaged around the points is 19.4 standard deviations of the volume (7.28) below its mean within 1 voxel,
-11.9 at 1 to 2 voxels, -1.6 at 2 to 3 and at the mean beyond 4; a particle's width at half depth is 1.9 voxels in
x, 2.7 in y and 7.8 in z (medians).

- **Frame: no mirror.** The mean of the raw within 3 voxels of every marked voxel minus its mean at 8 to 12
  voxels, in standard deviations of the volume (91 of the 93 marks; two are within 12 voxels of a face):

  | read as | figure |
  |---|---|
  | `first_row`, `first_section` | **-3.10** |
  | `last_row`, `first_section` (y mirrored) | -0.02 |
  | `first_row`, `last_section` (z mirrored) | -0.05 |
  | `last_row`, `last_section` | 0.00 |
  | x mirrored | +0.03 |
  | 93 random voxels, 5 draws | -0.03 to +0.02 |

- **Where a whole number lies.** Each particle's density was located twice, as the centroid of the raw below a
  threshold in a window of 7 x 7 x 13 voxels about its darkest voxel, and as the midpoint of the two half-depth
  crossings of its profile along each axis. Mean of *density index minus coordinate* (voxel `k` centred on `k`),
  on the bound tomogram and on two more of the record fetched for this (`TS_8_rec`, 198 sections, 98 points;
  `TS_3_3_rec`, 165 sections, 286 points):

  | tomogram | method | x | y | z |
  |---|---|---|---|---|
  | `TS_3_2_rec` | centroid, 93 | -0.47 ± 0.02 | -0.49 ± 0.02 | +0.12 ± 0.08 |
  | | half depth, 89 | -0.50 ± 0.02 | -0.48 ± 0.02 | +0.33 ± 0.09 |
  | `TS_8_rec` | centroid, 98 | -0.52 ± 0.03 | -0.55 ± 0.03 | +0.21 ± 0.09 |
  | | half depth, 88 | -0.49 ± 0.03 | -0.51 ± 0.04 | +0.47 ± 0.09 |
  | `TS_3_3_rec` | centroid, 285 | -0.50 ± 0.02 | -0.49 ± 0.03 | +0.39 ± 0.06 |
  | | half depth, 253 | -0.47 ± 0.02 | -0.51 ± 0.04 | +0.21 ± 0.07 |

  In x and y the density is half a voxel below the coordinate: the centre of voxel `k` is at `k + 0.5`, so
  `xy_first_voxel: 0.5` (0 would put -0.5 at 0, 1 at -1). In z it is 0.1 to 0.5 section above: `z_first_section:
  0` is the nearest choice (0.5 expects -0.5, 1 expects -1), see Known limits. Both other tomograms give the frame
  too: -3.03 and -2.74 as stored, -0.05 to +0.02 with y, z or x mirrored.
- **All 16 tables of the record** (fetched, 888 to 10,582 B, 24 to 286 points) with the header of their tomogram
  (`TS_12_rec (copy 1).xyz` with `TS_12_rec.mrc`): three values on every line of 36 bytes, LF line ends, a final
  newline; every header mode 0, 512 x 720 x 160 to 280, axis order 1 2 3, 26.8 Å a voxel and the same last label;
  with the bound params every point lies inside its tomogram and no two share a voxel.
- **The marks**: points 1 to 3 land on (z, y, x) = (64, 284, 46), (66, 301, 55), (67, 301, 43) and point 93
  (`152.18 551.66 118.16`) on (118, 551, 152). 93 voxels marked, ids 1 to 93, on 49 of the 160 sections; the
  whole label equals an independent painting of the table, and a 256 x 256 region the same voxels of the whole.
- **Harness.** `smoke` ok from an empty cache, 1,052,017 bytes fetched: one 1 MiB block of the MRC (its header,
  and the raw's patch) and the 3,441 B table; the one warning is the label dtype (the record gives the table's
  text values as `float32`). `crop --n 4` with two seeds made 4 crops each; in each batch two were placed on an
  annotation and hold one marked voxel with the point's id in `labels/auto_pred-immunogold_particle-points.png`
  (16-bit) at the pixel the table gives (crop on section 36, box y 0 x 256: id 59 at pixel (171, 71)), where
  `raw.png` holds 0, its darkest value, against a median of 31,675 to 38,981; the other two were placed as drawn
  and hold none. The same label with `radius: 2` marked 3,069 voxels in 93 balls, the raw inside them averaging
  -10.91 standard deviations against 0.00 outside; with `radius: 3`, 11,407 voxels and -3.05. `verify` reports
  only `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (110 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 3, 5 and 50; the 36 combinations of
  `xy_first_voxel`, `z_first_section`, `y_origin` and `z_origin`; both url orders; BOM, CRLF, blank lines, tabs,
  single spaces and a missing final newline; whole numbers and exponents; a table without points; more than
  65,535 points; two points in one voxel; points on the volume's faces; a big-endian header and a header with a
  voxel size; a volume of which one block is fetched and reads that fetch nothing; a server without Range; stored
  and deflated zip members; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
