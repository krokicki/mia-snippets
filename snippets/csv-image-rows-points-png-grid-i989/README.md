# csv-image-rows-points-png-grid-i989

Reads **the rows that one point table holds for one picture** as a `yx` label on the pixel grid of that PNG. It
is a label reader only: the picture itself is bound as the raw with `png-image`.

Written for the CRIC cervix collection on figshare: 400 PNGs of Pap smears, each its own figshare article, and
one table for all of them,

```
classifications.csv     11,534 rows, 7 columns, separated by ',', LF line ends
image_id,image_filename,image_doi,cell_id,bethesda_system,nucleus_x,nucleus_y
400,9ae8a4edde40219bad6303cebc672ee4.png,10.6084/m9.figshare.12230906,1,SCC,792,462
```

A picture's address is a download link, `https://ndownloader.figshare.com/files/22491374`, which does not hold
the file name the table uses (`f0f7dd54c926f100051df6361d0fbeac.png`). So nothing can be joined by name: the
binding says which rows are the picture's. The label is a points table, not a mask: it says where each nucleus
is, not which pixels it covers.

## What it reads

- **The url** is the table, and the only url: a plain URL or a zip member (`<zip url>::<member>`; a member that
  cannot be read by range is staged whole). Text, UTF-8 (a byte order mark is dropped), any line ends. The first
  line that is not blank names the columns; blank lines are skipped and cells are stripped of surrounding blanks.
  Quoted fields are honoured. The separator is the one of tab, `;` and `,` that the header line holds most often
  (ties in that order); a header with none of them raises and shows the line. A row with another number of
  fields than the header raises with its line.
- **The picture** is `image`, the url of one PNG (plain or a zip member, no glob). Only its first 33 bytes are
  read, the IHDR chunk, for the height and width; any colour type and bit depth. No pixel is decoded. A file that
  is not a PNG raises with its first bytes.
- **Which rows are the picture's.** Those whose `image_column` cell equals `image_value`, compared as text (a
  number given for an id column is taken as its text). The snippet does not look at the url of `image` for this
  and cannot check the pairing: a wrong `image_value` that the table holds draws another picture's points, unless
  one of them falls outside (below).
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y - origin), floor(x - origin))`: x runs
  right and y down from the upper left corner. `origin` is 0 or 1 and has no default (see below). Whole
  coordinates are not changed by the floor; a fraction falls in the pixel that covers it.
- **Outside.** A point whose pixel is outside the picture raises, with the count, three examples with their
  lines, the ranges of x and y in the picture's rows and the PNG's width and height. Nothing is clipped or
  dropped.
- **Values** (`uint32`), one of three:
  - neither `value_column` nor `classes`: the point's 1-based number among the picture's rows, in table order;
  - `value_column`: the row's whole number in that column, from 1 (a cell id: the ids are the table's own, and
    the table's other columns are looked up by them). Any other cell raises with its line;
  - `class_column` and `classes`: the 1-based position of the row's class in the list. The list, not the
    picture, fixes the ids, so they are the same for every picture bound from the table. An entry that no row of
    the whole table holds (a misspelt class) raises, and so does a class in the picture's rows that the list
    lacks.

  Every other pixel is 0, which is "no point here", not background. Two points in one pixel: the later row
  stays. `n_points` and `n_overwritten` on the opened array give the counts.
- **Reads.** `open_array` reads the table whole and the PNG's header (no pixel data), so every error above shows
  in `harness smoke`. `read` draws only the region it is asked for, from memory. Axes `yx`, access `plane`.
  Voxel size is `None`: the table states none, and a PNG's pHYs chunk is not consulted.

## Choosing the params

None needs another tool; a missing or wrong one raises at open with the choices.

- `image`: the raw's url. The label's shape is that PNG's.
- `image_column`, `x_column`, `y_column`: left out, or wrong, the error lists every column with what it holds
  (`'image_filename': text, 400 different, e.g. ...`, `'nucleus_x': whole numbers 3..1278 (1265 different)`).
- `image_value`: left out, or a value no row holds, the error lists the column's values: first those that
  contain what was given (`f0f7...` without `.png` is answered with the full name), then up to 4,000 characters
  of them and the count of the rest. Which of them is the picture at `image` is not in the table or in this
  snippet: it comes from the record, or from where the download link leads (the figshare link redirects to
  `.../22491374/f0f7dd54c926f100051df6361d0fbeac.png`). Give the source as the reason.
- `origin`: 0 when the table gives the upper left pixel as (0, 0), 1 when it counts pixels from 1. The table
  cannot say, so it has no default; left out, the error states the ranges of x and y in the picture's rows beside
  the PNG's size. A largest x equal to the width, or a 0, settles it; otherwise the dataset's documentation does.
- `value_column`: from the column listing, a column of whole numbers from 1. Leave it out to number the points.
- `class_column`, `classes`: the column from the same listing; `class_column` without `classes` raises with the
  column's values and their row counts over the whole table, which is what the list is written from. Take their
  order from the record's classes.

## CRIC: what the files hold

- **Table.** 11,534 rows, 400 different `image_filename` (and as many `image_id` and `image_doi`), 2 to 136 rows
  per image. `cell_id` is 1..11534, each once. `bethesda_system`: Negative for intraepithelial lesion 6,779,
  HSIL 1,703, LSIL 1,360, ASC-H 925, ASC-US 606, SCC 161. `nucleus_x` is 3..1278 and `nucleus_y` 1..1019, whole
  numbers. Four pixels are shared by two rows of one image.
- **Image #326** (`f0f7dd54c926f100051df6361d0fbeac.png`, 1376 x 1020 RGB, the one picture the record gives a
  file link for): 6 rows, cell ids 2408..2413, four LSIL and two negative. Drawn as written, each of the six lies
  on a nucleus (the raw's mean in a 9 x 9 window at the points is 99 against an image mean of 243, and 250 with
  x and y exchanged; seen on 121 x 121 details around each point).
- **Origin.** The deposit's README says of both columns "Integer between 1 and 1384 equal to coordinate x of
  the pixel": a count from 1 by its wording, though 1384 is neither the width nor the height. The table neither
  confirms nor refutes it: the smallest y is 1 and the largest 1019 (height 1020), so both origins keep every
  point inside, and one pixel is less than the distance of the marks from the centres of their nuclei (the
  six nuclei of image #326 are some 20 to 45 pixels across, the marks up to about 10 pixels off centre). The
  example binding follows the README (`origin: 1`).
- **x stops at 1278 on 1376-wide pictures.** Over the whole table no point lies in the last 97 columns, though
  382 lie between 1200 and 1278 (446 between 0 and 99; the median x is 660, the median y 525): the stop is
  sharp, as if the points had been marked on a frame 1280 wide. In image #326 the points are on their nuclei
  with x as written (a scale of 1376/1280 would move them 37 to 83 pixels, off the nuclei), so the snippet
  moves nothing. The other 399 pictures could not be looked at here (their links are not in the record);
  whoever binds them should look at a few before trusting x there.

## Known limits

- The pairing of `image_value` and `image` is the binding's word; the snippet checks only that every point falls
  inside the PNG.
- One picture per array. A dataset of many pictures needs one label entry (and one raw) per picture, each with
  its own `image` and `image_value`; the table is fetched once and kept by `io`.
- A point is one pixel: easy to miss in a preview, and nearly all of a plane is 0 (6 pixels of 1,403,520 in the
  example). It is a marker, not the outline of a nucleus.
- A point number or a `value_column` id is a row, not a checked object: nothing says a cell has one row, and
  repeated ids are taken as they are.
- `origin` is 0 or 1; no other offset, scale, flip or rotation, and no rounding other than floor.
- The grid comes from a PNG only (not a TIFF or a JPEG); the separator is told from the header line and cannot
  be given; decimal commas, workbooks and tables without a header line are not read.
- The whole table is parsed in memory at open (1.2 MB here). A PNG smaller than io's block is fetched whole for
  its header (958,287 bytes here), which the raw of the same binding then reuses.
- Run on synthetic files over a local range server only, not on real data: tabs and semicolons, a byte order
  mark, CRLF, quoted fields, blank lines, fractional coordinates, the default row numbers of a picture with two
  points in one pixel, an id column as `image_column`, grey 16-bit and RGBA PNGs, and the table and the PNG as
  stored and as deflated zip members.

## Tested on

`figshare-c-4960286-cric-cervix-pap-smear-cells` (examples/), on the real host:

- **Arrays.** Both labels `yx` (1020, 1376) `uint32` on the raw `cyx` (3, 1020, 1376). The cell-id label equals
  the table drawn independently (`csv` module, `[y - 1, x - 1] = cell_id`): ids 2408..2413 at (450, 764),
  (420, 487), (651, 784), (461, 958), (511, 1113), (569, 518). The class label holds 4 (LSIL) at the first four
  and 1 (negative) at the last two. Without `value_column` the pixels hold 1..6; `origin: 0` gives the same
  picture one pixel down and right; `image_column: image_id` with `image_value: 326` gives the same array.
- **Regions**: a 256 x 256 box, stepped and reversed slices, a single row, a single column and a single pixel
  equal numpy indexing of the whole array.
- **Errors**, each read from the real table: no `image`; no `image_column` (the 7 columns with what they hold);
  no `image_value` and the name without `.png` (answered with the full name); no `origin` (x 488..1114, y
  421..652, PNG 1376 wide and 1020 high); x and y exchanged (1 of 6 outside, line 2413); `class_column` without
  `classes` (the six values with their row counts); `classes` with `NILM`, which the table does not hold;
  `value_column: bethesda_system`; the table given as `image`.
- **Harness.** `smoke` ok, 2,182,687 bytes from an empty cache (the table and the PNG, each once), warnings only
  (the labels are `uint32` where the record says `unknown`). `crop --n 4` wrote 4 crops, two placed on an
  annotation (both hold cell 2412, class 1), one random with cell 2408 (class 4) and one random without a point.
  `verify` reported only `crop.json has no licence` on each: the record block of the issue carries no licence.
  `preview` drew the 4 overlays. `describe --binding`: 6 ids of one component each in the cell-id label, 2 ids in
  the class label.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
