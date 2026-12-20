# csv-case-class-svs-grid-i1226

Reads the **class a CSV table gives one whole-slide image** as a label on the **full-resolution pixel grid of
that slide**: a `yx` `uint8` array in which every pixel holds the id of the slide's class.

It is for a slide-level classification set kept as a table beside its slides:

| file | what it is | read by |
|---|---|---|
| slides, each a tiled TIFF of its own height and width (`Case01.svs` ... `Case30.svs`, Aperio SVS) | the images | `wsi-tiff-tiles-i200`, one raw per slide, `cyx` |
| one CSV with a row per case: a column with the case's number, a column with its class (`CASE_NR,TYPE`, `1,LUSC`, `2,LUAD`, ...) | the annotation: a class per slide | this snippet, one label per slide, `yx` `uint8` |

Written for Zenodo 12809470 (Kludt et al., challenging NSCLC subtyping cases): 30 Aperio GT450 DX slides and
`CHALLENGING_GT_RES.csv`, whose rows are keyed by a case number and not by a file name.

## What it reads

- **URLs.** Two, in any order: the table and the one slide this array is the label of. The slide is the url
  whose file starts as a TIFF does (classic or BigTIFF, either byte order); the other is the table. Plain urls
  or zip members (`<zip url>::<member>`); a file that cannot be read by range is staged whole with `io.fetch`.
  Two slides, no slide, or another number of files raise.
- **One array per slide.** Slides differ in shape, so a set of them is not a stack: bind a label per slide,
  each with the table's url and its slide's, `pairs_with` the raw that reads the same slide.
- **Grid.** `ImageLength` x `ImageWidth` of the slide's **first IFD**, the full-resolution level and the page
  `wsi-tiff-tiles-i200` reads, so the label has its raw's shape outside `c`. Only that IFD's tags are read
  (through `tifffile`); the other pages are not visited and no pixel is decoded.
- **The table.** Text with a header row, the delimiter being the one of `,` `;` tab `|` the header holds most
  often; UTF-8 (a BOM is not part of the first header), else Latin-1; quoted cells as Python's `csv` reads
  them. Header names and cells lose the blanks around them. What a spreadsheet exports around the table is
  passed over: **columns without a header are not read, and rows without a value are no rows** (the table of
  Zenodo 12809470 is 1024 columns wide, 1022 of them empty). At most 16 MiB.
- **The slide's row.** The row whose `case_column` cell is the slide's case number. Cells are compared as whole
  numbers, so `1`, `01` and `1.0` are case 1; a cell that is no whole number matches no slide. The slide's case
  number is `case`, or without it the **one run of digits in the slide's file name before its extension**:
  `Case21.svs` is 21 and `Case01.svs` is 1. The file name is the last path part of the url (query and fragment
  left out, percent escapes decoded) or of the zip member; for a Zenodo API url `.../files/<name>/content` it
  is `<name>`.
- **Values.** Every pixel is the 1-based position in `classes` of the row's `class_column` cell: with
  `classes: [LUAD, LUSC]` a LUAD slide is 1 everywhere and a LUSC slide 2 everywhere. Words are compared
  exactly (case matters), whole numbers as numbers. **0 is never written**: the class belongs to the whole
  slide, so it lies on background glass as on tissue, and this label says nothing about where the tumour is.
- **Refused**, when the array is opened, each with what the table offers:
  - `case_column` or `class_column` left out or not the header of exactly one column: every column with a
    header, with its values and the rows of each (a column of many values with their number and range);
  - `classes` left out, empty, longer than 255, or with a repeated or empty entry: the class column's values
    with their numbers of rows;
  - a slide whose file name holds no number or several, without `case`: the name and the case numbers the
    table holds;
  - a slide without a row: the case numbers the table holds (`1-30`);
  - a slide whose rows (several with its case number) give different classes: the lines and the classes;
  - a slide whose class `classes` does not name, an empty cell included: the value, its line and the column's
    values with their rows. Values of other slides' rows that `classes` does not name are not this array's
    concern; each is refused where its slide is bound.
- **When, and how much.** `open_array` reads the table whole and the slide's first IFD by range. `io` fetches
  in 1 MiB blocks, so what a slide costs is the blocks that hold its TIFF header and its first IFD with the
  tile tables `tifffile` reads beside the tags: 3 MiB of `Case21.svs` and the 31,958 B table, measured with the
  label alone. Those are the blocks `wsi-tiff-tiles-i200` fetches when it opens the same slide (3 to 5 a slide
  here), so in a job with both the label adds the table only: opening the raw after the label fetched nothing.
  `read` touches no file and builds the block it is asked for; any int, slice, step and direction is read, and an index outside the array raises `IndexError`.
  `access` is `chunk`.
- **Voxel size.** The slide's, as `wsi-tiff-tiles-i200` states it: `MPP` of an Aperio ImageDescription, in nm
  for y and x; `None` for a TIFF that has none.

The opened array also has `classes` (the values in id order) and `case` (the slide's case number), for a test
or a debugging round.

## Params

`case_column`, `class_column` and `classes` are needed, and each is chosen from this snippet's own errors with
no other tool: leave one out (or get it wrong) and `harness smoke` reports what the table offers. No param needs
`harness describe`'s format parsers.

- `case_column`: the header of the column that numbers the cases. Left out, the error is e.g.
  `params.case_column is needed ... the table ... has 30 data rows and the columns (each with its values and
  their rows): 'CASE_NR': 30 distinct values, 1 to 30; 'TYPE': 'LUAD' (x16), 'LUSC' (x14) (1022 further columns
  have no header and are not read)`. It is the column whose numbers are those in the slides' file names; the
  record or the dataset's description says so.
- `class_column`: the header of the column that holds the class, from the same list: the column with a few
  values, each on many rows.
- `classes`: the class column's values in id order, each once, as the table writes them. Left out, the error
  lists them with their rows (`Column 'TYPE' holds 2 distinct values, each with its rows: 'LUAD' (x16), 'LUSC'
  (x14)`). **Give every slide of a dataset the same list**, so that an id is one class on all of them; the
  snippet opens one slide at a time and cannot check that. A listed value the slide at hand does not have is
  allowed. Say in the binding's reasons what each value means and where that is written.
- `case`: only for a slide whose file name does not hold exactly one number before its extension, or holds a
  number that is not its case: the slide's value of `case_column`. Say in the reasons where the pairing of
  slide and case is written.

## Limits

- A slide-level class only. Tables with regions, boxes or points are other snippets' (`aperio-xml-class-regions-
  svs-i722` for ImageScope regions on an SVS).
- Cases are whole numbers. A table keyed by a file name or another word is not read: `case_column` cells that
  are no whole numbers match no slide.
- One class column per array, and one class per slide; a slide whose rows disagree is refused, not resolved.
- The grid is the first IFD's. A TIFF whose first IFD is not its full-resolution level would get that page's
  shape; the paired raw, read by a snippet that takes the first IFD, has the same one, and the harness refuses a
  label whose shape differs from its raw's.
- The label is as large as the slide (55443 to 88433 rows by 66032 to 156044 columns here) and constant: a region is
  built in memory when it is read, so a read of a whole slide is several GiB of one value. The harness asks a
  `chunk` array for the boxes of its crops.
- Tested on Aperio SVS (BigTIFF, Aperio GT450 DX) at plain Zenodo API urls. Classic TIFF, zip members, staged
  files and the other table variants (`;` and tab delimiters, quoted cells, Latin-1) were tested on synthetic
  files only.
