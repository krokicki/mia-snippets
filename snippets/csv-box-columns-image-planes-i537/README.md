# csv-box-columns-image-planes-i537

Reads the boxes of a CSV table that has one row per object, for many images, and presents them as a label stack:
`zyx`, one plane per image, each row's box filled on the plane of its image. The planes are those of a raw array
that has one file per plane and channel (`tiff-zip-channel-files-krokicki-104`), in that array's order.

It exists for scikit-image `regionprops` tables (`label, area, centroid-0, centroid-1, bbox-0, bbox-1, bbox-2,
bbox-3, ...`) with columns appended that say which image a row is on. `csv-box-rows-tiff-grid` reads a box from
one cell holding a dict, picks the rows of one image by one name column and returns one `yx` plane; here a box
is four columns, an image is named by several columns that do not hold the file name, and the raw is a stack
over all the images.

- **URLs.** First the table: a plain url or a zip member, one file. Then the image files, written exactly as the
  raw array's `urls` (`<zip url>::<glob>`, plain urls, `<dir url>/::<glob>`; a glob leaves out macOS sidecars).
  Only the names of the images are read, so the label costs the table and the zip's directory. **How to choose
  them:** copy the raw's urls after the table's.
- **`key`**: the raw's `key`, verbatim. It reads each file's plane (`(?P<z>...)`) from its name, and the planes are
  ordered by that text as the raw's snippet orders them (runs of digits as numbers, ties by text), so plane `z` of
  the label is plane `z` of the raw. A `(?P<c>...)` group only says that several files are one plane. A file
  without a key and two files of one plane and channel raise, as they do in the raw. Without a `z` group the
  array is one `yx` plane.
- **`image_key`**: a regular expression (Python `re`, searched in a zip member's name with its folders, or in a
  plain file's url) with a named group around each part of the name that the table uses to name the image, e.g.
  `/(?P<dish>[^/]+)/[^/]*_(?P<region>[A-Za-z]*)Pos(?P<field>\d+)_EDF\d+_ch\d+\.tif$`: the folder, the letters
  before `Pos` and the number after it. Group names are free. **How to choose it:** bind without it; the error
  lists how the image files are named, with their folder and each run of digits written `N`
  (`'HCTN_EVA/HCTN_EVA_..._BottomPosN_EDFN_chN.tif' (6 files, e.g. ...)`). Put a group around what changes from
  image to image and is found in the table. The channels of one plane must give the same parts (leave the
  channel out) and two planes must not; both raise, naming the two files.
- **`row_key`**: `{column header: regular expression}`. Each expression must match its column's whole cell, and
  its named groups are groups of `image_key`; every group of `image_key` is read from exactly one column. A row
  is on the image whose parts equal its own. Parts are compared as text, with two allowances: a part of digits
  only is compared as a number (`01` = `1`), and a group that matched nothing is `''`. So
  `field_id: '(?:None|(?P<region>[A-Za-z]+))_(?P<field>\d+)'` reads `None_01` as region `''`, field `1` (the file
  `..._Pos01_...`) and `Bottom_02` as region `Bottom`, field `2` (`..._BottomPos2_...`). **How to choose it:**
  bind without it; the error lists the table's columns, each with its first row's cell. A cell an expression
  does not match raises with the values the column takes; rows that name no image of the urls raise with their
  parts and the images' parts side by side.
- **Every row must be on an image of the urls.** A table that covers more images than the urls is refused,
  because a row dropped for a wrong expression cannot be told from a row of another array. An image without
  rows is an all-background plane.
- **`box_columns`**: the four headers of a box, in the order first row, first column, row after the last, column
  after the last. The box is the pixels `[first row, row after) x [first column, column after)`, 0-based, y down
  and x right: `regionprops`' `bbox-0, bbox-1, bbox-2, bbox-3` (min_row, min_col, max_row, max_col). A fractional
  corner is moved outwards. A box that is empty or outside the image raises, which also catches columns given
  in another order. **How to choose it:** from the table's header (any error about a column lists it) and what
  the record says of the box columns; whether rows and columns are the right way round is checked on the raw's
  pixels, not by this snippet (see the example).
- **`shape_columns`**: the two headers of the image height and width in pixels (`[img_h, img_w]`). Every row must
  state the same size, which is the array's y and x; the harness then checks it against the raw's. No image is
  opened for the grid.
- **`boxes`**: `semantic` fills a box with the class id of its row, `instance` with an object number. 0 is
  background. Where boxes of one image overlap, the smaller one is on top (of two boxes of equal area, the
  later row of the table).
- **`class_column`, `classes`** (for `semantic`): the column of the class, and every value it takes in class id
  order. The id is the 1-based position in `classes`, because 0 is background: a class the table codes `0` gets
  id 1. A value that is not listed raises with the column's values and their row counts. `uint8`.
- **`id_column`** (optional, for `instance`): a column of whole numbers from 1 that is unique within an image
  (`regionprops`' `label`), used as the object ids, so an id leads back to its row. Without it the rows of each
  image are numbered from 1 in table order. `uint32`.
- **`delimiter`** (optional): default `,`.
- **`count`** (optional): the number of rows the table must have. Set it when the table lies at a url that can
  change (a branch of a git repository): the open then fails instead of reading another table.
- **Access** `plane`: the boxes are held in memory after open, so a whole plane costs no more than a part of
  it, and the harness can look over a plane for its few boxes. A read paints only the boxes its region touches.
- **Voxel size**: `None`; a table of pixel boxes states none.

## Known limits

- The labels are filled rectangles, not outlines of the objects: the table has no masks.
- The plane order is the raw's only while `key` and the image urls are the raw's; the harness compares shapes,
  not names. The parts of `image_key` tie each row to a file name, so a row cannot land on another image's plane,
  but a label bound with other urls than its raw is not noticed unless the shapes differ.
- One image size for the whole table. Images of differing size, and tables without size columns, are not read.
- The table is read whole at open and kept in memory (the example's are 735 kB and 360 kB).
- Rows are not filtered. A table with rows that should not be drawn (rejected objects, another experiment) needs
  another snippet.

## Example

`examples/zenodo-24762108-hct116-ht29-mitotic-phase-hoechst.yaml`: Hoechst and brightfield fields of HCT116 and
HT29 cells (two zips on Zenodo, 108 fields each, one 2048 x 2048 `uint16` TIFF per field and channel) with
hand-labelled mitotic phases of candidate nuclei in two tables on GitHub (`labels_HCT116.csv`, 1,310 rows of 51
columns; `labels_HT29.csv`, 643 rows of 52).

- A row's image is its `dish` (the folder, `HCT116_EVB`) and its `field_id`: `None_<NN>` is the file
  `..._Pos<NN>_EDF001_ch0x.tif`, and in the dish `HCT116_EVA`, whose twelve fields are `TopPos1..3`,
  `BottomPos1..3`, `LeftPos1..3` and `RightPos1..3`, it is `Top_01` .. `Right_03` (79 rows).
- All 108 HCT116 fields have rows (1 to 34 each); 102 of the 108 HT29 fields have (1 to 40 each), the other six
  are background planes.
- Semantic: `phase` with `classes: [0, 1, 2, 3, 4, 8, 9]`, so the ids are 1 interphase, 2 prophase, 3 metaphase,
  4 anaphase, 5 telophase, 6 debris, 7 unscorable. Instance: `id_column: label`, the object's number in its
  field (4..800 and 1..924), unique within every field.

Checked while the snippet was written, through the harness's `io`:

- Planes. For each of the 108 planes of each raw, the file the raw's snippet reads at that `z` was looked up and
  the rows of that file's dish folder and position were rasterised independently; both labels equalled it on
  all 216 planes, read whole, and 400 random regions (steps, single rows and columns, runs of planes) equalled
  the same part of the whole stack.
- Pixels. The tables keep each object's Hoechst maximum (`dna_max_raw`). On ten planes (seven of HCT116, three
  of them the `BottomPos2`, `RightPos2` and `TopPos1` fields of `HCT116_EVA`, and three of HT29) the maximum of
  the raw's Hoechst channel inside the box equals it for 79 of 80 rows; with rows and columns exchanged for
  none, and on the next plane for none. So the boxes are on their own field and the right way round.
- Refusals and variants (a table with CRLF and a BOM, a deflated table member, a `key` without `c` or `z`, both ways
  of numbering instances, every error named above) were run on the real tables and zip listings with a
  stand-in `io`.

Smoke of the example fetched 12,674,145 bytes in 42 s: the two tables (1,094,592 bytes), the two zips'
directories, and the first TIFF of each zip, which the raw's snippet opens. The four labels cost the tables and
the directories only. `harness crop --n 4` wrote
four crops with both labels, two of them placed on a box.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
