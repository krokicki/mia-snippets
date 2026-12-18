# napari-points-csv-zarr3-zip-i731

A label only. Reads the points of **one napari points table** (a CSV with a header) and marks them on the grid of a
**Zarr v3 array inside a zip** (a level of an OME-Zarr 0.5 image), as a `zyx` label of the array's shape. Written
for issue 731 (Zenodo 24339994, point annotations of astrocytes and pyramidal neurons in 19 patches of a Brainbow
mouse cortex), whose raw is read by `ome-zarr3-zip-i330` and whose tables no snippet read:

```
brainhack-donostia-2026.zip (Zenodo, 1.84 GB, 30609 members, most of them a bundled .venv/ and .git/)
  brainhack-donostia-2026/data/annotations/9846151_L0_z<z>_y<y>_x<x>.csv         19 tables, deflated, 0 to 174 points
  brainhack-donostia-2026/data/patches.ome.zarr/raw/9846151_L0_z<z>_y<y>_x<x>/zarr.json     image group: axes, scale
  brainhack-donostia-2026/data/patches.ome.zarr/raw/9846151_L0_z<z>_y<y>_x<x>/0/zarr.json   array: tczyx 1 x 3 x 100 x 512 x 512
  __MACOSX/brainhack-donostia-2026/data/annotations/._9846151_L0_*.csv            AppleDouble files, not tables
```

A table holds positions, not voxels: it says where a cell's centre was annotated, not which voxels the cell covers.

## Urls

**Exactly one table and exactly one `<zip url>::<array dir>/zarr.json`**, in either order. The grid is the url that
names a `zarr.json`; the other url is the table. Bind the `zarr.json` of the array the paired raw entry reads, so
the label has the raw's grid. No globs: one table annotates one array (and the zip's `__MACOSX/` copies of the tables' names
are not tables). A store that is not a zip is refused.

- **The grid** costs two small documents and never a chunk: the array's `zarr.json` (its `shape`) and the
  `zarr.json` of the image group one directory up (the axis names and the scale of `attributes.ome.multiscales`,
  or `attributes.multiscales`). Both are staged whole with `io.fetch`, one request each and none when the raw
  entry of the same array has read them. Where no group lists the array, the axes are the array's own
  `dimension_names` and the voxel size is unknown. A url that is not an array raises an error that **lists the
  arrays of the zip** as the urls to bind.
- **The table** is a plain url or a zip member, read whole at open: by range when the file allows it, staged
  when it does not (the tested members are deflated).

## The table

Comma-separated text whose first line names the columns, as napari saves a points layer (`index`, one `axis-<n>`
per dimension, then one column per feature of the layer):

```
index,axis-0,axis-1,axis-2,pred_id,probability,class,validated
0,13.0,91.0,403.0,1,0.9560945,1,False
11,99.0,236.65730473291782,382.54208161067385,41,0.5116705,1,False
```

**Columns are placed by name**, because the 19 tested tables have three different headers: 13 have the eight
columns above, 5 have `index,axis-0,axis-1,axis-2,class,validated`, and one has a ninth column `id` between
`probability` and `class`. Read are `axis-0`, `axis-1`, `axis-2` and, unless `value: row`, `class`. `index`,
`pred_id`, `probability`, `id`, `validated` and any other column are not read (`validated` is `True` on 1 of the
1002 rows). A BOM, CRLF line ends, quoted cells and blank lines are accepted. Every line after the first must have
as many cells as the first names columns, three finite coordinates and, for `value: class`, a whole-number class
from 1 (`2` or `2.0`); anything else raises an error that names the line. A table without a header, or whose
header lacks one of the three axis columns, raises an error that lists the columns it has; a table with an
`axis-3` (points of four dimensions) is refused.

**A table with a header and no points is an all-background label**, not an error: two of the tested tables
(`…z250_y4500_x1000.csv` and `…z500_y4500_x2200.csv`) are like that, and the dataset's `count_annotations.csv`
counts 0 for both patches.

## Where a point goes

`axis-0`, `axis-1`, `axis-2` are **z, y, x in voxels of the array the table annotates** (the dataset's README:
"voxel indices in (z, y, x) order, local to the patch"). They are napari data coordinates, where a whole number is
the centre of a voxel, so the group's scale and translation are **not** applied (unlike
`linajea-track-points-zarr3-zip-i646`, whose tables are in the scaled space) and a point marks the voxel whose
centre is nearest:

```
index = floor(coordinate + 0.5)          236.657… -> 237, 382.542… -> 383, 99.0 -> 99
```

The array's axes are found by name, whatever order the store keeps them in; a time and a channel axis of the
store are not the label's. In the tested tables 462 of the 1002 rows have a coordinate that is not whole, the
coordinates run from 0.0 to 99.0 (z), 511.0 (y) and 511.2 (x), no point rounds to a voxel outside its 100 × 512 × 512
grid and no two points of a table round to the same voxel.

Measured on the pixels of the tested patch `9846151_L0_z250_y2500_x1000` (12 points, all class 1), through this
snippet and `ome-zarr3-zip-i330`, on the brightest of the three channels averaged over a 3 × 9 × 9 voxel box:

| where | box mean of the raw |
|---|---|
| the 12 marked voxels | 534 to 2918, median 979 |
| 2000 random voxels of the patch | median 175, 90th percentile 253, 99th percentile 367 |
| the marks with y and x exchanged (`axis-0, axis-2, axis-1`) | median 187 |

Every mark lies in a box brighter than at least 99.8 % of the random ones, and with y and x exchanged the same
points land on background; read as x, y, z all of them fall outside the grid. The brightness centroid of a
5 × 17 × 17 window around a mark lies on average −0.16, −0.34, −0.50 voxels (z, y, x) from it, within a voxel on
every axis for 9 of the 12 points and at most 3.2 voxels (1.3 µm) off in y or x for the other three: the marks
are on the cell bodies, which are tens of voxels across, and a rule half a voxel away could not be told apart on
them. The rounding rule is napari's convention for the coordinates, not a measurement.

## The array

- **Axes** `zyx`, shape the array's z, y, x sizes (100 × 512 × 512). Access `plane`: a plane costs no bytes once
  the table is read, so the harness can search a whole plane for a point. `read` paints the region it is asked for
  and keeps nothing.
- **Values.** 0 for background. With `value: class` (the default) a marked voxel holds the point's **`class`**
  (here 1 astrocyte, 2 pyramidal neuron, 3 unknown: the names are the dataset's and are not in the table), a
  semantic label. With `value: row` it holds the point's **1-based row number** among the table's points (the
  `index` column + 1 in the tested tables, though that column is not read), an instance label with one id per
  point. Background means "no annotated centre here", not "no cell".
- **dtype** `uint8` for classes up to 255 (`uint16`, `uint32` past that), decided by the table's largest class;
  `uint16` for row numbers (`uint32` past 65,535 points).
- **Voxel size**: the group's `scale` times the unit of its axes when they name an OME-Zarr length unit (here
  z 1500, y 400, x 400 nm, what `ome-zarr3-zip-i330` reports for the raw), else `None`.

## What is refused

- **A point outside the grid** is refused, not dropped and not clipped: the error counts them, names the first
  with its line, and gives the range the grid covers beside that of the table. A coordinate from −0.5 up to (not
  including) size − 0.5 is inside.
- **Two points of different classes in one voxel** (`value: class`), and **any two points in one voxel**
  (`value: row`): one would be lost. Two points of one class in a voxel paint the same thing and are accepted.

## Params, and how each is chosen

Neither needs `harness describe`, and neither is required.

- **`value`** (default `class`): `class` or `row`. Choose `class` for a table whose points carry a class (the
  record names the classes); `row` for one id per point. With `class` and a table that has no `class` column, the
  error lists the table's columns and says that `row` needs none.
- **`radius`** (default 0): a point marks one voxel. With `radius` r every voxel whose centre lies within r
  x-voxels of the marked voxel's centre is marked too; a voxel in reach of several points takes the nearest, the
  earlier row of two equally near. The distance is measured in the space the group's scale gives the array, so
  where voxels are anisotropic the mark is a ball in space: here (1.5 × 0.4 × 0.4 µm) `radius: 12` is 4.8 µm and
  reaches 12 voxels along y and x and 3 planes up and down. Where the group gives no scale it is a ball in
  voxels. The table states no size, so a ball is the binding's choice of mark, not a cell's measured extent.

## Known limits

- One table and one array per entry; the label has no time axis. A table has no time column either: where the
  array has several timepoints the binding pairs the entry with the raw of the timepoint the table annotates.
- The grid must be a Zarr v3 array in a zip. Zarr v2 and a store on a plain HTTP directory are refused with
  what was found.
- Only comma-separated tables with the napari column names `axis-0`, `axis-1`, `axis-2`; a 2-D points table
  (`axis-0`, `axis-1` alone) is refused.
- The table is read whole at every open (a few kB here); one over 64 MiB is refused.
- A coordinate exactly between two voxel centres goes up; none of the 1002 tested rows is one.

## Tested on

`zenodo-24339994-brainbow-cortex-astrocyte-neuron-points`: `harness smoke` on the example binding is ok (raw czyx
3 × 100 × 512 × 512, label zyx 100 × 512 × 512 `uint8`). All 19 tables open on the array of their own name, with
`value: class` and with `value: row`, and paint as many voxels as they have rows: 1002 in all, 284 of class 1,
377 of class 2 and 341 of class 3, the totals of the dataset's `count_annotations.csv`. Regions read (single
planes, boxes, steps, single voxels) equal the same slices of the whole array, with and without a radius, and a
radius paints what a brute-force nearest-point search over the whole volume paints.
