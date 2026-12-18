# lightsuite-cell-points-mat73-tiff-grid-i665

A label only. Reads the **cell detections of a LightSuite points table** (`cell_locations` in a MATLAB v7.3 file,
which is HDF5) and marks them on the grid of the **downsampled TIFF stack of the same sample**, as a `zyx` `uint32`
instance label of the TIFF's shape: 0 background, and each row's number in the table at the voxel its position
falls in. Written for issue 665 (Zenodo 21338217, the LightSuite data set), whose 20 µm volumes
`tiff-zip-member-i566` reads and whose detections no snippet placed on them:

```
brains_TRAP2_tdTomato.zip (Zenodo, 8.8 GB, members deflated), 34 folders <mouse>/, of YX001:
  sample_register_20um.tif      151 MB   359 pages of 739 x 616, uint16, LZW; no resolution tags
  cell_locations_sample.mat     8.9 MB   cell_locations          single, N x 6, stored 6 x 449566
                                         cell_locations_columns  'x_px' 'y_px' 'z_px' 'intensity' 'diameter_um' 'elongation'
                                         pixel_size_um           1.44, 1.44, 5      (x, y, z)
                                         imwindow                18, 18, 12         (not read)
  cell_labels.mat               87 kB    igood                   logical, stored uint8 1 x 449566
                                         networkname             '20260602_CellClassifierNet.mat'   (not read)
```

A table holds positions, not voxels: it says where the detector found a cell, not which voxels the cell covers.

## Urls

In any order, **told apart by what the files hold**, not by their names:

- **the points file**, exactly one: a MATLAB v7.3 file with the variable `cell_locations`;
- **the TIFF**, exactly one: the stack whose grid the label takes. Bind the file the paired raw entry reads, so
  the label has the raw's shape. Only its header is used (the shape of its first series, read with tifffile as
  the TIFF readers of the raw read it: pages, rows, columns); no page is decoded. A TIFF that is not a stack of
  grey pages (one plane, RGB) is refused with its shape and axes;
- **`cell_labels.mat`**, optional, at most one: a MATLAB v7.3 file with `igood` and no `cell_locations`. It is
  bound together with `igood` (below), never alone.

No globs: one sample per binding entry. Each file is read by range where the server and the zip allow it and staged
whole where not. In the tested zip every member is deflated, so all three are staged: 9 MB of tables, and the
151 MB TIFF, which the raw entry stages anyway (the same cache entry, so the label adds no bytes to a job that
reads the raw). The tables are read at open, the whole of `cell_locations` (10.8 MB in memory for YX001).

A url that is none of these raises an error that says what it is (a MATLAB file of version 5 to 7, which is not
HDF5 and is not read; text; an HDF5 file with neither variable, **listing its variables** with dtype and stored
shape), and a missing or doubled file an error that says which.

## Where a row goes

`cell_locations` is N × C in MATLAB, stored C × N, and its first three columns are x, y, z. When the file has
`cell_locations_columns` the snippet reads the names and takes the columns called `x_px`, `y_px`, `z_px` wherever
they are (and refuses a file whose names do not include them); without it, columns 1 to 3, the order the data set's
README gives. The other columns (intensity, diameter_um, elongation) are not read. A table stored the other way
round (N × C, rows first, as a file not written by MATLAB might hold it; more than 64 "columns") is refused.

x, y, z are **positions in the voxels of the full-resolution stack** (1.44 × 1.44 × 5 µm, not in the deposit), with
fractions, counted as MATLAB counts: the centre of the first voxel is 1, so the stack starts at 0.5. x runs along
the columns, y along the rows, z along the pages (README: "rows = y, columns = x, pages = z of the acquisition").
The snippet reads `pixel_size_um` (x, y, z) from the points file and takes the size of the TIFF's voxels from
`voxel_um`:

```
index = floor((coordinate - 0.5) * pixel_size_um / voxel_um)        per axis, 0-based
        x -> column, y -> row, z -> page                            here: * 0.072 for x and y, * 0.25 for z
```

A row whose index lies outside the grid is **refused, not dropped**: it means the TIFF is not the copy of the stack
the points were found in, or `voxel_um` is wrong. A row with a coordinate that is not a finite number is refused
too.

Measured on YX001 (449,566 rows, read through this snippet and `tiff-zip-member-i566`; the stack's mean is 1142):

| read as | mean raw at the rows' voxels | rows outside the grid |
|---|---|---|
| **x → column, y → row, z → page** (this snippet) | **4191** | 0 |
| the same, moved one voxel along z / y / x | 3530, 3465 / 3387, 3418 / 3419, 3445 | |
| x → row, y → column | 2070 | 35,794 |
| z, y or x counted from the far end | 2374, 2322, 2233 | 0 |
| each row at another row's page | 2393 | 0 |

So the axes, their direction and the scale are right to within a voxel. The origin is finer than a voxel (one
full-resolution voxel is 0.07 of a 20 µm voxel in x and y, 0.25 in z) and was measured too: over the rows called
cells, the brighter of a voxel's two neighbours along an axis changes from the one before to the one after where
the row's position inside its voxel passes 0.48 (y), 0.50 (x) and 0.54 (z) with coordinates counted from 1 as
above, and 0.55, 0.57 and 0.79 with coordinates counted from 0. The half-way point, 0.5, is where it should
change, so the coordinates count from 1 and the 20 µm stack starts at the corner of the full-resolution one.

The factor is `pixel_size_um / voxel_um` exactly, not the ratio of the two stacks' sizes. The TIFF has the full
stack's extent rounded up to whole voxels (`transform_params.mat` of YX001: `ori_size` 10261 × 8555 × 1436 voxels
for 739 × 616 × 359; 10261 × 0.072 = 738.8 rows), so its last row, column or page may be partly empty, and a
factor taken from the sizes would move a row at the far end of y by 0.21 voxel. Measured in thirds of the y axis,
the change of sides stays at 0.49, 0.49 and 0.46 with the exact factor and drifts to 0.54, 0.59 and 0.62 with
the ratio of sizes.

## Values, and several rows in one voxel

A marked voxel holds the **row's number in `cell_locations`, from 1** as MATLAB numbers rows (row 1 is the first),
whichever rows `igood` keeps: an id found in a crop is the row to look up in the table for its intensity, diameter
and elongation, and in `igood` for its call. The dtype is `uint32` for every file (YX001 has 449,566 rows).

At 20 µm two rows can fall in one voxel. The voxel then holds the **lowest row number** of them, and the others
are not painted (their rows are in the table, not in the label). In YX001 that hides 638 of the 449,566 rows
(0.14%: 448,928 voxels marked), 279 of the 243,695 with `igood` 1 and 269 of the 205,871 with `igood` 0; no voxel
holds more than two cells. The opened array counts them: `n_rows` kept, `n_voxels` marked, `n_hidden`.

## Params

- **`voxel_um`** (always needed): the edge of the TIFF's voxels in micrometres, one positive number, since the
  registration volumes are isotropic: **20** for `sample_register_20um.tif`. The TIFF has no resolution tags, so
  the number comes from the record (`voxel_size_nm` 20000) or the data set's README. Nothing is read from the file's
  name. It is not marked `required` in `snippet.yaml` so that a binding without it gets this snippet's error
  instead of the loader's: left out, not a positive number, or so small that rows fall outside the grid, open
  raises an error that gives **the file's `pixel_size_um`, the span of the rows in micrometres, the TIFF's shape
  and the least `voxel_um` that puts every row inside it**. For YX001 that is 19.991 (z 19.990, y 19.991,
  x 19.989): the rows fill the grid to its last voxel on all three axes at 20, which no other round number does. A
  `voxel_um` that is too large is not caught (the rows then crowd into a corner of the grid), so take it from the
  record and check it against that least value.
- **`igood`** (optional; needs `cell_labels.mat` among the urls): `1` marks only the rows the classifier called a
  cell (README: "true when the CNN classified the candidate as a soma"), `0` only the rows it rejected. Left out,
  with no `cell_labels.mat` bound, every row is marked: all candidates of the detector. `igood` must have one value
  per row of the table, each 0 or 1. Binding the file without `igood`, or `igood` without the file, raises an error
  that says **how many rows have each value** (YX001: 243,695 have 1 and 205,871 have 0). In YX001 the mean raw at
  the voxels of the rows with `igood` 1 is 5006, and 3225 at those with 0.
- **`radius`** (optional, voxels, 0 to 16; default 0): a row marks exactly its voxel. With radius r every voxel
  within r voxels of it is marked too (a ball 2r + 1 voxels across, cut at the grid's faces); a voxel in reach of
  several rows takes the nearest, measured between voxels, and the lower row number of two equally near. The
  table's `diameter_um` is 8.7 to 29.7 µm in YX001, so a cell is about one 20 µm voxel and radius 0 is its
  measured extent as nearly as this grid can show it; a ball is the binding's choice of a mark that is easier to
  see, not a segmentation. Where cells are dense the balls touch (at radius 2, 6% of a middle plane of YX001 is
  marked).

## The array

`zyx`, the TIFF's shape, `uint32`, `voxel_size_nm` None (no file states the grid's voxel size; `voxel_um` is the
binding's). `access` is `plane`: the table is read at open and a read costs no bytes, so the harness may search a
whole plane for annotation. `read` paints only the region it is asked for, from the rows of the planes within
`radius` of it (the rows are sorted by plane at open): 0.4 ms for a 256 × 256 patch and 9 ms for a 32 × 256 × 256
box of YX001; every voxel is decided alone, so a region is the same voxels as the whole array's.

Background 0 means "no detection centred here", not "no cell": the label is a set of single voxels (about 740 on a
median plane of YX001, 0.16% of it), and a rejected candidate, or with `igood` 1 a cell the detector missed, is
background as well.

## The other brains of the deposit

Only YX001's TIFF was read. The two tables of **all 34 folders** (401 MB) were fetched and opened through this
snippet with `voxel_um` 20, each on an empty stack of the size `samples.csv` gives for it
(`registration_volume_size_yxz`, which equals `regvolsize` in every folder's `transform_params.mat`): all 34 are
MATLAB v7.3 files with the same four variables and `pixel_size_um` 1.44, 1.44, 5; every one opens, with no row
outside its grid; the row counts and the `igood` 1 counts equal `n_candidates` and `n_cells_cnn` of `samples.csv`
in all 34 (20,271,445 rows, 15,444,088 cells); the least `voxel_um` the open error reports is 19.975 to 19.996;
and the cells hidden behind a lower row in the same voxel are 0.03% to 0.38% of a brain's (17,591 in all, 0.11%).
That the other 33 TIFFs have those sizes is `samples.csv`'s word, not something read here.

## Known limits

- MATLAB v7.3 (HDF5) files only. A v5 to v7 file (the data set's README allows both) is refused with a message; it
  needs another reader.
- One isotropic `voxel_um`. A registration volume with different voxel sizes per axis is not placed.
- The 20 µm stack must be the full-resolution stack shrunk in place: same orientation, same corner. A volume that
  was cropped, flipped or permuted first (LightSuite does that to the spinal cords of the same deposit, which have
  no points) would need those steps, which this snippet does not read.
- The detections are an automatic detector's and `igood` an automatic classifier's; neither is a manual
  annotation.

## Tested

- `harness smoke` on `examples/zenodo-21338217-lightsuite-cleared-brains-cell-labels.yaml` (YX001): raw and label
  both `zyx` 359 × 739 × 616.
- Against a brute-force painter (every voxel decided alone) on made-up files written as MATLAB v7.3 writes them
  (512-byte header, variables stored reversed, cell array of names) and on YX001: whole array, regions with steps,
  negative steps and single indices, radius 0 to 5, both values of `igood`, columns named in another order, a file
  without column names, range-read and staged files, and each error above.
