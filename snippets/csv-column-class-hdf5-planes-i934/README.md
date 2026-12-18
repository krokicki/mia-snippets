# csv-column-class-hdf5-planes-i934

Reads **one column of a CSV table** and presents it as a per-plane class label on the grid of an **HDF5 stack
of images**: plane `k` of the label is filled with the class of the table's data row `k`.

It is for a labelled image set kept as two files:

| file | what it is | read by |
|---|---|---|
| an HDF5 file with a rank 3 dataset, one image per plane (`sections`, uint8, stored `[16144, 500, 500]`) | the images | `hdf5-zip-member-krokicki-134`, `key: sections` |
| a CSV with a header and one row per image (`participant,stack,age,phototype,testing,bodysite,strata`) | what is known of each image, its class among it | this snippet |

`hdf5-patch-class-vector-i740` does the same for a class vector that is a dataset of the HDF5 file; it cannot
open a CSV (`metadata.csv is not an HDF5 file that h5py can open`). Like it, and like
`jpeg-tile-class-csv-i290` for a tile, this snippet paints a class over the whole of its image: the label
says what an image is, not where anything is in it.

## Urls

Two, in this order: **the table, then the HDF5 file**. Each is a plain URL (https, public `s3://`) or a zip
member (`<zip url>::<member>`). The HDF5 file is the one the paired raw reads; it is asked for the stored
shape of one dataset and never for pixels. A first url that is not text, or a second that h5py cannot open,
is refused with the order written out.

## What it reads

- **The table**, whole, in `open_array` (388,235 bytes here; a file over 64 MiB is refused unread). UTF-8 with
  or without a byte order mark, Latin-1 otherwise. The first non-empty row is the header; the delimiter is the
  one of `,` `;` tab `|` the header holds most often; quoted cells are read as the `csv` module reads them;
  empty lines are no rows. Every other row is a data row, and data row `k` (from 0) is plane `k`.
- **The stack's shape**, from the HDF5 metadata (`io.open` and h5py's file-object driver: one cached 1 MiB
  block of the 4 GB file; a deflated zip member is staged whole with `io.fetch`). The file is closed before
  `open_array` returns.
- **`read` touches no file.** It indexes the row ids with the region's z and repeats each over the y and x
  asked for. Any int, slice, step and direction is read; an index outside the array raises `IndexError`. The
  array reports `access: chunk`: a box costs nothing.
- **Shape.** `zyx`: z is the row, y and x the image's height and width as `hdf5-zip-member-krokicki-134`
  presents the stack by default: its first stored dimension is the image, the other two are y, x, or x, y for
  a MATLAB variable (a dataset with the `MATLAB_class` attribute), whose dimensions are stored reversed.
- **Values.** A plane holds the 1-based position of its row's value in `classes`, never the stored number:
  id 0 is "no class" to the harness, and a table that codes a real class as 0 would lose it. No plane is 0.
- **dtype.** `uint8` up to 255 classes, `uint16` up to 65535, `uint32` beyond.
- **Voxel size.** `None`: neither file states one.

## Params

Each is chosen from this snippet's own errors, with no other tool: open the binding with `harness smoke`
and read what it raises.

- `column`: the header of the class column. Left out, or not a header of the table, the error lists every
  column with what it holds, which is what tells a class from an identifier or a split:

  ```
  params.column is needed, the header of the column that holds each plane's class (got None); the table has
  16144 data rows and the columns (each with its values and their rows): 'participant': 54 distinct values,
  1 to 57; 'stack': 308 distinct values, 1 to 308; 'age': 'sa20' (x6955), 'sa50' (x9189); 'phototype': -1
  (x768), 1 (x4551), 2 (x5107), 3 (x5168), 4 (x550); 'testing': 0 (x10825), 1 (x5319); 'bodysite': 'dorsal'
  (x7936), 'volar' (x8208); 'strata': 0 (x3952), 1 (x3896), 2 (x4946), 3 (x3350)
  ```

  Which of them is the annotation is the dataset's documentation to say (here README_for_metadata.txt:
  `strata` is the stratum, `testing` the test split, the others describe the participant).
- `classes`: the column's values in class id order, each once, as the table writes them: whole numbers
  (`[0, 1, 2, 3]`) or words (`[dorsal, volar]`). The id of a class is its position, from 1. A whole number is
  compared as a number (`1`, `01` and `1.0` are one value), anything else as its text without surrounding
  white space. Left out:

  ```
  params.classes is needed: the values of column 'strata' in class id order, each once, as the table writes
  them (whole numbers or words; got None). The id of a class is its position in the list, from 1, because 0
  is 'no class' to the harness: a value the table writes as 0 gets an id of its own. The column holds 4
  distinct values, each with its rows: 0 (x3952), 1 (x3896), 2 (x4946), 3 (x3350). Listing them all,
  [0, 1, 2, 3], gives the ids [1, 2, 3, 4]; say in the binding's reasons what each value means and where
  that is written
  ```

  Every value the column holds must be listed; one that is missing is refused with the same counts (`not
  listed [0]`), so a row is never left without a class or merged into another. A listed value that no row has
  is allowed and marks nothing (a class list may be longer than what one table uses). The table names no
  class: copy the values and counts into `reasons` with the source of what each means.
- `dataset`: the HDF5 path of the stack, i.e. the `key` the paired raw is bound with. May be left out for a
  file that holds one array of numbers. Otherwise, or when it names no numeric dataset, is not rank 3, or has
  another number of planes than the table has rows, the error says so and lists the file's numeric datasets:

  ```
  the table …/metadata.csv has 16140 data rows and dataset 'sections' is stored as [16144, 500, 500], 16144
  planes: row k is the class of plane k only where there are as many rows as planes; the file's datasets
  (dtype, stored shape): 'sections' (uint8 [16144, 500, 500]). params.dataset is the rank 3 stack of images
  the table's rows describe, the one the paired raw reads
  ```

## The files of Zenodo 4997933 (Dryad doi:10.5061/dryad.rg58m)

- `sections_500.hdf5` (4,036,002,144 bytes) and `sections_250.hdf5` (1,009,002,144 bytes): one dataset each,
  `sections`, uint8, contiguous, stored `[16144, 500, 500]` and `[16144, 250, 250]`.
- `metadata.csv` (388,235 bytes): the header above and 16,144 data rows, comma separated, no quotes, LF.
- `README_for_metadata.txt`: "Each row corresponds to the information for a single en-face section in the
  dataset. The order of the rows corresponds with the first (zeroth) axis in the hdf5 files." and "strata :
  0, 1, 2 or 3, corresponding to stratum corneum, viable epidermis, dermal-epidermal junction or papillary
  dermis."

So with `classes: [0, 1, 2, 3]` the label's ids are:

| id | `strata` in the table | class (README) | rows |
|---|---|---|---|
| 1 | 0 | stratum corneum | 3952 |
| 2 | 1 | viable epidermis | 3896 |
| 3 | 2 | dermal-epidermal junction | 4946 |
| 4 | 3 | papillary dermis | 3350 |

The record lists these classes with the table's numbers, 0 to 3. The label's ids are one more, and the
binding's reasons say so.

## Known limits

- Every pixel of a plane has the same id, and none is 0. `harness describe --binding` therefore measures
  `fraction_nonzero` 1.0 and one id in one component on every plane, and the `labelled` filter of a stage
  passes every image.
- Row `k` is plane `k` because the dataset's documentation says so. The snippet checks that there are as many
  rows as planes and nothing more: a table sorted otherwise than its stack is not found.
- The table's other columns are not used: rows are not selected by a split column or grouped by a stack
  column, and the stack is not cut into the depth stacks its rows name. z is the row number.
- One class per row, one value per class: a list of values that are spellings of one class, an empty cell
  standing for "not annotated" and a one-hot set of columns are not read. An empty cell is the value `''` and
  must be listed like any other, or the table is refused.
- `classes` checks values, not meanings: a list in another order than the documentation's numbering passes
  and numbers the classes in that order.
- The image axis is the first stored dimension of the stack, as `hdf5-zip-member-krokicki-134` reads it by
  default. A stack bound there with an `axes` override that puts the image elsewhere is not followed.
- The first row is always the header: a table without one loses its first row to it and is then refused by
  the count of rows against planes.

## Example

`examples/dryad-rg58m-rcm-skin-strata-sections.yaml`: `sections` of `sections_500.hdf5` as raw 0 through
`hdf5-zip-member-krokicki-134`, column `strata` of `metadata.csv` as its semantic label through this snippet.
With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[16144, 500, 500]`, label `[16144, 500, 500]`; one warning, `label 0: dtype uint8
  is not the record's ['unknown']` (the record gives the table no dtype); 1,436,811 bytes fetched from an
  empty cache: the table and one 1 MiB block of the HDF5 file, which the raw and the label share.
- `harness describe --binding`, 5 planes (z 1614, 4843, 8072, 11300, 14529): `fraction_nonzero` 1.0 and one
  id on each, ids 1, 3, 2, 1, 3; label `uint8`, `access: chunk`, `voxel_size_nm` null.
- `harness crop --n 4 --seed 1`: 4 crops (planes 724, 724, 8474, 1303), none rejected for content. Each label
  PNG holds one value, 4, 4, 1 and 4, equal to `strata + 1` of data rows 724 (3), 8474 (0) and 1303 (3) of
  the table as fetched. `harness verify` found one fault per crop, `crop.json has no licence`: the record
  block of the issue, all this test had of the record, carries no `license`.
- The same binding on `sections_250.hdf5` (raw and the label's second url): smoke ok, raw and label
  `[16144, 250, 250]`. With the raw on `sections_500.hdf5` and the label's second url on `sections_250.hdf5`
  the harness refuses the pair (`label 0 zyx [16144, 250, 250] does not match raw 0 zyx [16144, 500, 500]`):
  the label's second url is the raw's file.
- The refusals above, on the real files: no params (the list of columns), `column: class`, `classes` left
  out.
- On synthetic files (plain HDF5 and a MATLAB variable; tables with a byte order mark, CRLF, semicolons,
  quotes, empty lines, `1.0` cells, words as classes, 300 classes; files that must be fetched whole): 400
  regions (ints, slices, steps, backward slices, numpy ints) equal to the reference array, and every refusal
  this README names.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
