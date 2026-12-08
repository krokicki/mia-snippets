# star-points-mrc-volume-krokicki-89

A label only. Reads the particles of one **STAR table** and marks them on the grid of the **3D MRC tomogram** they
were picked in, as a `zyx` instance label of the tomogram's shape. Written for the pytom-match-pick tutorial
dataset on DataverseNL (doi:10.34894/TLGJCM): ten binned tomograms of ER-derived vesicles with ribosomes, each
with a table of ribosome picks,

```
tomo200528_100.mrc               float32, zyx 250 x 478 x 462, 32,000 B extended header, cell 0
tomo200528_100_bin_manual.star   20,602 B, 165 lines, 146 particles
```

whose table is

```
# Created by the starfile Python package (version 0.5.6) at 13:30:14 on 14/04/2024

data_

loop_
_rlnCoordinateX #1
_rlnCoordinateY #2
_rlnCoordinateZ #3
_rlnDetectorPixelSize #4
... (_rlnAngleRot, _rlnAngleTilt, _rlnAnglePsi, _experiment_id, _rlnLCCmax, _rlnCutOff, _rlnSearchStd)
_rlnMicrographName #12
168.000000	115.000000	61.000000	13.790000	-105.000004	30.000001	35.999997	tomo200528_100_bin	0.306319	0.153635	0.020582	tomo200528_100_bin
```

A table holds positions, not voxels: it says where a particle's centre was found, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes (the URLs here have no extension): the STAR table (text)
and the MRC volume (binary: its header has NUL bytes), normally the URL of the raw the label pairs with. Plain
URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range request of `io`'s 1 MiB
block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The table is read
whole at open. The raw is bound with `mrc-http-3`.

## The table

STAR in RELION's layout, as the `starfile` package wrote the tested file: `#` comment lines, `data_<name>` blocks,
`loop_`, one `_name [#n]` line per column, then one row per particle, its values separated by tabs or spaces
(a value in quotes may hold spaces). Blank lines, a BOM and CRLF line ends are accepted.

- The file must have **exactly one loop with the columns `_rlnCoordinateX`, `_rlnCoordinateY` and
  `_rlnCoordinateZ`**, found by name wherever they stand; other blocks and loops (`data_optics`, a block's single
  `_name value` pairs) are passed over. No other column is needed.
- The coordinates are taken as **voxels of the bound volume**. Nothing else is read: not the angles, not the
  scores, and not `_rlnDetectorPixelSize`, which in these files holds 13.79, the voxel size of the binned
  tomogram in Å, under a name RELION defines as a detector pixel in µm.
- When the loop has `_rlnTomoName` (or, without it, `_rlnMicrographName`) and its rows name more than one
  tomogram, the table is refused unless `tomogram` says which rows to paint.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read, so the
  harness can search a whole plane for a particle. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a particle holds its **1-based row number** in the loop (row 1 is the first line
  after the column lines; ids restart in every file, and stay the table's row numbers when `tomogram` leaves rows
  out). Background means "no particle centre here": with `radius` 0 every voxel of a particle but one is
  background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it, because the coordinates are
  in that volume's voxels; `None` when the header's cell is 0, as in the tested files.

## Where a particle goes

```
column  x = floor(X + 0.5) - first_voxel
row     y = floor(Y + 0.5) - first_voxel     y_origin last_row:     ny - 1 - that
section z = floor(Z + 0.5) - first_voxel     z_origin last_section: nz - 1 - that
```

Rows and sections are those of the MRC as stored, i.e. of the array `mrc-http-3` returns. A whole number names a
voxel, so a coordinate with a fraction goes to the nearest one (.5 goes up).

## Params, and how each is chosen

None needs `harness describe`. The three conventions are **required**, because a STAR table states none of them
and **each wrong choice still gives a label of the right shape that passes every shape check**, mirrored or one
voxel off. The binding decides them on the data and says how in its `reasons`. A value that is not one of the
choices raises an error that lists them; a missing one is refused by the loader, by name.

- `first_voxel`: `0` or `1`, the coordinate that names the volume's first voxel on every axis. `0` when the
  table holds array indices, `1` when it counts from 1. Measure it: around each particle's coordinate read as an
  index, find where the density sits (below). Density centred on the coordinates means 0; centred one voxel
  below them on every axis means 1. A particle that then falls outside the volume refuses the file.
- `y_origin`: `first_row` or `last_row`. `first_row`: Y counts from the first row the MRC stores. `last_row`: Y
  counts from the last (`row = ny - 1 - index`), a table written against a display that draws the rows the other
  way up. Decide it by averaging the raw around the particles both ways: the right way shows the particle, the
  other is flat.
- `z_origin`: `first_section` or `last_section`, the same for Z and the stored sections.
- `radius` (optional, voxels, default 0). 0: a particle is its one voxel. `r > 0`: every voxel whose distance to
  a particle's voxel is `<= r` holds that particle's id, a ball `2r + 1` voxels across cut at the volume's faces;
  a voxel in reach of several particles takes the nearest, the lower id of two equally near. The table gives a
  position and an orientation but **no size**, so a ball is the binding's choice of a mark that can be seen or
  trained on, not a segmentation; it is in voxels, so round only where the voxels are cubic.
- `tomogram` (optional): for a table with rows of several tomograms, the name whose rows are painted, as the
  table writes it. The error of a table that needs it lists the names with their row counts, and so does the
  error of a name the table does not have.

## Refused, at open

The whole table is checked at open; each error names the file and the line.

- **A particle outside the volume** (an index outside `nx, ny, nz` after `first_voxel`): the table is not in
  voxels of this volume (another tomogram, another binning), or `first_voxel` is wrong. The error gives the grid,
  the coordinate range it allows, how many particles are outside and the first of them.
- No loop, or more than one, with the three coordinate columns: the error lists every loop of the file with its
  block, line, row count and columns (a table with only `_rlnCenteredCoordinateXAngst` and its like, which
  RELION 5 writes in Å from the tomogram's centre, is refused this way). A column named twice.
- A row whose number of values is not the loop's number of columns; a coordinate that is not a finite number;
  text outside any loop; a table that is not UTF-8 text or is over 256 MiB.
- Rows of several tomograms without `tomogram`; a `tomogram` the table does not have, or one given for a table
  with no name column.
- Urls that are not exactly one text file and one MRC (the error shows how each starts); an MRC whose mode is not
  0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads).

## Binding it

One label per tomogram: `urls` the tomogram's table and the tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each particle its own id; the binding schema has no points type). With `radius` 0
a 256 x 256 crop holds at most a few marked voxels and most planes hold none.

## Known limits

- **One voxel.** `first_voxel` is a whole number and the measurement below leaves half a voxel in x and y. It
  says where the density is against the coordinates; it cannot say whether the table counts from 1 or the
  program that wrote it has an offset of one voxel. Either way the mark is nearest the particle with the value
  measured.
- One convention for the whole table. The tested table has 140 rows of whole numbers, each with its own score
  and angles, and then 6 rows with fractions, angles 0 and one shared score, which look added by hand (the file
  is `..._manual.star`); those 6 are too few and too loosely placed to measure on their own, and are read like
  the others.
- Two particles in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). Not seen in the tested file.
- A particle just outside the volume refuses the whole file; there is no param to drop it.
- Only positions. The orientations are dropped, and so are scores and any per-particle size.
- STAR beyond what these programs write is not read: `;` multi-line text values, `save_` frames, a quote inside
  a quoted value.
- Only an MRC gives the grid. One table and one volume per label: no globs, and a dataset whose tables and
  tomograms are separate downloads needs each pair's URLs in the binding.
- `tomogram`, `last_row`, `last_section`, `first_voxel: 0` and `radius` were tested on synthetic files and by
  reading the tested table with them; the published binding uses none of them.
- The particles are kept in memory and a read looks at each particle near its region, in a Python loop: fine for
  the thousands of picks a tomogram has, slow for millions.

## Tested on

`examples/dataversenl-tlgjcm-pytom-er-ribosome-tomograms.yaml`: `tomo200528_100.mrc` (`mrc-http-3`, 250 x 478 x
462 float32) and its 146 picks, `first_voxel: 1`, `y_origin: first_row`, `z_origin: first_section`. The record
names URLs for this pair only, so the other nine tomograms were not read.

The tomogram was fetched once (220,869,024 B) and the label read whole through this snippet under every
convention; each figure below compares the painted voxels with the raw.

- **Frame: no mirror, no swap.** The raw was averaged in a window around every marked voxel (144 of the 146;
  two are within 20 voxels of a face). The figure is the mean within 6 voxels of the mark minus the mean at 14 to
  20 voxels, in standard deviations of the volume (0.00150). A ribosome is dark in these tomograms.

  | read as | figure |
  |---|---|
  | `first_row`, `first_section` | **-0.35** |
  | `last_row`, `first_section` (y mirrored) | +0.01 |
  | `first_row`, `last_section` (z mirrored) | -0.02 |
  | `last_row`, `last_section` | +0.02 |
  | x mirrored | +0.02 |
  | x and y swapped | +0.00 |
  | 146 random voxels, 20 draws | -0.01 to +0.02 |

  The averaged particle is a dark ball about the mark: -0.33 within 2 voxels, -0.31 at 2 to 4, -0.36 at 4 to 6,
  -0.26 at 6 to 8, -0.05 at 8 to 10 and nothing darker than its surroundings beyond 10 voxels (13.8 nm; a
  ribosome is about 25 nm across).
- **`first_voxel: 1`.** Each particle's window was correlated with a ball of the averaged particle's radial
  profile, and the peak (to a fraction of a voxel) taken as where its density sits. Mean position of the density
  against the marked voxel, over those of the 140 whole-number rows whose peak lay inside the search (± 5 voxels):

  | `first_voxel` | particles | z | y | x |
  |---|---|---|---|---|
  | 1 | 119 | -0.10 ± 0.19 | -0.36 ± 0.11 | -0.46 ± 0.08 |
  | 0 | 115 | -0.80 ± 0.17 | -1.38 ± 0.11 | -1.48 ± 0.08 |

  Read as indices from 0 the marks stand about one and a half voxels beyond the density in x and y and one in z;
  read from 1 they are within half a voxel on every axis. The offset belongs to the tomogram, not to the
  particle: fitted together with an offset that turns with each particle's `_rlnAngleRot/Tilt/Psi` (the
  orientations are spread evenly), the fixed part stays (x, y, z) = (-1.5, -1.4, -0.9) ± 0.13 for indices from 0
  and the turning part is 0.5 voxel or less in each of four readings of the angles. The 6 rows with fractions give
  (z, y, x) = (+0.6, +0.8, +0.1) ± (1.2, 0.6, 0.3) from 4 windows with `first_voxel` 1: no evidence either way.
- **The marks**: rows 1 to 4 land on (z, y, x) = (60, 114, 167), (67, 140, 132), (81, 126, 93), (108, 167, 32);
  row 146 (`75.075708 28.082690 11.988836`) on (11, 27, 74). 146 voxels marked, ids 1 to 146, on 84 of the 250
  sections. The 6 rows with fractions have Z within 0.1 below a whole number (84.92, 75.93, 101.91, 46.96, 14.99,
  11.99: whole sections times 0.99907), so nearest-voxel rounding puts them on the whole section they are nearest to; rounding down would put
  them one section lower.
- **Harness.** `smoke` ok from an empty cache, 1,069,178 bytes fetched: one 1 MiB block of the MRC (its header,
  and the raw's patch) and the 20,602 B table; the one warning is the label dtype, which the record gives as
  `unknown`. `crop --n 4` with two seeds made 4 crops each, 7 of the 8 holding one or two marked voxels with the
  row's id in `labels/unknown-ribosome-points.png` (16-bit), at the pixel the table gives (crop on section 11,
  box y 0 x 59: id 146 at pixel (27, 15)). The same with `radius: 9` marked 448,115 voxels in 146 balls, the raw
  inside them averaging -0.29 standard deviations against -0.01 outside. `verify` reports only `crop.json has no
  licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (42 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50; the eight combinations of
  `first_voxel`, `y_origin` and `z_origin`; both url orders; BOM, CRLF, spaces for tabs and a missing final
  newline; columns in another order beside other blocks and quoted values; `tomogram`; a table without rows;
  more than 65,535 particles; a big-endian header and a header with a voxel size; a volume of which one block is
  fetched; a server without Range; stored and deflated zip members; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
