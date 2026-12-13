# jpeg-yolo-boxes-missing-tables-krokicki-430

Reads a set of photographs as one array, one image per z plane (`z` is kept for a single image too), or the
**YOLO box tables** that belong to them as a label array on the same grid. It is `jpeg-yolo-boxes-2` with one
addition, and reads what that snippet reads the same way (it supersedes it):

- **`missing`.** YOLO/Darknet datasets often leave out the table of an image that has no object: the image is
  listed for training as a negative and simply has no `.txt`. With `missing: background` such an image is an
  **all-background label plane** (zeros on its own grid), like an image whose table is an empty file. Without
  the param, or with `missing: refuse`, an image without a table still refuses the whole array at open, as in
  `jpeg-yolo-boxes-2`, so a table that went missing is not passed over. A table without an image raises either
  way.

The array is either

- **images**: 8-bit JPEG (`imagecodecs`, libjpeg) or 8-bit PNG (grey or RGB, with or without alpha; no palette,
  no 16-bit), whichever the file's first bytes say it is, whatever its name. The samples are kept: an RGB file
  is three `c` planes (`zcyx`, c = R, G, B), a grey file none (`zyx`). A PNG's alpha channel is left out when
  it is 255 everywhere, and raises otherwise; or
- **box tables**: one text file per image, one row per box, `class x_center y_center width height`, the class
  an integer id from 0 and the four numbers fractions of the image width and height (the YOLO detection
  format). Each table is rasterised (`zyx`, `uint16`) on the grid of **the image with the same file name stem**
  (`labels/<stem>.txt` -> `layers/<stem>.jpg`, any folder, any extension), whose header is read for it. An
  empty table is an all-background plane, and so is an image without a table when `missing: background`.

## URLs

A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob over an
HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`), expanded with `io.expand`. A url
whose file name ends in `.txt` is a box table; every other url is an image.

- **Raw:** the image urls. z is binding order, and name order within a glob.
- **Labels:** *the image urls of the raw, in the raw's order*, and the urls of the tables (anywhere in the
  list). z follows the images, never the tables: plane k is the table of image k, found by stem. Open fails
  when a table has no image of its stem (a stray `classes.txt` matched by a wide glob raises: narrow the glob,
  as the example does with `labels/*-*.txt`), when two tables or two images share a stem, and, unless
  `missing: background`, when an image has no table. Anchor globs at their folder (`…/layers/*.jpg`,
  `…/labels/*.txt`).
- **One array, one shape.** A set whose images come in several stored shapes is bound as one array per shape,
  each with its own globs. A set in which a stem occurs in two folders is bound as one array per folder (the
  example: one per day).

## Params and how each is chosen

None needs `harness describe`'s format parsers: the listing (`harness list <zip url>`), the dataset's own text
files (`harness describe <url> --text FILE` on `classes.names`, a table, a train list) and this snippet's errors
say what is there.

- **`count`**: the number of images the array must have, from the listing (`harness list` with the image
  glob). Open fails on another number and says how many the urls name. Give raw and labels the same.
- **`boxes`** (required for a label array, refused for a raw): `instance` fills each box with its 1-based row
  number in its table (ids restart in every plane); `semantic` fills it with class id + 1. Left out, the error
  names the two.
- **`classes`** (required for a label array, refused for a raw): the class names in class id order, the first
  is id 0, from the dataset's `classes.names` / `obj.names` / `data.yaml` or its description. The tables hold
  ids only; the list says what they mean and how many there are (semantic value = position in the list, from
  1). A row whose id is past the list raises at `read`, naming the table, the box and the id.
- **`missing`** (label arrays only; `refuse`, the default, or `background`): what an image without a table
  is. Leave it out first: the open error then says how many of the images have no table, how many have one,
  and names three. Choose `background` **only when the dataset says such an image has no object**, not that it
  was never annotated: its description or paper says so, or its training lists include the untabled images
  (Darknet reads a listed image without a label file as a negative). Compare the number the error gives with
  what the dataset says about empty images. At least one image must have a table (a set without any table is a
  raw, and `missing` is refused there); a table without an image always raises. Any other value raises, naming
  the two.
- **`overhang`** (label arrays only, default 0): how many pixels a box may reach beyond the image edge, measured
  on its pixel-boundary edges. Such a box is clipped to the image. A box further out raises at `read`, naming
  the table, the box, its pixels and how far it is over; so does a box with no width or height, or with nothing
  left inside the image. Fractions rounded to six decimals, or converted from pixel corners, are often off by
  a pixel at the edge; that is what the param is for. **Set it to the largest overhang the errors report, not
  higher**: boxes far outside mean the fractions are of another grid (a turned picture, another image), and a
  large `overhang` would hide that.
- **`drawn_on`** (label arrays only; `displayed` or `stored`): only for images with an Exif orientation of
  2..8. Images are returned **as stored**; an Exif `Orientation` (JPEG APP1, or a PNG `eXIf` chunk) is never
  applied to pixels. `displayed` says the box fractions are of the picture as a viewer shows it (what an
  annotation tool shows): each box is turned back onto the stored pixels by its own image's orientation, and
  `overhang` is counted there. `stored` uses the fractions on the stored grid as they are. Without the param a
  table with boxes whose image is turned raises at `read`, naming the image, its orientation and the two
  choices. An image without the tag, or with 0 or 1, is the same either way, and so is an image without a
  table. **Look before choosing**: draw the boxes both ways on one image.

## What a plane is

- Background is 0. A box covers every pixel it touches: its edges `(centre ± size/2) * image size` are moved
  outwards to pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are rounded
  decimals).
- Boxes are painted largest first (by the area inside the image), so where two overlap the smaller one is on
  top (file order breaks ties).
- A row that is not five fields (a YOLO polygon row has more), a class that is not a whole number, or a number
  that is not finite raises, naming file and line.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision.
- **An all-background plane says "no object here"** only as far as the dataset does; the plane of an untabled
  image and the plane of an empty table are the same zeros.
- **Access.** `plane`: one file is one plane (all of its `c`). A stored member or Range-capable URL is read
  through `io.open`; a deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (one request).
  `open_array` reads the listings, the first image (header only, nothing decoded) and, for labels, the first
  table there is. Reading a label plane gets its image (for shape and orientation; `io` keeps it, so the raw
  plane of the same crop costs no more) and its table when it has one; an untabled image's plane is still
  checked against the array's shape. The last decoded plane is kept, so its three `c` planes decode once.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None` (JPEG and PNG densities are print
  sizes).

## Known limits

- All images of one array must have the first image's stored shape and sample count; another shape raises at
  `read`, naming the file (images and labels alike, untabled images included). Shapes, formats, orientations
  and tables beyond the first are checked at `read`, not at open.
- `missing: background` cannot tell an image without objects from one that was never annotated or whose table
  was lost; that is the binding's claim, with its reason. Its count (`count`) does not count tables.
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- JPEG: 8-bit, 1 or 3 components; no CMYK, no 12-bit. PNG: 8-bit grey or RGB; no palette, no 16-bit, no
  transparency (an alpha channel must be 255 everywhere). No TIFF.
- A clipped box is shown as its part inside the image; the table's full extents are not recoverable from a
  plane, also because overlapping boxes hide each other (smaller on top).
- Tested on real data on deflated zip members of one Zenodo zip, on JPEGs without an Exif orientation. Stored
  members, an HTTP directory, plain urls, PNGs, the refusals and equality with `jpeg-yolo-boxes-2` on fully
  tabled sets (images and labels, both `boxes` modes, with and without `missing`) were exercised on synthetic
  files over a local range server. The code for Exif orientations and `drawn_on` is `jpeg-yolo-boxes-2`'s,
  unchanged, and was not exercised again.

## Example

`examples/zenodo-3572653-graz-pollen-layered-microscopy.yaml`: 9,170 focus layers of airborne pollen samples
(1200 x 1600 RGB JPEGs, all deflated members of one 1.58 GB zip) from two days, with YOLO tables of two classes
(`pollen`, `maybe`) for the layers that show pollen and **no file** for the others. One raw and one
`boxes: semantic`, `missing: background` label per day folder:

| folder | layers (z) | with a table | without (planes of zeros) | rows: pollen / maybe | boxes 1 px past an edge |
|---|---|---|---|---|---|
| `data/pollen_20190523` | 3769 | 1985 (3 of them empty files) | 1784 | 2428 / 686 | 70 |
| `data/pollen_20190526` | 5401 | 2990 | 2411 | 5945 / 0 | 152 |

4195 of 9170 layers (45.7%) have no table, the paper's "46% of layers empty"; each day's `test.txt` lists every
layer, tabled or not. `labels/classes.txt` of the first folder is not a box table; the binding's table glob
`labels/*-*.txt` keeps it out.

While testing:

- The issue's two-image read: `pollen_20190526/layers/002527-00.jpg` with `labels/002527-00.txt`, then
  `layers/002413-00.jpg`, which has no table. With `missing: background`: raw `zcyx (2, 3, 1200, 1600) uint8`,
  label `zyx (2, 1200, 1600) uint16`; plane 0 holds one box of id 1 on x 1341..1600, y 265..576 (clipped from
  1601 by `overhang: 1`), plane 1 is all 0. Without the param the same urls raise "1 of 2 image(s) have no .txt
  box table of the same stem among the urls (1 have one) …".
- All 4975 tables were read from the zip (by range, through `io`) and parsed and painted with the snippet's own
  code on the 1600 x 1200 grid: 9059 rows, class ids 0 and 1 only, 222 boxes reach exactly 1 px past an edge
  and none further, no table fails with `overhang: 1`.
- `harness smoke` and `harness crop --n 4` on the example binding: `errors: []`. The four crops came from
  planes 362 and 4149 of `pollen_20190526`, two of them placed on a box by the harness's search, which passed
  over 7 draws without annotation (`rejected_unlabeled: 7`). `harness verify` found the PNGs, boxes and labels
  in order; its one complaint, "crop.json has no licence", is about the record copy used for the test (the
  issue's Record block carries no licence), not about the arrays.
- `harness describe --binding --planes 9`: 18 label planes spread over both arrays, `errors: []`. The 8 planes
  of untabled layers are all 0. Of the 10 tabled ones, 7 show ids in the central 1024 x 1024 window it measures
  (`pollen_20190523` z 628: ids 1 and 2, as its table has both classes) and 3 show none there because their
  boxes lie outside that window (checked against the three tables).
- Looked at: the snippet's raw and label planes of `pollen_20190526/002527-00` and `pollen_20190523/195244-12`
  overlaid. The `pollen` boxes frame the pollen grains, the `maybe` box a small round object beside them.
- Not done: the headers of all 9,170 JPEGs were not read (it needs the whole 1.58 GB zip, and Zenodo's rate
  limit, which the harness waits for, is shared by every job at this address). Only the layers read in the
  tests above (more than 20, in both folders) were checked; all are 1200 x 1600 RGB. A layer of another shape
  raises at `read`, naming the file.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
