# box-corners-json-tiff-grid-krokicki-230

Reads the **boxes of one box JSON file**, a dict of box id -> the four corner points of an axis-aligned box, as
instance ids filled onto the pixel grid of the TIFF the boxes were drawn on. Written for MultiOrg (Zenodo
14415968, `multiorg.zip`), a lung-organoid detection dataset whose every image directory holds one OME-TIFF and
one such JSON:

```json
{"0": [[344, 3648], [372, 3648], [372, 3688], [344, 3688]], "1": [[356, 2700], [444, 2700], [444, 2760], [356, 2760]], ...}
```

The file is nothing but that dict: no image size, no class, no wrapper. `roi-json-outlines-tiff-grid`, the
closest catalog snippet, reads a bare list of `{"type", "points": [[x, y], ...]}` entries and refuses it; the
catalog's other box readers take COCO, CSV, YOLO txt or XML.

It reads labels only. The image itself is read by a TIFF snippet (`tiff-zip-member-krokicki-17` in the example).

## urls

Two, in either order: the box JSON (the url whose name ends in `.json`) and the TIFF it was drawn on. Each is a
zip member (`<zip>::<member>`) or a plain URL; no globs. A file that `io.open` cannot read by range (a deflated
zip member, as both are in `multiorg.zip`) is staged whole with `io.fetch`, so the label costs its TIFF's bytes
(29 to 46 MB in MultiOrg) unless the same job has already staged it for the raw.

Only the TIFF's header is used: the label's `yx` shape is the ImageLength x ImageWidth of the first page, and
`voxel_size_nm` is the OME `PhysicalSizeY`/`PhysicalSizeX` of the first image (`None` when the TIFF is not an
OME-TIFF or states none). No pixel of the TIFF is decoded.

## What the numbers mean

- **A point is `[row, col]`**, that is `[y, x]`: the first number counts rows down from the top of the image,
  the second columns from its left, in pixels of the TIFF. This is not the `[x, y]` of most box formats. It is
  what the dataset's own `dataset-metadata.json` says (its schema names a point's numbers "x1, minimum row
  value" and "y1, minimum column value") and what the pixels say: see "How it was checked". The snippet reads no
  other order.
- **A box** is four points that are the four corners of one axis-aligned rectangle, in any order (MultiOrg
  writes `[r0, c0], [r1, c0], [r1, c1], [r0, c1]`). With corners at rows `r0 < r1` and columns `c0 < c1` it
  covers the pixels `[r0, r1) x [c0, c1)`: the corners are read as positions on the pixel grid's lines, as the
  catalog's other box snippets read corner boxes. A fractional edge is moved outwards (every pixel the box
  touches); MultiOrg's numbers are whole.
- **A box without a height or a width** (`r0 = r1` or `c0 = c1`: a line or a point, its corners coinciding in
  pairs) covers no pixel. It is not an error and its id stays unused. MultiOrg has them, lying on an edge of the
  image: `"101": [[0, 952], [0, 952], [0, 975], [0, 975]]` in `train/Macros/Plate_17/image_1`, 3 among the
  11,425 boxes looked at.
- **Instance ids.** The array is `yx`, `uint16`. A box is filled with **its key + 1**: the keys are the file's
  own box ids and start at 0, which is background here. Ids are not renumbered, so a file whose keys have gaps
  gives ids with the same gaps.
- **Overlap.** Boxes are painted largest first, so where two overlap the smaller one is on top; among boxes of
  one area the one with the higher id is on top. A box lying wholly under smaller ones leaves no pixel, so the
  ids that occur in the array can be fewer than the file's boxes.
- **An empty dict `{}`** is an image in which nothing was boxed: the label is all zero, not an error.
  `count: 0` states in the binding that it is meant.
- **The grid is checked at open.** A box that leaves the TIFF's grid (a negative number, a row beyond its
  ImageLength, a column beyond its ImageWidth) raises, naming the first such box, the span of all boxes and the
  grid, and saying so when the boxes would lie inside the image as `[col, row]` points. Nothing is clipped: such
  a file is not this image's boxes as `[row, col]`, and a human decides what it is. (A wrong pairing or a wrong
  point order between images of similar size can still pass this check; it only catches what leaves the grid.)
- **The labels are boxes, not masks**: the rectangle an annotator drew around an organoid, not its outline, and
  background 0 means "no box", not "no organoid". Whether a binding may call that `instance` is a human's
  decision (see the example binding's `reasons`).

## Params

- **`count`** (optional): the number of boxes the JSON must hold. Open fails on another number and says how many
  the file has, so a changed file is noticed instead of silently giving other instance ids. It counts every box
  of the file, those without a height or a width included. How to choose it: it is the number of keys of the
  JSON; without looking into the file, put any number and take the file's own from the open error.

No param selects the point order, the id rule or the overlap rule: they are the format's, stated above.

## Refused at open, with the reason

- urls that are not exactly one `.json` and one other file (the error names what was given); a second file that
  is not a TIFF;
- a JSON that does not parse, repeats a key, or is not a dict (a list is named as such: that is
  `roi-json-outlines-tiff-grid`'s format);
- a key that is not a whole number from 0 written in digits (the error lists the file's first keys), two keys
  that are the same number (`"1"` and `"01"`), or a key above 65534 (the ids are `uint16`);
- a value that is not four `[row, col]` points of finite numbers, or whose points are not the four corners of an
  axis-aligned box (a rotated quadrilateral, three distinct points, two opposite corners written twice): the
  error shows the value;
- a box that leaves the TIFF's grid; `count` not met.

## Access

`plane`. `open_array` reads the TIFF's header and parses the whole JSON (about 10 KB for 150 boxes); a read
paints only the boxes that meet the region asked for and costs no bytes. A whole plane is cheap (36.5 M `uint16`
pixels for a MultiOrg image), which lets `harness crop` search it for annotated pixels.

## How it was checked

On the record's sample image, `train/Normal/Plate_13/image_0` (5720 rows x 6384 columns, 151 boxes by annotator
A), and on a test image, `test/Normal/Plate_4/image_0` (5720 x 6385, 135 boxes, `_t0_A`):

- **Point order, on the pixels.** Organoids are textured objects on a smooth bright field, so the standard
  deviation of the raw pixels inside a box says whether the box frames one. Mean over the boxes, sample image:
  353 as `[row, col]`; 115 read as `[col, row]`; 170 with rows flipped, 198 with columns flipped; 83 for boxes
  of the same sizes at random places. Test image: 256 against 86, 100, 100 and 75. Drawn over a 900 x 900 window
  of the sample image, each of the 24 boxes read as `[row, col]` frames an organoid and those read as
  `[col, row]` frame empty background.
- **The grid.** Read as `[col, row]`, 2 of the sample image's 151 boxes would leave its 5720 rows (columns reach
  5762): the open check sees it on this image. Both files' boxes span rows 225..5295 and 258..5272, columns
  693..5762 and 721..5803, inside their grids.
- **The fill.** The whole plane of both images equals an independent per-pixel fill (the smallest box that
  covers the pixel, the higher id among equals); 300 random 256 x 256 reads, single rows and columns, stepped,
  reversed and empty slices equal the same region of the whole plane. All 151 and 135 ids keep pixels (6 and 1
  pairs of boxes overlap); the boxes cover 1.19 % and 1.40 % of the image. Both ways of reaching the files were
  run, staged whole and by range.
- **The archive's layout**, from the zip's directory: 411 image directories, each with exactly one `.tiff` and
  one box `.json` (train: 196 `image_N_Annotator_A.json`, 160 `..._Annotator_B.json`; test: 22
  `image_N_t0_A.json`, 33 `image_N_t0_B.json`). `A|B` names the one annotator of that image, so an image has one
  label, not two.
- **Other images.** For 75 of the 411 images (a seeded shuffle; all four subsets and both annotator suffixes:
  40 train/Normal, 5 train/Macros, 3 test/Normal, 27 test/Macros) the box JSON was fetched and the TIFF's
  ImageLength and ImageWidth were read from the first bytes of its zip member. Their grids are 5720 x 6385 (47
  images), 5720 x 6384 (13), 6240 x 6940 (6), 6240 x 5552 (6), 5721 x 6385 (2) and 6239 x 6940 (1). All 75 JSONs
  open through this snippet on a blank TIFF of their image's shape and equal the independent fill: 11,425
  boxes, every key `0..n-1` in file order, every number whole, one corner order, no empty file. No box leaves
  its grid; 3 have no height or width (above). Read as `[col, row]`, the boxes of 35 of the 75 files would
  leave their grid, so the open check catches a wrong point order on about half the images. The pixels of
  these images were not fetched (37 to 45 MB each), and the other 336 images were not looked at: Zenodo
  answered the survey's requests at about five a minute.

## Known limits

- One image per array: a binding of the whole dataset is one raw and one label entry per image (their shapes
  differ: 6384, 6385 and other widths occur).
- `[row, col]` only. A dict of corner boxes written as `[x, y]` needs another snippet; on an image that is not
  square this one usually refuses it at open, but it cannot tell on a square one.
- Fractional corners, corners in another order, keys with gaps, the empty dict and every refusal were tested on
  synthetic files only; MultiOrg's files as seen have whole numbers, one corner order and keys `0..n-1`.
- 336 of the 411 box JSONs were never read. A box over the edge of its image in one of them fails that label
  at open, which names the box; nothing is clipped without a human's decision.
- A multi-page TIFF gives the grid of its first page.
- A read with a slice step builds the region's bounding box first. The harness reads boxes.

## Example

`examples/zenodo-14415968-multiorg-lung-organoids.yaml`: the record's sample image and one test image as raws
(`tiff-zip-member-krokicki-17`), each with its box JSON as an instance label. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
