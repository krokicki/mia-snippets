# jpeg-zip-csv-box-rows-krokicki-29

Reads a set of JPEG images that **differ in height and width**, members of one zip, and the **boxes that one CSV
table gives for all of them, one row per box**. An array is either

- **the images** (one url: the zip): one image per z plane, a colour JPEG's samples as the c axis; or
- **the boxes** (two urls: the zip, then the table): the rows of each image filled on that image's plane, with
  the box's number among its image's rows (`boxes: instance`) or with the id of its class (`boxes: semantic`).

It exists because `jpeg-zip-canvas-glob` reads such images but no labels, and the table snippets
(`png-csv-boxes-table`, `csv-box-rows-tiff-grid`) expect one row per image with all its boxes in one cell, or a
single image. Here one snippet reads both, so the images and their boxes share one member order and one
placement.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane, the rest of the
plane is 0, and the image's boxes are moved by the same offset. See *What the fill means*.

- **URLs.** The first url is the zip, a plain url (no `::`). A box array has a second url, the CSV table, also
  plain. The zip is read by range when the server allows it (its directory at open, each image's bytes when
  `read` asks), otherwise staged whole with `io.fetch`; the table is read whole at open.
- **`glob`** picks the images inside the zip: an `fnmatch` pattern over member names (`*` also crosses `/`),
  every match one z plane, sorted by member name (as strings). The pattern is a param and not a `::<glob>` part
  of the url so that the url is the zip: the harness's `fetch` and `stage` fetch every binding url, and one zip
  is one download where a member glob would be one request per image. Anchor it at the image folder
  (`dataset_cytologia/*.jpg`): a bare `*.jpg` also matches macOS sidecars (`__MACOSX/._a.jpg`), which are not
  JPEGs and raise at read.
- **`canvas: [height, width]`**. The shape of every plane. An image of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. An image taller
  or wider than the canvas raises at `read`, naming the file and its size: nothing is ever cropped.
- **The table.** UTF-8 (a BOM is dropped), comma-separated, parsed with Python's `csv`. Its header must name
  the columns `NAME`, `x1`, `y1`, `x2`, `y2`, `class`, each once, in any order; other columns are ignored and
  cells are stripped of spaces. One row is one box:
  - `NAME` is the file name (no folder) of a member the glob matches. A row that names no image of the array
    raises at open, with examples; an image no row names is an all-background plane. Two matched members with
    one file name raise.
  - `x1`, `x2` are columns and `y1`, `y2` rows of the decoded image, whole numbers, from 0 at the top left; the
    box covers rows `y1` to `y2 - 1` and columns `x1` to `x2 - 1`. `x2 <= x1` or `y2 <= y1` raises, naming the
    table line.
  - **A box may reach past its image** (a cell cut by the frame; in the example 1,048 boxes do, by up to 319
    pixels, and 519 start at a negative `x1` or `y1`). Only the part on the image is filled: the fill around an
    image never holds a label. A box with no pixel on its image raises at `read`.
- **`boxes`**: `instance` fills each box with its 1-based number among the rows of its image, in table order
  (the rows of one image need not be adjacent; ids restart in every plane). `semantic` fills it with the
  1-based position of its `class` value in `classes`. Background is 0. Boxes are painted largest first, so
  where two overlap the smaller one is on top (of two boxes of one area, the later row).
- **`classes`** (with `boxes: semantic`): every value of the `class` column in class id order. A value the
  table uses that is not listed raises, so no box is dropped unseen; a listed value without rows is allowed.
- **Files.** Baseline or progressive JPEG, grey `(Y, X)` or three-sample `(Y, X, 3)` as
  `imagecodecs.jpeg_decode` returns it (YCbCr is converted to RGB by libjpeg). All images of one array have the
  first image's dtype and are all grey or all colour; one that differs raises at `read`. **An image's size
  comes from decoding it, never from a scan of its header**: the example's files (written by Intel IPP,
  comment `IPPBitmap`) carry bytes between their header segments, which libjpeg skips and a marker scan stops
  at (`harness describe` fails on them: "no frame header before the scan"). A box plane therefore decodes its
  image too, to learn where the image lies on the canvas; a plane without rows decodes nothing.
- **Axes.** Images: `zcyx` (c = R, G, B) for colour, `zyx` for grey. Boxes: `zyx`. `z` is there for one image
  too; it is a stack of independent images in member-name order, not depth.
- **Access.** `plane`: an image is decoded whole whatever the region. The last plane built is kept, so the c
  planes of one image cost one decode.
- **dtype.** Images: what the decoder returns (`uint8`). Boxes: `uint16`. **Voxel size:** `None`: the table
  has none and a JPEG's JFIF density is a print size.

## Choosing params

Nothing here needs `harness describe`: what the files offer is in the snippet's errors, which `harness smoke`
reports. `glob` and `canvas` are needed by every array but declared optional in `snippet.yaml`, because the
loader refuses a binding that lacks a required param before the snippet can answer it.

- `glob`: left out (or matching nothing), open fails with the zip's folders of JPEGs and their file counts,
  e.g. `'dataset_cytologia/*.jpg' (69168 files)`.
- `canvas`: left out, open fails with the largest height and the largest width among the matched images and
  the canvas that follows, e.g. `canvas: [608, 608]`. That measurement decodes every image, so it takes the
  whole zip (`io.fetch`: 1.4 GB for the example, two minutes to download and a minute and a half to decode
  when tested); do it once and put the result in the binding.
  The table's largest `x2`/`y2` are **not** a canvas: boxes reach past their images. A canvas that is too small
  cannot give a wrong plane, only an error at `read` naming the first image that does not fit.
- `boxes`: both fills are of the same boxes; which a binding uses, or both as two labels, follows from the
  record. Left out on a box array, the error names the two values.
- `classes`: the record's class ids in the record's order. Left out, or lacking a value, the error lists the
  table's values with their row counts.

## What the fill means

- The 0 around an image is not data, and cannot be told from data by its value; the image's extent follows
  from its height and width only. A box array is 0 there too.
- The harness draws crops anywhere on the canvas, so a crop shows an image, or a part of it, with black around
  it, and its intensity stretch includes the fill. A crop that holds no image pixel is constant and the
  harness's content filter drops it.
- The planes are independent images. z is the order of the member names, not depth.

## Known limits

- The fill, above. The canvas is as large as the largest image, and the glob is the only way to split a set:
  in the example 94% of the images are about 368x368 on a 608x608 canvas (60% of the array is fill), and
  the member names do not tell the sizes apart.
- The labels are boxes, not outlines: a box holds the cell and whatever lies beside it, and boxes of
  neighbouring cells overlap (the smaller one covers the larger there). Whether a binding may call that
  `instance` or `semantic` is a human's decision.
- A box that lies wholly under smaller boxes leaves no pixel (none in the example).
- The header names are fixed (`NAME`, `x1`, `y1`, `x2`, `y2`, `class`), the delimiter is a comma, corners are
  whole numbers. Other box tables (centre and size, fractions of the image, other headers) are not read.
- A row must name an image of the array, so a table that also covers images outside the glob is refused.
- The canvas, dtype and grey/colour agreement are checked at `read`, image by image (the first image of an
  image array at open). A box that misses its image is found at `read` as well.
- JPEG is lossy. CMYK JPEGs are refused. No nested zips, no member globs in the url.
- Read by range, an image costs the 1 MiB blocks it lies in; open costs the zip's directory (7.6 MB for the
  example's 69,170 entries) and, for boxes, the table.
- Grey images, a server without Range and the refusals were exercised on synthetic data only.

## Example

`examples/data-gouv-cytologia-leukocyte-boxes.yaml`: CytologIA (data.gouv.fr), `cytologia_images.zip` (1.4 GB,
69,168 RGB `uint8` JPEGs of stained blood smears, deflated members in `dataset_cytologia/`) and
`cytologia_labels.csv` (75,437 rows, one per leukocyte box, 23 classes; 1 to 11 boxes per image). Raw is
`zcyx` (69168, 3, 608, 608); the two labels are `zyx` (69168, 608, 608): the boxes by instance and by class
(id 1 = `B` ... 23 = `Thromb`, the record's order).

While testing, every image was decoded once: 92 distinct sizes from 293x295 to 608x608 (21,850 are 370x368,
4,195 are 608x608), hence canvas `[608, 608]`, not the 812 and 718 of the table's largest `y2` and `x2`. All
69,168 planes of the three arrays were then read through the snippet and compared with a separate reading of
the downloaded zip and table (the image at its centred place and 0 elsewhere; for the labels, every pixel on
the image holding the smallest box that covers it): no difference, 75,437 boxes, each with at least one pixel
of its own. That boxes are `x` = column, `y` = row with `x2`, `y2` exclusive was checked on the pixels (boxes
drawn on eight images, with up to 11 boxes, lie on the stained cells) and on the numbers (`x2` equals the image
width in 212 rows, `x1` is 0 in 374). `dataset_cytologia/faa8e525-0.jpg`, the file whose header a marker scan
cannot read, is plane 67750: 366x360 at rows 121 to 486 and columns 124 to 483, its one box (`PNN`, x 115..249,
y 115..255) at rows 236 to 375 and columns 239 to 372.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
