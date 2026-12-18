# jpeg-zip-csv-img-name-boxes-i1131

Reads **JPEG images of one size**, members of one zip, and the **boxes that a CSV table inside the same zip gives
for them, one row per box**, where the table and the zip do not cover each other. An array is either

- **the images** (`glob`, and `table` with `unlisted` where the table leaves images unnamed): one image per z
  plane, a colour JPEG's samples as the c axis; or
- **the boxes** (the same, and `boxes`): the rows of each image filled on that image's plane, with the box's
  number among its image's rows (`boxes: instance`) or with the id of its class (`boxes: semantic`).

It exists because no merged reader takes this table. `jpeg-zip-inner-csv-boxes-krokicki-93`, the closest, wants
the header `img,celltype,xmin,xmax,ymin,ymax` and raises on a row that names no image of the array;
`jpeg-zip-csv-box-rows-krokicki-29` wants the table as a second plain url with the header
`NAME,x1,y1,x2,y2,class`; `csv-filename-boxes-plane-files-i891` wants a `filename` column. Here the header is
`,img_name,class_id,xmin,xmax,ymin,ymax`, 1,652 of the table's 3,897 rows name images the zip does not hold,
and 73 images of the zip have no row.

## What it reads

- **URL.** Exactly one, plain (no `::`): the zip. Its directory is read with `io.list`; each member the snippet
  needs is taken whole with `io.fetch` (`<zip>::<member>`: one request, the member's header and data together,
  CRC-checked, kept in the dataset cache). On a server that gives no ranges the zip is staged whole instead and
  its members are read from that file.
- **`glob`** picks the images: an `fnmatch` pattern over member names (`*` also crosses `/`), every match one z
  plane, sorted by member name as strings (so the folders follow each other, and within one the numbers in the
  names are not in numeric order). With a table, two matches with one file name raise: the table names an
  image by its file name alone.
- **Images.** Baseline or progressive JPEG, three-sample `(Y, X, 3)` or grey `(Y, X)`, as
  `imagecodecs.jpeg_decode` returns it (YCbCr becomes RGB in libjpeg). The first image is fetched and decoded
  at open and its height, width and dtype are the array's. **Nothing is padded, cropped or resampled**: an
  image that decodes to another size raises at `read`, naming the file and both sizes.
- **`table`** is the member name of the CSV. UTF-8 (a BOM is dropped), comma-separated, parsed with Python's
  `csv`. The header must name `img_name`, `class_id`, `xmin`, `xmax`, `ymin`, `ymax`, each once, in any order;
  other columns are ignored (the example's first column is an unnamed row index) and cells are stripped of
  spaces. A header that does not fit raises with the table's columns and an example value of each. One row is
  one box:
  - `img_name` is the file name (no folder) of an image.
    - **A row whose file is not among the array's images is left out.** The table may list images that the zip
      lacks, or that the glob leaves to another array. A table none of whose rows names an image of the array
      raises, with examples of both names, so a table bound to the wrong images is noticed.
    - **An image that no row names** is what `unlisted` decides, below.
  - `xmin`, `xmax` are positions along the columns and `ymin`, `ymax` along the rows of the image, in pixels
    from 0 at the top left corner. They are **edges, not pixel indices**: they run from 0 to the width and the
    height inclusive (in the example an x edge is 640 in 2 rows and a y edge 480 in 4).
  - **The two values of a pair come in either order, and the snippet puts them in order** (a rectangle dragged
    leftwards or upwards). In the example 73 of the 2,245 rows on the zip's images have `xmin > xmax` (25) or
    `ymin > ymax` (68); drawn in order they lie on eggs like the others (see *Example*).
  - A box fills **every pixel it touches**: columns `floor(lower x)` to `ceil(upper x) - 1`, rows likewise.
    The example's values are all whole numbers.
  - **A box without area** (`xmin = xmax` or `ymin = ymax`) touches no pixel and fills none; it keeps its
    number. The example has none.
  - A value that is no finite number, or a box that reaches outside the image (below 0, beyond the first
    image's width or height), raises at open, naming the table line: nothing is clipped. The example has no
    such row. Only the rows on the array's images are checked.
- **`unlisted`** says what becomes of an image that the glob matches and no row names. The binding must say it
  where there are such images; without it open raises and lists them (the first 20) and their number.
  - `leave_out`: the image is no plane of the array. The planes are the images the table names, in member-name
    order. The image array then takes `table` and `unlisted` too (and no `boxes`), so that it has the planes
    of its box array.
  - `background`: the image stays, as a plane without a box.

  A table of boxes names nothing it has no box for, so an unnamed image is not thereby one without objects.
  In the example the unnamed images show eggs that nobody boxed (see *Example*), so they are left out.
- **`boxes`**: `instance` fills each box with its 1-based number among the rows of its image, in table order
  (ids restart in every plane). `semantic` fills it with the 1-based position of its `class_id` in `classes`.
  Background is 0. Boxes are painted largest first, so where two overlap the smaller one is on top (of two
  boxes of one area, the later row).
- **`classes`** (with `boxes: semantic`): the table's `class_id` values in class id order. The cells are
  compared as text, and a number in the binding is read as its text (`0` and `'0'` are the same value). A
  value that a row on the array's images has and the list lacks raises, so no box is dropped unseen; a listed
  value without boxes is allowed.
- **Axes.** Images: `zcyx` (c = R, G, B) for colour, `zyx` for grey. Boxes: `zyx`. z is a stack of independent
  images in member-name order, not depth.
- **Access.** `plane`: an image is fetched and decoded whole whatever the region; the last plane built is
  kept, so the c planes of one image cost one decode. A box plane fetches and decodes nothing: the table is
  read at open.
- **dtype.** Images: what the decoder returns (`uint8`). Boxes: `uint16`. **Voxel size:** `None`: neither the
  table nor a JPEG gives one.

## Choosing params

Nothing here needs `harness describe`: what the zip offers is in the snippet's errors, which `harness smoke`
reports. `glob` is needed by every array but declared optional in `snippet.yaml`, because the loader refuses a
binding that lacks a required param before the snippet can answer it.

- `glob`: left out (or matching nothing), open fails with the zip's folders of `.jpg`/`.jpeg` members and
  their file counts, e.g. `'USB microscope/Hymenolepis diminuta/' (915 files)`.
- `table`: with `boxes` or `unlisted` but no `table` (or a name that is no member), the error lists the zip's
  `.csv` members. A table that is not of this kind (the example's `model_class.csv`, two cells a row and no
  header) fails on its header, which the error shows.
- `unlisted`: with a table that leaves images of the glob unnamed and no `unlisted`, the error lists them and
  says how many of the table's rows name files outside the array, with examples. Look at the listed images
  before choosing: `background` is right only where they show no object.
- `boxes`: both fills are of the same boxes; which a binding uses, or both as two labels, follows from the
  record. An unknown value raises with the two.
- `classes`: the record's class ids in the record's order. Left out, or lacking a value, the error lists the
  values of the rows on the array's images with their box counts, e.g.
  `'0' (863 boxes), '1' (866 boxes), '2' (99 boxes), '3' (417 boxes)`.

## Known limits

- The labels are boxes, not outlines: a box holds the egg and what lies beside it. Background 0 is "not
  boxed". Whether a binding may call the fill `instance` or `semantic` is a human's decision.
- The class is the table's `class_id`, read as it stands. The snippet does not look at the folder an image
  lies in, nor at a table of class names (`model_class.csv`); the names are the record's. See *Example* for
  where the two disagree.
- A row that names no image of the array is left out without a word (but for the error that asks for
  `unlisted`, which counts them). A file name spelled differently in the table and in the zip therefore shows
  up only on the other side, as an image without a row.
- A box that lies wholly under smaller boxes leaves no pixel (none in the example).
- Images of one size only; a glob over images of several sizes raises at the first read of another size. The
  size and dtype of an image are checked when it is read (the first at open); a box array never reads its
  images beyond the first, so a box row of an image of another size is found only by the image array.
- The header names are fixed, the delimiter is a comma. Other box tables (corners as `x1,y1,x2,y2`, centre
  and size, fractions of the image) are not read. The table is a member of the zip, not a second url.
- JPEG is lossy. CMYK JPEGs are refused. No nested zips, no member globs in the url.
- Grey images, deflated members, a server without Range, fractional edges, a box without area and the errors
  were exercised on synthetic zips over a local server only; the example's members are all stored.

## Example

`examples/zenodo-10437395-chula-low-cost-parasitic-eggs.yaml`: *Low-Cost Microscopic Images for Parasitic Egg
Detection* (Chulalongkorn University), one zip of 94 MB on Zenodo with 2,287 colour JPEGs of 640x480 from a USB
microscope in four class folders, `USB microscope/model_label.csv` (3,897 rows) and `model_class.csv`. Bound
are the 2,214 images that the table names, as one raw `zcyx` (2214, 3, 480, 640) `uint8`, and their boxes by
class as one label `zyx` (2214, 480, 640): 1 = Ascaris lumbricoides (`class_id` 0), 2 = Hymenolepis diminuta
(1), 3 = large egg, Fasciolopsis buski (2), 4 = Taenia spp. (3).

What the files hold, measured on the whole zip while testing:

- All 2,287 JPEGs are baseline, 480x640x3 `uint8`; none has three equal samples. Their file names are unique
  across the four folders.
- **Rows without an image.** 2,245 rows name 2,214 images of the zip (863 of class 0, 866 of 1, 99 of 2, 417 of
  3; one box on 2,184 images, two on 29, three on 1). The other 1,652 rows name 1,616 files that are not in
  the zip, in any case or with any ending (867 of class 2, 624 of 3, 159 of 0, 2 of 1): the zip holds a part
  of the images that were annotated. They are left out.
- **Images without a row: 73**, and they are not empty fields. 67 of them are pixel for pixel the same picture
  as another member (`Hd26.jpg` and `Hd26(1).jpg`; the zip has 405 such groups of copies), and for 59 the copy
  has a box. Of the six others one is a calibration target (`calibrate2.jpg`) and `AL32_8.jpg` shows an egg
  without a box; so does `Hd31_2.jpg` among the copies. As planes without a box they would say "no egg" of
  pictures that show one, so the example binds `unlisted: leave_out`. This differs from the issue's reading
  (all-background planes), which was written before the images were looked at; `unlisted: background` gives
  that reading, 2,287 planes of which 73 are 0.
- **Reversed pairs.** Five boxes with a reversed pair on Ascaris images and three on Hymenolepis and F. buski
  images were drawn in order on their pictures: each lies on an egg, as the boxes in the given order do. `x` is
  the column and `y` the row.
- **Class against folder.** 31 of the 2,245 rows have a `class_id` that is not their image's folder: 18 rows of
  class 0 on images in `Hymenolepis diminuta/`, 8 of class 3 and 5 of class 1 on images in
  `Ascaris lumbricoides/`. Copies were annotated apart: `Hd27_17.jpg` has class 1 and `Hd27_17(1).jpg`, the
  same picture with a box a few pixels off, class 0. The label carries the table's class; which is right is
  not decided here.
- `LI14_18.jpg` has two rows for one egg (one of them reversed), a few pixels apart.
- Copies of one picture are separate planes, next to each other in z (`Hd26(1).jpg` sorts before `Hd26.jpg`).

Tested: every label plane, `semantic` and `instance`, with `unlisted: leave_out` (2,214 planes) and
`background` (2,287 planes), read through the snippet from a byte-identical copy of the zip on a local range
server, equals a separate rasterisation of the table (for every pixel, the smallest box that touches it): no
difference, each of the 2,245 boxes has at least one pixel of its own, and the 73 unnamed planes are 0. About
40 image planes of each (the first, the last and others drawn at random) equal a separate decode of their
members. Against Zenodo itself: `harness smoke` passes (the shapes above, 0.9 MB fetched), `harness crop --n 4`
wrote four crops and `harness verify` passed them but for the licence, which the issue's copy of the record
does not carry. The two crops that hold a box (`AL22_12.jpg`, class 0, and `Tn8_12.jpg`, class 3) have it on
an egg, on the preview and on the colour picture; an image has one box as a rule, so a 256x256 crop often
holds none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
