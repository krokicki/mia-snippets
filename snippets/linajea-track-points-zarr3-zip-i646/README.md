# linajea-track-points-zarr3-zip-i646

A label only. Reads the cells of **one timepoint** of linajea ground-truth **track tables** and marks them on the
grid of a **Zarr v3 array inside a zip** (a level of an OME-Zarr 0.5 image), as a `zyx` instance label of the
array's shape. Written for issue 646 (figshare 24968724, the zebrafish recording 160328 of the linajea paper),
whose raw is read by `ome-zarr3-zip-i330` and whose tracks no snippet read:

```
gt_tracks.zip (figshare, 777 kB, members deflated)
  gt_tracks/tracks_side_1.txt          14,535 rows, 7 columns, t 0..361, 22 to 51 cells a timepoint
  gt_tracks/tracks_side_2.txt          13,996 rows, 7 columns, t 0..361, 19 to 55 cells a timepoint
  gt_tracks/discarded.txt               5,999 rows, 7 columns, t 0..361
  gt_tracks/full_frame_divisions.txt      111 rows, 5 columns, 18 timepoints between 50 and 351
160328_zebrafish_resampled.zarr.zip (Dropbox, 70.9 GB, members stored)
  160328_zebrafish_resampled.zarr/SPM0x/zarr.json      image group: axes t z y x, scale, translation
  160328_zebrafish_resampled.zarr/SPM0x/0/zarr.json    array: tzyx 365 x 709 x 695 x 697, uint16
```

A table holds positions, not voxels: it says where a cell's centre was annotated, not which voxels the cell covers.

## Urls

One or more tables and **exactly one `<zip url>::<array dir>/zarr.json`**, in any order. The grid is the url that
names a `zarr.json`; every other url is a table. Bind the `zarr.json` of the array the paired raw entry reads, so
the label has the raw's grid. No globs, and a store that is not a zip is refused.

- **The grid** costs two small documents and never a chunk: the array's `zarr.json` (its `shape`) and the
  `zarr.json` of the image group one directory up (its `attributes.ome.multiscales`, or `attributes.multiscales`).
  Both are staged whole with `io.fetch` (one request each, none when another entry of the binding opens the same
  array). A url that is not an array raises an error that **lists the arrays of the zip** as the urls to bind.
- **The tables** are plain urls or zip members, read whole at open: by range when the file allows it, staged when
  it does not (figshare's members are deflated). Several tables at one timepoint are marked together (the two
  sides of the embryo are `tracks_side_1.txt` and `tracks_side_2.txt`).

## The table

Text without a header, one cell at one timepoint per line, columns separated by tabs (any run of spaces or tabs
is read):

```
time  z            y           x            cell_id  parent_id  track_id
0     1351.409287  245.755915  1067.819614  160768   -1         0
```

Every line has **7 columns, or the first 5 alone** (`full_frame_divisions.txt`: time, z, y, x, id), the same
number on every line of a table. `time` is a whole number from 0, `z y x` are finite numbers, the ids are whole
numbers and `cell_id` is from 1 to 4,294,967,295. A BOM, CRLF line ends and blank lines are accepted. A line that
is anything else (a header, another number of columns, a `cell_id` of 0) raises an error that names the line.

## Where a cell goes

The table's `z y x` are **not voxel indices**. They are coordinates of the space that the image group's
`coordinateTransformations` map voxels into (for this recording BigDataViewer's shared space, 1 unit = 0.406 µm,
as the group's `spatial_units` attribute says; z 1351.4 lies far outside a 709-voxel axis). The snippet reads the
`scale` and `translation` of the array's dataset in `multiscales` (then the multiscale's own, if it has any), per
axis by the axis's name, and inverts them:

```
coordinate = scale * index + translation
index      = floor((coordinate - translation) / scale + 0.5)       here: scale 3, translation -98.2, -35.7, -22.9
```

A voxel's coordinate is its centre's, as OME-Zarr defines it, so a coordinate goes to the voxel whose centre is
nearest (a tie goes up). Only `scale`, `translation` and `identity` are inverted; anything else, a missing scale
or one that is not positive is refused. The time column is the **index on the array's time axis**: the snippet
refuses a group whose time axis has a scale other than 1 or a translation other than 0, where that would not hold.

Measured on the pixels of the tested store, through this snippet and `ome-zarr3-zip-i330` (side 1 and side 2
together, 41 cells at t 0 and 106 at t 361):

| array, t | raw at the marked voxels (mean) | 60 random voxels of the cells' box (mean) | centroid of the raw in 7³ around the marks, zyx voxels |
|---|---|---|---|
| SPM00, 0 | 229 | 16 | +0.04, +0.11, +0.25 |
| SPM01, 0 | 195 | 9 | −0.32, −0.06, −0.14 |
| SPM00, 361 | 148 | 34 | −0.41, −0.27, −0.28 |
| SPM01, 361 | 202 | 54 | +0.14, −0.09, −0.24 |

At t 0 the raw averaged over the cells in a 17³ window peaks at the marked voxel itself in both arrays (195 and
229 against 42 and 48 for the window's mean), falling to half about 2.5 voxels away on every axis. Read in the
order x, y, z the same coordinates land on background (5 and 4), and as z, x, y likewise (26 and 29). The
centroids lie between −0.41 and +0.25 voxels of the marks and average −0.1: the marks are on the nuclei to
within the voxel, and the nearest-centre rule fits better than a rule half a voxel away (which would show as
−0.5 on every axis). At t 361 the nuclei are dense and neighbours are inside the window, so those centroids are
the rougher ones.

## The array

- **Axes** `zyx`, shape the array's z, y, x sizes (709 × 695 × 697), whatever order the store keeps them in; a
  time and a channel axis of the store are not the label's. Access `plane`: a plane costs no bytes once the
  tables are read, so the harness can search a whole plane for a cell. `read` paints the region it is asked for
  and keeps nothing.
- **Values.** 0 for background; a cell holds its **`cell_id`**, the table's fifth column, the number a daughter's
  `parent_id` refers to at the next timepoint. It is unique over the three 7-column tables of the tested zip (no
  id is in two of them) and at least 1 in all four. `parent_id` and `track_id` are **not painted**: `track_id`
  names a lineage, counts from 0 (the background's value) and is shared by every cell of the lineage after a
  division (up to 5 cells at one timepoint here). Background means "no annotated centre here", not "no nucleus":
  the tables hold a few dozen tracked cells of an embryo full of nuclei.
- **dtype** `uint16`, or `uint32` when the largest `cell_id` of the bound tables passes 65,535 (here 207,937):
  decided by the whole tables, so every timepoint of the same tables has the same type.
- **Voxel size**: `scale` times the unit of the group's axes when they name an OME-Zarr length unit, else
  `None`, which is what `ome-zarr3-zip-i330` reports for the raw. The tested group names no unit (its scale is in
  shared-space units; it documents 1.218 µm under `physical_scale`, an attribute of this store that is not read).

## What is refused

- **A row at `t` outside the grid** is refused, not dropped and not clipped: the error counts them, names the
  first with its line, and gives the coordinates the grid covers beside those of the rows. In the tested tables no
  row of any timepoint is outside. Rows of other timepoints are not looked at.
- **A table without a row at `t`**: it would mark nothing, so the entry would not be what it says.
- **A `cell_id` on two rows at `t`** (in one table or two), and **two cells in one voxel**: one would be lost.
  Neither happens at any timepoint of the two side tables bound together.

## Params, and how each is chosen

Neither needs `harness describe`.

- **`t`** (required): the timepoint, the same number as the `t` of the raw entry the label pairs with. Open with
  any `t`: when a table has no row there, or `t` is past the array's time axis, the error lists the timepoints
  each table has rows at as runs (`0..361`, or `50, 99..101, 150, …` for `full_frame_divisions.txt`) and the
  array's range.
- **`radius`** (default 0): a cell marks one voxel. With `radius` r every voxel within r voxels of it is marked too
  (a ball 2r + 1 voxels across, cut at the array's faces); a voxel in reach of several cells takes the nearest,
  the lower `cell_id` of two equally near. The table states no size, so a ball is the binding's choice of mark.
  The tested voxels are cubic (1.218 µm) and a nucleus there is about 5 voxels across at half height.

## Known limits

- One timepoint per entry; the label has no time axis, as the raw has none.
- The grid must be a Zarr v3 array in a zip with its image group one directory above it. Zarr v2, a store on a
  plain HTTP directory and an array without a group are refused with what was found.
- The tables are read whole at every open (0.8 MB each here); a table over 64 MiB is refused.
- A coordinate exactly between two voxel centres goes up; none of the 34,641 rows of the tested zip is one.
- What `discarded.txt` and `full_frame_divisions.txt` mean is the dataset's to say (the record: discarded tracks,
  and divisions for evaluation only). Both open through this snippet on the SPM01 grid, at 362 and 18 timepoints.

## Tested on

`figshare-24968724-linajea-zebrafish-embryo-tracks`: `harness smoke` on the example binding (four raws, SPM00
and SPM01 at t 0 and t 361, each with both side tables) is ok, every label zyx 709 × 695 × 697 `uint32`. Every
timepoint 0..361 opens with both side tables (28,531 cells in all, 41 to 106 a timepoint), and regions read
equal the same slices of the whole array, with and without a radius.
