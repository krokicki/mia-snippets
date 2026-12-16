# shrec-particle-locations-mrc-grid-krokicki-449

A label only. Reads the particles of one **SHREC Cryo-ET `particle_locations.txt`** and marks them on the grid of
an **MRC volume of the same tomogram**, as a `zyx` instance label of that volume's shape. Written for the SHREC
2021 dataset (Dataverse doi:10.34894/XRTJMA, `shrec21_full_dataset.zip`), ten simulated tomograms, each a folder:

```
model_N/reconstruction.mrc        float32, zyx 512 x 512 x 512, deflated to 498 MB    the raw
model_N/class_mask.mrc            float32, same grid, class ids 0-15, 2.4 to 3.7 MB deflated
model_N/occupancy_mask.mrc        float32, same grid, particle ids 0-N, 2.5 to 3.8 MB deflated
model_N/particle_locations.txt    1192 to 2909 rows, 50 to 123 KB    vesicle 62 288 177 NaN NaN NaN
                                                                     3D2F 124 112 309 79.4005 216.2242 35.9804
```

The table holds positions, not voxels: it says where a particle's centre is, not which voxels it covers (the
occupancy mask does).

## Urls

Two, in either order, told apart by their first bytes: the table (text) and an MRC volume of the tomogram (binary:
its header has NUL bytes). Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read, for
`nx, ny, nz` and the voxel size: one range request of `io`'s 1 MiB block for a plain file or a stored member, and
**a deflated member is staged whole** with `io.fetch`, since it cannot be read by range. So bind the smallest MRC
of the tomogram that has its grid: for the tested zip `occupancy_mask.mrc` (3 MB deflated, and the array the
dataset's own code indexes with the table), not `reconstruction.mrc` (498 MB), unless that is staged anyway. The
table is read whole at open.

The header may be little- or big-endian, with or without the `MAP`/machine stamp (`reconstruction.mrc` has
nothing but its sizes and mode), any MRC2014 mode, axis order `1 2 3` or `0 0 0` (unset, read the same way:
columns x, rows y, sections z).

## The table

Text without a header: every line that is not blank is one particle, its fields separated by spaces or tabs.

```
class X Y Z rotation_Z1 rotation_X rotation_Z2
```

- `class`: a name, here a PDB id (`4V94`, `1S3X`, ...), `vesicle` or `fiducial`. Used only by `classes`.
- `X Y Z`: finite numbers, voxel indices of the tomogram (below). Whole numbers in the tested files.
- the three rotations: numbers or `NaN` (every vesicle and fiducial row of the tested files has `NaN NaN NaN`).
  Checked to be that, and not used.
- A row may end after `Z`: the four columns in which the dataset's `misc/eval.py` takes results.

A BOM, CRLF line ends, blank lines and a missing final newline are accepted.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header. `uint16` (`uint32` for a table of more than 65,535
  rows). Access `plane`: a plane costs no bytes once the table is read, so the harness can search a whole plane
  for a particle. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a particle holds its **1-based row number** (blank lines are not counted; the
  tested files have none, so there it is the line number; ids restart in every table). In this dataset that is
  the particle's id in `occupancy_mask.mrc` of the same folder, so the two labels of a tomogram share their ids.
  Background means "no particle centre here": with `radius` 0 every voxel of a particle but one is background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), `None` when its cell is 0, as in every MRC of the tested
  zip. The table states none; the dataset's readme gives 10 Å.

## Where a particle goes

```
column  x = floor(X + 0.5)
row     y = floor(Y + 0.5)      rows and sections as the MRC stores them
section z = floor(Z + 0.5)
```

`X Y Z` are **array indices from 0**: no offset, no mirror, and so no param for them. The dataset says so in its
code, not in its readme: `misc/eval.py` reads a row as `pdb_id, x, y, z, *_`, clips coordinates to `0..511` and
looks a particle up as `occupancy_mask[p_z, p_y, p_x]` on the array `mrcfile` returns, and
`misc/example_visualization.py` cuts `data[z, y0:y1, x0:x1]`. It was measured too (Tested on). A coordinate with a
fraction goes to the nearest voxel (.5 goes up).

## Params, and how each is chosen

Both are optional and neither needs `harness describe`.

- `classes`: a list of class names, or one name. Only the rows of these classes are marked; the ids stay the row
  numbers of the whole table. Names are compared as written. A name the table lacks raises an error that lists
  the table's classes and the rows of each, e.g. `1BXN (96), 1QVR (125), ..., fiducial (13), vesicle (6)`: choose
  from it. Without it every row is marked. For one label per class, bind the same urls once per class under
  different label keys.
- `radius` (voxels, 0 to 512, default 0). 0: a particle is its one voxel. `r > 0`: every voxel whose distance to
  a particle's voxel is `<= r` holds that particle's id, a ball `2r + 1` voxels across cut at the volume's faces;
  a voxel in reach of several particles takes the nearest, the lower id of two equally near. The table gives a
  position and **no size**, so a ball is the binding's choice of mark, not a segmentation.

## Refused, at open

Each error names the file and, for a row, the line, and says what the snippet reads.

- **A particle outside the volume**: the table is not in voxels of this volume. The error gives the grid, the
  range the table has, how many particles are outside and the first of them. There is no param to drop it.
- A line that does not have 4 or 7 fields (an `x y z` table, commas, a comment), whose X Y Z are not finite
  numbers (a header line), or whose rotations are neither numbers nor NaN. The error shows the line.
- A table that is not UTF-8 text or is over 64 MiB.
- Urls that are not exactly one text file and one MRC (the error shows how each starts); an MRC whose axis order
  is not `1 2 3` or `0 0 0`, or whose mode is none of MRC2014's.

## Binding it

One label per table: `urls` the table and an MRC of its tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (each particle its own id; the binding schema has no points type). A 256 x 256 crop
of the tested data holds 0 to 4 marks, and the sections outside the 174 or so that hold particles hold none.

## Known limits

- **A mark is not always inside its particle's mask.** In the tested tomograms 79 % of the 18,908 rows lie on a voxel
  of their own id in `occupancy_mask.mrc`, 21 % on background and 4 on a neighbouring particle: the centre
  of a complex with a cavity or a cleft is not one of its voxels. The table is right all the same (below).
- Two particles in one voxel: the lower id keeps it and the other is not in the label. None of the ten tested
  tables has such a pair.
- Tested on `shrec21_full_dataset.zip` only. The dataset's `shrec21_full_dataset_no_mirroring.zip` has its masks
  on a 512 x 512 x 180 grid beside a 512-section reconstruction; its tables were not read, and a table whose Z
  indexes one grid is refused on the other only when a particle falls outside it. Other SHREC editions were not
  read either.
- The class of a particle is not in the label (`classes` selects, it does not encode): `class_mask.mrc` has it.
- Only an MRC gives the grid. One table and one volume per label: no globs.
- The particles are kept in memory and a read looks at every particle once per section: the whole 512-section
  label of the largest tested table (2909 rows) reads in 0.5 s, a plane in a millisecond. With a radius each
  particle near the region is painted in a Python loop (0.8 s for that label with `radius: 3`). Slow for
  millions of particles.

## Tested on

`examples/dataversenl-xrtjma-shrec2021-cryoet-simulated.yaml`: nine tomograms (`model_0` to `model_8`), each with
its reconstruction (`mrc-em-zip-member-krokicki-127`), class mask and occupancy mask
(`mrc-zip-member-ids-krokicki-212`) and the points label of this snippet on the occupancy mask's grid. `model_9`
is left out because ten reconstructions deflate to 4.98 GB and the masks to 59 MB, more than a job's 5 GB when
nothing is cached; its table and masks were measured with the others.

All ten tables and their masks were staged and compared, the label read whole through this snippet:

- **Tables.** 1401, 2078, 2201, 2909, 2159, 1882, 1919, 1192, 1466 and 1701 rows (18,908), every row 7 fields,
  LF line ends, X Y Z whole numbers, x 7 to 508, y 4 to 511, z 166 to 339; 15 classes in each (13 PDB ids,
  `vesicle`, `fiducial`); 9 to 19 rows a table with `NaN NaN NaN` rotations, all of them vesicles and fiducials.
- **Row N is id N.** In every tomogram the ids of `occupancy_mask.mrc` are 1 to the number of rows, and
  `class_mask.mrc` gives all the voxels of id N one class, the class of row N: 18,908 of 18,908 rows.
- **Indices from 0.** The bounding box of id N is centred on row N's coordinate: the median of centre minus
  coordinate is 0.00 voxel on x, y and z in each of the ten tomograms (the centroid +0.08 to +0.14); counting
  from 1 would put it at -1. The number of rows that lie on a voxel of their own id, taken at the coordinate
  shifted by -3 to +3 voxels along x in `model_0`, is 967, 1119, 1146, 1107, 1158, 1150, 1013: symmetric about
  no shift, and so it is on every axis of every tomogram (the counts at +s and -s differ by under 7 % of
  it).
- **No mirror, no swap.** Rows on a voxel of their own id, `model_0`: 1107 of 1401 as read; 13 with y mirrored,
  47 with z mirrored, 17 with x mirrored, 18 with x and y swapped, 16 with x and z, 20 with y and z. The other
  nine tomograms give 78 to 81 % as read and 0.7 to 3.5 % otherwise.
- **The marks.** Each label is `zyx` 512 x 512 x 512 `uint16`, marks one voxel per row (no two rows share one),
  on sections 166 to 339, and equals an independent painting of the table voxel for voxel. Under the marks the
  occupancy mask holds the same id or 0, and another id for 4 marks (one each in `model_1`, `2`, `4`, `7`); the
  class mask holds the row's class or 0, another for the same 4. `classes: [4V94]` on `model_0` marks its 107
  rows, on class 1 or background of the class mask. `radius: 3` on `model_0` marks 172,323 voxels: 133,061 on
  their own id, 39,261 on background, 1 on another id.
- **Harness.** `smoke` ok from an empty cache, 4,537,519,593 bytes fetched: 9 raws and 27 labels, all
  512 x 512 x 512; the warnings are the label dtypes (`int32` and `uint16` against the record's `float32`
  and `unknown`). The bytes are the nine
  reconstructions, eighteen masks and nine tables; the points labels add the tables, 325,636 B. `crop --n 4` with
  two seeds made 4 crops each; every points PNG (16-bit) holds exactly the ids the table puts in its box, at
  their pixels (0 to 4 a crop), 11 of the 13 marks on the same id in the instance PNG and two on background.
  `verify` reports only `crop.json has no licence`: the Record block of the issue has no licence field.
  `describe --binding` finds one component per id on every plane of the points labels.
- **Synthetic files** over the harness's local range server (40 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting, for radius 0, 1, 2, 5 and 50; `classes` as a list and as a string and the
  error that lists the classes; rounding, the faces of the volume and two particles in one voxel; both url
  orders; tabs, CRLF, exponents, a BOM, blank lines, 4-field rows and a missing final newline; a table without
  rows; more than 65,535 rows; little- and big-endian headers with and without the machine stamp, axis orders
  `1 2 3` and `0 0 0`, a header with a voxel size; a volume of which one block is fetched; a server without
  Range; stored and deflated zip members; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
