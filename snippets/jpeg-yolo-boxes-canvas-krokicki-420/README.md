# jpeg-yolo-boxes-canvas-krokicki-420

Reads a set of 8-bit JPEG images **of differing height and width** as one array, one image per z plane on a
canvas (`z` is kept for a single image too), or the **YOLO box tables** that belong to them as a label array on
the same planes. The images may be in one zip and the tables in another.

It was written for `zenodo-11126431-pollen-traps-yolo-detection`: 4,098 grey fields of view in `IMAGES.zip` and
seven folders of labelImg tables in `ANNOTATIONS.zip`. It reads sets like those of `jpeg-yolo-boxes-2` (image
urls, table urls, pairing by file name stem; snippets share no code), and three things that snippet refuses:

1. **The images differ in size.** An array has one shape, so every plane is `params.canvas` (height, width).
   **This adds pixels the files do not hold**: an image's pixels lie unchanged at the top left of its plane and
   the rest of the plane is 0. Nothing is cropped or resampled.
2. **An image without a table** is an all-background plane when the binding says `images_without_table:
   background`. labelImg and YOLO write no file for an image without boxes.
3. **`classes.txt`** in the tables' folder (labelImg's class names, one per line, the first is class id 0) is
   read as the class list, never as a table, and the binding's `classes` must be its names.

The array is either

- **images**: 8-bit JPEGs (`imagecodecs`, libjpeg) of one component (`zyx`) or three (`zcyx`, c = R, G, B), all
  of one kind, `uint8`, as stored; or
- **box tables**: one text file per image, one row per box, `class x_center y_center width height`, the class
  an integer id from 0 and the four numbers fractions of the width and height of **the image with the same
  file name stem** (`ANNOTATIONS/all_5taxa/<stem>.txt` -> `IMAGES/<stem>.jpg`, any folder, any zip), filled on
  that image's pixels (`zyx`, `uint16`).

## URLs

A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob over an
HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`), expanded with `io.expand`. A url
whose file name is `classes.txt` is a class list, any other whose file name ends in `.txt` is a box table, and
every other url is an image.

- **Raw:** the image urls. z is binding order, and name order within a glob.
- **Labels:** *the image urls of the raw, in the raw's order*, and the urls of the tables of **one** folder (one
  annotation scheme), anywhere in the list. z follows the images, never the tables: plane k is the table of
  image k, found by stem. Open fails when a table has no image, when two images share a stem, and when two
  tables do; that error lists the folders the tables are in with the number of tables in each, to choose from.

## Params

None of them needs `harness describe`: the errors of `harness smoke` say what the files offer.

- **`canvas: [height, width]`** (every array; give a label array the canvas of its raw). At least the largest
  height and the largest width among the array's images. Bind the raw without it and the error states the
  first image's size (`The first of the 4098 images, ...MAU1_2020A_zone11_1.jpg, is 2032 x 2030 (height x
  width)`). The sizes are in the JPEG frame headers only and a header is read when its plane is, because where
  the images are deflated zip members a header costs its whole file: an image larger than the canvas raises at
  `read`, naming the file and its size, so a canvas that is too small is found by the first plane that does
  not fit, never by a cropped image. For the largest size, read the frame headers of all images once (below:
  how it was done here), or take the camera's frame size from the dataset's description. Keep it tight: a crop
  drawn beyond an image is the 0 fill.
- **`boxes`** (label arrays, required): `instance` fills each box with its 1-based number among the rows of its
  table (blank lines are not counted; ids restart in every plane), `semantic` with its class id + 1. Bind the
  tables without it and the error says which `classes.txt` names their classes and what the names are.
- **`classes`** (required with `boxes: semantic`, refused with `instance`): the class names in class id order,
  the first is id 0; a semantic id is the class id + 1, the name's position from 1. Where the tables' folder
  holds a `classes.txt` the list **must be its names, as written and in its order**: bind `boxes: semantic`
  without `classes` and the error ends `set params.classes to ['lycopodium', 'pinaceae', ...]`; a list that
  differs raises and shows the file's. Without such a file the names are taken on the binding's word (the
  dataset's description). A row whose class id has no name raises at `read`, in both modes when there is a
  `classes.txt`.
- **`images_without_table: background`** (label arrays): an image with no table among the urls is an
  all-background plane. Without it such images raise at open, counted and listed (`608 of the 4098 images have
  no .txt box table of the same file name stem among the 3490 tables, e.g. [...]`): only the dataset's
  description says whether an image without a table was looked at and has no box. Set although every image has
  a table, it raises too, so a binding carries it only where it changes something.

## The class list

- `classes.txt` is found when it is one of the urls (a glob `<folder>/*.txt` matches it) and, for tables that
  are zip members, also when the urls leave it out (`<folder>/*_*.txt`): the zip's listing is looked at for
  `classes.txt` in each folder that holds a table. Beside tables at plain urls it is read only as one of the
  urls.
- One name per line, blank lines left out, UTF-8 (a BOM is read). Names that repeat, or a file without a name,
  raise. Tables in folders whose `classes.txt` differ raise: bind one folder per label array.
- A `classes.txt` among the urls in a folder that holds no table raises.

## Boxes on pixels

- A box's edges are `(centre -+ size / 2) * image size`, of **its own image's** width and height (read from
  that image's frame header), moved to the **nearest pixel boundary** (halfway goes up). labelImg writes
  pixel rectangles as fractions with six decimals, so this gives the rectangle back: in the example the
  edges lie within 0.002 px of a pixel boundary but for a handful of boxes.
- Background is 0, also on the canvas beyond the image. Where boxes overlap the smaller one is on top (of two
  with one area, the later row).
- A box that leaves its image after that rounding (an edge half a pixel or more outside), or that keeps no
  pixel, raises, naming table, box and pixels: its fractions may be of another grid. A row that is not five
  fields (a YOLO polygon row has more), a class that is not a whole number or a number that is not finite
  raises, naming file and line.
- A table without rows is an all-background plane, like an image without a table.
- An image with an Exif orientation of 2..8 (stored turned) raises when its table has boxes: a table does not
  say which picture its fractions are of (`jpeg-yolo-boxes-2` has a param for that, for images of one size).
  Images are returned as stored.

## Access and cost

`access` is `plane`: one file is one plane. A stored member or Range-capable URL is read through `io.open`; a
deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (one request).

- `open_array` reads the listings; for a raw the first image (its frame header says grey or colour, nothing is
  decoded); for labels the `classes.txt`. No table is read at open: its rows are checked when its plane is.
- A raw plane costs its image. A label plane costs its table and its image (for the size; `io` keeps the file,
  so the raw plane of the same crop costs no more). A label plane **without boxes** (no table, or no rows)
  reads no image.
- The last plane made is kept, so the regions a crop reads from one plane decode it once.
- **dtype** `uint8` for images, `uint16` for boxes. **Voxel size** `None`: a JPEG's density is a print size.

## Known limits

- The canvas is not measured by the snippet (see `canvas`). An image that does not fit, or that has another
  number of components than the first, raises at `read`, naming the file.
- A table's rows are checked at `read`, not at open.
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- JPEG only: 8-bit, 1 or 3 components; no CMYK, no 12-bit. No PNG, no TIFF.
- A box must lie on its image (within half a pixel); there is no param to cut an overhanging box.
- **The labels are boxes, not masks**: where a box was drawn, not the grain's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision.
- Tested on real data on deflated zip members, grey JPEGs without Exif, and tables with a `classes.txt`.
  Stored members, plain urls, RGB JPEGs, tables without a `classes.txt`, the Exif refusal and the other
  refusals were exercised on synthetic files over a local range server.

## Example

`examples/zenodo-11126431-pollen-traps-yolo-detection.yaml`: the 4,098 fields of view of `IMAGES.zip`
(5.6 GB, every member deflated) as one raw on a 2048 x 2048 canvas, and the `all_5taxa` tables of
`ANNOTATIONS.zip` (4.3 MB) as one `boxes: semantic` label of 8 classes.

What was found in the files:

- **Images.** The frame header of every one of the 4,098 members was read (a range read of each member's
  first 6 kB, inflated; about 26 MB in all and 80 minutes at the rate Zenodo allows, done once outside the
  snippet). All are baseline JPEGs of one component, 8 bit, without Exif. They come in **178 sizes**: 1830 to
  2048 pixels high and 1876 to 2048 wide, always even numbers, the most common 2044 x 2044 (286 images); 58
  have the 2042 x 2038 of the record's one sampled image, 3,899 are at least 2030 both ways and 21 are under
  2000 one way (the smallest, `MAU2_2021A_zone11_53.jpg`, 1830 x 1876). 118 are 2048 high and 139 are 2048
  wide (51 both), and none is larger: **canvas `[2048, 2048]`**, of which an image leaves a strip of 0 to 218
  rows and 0 to 172 columns as fill.
- **Tables.** `ANNOTATIONS.zip` has seven folders, each with a `classes.txt`: `all_5taxa` (3,490 tables,
  12,531 rows, 8 classes) and `all_0taxon` (the same boxes, 3 classes: lycopodium, pollen, edge), and
  `1taxon_buxus`, `_oleaceae`, `_pinaceae`, `_poaceae`, `_quercus` (941 to 1,774 tables, 2 classes each:
  lycopodium and the taxon). Every table has an image, no table is empty, every row has five fields.
  **608 images have no table** in `all_5taxa` (and `all_0taxon`); the deposit's README: "An absence of text
  file for an image indicates that no bounding-box was annotated".
- **Classes** of `all_5taxa/classes.txt`, ids 0 to 7: lycopodium (919 rows), pinaceae (581), buxus (712),
  quercus (1,731), poaceae (466), oleaceae (1,859), pollen_other (4,615), edge (1,648).
- **Boxes.** Every table of all seven folders (13,571 tables, 35,006 rows) was painted with the snippet's own
  functions on its image's size from the survey, in both modes: none raises, and every box keeps pixels of its
  own. The fractions reach at most 0.0000005 past 0 or 1 (0.001 px), which the rounding puts on the image
  edge. Of the 50,124 edges of `all_5taxa`, all but 34 lie within 0.01 px of a pixel boundary (99% within
  0.0014 px; the furthest 0.45 px).

`harness smoke` passes (raw and label `[4098, 2048, 2048]`; one warning, the label's `uint16` against the
record's `float32` for a boxes table). The planes of `MAU2_2020A_zone1_50` (2040 x 2040, one box of class 0),
`MAU2_2020A_zone1_51` (2028 x 2030, **no table**, read after the former: all background, and no byte fetched for
it) and `MAU2_2020A_zone1_58` (2042 x 2038, two boxes, classes 4 and 0, semantic ids 5 and 1) were read through
the snippet and compared with a separate reading of the same files (the image decoded with
`imagecodecs.jpeg_decode` and laid on a zero canvas, the boxes painted from the table's numbers): equal, whole
planes and 256 x 256 regions. Drawn on the image, the two boxes of `_58` frame a Lycopodium spore (class 0)
and a round one-pored grain (class 4, poaceae), and the fill is the strip right of and below the image.
`harness crop --n 4` made four crops (all from one plane); in the preview looked at, the box's edge runs along
its grain.
The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
