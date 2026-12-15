# jpeg-yolo-boxes-optional-tables-i564

Reads a set of photographs as one array, one image per z plane (`z` is kept for a single image too), or the
**YOLO box tables** that belong to them as a label array on the same grid, for a set that **leaves out the table
of an image without objects**.

It is `jpeg-yolo-boxes-2` with two differences, written for a set (issue 564) that snippet could not read:

1. **`images_without_table`.** A label array may have images with no box table. Each is an all-background
   plane. The param is how many there are; open counts them in the listing and raises on another number, so a
   table that went missing is not read as an empty image. Without the param every image must have a table, as
   in `jpeg-yolo-boxes-2`.
2. **An edge within its table's rounding of a pixel boundary is on that boundary.** A table written with a
   fixed number of decimals moves the edge of a box drawn on whole pixels a little beside its boundary
   (6 decimals: up to 0.0012 px on a 1600 px image). `jpeg-yolo-boxes-2` allows 1e-6 px, so such a box gains a
   pixel row or column, or is found 1 px past the image and raises. Tables written in full (or with mixed
   decimals) are read as that snippet reads them.

The array is either

- **images**: 8-bit JPEG (`imagecodecs`, libjpeg) or 8-bit PNG (grey or RGB, with or without alpha; no palette,
  no 16-bit), read as what the first bytes say whatever the name. The samples are kept: an RGB file is three
  `c` planes (`zcyx`, c = R, G, B), a grey file none (`zyx`). A PNG's alpha channel is left out when it is 255
  everywhere, and raises otherwise; or
- **box tables**: one text file per image, one row per box, `class x_center y_center width height`, the class
  an integer id from 0 and the four numbers fractions of the image width and height (the YOLO detection
  format). Each table is rasterised (`zyx`, `uint16`) on the grid of **the image with the same file name stem**
  (`labels/<stem>.txt` -> `layers/<stem>.jpg`, any folder, any extension), whose header is read for it. An
  empty table is an all-background plane, and so is an image without a table (`images_without_table`).

## What it reads

- **URLs.** A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a
  glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`, `[0-9]` is a
  character class), expanded with `io.expand`. A url whose file name ends in `.txt` is a box table; every other
  url is an image.
  - **Raw:** the image urls. z is binding order, and name order within a glob.
  - **Labels:** *the image urls of the raw, in the raw's order*, and the urls of the tables (anywhere in the
    list). z follows the images, never the tables: plane k is the table of image k, found by stem, or
    background when image k has none.
  - Open fails when a table has no image, when two tables or two images share a stem, and when the number of
    images without a table is not `images_without_table`. **A file that is not a box table must not be among
    the urls**: a class list `labels/classes.txt` (LabelImg writes one beside the tables) is matched by
    `labels/*.txt` and raises as a table without an image; give the tables a narrower pattern
    (`labels/[0-9]*.txt` where every table's name starts with a digit). Anchor globs at their folder.
- **One array, one shape.** All images of an array have the first image's stored shape; a set with several is
  bound as one array per shape.

## Params, and how each is chosen

None needs `harness describe`: the snippet's own errors say what the files offer.

- **`count`**: the number of images the array must have; open fails on another number and says how many the
  urls name. Give raw and labels the same.
- **`images_without_table`** (label arrays): leave it out first. Open then raises
  `N of the M image(s) have no .txt box table of the same stem among the urls, e.g. [...] ... Set it to N when
  this set leaves out the table of an image without objects`. Set it to that N **when the set's documentation
  says an image without objects has no table** (YOLO's convention); if every image should have one, the
  listed images are missing files and the binding is not the remedy. The number is checked at every open.
- **`boxes`** and **`classes`** (required for a label array, refused for a raw):
  - `classes`: the class names in class id order, the first is id 0. The tables hold ids only. When the param
    is missing and the tables are zip members, the error quotes the start of every file in the tables' folder
    or a folder above it that is named like a class list (`classes.names`, `classes.txt`, `obj.names`, any
    `*.names`, `data.yaml`, `dataset.yaml`), e.g. `data/pollen_20190523/classes.names: ['pollen', 'maybe']`.
    A row whose id is past the list raises at read.
  - `boxes: instance`: each box is filled with its 1-based row number in its table; ids restart in every
    plane. `boxes: semantic`: each box is filled with class id + 1 (its position in `classes`, from 1).
- **`overhang`** (label arrays, default 0): how many pixels a box may reach beyond the image edge, measured on
  the pixel-boundary edges below; such a box is clipped to the image. A box further out raises at read, naming
  the box, its pixels and how far it is over; so does a box with no width or height or with nothing left inside
  the image. Set it to the largest overhang the errors report, not higher: boxes far outside mean the fractions
  are of another grid.
- **`drawn_on`** (label arrays): only for images with an Exif orientation of 2..8, whose table then raises
  without it. `displayed`: the fractions are of the picture as a viewer shows it and each box is turned back
  onto the stored pixels; `stored`: they are of the stored grid. Images are always returned as stored. Decide
  by drawing the boxes both ways on one image. An image without the tag, or with 0 or 1, is the same either
  way.

## Boxes

- Background is 0. A box covers every pixel it touches: its edges `(centre ± size/2) * image size` are moved
  outwards to pixel boundaries.
- **Rounding.** When every number of a table has the same count d of decimals (up to 12), the table is rounded
  to d decimals, and an edge within that rounding of a pixel boundary (`0.75 * 10^-d * image size` px, at most
  0.005 px) is on the boundary: a 6-decimal box that ends at pixel 1600.0008 of a 1600 px image ends at 1600.
  Otherwise the numbers are taken as written in full and the allowance is 1e-6 px. Only edges that close to a
  boundary are affected; a box drawn between pixel boundaries still covers every pixel it touches.
- Boxes are painted largest first (by the area inside the image), so where two overlap the smaller one is on
  top (file order breaks ties).
- A row that is not five fields (a YOLO polygon row has more), a class that is not a whole number, or a number
  that is not finite raises, naming file and line.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).

## Access, dtype, voxel size

- **Access** `plane`: one file is one plane (all of its `c`). A stored member or Range-capable URL is read
  through `io.open`; a deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (one request).
  `open_array` reads the listings, the first image (header only, nothing decoded) and the first table. Reading
  a label plane gets its table and its image (for shape and orientation); `io` keeps the image, so the raw
  plane of the same crop costs no more. **A label plane of an image without a table reads nothing**: it is
  zeros of the array's plane shape, and the image's shape is checked when its raw plane is read. The last
  decoded plane is kept, so its three `c` planes decode once.
- **dtype** `uint8` for images, `uint16` for boxes. **Voxel size** `None` (JPEG and PNG densities are print
  sizes).

## Known limits

- All images of one array must have the first image's stored shape and sample count; another shape raises at
  `read`, naming the file. Shapes, formats, orientations, tables beyond the first, class ids and boxes that
  leave the image are checked at `read`, not at open: open reads no more than the listings and two files, so a
  set of thousands of tables opens in a few requests.
- `images_without_table` is a number, not a list: open cannot tell an image whose table was never written from
  one whose table was lost if another table appeared in the same change.
- A label array needs at least one table among its urls; a set without any table is not a label array.
- The class-name files are quoted for zip members only; for an HTTP directory the error says only that
  `classes` is needed.
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- JPEG: 8-bit, 1 or 3 components; no CMYK, no 12-bit. PNG: 8-bit grey or RGB; no palette, no 16-bit, no
  transparency (an alpha channel must be 255 everywhere). No TIFF.
- A clipped box is shown as its part inside the image, and overlapping boxes hide each other (smaller on top).
- Tested on real data on deflated zip members of three-component JPEGs without Exif orientation only, with no
  `overhang` and no `drawn_on`. Stored members, the refusals, `overhang`, the rounding rule against
  `jpeg-yolo-boxes-2`, and equality with `jpeg-yolo-boxes-2` on tables written in full (both `boxes` modes; an
  RGBA PNG named `.jpg`; Exif orientations 0 and 6 with both `drawn_on` values) were exercised on synthetic
  files over a local range server.

## Example

`examples/zenodo-3572653-graz-pollen-layered-microscopy.yaml`: airborne pollen photographed in Graz with a
transmitted-light microscope at several focus depths, one 1.58 GB zip (all members deflated) with two day
folders. Each holds `layers/<sample id>-<layer>.jpg` (1200 x 1600 RGB) and, for the layers that show pollen,
`labels/<sample id>-<layer>.txt`:

| folder | images | tables | images without table | empty tables | boxes | classes |
|---|---|---|---|---|---|---|
| `data/pollen_20190523` | 3769 | 1985 (+ `labels/classes.txt`) | 1784 | 3 | 3114 | pollen 2428, maybe 686 |
| `data/pollen_20190526` | 5401 | 2990 | 2411 | 0 | 5945 | pollen 5945 |

Two raws (one per folder), an instance label on each, and a semantic label on the first, whose tables have
two classes.

While testing, the whole zip was downloaded once and every member looked at outside the snippet:

- all 9170 images are 8-bit three-component JPEGs of 1200 x 1600 without an Exif block. Every plane of both
  raws, read through the snippet, equals `imagecodecs.imread` of its member;
- all 4975 tables are rows of five fields with class ids 0 and 1 (first folder) or 0 (second). No table lacks
  an image and no two share one; the 1986th `.txt` of the first `labels/` folder is `classes.txt`;
- every label plane of the three label arrays (3769 + 3769 + 5401), read through the snippet, equals a
  separate painting of its table in exact decimal arithmetic, and is zeros where the image has no table. Every
  one of the 9059 boxes keeps pixels of its own, and none leaves its image (843 end on an image edge);
- the rounding rule is what makes that so. 7211 of the 9059 boxes are in tables of 6 decimals: 5820 lie on
  whole pixels of the 1600 x 1200 image and 1391 on whole pixels of a 492 x 369 copy of it (their edges fall
  between pixel boundaries of the full image and are moved outwards); the other 1848 are written in full, on
  whole pixels. With an allowance of 1e-6 px, 222 boxes would reach 1 px past the right or bottom edge, and
  5152 of the second folder's 5945 boxes would be a pixel row or column larger than drawn;
- drawn over their images, the boxes frame the grains (`pollen_20190523/layers/011637-01.jpg`: one pollen box
  around a round grain, two `maybe` boxes around small particles; `pollen_20190526/layers/020047-08.jpg`: six
  boxes on the grains at the lower edge, one of which ends on it: its table puts that edge at 1200.001);
- `harness smoke` passes (raw `[3769, 3, 1200, 1600]` and `[5401, 3, 1200, 1600]` uint8, labels on the same
  planes, uint16); `harness crop --n 8` over the network made 8 crops, every other one placed on a box, after
  passing over 24 draws on planes without annotation, and `harness verify` found nothing but the licence that
  the issue's record block does not carry.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
