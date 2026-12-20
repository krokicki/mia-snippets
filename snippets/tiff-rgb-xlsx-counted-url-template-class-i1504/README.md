# tiff-rgb-xlsx-counted-url-template-class-i1504

Reads **single-page 8-bit RGB TIFFs at plain URLs that no index lists**, enumerated from an **Excel workbook
that counts them**, as one `zcyx` `uint8` array with a file per z plane; and, with `classes`, the **class the
workbook gives each row** as a `zyx` `uint8` label on the same planes.

It is for a set of small pictures (single cells) kept as numbered files in one folder per group, on a host
whose folders cannot be listed, beside a table with one row per group:

| file | what it is | read as |
|---|---|---|
| `.../<bag_label>/<patient_id>/image_0.tif`, `image_1.tif`, ... `image_496.tif` | the pictures: 144 x 144, RGB, uint8, one page, numbers not zero-padded | the raw, `zcyx` |
| one `.xlsx`, a sheet with a header row and a row per patient: `patient_id`, `bag_label`, `instance_count`, ... | how many files each folder has, and each patient's diagnosis | the list of the files; with `classes`, the label, `zyx` |

Written for TCIA AML-Cytomorphology_MLL_Helmholtz: 81,214 white blood cell pictures of 189 patients on
`pathdb.cancerimagingarchive.net`, where a GET of a folder is a 404, and
`metadata_with_data_dictionary.xlsx` (27,581 B) on `www.cancerimagingarchive.net`. `tiff-series-http` and
`tiff-http-numbered` count up zero-padded grey files of one folder; `tiff-http-tree-glob-samples-c-i962` needs a
directory index or a path list. This one takes the list from a table of counts.

## What it reads

- **URL.** One: the workbook. The pictures' urls are not in the binding; `template` writes them. An `.xls` or
  a `.csv` is not read.
- **The workbook** is read with `zipfile` and `expat` (no spreadsheet library): the sheet names, the shared
  strings and the one sheet `sheet` names. Numbers are numbers, every other filled cell is its text; a formula
  cell is its stored value. A part with a DOCTYPE, or of more than 64 MiB of XML, is refused.
- **The table.** The first filled row of the sheet is the header: each cell names its column. Every later row
  with a filled cell is one group of files; none is left out, so a row that lacks its count, a cell the
  template needs or its class raises with its row number. Empty rows are passed over.
- **The files.** Row r has `count_column` files, numbered `first` (0) to `first + count - 1`. A file's url is
  `template` with `{header}` replaced by the row's cell in that column (a whole number without `.0`) and `{i}`
  by the file's number as plain decimal digits, never zero-padded. A cell is written into the url as it is and
  may hold letters, digits and `. _ ~ -` only: nothing is escaped, and other values raise with their rows. Two
  rows that would give the same urls raise.
- **Plane order.** The rows in sheet order, and within a row the files in the order of their numbers
  (`image_0, image_1, image_2, ..., image_10`: by number, not as text). Plane k of the label is the row of
  plane k of the pictures, because both arrays are opened from the same table with the same `sheet`,
  `count_column`, `first` and `count`: give the label the raw's url and params, plus `class_column` and
  `classes`.
- **The pictures** (`zcyx`, `uint8`, `access: plane`). c is R, G, B, from the TIFF's samples (stored
  interleaved, `YXS`, or as planes, `SYX`). Each file must be one page, photometric RGB, 3 samples a pixel (no
  alpha), 8 bits, and `plane` rows by columns; anything else raises with what the file is. Nothing is padded,
  scaled or converted.
- **The label** (`zyx`, `uint8`, `access: chunk`). Every pixel of plane k holds the id `classes` gives the
  value of `class_column` in the row of plane k's file. It is a class per row (a patient's diagnosis) applied
  to each of that row's pictures, not an annotation of the picture: it says nothing about where the cell is,
  and **0 is never written**, since every file has its row's class. No file is read for it, at open or later,
  so the label of a plane does not show whether that plane's file exists; the raw does.
- **Voxel size.** `None`: the table states none and no file is read at open. (The TIFFs of the test dataset
  carry no resolution tag either; its 172.9 nm is the record's, from the paper.)
- **A missing file is an error, never fill.** A file its host says is not there (404, 410) raises
  `FileNotFoundError` with the url, the plane, the file's number and the sheet row it was counted in:

  ```
  FileNotFoundError: https://pathdb.../RUNX1_RUNX1T1/ABF/image_497.tif: its host says this file is not there
  (404). It is plane 496, file number 497 of row 2 of the sheet, which counts 497 files there, numbers 1 to 497.
  ```

  (that one from `first: 1` on a dataset that starts at 0). The table only counts; it does not prove that the
  numbers of a folder have no gap. See the limits.
- **When, and how much.** `open_array` reads the workbook (here one request, 27,581 B) and no picture. A read
  fetches the files of the planes it is asked for, each once: the files under one box are asked for in one
  `io.read_many` call (their first MiB, which is all of a small file) where the harness has it, and are then
  decoded through `io.open`; a host without Range is read with `io.fetch`. The last 8 decoded files are kept,
  since the harness asks for a plane once per channel. On the test dataset a plane costs its file's 62,348 B:
  `harness smoke` fetched 89,929 B, the workbook and `image_0.tif`.

## Params and how each is chosen

No param needs `harness describe`: each is chosen from this snippet's own errors, which `harness smoke` shows.
Open the binding with `urls: [<the workbook>]` and add what the next error asks for.

| param | chosen from |
|---|---|
| `sheet` | Needed when the workbook has several worksheets. The error lists each with its number of filled rows and how its first row starts: `'metadata' (190 filled rows, the first: 'patient_id', 'sex_1f_2m', 'age', 'bag_label', 'instance_count', ...); 'data dictionary' (21 filled rows, the first: 'Data dictionary:')`. |
| `count_column` | The error lists every column with what it holds; a column of whole numbers with its span and sum: `'instance_count' (column E: 189 whole numbers, 99 to 500, their sum 81214)`. The column whose sum is the number of files the record states. |
| `template` | The url of one file, which the record, the deposit's page or its file listing gives, with the parts that are a row's cells replaced by `{header}` and the number by `{i}`. The same error lists the columns: `'patient_id' (column A: 189 texts, 189 different, e.g. 'ABF', 'AEC', 'AIH'); 'bag_label' (column D: 189 texts: 'RUNX1_RUNX1T1' (x32), 'control' (x60), ...)`. |
| `first` | Default 0. The number in the url of a folder's first file. A wrong one is a 404 at the last number of a row. |
| `count` | The error of a missing one states it: `the sheet counts 81214 files in 189 rows (column 'instance_count')`. It is there so that a table that has since changed fails at open instead of moving the planes. |
| `plane` | The error of a missing one reads the first file's header and states it: `the first file, .../ABF/image_0.tif, has 1 page(s), the first 144 rows by 144 columns, uint8, photometric RGB, 3 sample(s) a pixel: plane [144, 144]`. |
| `class_column` | For the label. From the list of columns: the one of few texts, each with its number of rows. |
| `classes` | For the label. With `class_column` alone, the error lists the values: `'RUNX1_RUNX1T1' (32 rows, 14403 files), 'control' (60 rows, 20305 files), 'NPM1' (36 rows, 17710 files), 'PML_RARA' (24 rows, 11584 files), 'CBFB_MYH11' (37 rows, 17212 files)`. Every value needs an id from 1 to 255; two may share one. What a value means is the deposit's to say (here the workbook's sheet `data dictionary`: "bag_label: patient diagnosis"). |

The array is the label when `classes` or `class_column` is given, and the pictures otherwise.

## Tested on

`tcia-6ppe-4020-aml-cytomorphology-mll-helmholtz` (`examples/`), with the harness's own `io` against the hosts:

- `harness smoke`: raw `[81214, 3, 144, 144]`, label `[81214, 144, 144]`, 89,929 B.
- Planes 0 (`RUNX1_RUNX1T1/ABF/image_0.tif`), 496 (`.../ABF/image_496.tif`, the last file of the first row, a
  number of three digits), 497 (`control/AEC/image_0.tif`, the first file of the second row, another class)
  and 81213 (`PML_RARA/ZZM/image_489.tif`, the last file of the last row) are equal, pixel for pixel, to the
  same files downloaded apart and decoded with `tifffile`; so are boxes that cross the row boundary
  (z 495 to 498) with a channel range, a step and an index.
- The label is 1 on planes 0 to 496, 2 on plane 497 and 4 on plane 81213; over all planes the ids 1 to 5 hold
  14403, 20305, 17710, 11584 and 17212 planes, the files the table counts for each value; reading it fetches
  nothing.
- `harness crop --n 4`: 4 crops (whole pictures, 144 x 144, of single white blood cells), 276,973 B.
  `harness verify` passes all 4 with a record that states its licence; with the Record block of the issue,
  which has none, its one complaint is `crop.json has no licence`.
- Every row's last counted file answers 200 to a HEAD and the next number 404 (`image_<count-1>.tif` and
  `image_<count>.tif` of all 189 folders), so each folder ends where the table says.

Not on real data, only against made-up files behind a stand-in `io`: `first` other than 0, a number or a
whole-number cell in the template, a row of 0 files, TIFFs stored as planes (`SYX`) or deflated, the refusals
(grey, 16 bits, alpha, two pages, not a TIFF, a size other than `plane`), a harness without `io.read_many`, and
a host without Range.

## Known limits

- **Gaps are not proven absent.** The table gives a count per row, and this reader takes the numbers `first`
  to `first + count - 1` to exist. On the test dataset the last number of every folder exists and the one after
  it does not, which a folder with a gap and files past its count would not show; the numbers in between were
  read for a few planes only. A gap surfaces as the 404 error above when its plane is read, and the remedy is
  another list of the files (for this dataset PathDB's
  `https://pathdb.cancerimagingarchive.net/listofimages/551?_format=json&page=0..812`, 100 nodes a page), which
  this snippet does not read.
- **One size, one kind of file.** Every file is `plane`, RGB, 8 bits, one page. A dataset whose files differ in
  size, or are grey, is another reader's.
- **A class per row.** The label repeats the row's class on each of its pictures. A table with a class per
  file is not read.
- **No escaping.** A cell with a blank, a slash or a non-ASCII letter cannot be written into a url here.
- **One sheet, one header row.** A table whose header is not its first filled row, or that is spread over
  several sheets, is not read; a sheet's rows are all groups of files.
- **`access` of the label is `chunk`** (a box costs nothing), of the pictures `plane`. The harness places crops
  by the raw's.
