# jpeg-zip-numbered-csv-points-i1359

A label only: the points of one CSV table per image, marked on the pixel grid of JPEG images that are members of
the same zip, one image per z plane. An image and its table are paired by the number their file names start with.

Written for the APCData cervical cytology cells (Mendeley `ytd568rh3p`, issue 1359): 425 fields
`APCData_YOLO/images/NNNN-..._jpg.rf.<hash>.jpg` (and the same fields as `APCData_points/images/NNNN ....jpg`) with
one table `APCData_points/labels/csv/NNNN.csv` each, a nucleus per row.

## What it reads

The one url names the zip. The zip is read by range: its directory, the header of the first image, and the
tables. No image is decoded.

A table is comma-separated text with a header line. The columns `nucleus_x` and `nucleus_y` are a point's distance
from the left and from the top edge of its image, in pixels; `bethesda_system` is its class. Other columns are not
read:

```
image_id,image_filename,image_doi,cell_id,bethesda_system,nucleus_x,nucleus_y
401,192fdf242a51220e.png,null,11535,Negative,786,338
401,192fdf242a51220e.png,null,11536,Negative,1818,103
```

## What it presents

`zyx`, `uint16`, access `plane`, no voxel size (neither the tables nor a JPEG state one).

- **z** is the image: plane k is the k-th member that matches `glob`, the matches sorted by member name. That is
  the order in which `jpeg-yolo-boxes-zip-shape-i481` (without `shape`) presents the images of the same `glob`,
  so the label pairs with such a raw plane by plane.
- **y, x** are the first image's height and width, from its JPEG frame header. A read of a plane first reads the
  header of that plane's image and raises if its size differs: an array has one shape.
- A row marks **one pixel**, row `floor(nucleus_y - origin)` and column `floor(nucleus_x - origin)`. Its value is
  the row's 1-based number in its own table (the first row after the header is 1) or, with `classes`, the 1-based
  position of its `bethesda_system` value in that list. Every other pixel is 0. This is a points table, not masks:
  an object is a position, and its one pixel says nothing about the nucleus's extent.

## How an image finds its table

By the whole number its file name starts with: `0514-ASCUS-K25144-18_jpg.rf.8ebe953b....jpg` and `0514.csv` both
start with 514. Leading zeros do not count and the numbers need not be contiguous (APCData's run from 0001 to 0578
for 425 fields). Nothing inside a table is used: in APCData the column `image_filename` names a `.png` that is not
in the deposit, and `image_id` and `cell_id` repeat across the tables.

The number must name one file among the matches of `glob`, and one among the matches of `tables`. An image without
a table raises; a table without an image is not read.

## Params and how each is chosen

None needs `harness describe`: every choice is listed by the snippet's own error.

- `glob` (required): the pattern of the raw this label pairs with, over the zip's member names (`fnmatch`; `*`
  also crosses `/`), e.g. `*/APCData_YOLO/images/*.jpg`. A pattern that matches nothing raises with the zip's file
  counts by folder and extension. Where a zip holds two copies of the images (APCData does), the pattern names one
  folder: a pattern that matches both raises, because two images then share a number.
- `tables` (needed): the pattern of the tables, e.g. `*/APCData_points/labels/csv/*.csv`. Without it the error
  lists the zip's file counts by folder and extension, which is where the tables' folder is read from.
- `origin` (needed, 0 or 1): what the tables call the first (upper left) pixel. It is subtracted from every
  coordinate. The tables cannot say which it is; the deposit's documentation does, and the binding gives its
  source as the reason. Without it the error states the ranges of `nucleus_x` and `nucleus_y` over all the tables
  beside the images' width and height, which rules an origin out only when a point would fall outside.
- `classes` (optional): the `bethesda_system` values in the order of their ids. Give `[]` to be shown every value
  with its row count over all the tables. The list fixes the ids, so an entry that no row holds is allowed; a
  value that the list lacks raises.

## What raises at open

Everything about the tables is checked at open, each error saying what the zip or the tables hold:

- `glob` or `tables` missing or matching nothing; a match whose file name starts with no number; two matches of
  one pattern with the same number; an image without a table of its number.
- A first image that is not a JPEG, or one whose Exif orientation says the stored pixels are not the picture as
  shown (the tables do not say which of the two they are in).
- A table that is not text, lacks `nucleus_x` or `nucleus_y` (or `bethesda_system`, with `classes`) in its header,
  or has a row with another number of fields or no number in those columns.
- `origin` missing; a point outside the image with the origin given (nothing is clipped); two rows of a table on
  one pixel with different ids (no point is dropped).
- `classes` that is not a list of distinct texts, or lacks a value of the tables.

## Limits

- JPEG images only, all of one size. Images of several sizes need one array per size, with a `glob` that picks
  each; the snippet has no `shape` param.
- The columns are the ones named above; a table with other column names is another snippet's.
- The tables are read at open through the zip's 1 MiB range blocks. In APCData the 425 tables lie together
  (77 kB deflated); in a zip that scatters them between large images an open costs a block per table.
- The sizes of the images after the first are checked when their plane is read, not at open.

## Tested on

`examples/mendeley-ytd568rh3p-apcdata-cervical-cytology.yaml`: the raw and the two YOLO box labels of the draft
(`jpeg-yolo-boxes-zip-shape-i481`) with the points as row numbers and as classes. Smoke: raw `zcyx`
`[425, 3, 1532, 2048]`, four labels `[425, 1532, 2048]`, no errors. All 425 planes were read and compared with
the tables (3,579 points), field 0001 first and then field 0514, the one whose YOLO table needed `overhang`.
