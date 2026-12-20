# csv-file-name-class-ome-tiff-grid-i1470

Reads the **class a CSV table gives one whole-slide image by its file name** as a label on the
**full-resolution pixel grid of that slide**: a `yx` `uint8` array in which every pixel holds the id of the
slide's class.

It is for a slide-level classification set kept as a table beside its slides:

| file | what it is | read by |
|---|---|---|
| slides, each a tiled OME-TIFF of its own height and width at a plain URL (`2b40bd.ome.tiff`, ...) | the images | `tiff-tiled-http`, one raw per slide, `cyx` |
| one CSV with a row per slide: a column with the slide's file name, a column with its class (`GT,file_name`, `luad,d3aa76.ome.tiff`, ...) | the annotation: a class per slide | this snippet, one label per slide, `yx` `uint8` |

Written for Zenodo 12818177 (Kludt et al., NSCLC biopsy cases, part 1): 71 OME-TIFF slides and
`OWN_WNS_BX_v1_anon_PARTS_1_AND_2.csv`, whose 141 rows also name the 70 slides of a second deposit (Zenodo
12818228). `csv-case-class-svs-grid-i1226` reads the sibling layout whose table is keyed by a case number in the
file name; this one is keyed by the file name itself.

## What it reads

- **URLs.** Two, in any order: the table and the one slide this array is the label of. The slide is the url
  whose file starts as a TIFF does (classic or BigTIFF, either byte order); the other is the table. Plain urls
  or zip members (`<zip url>::<member>`); a file that cannot be read by range is staged whole with `io.fetch`.
  Two slides, no slide, or another number of files raise.
- **One array per slide.** Slides differ in shape, so a set of them is not a stack: bind a label per slide,
  each with the table's url and its slide's, `pairs_with` the raw that reads the same slide. Rows of slides
  that are not bound (here those of the second deposit) are never looked at: an array reads its own slide's row.
- **Grid.** `ImageLength` x `ImageWidth` of **level 0 of the TIFF's first series**, as `tifffile` lists it: the
  full-resolution page, which is what `tiff-tiled-http` reads, so the label has its raw's shape outside `c`.
  Only headers are read (the IFD tags and the OME description, through `tifffile`); no pixel is decoded. A
  first series of several planes (a z-stack, a multi-page time series) is refused: the label is `yx`.
- **The table.** Text with a header row, the delimiter being the one of `,` `;` tab `|` the header holds most
  often; UTF-8 (a BOM is not part of the first header: this table has one), else Latin-1; quoted cells as
  Python's `csv` reads them. Header names and cells lose the blanks around them. Columns without a header are
  not read, and rows without a value are no rows. At most 16 MiB.
- **The slide's row.** The row whose `image_column` cell is the slide's file name, compared exactly (case and
  extension included). The slide's file name is `image`, or without it the last path part of the url (query
  and fragment left out, percent escapes decoded) or of the zip member; for a Zenodo API url
  `.../files/<name>/content`, whose last part is `content`, it is `<name>`.
- **Values.** Every pixel is the 1-based position in `classes` of the row's `class_column` cell: with
  `classes: [luad, lusc]` a `luad` slide is 1 everywhere and a `lusc` slide 2 everywhere. Words are compared
  exactly (this table writes them in lower case), whole numbers as numbers (`1`, `01` and `1.0` are 1). **0 is
  never written**: the class belongs to the whole slide, so it lies on background glass as on tissue, and this
  label says nothing about where the tumour is.
- **Refused**, when the array is opened, each with what the table offers:
  - `image_column` or `class_column` left out or not the header of exactly one column: every column with a
    header, with its values and the rows of each (a column of more than 12 values with their number and the
    first three);
  - `classes` left out, empty, longer than 255, or with a repeated or empty entry: the class column's values
    with their numbers of rows;
  - a slide without a row: the names the column holds (the first 40), those that differ from the slide's only
    in case or in what follows the first dot named first;
  - a slide whose rows (several with its name) give different classes: the lines and the classes;
  - a slide whose class `classes` does not name, an empty cell included: the value, its line and the column's
    values with their rows. Values of other slides' rows that `classes` does not name are not this array's
    concern; each is refused where its slide is bound.
- **When, and how much.** `open_array` reads the table whole and the slide's headers by range. `io` fetches in
  1 MiB blocks, and the blocks the slide's headers lie in are those `tiff-tiled-http` fetches when it opens the
  same slide, so in a job with both the label adds the table only: on `2b40bd.ome.tiff`, `harness smoke` of the
  raw alone fetched 3,232,368 B and of the raw with this label 3,235,485 B, the 3,117 B of the table more.
  `read` touches no file and builds the block it is asked for; any int, slice, step and direction is read, and
  an index outside the array raises `IndexError`. `access` is `chunk`.
- **Voxel size.** The slide's, as `tiff-tiled-http` states it: `PhysicalSizeY` and `PhysicalSizeX` of the first
  image of the OME header, in nm; `None` for a TIFF that has none. On `2b40bd.ome.tiff` both arrays state
  y 230.4732 nm, x 230.4732 nm.

The opened array also has `classes` (the values in id order) and `image` (the file name its row was found by),
for a test or a debugging round.

## Params

`image_column`, `class_column` and `classes` are needed, and each is chosen from this snippet's own errors with
no other tool: leave one out (or get it wrong) and `harness smoke` reports what the table offers. No param needs
`harness describe`'s format parsers.

- `image_column`: the header of the column that names each row's slide file. Left out, the error is
  `params.image_column is needed ... the table ... has 141 data rows and the columns (each with its values and
  their rows): 'GT': 'luad' (x89), 'lusc' (x52); 'file_name': 141 distinct values, e.g. '039f5f.ome.tiff',
  '09116e.ome.tiff', '0c5e03.ome.tiff'`. It is the column whose values are the slides' file names.
- `class_column`: the header of the column that holds the class, from the same list: the column with a few
  values, each on many rows.
- `classes`: the class column's values in id order, each once, as the table writes them. Left out, the error
  lists them with their rows (`Column 'GT' holds 2 distinct values, each with its rows: 'luad' (x89), 'lusc'
  (x52)`). **Give every slide of a dataset the same list**, so that an id is one class on all of them; the
  snippet opens one slide at a time and cannot check that. A listed value the slide at hand does not have is
  allowed. Say in the binding's reasons what each value means and where that is written.
- `image`: only for a slide whose url does not end in the name the table gives it (another extension, a
  download id in place of a name): the slide's value of `image_column`. The error for a slide without a row
  names the candidates. Say in the reasons where the pairing of slide and name is written.

## Limits

- A slide-level class only. Tables with regions, boxes or points are other snippets'.
- A slide is found by its file name, compared exactly with the cell. A table keyed by a case number is
  `csv-case-class-svs-grid-i1226`'s; one that gives a path is matched only when `image` repeats the cell.
- One class column per array, and one class per slide; a slide whose rows disagree is refused, not resolved.
- The grid is level 0 of the first series, as `tiff-tiled-http` takes it. A raw read by a snippet that takes
  another page would differ in shape, and the harness refuses a label whose shape differs from its raw's.
- The slides of a deposit are bound by their urls: the snippet lists nothing. A slide is bound once the record
  names its url (the table's `file_name` values are the names, of both deposits).
- The label is as large as the slide (18045 x 20837 here) and constant: a region is built in memory when it is
  read, so a read of a whole slide is as many bytes of one value. The harness asks a `chunk` array for the
  boxes of its crops.
- Tested on one OME-TIFF (BigTIFF, 512x512 JPEG tiles, one top-level page) at a plain Zenodo API url. A pyramid
  in SubIFDs, classic TIFF, zip members, staged files and the other table variants (`;` and tab delimiters,
  quoted cells, Latin-1, whole-number classes) were tested on synthetic files only.
