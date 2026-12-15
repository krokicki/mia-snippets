# png-yolo-boxes-zip-overhang-i587

Reads a YOLO **detection** set from one zip, `<dir>/images/<stem>.png` with `<dir>/labels/<stem>.txt`, whose
PNG images have **one shape** and whose box tables hold **boxes that reach past their image** and **rows
without area**. One array is either

- **the images** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; an RGB PNG's samples
  are the c axis (`zcyx`, c = R, G, B), a grey PNG has none (`zyx`); `uint8`; or
- **their box tables** (`boxes: instance | semantic`): for each of the same images, the rows of its label file
  `class x_center y_center width height` (fractions of the image, separated by tabs or spaces) painted on that
  image's grid (`zyx`, `uint16`, 0 = background).

Everything about the tables is settled **at open**, which reads every table of the matched images (they lie
together in the zip: one read) and checks every row, so a row that cannot be read is found when a binding is
matched and not when a plane is staged. The two things a binding has to say about such tables are numbers that
open measures and holds the binding to:

- **`overhang`**: a box that reaches past its image is clipped to it; `overhang` is the largest number of
  pixels by which any box of the array does.
- **`zero_area_rows`**: a row whose width or height is 0 covers no pixel and is left out, the other rows
  keeping their row numbers; `zero_area_rows` is how many such rows the tables hold.

The catalog's other YOLO readers each lack one of these: `png-yolo-boxes-zip-canvas-i562` clips without a
report and refuses a row of width or height 0; `jpeg-yolo-boxes-2` and `jpeg-yolo-boxes-optional-tables-i564`
clip under `overhang` but raise on a row without area, check a table only when its plane is read and decode the
whole image for every label plane; `jpeg-yolo-boxes-zip-grey-rgb-i520` has `zero_area_rows` but reads JPEG and
clips nothing.

## Params and how each is chosen

- **URL.** One url, the zip. The pattern for the images is a param, not a `::<glob>` part of the url (which
  raises): the zip is opened once, and `harness fetch` takes the one zip whole, after which nothing here costs
  a request.
- **`glob`** picks the **images**, also for a label array: an `fnmatch` pattern over member names (`*` also
  crosses `/`), e.g. `set/train/images/*.png`. The matches, sorted by member name as strings (`Well2_100`
  before `Well2_76`), are the planes. Missing, or matching nothing, it raises with the zip's folders that hold
  `.png` members and how many (`HepG2_spheroids_dataset/train/images/ (965)`). A set with several split
  folders is one raw per folder.
- **`count`**: the number of images `glob` must match; open fails on another number and names the folders
  with their counts.
- **`boxes`** and **`classes`** (both required for a label array; `classes`, `overhang` and `zero_area_rows`
  are refused for a raw).
  - `classes`: the class names in class id order, the first is id 0. The tables hold ids only. A row whose id
    is past the list raises with the ids found and their box counts, and so does `boxes` without `classes`;
    both say what the zip's own class file states: a `classes.txt`, or the shallowest `.yaml` with an `nc` or
    a `names` key, from that key on (`...datasetv5.yaml in the zip says: nc: 3; names:; 0: 'None'; 1:
    'Healthy'; 2: 'Unhealthy'`), or that the zip has neither. Then the names come from the record's text, and
    the binding says so. A class that no row uses may be named.
  - `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane);
    `boxes: semantic` fills it with class id + 1 (its position in `classes`, from 1).
  - A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to
    pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are rounded
    decimals), then clipped to the image. Boxes are painted largest first, so where two overlap the smaller
    one is on top (file order breaks ties). An empty table is an all-background plane.
- **`overhang`**, how it is chosen. Open the label array without it. Open measures every box on the grid of
  the first image and, when the largest overhang is not the declared number (0 when the param is absent),
  raises with the count, the tables, how many boxes overhang by each number of pixels, the furthest boxes
  (12 before the list is cut) and the number to set:
  `params.overhang is None, but 761 of the 13381 rows, in 349 of the 965 tables, reach past their image (2054
  wide and 2456 high, x 0..2054, y 0..2456), by 20 px at most (px past the edge: boxes) 1: 206, 2: 174, ...,
  20: 1. The furthest: .../train/labels/Imaging_HepG2_KUG_Med5DPlate_Well2_226.txt row 6 (class 1) by 20 px:
  pixel edges x 1665..1867, y 2245..2476, ... Set params.overhang to 20, ...`.
  The number is exact, not a limit: a larger one raises too, so the binding states what the files hold and a
  changed zip is noticed. The overhang of a box is the largest number of whole pixels that one of its edges,
  moved outwards to a pixel boundary, lies past the image (`max(-x0, x1 - X, -y0, y1 - Y)`, the measure of
  `jpeg-yolo-boxes-2`). The number belongs to one array's tables: each split folder has its own.
- **`zero_area_rows`**, how it is chosen. The same way: open raises when the tables hold another number of
  rows with a width or a height of 0 than the declared one (0 when absent), and lists every such row with its
  table, row number and numbers (100 before the list is cut):
  `params.zero_area_rows is None, but the 233 tables hold 2 row(s) with a width or a height of 0, among 3145
  rows: .../val/labels/Imaging_HepG2_KUG_Med5DPlate_Well4_2.txt row 4 (class 1, x_center 0.8286270499229431,
  y_center 0.45846904680365697, width 0.0, height 0.0016286644386127591), ... Set params.zero_area_rows to 2`.
  Such a row is not painted; the rows after it keep their row numbers, so an instance id is always the row's
  place in its table. When both numbers are wrong, one error says both (`... ALSO: ...`).

## What is checked, and when

- **At open, for every table of the matched images:** each image under an `images/` folder has its table
  `<dir>/labels/<stem>.txt` (the last `images` folder of the path becomes `labels`, the rule Ultralytics loads
  a set by; a missing table raises and names the images: it is not taken for an empty one); the table is text;
  every row has five fields (a row with more is a polygon or an oriented box and raises); the class is a whole
  number within `classes`; the centre lies in 0..1 and width and height in 0..1 (numbers above 1 are pixels,
  not fractions, and raise; so does NaN); every box with area keeps at least one pixel on its image; the
  overhang and the rows without area are the declared numbers. Blank lines are not rows. A box can reach past
  its image by at most half its own size (its centre is on the image).
- **The grid.** Open reads the first image's PNG header (its first 33 bytes; nothing is decoded): that shape
  is the array's, and the boxes are placed on it. A label array never reads an image.
- **At read:** the plane's own image is held against the first: its header is read (a label plane) or the image
  decoded (a raw plane), and an image of another shape raises, naming both. A raw's images are all grey or all
  RGB, and a decoded image has its header's shape.
- **Access.** `plane`: one image is one plane (all of its `c`); the last plane made is kept.
- **Requests.** The zip is read by range through `io.open`, which caches it in 1 MiB blocks. Open costs the
  zip's directory, the first image's header (one block) and, for a label, the tables in one long read per
  labels folder. A label plane costs one block (its image's header, already there when the raw's plane was
  read in the same job); a raw plane is its member from local header to end in one long read. A zip that `io`
  already holds whole is read in place, and a server without Range has it staged whole with `io.fetch`.
- **dtype.** `uint8` images, `uint16` labels. **Voxel size:** `None`; the tables carry none and a PNG's `pHYs`
  chunk is not read.

## Known limits

- **One shape.** Every image of an array must have the first image's shape; one that differs raises at the
  read that meets it (its header is not read before). A set whose images differ is
  `png-yolo-boxes-zip-canvas-i562`'s, which has neither `overhang` nor `zero_area_rows`.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- The overhang is declared as its largest value only. How many boxes are clipped, and which, is in the error
  of an open without the param and not in the array.
- A row without area is left out whatever its class or place; a box narrower than a pixel but not 0 is painted
  on every pixel it touches (at least one).
- An image without a `.txt` raises (for a label array); the YOLO habit of leaving out the table of an image
  without objects is not read as background. An image that is not under an `images/` folder has no table.
- PNG only: 8-bit grey or 8-bit RGB. Palette, alpha and 16-bit PNGs raise, naming the kind; grey and RGB images
  cannot share a raw array. YOLO polygon (segmentation), oriented-box and pose rows and tables in pixels are not
  read. More than 65,535 boxes in a table raise. A zip inside a zip is not read.
- Instance ids are row numbers per table: ids restart in every plane.
- Tested on real data on deflated RGB members and deflated tab-separated tables in a plain zip at Zenodo.
  Stored members, grey PNGs, empty tables, tables with a BOM, CRLF and spaces, a zip held whole, a server
  without Range and every refusal were exercised on synthetic zips over the harness's local range server.

## Example

`examples/zenodo-11121371-hepg2-spheroids-yolo.yaml`: `HepG2_spheroids_dataset.zip` at zenodo.org (8.75 GB,
2,792 deflated members), brightfield pictures of HepG2 spheroids in pyramidal culture wells as
`HepG2_spheroids_dataset/<split>/images/<stem>.png` with one box table each under `<split>/labels/`, in the
split folders train (965), val (233) and test (197). Bound as three `zcyx` raws of N x 3 x 2456 x 2054 and, for
each, a `boxes: instance` and a `boxes: semantic` label on the same planes.

Every table of the deposit was read while testing (1,395 tables, 19,129 rows, all of five tab-separated
fields, no empty table, every centre on its image):

| split | tables | rows | class 1 / class 2 | boxes past the image (tables) | `overhang` | `zero_area_rows` |
|-------|-------:|-----:|------------------:|------------------------------:|-----------:|-----------------:|
| train | 965 | 13,381 | 8,858 / 4,523 | 761 (349) | 20 | 0 |
| val   | 233 |  3,145 | 2,068 / 1,077 | 193 (86)  | 13 | 2 |
| test  | 197 |  2,603 | 1,673 /   930 | 143 (69)  | 15 | 0 |

- The furthest boxes: train `Imaging_HepG2_KUG_Med5DPlate_Well2_226` row 6 (pixel edges y 2245..2476 of 2456),
  val `..._Well1_33` row 8 (x 1909..2067 of 2054), test `..._Well2_117` row 1 (y -15..161). Most overhang by 1
  to 4 px (train: 602 of the 761). They are spheroids at the edge of the field, drawn a little past it.
- The issue's files: train `..._Well2_76` rows 11, 19 and 20 overhang by 1, 1 and 4 px (row 20: x -3..65,
  y -4..86, painted x 0..65, y 0..86); train `..._Well2_100` rows 1, 5, 10 and 14 by 1, 1, 7 and 5 px (row 1:
  y -1..129).
- The two rows without area are both in val: `..._Well4_2` row 4 (width 0, height 0.0016) and `..._Well4_212`
  row 4 (width 0 and height 0). Their planes hold the ids 1..3 and 5..9, and 1..3 and 5..18.
- Class id 0 (`None` in `datasetv5.yaml`) is used by no row.
- The first image of each split is 8-bit RGB, 2456 x 2054 (Y x X), as were all images whose planes were read.
  The other images' headers were not read: an image of another shape raises when its plane is read.

Planes read through the snippet were compared with a separate reading of the same members:

- all 2,790 label planes (1,395 tables, `instance` and `semantic`) equal the tables painted by a second
  implementation (boolean masks over pixel intervals instead of clipped slices);
- read each after an ordinary plane, as the issue asks: the label planes of train `..._Well2_76` (z 1 of the
  two-image glob `.../train/images/Imaging_HepG2_KUG_Med5DPlate_Well2_7[56].png` with `overhang: 4`, and z 549
  of the whole split), train `..._Well2_100` (z 456), val `..._Well4_2` (z 175) and val `..._Well4_212`
  (z 178); each cost at most one 1 MiB block of the zip (the image's header) and no image;
- the raw planes of train `..._Well2_76` and val `..._Well4_2` equal `io.fetch` of `<zip>::<member>` decoded
  with `imagecodecs.png_decode` (values 1..255 and 2..255, the three channels differ).

The boxes were looked at on the snippet's own planes (train `..._Well2_76`, val `..._Well4_2`): each frames one
spheroid at the bottom of its well, and the boxes at the image border end at it. `harness smoke` on the example
fetched 11.8 MB (the zip's directory, the tables, three headers and one image); `harness crop --n 4`
wrote four crops with both labels. The example binding's `snippets_commit` is the commit before this snippet's
own (a binding can't name the commit that adds it); a binding written by the worker names a commit that
contains the snippet.
