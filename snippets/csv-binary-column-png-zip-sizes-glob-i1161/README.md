# csv-binary-column-png-zip-sizes-glob-i1161

A label only. Presents **one 0/1 column of a per-picture table** as a binary label over pictures of differing
height and width that are members of a zip, on the planes of `jpeg-png-zip-sizes-glob-i565` (`zyx`, `uint8`):
plane k is 1 on the pixels picture k occupies where the row of picture k holds 1 in `column`, and 0 everywhere
else.

It is for a **multi-label** annotation: a table with one row per picture, a column with the picture's id and one
column of 0 or 1 per class, several of them set in one row. That is not one class id per picture, which is what
`csv-image-class-png-zip-glob-i948`, `csv-folder-class-png-zip-canvas-glob-i1095` and
`csv-image-class-tiff-zip-canvas-glob-i1071` give. Here each column is one binary array, and a binding lists
this snippet once per column it presents, each with its own `label_key`. Those snippets also match a row by a
cell that equals the member's file name; here the cell is an id that is a part of the file name.

- **URLs.** The zips that hold the pictures, exactly as the paired raw is bound with them (a plain `<zip url>`,
  `<outer zip url>::<inner zip member>`, or an outer member glob), and the tables: every url whose path ends
  `.csv` or `.tsv` is a table, a plain url or a zip member (`<zip url>::<member>.csv`). At least one of each.
  Several zips are concatenated in url order, as the raw does it; several tables are read as one (each must
  have the two columns). Where they stand among the urls does not matter.
- **`glob`**, **`size`**, **`canvas`**, **`staged`**: the values the paired raw has. They choose, order and
  place the pictures as `jpeg-png-zip-sizes-glob-i565` does:
  - the members `glob` matches (`fnmatch`, `*` also crosses `/`), sorted by name as strings within a zip
    (`157153_...` before `45563_...`), the zips in url order. Without `glob`, or with one that matches nothing,
    open raises and lists the zip's folders with their files by extension;
  - **`canvas: [height, width]`**: every matched picture is a plane. A picture of `h x w` occupies rows
    `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; the label is the picture's cell there
    and 0 on the fill around it. **Open reads the zips' directories and the tables and no picture.** `read`
    reads the header of the picture of each plane it touches whose value is 1 (a PNG's IHDR, a JPEG's frame
    header: the first bytes of the member, one range request, in the 1 MiB block the raw's read of that picture
    starts with), because where the picture lies decides which pixels are 1. A plane whose value is 0 is 0
    throughout and costs nothing. A picture larger than the canvas raises when `read` reaches it, naming the file;
  - **`size: [height, width]`**: the array is the matched pictures of exactly that size, in name order, and a
    plane is 0 or 1 throughout. Open reads the header of every matched picture, as the raw's snippet does (the
    same blocks). With neither param the pictures must all have one size; where they differ, or no picture has
    `size`, the error lists every size with its number of files and the canvas that would hold them all;
  - **`staged: true`** takes each zip whole with `io.fetch`, once per job and shared with the raw.
- **`column`** is the name of the column that holds 0 or 1 for each picture. A cell must be exactly `0` or `1`
  (blanks around it dropped): any other cell (empty, `1.0`, `yes`, a count) is refused, naming the cells, so a
  column that means something else is never read as presence. **Left out, or not a column, the error lists what
  the table offers**: the columns that hold 0 and 1 only, each with its rows of 0 and of 1
  (`'SE' (0 x811, 1 x189), 'SS' (0 x1000, 1 x0), ...`), the columns whose cells all differ (the ids), and the
  others with examples.
- **`id_column`** is the name of the column that holds each picture's id; the same error lists the candidates
  (`'patch image id' (e.g. '45563', '45564', '45565' and 997 more)`).
- **`id_pattern`** says where the id is in a picture's file name: a regular expression (Python `re`) that
  matches the **whole file name, without folders**, and has **exactly one group**, the id as `id_column` writes
  it. `'(\d+)_cell_.*'` gives `45563_cell_6_2_6_2.png` the id `45563`; `'(.*)\.png'` is the file name without
  its extension; `'(.*)'` is the file name. Ids are compared as text (`045` is not `45`). Left out, the error
  shows the first file names and the first cells of `id_column`, from which the pattern is written.
- **The join is checked whole at open.** The pictures the glob matches (all of them, before `size` chooses) and
  the rows of the tables must be the same set of ids, each once. Refused, with what the files hold:
  - a file name the pattern does not match;
  - two pictures with one id, and two rows with one id (even where the rows agree);
  - a picture without a row and a row without a picture: the error gives both counts and names the first
    eight of each with the row's line.

  Nothing is left out or guessed: a plane is never 0 because its row was not found.
- **Tables.** UTF-8 (a BOM accepted) with a header line, separated by commas, semicolons or tabs (the one that
  cuts the header into the most fields); `\n` or `\r\n`. Empty lines are passed over; a row with another number
  of fields than the header raises with its line.
- **Array.** `zyx`, `uint8`, values 0 and 1; `z` is there for one picture too and is the order of the member
  names, not depth. **Voxel size:** `None`. **Access:** `plane` with `canvas` (a read of any box of a plane
  whose value is 1 costs that picture's header, once; the harness then looks for an annotation on whole
  planes), `chunk` with `size` (a read touches no file).
- **Files.** A picture is a PNG or a JPEG by its first bytes, as for the raw; only its height and width are
  read. Which PNGs and JPEGs can be decoded (bit depth, palette, alpha) is the raw's snippet's to judge. Any
  other file raises where its header is read.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the files offer.

1. Bind the raw first (`jpeg-png-zip-sizes-glob-i565`) and copy its urls, `glob` and `size` or `canvas` (and
   `staged`) to the label. Add the table's url.
2. Run `harness smoke` without `column` and `id_column`: the error lists the columns. `id_column` is among
   those whose cells all differ; the 0/1 columns are the classes, each with its number of rows of 1.
3. Run it with `id_column` and `column` and without `id_pattern`: the error shows file names beside cells. Write
   the pattern whose group is the cell. A wrong pattern cannot give a wrong label: it gives the error that
   names the pictures without a row and the rows without a picture.
4. One label array per column the record wants presented, the same urls and params but `column`. A column with
   no 1 (the error says `1 x0`) gives an array that is 0 throughout.

## What the label means

- The annotation is per picture: the label says **whether** a picture has the class, not where in it. Every
  pixel of a picture has the picture's value. A crop of a picture with value 1 is 1 wherever it shows the
  picture, whether or not the tissue (or object) is in that crop.
- 0 is three things that the array cannot tell apart: a picture without the class, the fill around a picture on
  a canvas, and nothing else. A picture's extent can be recomputed from its height and width only.
- Several columns can be 1 on the same pixels; that is what multi-label means, and why each column is its own
  array.

## Known limits

- One column per array. A binding of all classes of a table is as many label arrays, each of which opens the
  zips' directories and the tables again (from the job's cache after the first).
- With `canvas`, nothing about a picture is checked at open: a picture larger than the canvas, or a file that is
  no picture, raises when `read` reaches a plane of it whose value is 1, and never for a plane whose value is 0
  (the raw raises there).
- With `size`, open reads every matched picture's header, by range one request per picture unless they lie
  within a 1 MiB block; on zenodo.org that did not finish in 20 minutes for 1,000 PNGs of about 4 MB (the
  issue's report). `staged: true` costs the zip's size instead.
- The id is one group of one pattern over the file name. An id spread over the folder and the file name, or over
  two columns, is not read.
- A table that repeats an id, or leaves a picture out, is refused whole: no param lets some planes go without
  a row. Zenodo 15307021's batch 1 is such a table (see the example).
- Only cells `0` and `1` are read. `True`/`False`, `1.0`, counts and probabilities are refused, not thresholded.
- Each table is read whole into memory (at most 256 MiB).
- Reading a z range builds that many planes in memory (`height x width` bytes each).
- `size`, `staged`, several zips and tables, tables inside a zip, semicolon and tab separators, JPEGs and every
  refusal were exercised on synthetic data only. The example holds 8-bit RGBA PNGs in one plain zip url with a
  comma-separated table beside it, bound with `canvas`.

## Example

`examples/zenodo-15307021-adpv2-colon-histology-htt.yaml`: Atlas of Digital Pathology v2, healthy colon (Zenodo
15307021). `colon_batch_12.zip` holds 1,000 RGBA patches `<id>_cell_<a>_<b>_<c>_<d>.png` of 1084 to 2158 px
and the batch's two CSVs; `colon_annotations_batch_12.csv` (95,402 bytes, `\r\n`) has 1,000 rows and 45
columns, `patch image id` and 44 tissue types of 0 or 1. The raw is `jpeg-png-zip-sizes-glob-i565` with
`canvas: [2720, 2720]`, `(1000, 3, 2720, 2720)`; the label is column `SE` on the same planes,
`(1000, 2720, 2720)`, 1 on 189 planes.

What was tested:

- **`harness smoke` of the example binding from zenodo.org**, in an empty workspace: ok, raw
  `[1000, 3, 2720, 2720]`, label `[1000, 2720, 2720]`, no error, 5,752,353 bytes fetched (5,847,755 in a first
  run), in a little over a minute. One warning, `label 0: dtype uint8 is not the record's ['unknown']`: the
  record gives the table no dtype.
- **Values against an independent join** (the harness's listing of the zip and the table's text, read with
  `csv` alone, id = the name before `_cell_`): for the columns SE, GD, CT, MG, SS and MOC the array's value of
  every one of the 1,000 planes is the cell of its picture's row (1 on 189, 531, 951, 1, 0 and 877 planes), and
  the planes are the raw's members in the raw's order. The first open cost 509,473 bytes (the zip's directory
  and the table); the five after it cost none.
- **Rectangles against the decoded pictures**: on four planes with SE = 1 (pictures of 1360x1360 and
  1084x1084) the label is 1 exactly on the rows and columns where the raw's plane holds the picture (rows and
  columns 680 to 2039, and 818 to 1901) and 0 on the fill; on two planes with SE = 0 it is 0 throughout and the
  read fetched nothing. A label read of a plane with 1 fetched one 1 MiB block, or nothing where the raw had
  read that picture. A 256x256 box read equals that box of the whole plane.
- **The errors on the real files**: without `column`, the 44 columns with their rows (`'SE' (0 x811, 1 x189)`
  ... `'MOC' (0 x123, 1 x877)`; 17 columns hold no 1 in batch 12) and `'patch image id'` as the one column
  whose cells all differ; without `id_pattern`, the file names `'157153_cell_1_17_4_3.png', ...` beside the
  cells `'45563', '45564', ...`; with `id_pattern: '(.*)'`, `1000 pictures have no row ... 1000 rows have no
  picture: '45563' (line 2), ...`; with `column: patch image id`, `holds 1000 cells that are neither 0 nor 1`;
  without `glob`, `(top level) (1000 .png, 2 .csv)`.
- **`harness crop --n 4` on the example binding from zenodo.org**, what the worker runs: 4 crops, no error,
  6,291,456 bytes fetched; 39 draws were passed over for a plane without annotation and 4 for content. Two crops
  were placed on an annotation (planes 961 and 5, SE = 1 in the rows of `46093` and `157231`) and two as drawn
  (plane 250, SE = 0: label 0 throughout; plane 5 again). In the three crops of a picture with SE = 1 the label
  is 1 on the same share of the box as the raw holds picture (93%, 94%, 84%: boxes over a picture's edge) and 0
  on the fill. `harness verify` of them reports one thing, `crop.json has no licence`: the record block in the
  issue carries no `license`, which the worker's record does.
- **The other batches' tables**: `colon_annotations_batch_1.csv` and `colon_annotations_batch_21.csv` have the
  same 45 columns and no cell but `0` and `1` (1,001 and 7 rows). **Batch 1 is refused, as the issue asks for a
  table like it**: its table holds four ids in two rows each, and the two rows differ (`28660` on lines 4 and
  5, `29007` on 352 and 353, `29008` on 354 and 355, `29038` on 385 and 386), while four of the zip's 1,001
  pictures have no row (`31236` to `31239`). Open raises `column 'patch image id' holds 4 ids in more than one
  row: '28660' (line 4 and line 5), ...`. Which row is a patch's, and what the four pictures hold, is not in
  the files; binding batch 1 needs a person's decision, not a guess of the reader's.
- **Synthetic zips over the harness's range server**, with `jpeg-png-zip-sizes-glob-i565` opened beside the
  label: `canvas` planes equal to the cell on the raw's picture pixels and 0 on the fill, regions as numpy cuts
  them, another column of the same table; open with `canvas` reading the directory and the table only, and a
  read asking for nothing on a plane of 0; `size` choosing the raw's planes for each of three sizes, the list of
  sizes where none is chosen; one size without either param; a table as a zip member with a BOM and
  semicolons, a `.tsv`; `staged`; two zips with two tables; every refusal of the join (a picture without a row,
  a row without a picture, two rows of one id in one table and across two, two pictures of one id, cells `2`,
  empty, `1.0`, `yes`, `-1`, a file name the pattern does not match, an id with a leading zero, a short row);
  every missing or unfitting param with its list; a canvas smaller than a picture; a JPEG and a PNG under each
  other's extension; and the harness's `smoke` and `crop` on a binding of the raw with two columns.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
