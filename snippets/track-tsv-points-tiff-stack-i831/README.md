# track-tsv-points-tiff-stack-i831

A label only. Reads the cells of **one frame** of a **track table with a header line** and marks them on the grid
of the **TIFF z-stack of that frame**, as a `zyx` instance label of the stack's shape. Written for issue 831
(Zenodo 6460375, three diSPIM recordings of *C. elegans* embryos with curated nuclei tracks), whose raw is read by
`tiff-zip-member-timepoint` and whose tracks no snippet read:

```
nih_ls.zip (Zenodo, 27 GB, members stored)
  nih-ls/nih_diSPIM_deconv_<s>/images/nih_diSPIM_deconv_<s>_t<NNN>.tif   one ImageJ z-stack per frame, uint8
  nih-ls/nih_diSPIM_deconv_<s>/tracks/tracks.txt                         the nuclei, every frame, 10 columns
  nih-ls/nih_diSPIM_deconv_<s>/tracks/tracks_polar_bodies.txt            the polar bodies, 9 columns

  sample  stack zyx        frames      tracks.txt: rows, frames, cells a frame   tracks_polar_bodies.txt
  1       240 x 244 x 410  t000..t399  110,899 rows, t 0..378, 2 to 595          520 rows, t 0..399, 1 or 2
  2       250 x 252 x 370  t000..t399  106,340 rows, t 0..359, 4 to 585          502 rows, t 0..376, 1 to 3
  3       250 x 238 x 380  t000..t349   96,831 rows, t 0..329, 4 to 582          432 rows, t 0..349, 1 to 3
```

A table holds positions, not voxels: it says where a nucleus's centre was annotated and how large the annotation
tool drew it, not which voxels the nucleus covers.

## Urls

**Exactly two: the table and the stack**, in either order. They are told apart by their first bytes (a TIFF starts
`II*` or `MM*`), not by their names. Bind the stack the paired raw entry reads, so the label has the raw's grid.
No globs; one frame and one table per entry (the nuclei and the polar bodies of a sample are two tables, each with
its own `cell_id`s from 0, so they are two labels).

- **The stack** costs its header and never a pixel: tifffile's first series gives the planes, rows and columns
  (2 MiB through `io`'s block cache for a stack here, less when the raw entry has read those blocks). It must be the
  planes of one grey channel at one frame (`zyx` after axes of length 1 are dropped); a file with a time or a
  channel axis is refused with its axes.
- **The table** is read whole at open, by range when the file allows it and staged when it does not (a deflated
  member): 5.0 to 5.7 MB for a `tracks.txt` here (6 MiB of blocks), once per job through `io`'s cache.

## The table

Tab-separated text. The **first line names the columns**, and every line after it is one cell at one frame:

```
t    z      y      x      cell_id  parent_id  track_id  radius  name      div_state
0    117.0  120.0  194.0  1        -1         1         30.5    AB        0
112  99.0   100.0  122.0  2708     2625       1         7.5     ABalapap  0
```

Columns are found **by name**, in any order: `t`, `z`, `y`, `x` and `cell_id` must be there, `radius` is read
only for `radius_scale`, and every other column (`parent_id`, `track_id`, `name`, `div_state`, any further one) is
not read. `t` is a whole number from 0, `z y x` are finite numbers, `cell_id` a whole number from 0. Every line has
as many tab-separated fields as the header. A BOM, CRLF line ends and blank lines are accepted. Anything else (no
header line, commas, a short line, a `cell_id` below 0) raises an error that names the line and what it holds; a
file that starts with numbers is said to be a headerless table, which `linajea-track-points-zarr3-zip-i646` reads.

## Where a cell goes

- **`t` is the frame number of the image file**: both count from 0, so the rows with `t` 112 belong on
  `..._t112.tif`. The deposit's README says the MaMuT files count frames from 0 and that the `.txt` tables are
  their copies; the stacks agree (the ImageJ slice labels of `_t112.tif` read `Decon-t113-p01.tif`, the 1-based
  original, and the row `ABalapap` of the 1-based StarryNite file `nuclei/t113-nuclei` is the table's row at
  `t` 112 with x 122, y 100, z 99 and a diameter of 15, twice the table's radius 7.5).
- **`z`, `y`, `x` are voxel indices** of the stack: plane, row, column, a voxel's centre at its index. Each is
  rounded to the nearest whole number (`floor(v + 0.5)`). The MaMuT file of the same tracks declares
  `spatialunits="pixels"`; nearly every row of a `tracks.txt` is whole already (all but 17, 24 and 4 rows of the
  three samples), the polar bodies' are fractional.

Measured on the pixels, through `tiff-zip-member-timepoint`'s reading of the same stacks (mean of the raw at the
marked voxels; the stacks' own mean is 5 to 7 of 255):

| stack | cells | at the marks | z and y swapped | 2000 random voxels of the cells' box | rows of t − 1, t + 1 on this stack | centroid of the raw in 9³ around the marks, zyx voxels |
|---|---|---|---|---|---|---|
| sample 1, t112 | 83 | 120 | 21 | 16 | 87, 85 | +0.06, +0.03, +0.02 |
| sample 2, t112 | 96 | 119 | 32 | 22 | 122, 120 | −0.02, −0.11, −0.02 |
| sample 3, t112 | 99 | 124 | 26 | 20 | 119, 114 | −0.04, +0.01, −0.06 |
| sample 1, t250 | 477 | 87 | 26 | 22 | 80, 81 | +0.02, −0.02, −0.01 |

The other four orders of the three columns put a fifth to a third of the cells outside the stack and the rest on
background (10 to 34). Against the rows of other frames the raw of `_t112.tif` falls off on both sides of `t` 112
(sample 1: 59, 87, **120**, 85, 75 for `t` 110 to 114; sample 3: 107, 119, **124**, 114, 97; sample 2, whose nuclei
move least there, is flat over 111 to 113 and symmetric about 112: 107, 122, 119, 120, 112). The centroids are within
0.11 voxels of the marks, so the nearest voxel is the right rounding and there is no half-voxel offset.

## The array

- **Axes** `zyx`, shape the stack's planes, rows and columns. Access `plane`: a plane costs no bytes once the
  table is read, so the harness can search a whole plane for a cell. `read` paints the region it is asked for and
  keeps nothing.
- **Values.** 0 for background; a cell holds **`cell_id + 1`**. The tables number their rows from 0 (`cell_id` 0
  is the cell `P1` of sample 1's first frame), and 0 is the label's background, so every id is shifted by one: the
  table's row for a painted value v is the one with `cell_id` v − 1, and a daughter's `parent_id` + 1 is its
  mother's value in the frame before. A `cell_id` names one cell at one frame (it is unique over a whole table), not
  a cell through time; `track_id` (the founder's lineage, 2 to 5 values a table) and `name` are not painted.
  Background means "no annotated centre here".
- **dtype** `uint16`, or `uint32` when the table's largest `cell_id` + 1 passes 65,535 (every `tracks.txt` here;
  the polar bodies' tables are `uint16`): decided by the whole table, so every frame of a table has the same type.
- **Voxel size**: what the stack's header says (OME `PhysicalSize*`, or ImageJ's `unit` with the resolution tags
  and `spacing`), by the rule `tiff-zip-member-timepoint` uses for the raw; `None` for these stacks, whose headers
  carry no calibration (the deposit's README gives 162.5 nm on every axis).

## What is refused

- **A row at the frame outside the stack**, not dropped and not clipped: the error counts them, names the first
  with its line, and gives the stack's ranges beside those of the rows. No row of any frame of the six tables is
  outside its sample's stack.
- **A table without a row at the frame** (the tracks end before the stacks do: sample 1 has stacks to t399 and
  nuclei to t378): the error lists the frames the table has rows at.
- **A `t` that is not the stack's frame number** (`params.t` 111 with `..._t112.tif`).
- **A table and a stack of two samples**, where the urls are `<sample>/tracks/<file>` and
  `<other sample>/images/<file>` of one zip, as in this deposit. Other layouts are not judged by their paths.
- **A `cell_id` on two rows of the frame**, and **two cells in one voxel**: one would be lost. Neither happens in
  any frame of the six tables.

## Params, and how each is chosen

None needs `harness describe`.

- **`t`** (default: from the stack's name): the frame, the rows whose `t` equals it. The stack's file name ends in
  `_t<frame>` before its extension (`nih_diSPIM_deconv_1_t112.tif` → 112) and that number is the default, so a
  binding can leave `t` out. Set it to state the pairing, in which case it must equal the name's number, or for a
  stack whose name carries none. When the table has no row at the frame, or `t` is missing and the name gives
  none, the error lists the frames the table has rows at as runs (`0..378`).
- **`radius`** (default 0): a cell marks one voxel. With `radius` r every voxel within r voxels of it is marked
  too (a ball 2r + 1 voxels across, cut at the stack's faces), the same for every cell.
- **`radius_scale`** (default unset): a ball of `radius_scale` times **the row's own `radius`**, in voxels. The
  column is half the diameter StarryNite fitted (7.5 for a diameter of 15), between 3.5 and 30.5 in these tables,
  and on the tested stacks the raw falls to half its central value about one radius from the centre (mean raw by
  distance in radii, sample 1 t112: 95 at 0 to 0.25, 76 at 0.5 to 0.75, 39 at 1 to 1.25, 14 beyond 1.75; the same
  shape on samples 2 and 3). So 1 is the nucleus roughly at half height, a sphere and not a segmentation. In late
  frames neighbours' balls overlap at 1 (32 pairs of sample 1's 477 cells at t250, none at t112).

With either ball a voxel inside several takes the cell whose voxel is nearest, the lower value of two equally
near; distances are between voxels, measured from the cell's marked voxel, so a ball is round only where the
voxels are cubic (they are here). `radius` and `radius_scale` together are refused.

## Known limits

- One frame per entry; the label has no time axis, as the raw has none. A binding of many frames is many entries.
- One table per entry. Two tables marked together would need ids that do not collide; these tables' do.
- The table is parsed whole at every open (about 0.2 s for 110,000 rows); a table over 64 MiB is refused.
- A coordinate exactly between two voxels goes up; no row of the six tables is one.
- The deposit's other copies of the tracks are not read: the per-frame StarryNite files
  (`tracks/nuclei/t<NNN>-nuclei`, frames from 1, the annotations before the changes the tables carry) and the
  MaMuT XML (`tracks_mamut.xml`, 28 MB, the same spots as the table).
  Nor is `tracks/nih_diSPIM_deconv_<s>_mask.hdf`, a 2D foreground polygon.
- The deposit's README warns that the embryos twitch in late frames and that only the first 270 frames were used
  for the method it accompanies; later rows are in the tables and are painted like any other.

## Tested on

`zenodo-6460375-celegans-embryo-dispim-tracking`: `harness smoke` on the example binding (t112 of the three
samples, each with its `tracks.txt`) is ok, every label `zyx` of its raw's shape, `uint32`, with 83, 96 and 99
cells. Every frame of the six tables opens on its sample's grid (379, 360 and 330 frames of nuclei, 400, 377 and
350 of polar bodies), and regions read equal the same slices of the whole array, as points, with `radius` and with
`radius_scale`, the balls checked against a brute-force painting.
