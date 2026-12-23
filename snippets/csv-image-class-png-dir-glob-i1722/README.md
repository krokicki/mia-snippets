# csv-image-class-png-dir-glob-i1722

Reads the per-image class of a CSV table as a label over PNG files that lie one per file in HTTP directories. It
is the label-only companion of `image-tiles-glob-i403`: that snippet reads the pictures, one file per z plane;
this one fills plane k with the class the table gives the file that is plane k. It reads no picture.

Why it exists: `idr0042-heart-failure-he-wsi-patches` is 2,299 H&E patches (250 x 250 RGB PNGs) in three
directories of `ftp.ebi.ac.uk`, bound as two arrays (`training/fold_1` + `training/test_fold_1`, 1144 files;
`held-out_validation`, 1155 files), and one annotation CSV with a row per patch: `Image Name` is the file's
name, `Characteristics [Diagnosis]` its class, `Dataset Name` the array it belongs to. The snippets that paint
a CSV class over pictures (`csv-image-class-png-zip-glob-i948`, `png-zip-whole-canvas-csv-class-i1546`) take
their pictures from a zip, and the first also refuses rows without a picture, which one table for two arrays
always has.

## What is read

- **URLs.** One url is the table: the one whose path (or zip member name) ends `.csv` or `.tsv`, a query left
  out. Every other url is a picture or a glob over pictures, as the paired raw has them: a glob over an HTTP
  directory index `<dir url>/::<pattern>`, a zip member glob `<zip url>::<pattern>`, a zip member or a plain
  file. Give the raw's urls in the raw's order and add the table anywhere.
- **Planes.** The picture urls are expanded exactly as `image-tiles-glob-i403` expands its urls: `io.expand`
  on each (a glob's matches sorted by name as strings, so `..._12_0.png` comes before `..._1_0.png` and
  `..._5_0.png`, whatever the order of the index page), joined in binding order, a file named twice refused,
  then `exclude` applied. Plane k is file k of that list, in both snippets. Several files are `zyx`; one file
  is `yx`, as the raw drops z for one file. `z` counts files; it is not a depth.
- **Rows.** The table is UTF-8 text (a BOM accepted) with a header line and a row per picture; fields are
  separated by `,`, `;` or a tab (the one the header line holds most often) and may be quoted as CSV quotes
  them; names and cells lose the blanks around them; empty lines are passed over. A file's row is the one whose
  `image_column` cell equals the file's name: its last path component, extension included, with the percent
  escapes of a directory index decoded (`a%20b.png` is `a b.png`) and a query left out. Folders are not
  compared.
- **Values.** `uint8`. Every pixel of plane k is the 1-based position in `classes` of the `class_column` cell
  of file k's row. 0 never occurs: every file has a row and every row a class.
- **Shape.** Height and width come from the PNG header (IHDR) of the first file; no pixel is decoded. The
  other files are not looked at: `image-tiles-glob-i403` raises at `read` on a file whose shape differs from
  the first.
- **Access.** `chunk`. Open fetches the directory indexes (or zip directories), the table whole and the start
  of the first file. A read of a region fetches nothing and builds only the box it is asked for.
- **Voxel size.** `None`, as the raw: neither the table nor `image-tiles-glob-i403` states one.

## What is refused

Each with what the files hold, so the binding can be corrected from the error alone:

| case | the error gives |
|---|---|
| a file without a row | how many, the first 8 names (and, where `rows_where` left the file's row out, its line), the columns whose cells do name the files |
| two rows for one file | the names with the lines of their rows; `rows_where` keeps the rows of one array |
| two files of one name (in two directories) | both urls: the table cannot tell them apart |
| rows that name no file, other than `rows_without_image` of them | how many, the first 8 with their lines, and the `rows_where` that tells them from the array's rows, ready to copy |
| a class of a file that `classes` does not name, an empty class cell | the value, one file that has it with its line, the column's values with their rows for the array and for the table, a ready `classes: [...]` |
| a name in `classes` that the column holds on no row | the same lists |
| a column that is not the table's | the nearest names and every column with its values |
| a first file that is not a PNG, a table that is a zip or a PNG, not UTF-8 or ragged | the file, its first bytes or the line |

Allowed: rows that no file of the array matches, once the binding says which (`rows_where`) or how many
(`rows_without_image`); and a class that `classes` names and no file of the array has, when the table holds it
on some row. One table serves several arrays, and all of them take one `classes` list.

## Params

No param needs `harness describe`: bind without one and the error lists what the table offers.

- **`image_column`** (needed): the column whose cells are the files' names. Chosen from the error of a binding
  without it: it lists the columns whose cells name files of the array with how many (`'Image Name' names 1144
  of the 1144 files`), then every column, those of at most 20 distinct values with each value and its rows.
- **`class_column`** (needed): the column that holds each picture's class as text. It is one of the columns
  with few distinct values in the same list; which of several is the label is the record's to say.
- **`classes`** (needed): the column's values in class id order, id = position from 1, at most 255. The error
  without it lists the values with their rows, for the array's files and for the whole table, and a ready list
  sorted as text. The order is the binding's choice, the record's class order. Give the same list to every
  label bound to the table.
- **`rows_where`**: `{column: value}` or `{column: [value, ...]}`, as text. Only the rows that have those
  values are the array's. For a table that also lists the pictures of other arrays. The files and the kept
  rows must then be the same set, each file one row and each row one file, so a directory index that lacks a
  file raises instead of shifting planes. Chosen from the error about rows without a file, which proposes it
  (`rows_where: {"Dataset Name": "training"}`) for every column of at most 20 values that tells the rows with a
  file from those without.
- **`rows_without_image`**: the number of rows (of those `rows_where` keeps) that name no file, 0 by default.
  For a table with rows of other pictures that no column tells apart. Open fails on another number, so a
  changed table or listing is noticed. It checks less than `rows_where`: prefer that where a column exists.
- **`exclude`**: the paired raw's `exclude`, with the meaning it has in `image-tiles-glob-i403` (names or
  globs over names, dropped from the expansion). Set it exactly when the raw has it, to the same list. The rows
  of the files it drops then name no file: count them in `rows_without_image`.

## Known limits

- The pairing with the raw rests on both snippets expanding the same urls in the same way. This snippet cannot
  open the raw, so the binding must give it the raw's picture urls in the raw's order, and the raw's `exclude`.
  The harness refuses a label whose number of planes differs from its raw's; equal numbers from different url
  orders would pass that check with the planes misassigned.
- A directory index of `ftp.ebi.ac.uk` has been seen to lack a file on one fetch and list it on the next
  (`image-tiles-glob-i403`'s README). Within a job `io` fetches an index once, so raw and label see the same
  page. With `rows_where` a page that lacks a file is refused here (its row has no file); with only
  `rows_without_image` it is refused too, by the count; a z index does not name the same file in a job that
  received another page.
- Only the first file's header is read, so a label over files of differing sizes has the first file's size;
  the raw raises on such a set at `read`. Pictures that are not PNG (the raw also reads JPEG and one-image
  TIFF) are not taken: the first file must be a PNG.
- A row is matched by file name only. Two directories that hold files of one name cannot be one array; bind
  them as arrays of their own, each with the `rows_where` that keeps its rows.
- Classes are text cells compared exactly (case and inner blanks included); there is no mapping of several
  values to one id, no id 0 for "no class", and at most 255 classes.
- The class is the picture's, painted over its whole plane: the label says which class a patch is, not where
  anything is.
- The table is read whole into memory (at most 256 MiB) at every open.

## Example

`examples/idr0042-heart-failure-he-wsi-patches.yaml`: two raws through `image-tiles-glob-i403` (`zcyx`
(1144, 3, 250, 250) and (1155, 3, 250, 250) `uint8`) and their two labels through this snippet, `zyx`
(1144, 250, 250) and (1155, 250, 250) `uint8`, with `classes: [chronic heart failure, not chronic heart
failure, heart tissue pathology]` and `rows_where: {Dataset Name: training}` / `{Dataset Name: test}`.

`harness smoke`, 2026-12-20, in an empty workspace: ok, no errors, 1,598,902 bytes (the table is 811,190 of
them, the three index pages most of the rest); shapes as above; two warnings, `label 0/1: dtype
uint8 is not the record's ['unknown']` (the record describes the label as a CSV and states no dtype).

How it was tested (the tests are not part of the pull request, which may add one snippet directory only):

- **On the hosts, every plane.** Both labels read whole (`y`, `x` at the corners of each plane, and whole
  planes at the end) and compared with a reading of the table by `csv.DictReader` over the files `harness list`
  gives: label 0 holds id 1 on 517 planes and id 2 on 627, none of id 3; label 1 holds 517, 616 and 22. Raw
  planes 0, 769, 770 and 1143 of the two-directory array (the last file of `fold_1`, the first of
  `test_fold_1`) and 0 and 1154 of the other equal `imagecodecs`' decoding of the file whose class the label
  has on that plane.
- **On the hosts, the errors**: no params (the columns, `'Image Name' names 1144 of the 1144 files`); no
  `rows_where` (1155 rows without a file, the proposed `rows_where: {"Dataset Name": "training"}` and
  `rows_without_image: 1155`, which opens to the same array); the other array's `rows_where` (1155 of 1155
  files have no row, each named on a line the filter leaves out); a value no row has; `classes` without
  `heart tissue pathology` on the test array (refused, naming `34088_1_nrm_10_0.png`, line 1652) and on the
  training array with a misspelt third name (refused: on no row of the table).
- **Over the harness's range server, through the real loader and `IO`** (13 tests): one directory, then two,
  then the two in the other order, each plane for plane against `image-tiles-glob-i403` on the same urls with
  an index page in natural order (`p_1_0`, `p_5_0`, `p_12_0`) and a table whose rows are in another order;
  regions (an index or a slice along each axis, steps, an empty range, negative and out-of-range indices) with
  no request made by a read; the requests of an open (the indexes, the table, one PNG); one file (`yx` beside
  the raw's `cyx`); `rows_where` with a value and a list, `rows_without_image`, both wrong; a class no file of
  the array has, a class not named, a name on no row, malformed `classes`; a file without a row, two rows for
  one file (and the filter that tells them apart), one name in two directories, a url twice; missing and wrong
  columns and param types; a table that is a PNG, a first file that is not, a glob that matches nothing;
  `exclude` beside the raw's; percent-encoded and UTF-8 names, `;` and tab separated tables with a BOM, CRLF,
  quoted fields and blank lines, a ragged row, a table that is not UTF-8, an empty class cell; zip members by
  glob (one deflated) with the table a member of the same zip.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
