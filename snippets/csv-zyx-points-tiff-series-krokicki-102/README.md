# csv-zyx-points-tiff-series-krokicki-102

A label only. It reads tables of 3D cell centroids, CSV files with the columns `id`, `x`, `y`, `z` and `label`,
and marks each row as a point on the grid of the TIFF series the coordinates index: one single-page TIFF per z
plane, the series that `image-tiles-glob-krokicki-9` stacks for the raw. The array is `zyx` with the series'
shape; a voxel holding a centroid holds that row's number, every other voxel is 0.

Written for the CANVAS whole-brain light-sheet benchmark (`canvas-lifecanvas-wholebrain-lsfm-cell-detection`):
six cleared mouse brains, each a folder of 1634 to 2184 z-slice TIFFs with three tables of annotated cells
(`label/TRAIN/<Marker>_brain<n>_region[1-3]_gt.csv`).

- **URLs.** One or more tables and the series, in any order. Each url is a plain file or a glob over an HTTP
  directory index, `<dir url>/::<pattern>`, which `io.expand` turns into its files sorted by name. What a url is
  is read from its first four bytes, not from its name: a url (for a glob, its first file) that starts as a TIFF
  is the series, or a part of it, and any other is a table. The series is every TIFF in binding order, a glob's
  files in name order: **bind the series with the urls the raw is bound with**, so that plane k of the label is
  plane k of the raw. A file named twice raises, and so do urls without a table or with fewer than two planes
  (the raw snippet gives a single file no z axis, which a table of 3D points cannot pair with).
- **Tables.** Text, comma-separated, lines ending in LF or CRLF (the dataset has both), a UTF-8 byte order mark
  allowed, empty lines skipped. The first line is the header and names exactly the five columns `id`, `x`, `y`,
  `z`, `label`, in any order: the columns are **placed by name**, since the dataset writes `id,z,y,x,label` for
  one brain and `id,x,y,z,label` for the other five. Every value of every row must be a whole number. Any other
  header, a row with another number of fields, a fraction or an id that occurs twice in one table raises, with
  the url and the line.
- **Where a row is marked.** At plane `z`, row `y`, column `x`, all counted from 0: `z` is the position of the
  plane's file in the series, `y` the row from the first stored row of the TIFF, `x` the column. `z` is not a
  number from the file name: the names' z field steps by 10 or by 20 from file to file (`..._000000_Ch3.tif`,
  `..._000020_Ch3.tif`), and in one brain it runs backwards behind a running prefix
  (`0000_431340_465490_032660_Ch2.tif`, `0001_..._032640_Ch2.tif`). This placement was measured, not assumed; see
  *How the placement was checked*. A row outside the volume raises, naming the first such row and the extent of
  the series: the tables are then not of this series.
- **Values.** The voxel of a row holds the row's 1-based number among the data rows of all the bound tables,
  counted through the tables in binding order (a glob of tables in name order): the first table's rows are
  1..n1, the second's n1+1..n1+n2. Id k is therefore the k-th data row of the tables read one after the other.
  The `id` column is **not** the value. Its ids start at 0, which is the background of a label image; they start
  again in every table, so two tables of one brain share ids; and in one brain they have gaps (NeuN region2:
  0, 1, 2, 3, 4, 5, 7, 8, 9, 12, ... up to 2595 in a table of 1766 rows). The column is read and checked (whole numbers, no id
  twice in a table) and otherwise left alone. Two rows at the same voxel (one such pair exists in the dataset)
  mark it once, with the lower number.
- **`label_values`** (must be set). The tables have a `label` column whose meaning nothing in them states: it
  is `1` in every row of the three tables of one brain and `-1` in every row of the other fifteen. This snippet
  gives it no meaning. Every row is painted as one cell with its own id whatever the column holds, and the
  binding lists the values it has seen there and takes for cell centroids: `label_values: [1]`. The list must
  be exactly the set of values the bound tables hold. Without the param, with a table holding a value that is
  not listed, or with a listed value that no table holds, `open_array` raises and lists the values of the
  tables with their row counts (`the tables hold label -1 (477 rows), 1 (1766 rows)`), so the choice is made from
  the error and nothing else has to be known about the file. A value is never dropped, renamed or turned into a
  class.
- **`radius`** (optional, default 0). With `radius: r` every voxel within r voxels of a row's voxel is marked
  with that row's number too: a ball 2r + 1 voxels across, cut at the volume's faces. A voxel in reach of
  several rows takes the nearest, and the lower number of two equally near; each voxel is decided on its own, so
  a region reads as the same voxels of the whole array. The tables give a position and no size, so a ball is a
  mark the binding chooses, not the cell's extent, and it is measured in voxels: where the voxels are not cubic
  (this dataset: 1.8 x 1.8 x 4 um) it is not round in space. The binding's `reasons` must say why.
- **Shape, dtype, voxel size.** `zyx`, (number of planes, rows, columns of the first plane). `uint16` up to
  65535 rows, `uint32` from 65536. `voxel_size_nm` is `None`: the tables state none and the series' TIFFs carry
  no calibration (the raw snippet reports none either).
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` reads the tables whole (20 bytes a row),
  the directory listing behind a glob, the first four bytes of each url's first file and the header of the
  first plane (through `io.open`, 1 to 2 MiB of range reads for a TIFF whose directory is at its end; nothing
  when the raw was opened before in the same job). No pixel of the series is ever read. `read` paints the
  region it is asked for from the rows held in memory, plane by plane, and keeps nothing; a whole plane of
  10253 x 7414 voxels with 6170 rows bound is painted in about 10 ms. A file that cannot be read by range
  (`NeedsFetch`) is staged whole with `io.fetch`.

## How the params are chosen

- `label_values`: bind the tables without it and read the error, which lists the values the tables hold with
  their row counts. Name them when the record, the paper or a look at the pixels says that rows with those
  values are cell centroids; if some are not, this snippet is the wrong reader for that table.
- `radius`: leave it out unless a consumer needs more than the centroid's voxel. Nothing in the files chooses
  it.

Neither needs `harness describe`.

## How the placement was checked

The tables do not say that x is a column, that y runs from the first stored row, that z is a position in the
name-ordered series, or that all three count from 0. It was measured on the dataset, on pixels read by range
from the series (strips of the planes around the annotated regions; `io` only):

- One table of each column order, 48 consecutive planes each: `NeuN_brain5_region2_gt.csv` (`id,z,y,x,label`,
  551 rows on those planes) and `cFos_brain8_region2_gt.csv` (`id,x,y,z,label`, 776 rows; the brain whose file
  names run backwards in z). The raw at the marked voxels is 1.71 and 4.11 standard deviations of the
  sub-volume above its mean. It is at the mean (-0.20 to +0.12 for NeuN, -0.05 to +0.37 for cFos) with x
  mirrored in the region, y mirrored, x and y exchanged or z mirrored in the window, and 20 draws of as many
  random voxels give -0.05 to +0.04. Shifted by one voxel on any axis and in either direction it is lower than
  unshifted, and by the same amount both ways (NeuN z -1/+1: 1.43/1.43, y 1.65/1.69, x 1.66/1.64; cFos z
  3.64/3.92, y 3.96/3.92, x 3.92/3.87), falling further with every voxel: the coordinates are centred on the
  cells, so they count from 0 and not from 1. The intensity-weighted centroid of the raw in a window around
  each marked voxel lies within 0.03 voxels of it on every axis (window of z +-1, y and x +-2; standard errors
  0.003 to 0.009).
- Every one of the 18 tables, through this snippet: six planes at the table's median z, the box of the table's
  points, read with `read` and compared with the same box of the raw. The labelled voxels are exactly the
  table's rows on those planes with the ids described above, in all 18; the raw at the labelled voxels against
  the same label mirrored in x and in y is listed under *Example*.
- TH is the one stain where the marked voxel is not the bright one: it fills the cytoplasm, so a cell is a
  bright ring around a dark nucleus, and its centroid is in the dark. The mean raw around the marked voxels of
  `TH_brain7_region1_gt.csv` and `..._region2_gt.csv` (378 and 160 rows on 12 planes) rises from the centre to
  a ring 4 to 5 voxels out (+1.53 to +2.40 and +0.90 to +2.10 standard deviations), most on the row's own plane
  and less with every plane away on either side; the same rows mirrored in x or in y give a flat profile.

A table of another dataset with the same header may count from 1 or run y from the bottom. This snippet has no
param for that: it reads such a table one voxel off or mirrored without error, unless a row falls outside the
volume. Check the placement as above before binding one.

## Known limits

- **The tables annotate regions, not brains.** Each table holds the cells of one box of the volume (300 x 300
  x 150 voxels and the like), and the label is 0 everywhere else: 0 means "no annotated centroid here", which
  inside a region is "no cell centre" and outside it is "not annotated". The tables do not give the regions'
  boxes (the extent of a table's points approximates one), so the array cannot say which zeros are which. A
  consumer must take samples where annotations are (the harness's crop search and its `labelled` stage filter
  do), and may not count an unlabelled crop elsewhere as empty of cells.
- A point is one voxel of a plane of some 70 million; without `radius` it is hard to see in a preview.
- Only the first plane's header is read. A later plane of another size, or a glob that also takes a file that
  is not a TIFF (`image/::*` takes the folders' `Thumbs.db`), is not seen here: the label counts it as a plane
  as the raw snippet does, and the raw fails when that plane is read. Bind `::*.tif` / `::*.tiff`.
- A table of another brain is refused only when one of its rows falls outside the volume. The six brains are
  of similar size and their regions lie well inside, so the wrong brain's table usually fits and is painted
  without error (tried: a GFAP table on the NeuN series). Nothing in a table names its series; the binding
  pairs them by the folder they share.
- A glob is judged by its first file: a glob whose files are partly tables and partly TIFFs is read as one or
  the other.
- The ids depend on the order of the tables in the binding. A binding that reorders them numbers the same cells
  differently.
- Every table is held in memory as three int64 arrays; a table over 64 MiB raises.
- Fractional coordinates raise: the dataset's are whole numbers, and a rounding rule would be a guess.
- The `test` annotations of the benchmark are not public (`label/TEST/` is empty).

## Example

`examples/canvas-lifecanvas-wholebrain-lsfm-cell-detection.yaml`: the six brains as six raw arrays
(`image-tiles-glob-krokicki-9`, one glob each) and six labels, each the three tables of a brain and the brain's
series glob, 18 tables and 45,745 rows in all. `label_values` is `[1]` for NeuN and `[-1]` for the other five.

`harness smoke` passes: the six labels open as `zyx` `uint16` on their raws' grids, (1869, 8818, 7487),
(2184, 10253, 7414), (1963, 10215, 7402), (1921, 10294, 7428), (1840, 10243, 7428) and (1634, 10258, 5599), for
152 MB, nearly all of it the raws' first planes, which that snippet reads whole. `harness crop --n 4` made four crops, two of them placed on
annotations, for 289 MB.

Each table through `read`, six planes at its median z, against the raw's pixels: the number of labelled voxels
(equal to the table's rows on those planes, with the expected ids, in every table) and the raw at them, in
standard deviations of the box above its mean, as read and with the label mirrored in x and in y.

| table | rows | header | label | planes | labelled | as read | x mirrored | y mirrored |
|---|---|---|---|---|---|---|---|---|
| NeuN_brain5_region1 | 7233 | id,z,y,x,label | 1 | 200..205 | 300 | +2.69 | -0.06 | +0.03 |
| NeuN_brain5_region2 | 1766 | id,z,y,x,label | 1 | 661..666 | 92 | +1.64 | -0.09 | -0.15 |
| NeuN_brain5_region3 | 8321 | id,z,y,x,label | 1 | 851..856 | 316 | +3.68 | +0.04 | +0.10 |
| GFAP_brain12_region1 | 1944 | id,x,y,z,label | -1 | 535..540 | 107 | +1.21 | +0.20 | -0.15 |
| GFAP_brain12_region2 | 477 | id,x,y,z,label | -1 | 765..770 | 31 | +1.93 | +0.05 | +0.01 |
| GFAP_brain12_region3 | 109 | id,x,y,z,label | -1 | 1091..1096 | 10 | +6.49 | +1.83 | +1.15 |
| IBA1_brain11_region1 | 2076 | id,x,y,z,label | -1 | 512..517 | 80 | +9.17 | +0.05 | +0.04 |
| IBA1_brain11_region2 | 2021 | id,x,y,z,label | -1 | 320..325 | 65 | +6.82 | +0.09 | -0.06 |
| IBA1_brain11_region3 | 2073 | id,x,y,z,label | -1 | 836..841 | 60 | +8.68 | -0.01 | +0.19 |
| PV_brain9_region1 | 949 | id,x,y,z,label | -1 | 826..831 | 17 | +18.42 | +0.25 | -0.13 |
| PV_brain9_region2 | 4904 | id,x,y,z,label | -1 | 955..960 | 161 | +3.38 | +0.18 | +0.08 |
| PV_brain9_region3 | 1543 | id,x,y,z,label | -1 | 736..741 | 29 | +15.11 | -0.15 | -0.01 |
| TH_brain7_region1 | 1178 | id,x,y,z,label | -1 | 1221..1226 | 190 | +1.45 | -0.39 | +1.10 |
| TH_brain7_region2 | 1118 | id,x,y,z,label | -1 | 1020..1025 | 73 | +0.85 | +0.76 | +1.38 |
| TH_brain7_region3 | 643 | id,x,y,z,label | -1 | 1200..1205 | 85 | +3.41 | +0.40 | +0.55 |
| cFos_brain8_region1 | 3782 | id,x,y,z,label | -1 | 1025..1030 | 84 | +6.09 | +0.11 | -0.25 |
| cFos_brain8_region2 | 2827 | id,x,y,z,label | -1 | 1201..1206 | 117 | +4.16 | -0.17 | -0.07 |
| cFos_brain8_region3 | 2781 | id,x,y,z,label | -1 | 592..597 | 109 | +6.54 | -0.03 | +0.34 |

The TH rows do not stand out in this column for the reason given above (a ring stain, in tissue that is bright
throughout the box); their ring profile is the evidence for them. GFAP region3 has ten rows on its planes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
