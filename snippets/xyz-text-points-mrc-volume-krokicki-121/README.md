# xyz-text-points-mrc-volume-krokicki-121

A label only. Reads the particle centres of one **headerless text table**, one `x y z` row per particle, and marks
them on the grid of the **3D MRC tomogram** they were picked in, as a `zyx` instance label of the tomogram's shape.
Written for EMPIAR-11969 (mitotic chromosomes of chicken DT40 cells, one tomogram with two lists of nucleosome
picks):

```
data/Tomogram/ts_160.mrc             int16, zyx 375 x 1440 x 1023, 1,104,841,024 B
data/picks/TemplateLearning.coords   701,078 B, 18,071 rows    701.267441   399.572441   241.462441
data/picks/TemplateMatching.coords   402,048 B, 18,070 rows    432.0   429.0   227.0
```

A table holds positions, not voxels: it says where a particle's centre was found, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes: the table (text) and the MRC volume (binary: its header has
NUL bytes), normally the URL of the raw the label pairs with. Plain URLs or zip members; no globs. Of the MRC only
the 1024-byte header is read (one range request of `io`'s 1 MiB block; a server without Range has the file staged
whole), for `nx, ny, nz` and the voxel size. The table is read whole at open. The raw is bound with `mrc-http-3`.

## The table

Text without a header: every line that is not blank is one particle, **exactly three numbers `x y z`** separated
by spaces or tabs (any number of them), as IMOD's `model2point` writes a model's points. Whole numbers, decimals
and exponents are read; a BOM, CRLF line ends, blank lines and a missing final newline are accepted. The
coordinates are taken as **voxels of the bound volume**, x along the columns, y along the rows, z along the
sections.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read, so the
  harness can search a whole plane for a particle. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a particle holds its **1-based row number** (blank lines are not counted; the
  tested files have none, so there it is the line number; ids restart in every file). Background means "no
  particle centre here": with `radius` 0 every voxel of a particle but one is background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it for the raw, because the
  coordinates are in that volume's voxels; `None` when the header's cell is 0. The table states none. For the
  tested tomogram the header's value is wrong (Known limits).

## Where a particle goes

```
column  x = floor(X + 0.5) - first_voxel
row     y = floor(Y + 0.5) - first_voxel     y_origin last_row:     ny - 1 - that
section z = floor(Z + 0.5) - first_voxel     z_origin last_section: nz - 1 - that
```

Rows and sections are those of the MRC as stored, i.e. of the array `mrc-http-3` returns. A whole number names a
voxel, so a coordinate with a fraction goes to the nearest one (.5 goes up).

## Params, and how each is chosen

None needs `harness describe`. The three conventions are **required**, because the table states none of them and
**each wrong choice still gives a label of the right shape that passes every shape check**, mirrored or one voxel
off. The binding decides them on the data and says how in its `reasons`. A value that is not one of the choices
raises an error that lists them; a missing one is refused by the loader, by name.

- `first_voxel`: `0` or `1`, the coordinate that names the volume's first voxel on every axis. `0` when the
  table holds array indices, `1` when it counts from 1. Measure it: average the raw in a window around every
  coordinate read as an index, and find the centre of the averaged particle (below). At the coordinates means 0;
  one voxel below them means 1; in between, the value that leaves the marks nearer. Two tables of one tomogram
  can differ, as the two tested ones do. A particle that then falls outside the volume refuses the file.
- `y_origin`: `first_row` or `last_row`. `first_row`: y counts from the first row the MRC stores. `last_row`: y
  counts from the last (`row = ny - 1 - index`), a table written against a display that draws the rows the other
  way up. Decide it by averaging the raw around the particles both ways: the right way shows the particle, the
  other is flat.
- `z_origin`: `first_section` or `last_section`, the same for z and the stored sections.
- `radius` (optional, voxels, 0 to 512, default 0). 0: a particle is its one voxel. `r > 0`: every voxel whose
  distance to a particle's voxel is `<= r` holds that particle's id, a ball `2r + 1` voxels across cut at the
  volume's faces; a voxel in reach of several particles takes the nearest, the lower id of two equally near. The
  table gives a position and **no size**, so a ball is the binding's choice of a mark that can be seen or trained
  on, not a segmentation; it is in voxels, so round only where the voxels are cubic.

## Refused, at open

The whole table is checked at open; each error names the file and the line and says what the snippet reads.

- **A particle outside the volume** (an index outside `nx, ny, nz` after `first_voxel`): the table is not in
  voxels of this volume (another tomogram, another binning), its columns are not x y z, or `first_voxel` is wrong.
  The error gives the grid, the coordinate range it allows, the range the table has, how many particles are
  outside and the first of them.
- A line that does not hold three finite numbers: a header line, a `#` comment, commas, a STAR table, or further
  columns (the object and contour numbers `model2point -object -contour` writes before x y z). The error shows
  the line.
- A table that is not UTF-8 text or is over 64 MiB.
- Urls that are not exactly one text file and one MRC (the error shows how each starts); an MRC whose mode is not
  0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads).

## Binding it

One label per table: `urls` the table and the tomogram, `pairs_with` that tomogram's raw, `segmentation_type:
instance` (each particle its own id; the binding schema has no points type). With `radius` 0 a 256 x 256 crop of
the tested data holds 0 to 13 marked voxels.

## Known limits

- **Half a voxel.** `first_voxel` is a whole number, and the measurement below places the density between whole
  voxels: for `TemplateMatching.coords` it is one voxel below the coordinates in x and z but 0.4 below in y, so
  the marks stand 0.6 voxel from it in y with `first_voxel: 1` and would stand 0.4 from it with 0. The
  measurement says where the density is against the coordinates; it cannot say how the program that wrote the
  table counts, or whether its template sat off the centre of its box. Either way the mark is nearest the
  particle with the value measured (0.7 voxel away with 1, 1.6 to 1.7 with 0).
- **The tested tomogram's header voxel size is a placeholder.** The header gives 4.0 Å (cell 4092 x 5760 x
  1500 Å over 1023 x 1440 x 375), which this snippet and `mrc-http-3` report; the voxel is 8.3 Å. The aligned
  stack `TiltSeries/ts_160.mrcs` is 4092 x 5760 with a cell equal to its pixel counts (1 Å, i.e. never set) and
  the tomogram is that binned by 4; `mdoc/ts_160.mrc.mdoc` gives `PixelSpacing = 2.075` and the entry's XML
  8.3 Å for the tomogram. The data agree: the averaged nucleosome is about 12 voxels across, 10 nm at 0.83 nm
  and 5 nm at 0.4 nm (a nucleosome is 10 to 11 nm). The marks are in voxels and do not depend on it.
- Two particles in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). 19 rows of `TemplateLearning.coords` are lost this way, each under one
  voxel from an earlier row: 6598, 6929, 6970, 7528, 8880, 8884, 10579, 11284, 11614, 12060, 13230, 14106, 15661,
  16107, 16155, 17443, 17641, 17664, 17946.
- A particle just outside the volume refuses the whole file; there is no param to drop it.
- Only three columns, x y z in that order. Tables with more columns, another column order or a header are other
  snippets (`star-points-mrc-volume-krokicki-89` reads STAR tables). The IMOD `.mod` files beside the tested
  tables hold the same points (compared value by value) and are not read.
- Only an MRC gives the grid. One table and one volume per label: no globs.
- `last_row`, `last_section` and `radius` were tested on synthetic files and by reading the tested tables with
  them; the published binding uses none of them.
- The particles are kept in memory and a read looks at each particle near its region, in a Python loop: the
  whole 375-section label of the tested data reads in 4 to 5 s (11 s with `radius: 5`), a plane in 0.01 to 0.07 s.
  Slow for millions of particles.

## Tested on

`examples/empiar-11969-mitotic-chromosome-nucleosomes.yaml`: `ts_160.mrc` (`mrc-http-3`) and both pick lists,
`y_origin: first_row`, `z_origin: first_section`, `first_voxel: 0` for `TemplateLearning.coords` and `1` for
`TemplateMatching.coords`.

The tomogram was fetched once (1,104,841,024 B) and both labels read whole through this snippet; each figure
below compares the coordinates or the painted voxels with the raw. Standard deviations are the volume's (23.4).

- **Frame: the tomogram's voxels, no mirror.** The raw was averaged in a 41-voxel window around every pick (all
  18,071 and 18,070: none is within 20 voxels of a face). The figure is the mean within 4 voxels of the pick
  minus the mean at 14 to 20 voxels, in standard deviations. A nucleosome is dark in this tomogram.

  | read as | TemplateLearning | TemplateMatching |
  |---|---|---|
  | `first_row`, `first_section` | **-0.099** | **-0.123** |
  | `last_row`, `first_section` (y mirrored) | -0.000 | -0.000 |
  | `first_row`, `last_section` (z mirrored) | -0.006 | -0.009 |
  | `last_row`, `last_section` | -0.000 | -0.001 |
  | x mirrored | -0.001 | +0.001 |
  | each pick's z taken from another pick | -0.009 | -0.015 |
  | as many random voxels, 5 draws | -0.001 to +0.000 | -0.001 to +0.001 |

  x and y swapped gave -0.001 for both on 4,000 picks of each. The averaged particle is a dark ball:
  for TemplateMatching -0.15 within 3 voxels, -0.11 at 3 to 4, -0.05 at 4 to 5, -0.01 at 5 to 6 and nothing darker than
  its surroundings beyond 6; for TemplateLearning -0.10 from 1 to 5 voxels, -0.07 at 5 to 6, -0.01 at 6 to 7 and
  nothing beyond 7: about 12 voxels across.
  The picks are therefore in voxels of this tomogram. The `952 x 1373 x 303` that `TemplateLearning.mod` states
  as image size is the extent of its points plus a margin (they reach 942.4, 1363.2, 301.6;
  `TemplateMatching.mod` states 962 x 1370 x 263 for points reaching 952, 1360, 262), not another frame.
- **`first_voxel`.** Where the averaged particle sits against the coordinates read as indices from 0, by two
  estimates: the centroid of the dark ball within 6, 8 and 10 voxels (the same within 0.15 voxel on the even and
  the odd rows alone), and the centre of point symmetry of the average within 8, 10 and 12 voxels.

  | density minus coordinate, voxels | x | y | z |
  |---|---|---|---|
  | TemplateLearning, centroid | -0.41 to -0.45 | -0.34 to -0.35 | +0.32 to +0.47 |
  | TemplateLearning, symmetry | -0.21 to -0.41 | -0.15 to -0.34 | +0.05 to +0.09 |
  | TemplateMatching, centroid | -0.94 to -1.00 | -0.41 to -0.42 | -1.19 to -1.29 |
  | TemplateMatching, symmetry | -0.89 to -0.94 | -0.41 | -1.22 to -1.40 |

  TemplateLearning: marks from 0 are within half a voxel of the density on every axis; from 1 they would be 0.5
  to 0.8, 0.6 to 0.8 and 1.1 to 1.5 off. TemplateMatching: marks from 1 are 0.0 to 0.1, 0.6 and 0.2 to 0.4 off;
  from 0 they would be 0.9 to 1.0, 0.4 and 1.2 to 1.4 off. The mean raw within 5 voxels of the mark agrees:
  TemplateLearning -0.1025 from 0 and -0.0975 from 1, TemplateMatching -0.0855 from 0 and -0.0938 from 1. The
  tables agree with each other too: of 3,615 TemplateLearning picks, 1,190 have a TemplateMatching pick within 6
  voxels, whose coordinates are larger by (x, y, z) = (0.39, -0.04, 0.81) ± (0.05, 0.06, 0.07).
- **The marks.** TemplateLearning rows 1 to 3 land on (z, y, x) = (241, 400, 701), (206, 513, 295), (182, 824,
  239) and row 18,071 (`726.767441 177.254941 81.962441`) on (82, 177, 727): 18,052 voxels on 227 sections.
  TemplateMatching rows 1 to 3 (`432.0 429.0 227.0`, ...) land on (226, 428, 431), (210, 855, 256), (236, 795,
  666) and row 18,070 on (192, 673, 816): 18,070 voxels on 136 sections. Both labels equal an independent
  painting of the tables, voxel for voxel. With `radius: 5` the raw inside the balls averages -0.102 and -0.092
  standard deviations against +0.002 and +0.003 outside them on the same sections.
- **Harness.** `smoke` ok from an empty cache, 2,151,702 bytes fetched: one 1 MiB block of the MRC (its header,
  and the raw's patch) and the two tables; the warnings are the label dtype, which the record gives as `unknown`.
  `crop --n 4` with two seeds made 4 crops each; every label PNG (16-bit) holds exactly the ids the table puts
  in its box, at their pixels (0 to 8 TemplateLearning and 0 to 13 TemplateMatching picks a crop). `verify`
  reports only `crop.json has no licence`: the Record block of the issue has no licence field.
  `describe --binding` finds one component per id on every plane.
- **Synthetic files** over the harness's local range server (30 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50; the eight combinations of
  `first_voxel`, `y_origin` and `z_origin`; rounding, the faces of the volume and two particles in one voxel; both url orders; tabs, single
  spaces, CRLF, whole numbers and exponents; a BOM, blank lines and a missing final newline; a table without
  rows; more than 65,535 particles; a big-endian header and a header with a voxel size; a volume of which one
  block is fetched; a server without Range; stored and deflated zip members; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
