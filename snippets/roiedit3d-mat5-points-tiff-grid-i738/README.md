# roiedit3d-mat5-points-tiff-grid-i738

A label only. It marks the nucleus positions of a RoiEdit3D result on the grid of the aligned TIFF stack the tool
shows them on, as `zyx` `uint32` instance ids: 0 background and each row's number in the table (from 1, as MATLAB
numbers rows) at its voxel.

Written for figshare 3184546 (Toyoshima et al. 2016, "Accurate automatic detection of densely distributed cell
nuclei in 3D space"), Data1: `data/data1/<image>_edited.mat` or `<image>_edited_mod150622.mat` with
`data/data1/<image>_aligned.tif`, members of `data.zip`.

## What the files hold

`<image>_edited*.mat` is a MATLAB v5 MAT-file (not HDF5) saved by the authors' `roiedit3d_12.m`. The snippet parses
it itself, with numpy and zlib: a 128-byte header, then one element per variable, each zlib-compressed.

| variable | class | what |
| --- | --- | --- |
| `data_edited` | cell N x C | the table, one row per nucleus (193 x 24 for x1_worm1, 192 x 21 for x1_worm3) |
| `columnNames` | cell 1 x C | the names of its columns, as text |
| `imname` | char | the image's name, `140911_DiR_x1_worm1` |
| `scaling` | double 1 x 3 | `[0.24 0.24 0.252]`: x, y, z micrometres per voxel, the tool's parameter |
| `idx_frame`, `flag_oob`, `flag_repaired`, `params_em`, `sigma_default`, `emopt`, `myluts`, ... | | not read |

The cells of a row are of mixed kinds, which is why no numeric-array reader takes the file: `Check`, `OoB`,
`Repaired` are logicals; `uniqueID` and `frame` are uint8; `xc`, `yc`, `zc`, `S_11` .. `S_33`, `vol`, `pi_k`, ...
are doubles; `Name`, `Name_min_dist` and `Name_min_scdist` are Java strings (MATLAB class "opaque",
`java.lang.String`) or MATLAB text. The 21 columns of the `_edited.mat` files are the first 21 of the 24 of the
`_edited_mod150622.mat` files, which add `pi_k_Ch1` .. `pi_k_Ch3`; both forms are read the same way, by name.

`<image>_aligned.tif` is an ImageJ hyperstack, ZCYX float32, three channels in the order of `<image>.tif` (DiR,
mCherry, bright field). The label takes its slices, rows and columns; only the header is read.

## Where a row lies

`params.x`, `params.y`, `params.z` name the columns of the position: `xc`, `yc`, `zc`. They are MATLAB indices into
the aligned image as the tool holds it, `im(x, y, z)`: the centre of the first voxel is 1, x runs along the TIFF's
columns, y along its rows and z along its slices. So a row lies at

    index = floor(coordinate - 0.5)        per axis, 0-based

This is settled from the files, not assumed:

- **The authors' code** (`software.zip`, `src/peak_detection_12.m`, `src/roiedit3d_12.m`, `src/getImageMiji.m`)
  reads an image as `[width, height, depth]`, fits each nucleus in that array and uses `round(params_em(2:4, :))`
  as its x, y, z index; `roiedit3d_12` opens `[imname, '_aligned.tif']` and shows the table on it.
  `readme_data1.txt` says the same: the ground truth is read together with `<image>_aligned.tif`.
- **The pixels.** On the mCherry channel (index 1) of the aligned stack, the mean at the marked voxels is 37.7
  against a stack mean of 0.51 (x1_worm1) and 75.6 against 1.09 (x1_worm3), and 66 to 77 times the stack mean in
  each of the 12 pairs of Data1. With x and y exchanged it is 2.5 and
  3.9, and 114 and 122 rows leave the grid. The intensity centroid of the 7 x 7 x 7 voxels around each row lies a
  median -1.01, -1.01, -0.95 (z, y, x; worm1) and -1.03, -1.02, -1.02 (worm3) from the coordinate when voxels
  are counted from 0: the coordinates count from 1.

## Not the stack as acquired

The positions are **not** on the grid of `<image>.tif`. The aligned stack is larger (152 x 265 x 518 against
152 x 256 x 512 for x1_worm1), each slice is shifted by its own sub-pixel amount, and it is turned round, a
different way per image: x1_worm1's aligned stack is the acquired one with x and z reversed (slice 20 of the raw
is slice 131 of the aligned, mirrored left to right, correlation 0.98), x1_worm3's is the acquired one turned 180
degrees in the plane with z kept (0.99). No file of the deposit states the turn (`<image>_cum2tmp.mat` holds the
slice shifts only), so a row cannot be put on the raw grid from the files. At the same voxels of `<image>.tif` the
mCherry mean is 2.0 and 3.8, against 37.7 and 75.6 on the aligned stacks.

So the label pairs with `<image>_aligned.tif`, and the raw of the binding is that file's channel 1
(`tiff-zip-member-i566` with `channel: 1`). The snippet reads `imname` and refuses a TIFF whose file name is not
`<imname>_aligned`: x1_worm3's rows would all fit inside its raw stack and be painted in the wrong places.

## urls

Two, in any order, told apart by their first bytes:

1. the MAT-file, `<zip>::data/data1/<image>_edited.mat` or `..._edited_mod150622.mat`;
2. the TIFF, `<zip>::data/data1/<image>_aligned.tif`, the file the paired raw reads.

Both are deflated zip members and are staged whole (the MAT-file is about 50 kB; the TIFF, about 140 MB in the
zip, is the member the raw stages anyway, so the label adds no bytes to a job that reads both). No globs: one label entry per image.

## Params

None is found with `harness describe`; each comes from the snippet's own errors.

- `x`, `y`, `z`: always needed. Leave one out, or name a column the table does not have, and open fails with
  every column of the table, its name and what it holds, for example `'xc' (numbers 21.4689 to 512.581)`,
  `'frame' (number 1)`, `'Name' (java.lang.String)`. For a RoiEdit3D table they are `xc`, `yc`, `zc`. A column
  whose cells are not single finite numbers, the same column twice, or columns that put a row outside the TIFF
  (x and y exchanged) are refused with the same list.
- `frame`: only for a table with rows of several time frames (the tool also tracks time lapses). Open then fails
  with the frames and their row counts, and `frame` keeps the rows of one. The Data1 tables have frame 1 only and
  need no `frame`.
- `radius`: 0 by default, a row marks exactly its voxel. With `radius: r` every voxel within r voxels is marked
  (a ball, cut at the grid's faces; a voxel in reach of several rows takes the nearest, the lower row number of
  two equally near). It is a mark for the eye. The table's `S_11` .. `S_33` (the covariance of the ellipsoid the
  tool fitted) are not painted.

## What the array is

- `axes` `zyx`, `shape` the TIFF's slices, rows, columns, `dtype` `uint32`.
- A marked voxel holds the row's number in `data_edited`, from 1, also when `frame` keeps only some rows. It is
  not `uniqueID` (the tool's own number, with gaps: 1 to 224 for 193 rows).
- Of several rows in one voxel the lowest row number is painted (it happens in none of the 12 tables of Data1:
  2297 rows, 2297 voxels).
- `voxel_size_nm` is `scaling` in nanometres (`{z: 252, y: 240, x: 240}`), `None` when the file has no `scaling`
  of three positive numbers. The aligned TIFF's own tags say 240 nm and 252 nm as well.
- `access` is `plane`: the table is read at open, so a read costs no bytes and paints only the region asked for.

## Limits

- One image per entry; a table is refused when a row lies outside the TIFF, never clipped.
- Little-endian MAT v5 files only (`IM`); a v7.3 file (HDF5) is refused by name.
- The TIFF must be a stack with z, y and x (channels allowed and ignored). Data3 of the same deposit (a 2-D time
  lapse) and Data2 (a 4-D time lapse whose aligned TIFF is not in the deposit) are not read.
- A table without `imname` is not checked against the TIFF's name.
- Labels are single voxels: about one marked voxel per slice, so a crop must be taken where they are.
