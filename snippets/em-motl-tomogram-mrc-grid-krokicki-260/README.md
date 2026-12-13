# em-motl-tomogram-mrc-grid-krokicki-260

Reads **one tomogram's rows of an EM motive list** as a label on that tomogram's grid. A motive list is the
20 x N float table of TOM, AV3 and subTOM (an `.em` file: 512-byte header, then 20 values per row), and one list
can hold the points of many tomograms at once, told apart by the tomogram number in column 5. Written for
`empiar-12795-psd95-synapse-cryoet`, whose only label file is such a list: 292,789 points on the pre- and
postsynaptic membranes of 34 tomograms. `mrc-em-zip-member-krokicki-127` paints a whole list on one volume and
fails there.

| urls | what comes back |
|---|---|
| two, in either order: the EM motive list and the MRC volume of one of its tomograms | `zyx` ids on the volume's grid, 0 background; `access: plane` |

Which url is the list is read from the headers. Of the volume only the header is read (its shape and voxel
size); the list is read whole at open (80 bytes a row, 23.4 MB here) and a plane is painted from it in memory,
so a read costs no bytes. The raw tomograms are read by `mrc-http-3`.

## What a row is

Columns are counted from 1. The snippet reads 5 (tomogram number), 6 (feature index), 8-10 (x, y, z), 11-13
(shifts) and 20 (class), and reports 2 and 3 in its errors.

- **Position → voxel.** `voxel = floor(position + 0.5) - 1` on each axis: positions count from 1 (a motive list
  is a MATLAB table), in the stored order of the volume, nothing mirrored. With `shifts: true` the position is
  columns 8-10 plus columns 11-13.
- **Mark.** A kept row marks its voxel with its id; with `radius` r every voxel within r voxels of it too. A
  voxel in reach of several rows takes the nearest, the earlier row of two equally near. Each voxel is decided
  alone, so any region reads as the same voxels of the whole array.
- **Id.** `ids: particle` (default) is the row's number in the whole list, from 1 (in this list column 4 holds
  the same number); `feature` is column 6, `class` column 20. The dtype is the smallest of uint8, uint16 and
  uint32 that holds the largest id of the whole list, so every tomogram of a list has the same one.

## Params, and how each is chosen

No param needs `harness describe`: the snippet's errors list what the file offers.

- **`tomogram`** (always needed): the tomogram number of column 5. Leave it out once and the error lists every
  number of the list with its rows and what the other columns say of them, e.g.
  `5: 3360 rows (column 2: 1: 3360; column 3: 6: 3360; feature, column 6: 1: 1206, 2: 2154; class, column 20: 1: 3360)`
  (`value: rows`). Which file a number belongs to is the dataset's convention, to be taken from its documents.
  For EMPIAR-12795 the entry's XML names column 2 "Dataset number" and column 3 "Tomogram number": tomogram 5
  is `D01_TS_06_aligned.rec`. The running number of column 5 is **not** the file's number (it skips files and
  runs across datasets).
- **`feature`** (optional): keep only the rows with this value in column 6, for one label per feature.
- **`class`** (optional): keep only the rows with this value in column 20. Here `class: 1` drops the 42 rows of
  class 2, whose score is 0 and whose shifts are -32: failed alignments, not points.
- **`ids`** (optional): `particle`, `feature` or `class`, see above. `feature` or `class` with
  `segmentation_type: semantic` when the column names a kind of structure; `particle` with `instance` when each
  row is an object of its own.
- **`shifts`** (optional, default false): add columns 11-13. By the AV3/subTOM convention the refined position
  of an aligned particle is position plus shift, but lists differ (`mrc-em-zip-member-krokicki-127` measured the
  opposite on its lists), so choose by measurement: read the raw at the marked voxels both ways; the right
  reading is the darker one (for dark-density tomograms).
- **`radius`** (optional, default 0): the ball around each row, in voxels. A list gives no size: use half the
  thickness of the structure the points sample, from the voxel size.

Errors that name the choices: a missing or unknown `tomogram` (the list above); a `feature` or `class` the
tomogram does not have (its values with their rows); two urls that are not one list and one volume (what each
is); rows outside the volume (how many, the first, their span, their classes, and the tomogram numbers whose
rows all fit the volume).

Two checks that the volume is the rows' tomogram:

1. Every kept position of columns 8-10 must be a voxel of the volume. A position that leaves the volume only by
   its shift is allowed (2 rows of tomogram 28 here, by under a voxel) and marks what of its ball is inside.
2. When the volume's file name has the form `D<n>_TS_<m>...` and columns 2 and 3 are the same in all of the
   tomogram's rows, they must be n and m. This is the naming of EMPIAR-12795 and catches the pairing that fits by
   size but is wrong (tomogram 4 on `D01_TS_06`): the error names the tomogram number that belongs to the file, or
   says that the list holds no rows for it. Other file names pass unchecked.

## Measured on the dataset

On `D01_TS_06_aligned.rec` (tomogram 5, 3,360 rows), in standard deviations of the middle plane; membranes are
dark:

| reading | raw at the points |
|---|---|
| centre minus surround (within 1 voxel minus 6-10 voxels away), as read | -0.18 |
| x mirrored / y mirrored / x ↔ y | -0.04 / -0.01 / -0.02 |
| moved 40 voxels in x / y | -0.07 / +0.05 |
| the rows of tomograms 4, 6, 8 instead | +0.02 / -0.02 / 0.00 |
| mean of the marked voxels minus the rest: columns 8-10 / with shifts | -0.70 / -0.96 |
| rows shifted 4-6 voxels: columns 8-10 / with shifts | -0.19 / -0.91 |
| inside the label, radius 2 / 3 / 4, with shifts | -0.97 / -0.98 / -0.96 |

Along the local normal of each sheet the mean profile is a dark line 5-6 voxels wide at the points (depth -0.9
without the shifts, -1.6 with them), a bright cleft, and the second membrane 27-30 voxels on. The two features
of a tomogram are those two sheets (nearest row of the other feature: median 34 voxels, 40 nm). Rows of one
feature are 3.5-4.4 voxels apart. All 292,789 positions lie inside the volume named by columns 2 and 3.

Not settled by measurement: the z direction (z mirrored still lies on membrane, -0.24, because the membranes
run through the slab) and the count from 1 against 0 (-0.18 against -0.17); both are taken as the format has
them, as `mrc-em-zip-member-krokicki-127` measured on particles.

## Known limits

- **A label is marks, not a segmentation**: balls around sample points. It covers the part of a membrane the
  depositors sampled (the synaptic contact), not the whole membrane, so background means "not sampled".
- **Which feature index is which structure is not in the file.** In EMPIAR-12795 feature 1 lies on the membrane
  of the vesicle-filled (presynaptic) terminal in the two tomograms where that was looked at; the entry does not
  say it, and it was not checked on the other 32.
- The file-name check knows one naming, `D<n>_TS_<m>`. Elsewhere only the bounds check guards the pairing, and
  a wrong tomogram of the same size passes it.
- The volume must be an MRC file with `mapc/mapr/maps = 1 2 3` (as `mrc-http-3` reads); an EM volume is refused.
  A deflated zip member is staged whole for its header.
- Columns 14-19 (shifts before rotation, angles) are not read; the marks have no orientation.
- A list above 256 MB is refused. Opening N labels of one list parses it N times (from the cache).

## Example

`examples/empiar-12795-psd95-synapse-cryoet.yaml`: the 93 ultra-fresh tomograms as raw (`mrc-http-3`) and 34
labels, one per tomogram number of the list, `{tomogram: N, ids: feature, class: 1, shifts: true, radius: 2}`,
semantic ids 1 and 2. The 59 tomograms of D00 and D05 have no rows in the list and no label.

- `harness smoke`: `ok: true`, no errors, 93 raw and 34 label shapes equal pairwise, 120,941,200 bytes fetched
  (the list and one header block per tomogram). Warnings only on dtype against the record: the 34 labels are
  uint8 (the record gives the table's float32) and the 14 D00 raws are uint8 (`mrc-http-3` follows their IMOD
  stamp; the record says int8).
- `harness crop --n 4`, `verify`, `preview`: 4 crops, no errors from the crop; `verify`'s only finding is
  `crop.json has no licence` (the issue's record block carries no `license`). One crop is on a labelled tomogram
  (D02_TS_04, z 257) and carries the label; the other three are on tomograms without rows.
- The reads the issue asks for, each as a binding of one raw and one label:
  - `D01_TS_06_aligned.rec` with `tomogram: 5`: ok, label `[170, 928, 960]` uint8.
  - `D00_TS_10_aligned.rec` (121 planes, the read that failed) with no `tomogram`: the error lists the 34
    numbers. With `tomogram: 5`: `the rows of tomogram 5 state dataset 1, tomogram 6 (columns 2 and 3), and the
    bound volume is named for dataset 0, tomogram 10 … No row of the list states dataset 0, tomogram 10: the
    list holds no points of this volume, which has no label here`. That volume has no label in this deposit.
  - `D01_TS_06_aligned.rec` with `tomogram: 4`: refused, `The rows of that volume are tomogram 5`.
- Checked off the harness on the whole of `D01_TS_06`: radius 0 gives exactly the 3,360 voxels of the rows;
  regions, steps and single indices read as the same voxels of the whole array; a block painted by brute force
  (nearest row within 2 voxels) is equal.
- Looked at: the points over planes of D01_TS_06, D01_TS_02, D03_TS_02 and D04_TS_10. They follow the two dark
  membrane lines on either side of the cleft, feature 1 on one and feature 2 on the other; where a membrane lies
  in the plane (the top of D01_TS_02) they are spread over its face.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
