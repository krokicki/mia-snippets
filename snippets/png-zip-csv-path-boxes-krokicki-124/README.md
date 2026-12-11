# png-zip-csv-path-boxes-krokicki-124

Reads **PNG images of one size**, members of one zip, and the **boxes that headerless CSV tables inside the same
zip give for them, one row per box, the image named by its path**. An array is either

- **the images** (`glob`): one image per z plane, an RGB PNG's samples as the c axis; or
- **the boxes** (`glob`, `tables` and `boxes`): the rows of each image filled on that image's plane, with the
  box's number among its image's boxes (`boxes: instance`) or with the id of its class (`boxes: semantic`).

It exists because the other box readers do not fit such a zip: `jpeg-zip-csv-box-rows-krokicki-29` wants the
table as a second plain url with a header `NAME,x1,y1,x2,y2,class` and decodes JPEG only;
`jpeg-zip-inner-csv-boxes-krokicki-93` takes one table inside the zip, with the header
`img,celltype,xmin,xmax,ymin,ymax` and a bare file name, and JPEG tiles; `png-csv-boxes-table` wants a headed
table at a plain url. Here the images are PNG, the tables have no header, a row names its image with folders,
the rows of one folder of images are spread over three tables (train, val, test), and some rows name an image
and give no box.

## What it reads

- **URL.** Exactly one, plain (no `::`): the zip. It is read by range (`ZipFile` over `io.open`) when the server
  allows it, otherwise staged whole with `io.fetch`. A url that is no zip raises and says so.
- **`glob`** picks the images: an `fnmatch` pattern over member names (`*` also crosses `/`), every match one z
  plane, sorted by member name as strings.
- **Images.** PNG, told by the first bytes, of colour type 2 (RGB) or 0 (grey) with 8 or 16 bits a sample. A
  palette, an alpha sample or another bit depth raises, naming the colour type. The header of the first image
  (its first 26 bytes, nothing decoded) gives the height, width, samples and dtype of the array at open.
  **Nothing is padded, cropped or resampled**: an image whose header says another size or kind raises at `read`,
  naming the file and both.
- **`tables`** are the CSV tables, members of the same zip: a list of member names or `fnmatch` patterns over the
  member names (a single string is one entry). Rows are read in the order of the list, the tables of one
  pattern sorted by name. UTF-8 (a BOM is dropped), comma-separated, parsed with Python's `csv`, **no header**:
  every line is a row of six cells, `path,x1,y1,x2,y2,class`, stripped of spaces. Blank lines are passed over
  (the example's `hmc/val_nuclei.csv` has one, line 355). A row of another length raises, naming the line.
  - `path` names an image the glob matches **by the end of its member name, whole folders**: the row's
    `datasets/nuclei/hmc/59B_x41274_y45680.png` is the member
    `HAPPYData/datasets/nuclei/hmc/59B_x41274_y45680.png` (the tables are written relative to the folder that
    the zip has as its root). The whole member name and the bare file name are such ends too. A path that is the
    end of two matched members' names raises. A row that names no image of the array raises at open, with
    examples, so tables are bound with the glob of their own images.
  - `x1,y1,x2,y2` are the box's left, top, right and bottom **edges** in the image's pixels, x along the columns
    and y along the rows from 0 at the top left corner: they run from 0 to the width and the height inclusive
    (in the example `x2` reaches 1600 and `y2` 1200, on patches of 1600x1200). A box fills every pixel it
    touches: columns `floor(x1)` to `ceil(x2) - 1`, rows likewise (the example's values are all whole, so
    columns `x1` to `x2 - 1`). A box without area (`x1 = x2` or `y1 = y2`) fills nothing and keeps its number.
  - **A row whose four edges are empty** (`datasets/nuclei/empty/9_x28427_y2781.png,,,,,`) names an image that
    has no box: it lists the image and adds nothing to its plane.
  - A value that is no finite number, only some of the four empty, `x1 > x2` or `y1 > y2`, or a box that
    reaches outside the first image's size raises at open, naming the table line: nothing is clipped or put in
    order, so a table bound to the wrong images is noticed. The example has no such row.
- **`boxes`**: `instance` fills each box with its 1-based number among the boxes of its image, in table order
  (ids restart in every plane; rows without a box are not counted). `semantic` fills it with the 1-based
  position of its class (the sixth cell) in `classes`. Background is 0. Boxes are painted largest first, so
  where two overlap the smaller one is on top, and of two boxes of one area the later row.
- **`classes`** (with `boxes: semantic`): every class value of the tables in class id order. A value the tables
  use that is not listed raises, so no box is dropped unseen; a listed value without boxes is allowed.
- **`unlisted`**: what becomes of an image that the glob matches and no row names. `background`, the default,
  keeps it: an all-background plane of a box array. `leave_out` takes it out of the array, so the planes are
  the images the tables name, in member-name order; an image array takes `tables` and `unlisted: leave_out`
  (and no `boxes`) to have the same planes as its box array. An image whose rows have no box is listed, and
  stays, either way.
- **Axes.** Images: `zcyx` (c = R, G, B) for RGB, `zyx` for grey. Boxes: `zyx`. z is a stack of independent
  images in member-name order, not depth.
- **Access.** `plane`: a PNG is inflated and decoded whole whatever the region; the last plane built is kept,
  so the c planes of one image cost one decode. A box plane decodes nothing and reads nothing: the tables are
  read at open.
- **dtype.** Images: `uint8` or `uint16`, as the header says. Boxes: `uint16`. **Voxel size:** `None`: the
  tables give none, and a PNG's pHYs chunk would be a print density (the example's files have no such chunk).

## Choosing params

Nothing here needs `harness describe`: what the zip offers is in the snippet's errors, which `harness smoke`
reports. `glob` is needed by every array but declared optional in `snippet.yaml`, because the loader refuses a
binding that lacks a required param before the snippet can answer it.

- `glob`: left out (or matching nothing), open fails with the zip's folders of `.png` members and their file
  counts (the first 40 by name), e.g. `'HAPPYData/datasets/nuclei/hmc/' (49 files)`. One folder of images of one
  size is one array.
- `tables`: with `boxes` and no `tables` (or an entry that matches no member), the error lists the zip's `.csv`
  members. The tables of a folder of images are those whose rows name it: bound with another folder's glob, the
  error says how many rows name files outside it, with examples of both. **Give every table of the glob's
  images** (a pattern such as `.../nuclei/hmc/*_nuclei.csv` for train, val and test): an image whose table is
  left out is unlisted, and by default an all-background plane.
- `boxes`: both fills are of the same boxes; which a binding uses follows from the record. With one class, as
  in the example, `semantic` is the same as "inside a box".
- `classes`: the record's class ids in the record's order. Left out, or lacking a value, the error lists the
  tables' values with their box counts, e.g. `'nucleus' (4576 boxes)`.
- `unlisted`: `leave_out` where the glob matches images that no table lists and nothing says they hold no
  object, or to bind the images of one table (one split) as an array. The raw and its label take the same
  `glob`, `tables` and `unlisted`.

## Known limits

- The labels are boxes, not outlines. In the example they are squares of 80x80 pixels set on nuclei (cut where
  they reach the patch's edge), so a box holds the nucleus and what lies around it, and boxes of neighbouring
  nuclei overlap a lot: of two the later row is on top. A box that lies wholly under later ones leaves no pixel
  (9 of the example's 16,883 boxes: 4 at hmc, 5 at uot). In the patches looked at some nuclei carry no box, so
  background 0 is "not boxed", not "no nucleus". Whether a binding may call the fill `instance` is a human's
  decision.
- Images of one size only; the size of an image is checked when it is read (the first at open). A box array
  never reads its images beyond the first one's header, so a row of an image of another size is found only by
  the image array.
- The six cells and their order are fixed, the delimiter is a comma, there is no header: the header line of a table
  that has one is read as a row, names no image and raises. Boxes as centre and size, or as fractions of the image, are not
  read. The tables are members of the zip, not further urls.
- One zip. No nested zips, no member globs in the url, no images of several zips in one array.
- No palette PNGs, no alpha, no bit depths under 8. A PNG is decoded whole: for images of many megapixels this
  is the wrong reader.
- The url is the whole zip (2.1 GB in the example, of which the bound images are 508 MB), so `harness fetch`
  of a binding stores the zip; by range, a job reads the zip's directory and the 1 MiB blocks of the members it
  decodes.
- Grey and 16-bit images, stored (not deflated) members, `boxes: semantic` with several classes, boxes that
  are not whole numbers or have no area, and every error were exercised on synthetic zips only (a local range
  server, through the loader).

## Example

`examples/zenodo-10535022-happy-placenta-histology.yaml`: the nuclei-localisation patches of HAPPY (H&E placenta
histology), in `HAPPYData-20240119T100520Z-001.zip` on Zenodo: 1600x1200 RGB `uint8` PNGs under
`HAPPYData/datasets/nuclei/<site>/` and three tables for each site under `HAPPYData/annotations/nuclei/<site>/`.

| site | images | rows of train / val / test | boxes | most in one image |
|---|---|---|---|---|
| hmc | 49 | 2,997 on 35 / 689 on 7 / 890 on 7 images | 4,576 | 216 |
| uot | 141 | 8,758 on 103 / 1,685 on 19 / 1,864 on 19 images | 12,307 | 410 |
| empty | 85 | 40 / 12 / 12, one row an image, none with a box | 0 | 0 |

Every image of hmc and uot is named by exactly one table. At the empty site (slide background with debris,
no tissue) the tables name 64 of the 85 images, each by a row without a box; 21 images are in no table. The
binding has one raw and one label per site: `zcyx` (49, 3, 1200, 1600), (141, 3, 1200, 1600) and, with
`unlisted: leave_out`, (64, 3, 1200, 1600); the labels `zyx` on the same planes, `boxes: instance`.

While testing, in one process: every label plane of the three sites (all 275 images, `unlisted` at its default)
was read through the snippet, instance and semantic, and compared with a separate reading of the tables (for
every pixel the box of the smallest area that touches it, the later row among equals): no difference; the 85
planes of the empty site are 0. Every image plane was read through the snippet, so all 275 have the first one's
size, and a region read of each equals the same part of its whole plane; 26 of them (every twelfth of each
site and the last) equal a decode of the member that does not use imagecodecs (zlib and the PNG filters, written
for the test). Those 26 files hold the chunks IHDR, IDAT and IEND only. That x is the column and y the row is
in the numbers (x reaches 1600, y 1200) and was checked on the pixels: the boxes drawn on two hmc patches lie
centred on nuclei, and the harness's preview of a crop draws the same squares. `harness smoke` passes (the six shapes
above, 10.0 MB fetched); `harness crop` with three seeds and `harness verify` pass but for `crop.json has no
licence`, the issue's copy of the record carrying none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
