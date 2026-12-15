# jpeg-yolo-boxes-optional-tables-canvas-i443

Reads a set of JPEG images as one array, one image per z plane (`z` is kept for a single image too), or the
**YOLO box tables** that belong to them as a label array on the same planes, for a set (issue 443) that

1. keeps the images in one zip and the tables in another, paired by file name stem
   (`IMAGES.zip::IMAGES/<stem>.jpg` with `ANNOTATIONS.zip::ANNOTATIONS/<scheme>/<stem>.txt`);
2. **leaves out the table of an image without objects** (`images_without_table`);
3. has **images of differing height and width** under names that do not tell them apart (`canvas`).

`jpeg-yolo-boxes-optional-tables-i564` reads the first two and raises on the third at `read`;
`jpeg-yolo-boxes-canvas-i457` reads the third and raises on the second. This snippet reads all three, and says
which shapes a set has.

The array is either

- **images**: 8-bit JPEG (`imagecodecs`, libjpeg), grey (`zyx`) or three components kept as `c` (`zcyx`, c =
  R, G, B), `uint8`; or
- **box tables**: one text file per image, one row per box, `class x_center y_center width height`, the class an
  integer id from 0 and the four numbers fractions of the image's width and height (the YOLO detection format).
  Each table is rasterised (`zyx`, `uint16`) on the grid of **the image with the same file name stem** (any
  folder, any zip, any extension), whose header is read for it. An empty table is an all-background plane, and
  so is an image without a table.

## What it reads

- **URLs.** A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob
  over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`), expanded with
  `io.expand`. A url whose file name ends in `.txt` is a box table; every other url is an image.
  - **Raw:** the image urls. z is binding order, and name order within a glob.
  - **Labels:** *the image urls of the raw, in the raw's order*, and the urls of the tables (anywhere in the
    list). z follows the images, never the tables: plane k is the table of image k, found by stem, or
    background when image k has none.
  - Open fails when a table has no image, when two tables or two images share a stem (a label array takes the
    tables of one folder: one annotation scheme), and when the number of images without a table is not
    `images_without_table`.
  - A **class list** among the table urls (`classes.txt`, `classes.names`, `obj.names`, `data.yaml`,
    `dataset.yaml`; LabelImg writes `classes.txt` beside its tables) is not a table and is passed over, unless
    an image has its stem. Any other `.txt` without an image raises.
- **One array, one shape: `canvas`.** With `canvas: [Y, X]` every plane has that shape; each image sits
  unchanged at the top left of its plane (row 0, column 0) and the rest is 0, in the images and in the boxes.
  The box fractions are always of the image's own height and width, never of the canvas. **The fill is pixels
  the files do not hold**: a crop at the bottom or right border of a plane can show a black band, and the fill
  is the plane beyond an image, not background that someone annotated. The open error below says how much of
  the array it is.
- **Without `canvas`, open reads every image's header** (nothing is decoded) and the images must have one
  shape. Where they differ it raises with what the files offer: the shapes with their image counts and first
  file, the most frequent first (at most 12, then the number of shapes and the range of Y and X), the smallest
  canvas that holds them all and the share of the array that would be fill:
  `the 4098 images have 178 different shapes [Y, X] and an array has one: [2044, 2044] has 286 (the first is
  MAU1_2020A_zone11_12.jpg); ... (178 shapes in all, Y 1830..2048 and X 1876..2048). Set params.canvas to
  [2048, 2048], the smallest canvas that holds them all ... (0.8% of the array would be that fill)`.

## Params, and how each is chosen

None needs `harness describe`: the snippet's own errors say what the files offer.

- **`canvas`**: leave it out first; the open error above names it. Give the raw and its labels the same one.
  A set with a few shapes whose names tell them apart can instead be bound as one array per shape, each with
  its own glob and no `canvas`. Reading every header costs one request and up to 1 MiB per image (see
  *Access*), so on a large set take the canvas once and keep it in the binding: with `canvas`, open reads no
  header but the first image's, and an image larger than the canvas raises when its plane is read, with the
  canvas that would hold it.
- **`count`**: the number of images the array must have; open fails on another number and says how many the
  urls name. Give raw and labels the same.
- **`images_without_table`** (label arrays): leave it out first. Open then raises
  `N of the M image(s) have no .txt box table of the same stem among the urls, e.g. [...] ... Set it to N when
  this set leaves out the table of an image without objects`. Set it to that N **when the set's documentation
  says an image without objects has no table**; if every image should have one, the listed images are missing
  files and the binding is not the remedy. The number is checked at every open.
- **`boxes`** and **`classes`** (required for a label array, refused for a raw):
  - `classes`: the class names in class id order, the first is id 0. The tables hold ids only. When the param
    is missing and the tables are zip members, the error quotes the start of every file in the tables' folder
    or a folder above it that is named like a class list, e.g.
    `ANNOTATIONS/all_5taxa/classes.txt: ['lycopodium', 'pinaceae', ...]`. A row whose id is past the list
    raises at read.
  - `boxes: instance`: each box is filled with its 1-based row number in its table; ids restart in every
    plane. `boxes: semantic`: each box is filled with class id + 1 (its position in `classes`, from 1).
- **`overhang`** (label arrays, default 0): how many pixels a box may reach beyond the edge of its image,
  measured on the pixel-boundary edges below; such a box is clipped to the image. A box further out raises at
  read, naming the box, its pixels and how far it is over; so does a box with no width or height or with
  nothing left inside the image. Set it to the largest overhang the errors report, not higher: boxes far
  outside mean the fractions are of another grid.

## Boxes

- Background is 0. A box covers every pixel it touches: its edges `(centre ± size/2) * image size` are moved
  outwards to pixel boundaries.
- **Rounding.** Each number is taken as rounded to the decimals it is written with (a number with more than 12
  decimals is a double written in full, exact), and an edge within that rounding of a pixel boundary is on the
  boundary: at most 0.005 px, however coarse the rounding. A table writer that keeps 6 significant digits puts
  the edge of a box drawn on whole pixels up to 0.002 px beside its boundary on a 2048 px image; without the
  rule such a box would gain a pixel row or column, or reach 1 px past the image and raise. Only edges that
  close to a boundary are affected; a box drawn between pixel boundaries still covers every pixel it touches.
- Boxes are painted largest first (by the area inside the image), so where two overlap the smaller one is on
  top (file order breaks ties).
- A row that is not five fields (a YOLO polygon row has more), a class that is not a whole number, or a number
  that is not finite raises, naming file and line.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).

## Access, dtype, voxel size

- **Access** `plane`: one file is one plane (all of its `c`). An image or a table is taken whole with
  `io.fetch`: one request of the file's own length, a zip member's CRC checked by the harness, deflated members
  included. `io` keeps what it fetched, so the label plane and the raw plane of one image cost the image once.
  The last plane made is kept, so the three `c` planes of a colour image decode once.
- **Open** reads the listings (the zips' directories, through `io.expand`) and, for a label array, the first
  table. With `canvas` a raw also reads its first image (it says grey or colour). Without `canvas` every
  image's header is read instead, by range: a zip is opened once with `io.open` and `zipfile` reads the start
  of each member through it, inflating no more of a deflated member than the header takes (4 KiB, more only
  while the header goes on); a plain url is opened by range. `io` reads in 1 MiB blocks, so that is one block
  and one request per image, less where images share a block. Where ranges will not do (`NeedsFetch`) the
  image is fetched whole.
- **Read.** A raw plane is its image. A label plane is its table and its image's header (the image is fetched
  for it unless open read the header). **A label plane of an image without a table reads nothing**: it is zeros
  of the plane shape.
- **dtype** `uint8` for images, `uint16` for boxes. **Voxel size** `None` (a JPEG's density is a print size).

## Known limits

- `canvas` adds fill at the bottom and right of every image smaller than it. It is not chosen per image and
  nothing is cropped or scaled. With `canvas`, shapes are checked at `read`: an image larger than the canvas
  raises there, a smaller one is placed.
- Without `canvas`, open costs a request per image. On a host that limits requests and a set of thousands of
  images that is slow, and it reads up to 1 MiB per image against the job's byte cap; this was not run over the
  network for the example set (4098 images, see below).
- Formats, tables beyond the first, class ids and boxes that leave the image are checked at `read`, not at
  open.
- `images_without_table` is a number, not a list: open cannot tell an image whose table was never written from
  one whose table was lost if another table appeared in the same change.
- A label array needs at least one table among its urls, and the tables of one folder only.
- An image with an Exif orientation of 2..8 whose table has boxes raises: the table does not say whether its
  fractions are of the stored or of the displayed picture (`jpeg-yolo-boxes-optional-tables-i564` has a param
  for that). Images are always returned as stored.
- The class-name files are quoted for zip members only.
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- JPEG only: 8-bit, 1 or 3 components; no CMYK, no 12-bit. A file that is not a JPEG raises with its first
  bytes.
- A clipped box is shown as its part inside the image, and overlapping boxes hide each other (smaller on top).
- Tested on real data on deflated zip members of grey baseline JPEGs without Exif, with `canvas` and without
  `overhang`. Stored members, plain urls, colour JPEGs, the open without `canvas` (one shape, and several), a
  header longer than the first read, `overhang`, the Exif refusal and the other errors were exercised on
  synthetic files over the harness's range server.

## Example

`examples/zenodo-11126431-pollen-traps-yolo-detection.yaml`: 4098 brightfield fields of view of pollen-trap
slides (`IMAGES.zip`, 5.6 GB, every member deflated) and LabelImg box tables in seven annotation schemes
(`ANNOTATIONS.zip`, one folder per scheme, each with a `classes.txt`). The binding takes the raw and the
`all_5taxa` scheme (8 classes) as a semantic and an instance label, on a canvas of 2048 x 2048.

While testing, both zips were downloaded once and every member looked at outside the snippet:

- all 4098 images are 8-bit one-component baseline JPEGs without an Exif block, in **178 shapes** from
  1830 x 1876 to 2048 x 2048 (Y x X; the most frequent, 2044 x 2044, has 286 images). The names
  (`<slide>_<year><A>_zone<n>_<fov>.jpg`) do not tell the shapes apart, so one array per shape is not a
  binding. The canvas that holds them all is [2048, 2048], of which 0.8% is fill;
- `all_5taxa` has 3490 tables and a `classes.txt`; 608 images have no table, no table lacks an image, no table
  is empty. The 12,531 rows have five fields and class ids 0..7. The other schemes: `all_0taxon` 3490 tables,
  `1taxon_buxus` 1068, `1taxon_oleaceae` 1774, `1taxon_pinaceae` 1120, `1taxon_poaceae` 941, `1taxon_quercus`
  1688;
- the tables are written with at most 6 significant digits (1 to 8 decimals, mixed within most tables), and
  the boxes were drawn on whole pixels of each image's own height and width: 50,090 of the 50,124 box edges
  lie within 0.002 px of a pixel boundary of their image. 925 boxes reach up to 0.001 px beyond their image's
  edge, which the rounding rule puts on it; no box leaves its image, so the binding has no `overhang`;
- every plane of the raw, read through the snippet, equals `imagecodecs.jpeg_decode` of its member at the top
  left and is 0 beyond it; every plane of both label arrays equals a separate painting of its table in exact
  rational arithmetic, and is zeros where the image has no table (4098 planes each). Every one of the 12,531
  boxes keeps pixels of its own;
- the issue's two images in its order: `MAU2_2020A_zone1_58.jpg` (2042 x 2038; two boxes, classes 4 and 0:
  semantic ids 5 and 1, instance ids 1 and 2, 194,331 px) and then `MAU1_2020A_zone11_1.jpg` (2032 x 2030, no
  table: an all-zero plane). Drawn over the first, the two boxes frame a round grain and a spiny Lycopodium
  spore;
- over the network, `harness smoke` passes (raw `[4098, 2048, 2048]` uint8, both labels on the same planes,
  uint16; 3.9 MB fetched: its patch is plane 0, the image without a table), and `harness crop --n 4` made 4
  crops of a plane with a table (6.5 MB fetched), two of them placed on a box; `harness verify` found nothing
  but the licence that the issue's record block does not carry.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
