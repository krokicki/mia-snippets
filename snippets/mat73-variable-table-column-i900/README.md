# mat73-variable-table-column-i900

Reads one array of one MATLAB v7.3 MAT-file with `h5py`, by range, from a plain URL (https, public `s3://`) or a
zip member (`<zip url>::<member>`). Exactly one URL per array. A v7.3 MAT-file is an HDF5 file behind a
512-byte text header (`MATLAB 7.3 MAT-file ...`), which h5py skips.

The array is either

- **a numeric variable**, named by `key` (`RECON`, `maskCellpose`), or
- **the array in one cell of a MATLAB table**, named by `key` (the table), `column` and, where the table has
  several rows, `row`: what MATLAB reads as `maskODTSAS.Cell{1}`.

and a **mask stored as floats** (a MATLAB `double` of 0.0 and 1.0) is presented as integers with `ids: true`.

Written for `zenodo-8188948-odt-sh-sy5y-segmentation` (issue 900): four optical diffraction tomography volumes
with their masks, one file each. No earlier snippet reads them whole: `hdf5-zip-member-krokicki-134` reads
`RECON` and the logical `maskCellpose` of two files, returns the float64 `maskCellpose` of the other two as
stored (`label 2: dtype float64 is not an integer type`), and has no way to name a mask inside a table.

## What the files hold

From this snippet's key error on each file (MATLAB class, dtype, stored shape; `dx`, `n_imm` and `rayXY` are
small numbers that go with the reconstruction):

| file | RECON | maskCellpose | maskManual (table, 1 row) | maskODTSAS (table, 1 row) |
|---|---|---|---|---|
| `REC_SH-SY5Y_1.mat` | single 802³ | logical | Nucleoli, LS: logical | Cell, Nucleoli, LS: logical |
| `REC_SH-SY5Y_2.mat` | single 736³ | logical | Nucleoli: logical, LS: **double** | Cell, Nucleoli, LS: logical |
| `REC_SH-SY5Y_3.mat` | single 654³ | **double** | Nucleoli, LS: logical | Cell, Nucleoli, LS: logical |
| `REC_SH-SY5Y_4.mat` | single 680³ | **double** | (no such variable) | Cell: **double** |

Every mask has its file's `RECON` shape. `maskManual` has no `Cell` column in any file.

## A table

A MATLAB table is a class object. Its dataset (`maskManual`, uint32 `[1, 6]`, `MATLAB_class` `table`,
`MATLAB_object_decode` 3) holds only a reference: `[0xDD000000, 2, 1, 1, object, class]`. What the object was
saved with is in `#subsystem#/MCOS`, a cell array whose first cell is a byte table (the names of classes and
properties, a row per object, and per object a block of `(property, kind, cell)` triples) and whose other cells
are the property values. The snippet decodes that table and takes three properties of the object:

- `varnames`: a cell of char arrays, the column names (`Cell`, `Nucleoli`, `LS`);
- `nrows`: the number of rows (1 in these files);
- `data`: a cell with one entry per column. A column whose rows are cells is itself a cell array of `nrows`
  references, each to the array of one row, a dataset under `/#refs#` with a name that says nothing
  (`/#refs#/e`, `/#refs#/t`).

`key: maskManual, column: Nucleoli` follows those references to its array. The names under `/#refs#` differ
from file to file and are never a `key`: a key that starts with `#` is refused with the file's variables.

A column that is not cells of one array each (a numeric column, with a table row per index, or a column of
text) is refused with what it is. An object of another class, or a table saved in a layout this snippet does
not know, is refused as `variable 'x' is a MATLAB object that cannot be read as a table: ...`.

## What it returns

- **Axes.** MATLAB writes its dimensions reversed, so a `(row, column, slice)` volume is stored `[slice,
  column, row]`: storage order `zxy`, presented `zyx`. A matrix is stored `xy` and presented `yx`. An array of
  another rank, one whose MATLAB dimensions mean something else, or a dataset MATLAB did not write (no
  `MATLAB_class`) needs `params.axes`.
- **dtype.** The dataset's own: `float32` for a `single`, `uint8` for a `logical`. With `ids: true` a float
  array is the signed integer type of its width (`float64` → `int64`, `float32` → `int32`), value for value.
  Each block read is checked: a value that is not a whole number of that type (0.5, NaN, inf) raises, with the
  number of such values and the first few of them. Nothing else is cast and nothing is thresholded.
- **Reads.** The region becomes one h5py hyperslab in storage order (a backward slice is read forward and
  reversed in memory), then transposed. Only the chunks under the region are inflated. Of a file read by range,
  the bytes that hold those chunks are read ahead of h5py in few, long requests (Planned reads, below).
- **Access.** `chunk` for a chunked dataset, `plane` for a contiguous one, `file` when the file had to be
  fetched whole (a deflated zip member, a server without Range).
- **Voxel size.** `None`: a MAT-file has no place for one. These files state `dx`, "object space sample size in
  XY" in micrometres (0.14494, 0.18475, 0.14822, 0.19997 for files 1 to 4), and nothing for z, so the snippet
  does not make a voxel size of it.

## Params

All are chosen from this snippet's own errors; `harness describe` on the URL says only `format: unknown`
(the file starts with MATLAB's text header) and is not needed.

- `key`: the variable. Left out, or not in the file, the error lists the file's variables. For
  `REC_SH-SY5Y_3.mat` with no key:

  ```
  params.key is needed: the name of the variable to read; the file's variables (MATLAB class, dtype, stored
  shape): RECON (single, float32 [654, 654, 654]); dx (double, float64 [1, 1]); maskCellpose (double, float64
  [654, 654, 654]); maskManual (a table of 1 row with the columns 'Nucleoli' (logical, uint8 [654, 654, 654]),
  'LS' (logical, uint8 [654, 654, 654])); maskODTSAS (a table of 1 row with the columns 'Cell' (logical, uint8
  [654, 654, 654]), 'Nucleoli' (logical, uint8 [654, 654, 654]), 'LS' (logical, uint8 [654, 654, 654])); n_imm
  (double, float64 [1, 1]); rayXY (double, float64 [73, 2])
  ```

  The image is the variable of the record's shape and dtype; a label is a variable or table column of the
  same stored shape. A struct's field is named `struct/field`. The listing costs the root's members, the object
  table and the headers of the tables' cells (about 8 MB of these files), and no voxel.
- `column`: with a table as `key`, the column. Left out or wrong:

  ```
  params.column 'Cell' is not a column of the table; 'maskManual' is a table of 1 row with the columns
  'Nucleoli' (logical, uint8 [654, 654, 654]), 'LS' (logical, uint8 [654, 654, 654])
  ```

  Set on a variable that is not a table, it is refused (with the same list as `key`).
- `row`: the table row, from 1 as MATLAB counts. Not needed for a table of one row. For a table of several it
  is required, and the error states the rows and what the column holds in each
  (`Column 'A' holds, by row: 1: logical, uint8 [5, 7, 6], 2: ...`).
- `ids`: `true` on a label that the listing shows as `double` or `single`. Without it such a label fails
  smoke with `dtype float64 is not an integer type`. It changes nothing for a logical or integer array. Do
  not set it on an image: a read of `RECON` with it raises `params.ids: variable 'RECON' holds values that are
  not whole numbers of int32 ...`.
- `axes`: storage order, one `czyx` letter per stored dimension, when the default above does not hold.

## Tested on

`examples/zenodo-8188948-odt-sh-sy5y-segmentation.yaml`: the four `RECON` volumes as raw and every mask of
every file as a label of its raw (20 labels: `maskCellpose` of each file, the two `maskManual` columns of
files 1 to 3, the `maskODTSAS` columns), `ids` on the four that are doubles. The uint8 `maskCellpose` of file 1
is label 0 and the float64 one of file 3 is label 12.

`harness smoke` on that binding, with `MIA_HARNESS_JOB_BYTES=5000000000` and
`MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

```
ok: true
shapes.raw:    [802, 802, 802], [736, 736, 736], [654, 654, 654], [680, 680, 680]
shapes.labels: 6 x [802, 802, 802], 6 x [736, 736, 736], 6 x [654, 654, 654], 2 x [680, 680, 680]
errors: []
warnings: label 0..7, 9..11, 13..17: dtype uint8 is not the record's ['float64']
          label 8, 12, 18, 19: dtype int64 is not the record's ['float64']
bytes_fetched: 290964746
```

The warnings are the point of `ids`: the record gives the label's dtype as it is stored in the sample file
(float64), a label has to be of an integer type, and the logical masks are uint8. The run took 9 minutes
and 58 answered requests (289 more were refused with 429 and repeated, Limits); before reads were planned it
took 14 minutes for 176,669,962 bytes. It fetches more now because a request is 8 MiB where it was 1 MiB.

**The crop job.** `harness crop --n 8` on the same binding, from an empty cache: 8 crops made (4 placed on an
annotation, 4 at random, in files 2 and 4; 6 and 2 labels each), no error. `harness verify` finds one fault in
each, `crop.json has no licence`: the record block of the issue, which this run was given, has none. It took
23 minutes and 1,037,550,858 bytes in 201 answered requests; zenodo.org refused another 938 with 429, which `io`
repeats (Limits). The first head of this snippet read the same kind of job in 1 MiB requests, one at a time: its
crop job fetched 828,884,234 bytes in more than 800 answered requests and ran into the job's run limit.

**Axis order.** The record states none and the volumes are cubes, so shapes say nothing. Three whole masks of
`REC_SH-SY5Y_3.mat` were read through this snippet (`read({})`, about 22 MB of the file for all three) and
measured along each presented axis:

| mask | voxels set | z | y | x |
|---|---|---|---|---|
| `maskODTSAS.Cell` | 1,144,969 | planes 260..376 (117) | 121..570 (450) | 244..630 (387) |
| `maskCellpose` (float64, `ids`) | 1,050,193 | 249..386 (138) | 264..463 (200) | 326..484 (159) |
| `maskManual.Nucleoli` | 3,872 | 303..319 (17) | 350..374 (25) | 416..441 (26) |

The cell is thinnest along the presented z (17 to 20 µm at `dx` 0.148 µm, against 30 to 67 µm across), which is
what a cell on a coverslip looks like along the optical axis, and both cell masks sit at the same depth. So the
dimension MATLAB has third (stored first) is z, as the default has it. Which of the other two is y is MATLAB's
(row, column) convention and is not measured; raw and labels of a file are read in the same order, so they
agree either way. The float64 `maskCellpose` holds only whole numbers over all 654³ voxels (the `ids` check
passed on the whole array).

**Raw against label.** One window of that file (z 318, y 236..491, x 277..532) was read through the snippet
from `RECON` and from three masks; each mask window equals the same window of the whole read above. `RECON`
there is 1.3370 to 1.4187 with median 1.3380 (the file's `n_imm` is 1.338, the medium). Mean `RECON` inside the
mask minus outside it, with the mask as read and moved against the raw:

| mask | voxels set | as read | y and x exchanged | y reversed | x reversed |
|---|---|---|---|---|---|
| `maskCellpose` (`ids`) | 11,290 | 0.0185 | 0.0169 | 0.0065 | 0.0079 |
| `maskODTSAS.Cell` | 15,570 | 0.0168 | 0.0143 | 0.0051 | 0.0068 |
| `maskManual.Nucleoli` | 67 | 0.0242 | 0.0187 | 0.0198 | 0.0138 |

The denser material lies under each mask as it is read, and less of it under the mask moved any other way.

Read logic (regions against numpy, both directions and steps of slices, `ids` on whole and on fractional
floats, a table of two rows, a numeric and a text column, every refusal above) was also run on a small file
built with h5py in the layout of these files (object table included); that file is not part of the snippet.

## Planned reads

MATLAB chunked `RECON` of `REC_SH-SY5Y_3.mat` as `[654, 24, 1]` in storage order: a chunk is every z of 24
columns of one row, 31 kB deflated. A 256 x 256 patch of one plane therefore needs 256 chunks from each of 11
or 12 chunk columns: runs of 8 MB that lie 12 MB apart in the file. h5py asks for one chunk at a time, and
finds each through the leaves of the dataset's chunk index, which lie among the chunks; `io` serves each such
read with the 1 MiB block around it, a request a block. That made about 130 requests of 1 MiB for a patch.

Before h5py reads a region the snippet now works out where its chunks lie and reads those byte ranges through
`io` itself, each range as one read, four reads at once. `io` asks for a range in requests of up to 8 MiB, so a
run of `RECON` is 2 requests and a patch 22 to 26. h5py then reads the region as before, from `io`'s cache.

- Where the chunks lie comes from the chunk index, a B-tree whose address is in the dataset's object header.
  Only its nodes above the leaves are read (7 small reads for `RECON` of file 3, once per array): they give each leaf's
  first chunk and the leaf's address. HDF5 writes a leaf into the file after the first few of the chunks it
  names, so the chunks of a leaf lie between the leaf before it and the leaf after it, and a run's range is
  taken from the leaf before its first chunk's to the leaf after its last chunk's. On the leaves of `RECON`
  that were looked at (the first 12) every chunk lies where this says.
- The plan decides only which bytes are in the cache before h5py asks. Values come from h5py, as before; a
  chunk that a plan missed is fetched when h5py asks for it.
- Ranges that touch, or that one read takes in no more requests than two, are read as one: the six masks and
  all headers of `REC_SH-SY5Y_3.mat` lie in its last 10 MB, and a mask's chunks under a patch are one request.
- What h5py reads outside a plan (opening the file, the object table of a table) is fetched 8 MiB at a time
  from the first block it misses, one request: opening the 24 arrays of the binding took about 20 requests.

## Limits

- **zenodo.org limits requests, not bytes, and a read of `RECON` is long.** While this was tested the host
  answered about four of every five of `io`'s requests with 429 (`x-ratelimit-remaining: 0` of 133 a minute),
  hour after hour, whatever this snippet asked for; `io` waits as the server says and repeats them, so nothing
  fails, but a request that is answered costs 5 to 20 seconds of waiting. (At the same minutes and from the same
  address, `curl` with its own User-Agent was answered every time with 120 to 132 of the 133 left: the limit
  that is used up is counted for the User-Agent `io` sends, `python-httpx/0.28.1`. That is the harness's
  transport and not this snippet's to change; it is reported in the pull request.) So the snippet asks for as
  few requests as the file allows, see Planned reads. What is left is the file's layout: a 256 x 256 patch of
  one plane of `RECON` is about 90 MB of chunks in 11 or 12 places (file 3; more in the larger files), 22 to 26
  requests and 160 to 180 MB fetched, two to four minutes where none of it is in the cache yet.
- The snippet does not fetch the files whole: the four are 3.3 GB, 400 requests of 8 MiB, more than the crop
  job's 200. A job that reads many more patches than a crop job does would be better off with them whole.
- **Planned reads know one layout of the chunk index**: the version 1 B-tree that MATLAB writes (and h5py by
  default), in a dataset written from its start to its end, with no more than 64 nodes above its leaves (about
  100,000 chunks). An array indexed otherwise is read correctly, by h5py alone, in requests of 8 MiB from each
  block it touches first. The plan fetches more than the chunks: up to two leaves' worth of chunks beside each
  run (1.8 MB a leaf in `RECON`), and whole 1 MiB blocks.
- One array per binding entry; a table's columns are bound one by one.
- Table columns that are not cells of arrays, object arrays, and objects of other classes (`string`,
  `datetime`, `categorical`) are not read. Complex and sparse variables are not arrays of numbers in the file
  and are refused with what they are.
- The object table is read as little-endian, versions 2 to 4 of its layout (these files are version 4).
- `ids` checks the blocks that are read, not the whole array at open (that would read it all).
