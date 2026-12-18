# png-yolo-boxes-http-dirs-i793

Reads a YOLO **detection** set that an HTTP server holds one file each, the images in one directory and their
box tables in another (`<run>/images/<stem>.png` with `<run>/labels/<stem>.txt`). One array is either

- **the images** (urls that name PNG files only): one 8-bit PNG per z plane, decoded with `imagecodecs`; a
  grey PNG has no c axis (`zyx`), an RGB PNG's samples are c (`zcyx`, c = R, G, B); `uint8`; or
- **their box tables** (urls that also name `.txt` files, and `boxes: instance | semantic`): for each of the
  same images, the rows of its table `class x_center y_center width height` (fractions of the image's width
  and height, separated by spaces or tabs) painted on that image's grid (`zyx`, `uint16`, 0 = background).

Written for the two things the catalog's other PNG-capable HTTP YOLO readers ask of a binding that this kind
of set cannot give:

- **No class names are needed.** The tables hold class ids only. `boxes: instance` fills each box with its
  row number and takes no `classes`; `jpeg-yolo-boxes-optional-tables-i564` requires the names in both modes.
  (`yolo-txt-boxes-image-url` takes ids but reads JPEG headers only.)
- **A box that reaches past its image is clipped to it, however far**, with no number to declare. Where every
  table is a request of its own, the largest overhang of an array cannot be measured at open, and
  `jpeg-yolo-boxes-optional-tables-i564`'s `overhang` can then only be found one refused box at a time. What
  keeps a table on another grid from being clipped unseen is that every box's centre must lie on the image.

## Params and how each is chosen

- **URLs.** A raw's urls name its images: a glob over an HTTP directory index, `<dir url>/::<glob>`
  (`.../<run>/images/::*.png`; `fnmatch` syntax, the matches sorted by name), or plain urls, in binding
  order. A label array's urls are **its raw's image urls, in the raw's order, plus the urls of the box
  tables** (`.../<run>/labels/::*.txt`): z follows the images, so plane k of the labels is the table of image
  k of the raw. A url whose file name ends `.txt` is a table, every other url an image. A table belongs to
  the image with the same file name stem (`img_00216.txt` to `img_00216.png`), whatever the two folders are
  called, so a set that keeps two kinds of table per image (`labels/` and `yogo_labels/`) is bound by naming
  the folder wanted in the tables' glob. Which folders a run has is what `harness list <run url>/` prints.
- **`boxes`** (required for a label array, refused without tables): `instance` fills each box with its
  1-based row number in its table (ids restart in every plane); `semantic` fills it with its class id + 1.
  Urls with tables and no `boxes` raise and say the two choices.
- **`classes`** (with `boxes: semantic` only, and required for it): the class names in class id order, the
  first is id 0. The names come from the record or its paper; the snippet does not look for a file that
  states them. Bound without it, `boxes: semantic` raises with the class ids the array's tables hold and
  their box counts (`... hold the class ids 0 (6592 boxes), 1 (38 boxes), ...`; it reads every table of an
  array of up to 25, else 25 or fewer evenly spaced ones, and says which), so the list can be written once
  the names of those ids are known. A table with an id past the list raises when its plane is read, with the
  ids it holds. `classes` with `boxes: instance` is refused: nothing would use it.
- **`count`**: the number of images the urls must name (smoke's `shapes` gives it, and so does the error of
  a wrong count). Open fails on another number, so a changed listing is noticed instead of shifting z.

## How the boxes are painted

A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to pixel
boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are decimals), then clipped to
the image. Boxes are painted largest first, so where two overlap the smaller one is on top (file order breaks
ties). An empty table is an all-background plane.

## What is checked, and when

- **At open:** the listings are read and the urls split into images and tables. Every image has exactly one
  table of its stem and every table an image; an image without a table, a table without an image (a
  `classes.txt` that the tables' glob also matches), two tables or two images of one stem, and a file named
  twice all raise and name the files. The first image's PNG header (its first 33 bytes; nothing is decoded)
  gives the array's shape, and the first table is read and checked, so urls that name other kinds of file
  fail before any plane is read.
- **At read, for the plane asked for:** the plane's own image is held against the first, by its header (a
  label plane, which never decodes an image) or decoded (a raw plane); an image of another shape raises,
  naming both. For a label plane every row of the table is checked: five fields (a row with more is a polygon
  or an oriented box and raises), a whole class id, the centre in 0..1 and width and height in 0..1 (numbers
  above 1 are pixels, not fractions, and raise; so do NaN and a centre off the image), and a width and height
  that are not 0 (a box without area raises; no row is left out unsaid). Blank lines are not rows; a BOM and
  CRLF line ends are read.
- A box can reach past its image by at most half its own size, since its centre is on the image, and it always
  keeps at least one pixel there.
- **Requests.** Every file is fetched whole with `io.fetch` (a HEAD and a GET), once per dataset cache. Open
  costs the listings, the first image and, for a label, the first table. A raw plane costs its image; a label
  plane its table and its image, for the header alone: it is the file the raw plane of the same image reads,
  so a job that reads both (a crop, a stage) fetches it once. The last plane made is kept.
- **Access.** `plane`. **dtype.** `uint8` images, `uint16` labels. **Voxel size:** `None`; the tables carry
  none and a PNG's `pHYs` chunk is not read.

## Known limits

- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- **Clipping is not reported.** How many boxes reach past their image, and by how much, is in no error and no
  param; the example below gives the numbers for its run. A table whose boxes lie on another grid is noticed
  only where a centre leaves the image or a number is above 1.
- **A table is checked when its plane is read**, not at open (the first one excepted): a row this snippet
  refuses in table 150 is found when plane 150 is read.
- **One shape.** Every image of an array must have the first image's shape; one that differs raises at the
  read that meets it. Grey and RGB images cannot share a raw array.
- An image without a `.txt` raises; the YOLO habit of leaving out the table of an image without objects is not
  read as background (`jpeg-yolo-boxes-optional-tables-i564` counts such images).
- PNG only: 8-bit grey or 8-bit RGB. Palette, alpha and 16-bit PNGs raise, naming the kind. A PNG's `eXIf`
  orientation is not read: images and boxes are on the stored pixel grid.
- A table rounded to 6 decimals puts the edge of a box drawn on whole pixels up to 0.75e-6 of the image size
  beside its pixel boundary (0.0008 px on a 1032 px image), more than the 1e-6 px allowed here; such a box is
  painted a row or column larger (`jpeg-yolo-boxes-optional-tables-i564` has a rule for it). The example's
  tables carry 10 decimals, which move an edge by less than 1e-7 px.
- YOLO polygon (segmentation), oriented-box and pose rows and tables in pixels are not read. More than 65,535
  boxes in a table raise. Zip members are not this snippet's: every url is a plain http(s) file.
- Instance ids are row numbers per table: ids restart in every plane, and z is a stack of separate
  photographs, not a volume.

## Example

`examples/s-biad1623-remoscope-pf-blood-cells.yaml`: BioImage Archive S-BIAD1623 at ftp.ebi.ac.uk, Remoscope
brightfield frames of whole blood with *P. falciparum*, one run of the labelled clinical subset,
`clinical_pf/subsets_used_for_labelling/tororo_1/2023-02-13-013937_/` with `images/` (200 PNGs), `labels/`
(200 tables) and `yogo_labels/`. Bound as one `zyx` raw of 200 x 772 x 1032 `uint8` and one `boxes: instance`
label on the same planes.

Every table of the run was read while testing (200 tables, one per image, no stem unpaired):

- 6,945 rows, 13 to 64 a table, no empty table; every row has five fields, a centre on its image and a width
  and height above 0. The numbers carry 10 decimals (fewer where zeros were dropped; 23 are written with an
  exponent, centres such as `3.86252e-05` of boxes cut by the left edge).
- Class ids: 0 in 6,592 rows, 1 in 38, 2 in 45, 5 in 96, 6 in 174; ids 3 and 4 are in no row of this run.
  The names of the seven classes are in no file of the run and not in the record, so no semantic label is
  bound.
- 679 of the 6,945 boxes reach past their image, by 1 to 15 px (344 by 1 px, 75 by 10 px or more), all
  measured on edges moved outwards to pixel boundaries. The furthest are `img_10336.txt` row 27 and
  `img_13193.txt` row 33 (pixel edges x 1017..1047 of 1032). They are boxes of cells at the edge of the frame,
  and they are clipped to it.

Planes read through the snippet were compared with a separate reading of the same files:

- the issue's table, `labels/img_00216.txt` (z 0; 52 rows, class ids 0 and 6, 8 boxes past the edge by 1 to
  4 px), read after an ordinary plane (z 1, `img_00279.txt`: 49 rows, 6 boxes past the edge by up to 14 px):
  both planes equal the tables painted by a second implementation (boolean masks over pixel intervals instead
  of clipped slices). Row 8 of `img_00216.txt` has the edges x -0.26..36.87, y 735.49..771.15 and is painted
  x 0..37, y 735..772; row 21 has x 1002.29..1034.60, y 578.47..623.21 and is painted x 1002..1032,
  y 578..624. The plane holds the ids 1..52;
- the same two planes bound to `yogo_labels/` instead of `labels/` (the same boxes written as full floats)
  equal the second implementation as well;
- the raw planes z 0 and z 1 equal `imagecodecs.png_decode` of the fetched files (z 0: values 53..255, mean
  219.7, the record's numbers);
- all 200 tables of the run, and the first 67 of the next run (`2023-02-13-021919_`), through the snippet's
  row check and painter on a 772 x 1032 grid, `instance` and `semantic`: every row is accepted and every plane
  equals the second implementation. One of those 10,166 boxes keeps no pixel of its own under smaller boxes.

The boxes were looked at on the harness's overlays of four crops: each frames one cell, and the mean grey value
inside the boxes of z 0 is 140 against 231 outside (dark cells on a bright field). `harness describe --binding`
on the planes z 33, 100 and 166 finds 39, 36 and 29 ids, each of one component. `harness smoke` on the example
fetched 433,269 bytes (the two listings, the first image and its table); `harness crop --n 4` wrote four crops
with their label for 687,646 bytes, and `harness verify` passed them once the record carried a licence (the
Record block of the issue has none, and without it that is the one check that fails).

Not read on real data: the other labelled runs of `tororo_1` beyond those 67 tables (five runs and the rest
of the sixth; a survey of their tables was cut short, each request taking several seconds through the test
sandbox's proxy), the runs of `tororo_2` and of
`healthy_and_low_parasitemia_subsets_from_tororo1_and_tororo2`, which have `yogo_labels/` only (one run of
each was listed: as many tables as images), and RGB PNGs. RGB images, empty tables, tables with a BOM and
CRLF, plain urls in another order than the tables, the bounded survey of class ids and every refusal named
above were exercised on synthetic files over the harness's local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
