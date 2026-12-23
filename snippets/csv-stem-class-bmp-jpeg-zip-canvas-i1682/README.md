# csv-stem-class-bmp-jpeg-zip-canvas-i1682

Reads the class that a CSV table gives each picture of a zip as a label over those pictures, where

- the table is a **file of its own beside the zip** (`test.csv` beside `test.zip`), not a member of it, and
- a row names its picture by the **file name without the extension** (`BS1_0002` for `test/BS1_0002.bmp`), and
- the pictures are **BMP, JPEG or PNG**, which may be mixed in one folder and of several sizes.

It is a label-only snippet, `zyx uint8`: plane k holds the class id of picture k on the pixels picture k
occupies, and 0 around them. The pictures are read by the snippet for their format, and this one presents the
table on the planes of either:

| paired raw | `canvas` | planes |
|---|---|---|
| `bmp-png-tiff-zip-canvas-mixed-samples-i944` (BMP, PNG) | the raw's | each picture in the centre of a plane of that size; ordered by base name without extension, digit runs as numbers (`order: number`) |
| `jpeg-png-zip-rgb-glob` (JPEG, PNG) | none | every picture of the first one's height and width; ordered by member name as strings (`order: name`) |

It was written for Zenodo 25101676 (mouse estrous cytology): `train.zip`, `val.zip`, `test.zip`, each one folder of
`.jpg` and `.bmp` pictures of 4032x3040 or 2592x1944, and `train.csv`, `val.csv`, `test.csv` with the header
`slide_id, phase, objective, mpp, resolution_x, resolution_y, digital_zoom, source_lab` and one row per picture.
The catalog's other class-table snippets do not read it: `csv-case-class-jpeg-zip-glob-i1626` takes the size of
its planes from a JPEG or PNG header (no BMP), `csv-image-class-jpeg-bmp-nested-zips-canvas-i1312` wants the
table inside the zip and a row's cell to be the end of the member name with its extension, and
`csv-image-class-png-zip-glob-i948` reads PNG only and refuses a table with rows of other pictures.

- **URLs.** The table, one url ending `.csv` (a query or a trailing `/content` aside), and the zip or zips that
  hold the pictures, written as the paired raw has them: `<zip url>`, or `<outer zip url>::<inner zip member>`
  for a zip nested in another (a glob there stands for every inner zip it matches). The place of the table
  among them does not matter; the zips keep their order. A url that ends in a pattern for the pictures
  (`<zip>::folder/*.bmp`) raises: the pattern is `params.glob`.
- **Planes.** The members that `glob` matches (`fnmatch`, `*` also crosses `/`, folder entries left out): what
  both raw snippets choose with the same urls and glob. `count`, when given, must be their number.
- **Order.** `number`: by base name without its extension, digit runs comparing as numbers, over all the zips
  (`...-i944` without its `key`). `name`: by member name as strings within a zip, the zips in url order
  (`jpeg-png-zip-rgb-glob`). Left out, the two must be the same order for the chosen members, which they are
  for zero padded names in one zip; where they differ, open fails and names the first plane at which they do,
  with the member each order has there.
- **The table.** Comma separated with a header line, read with Python's `csv` module, so a quoted field may
  hold commas, quotes and line breaks; UTF-8, a BOM accepted. Header names and cells lose the blanks around
  them, empty lines are passed over, and a row with another number of fields than the header raises with its
  line. It is fetched whole (at most 256 MiB).
- **A member's row.** A member's key is its base name (after the last `/`) without its last extension, and its
  row is the one whose `key_column` cell equals the key. A row is one picture's: two chosen members with the
  same key raise, and so does a chosen member's key on two rows.
- **Rows of other pictures are passed over.** The table of a split holds the rows of all its pictures, and a
  binding reads them as several arrays (one per size and format), so each array uses some of the rows. Nothing
  is counted or refused about the rows it does not use.
- **Every chosen member has a row**, or the binding states how many have none (`members_without_row`, 0 when
  left out): any other number raises with the counts and the members without a row. Stated, those members are
  planes of 0.
- **Ids.** The 1-based position in `classes` of the row's `class_column` value, compared as text. A value
  listed in `unlabelled` gives 0 on the whole plane. `classes` and `unlabelled` together must name every value
  a chosen member has, each once. A value that only other rows of the table hold may be named too and keeps
  its position, so the arrays of one binding take one list and an id means the same class in each; a name
  that no row of the table holds raises. At most 255 classes.
- **The rectangle.** Picture k of height h and width w lies at rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w` of its plane `[H, W]`, where `...-i944` puts its pixels; the class id is written
  there and the rest of the plane is 0. h and w come from the picture's own header: the first 54 bytes of a
  BMP (BITMAPINFOHEADER; a negative height is a picture stored top row first), a JPEG's frame header (SOF,
  found by walking the segments before it, the member read in 64 KiB pieces only that far), a PNG's IHDR. A
  member is one of the three by its first bytes, whatever its name says. No picture is decoded.
- **Canvas.** With `canvas: [H, W]` the planes have that size, and a picture larger than it raises, the first
  at open and any other when a plane of it is read, as the raw does. Without it the planes have the first
  picture's height and width, and a picture of another size raises when a plane of it is read: that is the
  rule `jpeg-png-zip-rgb-glob` reads its array by.
- **Axes** `zyx`, **dtype** `uint8`, **voxel size** `None`: the example's table states a pixel size per
  picture (`mpp`, 0.216 to 0.546 um), and an array has one grid.
- **Access** `chunk`: a read returns the box it is asked for and decodes nothing. `open_array` fetches the
  table and reads each zip's directory and the header of the first member. The header of any other picture is
  read when a plane of it is first read, once per array, and costs the start of its member (one 1 MiB block of
  a range-read zip, the block the raw then reads the picture from). A plane whose id is 0 reads nothing.

## Choosing params

None of them needs `harness describe`: each error lists what the files offer.

- `glob`: the paired raw's, unchanged. Without it the error lists the zip's folders with their files by
  extension (`test/*.bmp (x160), test/*.jpg (x500)`).
- `canvas`: the paired raw's when that is `...-i944` (where the raw is bound without one, y and x of the shape
  `harness smoke` reports for it); none when the raw is `jpeg-png-zip-rgb-glob`.
- `order`: leave it out. Open fails where the two raw snippets would order the members differently, and then
  it is `number` for a raw read by `...-i944` and `name` for one read by `jpeg-png-zip-rgb-glob`.
- `key_column`, `class_column`: without either, the error lists every column of the table: its values with
  their row counts when they are at most 12 (the class column is one of those), three examples otherwise (the
  key column is the one whose cells are file names without extension).
- `classes`, `unlabelled`: without `classes` the error lists every value of the class column with its rows in
  the table and, of those, the rows of the chosen members. Name the values as the table writes them, in the
  record's class order, the same list on every array of the binding.
- `count`: the raw's `count`, or z of its shape.
- `members_without_row`: leave it out. Where members have no row, the error gives their number and names;
  state the number only when those pictures truly have no class, and give the reason.

## Known limits

- The class is the picture's, painted over every pixel of it. It says nothing about where in the picture.
- A member's key is its base name without the last extension, compared with the cell exactly after blanks
  around both are dropped: no case folding, no number parsing, no regex. A table that names pictures with their
  extension or by a part of the name is read by `csv-image-class-jpeg-bmp-nested-zips-canvas-i1312` or
  `csv-case-class-jpeg-zip-glob-i1626`.
- TIFF members, which `...-i944` also reads, are not read: their header raises as "not a BMP, a JPEG or a PNG".
- The planes follow the two raw snippets as bound with `glob` (and `canvas`) alone. A raw bound with
  `...-i944`'s `key` or `jpeg-png-zip-rgb-glob`'s `numbers` has other planes, and the pair is then wrong or
  refused by the harness for its length.
- Only the size is taken from a header. Whether the raw can decode the picture (a BMP of 24 bits, uncompressed)
  is the raw's to say when it reads it.
- Without `canvas`, a picture whose size differs from the first one's is noticed when its plane is read, not
  at open, as in the raw. Opening reads one header so that a set of thousands of pictures costs no request per
  picture.
- One table, comma separated. A table inside a zip is taken as `<zip>::<member>.csv` and fetched as `io.fetch`
  stages a member; that was not exercised.
- Several zips, a nested zip, deflated members, PNG members, a JPEG frame header behind large APP segments, a
  top-down BMP, pictures smaller than the canvas, `order`, `unlabelled` and `members_without_row` were
  exercised on synthetic files only: in the example every picture of an array has the size of its planes.

## Example

`examples/zenodo-25101676-mouse-estrous-methylene-blue-cytology.yaml`: the test split of Zenodo 25101676,
`test.zip` (1.37 GB, 660 pictures in `test/`) and `test.csv` (32,921 B, 660 rows), as three arrays with one
`classes` list, ids 1 Proestrus, 2 Estrus, 3 Metestrus, 4 Diestrus:

| raw | glob | raw snippet | label shape | pictures per id 1 / 2 / 3 / 4 |
|---|---|---|---|---|
| 0 | `test/[BM]S*.jpg` | `jpeg-png-zip-rgb-glob` | `[413, 3040, 4032]` | 32 / 170 / 80 / 131 |
| 1 | `test/PS*.jpg` | `jpeg-png-zip-rgb-glob` | `[87, 1944, 2592]` | 15 / 12 / 18 / 42 |
| 2 | `test/*.bmp` | `bmp-png-tiff-zip-canvas-mixed-samples-i944`, `canvas [1944, 2592]` | `[160, 1944, 2592]` | 5 / 68 / 22 / 65 |

Tested on those files:

- `harness smoke`: ok, raws `[413, 3, 3040, 4032]`, `[87, 3, 1944, 2592]`, `[160, 3, 1944, 2592]`, labels
  `[413, 3040, 4032]`, `[87, 1944, 2592]`, `[160, 1944, 2592]`, 5,622,333 bytes fetched. Three warnings, that
  the record states the label's dtype as unknown.
- The id of every plane of the three arrays and the order of their members equal a separate join of the same
  files (the zip's listing, the table through `csv.DictReader`, the key as the file name without folder and
  extension).
- Every one of the 160 planes of `test/*.bmp` read through the snippet (a 4 x 4 grid over the plane, and its
  last row): each is its picture's id over the whole plane, and the 160 BMP headers the reads took all say
  1944x2592, the canvas. That is 160 header reads, a 1 MiB block each, 274 s against Zenodo's rate limit.
- The labels of the other two splits, opened the same way and compared with the same separate join (ids and
  member order; one box read of a middle plane each; their raws were not smoked). `val.zip` with `val.csv`
  (665 members, 665 rows): `val/[BM]S*.jpg` `[421, 3040, 4032]`, `val/PS*.jpg` `[88, 1944, 2592]`, `val/*.bmp`
  with canvas `[156, 1944, 2592]`. `train.zip` with `train.csv` (3,098 members, 3,098 rows):
  `train/[BM]S*.jpg` `[1904, 3040, 4032]`, `train/PS*.jpg` `[410, 1944, 2592]`, `train/*.bmp` with canvas
  `[784, 1944, 2592]`. In each split the table's `resolution_x`/`resolution_y` give one size per glob (4032x3040,
  2592x1944, 2592x1944), every member has one row, and both orders agree.
- `harness crop --n 6`: 6 of 6 crops, none rejected (four of `test/MS1_1603.jpg`, two of
  `test/BS4_0004.bmp`); the label PNG of each holds the one id of its picture's row (4 Diestrus, 2 Estrus).
  `harness verify` of them reports one error per crop, "crop.json has no licence": the Record block of the
  issue, which the crops were made with, carries no licence, and nothing else is reported.

On synthetic zips over the harness's range server (not part of this directory): the planes against both raw
snippets on the same urls and glob, stored and deflated, with pictures smaller than the canvas (the label is
nonzero exactly where the raw's picture lies); regions of every kind (index, slice, step, reversed, empty, out
of range); both orders on names that are not zero padded, against the member order of `...-i944`; several zips
and a nested zip; that open reads one header and a read the header of its plane, once; BMP bottom-up and
top-down, JPEG with 196 kB of APP segments before the frame header, PNG, a member that is none of them; a
quoted field over two lines and a BOM; and each refusal with the choices it lists.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
