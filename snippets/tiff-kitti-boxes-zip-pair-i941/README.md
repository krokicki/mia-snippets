# tiff-kitti-boxes-zip-pair-i941

Reads the **KITTI-style box tables** of a set of TIFF images as one label array, one table per z plane, where
the tables and the images are **members of two different zips** (or of two folders of one zip, or two HTTP
directories). A table is a text file without a header, one per image, one row per box, 15 fields separated by
blanks: a class name and 14 numbers.

```
images.zip::images/462.tif     positions.zip::positions/462.txt     Cell 0 0 0 900 293 975 361 0 0 0 0 0 0 0
images.zip::images/1.tif       positions.zip::positions/1.txt       Cell 1 0 0 0 641 74 707 0 0 0 0 0 0 0
```

| field | KITTI's name | here |
|---|---|---|
| 1 | type | the class name, a word (`Cell`); a number in its place raises |
| 2, 3, 4 | truncated, occluded, alpha | numbers, read and not used |
| 5, 6, 7, 8 | left, top, right, bottom | the four corners of the box, whole pixel indices of the image; `order` names them |
| 9 to 15 | height, width, length, x, y, z, rotation of a 3D box | numbers, read and not used |

It reads the tables only. The images are read by a TIFF snippet (`tiff-rgb-zip-sizes-glob-i412` in the example);
this snippet takes their urls to order its planes and, without `shape`, reads their headers for the grids.

The catalog's other readers of one box table per image take five-field rows: a class index and pixel corners
(`jpeg-corner-boxes-txt-zip-glob-i502`, JPEG images) or a YOLO centre and size as fractions
(`tiff-yolo-boxes-zip-pair-i536`). Both raise on the first row of these tables.

## What it returns

- Axes `zyx`, `uint16`, 0 where no box is. **Voxel size** `None`: a box table has none. **Access** `plane`.
- **Planes.** `urls` are the tables and **`images` are the urls of the images they were drawn on**, copied from
  the raw array the label pairs with. The planes are those images in the order of the urls: each url in list
  order, a glob's files sorted by name as strings (`1`, `10`, `100`, `1000`, `1001`, ...), which is how `io.expand`
  gives them and how `tiff-rgb-zip-sizes-glob-i412` arranges its planes. Plane k is the table of image k. z is a
  stack of independent images, not depth.
- **Pairing.** A table belongs to the image with the same file name stem (the name without folders and without
  its last extension): `positions/462.txt` with `images/462.tif`, whatever zips and folders the two are in.
  Every image must have exactly one table and every table an image. Otherwise open raises and names the files
  of each kind (images without a table, tables without an image, files that share a stem), so a missing file
  cannot shift z.
- **Sidecar files.** Members under `__MACOSX/` and files named `._*`, which macOS adds to a zip, are passed
  over among the tables and among the images, so a glob that matches them (`*.txt`) reads the same array.
- **Grid.** A table is painted on `shape` where the binding states it, otherwise on the height and width its
  own image's TIFF header gives; an image whose grid is not the first image's raises at `read`.

## Boxes

- **`order` says which of the four corner fields is which.** The file does not. KITTI's own order is
  `x_min y_min x_max y_max` (left, top, right, bottom).
- **A corner is a pixel index, and a box covers its minimum and its maximum pixel both**: `900 293 975 361` in
  KITTI's order is columns 900..975 and rows 293..361, 76 by 69 pixels. In the example the largest corners are
  989 and 707 on images of 990 by 708, the last column and row and never one past them, which is what indices
  give and boundaries between pixels do not. A box whose minimum equals its maximum is one pixel wide.
- Corners must be whole numbers (`28` or `28.0`). A corner with a fraction raises: KITTI's own tables have
  them, and this snippet does not decide which pixels such a corner covers.
- **Clipping.** The part of a box past the image's edge is dropped and the part on the image is filled. A box
  with nothing on the image, or with a minimum above its maximum, raises: it is what a table drawn on another
  grid, for another image or read in a wrong order gives. The error states the box, the ranges of the table's
  four corner fields and the orders that fit it.
- `boxes: instance` fills each box with its 1-based row number in its table (blank lines are not counted; ids
  restart in every plane). `boxes: semantic` fills it with the 1-based position of its class name in `classes`.
- Boxes are painted largest first, by the area left after clipping, so where two overlap the smaller one is on
  top; of two equal ones the later row. An overlapped pixel carries one value, and a box that others cover
  completely is not in the plane.
- A table without rows (empty, or blank lines only) is an all-background plane. A row that is not 15 fields, a
  number in the place of the class name, or a field after it that is not a finite number raises with the file
  and line. A UTF-8 byte order mark and `\r\n` line ends are read.
- **The labels are boxes, not masks.** A plane says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.

## Choosing params

No param needs a look into the files with another tool: the record, the listing (`harness list`) and this
snippet's errors give them.

- **`images`** (required): the urls of the raw array the label pairs with, as a list in the raw's order (one
  url may be given as a string). Left out, the error says what it takes. When tables and images do not pair,
  the error names the unpaired files, which is what the globs then have to leave out; when a file is named by
  `urls` and by `images` both, the error says that `urls` are the tables only.
- **`boxes`** (required): `instance` or `semantic`, from what the label is to say; one raw can have a label of
  each. Left out, open raises with the class names of the first table and their row counts.
- **`order`** (required): the names `x_min`, `y_min`, `x_max`, `y_max` in the order fields 5 to 8 stand in.
  Leave it out and open raises with the ranges of the first table's four fields and the orders (of the 24) in
  which every one of its rows lies wholly on its image; where there is none, the orders in which every row
  keeps a pixel of the image once it is cut at the edges. One order left: that is it. Several left (square
  images, or boxes far from the edges): the table cannot decide; it is KITTI's order where the deposit says the
  tables are KITTI's, otherwise what the deposit documents or what puts the boxes on the objects of the image,
  and the binding's reason says which evidence it is. No order left: the table was drawn on another grid or
  belongs to another image, and no `order` reads it.
- **`classes`**: the class names as the tables write them (field 1, compared exactly), from the record or from
  the error that `boxes: semantic` without `classes` raises (the names and row counts of the first table).
  Required for `semantic`, whose value is the 1-based position in this list; in `instance` mode it may be left
  out, and then any name is taken. With it, a row whose name is not in the list raises at `read` with the names
  its table uses.
- **`shape`** (optional): `[rows, columns]` of the images, for a set whose images all have one shape. The label
  is then painted without reading any image: only the listings and the tables are asked for. Its numbers are
  the y and x of the raw array (`harness smoke` reports them, and refuses a label whose shape is not its
  raw's). **It is a statement of the binding, not checked by this snippet**: say in the reason why all images
  share the shape. An image of another shape would get its boxes on the wrong grid; a raw snippet that checks
  each file it reads (as `tiff-rgb-zip-sizes-glob-i412` with `size` does) fails a crop there, but a reader of
  the labels alone is not told. Without `shape` each plane is painted on the grid of its own image's header.
- **`count`**: the number of tables the urls name, from a complete listing. Open raises on another number,
  giving the number it found.

## Cost

- Every file is taken whole with `io.fetch` and kept in the dataset cache: a small zip member is one request,
  and a file fetched once is not asked for again.
- `open_array`: the listings its urls and `images` need (a zip's directory each) and the first table; without
  `shape` also the first image, whole, for its header (a deflated zip member cannot be read in part; it is the
  file the raw array reads for the pixels).
- `read` of a plane fetches its table (some hundred bytes) and paints the whole plane; the last plane painted is
  kept, and a read returns a copy. Without `shape` it also fetches the plane's image for the header: free where
  the raw read that plane, as in a crop of raw and label, and the whole image (1.7 MB a plane in the example)
  for a reader of the labels alone, such as a filter that looks for labelled planes.
- On the example, `harness smoke` (the raw and the label with `shape`) fetched 3.3 MB: two zip directories, one
  image and one table.

## Known limits

- `shape` is not checked against the images (above).
- **A table that fits its image's grid but belongs to another image is not noticed.** Only corners that are no
  box on the image raise. `order` is checked against the first table at open and against every other table
  only where a row is no box on its image; a wrong order that fits is painted.
- Clipping has no bound: a table drawn slightly off its image is clipped like an object the frame cuts.
- One array has one shape: tables whose images have another shape are bound as an array of their own, by globs
  that tell the names apart. Shapes are not listed; without `shape` an array learns of a differing image when
  `read` meets it.
- Pairing is by file name stem only, compared exactly: `a.tif` and `A.txt` do not pair. A missing table is an
  error, not an empty plane.
- Rows of exactly 15 fields: KITTI result files with a 16th field (a score), tables with a header or commas,
  and rows with a class index for the name are not read. Fractional corners raise. More than 65,535 boxes in
  one table raise.
- Images, where their headers are read: single-page TIFF. A multi-page TIFF raises.
- The fields that are not used are not checked beyond being numbers: nothing is made of truncated or occluded.
- Semantic mode with several class names, empty tables, clipped boxes, blank lines, a byte order mark, `\r\n`,
  an image of another shape and every error of a malformed row were exercised on hand-made files only; the
  example is deflated members of two zips, one class name, no empty table and no box past an edge.

## Example

`examples/bbbc042-rat-astrocytes-brightfield.yaml`: BBBC042, brightfield images of rat brain sections with
boxes drawn around astrocytes. `images.zip` (1.95 GB) holds 1,117 deflated TIFFs in `images/`, `positions.zip`
(697 kB) 1,117 deflated tables in `positions/`; each zip also holds 1,117 `__MACOSX/.../._<n>` sidecars. What
was found while testing, on both zips downloaded whole and read apart from the snippet:

- **Images.** Every one of the 1,117 TIFF headers was read: one page, RGB `uint8`, 708 x 990, uncompressed,
  2,103,480 bytes each. The binding states `shape: [708, 990]` on that.
- **Tables.** All 1,117 were read: 14,989 rows of 15 fields, 1 to 34 a table, no empty table, no blank line.
  The class name is always `Cell`; the corners are whole numbers; fields 3, 4 and 9 to 15 are 0 in every row.
  Field 2 is 1 in 623 rows, each a box that touches an edge of its image (KITTI's truncated; 727 more boxes
  touch an edge with 0).
- **`order: [x_min, y_min, x_max, y_max]`.** Not documented in the deposit as the record has it. Without
  `order` the snippet's error for the first table (`positions/1.txt`) lists this one order as the only one in
  which every row lies on its image: fields 5 and 7 reach 920 and 985, past the 708 rows. Over all tables
  field 7 is above field 5 and field 8 above field 6 in every row, fields 5 and 6 start at 0, and fields 7 and
  8 end at 989 and 707. Drawn over `images/462.tif`, the boxes lie around the astrocytes, and the two rows with
  field 2 = 1 are the two boxes the bottom edge cuts.
- **Every label plane was compared.** All 1,117 planes of the `instance` label, read through this snippet (the
  harness loader, the real `io`, the example's urls and params), equal a rasteriser written apart that tests
  each pixel against the corners; `semantic` planes of three tables likewise. Region reads equal the same cut
  of the whole plane. `positions/462.txt` and then `positions/1.txt` (planes 522 and 0) were read first, with
  `shape` and without it (each on its own image's header): the same planes.
- **Order of the planes.** The stems of the label's 1,117 planes equal those of the raw's urls in order, and
  raw planes 522 and 0, read through `tiff-rgb-zip-sizes-glob-i412`, are `images/462.tif` and `images/1.tif`.
- **Overlap.** Boxes of neighbouring cells overlap: 0.24 % of all pixels lie under more than one box, and carry
  the id of the smaller. None of the 14,989 boxes is hidden by others. 11.4 % of the pixels are labelled.
- `harness crop --n 4` on the example wrote four crops with their label; `harness verify` then reported only
  that the test's record file (the issue's Record block) names no licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
