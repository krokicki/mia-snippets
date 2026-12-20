# png-yolo-boxes-zip-canvas-zero-area-i1668

Reads a YOLO **detection** set from one zip, `<dir>/images/<stem>.png` with `<dir>/labels/<stem>.txt`, when its
PNG images **differ in height and width** and neither their names nor anything else short of their headers
tells the sizes. One array is either

- **the images** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; an RGB PNG's samples
  are the c axis (`zcyx`, c = R, G, B), a grey PNG has none (`zyx`); `uint8`; or
- **their box tables** (`boxes: instance | semantic`): for each of the same images, the rows of its label file
  `class x_center y_center width height` painted on that image's own grid (`zyx`, `uint16`, 0 = background).

An array has one shape, so every image, and its boxes, is placed unchanged at the **top left of a plane of
`canvas: [Y, X]`**; the plane beyond the image is 0 in the raw and in the label. Nothing is scaled.

It supersedes `png-yolo-boxes-zip-canvas-i562` and reads what that one reads, with the same params. It differs
in two things:

- **a row without area** (a width or a height of 0) no longer stops the open: it is left out and declared
  (`zero_area_rows`), as `png-yolo-boxes-zip-overhang-i587` does for sets of one shape;
- **measuring the canvas** asks the host for fewer requests, and a set too large for one job's byte cap is
  measured over several jobs (`measured`).

## Params

- **URL.** One url, the zip. The pattern for the images is a param, not a `::<glob>` part of the url (which
  raises): the zip is opened once, and `harness fetch` takes the one zip whole, after which nothing here costs
  a request.
- **`glob`** picks the **images**, also for a label array: an `fnmatch` pattern over member names (`*` also
  crosses `/`), e.g. `train/images/*.png`. The matches, sorted by member name, are the planes. Missing, or
  matching nothing, it raises with the zip's folders that hold `.png` members and how many
  (`train/images/ (13705)`).
- **`count`**: the number of images `glob` must match; open fails on another number.
- **`canvas: [Y, X]`**, how it is chosen. Open the array **without** `canvas`: `open_array` then reads the
  header of every matched PNG (its first 33 bytes; nothing is decoded) and, when the images differ, raises with
  the canvas to set and every shape with its image count, the most frequent first (40 shapes before the list is
  cut): `the 2937 images matching 'test/images/*.png' have 1956 shapes and an array has one shape: set
  params.canvas to [3211, 3198] ([Y, X]), the smallest canvas that holds them all, ... The shapes, [Y, X]:
  [2055, 2303] (83 images), [1004, 652] (76 images), ...`. Images of one shape open without `canvas`, at their
  own shape.
  **With** `canvas` the headers are not read at open (a raw reads its first image's, which says grey or RGB):
  each image is measured when its plane is read, and **one larger than the canvas raises there**, with its
  shape and the canvas that would hold it. So a canvas taken from the error above costs later jobs no header
  reads, and a canvas that was guessed is found out only by the plane that does not fit.
- **`measured: [N, Y, X]`**, for a set whose headers one job cannot read. `io` reads a remote file in 1 MiB
  blocks, so a header costs the block of the zip it lies in: about 1 MiB an image where the images are larger
  than that, which for many thousand images is more than a job's byte cap. The open without `canvas` reads the
  headers in the order the members lie in the zip, and when the cap ends it, the `BudgetExceeded` it raises says
  how far it came: `the job's byte cap ended the reading of the PNG headers after 5373 of the 13705 images ...
  Those 5373 are held by [3195, 3140] ([Y, X]). Open again with params.measured: [5373, 3195, 3140], the same
  glob and no params.canvas`. Copy that `measured` into the params and open again: the headers of the images
  that are left are read, and the open that reads the last one raises with the `canvas` that holds all of them
  (the larger of `measured`'s and its own). `measured` is not checked (the images it speaks of are not read
  again), it means nothing with another glob, and it is never part of a binding that opens: an open with it
  always raises, with the next `measured` or with the `canvas`.
- **Label files.** The table of `<dir>/images/<stem>.png` is `<dir>/labels/<stem>.txt`: the last `images`
  folder of the path becomes `labels` and the extension `.txt` (the rule Ultralytics loads a set by). The stem
  is the file name up to its last dot. A raw and a label with the same `glob` therefore hold the same images in
  the same order; nothing is paired by position. An **empty table is an all-background plane**. An image whose
  table is missing raises at open, naming the images: a missing file is not taken for an empty one.
- **`boxes`** and **`classes`** (both required for a label array, `classes` refused for a raw).
  - `classes`: the class names in class id order, the first is id 0. The tables hold ids only. A row whose id
    is past the list raises with the ids found and their box counts, and so does `boxes` without `classes`;
    both say what a `classes.txt` or a `.yaml` with `nc`/`names` in the zip states, or that the zip has neither.
    Then the names come from the record's text, and the binding says so.
  - `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane);
    `boxes: semantic` fills it with class id + 1 (its position in `classes`, from 1).
  - A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to
    pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are rounded
    decimals), then **clipped to its own image**, whose size is read from that image's header when the plane is
    read. Boxes are painted largest first, so where two overlap the smaller one is on top (file order breaks
    ties).
- **`zero_area_rows`** (label arrays): how many rows of the array's tables have a width or a height of 0. Such
  a row is a box without area: it covers no pixel and is **left out, the other rows keeping their row numbers**
  (the instance ids of a table with such a row have a gap there). Open reads every table and raises on another
  number than the declared one (default 0), listing every such row with its table, row number and numbers and
  the number to set: `params.zero_area_rows is None, but the 13705 tables hold 1 row(s) with a width or a height
  of 0, among 109879 rows: train/labels/palmaceae_EFI_40x_crop-9-1.txt row 32 (class 6, x_center 0.493992,
  y_center 0.499743, width 0.0, height 0.000515). ... Set params.zero_area_rows to 1`. So no row is left out
  unseen, and a zip whose tables changed is noticed.

No param needs `harness describe`: each is chosen from the listing of the zip (`glob`, `count`), from the
record's text (`classes`, `boxes`) or from this snippet's own errors (`canvas`, `measured`, `zero_area_rows`,
and the folders and class ids where `glob` or `classes` do not fit).

## What is checked, and when

- **At open**, for every table of the matched images: it is text, every row has five fields (a row with more is
  a polygon or an oriented box and raises), the class is a whole number within `classes`, the centre lies in
  0..1 and width and height in 0..1 (numbers above 1 are pixels, not fractions, and raise; so does NaN), and
  the rows with a width or height of 0 are as many as `zero_area_rows` says. A box can therefore reach past its
  image by at most half its own size, which is clipped.
- **At read** (they need the image's size): the image fits the canvas, a raw's images are all grey or all RGB,
  the decoded image has its header's shape, and every box with an area keeps at least one pixel on its image.

## Cost

- **Access** is `plane`: one image is one plane (all of its `c`); the last decoded plane is kept. A label plane
  is painted from the rows read at open and costs its image's header (one 1 MiB block of the zip, already there
  when the raw's plane was read in the same job).
- **With `canvas`**, opening costs the zip's directory, a raw's first header and a label's tables, which are
  read in one long read where they lie together. A raw plane is its member from local header to end in one
  read.
- **Without `canvas`**, opening costs the block of every header, and no other block: the headers are taken in
  zip order, 256 images at a time, and the blocks of each lot are asked for together through `io.read_many`,
  adjacent blocks in one request (up to 8 MiB) and four requests at once. A harness without `read_many` gets
  the same blocks as one read per run of adjacent blocks. `png-yolo-boxes-zip-canvas-i562` asked for each block
  in a request of its own, and it is the requests that a host like Zenodo limits.
- A zip that `io` already holds whole is read in place, and a server without Range has it staged whole with
  `io.fetch`.
- **dtype.** `uint8` images, `uint16` labels. **Voxel size:** `None`; the tables carry none and a PNG's `pHYs`
  chunk is not read.

## Known limits

- **A header still costs a 1 MiB block.** `io` has no shorter read, so measuring a set of N images larger than
  1 MiB each costs about N MiB, and a job's byte cap decides how many jobs that takes (`measured`). The zip is
  not read faster than its host answers: Zenodo refused (429) about half of the requests of four connections
  and served 35 to 110 a minute.
- **The canvas is padding, not data.** A plane beyond its image is 0 in raw and label, and a crop drawn there is
  empty; the smaller an image is against the canvas, the more of its plane is. The planes say nothing of where
  an image ends: its size is in its PNG header only. A crop sampler that draws places evenly over a plane
  rejects the empty ones by their content, each at the price of the plane's image.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- With `canvas`, an image that does not fit, a grey image among RGB ones, or a box with an area but without a
  pixel on its image is an error of the `read` that meets it, not of open.
- A box that reaches past its image is clipped without a report (up to half its size, see above); how many do
  is not counted, since that would take every image's header.
- An image without a `.txt` raises (for a label array); the YOLO habit of leaving out the table of an image
  without objects is not read as background. An image that is not under an `images/` folder has no table.
- PNG only: 8-bit grey or 8-bit RGB. Palette, alpha and 16-bit PNGs raise, naming the kind; grey and RGB images
  cannot share a raw array. YOLO polygon (segmentation), oriented-box and pose rows and tables in pixels are not
  read. More than 65,535 rows in a table raise. A zip inside a zip is not read.
- Instance ids are row numbers per table: ids restart in every plane.
- Tested on real data on deflated RGB members and stored and deflated tables in plain zips at Zenodo. Stored
  image members, a harness without `read_many`, a zip held whole, `measured` over several opens of a small byte
  cap, empty tables, overlapping boxes and the refusals were exercised on synthetic zips over the harness's
  local range server, raw and label planes compared with a second implementation.

## Example

`examples/zenodo-8108445-mediterranean-pollen-detection.yaml`: three zips at zenodo.org (test 3.9 GB, val 3.9 GB,
train 18.3 GB), light-microscope crops of pollen grains of eleven taxa as `<split>/images/<stem>.png` (deflated
8-bit RGB PNGs, 0.17 to 4.7 MB) with one box table each as `<split>/labels/<stem>.txt`. Bound as three `zcyx`
raws, one per zip, each with a `boxes: instance` and a `boxes: semantic` label on the same planes.

Measured and read while testing (2026-12-19, `harness smoke` under a byte cap of 5 GB a job):

- **Canvas.** An open without `canvas` read every PNG header of each zip. test: 1,956 shapes, canvas
  `[3211, 3198]` (the value the issue gives for it), 2.7 GB of blocks in about 18 minutes (the run was stopped
  once by the test's own time limit and went on from the blocks it had; `png-yolo-boxes-zip-canvas-i562` took 36
  minutes). val: 1,932 shapes, canvas `[3103, 3084]`, 2.70 GB in 12 min 14 s. train: three jobs, each ended by
  the cap or by the last image: 5,373 images held by `[3195, 3140]` (19 min), then with `measured: [5373, 3195,
  3140]` 10,720 images held by `[3258, 3147]` (13 min 48 s), then with `measured: [10720, 3258, 3147]` the last
  2,985 and the canvas `[3258, 3212]` (7 min 48 s, 2.79 GB): 41 minutes and 12.8 GB in all, where one request a
  header was estimated at 2.8 hours. Every header was 8-bit RGB. The most frequent shapes are the same in the
  three zips (2055x2303, 1943x2247, 1004x652, 1811x1286, 1764x1620, 2272x1024), so an image of
  those fills 6% to 46% of its plane and the rest is padding.
- **Tables.** Opening the label arrays read all 2,937 + 2,937 + 13,705 tables. The train tables hold 109,879
  rows, one of them without area (`train/labels/palmaceae_EFI_40x_crop-9-1.txt` row 32, width 0.0, height
  0.000515): without `zero_area_rows` the open raises with that row, with `zero_area_rows: 1` it opens, and that
  table's plane holds the 35 other row numbers. test and val hold none.
- **Planes against a second reading** (`io.fetch` of `<zip>::<member>`, `imagecodecs.png_decode`, the rows painted
  by another implementation): raw, instance and semantic planes were equal, and 0 beyond the image, for
  `test/images/platanus_EFI_40x_crop-18-15_t_t.png` (z 2005, 441x680, the record's sample, values 139..232, 5
  boxes of class 8), `test/images/pinus_EFI_40x_crop-6-13.png` (z 1567, 1764x1619, 6 boxes of class 3),
  `train/images/palmaceae_EFI_40x_crop-9-1.png` (z 6404, 1942x2247, 36 rows of class 6) and
  `train/images/pinus_EFI_40x_crop-10-22.png` (z 6542, 1764x1620, 4 boxes of class 3). Row 3 of the last one does
  reach past its own image (x 1215..1701 on 1620 columns) and is clipped at the image's edge; measured on its
  own grid it is 81 px over, not the reach to x 2419 that a reading on the first image's grid gave.
- **Smoke** of the example binding: `ok`, raws `[2937, 3, 3211, 3198]`, `[2937, 3, 3103, 3084]` and `[13705, 3,
  3258, 3212]`, six labels on the same planes, 16.6 MB, 9 s; its only warnings are that a label's `uint16` is not
  the record's `unknown`.
- **Crops and padding.** `harness crop --n 8` made 8 crops (planes z 1190, 1345 and 2879 of the test raw and z 2933 of
  the val raw, four placed on an annotation and four at random) and rejected 12 draws by their content, which is what a draw
  in the padding is; of the 8 crops kept, the share of zero pixels in the raw is 0 to 6%. So crops are not
  padding, at the price of more than one plane read for a crop.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
