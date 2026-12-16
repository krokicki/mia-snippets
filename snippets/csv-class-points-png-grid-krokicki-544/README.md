# csv-class-points-png-grid-krokicki-544

Reads the **classified cell points of one image** out of a comma-separated table that holds the points of many
images in one file, and marks them on the grid of that image's PNG: a label, `yx` `uint8`. Written for the CRIC
Cervix collection on figshare, where `classifications.csv` has one row per classified cell for all 400 slide
images and every image is a PNG in a figshare article of its own. No catalog snippet placed such a table on a
PNG at a plain URL: `png-mask-csv-points-tiff-grid` and `image-points-table` take a TIFF or JPEG grid and other
tables. It reads labels only; the image is bound with an image snippet such as `png-image`.

- **URLs.** Two, in either order: the table and the one PNG it is placed on. They are told apart by their first
  bytes (the PNG signature), not by their names: a figshare download url
  (`https://ndownloader.figshare.com/files/<id>`) has no file name. No globs. Any other number of urls, or two
  that are not one PNG and one other file, fails the open. The snippet cannot check that the PNG is the image
  `params.image` names, only that every point of that image lies inside it, so the binding's `reasons` say why
  they belong together.
- **The table** is comma-separated UTF-8 text (a byte order mark, CRLF line ends, blank lines and quoted fields
  are read) whose first line names the columns. Four are read, found by name: `image_filename`,
  `bethesda_system`, `nucleus_x`, `nucleus_y`. `image_id` and `image_doi` are quoted in the error that lists the
  images, when the table has them; `cell_id` is not read. A header without the four columns, or a row with
  another number of fields than the header (a table cut short), fails the open. The whole table is read at open
  (CRIC: 1,224,400 bytes, 11,534 rows): the rows of one image can be anywhere in it.
- **The grid** is the PNG's: its first 24 bytes (signature and the IHDR chunk's width and height) are read. No
  pixel is decoded, and the PNG's bit depth and colour type do not matter.
- **Positions.** `nucleus_x` is the pixel column and `nucleus_y` the pixel row, both **counted from 1**, so a
  row marks the pixel `[nucleus_y - 1, nucleus_x - 1]` of the array. That the columns are x across and y down,
  on the PNG's own grid, was checked by eye (see the example). That they count from 1 is the dataset README's
  statement ("Integer between 1 and 1384", for both columns, of images that are 1376 x 1020); the table cannot
  settle one pixel: its smallest values are x 3 and y 1, its largest x 1278 and y 1019. A point outside
  `1..width`, `1..height` fails the open, naming the row, so a 0 (a table counted from 0) or a PNG of another
  image's size is noticed.
- **Label values.** 0 where there is no point. A point's pixel holds the 1-based position of its
  `bethesda_system` value in `params.classes`. Of two points in one pixel the earlier row is kept (the CRIC table
  has four such pairs among its 11,534 rows, each pair of one class).
- **Access** `plane`: the one plane is painted from the rows at the first `read` and kept; a region is cut from
  it. **dtype** `uint8`. **Voxel size:** `None`. The table has none, and the PNG's `pHYs` chunk (5905 pixels per
  metre in the CRIC files, 150 dpi) is a print density, not the pixel size of the microscope.

## Params

None needs `harness describe`: the snippet's own errors list what the table offers.

- **`image`** (needed): the `image_filename` value whose rows are painted, e.g.
  `f0f7dd54c926f100051df6361d0fbeac.png`. It is the file name of the PNG bound beside the table. Where the url
  does not carry it, it comes from the dataset's file listing (the record's sample description, or the name the
  host states for the file). The table says which image a name is: `image_id` is the number in the figshare
  article's title ("CRIC Cervix Microscope Slide Image #326") and `image_doi` ends in the article's id. When
  `image` is missing or is no `image_filename` of the table, the open fails and lists the table's images in table
  order, each with its `image_id`, `image_doi` and number of points (the first 40, and how many there are).
- **`classes`** (needed): the class names in class id order, spelled as the `bethesda_system` column spells
  them; the label is 1 for the first, 2 for the second, and so on. Take the order from the record's classes.
  Every value the table holds must be listed, whichever image has it, so that one list gives every image of
  the dataset the same ids. When `classes` is missing or does not list a value, the open fails and states each
  value of the table with its number of points. A listed name the table does not use is allowed.
- **`radius`** (optional, default 0): a point marks exactly its pixel. With `radius: r` every pixel within r
  pixels of it is marked too (a disc 2r + 1 pixels across, cut at the image's edge); a pixel in reach of several
  points takes the nearest, the earlier row of two equally near. The table states a position and no size, so a
  disc is a mark the binding chooses, not the extent of a nucleus.

## Known limits

- One image per array. A dataset of many images is bound one raw and one label per image, as `png-image` binds
  PNGs; each label open reads the table again (`io` keeps the file, so it is downloaded once per job).
- An image without a row in the table cannot be bound: there is no all-background label for it.
- The class column is read as text and must match `classes` exactly (case and spaces inside the name count;
  spaces around a field do not).
- Zip members go through the same `io` calls (a file `io.open` refuses is staged whole with `io.fetch`) but
  were not tested on real data; the CRIC files are plain URLs.
- The points are not outlines: a label says where a cell was marked, and 0 means "no mark here", not "no cell".

## Example

`examples/figshare-c-4960286-cric-cervix-pap-smear-cells.yaml`: CRIC Cervix slide image #326
(`f0f7dd54c926f100051df6361d0fbeac.png`, 1376 x 1020 RGB, read by `png-image`) and `classifications.csv`, the
two files whose urls the record names.

What the table holds (read in full while testing): 11,534 rows for 400 images, 2 to 136 per image; classes
`Negative for intraepithelial lesion` 6,779, `HSIL` 1,703, `LSIL` 1,360, `ASC-H` 925, `ASC-US` 606, `SCC` 161;
`nucleus_x` 3 to 1278 and `nucleus_y` 1 to 1019. All 400 images open on the 1376 x 1020 grid of the bound PNG
(the record says every image has that size; only #326 was fetched) and paint 11,530 pixels: four pairs of rows
share a pixel.

Checked on the data: `harness smoke` (raw `[3, 1020, 1376]`, label `[1020, 1376]`), and `harness crop --n 4`
with `verify` and `preview`: four crops, two of them placed on an annotation, all passing `verify` once the test
copy of the record had a licence (the record excerpt in the issue has none, and `verify` wants one in
`crop.json`). Image #326 has six rows, four `LSIL` and two `Negative for intraepithelial lesion`;
the label has exactly six nonzero pixels, value 4 at `[450, 764]`, `[420, 487]`, `[651, 784]`, `[461, 958]` and
value 1 at `[511, 1113]`, `[569, 518]`. Drawn on the decoded image, all six lie on the nucleus of a cell (five
inside nuclei of 35 to 45 pixels across, one on the rim of a dense nucleus about 20 pixels across), so x is the
column, y the row and the table is on the PNG's grid without a scale.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
