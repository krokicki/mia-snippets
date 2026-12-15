# star-scaled-points-mrc-volume-krokicki-366

A label only. Reads the particles of one **STAR table** and marks them on the grid of a **3D MRC tomogram** whose
voxels are **not the table's pixels**, as a `zyx` instance label of the tomogram's shape. Written for EMPIAR-11561
(GEM2-labelled Mito-EGFP in HeLa cells): 16 AreTomo tomograms published 4x binned, and one table per acquisition
whose coordinates count pixels half that size,

```
211206/tomograms/TS_016.mrc_aretomo.mrc   float32, zyx 500 x 1440 x 1022, 64,000 B extended header,
                                          cell 13.7 A over m = 1: 13.7 A voxels
211206/tomograms/211206.star              814 B, 9 particles of 2 tomograms
```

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

Y 1523.5 is past the tomogram's 1440 rows: read as voxels (`star-points-mrc-volume-krokicki-89`) the table is
refused. In 6.85 A pixels on 13.7 A voxels it is row 762.

A table holds positions, not voxels: it says where a particle's centre was found, not which voxels it covers.

## Urls

Two, in either order, told apart by their first bytes: the STAR table (text) and the MRC volume (binary: its
header has NUL bytes), normally the URL of the raw the label pairs with. Plain URLs or zip members; no globs. Of
the MRC only the 1024-byte header is read (one range request of `io`'s 1 MiB block; a server without Range has
the file staged whole), for `nx, ny, nz` and the voxel size. The table is read whole at open. The raw is bound
with `mrc-http-3`.

## The table

STAR in RELION's layout: `#` comment lines, `data_<name>` blocks, `loop_`, one `_name [#n]` line per column, then
one row per particle, its values separated by spaces or tabs (a value in quotes may hold spaces). Blank lines, a
BOM and CRLF line ends are accepted.

- The file must have **exactly one loop with the columns `_rlnCoordinateX`, `_rlnCoordinateY` and
  `_rlnCoordinateZ`**, found by name wherever they stand; other blocks and loops are passed over.
- **Which rows**: when the loop has `_rlnTomoName` (or, without it, `_rlnMicrographName`) and its rows name more
  than one tomogram, `tomogram` says whose rows are painted, by the name **the table** gives the tomogram. That
  need not be the file's name, and the snippet does not guess one from the other: these tables write
  `TS_016_aretomo.mrc` for the file `TS_016.mrc_aretomo.mrc`, and a table can name a tomogram that was never
  published (`220330.star` has 15 rows of `TS_010_aretomo.mrc`, which the server does not list).
- **Which scale**: `_rlnPixelSize` of the rows read, in A, when `scale` is not given. Nothing else is read.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read, so the
  harness can search a whole plane for a particle. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a particle holds its **1-based row number** in the loop (row 1 is the first line
  after the column lines; the numbers are those of the whole table, so the labels of two tomograms of one table
  share no id). Background means "no particle centre here": with `radius` 0 every voxel of a particle but one
  is background.
- **Voxel size**: the MRC header's (cell / m, A to nm), as `mrc-http-3` reports it, because the label is on that
  volume's grid; `None` when the header's cell is 0.

## Where a particle goes

```
column  x = floor((X - first_voxel) * scale_x + 0.5)
row     y = floor((Y - first_voxel) * scale_y + 0.5)     y_origin last_row:     ny - 1 - that
section z = floor((Z - first_voxel) * scale_z + 0.5)     z_origin last_section: nz - 1 - that
```

`scale` is tomogram voxels per table pixel. By default `scale_a = _rlnPixelSize / (the header's voxel size on
axis a)`, both in A: 6.85 / 13.7 = 0.5 here, 6.85 / 13.4804 = 0.5081 for the one tomogram of 220504. A stated
`scale` is used on all three axes. A whole coordinate names the centre of a pixel, `first_voxel` is the
coordinate of the first pixel's centre, and that centre is taken to be the centre of the tomogram's first voxel:
the two grids share their origin, as they do when a tomogram is binned by cropping its Fourier transform, and as
RELION and Warp divide coordinates by a binning factor. (Binning by averaging pixels would put the first voxel's
centre a quarter voxel further in at 0.5; nothing here measures a quarter voxel.) The position goes to the voxel
whose centre is nearest (.5 goes up). Rows and sections are those of the MRC as stored, i.e. of the array
`mrc-http-3` returns.

## Params, and how each is chosen

None needs `harness describe`. The three conventions are **required**, because a STAR table states none of them
and each wrong choice still gives a label of the right shape, mirrored or shifted. The binding decides them on
the data and says how in its `reasons`. A value that is not one of the choices raises an error that lists them; a
missing one is refused by the loader, by name.

- `tomogram` (optional): for a table with rows of several tomograms, the name whose rows are painted, as the
  table writes it. Open the label without it: the error lists the table's names with their row counts. So does
  the error of a name the table does not have.
- `scale` (optional, a number above 0): tomogram voxels per unit of the coordinates, when the default cannot be
  had or is not right. The errors that ask for it say what the files offer: a table without `_rlnPixelSize`
  (the loop's columns and the header's voxel size), rows with several or unusable pixel sizes (each value with
  its row count), a header whose cell is 0 (the table's pixel size). A table whose `_rlnPixelSize` is not the
  size of the pixels its coordinates count shows up as particles outside the volume, or is found by the
  measurement below; state the scale then, with the evidence.
- `y_origin`: `first_row` or `last_row`. `first_row`: Y counts from the first row the MRC stores. `last_row`: Y
  counts from the last (`row = ny - 1 - index`). Decide it by averaging the raw around the particles both ways:
  the right way shows the particle, the other is flat.
- `z_origin`: `first_section` or `last_section`, the same for Z and the stored sections. Decide it for each
  table: the tables of one deposition need not agree (below).
- `first_voxel`: `0` or `1`. It moves every mark by `scale` voxels, half a voxel at 0.5, which the averaged
  density of a few dozen particles in a binned tomogram does not resolve. Decide it from the program that wrote
  the table where that is known; otherwise measure where the density sits against the marks and say what the
  measurement can and cannot tell.
- `outside` (optional, default 0): how many of the rows read are known to lie outside the volume. With 0, a row
  outside refuses the table, since that is how a wrong scale, convention or tomogram shows. The error lists every
  such row with its coordinates and the voxel it lands on, and names the number to set; with `outside: N` exactly
  those rows are left out. A different count, or every row outside, is still refused.
- `radius` (optional, tomogram voxels, default 0). 0: a particle is its one voxel. `r > 0`: every voxel whose
  distance to a particle's voxel is `<= r` holds that particle's id, a ball `2r + 1` voxels across cut at the
  volume's faces; a voxel in reach of several particles takes the nearest, the lower id of two equally near. The
  table gives a position and **no size**, so a ball is the binding's choice of a mark that can be seen or trained
  on, not a segmentation.

**Measuring the conventions.** Read the raw (through `mrc-http-3`, or the file) in a window of 49 voxels a side
around each mark, subtract the volume's median and divide by its robust standard deviation, average the windows
over the particles, and take the figure `mean within 6 voxels of the mark - mean at 14 to 20 voxels`. Protein is
dark in these tomograms, so the right reading gives a clearly negative figure and every other reading (Y
mirrored, Z mirrored, X mirrored, X and Y swapped, another scale, random places on the same sections) gives
about 0. The offset at which the figure is lowest says where the density sits against the marks.

## Refused, at open

The whole table is checked at open; each error names the file and the line.

- **A particle outside the volume**, unless `outside` counts it: the error gives the grid, the scale used and
  where it came from, the coordinate range the volume allows, and each row outside with the voxel it lands on.
  All rows outside is refused whatever `outside` says.
- `outside: N` when the rows outside are not N (including none).
- No `_rlnPixelSize` column, several pixel sizes among the rows read, a pixel size that is not a number above 0,
  or a header without a voxel size, when `scale` is not given. A `scale` that is not a number above 0.
- No loop, or more than one, with the three coordinate columns: the error lists every loop of the file with its
  block, line, row count and columns. A column named twice.
- A row whose number of values is not the loop's number of columns; a coordinate that is not a finite number;
  text outside any loop; a table that is not UTF-8 text or is over 256 MiB.
- Rows of several tomograms without `tomogram`; a `tomogram` the table does not have, or one given for a table
  with no name column.
- Urls that are not exactly one text file and one MRC (the error shows how each starts); an MRC whose mode is not
  0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads).

## Binding it

One label per tomogram: `urls` the acquisition's table and the tomogram, `tomogram` the table's name for it,
`pairs_with` that tomogram's raw, `segmentation_type: instance` (each particle its own id; the binding schema has
no points type). With `radius` 0 a tomogram of 500 sections with a handful of particles has a marked voxel on
very few planes, and a crop drawn at random will rarely hold one.

## Known limits

- **Half a voxel.** `first_voxel`, and whether the two grids share an origin or an edge, move a mark by half a
  voxel or less at scale 0.5. Neither is measured here; the marks are within a voxel of the density (below).
- One scale and one convention for the rows read; a per-row pixel size is refused, not applied.
- The scale is a ratio of two stated sizes. The header's voxel size is a float32 (13.7 reads as 13.699999809),
  so a position that falls exactly between two voxels can go to either.
- Two particles in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). At 0.5 this is more likely than in a table of the tomogram's own voxels.
- Only positions; a STAR table's orientations, scores and any other column are not read.
- STAR beyond what these programs write is not read: `;` multi-line text values, `save_` frames, a quote inside
  a quoted value.
- Only an MRC gives the grid. One table and one volume per label: no globs.
- The particles are kept in memory and a read looks at each particle near its region, in a Python loop: fine for
  the thousands of picks a tomogram has, slow for millions.

## Tested on

`examples/empiar-11561-gem2-mito-egfp-hela-cryoet.yaml`: the 16 tomograms the server lists, each with
`mrc-http-3`, and one label per tomogram from its acquisition's table (108 of the five tables' 123 rows; the
other 15 are `220330.star`'s rows of a `TS_010` that is not on the server). Every label has `first_voxel: 0`, `y_origin:
first_row`, `z_origin: first_section`, `radius: 9` and no `scale`; `TS_007` of 220720 has `outside: 1`.

All 16 headers and the five tables were read. 15 tomograms are 1022 x 1440 x 500 at 13.7 A (scale 0.5); the one
of 220504 is 958 x 926 x 500 at 13.4804 A (scale 0.50815), while its table says 6.85 A like the others.

**The conventions, measured on one tomogram of each acquisition** as described above, with a ball of 9 voxels
(the particle is a hollow shell, below). 220504 was fetched whole (1,774,281,024 B); of the others only the
sections around the particles, by range. Figures are in robust standard deviations of the tomogram; `n` is the
particles whose window lies inside the volume.

| read as | 211206 TS_019 | 220330 TS_017 | 220504 TS_..._030 | 220506 TS_037 | 220720 TS_007 |
|---|---|---|---|---|---|
| n | 8 | 2 | 19 | 12 | 34 |
| `first_row`, `first_section` | **-0.21** | **-0.20** | **-0.65** | **-0.52** | **-0.33** |
| `last_row`, `first_section` (y mirrored) | +0.04 | +0.04 | +0.10 | -0.01 | +0.00 |
| `first_row`, `last_section` (z mirrored) | +0.01 | -0.02 | +0.02 | -0.03 | -0.02 |
| `last_row`, `last_section` | -0.01 | +0.10 | -0.00 | -0.02 | +0.00 |
| x mirrored | -0.03 | +0.02 | +0.07 | -0.02 | -0.00 |
| x and y swapped | -0.05 | +0.02 | +0.01 | -0.01 | +0.01 |
| random places on the same sections, 20 draws | -0.04 to +0.03 | -0.07 to +0.13 | -0.12 to +0.05 | -0.06 to +0.02 | -0.03 to +0.03 |

Every one of the 75 particles is darker than its surroundings on its own (-0.02 to -0.83). 220330 rests on two
particles, -0.26 and -0.14. The Z values of `220506.star` end in the complements of the fractions the other
tables' coordinates end in (`.8738...` for `.1261...`), as if written as N - Z; they still read `first_section`.

- **The scale**, on 220504, where the table's pixel is not half the voxel:

  | scale | 0.49 | 0.495 | 0.5 | 0.504 | **0.50815** | 0.512 | 0.516 | 0.52 | 0.53 |
  |---|---|---|---|---|---|---|---|---|---|
  | figure | +0.10 | +0.04 | -0.19 | -0.45 | **-0.65** | -0.44 | -0.20 | -0.04 | +0.03 |

  The table's `_rlnPixelSize` over the header's voxel size is the scale the density is at; 0.5 is not.
- **The particle**: the average is a hollow shell. By 1-voxel shells from the mark, on TS_007: -0.06 -0.14 -0.18
  -0.19 -0.06 -0.05 -0.31 **-0.54** -0.38 -0.05 +0.02; on 220504: -0.45 -0.57 -0.45 -0.32 -0.26 -0.36 -0.66
  **-0.81** -0.52 -0.21 -0.15 -0.09 +0.02. Darkest 7 voxels out, dark to 9 or 10: a cage about 25 nm across,
  hence the binding's `radius: 9`.
- **Where the density sits against the marks** (the offset with the lowest figure, and the centre of the offsets
  within a fifth of it), `first_voxel: 0`:

  | tomogram | lowest at (z, y, x) | centre (z, y, x) |
  |---|---|---|
  | 211206 TS_019 | (-1, 0, 0) | (-0.99, +0.36, +0.09) |
  | 220504 | (-1, 0, 0) | (-0.25, +0.50, -0.45) |
  | 220506 TS_037 | (-1, 0, 0) | (-1.65, +0.10, +0.29) |
  | 220720 TS_007 | (-1, 0, 0) | (-0.64, -0.27, -0.02) |

  In x and y the marks are on the density to half a voxel, which is also what `first_voxel: 1` would move them
  by: 0 fits a little better and is not proven. In z the density is 0.3 to 1.7 sections below the marks in all
  four. No param takes that out; it is well inside the ball, and a tomogram's z is its least resolved axis.
- **The row outside**: row 32 of `220720.star` (line 41, `TS_007_aretomo.mrc 6.85 239.931 3920.931 364.126`)
  lands on row 1960 of 1440 under every reading. Without `outside` the label is refused and the error says `row 32
  on line 41: X 239.931, Y 3920.93, Z 364.126 -> voxel x 120, y 1960, z 182 ... params.outside: 1 leaves exactly
  these rows out`. No other table has a row outside.
- **Harness.** `smoke` ok from an empty cache: 16 raws and 16 labels of matching shapes, 17,836,233 bytes
  fetched (one 1 MiB block per tomogram, shared by its raw and its label, a second block of the first
  tomogram for smoke's patch, and the five tables); the warnings are
  the label dtype, which the record gives as `float64`. `crop --n 4` made 4 crops (25,176,265 bytes): the two
  aimed at an annotation hold particles 20, 21 and 22 of TS_007 on section 149 (436 pixels) and particle 19 of
  220504 on section 321 (111 pixels), the raw darker inside the balls than outside (PNG means 31,436 against
  33,050 and 30,910 against 34,080); the other two are drawn anywhere, as the harness does for every second
  crop, and hold none. `verify` reports only `crop.json has no licence`: the Record block of the issue has no
  licence field.
- **Synthetic files** over the harness's local range server (113 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for the eight combinations of `first_voxel`, `y_origin` and
  `z_origin`, scales from the table and stated (0.5, 0.508, 1, 2) and radius 0 and 2; rows of the real table on a
  grid of the real size; a header with another voxel size on each axis, `cell / m` with `m = n`, big-endian;
  `scale` without a pixel size column and without a voxel size; `tomogram` by either name column; `outside`
  with the right and the wrong count, and all rows outside; the faces of the volume; both url orders; BOM, CRLF,
  tabs and a missing final newline; columns in another order beside other blocks and quoted values; a table
  without rows; more than 65,535 particles; a volume of which one block is fetched; a server without Range;
  stored and deflated zip members; and every error named above.

Not tested on real data: `scale` stated, `last_row`, `last_section`, `first_voxel: 1`, a table with
`_rlnTomoName`, and a volume without a voxel size; the published binding uses none of them.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
