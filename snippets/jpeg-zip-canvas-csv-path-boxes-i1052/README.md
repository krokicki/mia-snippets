# jpeg-zip-canvas-csv-path-boxes-i1052

Reads **JPEG images of differing height and width**, members of one zip, **on a canvas**, and the **boxes that a
CSV table inside the same zip gives for them, one row per box, the image named by a path of the authors'
machine**. An array is either

- **the images** (`glob`, `canvas`): one image per z plane, a colour JPEG's samples as the c axis; or
- **the boxes** (`glob`, `canvas`, `table` and `boxes`): the rows of each image filled on that image's plane, with
  the box's number among its image's boxes (`boxes: instance`) or with the id of its class (`boxes: semantic`).

It exists because the other box readers do not fit such a zip. `jpeg-zip-csv-box-rows-krokicki-29` has the canvas
but wants the table as a second plain url with the header `NAME,x1,y1,x2,y2,class`.
`jpeg-zip-inner-csv-boxes-krokicki-93` takes a table inside the zip, with the header
`img,celltype,xmin,xmax,ymin,ymax`, and tiles of one size. `png-zip-csv-path-boxes-krokicki-124` reads this row
(`path,x1,y1,x2,y2,class`, no header) but PNGs of one size, and pairs a row with the member whose name ends with
the row's path, folders included. Here the images are JPEGs of two sizes, one table has a header and the other
has none, and a row's path is an absolute Windows path (`C:/Users/Timothy/...`) of which only the file name is
found in the zip.

## What it reads

- **URL.** Exactly one, plain (no `::`): the zip. It is read by range (`ZipFile` over `io.open`) when the server
  allows it, otherwise staged whole with `io.fetch`. The snippet never lists the url through `io`, so a zip whose
  url ends in `/` (`https://osf.io/download/y29h7/`, which the harness lists as a directory) is read like any
  other. A url that is no zip raises and says so.
- **`glob`** picks the images: an `fnmatch` pattern over member names (`*` also crosses `/`), every match one z
  plane, sorted by member name as strings.
- **Images.** JPEG, told by the first two bytes, decoded with `imagecodecs.jpeg_decode` as stored: three samples
  (R, G, B as c) or one. The first image gives the kind (grey or colour) and the dtype of the array at open; an
  image of the other kind raises at `read`, naming the file.
- **`canvas`** `[height, width]` is the size of every plane. An image of `h x w` sits **unchanged** with its top
  left pixel at row `(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is 0. Nothing is
  cropped or resampled: an image larger than the canvas raises at `read` (the first at open), naming the file and
  its size.
- **`table`** is the CSV table, a member of the same zip: the annotation file of
  [keras-retinanet](https://github.com/fizyr/keras-retinanet). UTF-8 (a BOM is dropped),
  comma-separated, parsed with Python's `csv`; every line is six cells, **`path,x1,y1,x2,y2,class` by position**,
  stripped of spaces. Blank lines are passed over; a line of another length raises, naming the line.
  - **Header or none.** keras-retinanet's file has no header, and the first line is a box. A table may have one
    all the same: a first line whose second to fifth cells are `x1,y1,x2,y2` (any case; the example's is
    `image_path,x1,y1,x2,y2,class_name`) is the header and is passed over. A first line that is neither a box nor
    such a header raises: the cells are read by position, so a table of other columns
    (`img,celltype,xmin,xmax,ymin,ymax`) is not misread as this one.
  - `path` names an image the glob matches **by its file name alone**, the part after the last `/` or `\`: the
    row's `C:/Users/Timothy/Desktop/keras-retinanet/images/test/Subset_1_450x450_001.jpg` is the member
    `Intestinal Organoid Dataset/test/Subset_1_450x450_001.jpg`. The folders before it are where the image lay
    when the table was written and are not compared. So the glob must not match two members of one file name
    (that raises), and a row that names no image of the array raises at open, with examples: a table is bound with
    the glob of its own images.
  - `x1,y1,x2,y2` are the box's left, top, right and bottom **edges** in the image's own pixels, whole numbers
    (`150` or `150.0`), x along the columns and y along the rows from 0 at the top left corner: they run from 0
    to the width and the height inclusive (in the example `x2` reaches 450 and `y2` 450 on patches of 450x450,
    300 on those of 300x300). A box fills columns `x1` to `x2 - 1` and rows `y1` to `y2 - 1`, moved by the
    image's offset on the canvas.
  - **A row whose last five cells are empty** (`path,,,,,`, keras-retinanet's way of listing an image without an
    object) names its image and adds no box. The example has no such row.
  - A value that is no whole number, `x2 <= x1` or `y2 <= y1` raises at open, naming the table line. A box that
    reaches past its image's edge is filled where it lies on the image; one that lies wholly outside it raises at
    `read`, naming the line and the image's size. The example has neither.
- **`boxes`**: `instance` fills each box with its 1-based number among the boxes of its image, in table order
  (ids restart in every plane). `semantic` fills it with the 1-based position of its class (the sixth cell) in
  `classes`. Background is 0. Boxes are painted largest first, so where two overlap the smaller one is on top,
  and of two boxes of one area the later row.
- **`classes`** (with `boxes: semantic`): every class value of the table in class id order. A value the table
  uses that is not listed raises, so no box is dropped unseen; a listed value without boxes is allowed.
- **`unlisted`**: what becomes of an image that the glob matches and no row of the table names. `leave_out` takes
  it out of the array, so that the planes are the images the table names, in member-name order; an image array
  takes `table` and `unlisted: leave_out` (and no `boxes`) to have the same planes as its box array.
  `background` keeps it, as a plane without a box. **There is no default**: where the table leaves images of the
  glob unnamed and the binding does not say, open raises and lists them. An image named by a row without a box is
  listed and stays either way.
- **Axes.** Images: `zcyx` (c = R, G, B) for colour JPEGs, `zyx` for grey ones. Boxes: `zyx`. z is a stack of
  independent images in member-name order, not depth.
- **Access.** `plane`: a member is inflated whole and a JPEG decoded whole whatever the region; the last plane
  built is kept, so the c planes of one image cost one decode. A box plane needs its image's size to place the
  boxes: it reads the image's member and takes the size from the JPEG's frame header (SOFn, found by walking
  the segments from the start), **decoding nothing**; where the walk does not reach a frame header, the decoder
  is asked. A plane without a box reads nothing. The table is read once, at open.
- **dtype.** Images: `uint8`. Boxes: `uint16`. **Voxel size:** `None`: the table gives none, and a JPEG's JFIF
  density is a print size.

## Choosing params

Nothing here needs `harness describe`: what the zip offers is in the snippet's errors, which `harness smoke`
reports. `glob` and `canvas` are needed by every array but declared optional in `snippet.yaml`, because the
loader refuses a binding that lacks a required param before the snippet can answer it.

- `glob`: left out (or matching nothing), open fails with the zip's folders of `.jpg`/`.jpeg` members and their
  file counts, e.g. `'Intestinal Organoid Dataset/train/*.jpg' (1642 files), 'Intestinal Organoid
  Dataset/test/*.jpg' (112 files)`. One folder of images with its table is one array.
- `canvas`: left out, open fails with the sizes of the array's images and how many files have each, e.g. `the
  1642 images are (height x width) 300x300 (1191 files), 450x450 (451 files), so canvas: [450, 450] is the
  smallest that holds every image`. This reads every image's frame header, which takes the whole zip once
  (`io.fetch`); a record that states the sizes saves it. Give the smallest canvas, the same on the image array
  and its box array.
- `table`: with `boxes` (or `unlisted`) and no `table`, or with a name that is no member, the error lists the
  zip's `.csv` members. The table of a folder of images is the one whose rows name them: bound with another
  folder's glob, the error says how many rows name files outside it, with examples of both, and whether the
  table has a header line.
- `boxes`: both fills are of the same boxes; which a binding uses follows from the record. With one class, as in
  the example, `semantic` is the same as "inside a box".
- `classes`: the record's class ids in the record's order. Left out, or lacking a value, the error lists the
  table's values with their box counts, e.g. `'organoid' (1135 boxes)`.
- `unlisted`: open raises where it is needed and missing, with the number of unnamed images and the file names of
  the first 20. **Look at them before choosing.** A table of this format names an image without an object only by
  a row `path,,,,,`; an image with no row at all was simply not given to the training, and may show objects that
  nobody boxed. `background` is right only where something says the unnamed images show no object; otherwise
  `leave_out`. The raw and its label take the same `glob`, `table` and `unlisted`.

## Known limits

- The labels are boxes, not outlines: a box holds its object and what lies around it, and neighbouring boxes
  overlap (the smaller one is on top). In the example the boxes are drawn on the organoids that are in focus;
  blurred ones above or below the focal plane carry none, so background 0 is "not boxed", not "no organoid".
  Whether a binding may call the fill `instance` is a human's decision.
- The canvas pads: the planes of a smaller image have a border of 0 that is not image (75 pixels on every side
  of a 300x300 patch on a 450x450 canvas). The box array has 0 there too.
- A box array learns an image's size only when it reads that plane, so a box outside its image, or an image
  larger than the canvas, is found at `read`, not at open.
- The six cells and their order are fixed and the delimiter is a comma. Boxes as centre and size, or as
  fractions of the image, are not read. One table, a member of the zip: not a further url, not several tables.
- A row is paired by file name only, so one array cannot hold two images of one file name from two folders.
- One zip. No nested zips, no member globs in the url, no images of several zips in one array.
- Grey and three-sample 8-bit JPEGs only; a JPEG is decoded whole, so for images of many megapixels this is the
  wrong reader.
- Grey JPEGs, stored (not deflated) members, a server without Range, `boxes: semantic` with several classes,
  rows without a box, paths with backslashes, boxes past an image's edge, a JPEG whose frame header the walk
  does not reach, and every error but those quoted above were exercised on synthetic zips only (a local range
  server, through the loader).

## Example

`examples/osf-etz8r-orgaquant-intestinal-organoid-boxes.yaml`: the OrgaQuant training data (brightfield patches of
human intestinal organoids, Kassis et al. 2019), one zip of 82 MB on OSF (`https://osf.io/download/y29h7/`), all
members deflated.

| folder | images | sizes | table | rows | images named | most boxes on one image |
|---|---|---|---|---|---|---|
| `test/` | 112 | 450x450 | `test_labels.csv`, with header | 1,135 boxes | 112 | 28 |
| `train/` | 1,642 | 300x300 (1,191), 450x450 (451) | `train_labels.csv`, no header | 13,004 boxes | 1,630 | 39 |

The binding has one raw and one label per folder on a canvas of 450x450: `zcyx` (112, 3, 450, 450) and
(1630, 3, 450, 450) `uint8`, the labels `zyx` on the same planes, `boxes: instance`. Every JPEG has three samples;
in 1,690 of the 1,754 they are identical and in the other 64 they differ by at most 2, so the patches are grey
stored as RGB and are read as stored.

**The 12 train images without a row are left out, not read as background** (the issue took them for planes of
background). `train_labels.csv` names 1,630 of the 1,642 train images; the other 12 are
`Subset_2_300x300_161`, `Subset_2_450x450_070`, `Subset_3_300x300_192`, `Subset_3_450x450_015`,
`Subset_3_450x450_106`, `Subset_4_300x300_126`, `Subset_4_300x300_213`, `Subset_5_300x300_020`,
`Subset_5_300x300_136`, `Subset_5_300x300_149`, `Subset_5_300x300_156` and `Subset_5_300x300_166` (`.jpg`).
Looked at, they are not empty: `Subset_3_450x450_106` and `Subset_5_300x300_166` show sharp, ring-shaped
organoids of the kind the other images have boxes on, `Subset_3_450x450_015` two dark ones, and the rest small
round objects. They were not annotated, so `unlisted: leave_out` on the train raw and its label: 1,630 planes
(1,182 of 300x300 and 448 of 450x450).

While testing, in one process: every plane of the four arrays (1,742 images) was read through the snippet, by
the loader and the harness's `IO`, and compared with a separate reading of the zip. Each image plane equals the
member's decode set at `((450 - h) // 2, (450 - w) // 2)` on zeros; each label plane equals, at the same
offset, a painting made another way (for every pixel the box of the smallest area that covers it, the later row
among equals): no difference, and no box lies wholly under others. A region read of each plane equals the same
part of the whole plane, and so does a read over a stepped range of z. The frame header's size equals the
decoder's on all 1,742 files. All 14,139 boxes lie on their images (0 <= x1 < x2 <= width, likewise y). That x
is the column and y the row was checked on the pixels: in the harness's preview of a crop of a 300x300 train
patch the boxes sit tight around the in-focus organoids, 75 pixels in from the canvas's edge.

`harness smoke` passes (the four shapes above, 3.4 MB fetched); `harness crop --n 4` with three seeds and
`harness verify` pass but for `crop.json has no licence`, the issue's copy of the record carrying none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
