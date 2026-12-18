# star-points-drop-outside-mrc-volume-i658

Reads the points of one **STAR table** and marks them on the grid of a **3D MRC tomogram**, as a `zyx` instance
label of the tomogram's shape. It marks points exactly as `star-points-scaled-mrc-volume-i421` does when that
snippet is given the two files' own urls (the parser, the painting and the params `scale`, `first_voxel`,
`y_origin`, `z_origin`, `tomogram`, `origins`, `id_column`, `radius` are that snippet's), and does one thing it
cannot:

- **rows that lie outside the volume can be left out** (`drop_rows`), where i421 refuses the whole table.

It is narrower in two ways: it does not read an EMPIAR entry through its page, and it does not read the
volume's voxels (bind the raw with `mrc-http-3`).

Written for EMPIAR-11561: 16 AreTomo tomograms (bin 4, float32, `zyx` 500 x 1440 x 1022; 500 x 926 x 958 in
220504) in five acquisitions, each with one table of GEM2 particle positions for all of its tomograms:

```
data_

loop_
_rlnMicrographName #1
_rlnPixelSize #2
_rlnCoordinateX #3
_rlnCoordinateY #4
_rlnCoordinateZ #5
TS_016_aretomo.mrc 6.85 621.1261341605839 1523.5411341605839 370.73613430656934
TS_019_aretomo.mrc 6.85 823.3211341605839 784.931134160584 506.1261343065693
```

Row 32 of `220720.star` (line 41: X 239.931, Y 3920.93, Z 364.126, tomogram `TS_007_aretomo.mrc`) has a Y beyond
the volume under every reading (1440 rows are 2880 table pixels). The rows before and after it have Y 2016.3
and 2010.9, which does not show what the row should have been, so it is left out, not corrected.

A table holds positions, not voxels: it says where a centre was found, not which voxels the object covers.

## Urls

Exactly two, in either order, told apart by their first bytes: the STAR table (text) and the MRC volume (binary:
its header has NUL bytes). Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read
(one range request of `io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz`
and the voxel size; the table is read whole at open.

## The table

STAR in RELION's layout: `#` comment lines, `data_<name>` blocks, `loop_`, one `_name [#n]` line per column, then
one row per point, its values separated by tabs or spaces. Blank lines, a BOM and CRLF line ends are accepted.

- The file must have **exactly one loop with the columns `_rlnCoordinateX`, `_rlnCoordinateY` and
  `_rlnCoordinateZ`**, found by name; other blocks and loops are passed over.
- Beside them only the columns a param names are read: `_rlnTomoName` or `_rlnMicrographName` (`tomogram`),
  `_rlnOriginX/Y/Z` (`origins`) and the `id_column`. **`_rlnPixelSize` is not read**: nothing in a table is
  trusted to state the scale (in 220504 it is wrong against the volume, see "Tested on").
- A row's number is its 1-based place in that loop, counted through the whole loop whatever `tomogram`
  selects. Errors, `drop_rows` and the ids all use it.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read. `read`
  paints the region it is asked for and keeps nothing.
- **Values.** 0 for background, which means "no point here". A point holds its row number, or with `id_column`
  the whole number its row has in that column. A dropped row's number is simply not in the label.
- **Voxel size**: the MRC header's (cell / m, Å to nm; 1.37 nm in the tested files, 1.34804 nm in 220504), as
  `mrc-http-3` reports it for the raw. `scale` does not change it.
- `n_points` is the number of rows marked and `dropped` the row numbers left out (attributes of the opened
  array; the harness does not show them, the binding states the rows and the snippet checks them).

## Where a point goes

With `C` a coordinate, less the row's `_rlnOrigin` on that axis when `origins` is `subtract`:

```
column  x = floor((C_x - first_voxel) * scale + 0.5)
row     y = floor((C_y - first_voxel) * scale + 0.5)     y_origin last_row:     ny - 1 - that
section z = floor((C_z - first_voxel) * scale + 0.5)     z_origin last_section: nz - 1 - that
```

Rows and sections are those of the MRC as stored, i.e. of the array `mrc-http-3` returns. A row is **outside**
when one of the three indices is below 0 or not below `nx`, `ny`, `nz`.

## Params, and how each is chosen

None needs `harness describe`. Four are required, because a STAR table states none of them and each wrong choice
still gives a label of the right shape, misplaced or mirrored. The binding decides them on the data and says
how in its `reasons`.

- `scale` (> 0): voxels of the bound volume per unit of the table's coordinates. Take it from the deposit: the
  pixel size it states for the table, divided by the voxel size in the volume's MRC header (6.85 Å / 13.7 Å =
  0.5 here). Check it on the raw (below): a scale 1.6 % off moves marks by up to 15 voxels at the far end of a
  volume. A scale too large is refused at open with each coordinate's range and the largest scale that holds
  them all; a scale too small is not refused.
- `first_voxel`: `0` or `1`, the coordinate of the first voxel the table counts. The two readings are `scale`
  voxels apart. Measure it as below, or take it from the program that wrote the table.
- `y_origin`: `first_row` or `last_row`; `z_origin`: `first_section` or `last_section`. Decide them on the raw:
  the right reading puts the marks on the picked structure, the others are flat. The tables of one deposit may
  differ, so decide per table.
- `tomogram`: for a table with rows of several tomograms, the name whose rows are painted. The error of a table
  that needs it lists the names with their row counts (`'TS_007_aretomo.mrc' (35 rows)`); the name is the
  table's, not the file's (`TS_007_aretomo.mrc` for `TS_007.mrc_aretomo.mrc` here).
- `drop_rows` (a list of row numbers): **the rows that lie outside the volume**, left out of the label. Open
  the label without it first. A table with a row outside is refused, and the error lists every such row and
  the list to give:

  ```
  .../220720/tomograms/220720.star: 1 of its 35 rows of tomogram 'TS_007_aretomo.mrc' lie outside the 1022 x
  1440 x 500 voxels (x, y, z) of .../TS_007.mrc_aretomo.mrc with scale 0.5 and first_voxel 0: row 32 on line 41
  (X 239.931, Y 3920.93, Z 364.126). The rows of tomogram 'TS_007_aretomo.mrc' have X from 239.931 to 1386.32,
  Y from 282.931 to 3920.93, Z from 258.126 to 626.931, so no scale above 0.3672 holds them all. Either the
  table is in voxels of another binning of this volume (...), or it is of another tomogram, or first_voxel is
  wrong, or these rows are not points of this volume. Only in the last case, leave them out with
  params.drop_rows: [32] (every row outside, and no other; 34 rows are then marked)
  ```

  Give the list only when the other causes are ruled out: the scale is the deposit's, and the remaining rows
  are on the structure in the raw. The snippet holds the binding to it:
  - a named row that is **inside** the volume is refused (drop_rows cannot remove a point that can be marked);
  - a named row that is not among the selected rows (another tomogram's, or past the table's end) is refused,
    with the selection's row numbers;
  - a row outside that is **not named** is refused, as without the param;
  - it is for stray rows: more than 20 rows outside, or half the rows or more, are refused whatever is named,
    since that is a wrong scale or volume.

  So a label that opens marks exactly the selected rows less the named ones, and no row is moved.
- `origins` (`ignore` or `subtract`), `id_column`, `radius`: as in i421. `origins` is required when the table
  has `_rlnOriginX/Y/Z`; `id_column` names a column of whole numbers from 1 used as ids; `radius` marks a ball
  of that many voxels around each point (the table gives no size, so that is the binding's choice of mark).

## Refused, at open

- A row outside the volume that `drop_rows` does not name; a `drop_rows` entry that is inside, or not a selected
  row; `drop_rows` that is not a list of different whole numbers from 1.
- Anything but two urls, one text and one MRC; an MRC whose mode is not 0, 1, 2, 6 or 12 or whose axis order is
  not 1 2 3 (what `mrc-http-3` reads).
- A `scale`, `first_voxel`, `y_origin` or `z_origin` that is missing or not one of the choices (the error lists
  them).
- No loop, or more than one, with the three coordinate columns (the error lists the file's loops and columns);
  a column named twice; a row whose number of values is not the loop's; a coordinate that is not a finite
  number; text outside any loop; a table that is not UTF-8 text or is over 256 MiB.
- Rows of several tomograms without `tomogram`; a `tomogram` the table does not have (the error lists the
  names), or one given for a table with no name column.
- A table with `_rlnOriginX/Y/Z` and no `origins`; `origins: subtract` without them; an `id_column` the table
  lacks or a value in it that is not a whole number from 1.

## Binding it

One label per tomogram, `urls: [<table>, <volume>]`, `pairs_with` the raw of that volume (`mrc-http-3`),
`segmentation_type: instance` (the binding schema has no points type).

## Known limits

- **Dropping is by row number.** A table edited upstream so that its rows shift is refused (the named row is then
  inside, or another is outside), not silently re-read.
- A scale such as 0.508145 is not exact in binary: a position within rounding error of a half-voxel boundary may
  go either way. `scale` is one number for the three axes.
- A mark is the voxel nearest the position; with `radius` 0 a 25 nm particle is one voxel.
- Two points in one voxel: the lower id keeps it. Not seen in the tested tables.
- `origins` knows only `_rlnOriginX/Y/Z` (RELION up to 3.0), not `_rlnOriginXAngst`.
- STAR beyond what these programs write is not read: `;` multi-line values, `save_` frames.
- Only an MRC gives the grid. One table and one volume per label. No EMPIAR page as url (i421 has that).
- `origins`, `id_column`, `radius`, `first_voxel: 1`, `last_row` and `last_section` were tested on synthetic
  files only; the published binding uses none of them.
- The points are kept in memory and a read looks at each point near its region in a Python loop.

## Tested on

`examples/empiar-11561-gem2-mito-egfp-hela-cryoet.yaml`: the 16 tomograms as raws (`mrc-http-3`) and 16 labels,
one per tomogram, 108 rows of the five tables; 107 are marked and one is dropped. The 15 rows of `220330.star`
named `TS_010_aretomo.mrc` have no deposited tomogram and are not bound.

**The conventions were measured on all 16 tomograms**, each downloaded whole (46 GB in all) outside the harness.
GEM2 particles are compact and dense, about 25 nm (18 voxels). Each tomogram was binned by 2 (2.74 nm) and
filtered: the mean within 4 binned voxels minus the mean at 6 to 9, in units of that filter's standard deviation
over the volume ("sd"; density is dark, so a particle is negative). Then, for each of the 8 readings (x, y, z
mirrored or not; x mirrored is a control, no param does it), the filter's values at the table's positions were
summed and divided by √n, **for every translation of the whole point set at once** (a cross-correlation by FFT),
in sd of that sum over all translations. A right reading is strongly negative at zero shift and nowhere else;
the method assumes no shift.

| acquisition | tomogram | rows marked | as stored, zero shift (sd) | as stored, lowest over all shifts: value at shift (z, y, x), binned voxels | the 7 mirrored readings at zero shift (sd) | filter at the marks: mean (sd), share below -1 sd | density - position (z, y, x), voxels | distance with first_voxel 0 / 1 |
|---|---|---|---|---|---|---|---|---|
| 211206 | TS_016 | 1 | **-6.8** | -50.0 at (-43, -311, 51) | -0.7 to +0.5 | -5.06, 100 % | (-0.78, -0.82, -0.51) | 1.24 / 0.42 |
| 211206 | TS_019 | 8 | **-8.9** | -23.4 at (-68, 164, -117) | -2.3 to +1.9 | -3.04, 100 % | (-0.05, -0.00, -0.07) | 0.08 / 0.80 |
| 220330 | TS_008 | 3 | **-8.0** | -10.1 at (-43, 177, -45) | -2.4 to +1.9 | -4.45, 100 % | (+0.10, +0.29, +0.11) | 0.33 / 1.17 |
| 220330 | TS_017 | 2 | **-4.4** | -11.8 at (-24, -51, -202) | -0.5 to +2.6 | -3.72, 100 % | (+0.23, +0.19, +0.84) | 0.89 / 1.67 |
| 220504 | TS_2022_05_04_030 | 21 | **-19.4** | -19.4 at (0, 0, 0) | -1.7 to +3.0 | -4.18, 95 % | (-0.02, +0.05, -0.21) | 0.21 / 0.78 |
| 220506 | TS_013 | 3 | **-8.0** | -12.0 at (-7, -143, -186) | -0.0 to +1.2 | -4.63, 100 % | (-0.08, -0.33, +0.20) | 0.39 / 0.83 |
| 220506 | TS_036 | 1 | **-4.0** | -34.1 at (33, -151, -3) | -4.2 to +1.2 | -4.15, 100 % | (+0.22, -0.05, +0.20) | 0.31 / 1.10 |
| 220506 | TS_037 | 12 | **-20.1** | -20.1 at (0, 0, 0) | -1.6 to +0.5 | -5.84, 100 % | (-0.17, +0.21, +0.15) | 0.31 / 1.02 |
| 220506 | TS_038 | 6 | **-10.7** | -11.7 at (-58, 58, -96) | -0.9 to +2.1 | -4.22, 100 % | (-0.14, +0.23, -0.28) | 0.39 / 0.84 |
| 220506 | TS_041 | 1 | **-2.5** | -28.0 at (9, -341, 220) | -1.5 to +0.8 | -2.54, 100 % | (-0.63, +0.02, +0.73) | 0.97 / 1.34 |
| 220720 | TS_001 | 4 | **-5.9** | -9.5 at (-80, 202, 146) | -2.7 to +0.7 | -3.02, 75 % | (-0.34, -0.07, +0.13) | 0.37 / 0.78 |
| 220720 | TS_002 | 2 | **-6.2** | -27.3 at (-33, -63, -68) | -1.3 to +0.7 | -4.68, 100 % | (-0.02, -0.14, +0.15) | 0.20 / 0.88 |
| 220720 | TS_006 | 5 | **-9.1** | -14.1 at (-23, 109, 203) | -3.2 to +0.6 | -3.97, 100 % | (-0.04, -0.02, +0.02) | 0.05 / 0.84 |
| 220720 | TS_007 | 34 | **-19.8** | -19.8 at (0, 0, 0) | -1.7 to +0.5 | -3.44, 97 % | (-0.08, -0.08, +0.02) | 0.12 / 0.79 |
| 220720 | TS_008 | 3 | **-7.5** | -10.6 at (14, 292, 11) | -1.6 to +1.5 | -4.49, 100 % | (-0.18, -0.02, +0.28) | 0.33 / 0.97 |
| 220720 | TS_017 | 1 | **-3.5** | -17.7 at (12, -18, 210) | -1.6 to +1.2 | -3.46, 100 % | (+0.06, -0.10, +0.50) | 0.51 / 1.21 |

- **`y_origin: first_row`, `z_origin: first_section`, for every acquisition.** Read as stored, the marks are on
  dark blobs at zero shift in every tomogram; every mirrored reading is within noise at zero shift (the last
  column). Where a tomogram has 12 or more points (TS_037 of 220506, TS_007 of 220720, 220504) zero shift as
  stored is the lowest value over all translations of all 8 readings. Tomograms with 1 to 8 points are weaker
  alone (one point is one blob) and agree. With few points the lowest value anywhere is a single darker
  object elsewhere in the volume (ice, the lamella's edge), not another placing of the particles.
- **220506 is not mirrored in z.** Its Z values have the complementary fractional parts of the other tables
  (.874, .069, .264, .459, .679 against .126, .321, .516, .541, .736, .931), which suggested Z written as a
  constant minus z. On the raw it is not: as stored against z mirrored, at zero shift, TS_013 -8.0 / +0.6 sd (3), TS_036 -4.0 / -4.2 sd (1), TS_037 -20.1 / -1.6 sd (12), TS_038 -10.7 / -0.5 sd (6), TS_041 -2.5 / -1.5 sd (1). The filter at TS_037's 12 marks averages -5.84 sd as stored (below -1 sd at 100 %) and -0.21 sd z mirrored (17 %)
- **`scale: 0.5`** for the four K3 acquisitions (table 6.85 Å, header voxel 13.7 Å), and **`scale: 0.508145`
  for 220504** (6.85 / 13.4804, its header's voxel; README.md: K2, 3.3701 Å/px). With 0.5 the 21 points of 220504
  give -5.6 sd at zero shift and their lowest, -15.9 sd, shifted by (z, y, x) = (1, 2, 3) binned voxels; with 0.508145, -19.4 sd at zero shift, the lowest over all translations. At full resolution the density sits (-0.06, +0.60, +1.44) voxels (z, y, x) from the positions with 0.5 (filter at the marks -1.37 sd) and (-0.02, +0.05, -0.21) with 0.508145 (-4.18 sd). So the table's coordinates are in 6.85 Å units as it says, and the volume's voxel is 13.4804 Å.
- **`first_voxel: 0`.** At full resolution, for each mark at least 16 voxels inside the volume, the centre of
  mass of the density (the raw smoothed over 2 voxels, below the median at 11 to 13 voxels) within 9 voxels of
  the position was taken; "density - position" is its mean over the marks, read with 0. With 1 the positions
  are `scale` voxels lower on each axis. density - position (z, y, x) is (-0.09, +0.01, +0.01) +- (0.03, 0.04, 0.04) over 106 marks, 0.09 voxel from the positions read with 0 and 0.83 with 1; by acquisition: 211206 (-0.13, -0.09, -0.12) +- (0.11, 0.17, 0.14) over 9 marks, 0.20 voxel from the positions read with 0 and 0.67 with 1; 220330 (+0.16, +0.25, +0.40) +- (0.15, 0.04, 0.20) over 5 marks, 0.50 voxel from the positions read with 0 and 1.34 with 1; 220504 (-0.02, +0.05, -0.21) +- (0.08, 0.11, 0.12) over 20 marks, 0.21 voxel from the positions read with 0 and 0.78 with 1; 220506 (-0.15, +0.13, +0.07) +- (0.06, 0.07, 0.09) over 23 marks, 0.21 voxel from the positions read with 0 and 0.91 with 1; 220720 (-0.10, -0.08, +0.06) +- (0.04, 0.05, 0.06) over 49 marks, 0.14 voxel from the positions read with 0 and 0.81 with 1. Over all tomograms 0 is nearer; the tomograms with fewer than
  5 marks are noise on their own.
- **`drop_rows: [32]`** on TS_007 of 220720: 35 rows, 34 marked, row 32 dropped. The 34 are on particles (the
  table above), so the table fits this volume and row 32 is a stray row. Every other row of the five tables is
  inside its volume: the 15 other labels open without the param, and with `drop_rows: [32]` they are refused.
- No `radius`: a table states positions and no size.

**Harness.** `harness smoke` on the example binding, the job granted `ftp.ebi.ac.uk`: ok, 16 raws and 16 labels
opened, each label on its raw's grid (500 x 1440 x 1022; 500 x 926 x 958 for 220504), 17,836,233 bytes fetched;
its 16 warnings are the label dtype (`uint16`, where the record gives the tables' `float64`); no errors.

**The real tables**, each read through this snippet with its tomogram's header, as the binding gives them: 107
rows marked in 16 labels. `211206.star` with `TS_019`: 8 points on 8 voxels, ids 2 to 9 (its rows in the table),
nothing dropped. Then `220720.star` with `TS_007`: 34 points on 34 voxels, ids 12 to 46 without 32, `dropped`
`[32]`; without `drop_rows` it is refused with the error quoted above. Each of the other 15 labels, given
`drop_rows: [32]`, is refused (`params.drop_rows names [32], ...`: not a row of that tomogram, or inside).

**Synthetic files** (behind a stand-in for `io`; not part of this directory, since a snippet PR adds nothing
outside it): a table of two tomograms with rows outside the volume in Y and in X, read whole and on 4 regions
against an independent painting, both url orders; `drop_rows` unsorted; the error without it (every row outside
listed, with the list to give); a named row inside, a named row of the other tomogram, a row number past the
table, an outside row not named, 7 malformed values; a scale that puts most rows outside (refused, drop_rows not
offered, and refused when given); the 8 combinations of `first_voxel`, `y_origin` and `z_origin`, where the row
at X 79.2 of 40 columns is outside counted from 0 and inside counted from 1; `radius`; `id_column` and `origins:
subtract` with a dropped row, a row inside only because its origin is subtracted; a big-endian header. On tables
with no row outside, 96 param sets (2 tomograms, 3 scales, both first voxels, the 4 mirrorings, radius 0 and 3)
give the same voxels as i421's two-url form, and 10 wrong params the same errors.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
