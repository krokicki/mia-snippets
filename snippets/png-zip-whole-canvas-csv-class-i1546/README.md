# png-zip-whole-canvas-csv-class-i1546

PNG object crops of differing height and width in a zip, one picture per z plane on a canvas, and the class a
CSV table gives each picture as a label on the same planes. One snippet reads both sides, and it takes every zip
whole.

Written for Zenodo 21737141 (in situ zooplankton ROIs from the Greater North Sea and Greenland):

| file | holds |
|---|---|
| `NorthSea_CPICS_ROIs.zip` (0.88 GB) | 15,659 RGB PNGs, 16 to 2056 pixels high, 20 to 2728 wide, one flat folder |
| `NorthSea_ISIIS_ROIs_without_background.zip` (4.7 GB) | 46,331 grey PNGs, one flat folder |
| `ROI_annotations_and_metadata.csv` (21 MB) | 61,990 rows, one per picture of either zip: `image_name` (the member's file name), `CustomName` (the class, 96 distinct), `pixel_size_mu` (4.54 for CPICS; 17.0 or 38.0 for ISIIS), ... |

## What it presents

The **urls** are the zips that hold the pictures (plain URLs, or `<outer zip>::<inner zip>`) and at most one
table, a url whose path ends `.csv` or `.tsv`. The pictures of an array are chosen in three steps, the same for
a raw and its label:

1. the members of each zip that `glob` matches, **sorted by member name as strings** (code point order) within
   a zip, the zips in url order. `CPICS_20210825_073124.992.10.png` therefore comes before `...992.2.png`; both
   sides use this one order, so it does not matter that it is not numeric (the pictures are no series);
2. with `where`, of those the pictures whose table row has the values it names;
3. of those the pictures the size params keep (`canvas`, `skip_larger`, `skip_fitting`).

`count` pins how many remain.

- **Raw** (no `class_column`): picture k unchanged in the centre of plane k of the canvas `[H, W]`, at row
  `(H - h) // 2` and column `(W - w) // 2`, `fill` (0) around it. Grey PNGs give `zyx`, RGB PNGs `zcyx` with
  R, G, B along c; 8 bit samples are uint8, 16 bit uint16. `access` is `plane`: a PNG is compressed whole, so a
  region that meets a picture costs decoding that picture, and no other is decoded. A region that lies in the
  fill decodes nothing.
- **Label** (`class_column`): `zyx`, the id `classes` gives the picture's class on the rectangle the picture
  occupies, 0 on the fill around it and on the whole plane of a picture that no row names. uint8 where the
  largest id is at most 255, else uint16. `access` is `chunk`: a read touches no file. The label is the class
  of the whole picture, not an outline of the object in it.

Give a label the urls and the `glob`, `where`, `canvas`, `skip_larger`, `skip_fitting` and `count` of its raw,
plus the table and the table params: the same code then chooses the same pictures in the same order.

`voxel_size_nm` is `None`, or with `pixel_size_um_column` the pictures' pixel size for y and x. z counts
pictures and has no size.

## Why the zips are taken whole

Open needs the PNG header of every picture the glob matches. The pictures are far smaller than the 1 MiB blocks
`io` reads by range, so their headers cost nearly the whole zip either way, and by range that is tens of
thousands of requests: Zenodo answered about 21 of 25 a minute with 429 and a smoke of both zips produced
nothing in 20 minutes, while the 0.88 GB zip came whole in 8 minutes. So every zip is staged with one `io.fetch`
at open. Its size counts once per job against the byte cap (0.88 GB + 4.7 GB + 21 MB for this record), whatever
the number of arrays that name it; a job whose cache holds the zip fetches nothing. There is no param for it.

Within one job, what open learns of a staged file (a zip's directory and PNG headers, a table's rows) is kept
for the other arrays that name the same file, so forty size-class arrays over one zip read it once.

## How the params are chosen

No param needs `harness describe`: bind without it and `harness smoke` fails with what the files offer.

| param | how it is chosen |
|---|---|
| `glob` | Left out, the error lists each zip's folders with the number of files per extension and a first name. A match that is not a PNG is named. |
| `canvas` | Left out, the error states the kinds of the pictures (grey or RGB, bit depth), the range of heights and widths, the tallest and widest file, how many pictures are in each size class of the chain of squares 64, 128, 256, ... with the share of fill of that class, and the smallest canvas that holds them all with its share of fill. With `where` it states this for the pictures `where` keeps. |
| `skip_larger`, `skip_fitting` | From the same statement: where one canvas would be mostly fill, bind one array per size class. `canvas: [S, S], skip_fitting: [S/2, S/2], skip_larger: true` holds the pictures that fit S×S and not the next smaller square; the smallest class has no `skip_fitting`, the largest takes the largest picture's canvas and no `skip_larger`. Every picture is then in exactly one array. `skip_fitting` also takes a list of sizes. |
| `count` | smoke's `shapes`, or the error of a wrong count. |
| `fill` | 0 unless the record gives a background value. Raw only. |
| `image_column` | Left out, the error lists the columns whose cells name pictures the glob matches, with how many rows of each do. |
| `rows_without_image`, `images_without_row` | The error of a wrong number states both and names the first rows and pictures. A table that covers two zips has the other zip's rows without a picture here. |
| `class_column` | The record says which column is the class. A name that is no column lists the columns, those of at most 20 distinct values with every value. |
| `classes` | Left out or incomplete, the error lists **every** class of the glob's pictures with its number of pictures, none cut, and the distinct values of the whole column, sorted as text, as a `classes: [...]` list to copy. Give that one list to every label bound to the table, so an id means one class in all of them. A mapping `{name: id}` is taken too. |
| `where` | `{column: value}` or `{column: [values]}`, as text (`'17.0'`). A column that does not exist lists the columns; a value no picture has lists the column's values with the number of pictures of each. |
| `pixel_size_um_column` | The record says which column is the pixel size of a stored pixel, in micrometres. Pictures of several sizes in one array make open fail with the values and their numbers of pictures; bind one array per value with `where`. |

## Checks at open

- every match of the glob is a PNG with an IHDR (others are named in one error);
- the pictures of one array are of one kind, grey or RGB, 8 or 16 bit. Palette PNGs, PNGs with alpha and bit
  depths below 8 are refused with the number of each kind;
- a cell of `image_column` names exactly one picture (the member it equals, or that ends with it after a `/`);
  one file name in two folders or zips is refused;
- rows that name one picture agree on every column the binding uses;
- the numbers of pictures without a row and of rows without a picture are the ones the binding states;
- `classes` names every class a matched picture has;
- no picture is larger than the canvas unless `skip_larger`; `count` is the number of planes.

At read, a member's CRC is checked by `zipfile`, and a picture that decodes to another shape or type than its
header states (a transparency chunk that adds a sample) raises.

## Limits

- The zips come whole: a zip larger than the job's byte cap cannot be read by this snippet. For a zip of large
  pictures on a host that takes range requests, `png-zip-canvas-glob-krokicki-73` reads by range.
- The table is read whole (at most 256 MiB), UTF-8, with a header line, separated by commas, semicolons or tabs.
- One class per picture; a picture is one plane. Nothing is cropped, resampled or normalised, and pictures of
  different pixel sizes share an array unless `where` separates them.
- Planes are in name order as strings. This is not an acquisition order and the array has no t axis.

## Tested on

`examples/zenodo-21737141-north-sea-zooplankton-isiis-cpics.yaml`: both zips as size classes, the ISIIS zip
also split by `pixel_size_mu`, each with its `CustomName` label over one shared list of 96 classes.
