# xlsx-class-points-png-zip-i1433

A label only: the class points that one Excel workbook (`.xlsx`) lists for a whole set of PNG pictures, where the
workbook and the pictures are members of the same zip. One picture per z plane, the point's pixel holding its
class id.

Written for [mendeley-5bf2kmwvfn-pfalciparum-giemsa-segmentation](examples/mendeley-5bf2kmwvfn-pfalciparum-giemsa-segmentation.yaml)
(Mendeley Data 5bf2kmwvfn, one zip of 1.77 GB read by range):

```
Giemsa stained images/<name>.png       883 RGB pictures, 1030x1382
Ground truth images/<name>_GT.png      883 binary masks
LifeStages.xlsx                        3,663 rows: imageName, stage, center_x, center_y
readme.txt
```

The pictures and the masks are read by `png-zip-canvas-stem-paired-masks-i947`. This snippet reads the third
array, the table, onto the planes of that reader's picture array.

## What it returns

`zyx` uint8, shape `(pictures, canvas height, canvas width)`. `access` is `plane`, `voxel_size_nm` is None (the
workbook states no pixel size).

- **Planes.** The pictures are the members `glob` matches, sorted by member name as strings. With `masks`, only
  the pictures that have the mask member it names are planes. That is the rule and the order of
  `png-zip-canvas-stem-paired-masks-i947`, so with its `glob`, `masks` and `canvas` plane k of this label lies on
  plane k of its picture array. z is not depth: a stack of independent pictures.
- **Rows.** The sheet's first filled row is the header; each of its text cells names its column. Every later
  filled row is one point. A cell in a column without a header name is not read (here column A, a running number).
- **Which picture.** A row is the picture's whose file name (the member name after its last `/`) the cell of
  `image_column` holds, or else whose file name without its extension. A row that names none of the pictures the
  glob matches raises. A row of a picture that the glob matches and `masks` leaves out is not drawn: its picture
  is no plane of either array. A picture without rows is a plane of 0.
- **Which pixel.** `x_column` is the column of the pixel and `y_column` its row, both less `origin`. They must be
  whole numbers; nothing is rounded. A picture sits in the centre of its plane, at row `(height - h) // 2` and
  column `(width - w) // 2`, as that reader places it, and its points move with it; where every picture has the
  canvas's size, as here, nothing moves.
- **Which value.** The id `classes` gives the row's class code. Every other pixel is 0. One pixel per point: a
  points table, not masks, and 0 means "no point listed here", not background.
- **Two rows on one pixel.** Rows of one id are one point. Rows of different ids raise at open until
  `same_pixel` says what the pixel holds.

## Choosing the params

Every choice can be read from the snippet's own errors: bind step by step and `harness smoke` shows them. No
param needs `harness describe`.

1. **`glob`**, **`masks`**, **`canvas`**: the picture array's, unchanged. Without `glob`, or when it matches
   nothing, the error lists the zip's folders with their file counts by extension and one file name each. A
   `masks` that fits no picture names the mask it looked for. Without `canvas` the error states the first
   picture's size.
2. **`table`**: the workbook's member name. Missing or not a member, the error lists the zip's `.xlsx` members.
3. **`sheet`**: only for a workbook with several worksheets; the error lists their names.
4. **`image_column`, `class_column`, `x_column`, `y_column`**: missing, or not a header name, the error lists
   every named column with what it holds: how many whole numbers or numbers and their span, how many texts and,
   where they are at most 12 different, each with its count. Here:
   `'imageName' (column B: 3663 texts, 883 different, ...); 'stage' (column C: 3663 texts, 10 different: 'Esch'
   x714, 'DEBRIS' x691, ...); 'center_x' (column D: 3663 whole numbers, 8 to 1377); 'center_y' (column E: 3663
   whole numbers, 6 to 1025)`. Which of two number columns is x shows in their spans beside the canvas; exchanged
   here, 934 points fall outside the canvas and open raises with the spans.
5. **`classes`**: code -> id, 1 to 255 (0: the code's points are not drawn; two codes may share an id). Missing,
   or lacking a code, the error lists every code with its number of rows.
6. **`origin`**: what the table calls the picture's first row and column, 0 by default, 1 for a table that
   counts from 1. The workbook does not say; see below for what was measured here.
7. **`same_pixel`**: `first`, `last` or `none`, only after the error has listed the pixels that rows of
   different ids share.

## Requests

The url is the zip. Open reads the zip's directory and the workbook member (inflated and CRC-checked by
`zipfile`, parsed with the standard library's expat: `_rels`, `xl/workbook.xml`, the shared strings, the sheet),
and no picture once `canvas` is given. `harness smoke` on the example binding, three arrays, fetched 5.7 MB.

A plane reads the first 64 bytes of its picture, for its height and width: a picture smaller than the canvas is
centred and one larger raises, and neither can be told from the zip's directory. `io` reads in blocks of 1 MiB,
so that costs the block in which the picture starts. The picture array's read of the same plane fetches that
block anyway, and so does that reader's mask array; a pass over every plane of this label alone fetched 928 MB
here.

## Tested on

mendeley-5bf2kmwvfn-pfalciparum-giemsa-segmentation, through `harness smoke` and `harness crop --n 4` on the
real zip, and against an independent reading of the workbook (`xml.etree`, the sheet's cells by their
references):

- all 883 planes read whole through the harness's `io`, with `same_pixel` first, last and none: the nonzero
  pixels of each are exactly that reading's points, plane by the order of the picture's member name, row
  `center_y`, column `center_x`, value by `classes` (3,627 marked pixels; 3,619 with none);
- regions of six planes (integers, slices, steps, a range of z) equal the same region of the whole plane;
- on zips built for the test: a picture smaller than the canvas (its points move with it), a point outside its
  own picture and a picture larger than the canvas (both raise at read), pictures without a mask and without
  rows, names without extension, numeric class codes, inline and rich-text strings, `origin` 1, two worksheets,
  empty cells, fractions.

What was found in the files:

- The header is row 1, `B1:E1`; `A1` is empty and column A holds a running number 1 to 3663 as text. 3,663 rows,
  no empty cell, every x and y a whole number. Every `imageName` is the file name of one of the 883 pictures and
  every picture has rows (1 to 18).
- x runs along the width: `center_x` reaches 1377 and `center_y` 1025 on pictures 1382 wide and 1030 high. 3,645
  of the 3,663 points lie on a blob of their picture's mask as written; read with x and y exchanged, 153 do.
- **The table's points lie 2 pixels right of and below the centroid of their mask blob.** Over the 3,645 points
  that are on a blob, `center_x`, `center_y` minus the blob's centroid (pixel indices from 0, 8-connected) has
  the median 2.0 along both axes, and 98% lie within 1.5 to 2.5 along both: the table reads as the centroid plus 2, rounded.
  The file does not say why (a count from 1 accounts for one pixel). The example binding leaves `origin` at 0,
  the numbers as written, and says so; the blobs are tens of pixels across, so the point stays inside its object
  either way. Whether the masks themselves sit exactly on the pictures could not be told to a pixel (correlating
  seven pictures with their masks peaks at shifts of -2 to +2 pixels, the four best shifts of each within 0.2%
  of one another).
- 36 pixels are named by two rows. 28 pairs have one stage. 8 have two different stages (`R` and `DEBRIS`, `MT`
  and `R`, `Lsch` and `Seg`, `Esch` and `R`, `LT` and `Esch`, `Esch` and `Lsch`, `DEBRIS` and `R`, `WBC` and
  `DEBRIS`); the open error lists them with their rows. Another 36 pairs of rows lie 1 to 10 pixels apart on one
  picture, some with different stages: the table lists some objects twice. Those are separate pixels and are
  drawn as they stand.

## Limits

- `.xlsx` only: no `.xls`, no `.csv`. No formulas evaluated (a formula cell is its stored value), no dates
  converted.
- The workbook and the pictures are in one zip, the pictures are PNGs, and the table names a picture by its file
  name, so two chosen pictures with one file name raise.
- One sheet whose first filled row is the header. A title row above the header is not skipped.
- Whole pixel coordinates only; a fraction raises.
- One pixel per point and ids 1 to 255. The harness's label levels keep a point only where a block holds it; a
  consumer that wants discs draws them.
- A plane costs the 1 MiB block in which its picture starts (see Requests).
- The label says what the table says. It does not check a point against the picture or its mask.
