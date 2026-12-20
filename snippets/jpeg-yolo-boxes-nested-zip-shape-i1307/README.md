# jpeg-yolo-boxes-nested-zip-shape-i1307

Reads a YOLO detection set whose files lie in **a zip that is itself a member of another zip**: 8-bit JPEG
images as one array, one image per z plane, or the **YOLO box tables** that belong to them as a label array on
the same planes. It was written for a Mendeley deposit whose only readable link is the whole-dataset zip, in
which the dataset's own `SputumTB.zip` is a deflated member of 1 GB.

`jpeg-yolo-boxes-2` and the zip-url YOLO readers (`jpeg-png-rgba-yolo-boxes-zip-shape-i1129`,
`jpeg-yolo-boxes-zip-grey-rgb-i520`, `jpeg-png-yolo-boxes-zip-canvas-i489`) cannot address such files: a url has
one `::` level (`io.expand`, `io.open` and the raw cache know one zip), and the latter refuse a member url. This
snippet takes the inner zip as its one url and the patterns over the inner zip's members as params. What an
array is follows those readers: planes and painting as `jpeg-yolo-boxes-2`, `shape`, every-row checks at open and
the rounding of edges as `i1129`, `zero_area_rows` as `i520`.

## What it reads

- **URL.** Exactly one: `<outer zip url>::<inner zip member>`, the zip that holds the images and tables. A plain
  zip url is read too. No glob in the url, and a url with two `::` raises and says where the patterns go. A member
  the outer zip does not have raises with the outer zip's members.
- **The zip** is opened once per job (per `io`) and shared by every array of the binding with the same url. It is
  read by range where `io` can (a plain url, a stored member; a zip in the raw cache is read in place) and staged
  whole with `io.fetch` where it cannot: a deflated member cannot be read in part, and a server may ignore Range.
  Staged, it costs its bytes once, `io` checks its CRC, and all further reads are local.
- **Members** are chosen by `images` and `tables`, `fnmatch` patterns over the inner zip's member names (`*`
  also crosses `/`). macOS sidecars (`__MACOSX/…`, `.DS_Store`, `._*`) are never matched.
- **Images**: 8-bit JPEGs with three components (decoded to R, G, B: axes `zcyx`) or one (grey: `zyx`), `uint8`,
  returned **as stored** (an Exif orientation is never applied to pixels). A file that is not a JPEG, or a mix of
  grey and colour, raises and names the files. The planes are the matched images in **member name order**; `z` is
  a stack of independent images, not depth.
- **One array, one shape.** Open reads the frame header of every matched image (nothing is decoded). Where the
  images have several stored shapes, `shape: [Y, X]` keeps those of one, and the set is bound as one raw and one
  label per shape. Nothing is padded or resampled.
- **Box tables** (`boxes`): one text file per image, rows `class x_center y_center width height`, the class an
  integer id from 0 and the four numbers fractions of the image's width and height. A table belongs to the image
  with **the same file name stem** (the name without folders and extension), wherever the two lie: side by side
  in one folder, or under `images/` and `labels/`. Every matched image must have exactly one matched table and
  every table an image, and stems must be unique among each, or open raises and names the files. The label array
  is the tables of the same images in the same order (`zyx`, `uint16`): a raw and its label get the same
  `images` and `shape`, so plane k of the label is the table of image k of the raw.
  - `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane);
    `boxes: semantic` with its class id + 1. Background is 0; an empty table is an all-background plane.
  - A box covers every pixel it touches: its edges `(centre ± size/2) × image size` are moved outwards to pixel
    boundaries. An edge within the rounding of the table's decimals of a boundary is on it (numbers written with
    six decimals put an edge up to 0.75e-6 of the image size off; counted up to 0.005 px), so a box written as
    `960.0005` px ends at 960 and not a pixel later.
  - Boxes are painted largest first, so where two overlap the smaller is on top (file order breaks ties).
  - A row that is not five fields (a polygon row has more), a class that is not a whole number, a number that is
    not finite or a negative size raises, naming file and line.
- **Access** `plane`; **voxel size** `None` (a JPEG's density is a print size).

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); `harness list` and
`harness describe` do not look into the inner zip. A label array's open reads every table of its images, checks
every row and raises **once**, with everything that does not fit numbered, so the label params below come from
one error.

- `images`: bind without it once. The error lists what the inner zip holds as patterns with file counts and an
  example each: `'SputumTB/*/*.jpg' (1016 files, e.g. SputumTB/STB-P0001/STB-P0001-F001.jpg), 'SputumTB/*.txt'
  (1 file, e.g. SputumTB/classes.txt), …` (folders are written `*` where there are more than 12 patterns).
- `tables` (with `boxes`): from the same list. Anchor it so that a `classes.txt` is not matched; a table without
  an image raises and names it.
- `shape`: bind without it. If the images differ the error lists the shapes: `[960, 1280] (947 images), [1944,
  2592] (69 images)`. Bind one raw and one label per shape.
- `count`: the number of planes, from the shapes list or a first open (smoke's `shapes`), the same on a raw and
  its label, so a changed zip fails at open instead of shifting z.
- `classes` (with `boxes`): the class names in id order. The error gives the ids the tables use with their row
  counts and quotes the zip's own `classes.txt` (or the `nc`/`names` lines of a `data.yaml`).
- `zero_area_rows`: the error lists each row whose width or height is 0 and the number to set. Such a row covers
  no pixel and is left out; the other rows keep their row numbers. Open raises on any other number.
- `overhang`: the error counts the boxes by pixels past the image edge and names the furthest. Set it to the
  largest overhang listed, not higher: boxes far outside mean the fractions are of another grid. Boxes are
  clipped to the image; one with nothing left inside raises whatever the overhang.
- `drawn_on`: only when the error says that images with boxes carry an Exif orientation of 2..8. `displayed`: the
  fractions are of the picture a viewer shows, and each box is turned back onto the stored pixels by its image's
  orientation; `stored`: of the stored grid. Look before choosing: draw the boxes both ways on one image.
  Orientations absent, 0 and 1 need nothing.

## Known limits

- JPEG only: 8-bit, 1 or 3 components; no PNG, CMYK or 12-bit. One zip per array, at most one zip level above it.
- An image without a table raises at open; the YOLO habit of leaving out the table of an image without objects is
  not read as background (an empty table is).
- Pairing is by file name stem alone: two images (or two tables) of one stem in different folders raise; give
  patterns that take one folder of them.
- The labels are filled boxes, not outlines of the objects. A clipped or overlapped box shows only the part that
  is left. More than 65,535 rows in a table raise.
- A deflated inner zip is staged whole, whatever part of it the arrays read (here 1 GB for either shape).
- Tested on real data on a deflated inner zip, images without an Exif orientation tag, one class, no empty table.
  A plain zip url (by range, and from a server that ignores Range), a stored inner zip (by range), empty tables,
  `semantic`, grey images, Exif orientations 0 to 8 with both `drawn_on` values, and the refusals were exercised
  on synthetic files over the harness's local range server.

## Example

`examples/mendeley-xn3m3g5tbg-sputumtb-afb-boxes.yaml`: brightfield fields of sputum smears with boxes around
acid-fast bacilli, `SputumTB.zip` inside the deposit's whole-dataset zip. Two raws with one `boxes: instance`
label each, because the 1016 JPEGs have two stored shapes (the record states one):

| shape (Y x X) | images | patients | table rows | zero-area rows | boxes past the edge | painted |
|---|---|---|---|---|---|---|
| 960 x 1280 | 947 | 193 | 4,702 | 5 (width 0) | 1 (2 px, right edge) | 4,697 |
| 1944 x 2592 | 69 | 14 | 515 | 0 | 0 | 515 |

What the first full read found, as the issue asked: every image has exactly one table and every table an image;
no table is empty (1 to 49 rows); every row is class 0; the rows total 5,217, the deposit's stated number of
boxes; 1006 files carry an Exif block without an Orientation tag and 10 carry none, so nothing is turned; the
images are **not** all 1944 x 2592. Two more boxes are written 0.0005 and 0.0006 px past an edge, which is the
tables' six-decimal rounding and not an overhang.

While testing, every plane of the four arrays was read through the snippet and compared with a separate reading
of the same files (the image decoded with `imagecodecs.imread`; the boxes computed in exact fractions and painted
independently): all 1016 image planes and all 1016 label planes were equal, and each of the 5,212 painted boxes
has pixels of its own. Outlines drawn on `STB-P0130-F003` (960 x 1280) and `STB-P0027-F004` (1944 x 2592) frame
the pink rods on the stored grid. `harness smoke` on a cold cache: about 20 s, 1,013,320,513 bytes, the inner zip
staged once for the four arrays. The example binding's `snippets_commit` is the commit before this snippet's own
(a binding can't name the commit that adds it).
