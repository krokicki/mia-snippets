# tiff-rgb-zip-csv-class-row-rules-i1416

Reads **single-page 8-bit RGB TIFFs that are members of a zip**, one image per z plane on a canvas the binding
gives (`zcyx` `uint8`), and **the class a CSV table gives each image** as a label on the same planes (`zyx`
`uint8`), for a table that **names an image by another name than its file's**. The binding gives the rules that
build a row's name from a member's name.

It is for a classification set kept as two kinds of file:

| file | what it is | array |
|---|---|---|
| a zip of RGB TIFFs (`EXP stage/<folder>/EXP_path2_passage4_305a.tif`) | the images | the pictures, `zcyx` |
| a CSV with one row per image: a column with the image's alias (`CultureB_day3_05`), columns with a class as text | the annotation: a class per image | the label, `zyx`, the class id on the image's pixels |

It does what `tiff-rgb-zip-csv-image-class-canvas-i1143` does, which finds a row by the member's file name and
so reads no table of aliases. Two things are new: `row_rules`, and an entry of `classes` that is a list of
spellings of one class. (`duplicates` of i1143 is not taken over.) No other class-table reader maps names:
`csv-image-class-tiff-zip-canvas-glob-i1071` and `tiff-rar4-canvas-class-table-i928` match by file name, and
`csv-binary-column-png-zip-sizes-glob-i1161` matches a regex group of the file name against the cell and reads
PNG.

## What it reads

- **URLs.** The images as `<zip url>::<pattern>`: an `fnmatch` pattern over the zip's member names (`*` also
  crosses `/`), or one member's name; several such urls are one set. And, optionally, the table: the one url
  whose path ends `.csv` (a query string and Zenodo's trailing `/content` are left out of that test). Any order.
- **Planes.** The chosen members, sorted by member name as plain text (the order of `io.expand`; capitals sort
  before small letters, so `Vero Cells ...` comes before `Vero cells ...`), the zips in the order the urls first
  name them. With a table, the members that have a row, or all of them, as `no_row` says.
- **Rows** (`row_rules`, with a table). An ordered list of `{member: <regex>, row: <template>}`:
  1. a member takes the **first rule whose regex matches its whole name in the zip**, folders included
     (`re.fullmatch`), and no later one;
  2. that rule's template, with `{1}`, `{2}`, ... or `{name}` replaced by what the regex's groups matched, is
     the member's row name, looked up as written in `image_column`;
  3. a row that several members reach by **different rules belongs to the member of the earliest rule**; a row
     that two members reach by the **same rule raises**, with both names.

  A member has **no row** when no rule matches it, when its rule names a row the column does not hold, or when
  its row went to a member of an earlier rule. `no_row` says what becomes of such members: `leave_out` of the
  array, or `zero`, kept as a plane that a label leaves 0. Where there are such members and `no_row` is not
  given, open raises with their number and names for each of the three causes. Rows that no chosen member
  reaches are ignored (a test binding of two members takes the whole table).
- **Canvas.** Every plane is `canvas` `[height, width]`. An image of `h x w` sits unchanged at rows
  `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w`; the rest is 0. Nothing is cropped or resampled. An
  image **larger than the canvas** is what `larger` says: `error` (default) raises when its plane is read;
  `empty` leaves its plane 0 in the pictures and in the label.
- **Pictures** (no `class_column`): `zcyx` `uint8`, c = red, green, blue, the file's samples unchanged. A file
  must be a single-page TIFF of three 8-bit samples with photometric RGB (chunky or planar, any compression
  `tifffile` decodes); anything else raises when its plane is read, saying what the file holds.
- **Label** (`class_column` and `classes`): `zyx` `uint8`. The rectangle the image occupies holds the image's
  class id, the 1-based position in `classes` of the entry that holds its cell; the fill around it is 0. An
  entry is a value as the column writes it, or a list of values that are one class. Values are compared as
  written, capitals included.
- **Table.** Comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's `csv` reads
  them); names and cells lose the blanks around them; empty lines are passed over; a row with another number of
  fields than the header raises with its line; two rows with one name raise with both lines.
- **Voxel size.** What the first image's TIFF tags state: `XResolution` = `YResolution` with `ResolutionUnit`
  centimetre or inch give `y` and `x` in nm; no tags, no unit or two that differ give `None`. An image whose
  tags state another size than the first raises when it is read. No other metadata is read for it (see the
  limits).
- **When, and how much.** A member's height and width are in its own TIFF header, and a deflated member cannot
  be read from the middle, so no open reads them all. `open_array` reads the zip's directory (by range), the
  table (whole) and the first image. Plane `k` costs member `k`, staged whole with `io.fetch`, the first time
  either array reads it; the label reads only the header of the staged member. `access` is `plane`. Any int,
  slice, step and direction is read; an index outside the array raises `IndexError`.

The opened array also has `members` (plane k's member name), `rows` (plane k's name in the table, `None`
without a row or a table) and, on a label, `classes` (the names in id order, an entry's first value), for a test
or a debugging round.

## Params

Every param is chosen from this snippet's own errors and the record, with no other tool: leave one out (or get it
wrong) and `harness smoke` reports what the files offer. No param needs `harness describe`'s format parsers.

- A url without `::<pattern>`, or a pattern that matches nothing, raises with the zip's file counts by folder
  and extension.
- `image_column` (needed with a table): left out, or not a column, the error lists every column, with all its
  values and their rows when they are at most 12, the number of distinct values and three examples otherwise.
  The image column is the one with as many distinct values as rows.
- `row_rules` (needed with a table): left out or malformed (not a list of `{member, row}`, a regex that does not
  compile, a template that names a group the regex lacks), the error states the syntax and shows three of the
  chosen member names and three cells of `image_column`:

  ```
  params.row_rules is needed with a table, a list of 1 to 64 rules (got None): params.row_rules is an ordered
  list of {member: <regex>, row: <template>}: ... The 111 chosen members are e.g. 'EXP stage/Vero Cells EXP P4
  path 2 day 1/EXP_path2_passage4_101.tif', ...; the image column holds e.g. 'CultureA_day1_01', ...
  ```

  **The naming rule itself is not in the files**: it is what the record or the deposit's documents say (here:
  CultureA = path 1, CultureB = path 2, `Culture<X>_day<N>_<NN>` = `EXP_path<X>_passage4_<N><NN>.tif`), written
  as one rule per case. Useful forms: `.*/` in front for a file in any folder; a folder name in the regex where
  only the folder tells two files apart; `(?i)` in front to ignore case; a rule for the exception **before** the
  general rule, so that a retake takes the row from the original. Rules that give no member a row raise with
  each member's cause and the table's columns; a rule that gives one row to two members raises with both.
  The rule that finds a row by the file's own name is `{member: '(?:.*/)?([^/]+)', row: '{1}'}`.
- `no_row` (needed where chosen members have no row): `leave_out` or `zero`. The error names the members by
  cause:

  ```
  12 of the 111 chosen members have no row in the table: 9 because their row is another member's by an earlier
  rule: '.../EXP_path2_passage4_301.tif' (rule 3: 'CultureB_day3_01', the row of '.../Vero path 2 day 3
  retry/EXP_path2_passage4_301a.tif' by rule 2), ...; 3 because their rule names a row that the image column
  does not hold: '.../EXP_path2_passage4_212.tif' (rule 3: 'CultureB_day2_12'), ...
  ```

  The same value on the pictures and their label.
- `canvas` (needed): left out, the error states the first image's height and width and the chosen members'
  sizes in bytes from the zip's directory. Where the first is uncompressed and the others differ from it by
  fewer bytes than a row or column of its pixels, they hold its number of pixels and its height and width are
  the canvas (`the first image (...EXP_path2_passage4_101.tif) is 1536x2048 (height x width) in 9450750 bytes;
  the 99 images are 9450732 to 9450776 bytes ... [1536, 2048] holds each that has its shape`); otherwise the
  error states what pixel counts the bytes amount to. The same value on the pictures and their label.
- `larger`: `error` (default) or `empty`.
- `class_column` (makes the array the label) and `classes` (needed with it): the classes in id order. `classes`
  must name every value the column holds on the rows of the array's images; left out, or leaving one out, the
  error lists each such value with its rows (`column '8. Cytoplasmic strands' holds 4 distinct values on the 99
  rows of this array's images, each with its rows: 'No' (x45), 'Partial' (x36), 'Yes' (x17), 'partial' (x1)`).
  A value no row has is allowed and keeps its id, so one list serves every column of one scale. Two spellings of
  one class are one entry: `[Partial, partial]`. The order is the binding's choice, since a table of text has
  none: the record's class order.

**The pictures and each label must get the same planes**: the same image urls, `canvas`, `larger`,
`image_column`, `row_rules` and `no_row`, and tables that name the same images. The snippet opens one array at a
time and cannot compare two tables; the harness refuses a label of another length than its raw, but equal
lengths do not show equal planes. Compare `members` of the opened arrays, or the tables' name columns, when
labels come from several tables.

## Vero E6 culture images (Zenodo 24694835)

- `EXP stage.zip` (644.5 MB): 111 deflated TIFFs in 11 folders, `EXP stage/Vero cells EXP P4 path <P> day
  <D>/EXP_path<P>_passage4_<D><NN>.tif`. Folder names differ in case (`Vero Cells EXP P4 path 2 day 1`, `Vero
  cells EXP P4 path 2 Day 3`). Path 2 day 3 holds `301`-`304` and `306`-`310` (no `305`) and a subfolder `Vero
  path 2 day 3 retry/` with `301a`-`310a`; path 2 day 2 holds `201`-`210`, `212`, `213`; every other folder
  `<D>01`-`<D>10`. The 99 bound members are 9,450,732 to 9,450,776 bytes.
- `EXP_path1_passage4_501.tif` and `EXP_path2_passage4_305a.tif`, read whole: single-page TIFFs, 1536 x 2048,
  three 8-bit samples, photometric RGB, uncompressed, with no resolution tags. Their ImageDescription is the
  EVOS microscope's: `AA_Image_Magnification="10x" AA_Image_MicronsPerPixel="0.9023" ...` in both.
- `IR1_checklist.csv`, `IR2_checklist.csv`, `IR3v_checklist.csv` (one per observer): 99 rows of 11 columns,
  `image_name` and ten features. The three hold the same 99 names in the same order: `CultureA_day<1-5>_<01-10>`
  (50), `CultureB_day<1,2,3,5>_<01-10>` (40) and `CultureB_day4_<01-07,09,10>` (9).
- Values: IR2 and IR3v answer `No`, `Mild`, `Partial`, `Yes`. IR1 answers `No`, `Partial`, `Yes` and also `Not
  apparent` (5 rows of column 4), `Mild/partial` (7 of column 5), `Minimal` (3) and `No/Minimal` (4) in column
  9, `No/minimal` (10 of column 10) and one lower-case `partial` (column 8).
- The pairing, from the heads of the `IR*_free_text.md` files (`CultureA = path1 (10% FBS); CultureB = path2
  (2% FBS)`) and the record: `Culture<A|B>_day<N>_<NN>` is `EXP_path<1|2>_passage4_<N><NN>.tif`. That the ten
  `CultureB_day3` rows are the ten retry files is an inference: only the retry set has a `305`.
  `IR3v_clarifications.md` (Q5) says `CultureB_day4_08` is byte-identical to `CultureB_day4_07`, and the
  free-text heads that duplicate frames are omitted: `EXP_path2_passage4_408.tif` has no row.

## Known limits

- The label says what class an image is, not where anything is in it: every pixel of an image has the same id.
- A rule builds a row's name from the text the regex's groups matched, unchanged: it neither pads a number nor
  maps one value to another (path `1` to `A` takes a rule per path).
- Rows are looked up as written. A row no chosen member reaches is ignored, without a warning: `rows` of the
  opened array says which were reached.
- One table per array, comma separated with a header, one class per image from one column; at most 255 classes
  and 64 rules. An empty cell is a value like any other. The table is read whole at open (refused over 256 MiB).
- **Voxel size is from the TIFF resolution tags only.** The EVOS files of the example state a pixel size per
  image in their ImageDescription (`AA_Image_MicronsPerPixel`), which this snippet does not read: the images of
  the example are of two magnifications (the record's protocol: 10x or 20x; observer IR3v notes a 400 um scale
  bar on some images and 200 um on others, alternating through path 2 day 3), and an array has one voxel size.
  The arrays report `None`, as the record does. Which images are of which magnification is in each file's own
  description, met only when the file is read; a binding that wants one pixel size per array needs a reader that
  chooses the planes by it.
- One request per plane, and Zenodo answers slowly at times; where a job has staged the zip, `io` serves the
  members from that file.
- A zip inside a zip is not read; encrypted members raise.
- The example's files are deflated members holding uncompressed chunky RGB without resolution tags. Stored
  members, zlib-compressed and planar files, files with resolution tags, grey files and non-TIFFs were exercised
  on synthetic zips over a local range server only.

## Example

`examples/zenodo-24694835-vero-e6-culture-images.yaml`: the 99 experiment-stage images that have a row as raw 0,
and 30 semantic labels on its planes, one per observer (IR1, IR2, IR3v) and checklist column.
With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[99, 3, 1536, 2048]`, 30 labels `[99, 1536, 2048]`; no errors; 30 warnings, one per
  label, `label k: dtype uint8 is not the record's ['unknown']` (the record's label array is the CSV, of no
  pixel type); 6,907,891 bytes fetched from an empty cache in 7 min and, a second time, in 2 min 19 s, most of it waiting for Zenodo: the zip's
  directory, the three tables and the first image.
- **The planes against the files**, with the harness loader and `io` and no other code of this snippet: all 31
  arrays have the same `members` and `rows`; every plane's row is the one its file name gives by the rule,
  written a second time in the test; the retry files are the only ones ending `a`; none of the twelve members
  the issue lists (`408`, `212`, `213`, the nine day-3 originals) is a plane. Plane 0 is
  `EXP_path2_passage4_101.tif` (`CultureB_day1_01`).
- **The two members the issue names, one after the other**: plane 50, `EXP stage/Vero cells EXP P4 path 1 day
  5/EXP_path1_passage4_501.tif` (`CultureA_day5_01`; 0 to 255, mean 173.0, as the record samples it), then
  plane 64, `.../Vero path 2 day 3 retry/EXP_path2_passage4_305a.tif` (`CultureB_day3_05`; mean 175.3). Each
  whole raw plane and a 256 x 256 region of one channel equal the member decoded with `tifffile` alone, and on
  both planes each of the 30 labels holds, on a 256 x 256 region, the id of the cell that `csv.DictReader`
  reads for that row and column.
- **Every id**: for each of the 30 labels and 99 planes, the id the label holds equals the position in `classes`
  of the cell of the plane's row, read with `csv.DictReader`. E.g. IR2 column 1: No 20, Partial 29, Yes 50; IR1
  column 8: No 45, Partial 37 (36 and the one `partial`), Yes 17; IR1 column 9: No 89, No/Minimal 4, Minimal 3,
  Partial 3.
- The errors quoted above (no `row_rules`, no `no_row`, no `canvas`, no `classes`) and these were raised on these
  files: the rule by file name gives `none of the 111 chosen members has a row: 111 because their rule names a
  row that the image column does not hold: '.../EXP_path2_passage4_101.tif' (rule 1:
  'EXP_path2_passage4_101.tif'), ...`, which is what i1143 met; one rule for both day-3 sets,
  `.*/EXP_path2_passage4_(\d)(\d\d)a?\.tif`, gives `rule 2 ... gives the row 'CultureB_day3_01' to 2 chosen
  members: '.../EXP_path2_passage4_301.tif', '.../Vero path 2 day 3 retry/EXP_path2_passage4_301a.tif'`;
  `classes: [No, Partial, Yes]` on IR1 column 8 `leaves out 1 of the values of the class column: 'partial'
  (x1)`; `no_row: zero` opens `[111, 3, 1536, 2048]`.
- On synthetic zips and tables over a local range server (9 tests through the harness loader, a small copy of
  this zip's layout): both arrays equal a reference built without the snippet, whole and on regions (ints,
  slices, steps, backward slices, numpy ints, empty ranges), with `IndexError` outside; open reads one image and
  a plane one member, once for both arrays; rule order (the retry rule first or last), a member's first rule
  only, named groups, the rule by file name, a row given twice by one rule, a group that took no part in a
  match; `no_row` leave_out and zero, and no table; lists of spellings in `classes`; `larger` error and empty
  and a canvas larger than the images; members by name in any url order; a table with a BOM, two rows of one
  name; stored members, zlib and planar files, resolution tags and a file without them, a grey file, a file
  that is no TIFF; every error that offers choices.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
