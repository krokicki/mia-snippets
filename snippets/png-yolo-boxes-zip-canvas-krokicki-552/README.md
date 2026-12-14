# png-yolo-boxes-zip-canvas-krokicki-552

Reads a set of 8-bit RGB PNG images **of differing height and width** as one array, one image per z plane on a
canvas (`z` is kept for a single image too), or the **YOLO box tables** that belong to them as a label array on
the same planes, each box filled on the pixels of its image.

It was written for `zenodo-18714446-entomoscope-insect-yolo-boxes`: 257 photographs of insect specimens in
`YOLO-Fast-dataset.zip::images/` in 112 sizes, and one table per image in `labels/`. `jpeg-yolo-boxes-2` reads
such a pair of folders but holds one shape per array, so it fails on the second size it meets;
`jpeg-yolo-boxes-canvas-krokicki-420` has a canvas but reads JPEG only. Snippets share no code.

The array is either

- **images**: 8-bit RGB PNGs (colour type 2, or 6 with an alpha that is 255 everywhere, which is dropped),
  decoded with `imagecodecs` (libpng), `zcyx` with c = R, G, B, `uint8`, as stored; or
- **box tables**: one text file per image, one row per box, `class x_center y_center width height`, the class
  an integer id from 0 and the four numbers fractions of the width and height of **the image with the same
  file name stem** (`labels/<stem>.txt` -> `images/<stem>.png`, any folders), filled on that image's pixels
  (`zyx`, `uint16`).

## The canvas

An array has one shape, so every plane is `params.canvas` (height, width). **This adds pixels the files do not
hold**: an image of h x w lies unchanged **in the centre** of its plane, its first row at `(height - h) // 2`
and its first column at `(width - w) // 2`, and the rest of the plane is 0. The boxes of its table are computed
on the image's own h x w and laid on the plane at the same offset, so raw and label stay aligned. Nothing is
cropped or resampled.

## URLs

A zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>`, a glob over an HTTP directory
index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`) or a plain file, expanded with `io.expand`. A
url whose file name ends in `.txt` is a box table and every other url is an image.

- **Raw:** the image urls. z is binding order, and name order within a glob.
- **Labels:** *the image urls of the raw, in the raw's order*, and the urls of the tables, anywhere in the list.
  z follows the images, never the tables: plane k is the table of image k, found by stem. Open fails when an
  image has no table, when a table has no image, and when two images or two tables share a stem; each error
  counts and names the files.
- File names may hold spaces, parentheses and brackets (`2023-03-22_15-03-28-818 [M=C R=5 S=1].png`,
  `image_5 (49).png`): a glob such as `images/*.png` matches them, and a table is paired by the whole stem. A
  url that names **one** such file is itself a pattern to `io.expand`, where `[...]` is a set of characters:
  write the bracket as `[[]` (`images/2023-03-22_15-03-28-818 [[]M=C R=5 S=1].png`).

## Params

None of them needs `harness describe`: the errors of `harness smoke` say what the files offer.

- **`canvas: [height, width]`** (every array; the same for a raw and its labels). At least the largest height
  and the largest width among the array's images. **Bind the raw without it and the error states the sizes**:
  it reads the PNG header of every image and says how many sizes there are, the most common ones with their
  number and an example file name, the tallest and the widest image, and the canvas that holds them all:
  `The 257 images have 112 sizes (height x width): 3040 x 4056 (89, e.g. '3.png'), 3040 x 4032 (12, e.g.
  'BGP098_BGP0009076_RAW_02_01.png'), ..., 1024 x 1280 (4, e.g. '1.3M-2-merged.png'), .... The tallest is 3040 x
  4056 ('3.png'), the widest 3040 x 4056 ('3.png'), so [3040, 4056] holds them all`. It also names images that
  are not 8-bit RGB. For deflated zip members this survey inflates the start of each member from the zip's own
  bytes, read by range: one 1 MiB block of `io` per image (272 MB and five minutes for the 257 images here, at
  the rate Zenodo allows), where staging the images would cost the whole 2.4 GB. It runs only when `canvas` is
  missing. An image larger than the canvas raises when its plane is read, naming the file
  and its size. Keep the canvas tight: what lies around an image is fill. Where a few images are much smaller
  than the rest, urls that choose images of like size by name make one array each, with a canvas of its own.
- **`boxes`** (label arrays, required): `instance` fills each box with its 1-based number among the rows of its
  table (blank lines are not counted; ids restart in every plane), `semantic` with its class id + 1. **Bind the
  tables without it and the error says what they hold**: `The 257 tables hold 257 rows (1 row in 257 tables)
  with the class ids 0 (257 rows)` (all the tables are read for it, by range: 0.2 MB here).
- **`classes`** (label arrays; required with `boxes: semantic`, optional with `instance`): the class names in
  class id order, the first is id 0; a semantic id is the class id + 1, the name's position from 1. The names
  are not in the files, so they come from the dataset's description; the error of a semantic binding without
  them gives the class ids the tables use. A row whose class id has no name raises when its plane is read, in
  both modes: with `instance` the list changes no id and guards against a class that was not expected.
- **`count`** (optional): the number of images the array must have, from a complete listing. Open fails on
  another number, so a changed zip is noticed instead of shifting z.

## Boxes on pixels

- A box's edges are `(centre -+ size / 2) * image size`, of **its own image's** width and height (read from
  that image's PNG header), moved to the **nearest pixel boundary** (halfway goes up): at most half a pixel.
- Background is 0, also on the canvas around the image. Where boxes overlap the smaller one is on top (of two
  with one area, the later row).
- A box that leaves its image after that rounding (an edge half a pixel or more outside), or that keeps no
  pixel, raises, naming table, box and pixels: its fractions may be of another grid. A row that is not five
  fields (a YOLO polygon row has more), a class that is not a whole number or a number that is not finite
  raises, naming file and line. Line ends may be `\n` or `\r\n`; a UTF-8 BOM is read.
- A table without rows is an all-background plane. An image without a table is an error at open.

## Access and cost

`access` is `plane`: one file is one plane, and a PNG is decoded whole. A stored member or Range-capable URL is
read through `io.open`; a deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (one request),
which is also what `harness fetch` puts into the raw cache, so a job without network reads the planes from it.

- `open_array` reads the listings and no file when the params are complete.
- A raw plane costs its image. A label plane costs its table and its image's header: read by range (one block
  of `io`) where the image is a stored member or a plain URL, the image staged whole where it is deflated (`io`
  keeps the file, so the raw plane of the same crop costs no more).
- The last plane made is kept, so the regions a crop reads from one plane decode it once.
- **dtype** `uint8` for images, `uint16` for boxes. **Voxel size** `None`: a PNG's pHYs chunk is a print
  density, and a box table has none.

## Known limits

- The canvas is not measured when it is given: an image that does not fit raises at `read`, naming the file. The
  survey of a missing canvas needs the network.
- A table's rows are checked at `read`, not at open.
- PNG only, 8-bit RGB: a grey, palette, 16-bit or transparent PNG, or a JPEG under any name, raises at `read`
  and says what the file is. No `classes.txt` or `data.yaml` is read; a `classes.txt` among the urls is a
  table without an image, which raises.
- Every image needs a table (no param reads an image without one as background) and a box must lie on its
  image (within half a pixel; no param cuts an overhanging box). `jpeg-yolo-boxes-canvas-krokicki-420` and
  `jpeg-yolo-boxes-2` have those, for JPEGs.
- YOLO polygon (segmentation), oriented-box and pose rows are not read. More than 65,535 boxes in a table raise.
- **The labels are boxes, not masks**: where a box was drawn, not the specimen's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision.
- Tested on real data on deflated zip members and tables of one row. Stored members, plain urls, an HTTP
  directory glob, opaque RGBA, tables of several rows and classes, overlapping boxes, `semantic`, reading from
  the raw cache without network and the refusals were exercised on synthetic files over a local range server.

## Example

`examples/zenodo-18714446-entomoscope-insect-yolo-boxes.yaml`: the 257 images of `YOLO-Fast-dataset.zip`
(2.4 GB, every member deflated) as one raw on a 3040 x 4056 canvas, and their 257 tables as one
`boxes: instance` label.

What was found in the files:

- **Images.** The PNG header of every one of the 257 members was read. All are 8-bit RGB (colour type 2), not
  interlaced. They come in **112 sizes**, 1024 to 3040 pixels high and 1280 to 4056 wide: 89 are 3040 x 4056
  (the camera's frame) and 12 are 3040 x 4032; 243 are at least 3008 x 3996 (focus-stacked images, each trimmed
  on its own), 7 lie between 2720 x 3734 and 3030 x 3994, and 7 are small (four of 1024 x 1280, three of 1080 x
  1433..1439). None is taller than 3040 or wider than 4056: **canvas `[3040, 4056]`**. The images cover 96.6%
  of the planes; the 243 leave a margin of at most 16 rows and 30 columns on each side, the 7 small ones lie in
  the middle of a plane that is mostly fill. No file name pattern follows the size.
- **Tables.** 257, one per image and no other; each holds **one row of class 0**, five fields, `\r\n` line
  ends. No file names the class: the Zenodo description speaks of "257 manually annotated insect images" used
  to fine-tune the YOLOv8 model of the "automated specimen cropping method".
- **Boxes.** Every row was computed on its image's size: none leaves its image, each keeps pixels. A box covers
  3% to 99.7% of its image (half of them over 30%). The edges are not on pixel boundaries (their distances
  from one are spread evenly up to half a pixel), so the fractions were not written from whole-pixel rectangles
  of these files.

`harness smoke` passes (raw `[257, 3, 3040, 4056]`, label `[257, 3040, 4056]`; one warning, the label's
`uint16` against the record's `unknown` for a boxes table; 1.5 MB fetched), and `harness describe --binding
--planes 3`, which failed with `jpeg-yolo-boxes-2` on every plane but the first, reads planes 42, 128 and 214
(15.5 MB). Six planes were read through the snippet, label first and raw second, in this order:
`1.3M-2-merged.png` (1024 x 1280), `BMT0200001837_000_stacked.png` (3030 x 4048), `2023-03-22_15-03-28-818
[M=C R=5 S=1].png` (3024 x 4014), `image_5 (49).png` (3040 x 4056), `BGP121_BGP0011292_stacked_01.png` (1080 x
1435, odd width) and `3.png` (3040 x 4056). Each was compared with a separate reading of the same members (the
image decoded with libspng, `imagecodecs.spng_decode`, and laid on a zero canvas; the box painted from the
table's numbers): equal, whole planes and 256 x 256 regions, and the fill around each image is 0. The planes
of `BMT0200001837_000_stacked.png` and `1.3M-2-merged.png` were looked at with the label's outline drawn on
them: the box frames the specimen closely (a moth lying on sand grains; a small fly on a white ground, the
image in the middle of its plane).

A raw bound without `canvas` fails with the sizes quoted above (272 MB fetched); a label without `boxes`, or
`semantic` without `classes`, with the tables' rows and class ids (0.2 MB); a canvas of `[1024, 1280]` passes
smoke (plane 0 fits) and fails `harness describe --binding` on the first larger image, naming it and its size.
`harness crop --n 4` made four crops (all of plane 227, two placed on the annotation, none rejected; 16.6 MB),
and `harness verify` finds nothing wrong with them but `crop.json has no licence`, which the record block of the
issue does not carry.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
