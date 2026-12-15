# mat73-cell-locations-tiff-grid-krokicki-441

A label only. It reads one LightSuite cell table (`cell_locations_sample.mat`, a MATLAB v7.3 file, which is HDF5)
and marks each of its rows as a point on the grid of the downsampled multi-page TIFF stack of the same sample
(`sample_register_20um.tif`). The array is `zyx` with the stack's shape; the voxel a row falls in holds the row's
number (or its class), every other voxel is 0.

Written for `zenodo-21338217-lightsuite-cleared-brains-cell-labels` (Karamanlis et al., LightSuite): 34 cleared
TRAP2;Ai14 mouse brains, each a folder `brains_TRAP2_tdTomato/<mouse>/` of one zip, with the 20 um registration
volume, the table of every candidate the detector found in the full-resolution stack (1.44 x 1.44 x 5 um, not
deposited) and the CNN's call for each candidate.

- **URLs.** Two or three, in any order: the table, the stack and, optionally, the sample's labels
  (`cell_labels.mat`). What a url is is read from the file, not from its name: the one that starts as a TIFF is
  the stack; of the MATLAB v7.3 files the one that holds the variable `cell_locations` is the table and the one
  that holds `igood` is the labels. **Bind the stack with the url the raw is bound with**, so the label has the
  raw's grid. One label is one sample. Any other set of files raises, saying what each url holds. A zip member
  (`<zip url>::<member>`) is read like a plain url; a glob url is expanded, and must then stand for one file.
- **The table.** `cell_locations` is a MATLAB `single` (or `double`) matrix of N rows, one per candidate, which a
  v7.3 file stores reversed, as (columns, N). The first three columns are x, y, z in pixels of the
  full-resolution stack; the others (`intensity`, `diameter_um`, `elongation` here) are not read. Where the file
  names its columns (`cell_locations_columns`, as this deposit's files do) the first three must be `x_px`, `y_px`,
  `z_px`. `pixel_size_um` in the same file is the size of a full-resolution pixel along x, y, z (`[1.44 1.44 5]`).
  A file without `cell_locations` or `pixel_size_um` raises with the variables it does hold.
- **Where a row is marked.** x, y and z count pixels from 1, as MATLAB does: pixel 1 is centred on 1.0 and reaches
  from 0.5 to 1.5. Voxel k of the stack, counted from 0, covers `k * voxel_um` to `(k + 1) * voxel_um` from the
  first edge of the full-resolution stack. So

  | table | on the stack |
  |---|---|
  | column 1, x | column `floor((x - 0.5) * pixel_size_um[0] / voxel_um)` |
  | column 2, y | row `floor((y - 0.5) * pixel_size_um[1] / voxel_um)`, from the first stored row of a page |
  | column 3, z | page `floor((z - 0.5) * pixel_size_um[2] / voxel_um)`, the 0-based page of the stack |

  The order is the README's (rows = y, columns = x, pages = z). That the numbers count from 1 and that a voxel
  covers its span, not a span centred on a multiple of the voxel, was measured on the pixels; see *How the
  placement was checked*. There is no param for either: they are the format's.
- **`voxel_um`** (always set it). The edge of a voxel of the stack in um, the same on its three axes: 20 here.
  Neither file states it: the TIFF has no resolution tags and the table states only the full-resolution pixel.
- **`mark`** (optional) chooses what is marked:

  | `mark` | urls | marked | value | dtype |
  |---|---|---|---|---|
  | `rows` (default) | table, stack | every row | the row's 1-based number in the table | uint16, uint32 from 65536 rows |
  | `cells` | table, stack, labels | the rows whose `igood` is 1 | the row's 1-based number in the table | the same |
  | `classes` | table, stack, labels | every row | 1 = `igood` 0, 2 = `igood` 1 | uint8 |

  `igood` (a MATLAB logical, one per row of the table in the table's order) is true where the CNN classified the
  candidate as a soma. With `cells` an id is still a row of the table: row k of `cell_locations` (its intensity,
  diameter and elongation) is label id k, so the ids have gaps. The dtype follows the table's row count, not the
  number of rows marked.
- **Rows at one voxel.** A soma is 9 to 30 um across and a voxel is 20 um, so a few rows fall in the same voxel
  (in YX001 638 of 449,566 rows share a voxel with an earlier row, 279 of the 243,695 cells; never more than two
  rows a voxel). The voxel is marked once: with the lowest row number (`rows`, `cells`), or with class 2 if any
  of its rows is a soma (`classes`).
- **Same sample.** LightSuite keeps a sample's files in one folder named after the sample, and the stacks of
  different brains are of similar sizes (YX001 739 x 616 x 359, DK026 739 x 616 x 350), so a table marked on
  another brain's stack would not show in the numbers. The urls must therefore lie in folders of one name (the
  last folder of each path; `YX053` in two zips is one name), or `open_array` raises. A labels file whose `igood`
  has another number of values than the table has rows is refused too.
- **Shape, dtype, voxel size.** `zyx`: tifffile's first series of the stack without its axes of length 1, which
  must be a z axis (tifffile's `Z`, or `I`/`Q` for pages that say nothing more), `Y` and `X`. This is how
  `tiff-zip-member-krokicki-17` shapes the same file. A single page, a channel axis or an RGB stack raises with
  what tifffile reports. `voxel_size_nm` is `None`: the files state no voxel size for the grid (`voxel_um` is the
  binding's, and the raw's snippet reports none for this TIFF either).
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` reads the first 32 bytes of each url, the
  three coordinate columns of the table, `igood`, and the stack's header. The members of this zip are deflated,
  so each is fetched whole (`io.fetch`): 8.9 MB for the table, 87 KB for the labels and 151 MB for the stack,
  which the raw's snippet fetches too, so a job that opens both pays for it once (smoke on the example binding
  fetched 155,181,840 bytes in all). No pixel is decoded. `read` paints the region it is asked for from the
  points held in memory (sorted by page, one entry a marked voxel) and keeps nothing.

## How the params are chosen

- `voxel_um`: from the record (`imaging.voxel_size_nm` / 1000; 20000 nm here), the dataset's README ("20 um
  isotropic") or the stack's name (`sample_register_20um.tif`). Left out, the error states what the files say:
  `pixel_size_um`, how far the points reach in pixels and in um, the stack's columns, rows and pages, and the
  voxel size below which the points would leave the stack (19.99 um on each axis for YX001). That last number is
  a lower bound for a check, not the value: a wrong `voxel_um` that is too small is refused (rows fall outside
  the stack), one that is too large is not, and gathers the points in a corner of the stack.
- `mark`: `cells` where the label is to be the cells, which needs the labels url; `rows` for every candidate of
  the detector (in this dataset 24% of all candidates, 46% in YX001, are ones the CNN rejected); `classes` for
  both as a semantic label. The record's `classes` for `igood` say what the two values mean.

Nothing needs `harness describe`: what does not fit is refused with an error that says what the files hold.

## What is refused

| the files or params | the error says |
|---|---|
| no `voxel_um` | what the files state (above), and where to take the value from |
| a row outside the stack | how many of the rows, the first one's row number, x, y, z and voxel, and what the files state |
| `mark` not one of the three; `cells`/`classes` without a labels url; a labels url with `rows` | the three choices and what each needs |
| urls that are not one TIFF, one table and at most one labels file | the count of each, and what every url holds |
| a MATLAB v7.3 file with neither `cell_locations` nor `igood`; a table without `pixel_size_um` | the file's variables with MATLAB class, dtype and stored shape |
| a MATLAB file of version 5 to 7, or any other file | how the file starts; only v7.3 (HDF5) is read |
| `cell_locations` that is empty, not a single/double matrix, of fewer than 3 columns, or with a NaN in x, y, z | what it is; for a NaN the first such row |
| `cell_locations_columns` that does not start `x_px`, `y_px`, `z_px` | the names found |
| `pixel_size_um` that is not three sizes above 0 | what it holds |
| `igood` of another length than the table, with values other than 0/1, or all 0 with `cells` | both counts, the values found |
| urls in folders of different names | the folders and the urls |
| a stack that is not zyx | tifffile's axes, shape and page count |

## How the placement was checked

On the pixels of YX001's stack (359 pages of 739 rows by 616 columns, uint16), read whole. The cells express
tdTomato, so a soma placed right lies on a bright voxel. The measure is the raw at the marked voxels, in standard
deviations above the stack's mean, for the 243,695 rows with `igood` 1.

| placement | sd above the mean |
|---|---|
| column, row, page = x, y, z; `floor((v - 0.5) * pixel / 20)` (as this snippet reads it) | **+3.00** |
| the same without the half pixel, `floor(v * pixel / 20)` | +2.93 |
| `floor((v - 1) * pixel / 20)` | +2.99 |
| nearest multiple of the voxel, `round(v * pixel / 20)` / the same less one voxel | +2.07 / +2.39 |
| as read, one voxel before / after in z | +2.22 / +2.13 |
| as read, one voxel before / after in y | +2.01 / +2.05 |
| as read, one voxel before / after in x | +2.03 / +2.04 |
| pages, rows or columns mirrored | +1.12 / +0.90 / +1.11 |
| the other five orders of x, y, z (each column scaled by its own pixel size) | -0.08 to +0.70, and 10% to 65% of the rows outside the stack |
| the same voxels with z, y and x each shuffled among the rows | +0.99 |

The stack is 616 columns by 739 rows and y reaches 10259.9 pixels = 14774 um = 738.7 voxels, so the bounds
already say that y is the row; the pixels say the same.

**Counting from 1, and where a voxel starts.** The mean of the raw, interpolated at each cell's position, was
taken with the positions shifted along one axis, and the shift of the highest mean found (a parabola through the
peak; ten random tenths of the cells, mean and standard deviation). Shifts are in voxels, from the position
`v * pixel / 20 - 0.5` (numbers that count pixel edges from 0):

| axis | measured | pixels centred on whole numbers from 1 (as read) | pixels centred on whole numbers from 0 |
|---|---|---|---|
| x | -0.032 +- 0.002 | -0.036 | +0.036 |
| y | -0.027 +- 0.002 | -0.036 | +0.036 |
| z | -0.192 +- 0.004 | -0.125 | +0.125 |

All three are on the side of counting from 1. In z the cells sit 0.07 voxel (1.3 um, a quarter of a
full-resolution slice) further than that predicts; the snippet does not correct for it. The least x, y and z over
the 20,271,445 rows of the 34 tables are 1.44, 1.41 and exactly 1.0: no row lies below pixel 1.

**Every table of the dataset.** The 34 `cell_locations_sample.mat` and `cell_labels.mat` were fetched and placed
by this rule on the grid `samples.csv` gives for their brain (`registration_volume_size_yxz`; only YX001's
stack itself was fetched). All are v7.3 files with `pixel_size_um` 1.44, 1.44, 5 and the six column names, float32;
the row counts (165,090 to 917,401) and the counts of `igood` 1 equal `n_candidates` and `n_cells_cnn` of
`samples.csv` for every brain; no x, y or z is NaN; **no row of any table falls outside its grid**, and in some
brain the rows reach the first and the last voxel of every axis. 25,715 rows in all (118 to 1,999 a brain) share
a voxel with an earlier row, 17,592 of them cells.

**Through the snippet.** For YX001 and each `mark`, the whole array equals a label painted row by row from the
table with numpy (448,928 voxels for `rows` and `classes`, 243,416 for `cells`), and regions (256 x 256 boxes on
20 random planes, a run of planes, a reversed and stepped region, single voxels, negative indices, an empty
slice) equal the same voxels of the whole array. On small synthetic files (h5py-written v7.3 layout, anisotropic
pixels 2 x 3 x 5 um on a 10 um grid) rows on the first edge, exactly on a voxel's edge and just below it land
where the rule says, read by range and fetched whole; three rows at one voxel give the lowest number, the lowest
cell, and class 2; 66,000 rows give uint32; and every refusal of the table above was raised. `harness smoke` on
the example binding passes with the label's shape `[359, 739, 616]`, the raw's own, and `harness crop --n 4`
wrote four crops whose overlays show the points on bright somata.

## Known limits

- **A point, not a shape.** One voxel a row. `diameter_um` (8.7 to 29.7 um in YX001) is not drawn: at 20 um a
  voxel a soma is about one voxel. 0 means "no detected candidate here".
- **Automatic labels.** The table is the output of LightSuite's detector and `igood` of its CNN; nothing here is
  a manual annotation. `rows` marks artefacts as well as cells.
- **Half a voxel is the limit of the placement.** The points come from a stack 13.9 times finer in x and y and 4
  times finer in z than the grid, and the 20 um stack was resampled from it by the authors' pipeline, whose code
  is not in the deposit; the rule above is the one the pixels support, to about a tenth of a voxel.
- **One isotropic `voxel_um`.** A grid with another voxel on some axis is not read.
- **Only what this deposit's tables hold**: v7.3 files with `pixel_size_um` beside `cell_locations` (the deposit
  added it; a table straight out of LightSuite may lack it and is then refused with the variables it has).
- **The wrong sample's stack** is caught by the folder names and by rows outside the stack, not otherwise.
- **`voxel_um` too large** is not detected (see above).
