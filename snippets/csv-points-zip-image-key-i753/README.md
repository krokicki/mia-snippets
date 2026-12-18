# csv-points-zip-image-key-i753

Reads **one point table shared by a whole set of pictures in a zip** as a label with one picture per z plane. It
is a label reader only: the pictures themselves are bound with `tiff-png-rgb-zip-canvas-glob-i418` (colour) or
`tiff-png-zip-canvas-glob-i393` (grey), and this snippet orders, sizes and places its planes as those two do.

Written for BBBC031 (a simulated 24-well plate, SIMCEP): 216 RGB PNGs of 950 x 950 in
`BBBC031_v1_dataset.zip`, and beside the zip

```
BBBC031_v1_DatasetGroundTruth.csv     8,640 rows, 11 columns, separated by ';', CRLF line ends
ImageName;CellIdx;LocationX;LocationY;ColorParamsR;ColorParamsG;ColorParamsB;ShapeParams;ProcessID;PositionOnRegressionPlaneX;PositionOnRegressionPlaneY
ProcessPlateSparse_wA01_s01_z1_t1;1;784;420;0.607316;0.321287;0.713971;0.178493;4;0.678713;0.607316
```

`ImageName` is not a file name: the picture is `Images/ProcessPlateSparse_wA01_s01_z1_t1_CELLMASK.png`. The
label is a points table, not a mask: it says where each cell is, not which pixels it covers.

## What it reads

- **The url** is the table: a plain URL or a zip member (`<zip url>::<member>`; a deflated member is staged
  whole). Text, UTF-8 (a byte order mark is dropped), any line ends. The first line that is not blank names the
  columns; blank lines are skipped and cells are stripped of surrounding blanks. Quoted fields are honoured.
- **The separator** is `delimiter` (one character, or `tab`), or else the one of tab, `;` and `,` that the header
  line holds most often. A header with none of them raises and shows the line.
- **Numbers.** A cell is a number as Python's `float` reads it; where the comma is not the separator, a cell
  with one comma is read with a decimal comma (`2,5`). A row without two finite numbers for x and y raises with
  its line.
- **The pictures** are the members of the zip(s) in `images` that `glob` matches, PNG or TIFF by their first
  bytes whatever their names say. Only the header is read, for the height and width: 29 bytes of a PNG (any
  colour type and bit depth); a TIFF member whole, as its tags may follow its pixels (one series of one plane,
  axes `YX`, `YXS` or `SYX`). No pixel is decoded. Any other file raises with its first bytes.
- **Planes.** One picture per z plane (`zyx`, `uint32`; z is there for one picture too), ordered by `key` with
  digit runs comparing as numbers, which is the order of `tiff-png-rgb-zip-canvas-glob-i418` and
  `tiff-png-zip-canvas-glob-i393` for the same urls, glob and key. Every plane is the canvas: `canvas`, or the
  largest height and the largest width among the pictures. A picture sits in the centre of its plane, its first
  pixel at row `(height - h) // 2` and column `(width - w) // 2`, as those readers place it, and its points move
  with it.
- **Which rows are whose.** A row is the picture's whose key its `image_column` cell holds (a key of one capture
  group, or the default key), or else whose file name, or else whose file name without its extension. Rows that
  name no picture of the glob are passed over, so a binding may bind a part of the set; a table none of whose
  names is a picture raises with the table's names, the keys and the file names side by side. A picture without
  a row raises (`no_rows: error`) or is a plane of 0 (`no_rows: empty`).
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y - origin), floor(x - origin))` of its
  picture: x runs right and y down from the upper left corner. `rounding: round` takes `floor(v + 0.5)` instead,
  for a table whose whole coordinates are pixel centres; the two agree on whole numbers. `origin: 1` is for a
  table that counts pixels from 1.
- **Outside.** A point whose pixel is outside its picture (not the canvas) raises at open, with the count, how
  many are more than one pixel out, three examples, the ranges of x and y and the params that can be meant.
  `outside: clip` draws a point at most 1 pixel past an edge on the edge pixel beside it; one farther out still
  raises. Nothing else is moved.
- **Values.** With `value_column`, a point's pixel is its row's whole number there (from 1; any other cell
  raises with its line): a per-picture object number gives instance ids that are the table's own, a class
  number a class per point. Without it, the pixel is the point's 1-based number among its picture's rows, in
  table order; numbers start again in every plane. Every other pixel is 0, which is "no point here", not
  background. Two points in one pixel: the later row stays.
- **Reads.** The table, the zip's directory and the headers are read by `open_array` (none is pixel data), so
  every error above shows in `harness smoke`. `read` draws only the box its region spans, from memory. Access is
  `plane`. Voxel size is `None`: the table states none.

## Choosing the params

None needs another tool; a missing or wrong one raises at open with the choices.

- `images`, `glob`, `key`, `canvas`: the picture array's `urls`, `glob`, `key` and `canvas`. Without `glob` the
  error lists the zip's file counts by folder and extension.
- `image_column`, `x_column`, `y_column`: left out, or wrong, the error lists every column with what it holds
  (`'LocationX': whole numbers 1..950 (950 different)`, `'ImageName': text, 216 different, e.g. ...`).
- `key` for the join: when the table's names are a part of the file names, the error shows both; the key is the
  pattern whose one capture group is that part. Give the picture array the same key.
- `value_column`: from the same column listing, a column of whole numbers from 1. Leave it out to number the
  points.
- `origin`, `outside`: only after the error about points outside their picture, which states the ranges. A
  largest x equal to the width fits both a count from 1 and objects centred just past the edge; what tells them
  apart is where the points lie on the objects (below). On square pictures the snippet cannot tell x from y
  either: exchanged columns open, and only the pictures show it.
- `rounding`: when the table has fractional coordinates and says its whole coordinates are pixel centres.
- `delimiter`: only when the header line's most frequent of tab, `;` and `,` is not the separator.

## BBBC031: what the files hold

- **Table.** 8,640 rows, 40 per image for 216 images; every `ImageName` is the stem of one PNG of `Images/`
  without `_CELLMASK`, and every PNG has rows. `CellIdx` is 1..40 in row order in every image. `ProcessID` is
  1..7 (1,193 / 1,422 / 906 / 1,147 / 846 / 510 / 2,616 rows). `LocationX` and `LocationY` are whole numbers
  1..950. No two rows share a pixel.
- **x is the column, y the row.** Read so, all 8,640 points lie on the nucleus mask (`Masks/<image>_NUCLMASK.tiff`
  > 0) of their image. With x and y exchanged 2.5 % do (7 images).
- **The coordinates are 0-based as written, though they run 1..950.** For 1,355 isolated nuclei away from the
  edges (36 images), coordinate minus the centre of the nucleus's bounding box, in 0-based pixel indices, is
  0.0 or 0.5 and never negative (x: 670 nuclei at 0.0, 683 at 0.5, 2 at 1.0; y: 659, 695, 1): mean 0.25 in x
  and 0.26 in y (0.28 and 0.27 against the centroid). With 1 subtracted the mean is -0.75. So the example
  binding leaves `origin` at 0.
- **26 points are centred one pixel past an edge**: 13 rows have x 950 and 13 have y 950, in 26 images; none is
  farther out. Their nuclei are cut by the right or bottom edge, and with `outside: clip` each is drawn on
  column or row 949, on its nucleus mask (26 of 26).
- **Masks** (read by `tiff-png-zip-canvas-glob-i393`, not by this snippet): `_CELLMASK.tiff` is 0 on every pixel
  where `_NUCLMASK.tiff` is 255 (0 of 448,434 nucleus pixels in 36 images), so the points, which are on the
  nuclei, are never on the cell mask.

## Known limits

- A point number is a row, not a checked object: nothing says a cell has one row. With `value_column` the
  numbers are taken as they are, repeated or not.
- Rows that name no picture of the glob are passed over without a count; only a table with no matching name at
  all raises.
- The join is by one name per row. A key of several capture groups orders the planes but joins nothing; rows
  are then matched by file name only.
- `outside: clip` reaches one pixel, and `origin` is 0 or 1; no other offset, scale, flip or rotation.
- The whole table is parsed in memory at open, and every picture's header is read then: over a network that is
  the 1 MiB blocks that hold a member's start (53,973,003 of the 56,070,155 bytes of the BBBC031 zip, from an
  empty cache), a cache hit once the pictures are bound as raw.
- Workbooks and tables without a header line are not read.
- Run on synthetic files over a local range server only, not on real data: commas, tabs and a given
  `delimiter`, a byte order mark, quoted fields, decimal commas, fractional coordinates with `floor` and
  `round`, pictures of differing sizes and `canvas`, `no_rows: empty`, rows of other pictures, names matched by
  file name, two rows in one pixel, a table as a deflated zip member and stored picture members.

## Tested on

`bbbc031-synthetic-24-well-plate-phenotypes` (examples/), the binding's points label on the real host:

- **Planes.** (216, 950, 950) uint32. All 216 planes equal the table drawn independently (`csv` module, sorted
  image names, `[min(y, 949), min(x, 949)] = CellIdx`): 8,640 marked pixels, ids 1..40 in every plane, all on
  the nucleus mask of their image.
- **Order.** Plane 30 is `ProcessPlateSparse_wA04_s04_z1_t1`: plane 30 of the raw read by
  `tiff-png-rgb-zip-canvas-glob-i418` equals that PNG decoded, and the label holds the image's 40 rows, e.g.
  rows `1;811;667` and `2;279;804` as id 1 at (667, 811) and id 2 at (804, 279).
- **Regions**: a 256 x 250 box, a z range with stepped and reversed slices, single rows and columns and an empty
  z range equal numpy indexing of the whole array.
- **Other params.** Without `value_column` the planes are the same (CellIdx is the row number);
  `value_column: ProcessID` gives values 1..7 at the same pixels; `origin: 1` opens without `clip`, one pixel up
  and left; `rounding: round` changes nothing. With `glob` and `key` on `Masks/*_NUCLMASK.tiff` (TIFF pictures)
  shape and planes are the same.
- **Errors**, each read from the real files: no `images`; no `glob` and a glob that matches nothing (`'BBBC031_v1_dataset/Images/': 216 .png;
  'BBBC031_v1_dataset/Masks/': 432 .tiff`); no `key` (names and file names side by side); a missing and a wrong
  column (the 11 columns with what they hold); the table as written without `clip` (26 of 8,640 outside, 0 by
  more than 1 pixel, x and y 1..950); `value_column: ShapeParams` (decimals); a key under which CELLMASK and
  NUCLMASK collide.
- **Harness.** `smoke` ok: raw (216, 3, 950, 950), labels (216, 950, 950) three times, 56,941,688 bytes from an
  empty cache, warnings only (the masks are presented as uint16 and the points as uint32 where the record says
  uint8 / unknown). `crop --n 4` wrote 4 crops placed on annotation; their point labels hold 3, 5, 2 and 3 ids,
  each on the crop's nucleus mask. `verify` reported only `crop.json has no licence` on each: the record block
  of the issue carries no licence. `preview` drew the 4 overlays.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
