# track-tsv-points-z-step-tiff-stack-i921

A label only. Reads the cells of **one frame** of a **track table with a header line whose z is not a plane
index** and marks them on the grid of the **TIFF z-stack of that frame**, as a `zyx` instance label of the stack's
shape. Written for issue 921 (Zenodo 6460303, three confocal recordings of *C. elegans* embryos with curated nuclei
tracks), whose raw is read by `tiff-zip-member-timepoint` and whose tracks no snippet read:

```
mskcc_confocal.zip (Zenodo, 26 GB, members stored)
  mskcc-confocal/mskcc_confocal_s<k>/images/mskcc_confocal_s<k>_t<NNN>.tif   one stack per frame, 41 x 512 x 512 uint16
  mskcc-confocal/mskcc_confocal_s<k>/tracks/tracks.txt                       the nuclei, every frame, 10 columns
  mskcc-confocal/mskcc_confocal_s<k>/tracks/tracks_polar_bodies.txt          the polar bodies, 9 columns

  sample  frames      tracks.txt: rows, frames, cells a frame, z   tracks_polar_bodies.txt
  1       t000..t399  129,879 rows, t 0..399, 2 to 605, 40..180    493 rows, t 0..401, 1 or 2
  2       t000..t399  114,937 rows, t 0..375, 2 to 610, 50..190    511 rows, t 0..399, 1 to 3
  3       t000..t399  111,175 rows, t 0..369, 2 to 607, 47..190    473 rows, t 0..399, 1 to 4
```

The tables have the columns of `track-tsv-points-tiff-stack-i831` (the diSPIM deposit of the same authors, Zenodo
6460375), which reads `z` as a plane. Here the stacks have 41 planes and `z` runs to 190, so that snippet refuses
every frame. A table holds positions, not voxels: where a nucleus's centre was annotated and how large the
annotation tool drew it, not which voxels the nucleus covers.

## Urls

**Exactly two: the table and the stack**, in either order. They are told apart by their first bytes (a TIFF starts
`II*` or `MM*`), not by their names. Bind the stack the paired raw entry reads, so the label has the raw's grid.
No globs; one frame and one table per entry (the nuclei and the polar bodies of a sample are two tables, each with
its own `cell_id`s from 0, so they are two labels and cannot be marked together).

- **The stack** gives its planes, rows and columns and never a pixel: tifffile's first series, which must be the
  planes of one grey channel at one frame (`zyx` after axes of length 1 are dropped; a file with a time or a
  channel axis is refused with its axes). These files are MetaMorph stacks whose IFD for a page lies after that
  page's pixels, so counting the pages touches every 1 MiB block of the file through `io`: 21.7 MB, the same blocks
  `tiff-zip-member-timepoint` reads to open the file for the raw, so nothing more in a job that opens both.
- **The table** is read whole at open, by range when the file allows it and staged when it does not (a deflated
  member): 5.8 to 6.8 MB for a `tracks.txt` here, once per job through `io`'s cache.

## The table

Tab-separated text. The **first line names the columns**, and every line after it is one cell at one frame:

```
t    z      y      x      cell_id  parent_id  track_id  radius  name  div_state
0    95.0   215.0  255.0  0        -1         0         13.5    AB    1
```

Columns are found **by name**, in any order: `t`, `z`, `y`, `x` and `cell_id` must be there, `radius` is read
only for `radius_scale`, and every other column (`parent_id`, `track_id`, `name`, `div_state`, any further one) is
not read. `t` is a whole number from 0, `z y x` are finite numbers, `cell_id` a whole number from 0. Every line has
as many tab-separated fields as the header. A BOM, CRLF line ends and blank lines are accepted. Anything else (no
header line, commas, a short line, a `cell_id` below 0) raises an error that names the line and what it holds; a
file that starts with numbers is said to be a headerless table, which `linajea-track-points-zarr3-zip-i646` reads.

## Where a cell goes

- **`t` is the frame number of the image file**: both count from 0, so the rows with `t` 100 belong on
  `..._t100.tif` (the deposit's README: the MaMuT files count frames from 0 and the `.txt` tables are their copies).
- **`y` and `x` are a row and a column** of the stack, a voxel's centre at its index, each rounded to the nearest
  whole number (`floor(v + 0.5)`).
- **`z` is not a plane.** All three coordinates are in pixels of the plane (the MaMuT copy of the tracks declares
  `spatialunits="pixels"`), and the planes are `z_step` pixels apart: 5 here, planes 0.75 um apart of 0.15 um
  pixels (the deposit's README and the record). Nearly every `z` of a `tracks.txt` is a multiple of 5 (127,555 of
  sample 1's 129,879 rows).
- **The table counts planes from 1**, so a cell's plane, counted from 0 as the stack's pages are, is
  **`z / z_step - first_plane`** with `first_plane` 1: `z` 95 is plane 18, not 19. The tables were made from
  StarryNite files curated in AceTree, which number planes from 1: the row `AB` of `tracks/nuclei/t001-nuclei` has
  z 19.0 and a diameter of 27, and the table's row has z 95.0 (19 x 5) and radius 13.5. The plane is rounded to
  the nearest like the row and the column; a `z` half-way between two planes goes up (428, 291 and 384 rows of the
  three `tracks.txt`, positions AceTree interpolated).

Measured on the pixels, through tifffile's reading of the same stacks. For each cell, the raw's mean in a disk of
half its radius about its y, x, plane by plane; the plane where that is highest, against `z / 5`:

| stack | cells | highest at z/5 − 2 | at z/5 − 1 | at z/5 | fitted peak − z/5, mean (median) |
|---|---|---|---|---|---|
| sample 1, t100 | 87 | 14 | **57** | 13 | −1.09 (−1.05) |
| sample 2, t100 | 80 | 7 | **53** | 19 | −0.88 (−0.79) |
| sample 3, t100 | 84 | 17 | **59** | 8 | −1.10 (−1.11) |
| sample 1, t250 | 502 | 63 | **377** | 24 | −1.09 (−1.08) |
| sample 1, t399 | 603 | 72 | **369** | 29 | −1.12 (−1.10) |

The mean profile of sample 1 at t100 over `z / 5` − 3 to + 1 is 0.73, 0.92, **0.99**, 0.91, 0.73 of its maximum:
symmetric about `z / 5 − 1`. And the mean of the raw at the marked voxels, above the stack's median (2161 to 2206):

| stack | at the marks (z/5 − 1) | at z/5 | at z/5 − 2 | y and x swapped | 2000 random voxels of the cells' box | rows of t − 1, t + 1 on this stack |
|---|---|---|---|---|---|---|
| sample 1, t100 | 591 | 540 | 542 | 133 | 125 | 524, 545 |
| sample 2, t100 | 658 | 665 | 579 | 118 | 125 | 402, 439 |
| sample 3, t100 | 662 | 578 | 604 | 164 | 135 | 494, 506 |
| sample 1, t250 | 2038 | 1744 | 1811 | 758 | 567 | 1915, 1878 |
| sample 1, t399 | 2202 | 1884 | 1921 | 967 | 603 | 2068, – |

In the plane the raw's centroid inside each cell's disk is within 0.05 pixels of the mark in y and within 0.5 in
x (0.04, 0.48, 0.46 and 0.00 on the first four stacks), so `y` and `x` are indices from 0. A plane is 0.75 um and a
nucleus a few planes deep, so a label read with `first_plane` 0 still lands inside most nuclei, one plane
off their centres (sample 2 at t100 does not tell the two apart by the mean, but does by the peaks).

## The array

- **Axes** `zyx`, shape the stack's planes, rows and columns. Access `plane`: a plane costs no bytes once the
  table is read, so the harness can search a whole plane for a cell. `read` paints the region it is asked for and
  keeps nothing.
- **Values.** 0 for background; a cell holds **`cell_id + 1`**. The tables number their rows from 0 (`cell_id` 0
  is the cell `AB` of sample 1's first frame), and 0 is the label's background, so every id is shifted by one: the
  table's row for a painted value v is the one with `cell_id` v − 1, and a daughter's `parent_id` + 1 is its
  mother's value in the frame before. A `cell_id` names one cell at one frame (it is unique over a whole table), not
  a cell through time; `track_id` and `name` are not painted. Background means "no annotated centre here".
- **dtype** `uint16`, or `uint32` when the table's largest `cell_id` + 1 passes 65,535 (every `tracks.txt` here;
  the polar bodies' tables are `uint16`): decided by the whole table, so every frame of a table has the same type.
- **Voxel size**: what the stack's header says in a form the raw's snippet reads (OME `PhysicalSize*`, or ImageJ's
  `unit` with the resolution tags and `spacing`), so the label reports what the raw reports: `None` for these
  stacks. Their MetaMorph description is not taken: its `z-position`s are 0.75 um apart, as the deposit says, but
  its `spatial-calibration-x` is 1.72016 um under a `5x` magnification setting, against 0.15 um in the deposit's
  README, which is why `z_step` cannot come from the file.

## What is refused

- **A missing `z_step`**: the error gives the table's z range, the whole number its z values are multiples of
  where there is one, the stack's planes, and the steps that put every row of the table on a plane
  (`its z runs 40 to 180 over 129879 rows, 127555 of them multiples of 5; ... has 41 planes ..., and with
  first_plane 1 every row of the table is on a plane of it for a z_step above 4.34 and up to 80`).
- **A row at the frame outside the stack**, not dropped and not clipped: the error counts them, names the first
  with its line and its plane, and repeats the above. No row of any frame of the six tables is outside its stack
  with `z_step` 5 (planes 5.7 to 37 of 0..40).
- **A table without a row at the frame** (the tracks end before the stacks do: sample 2 has stacks to t399 and
  nuclei to t375): the error lists the frames the table has rows at.
- **A `t` that is not the stack's frame number** (`params.t` 100 with `..._t101.tif`).
- **A table and a stack of two samples**, where the urls are `<sample>/tracks/<file>` and
  `<other sample>/images/<file>` of one zip, as in this deposit. Other layouts are not judged by their paths.
- **A `cell_id` on two rows of the frame**, and **two cells in one voxel**: one would be lost. Neither happens in
  any frame of the six tables.

## Params, and how each is chosen

None needs `harness describe`.

- **`z_step`** (required): the stack's plane spacing over its pixel size, from the record's `voxel_size_nm`
  (750 / 150 = 5) or the deposit's README. Neither file states it. It is checked against the files: a step that
  puts a row of the frame off the stack is refused, and the error gives the table's z range, its lattice and the
  steps that fit. For a table whose `z` is in planes it is 1.
- **`first_plane`** (default 1): the number the table gives the stack's first plane. 1 for tables that come from
  StarryNite or AceTree, and measured here (above). 0 where `z / z_step` is the plane itself: with `z_step` 1 and
  `first_plane` 0 this snippet reads the tables of Zenodo 6460375 as `track-tsv-points-tiff-stack-i831` does. The
  shape of the label does not tell the two apart; the pixels do (the raw along z at each cell).
- **`t`** (default: from the stack's name): the frame, the rows whose `t` equals it. The stack's file name ends in
  `_t<frame>` before its extension (`mskcc_confocal_s1_t100.tif` → 100) and that number is the default, so a
  binding can leave `t` out. Set it to state the pairing, in which case it must equal the name's number, or for a
  stack whose name carries none. When the table has no row at the frame, or `t` is missing and the name gives
  none, the error lists the frames the table has rows at as runs (`0..375`).
- **`radius`** (default 0): a cell marks one voxel. With `radius` r every voxel within r pixels of it is marked
  too, the same for every cell.
- **`radius_scale`** (default unset): a ball of `radius_scale` times **the row's own `radius`**, in pixels. The
  column is half the diameter StarryNite fitted (13.5 for a diameter of 27), between 3 and 25.5 in these tables. In
  the plane the raw falls to half its central value 0.8 to 1 radius from the centre (mean raw above background by
  distance in radii, sample 1 t100: 590 at 0 to 0.25, 482 at 0.5 to 0.75, 182 at 1 to 1.25, 99 beyond 1.5), so 1
  is the nucleus roughly at half height: a sphere and not a segmentation.

A ball is round in the table's space, where a plane is `z_step` pixels from the next: with `z_step` 5 a ball of 10
pixels is 21 pixels across and 5 planes deep, cut at the stack's faces. A voxel inside several balls takes the cell
whose voxel is nearest, the lower value of two equally near; distances are measured from the cell's marked voxel.
`radius` and `radius_scale` together are refused.

## Known limits

- One frame per entry; the label has no time axis, as the raw has none. A binding of many frames is many entries.
- One table per entry. The nuclei's and the polar bodies' `cell_id`s both start at 0.
- The table is parsed whole at every open (about 0.25 s for 130,000 rows); a table over 64 MiB is refused.
- `first_plane` is one number for a table: 1 is measured to a fifth of a plane on five stacks of the three
  samples, not on every frame.
- The polar bodies' tables open (every frame that has a stack: 400 each; sample 1's rows at t 400 and 401 have
  none), but their place on the pixels is not measured: one to four dim bodies a frame.
- The deposit's other copies of the tracks are not read: the per-frame StarryNite files
  (`tracks/nuclei/t<NNN>-nuclei`, frames from 1, the annotations before the changes the tables carry) and the
  MaMuT XML (the same spots as the table). Nor is `tracks/mskcc_confocal_s<k>_mask.hdf`, a 2D foreground polygon.
- The deposit's README warns that the embryos twitch in late frames and that only the first 270 frames were used
  for the method it accompanies; later rows are in the tables and are painted like any other.

## Tested on

`zenodo-6460303-celegans-embryo-nuclei-tracking`: `harness smoke` on the example binding (t100 of the three
samples, each with its `tracks.txt`) is ok, every label `zyx` 41 x 512 x 512 like its raw, `uint32`, with 87, 80
and 84 cells. Every frame of the six tables opens on the stack's grid (400, 376 and 370 frames of nuclei, 400
each of polar bodies), the marked voxels of every 37th frame equal those computed from the table apart from the
snippet, and regions read (whole, stepped, reversed, single planes) equal the same slices of the whole array, as
points, with `radius` and with `radius_scale`, the balls checked against a brute-force painting, a `z_step` that is
not whole among them.
