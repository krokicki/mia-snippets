# tiff-yolo-boxes-zip-pair-i536

Reads a set of 2D files as one array, one file per z plane (`z` is kept for a single file), where the images and
their box tables are **members of two different zips** (or of two folders of one zip, or two HTTP directories):

- **images** (no params): single-page TIFF, grey (`zyx`) or RGB with the samples kept as `c` (`zcyx`, c = R, G,
  B), in the file's dtype; or
- **YOLO box tables** (`boxes` set): text, one `.txt` per image, one row per box,
  `class_id x_center y_center width height`, the four numbers as fractions of the image width and height.
  Rasterised to `zyx`, `uint16`, 0 where no box is.

```
Images.zip::Images/BN53.tif        Labels.zip::Labels/BN53.txt     0 0.46983 0.55658 0.12731 0.16628
Images.zip::Images/BN627 .tif      Labels.zip::Labels/BN627.txt    0 0.54042 0.34007 0.09527 0.12356
```

A YOLO table has no size of its own and names no image. `tiff-yolo-boxes-stems` looks for the TIFF in the
table's own zip folder, `yolo-txt-boxes-image-url` takes an image url per table but reads JPEG headers only, and
`tiff-yolo-boxes-rar5-krokicki-149` has the two-archive pairing for RAR 5 archives. This snippet is given the
images' urls as a param and pairs by file name.

## Planes and pairing

- **URLs** are plain files, zip members `<zip url>::<member>`, zip member globs `<zip url>::<pattern>` or globs
  over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`), expanded with
  `io.expand`.
- **Image array.** All files of the urls together are sorted by the url without its last extension (then the
  extension), as strings, whatever the order of the urls: `BN00`, `BN02`, ..., `BN626`, `BN627 `, `BN628`, ...,
  `BNMN99`. That is the order of `tiff-yolo-boxes-stems`, so a raw bound with either pairs with a label of this
  snippet. z is a stack of independent images, not depth.
- **Table array.** `urls` are the tables and **`images` are the urls of the images they were drawn on**,
  normally copied from the raw the label pairs with. The planes are those images, in the image array's order,
  and plane k is the table of image k. A table belongs to the image with the same **file name stem**: the name
  without directories and without its last extension, **with the blanks around it dropped**, so
  `Labels/BN627.txt` is the table of `Images/BN627 .tif`. The folders and the zips of the two do not matter.
- **One to one.** Every image must have exactly one table and every table an image. Otherwise open raises and
  names the files of each kind (images without a table, tables without an image, files that share a stem), so a
  missing file cannot shift z. A `.txt` that is no table (`classes.txt`, a file list) or an image without a
  table has to be left out by the globs.

## Boxes

- A box spans `(x_center ± width / 2) * X` and `(y_center ± height / 2) * Y` pixels. Each edge is rounded to the
  nearest pixel boundary (a half up), so a pixel is painted when its centre lies in the box. A box thinner than
  one pixel keeps the pixel its middle lies in.
- **A box past the image's edge is clipped** to the image (an object the frame cuts, boxed at its full size). A
  box with no part on the image, without area, or with a number that is not finite raises with its file and
  line: it is what pixel coordinates read as fractions give.
- `boxes: instance` fills each box with its 1-based row number among its table's boxes (blank lines are not
  counted; ids restart in every plane). `boxes: semantic` fills it with its class id + 1.
- Boxes are painted largest first (by the pixels they cover), so where two overlap the smaller one is on top; of
  two equal ones the later row. An overlapped pixel carries one value.
- A table without rows is an all-background plane. A row that is not five fields, or whose class id is not a
  whole number, raises with file and line. A UTF-8 byte order mark and `\r\n` line ends are read.
- **The labels are boxes, not masks.** A plane says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Voxel size** `None`: TIFF resolution tags describe a print size and a table has none. **Access** `plane`.

## Choosing params

No param needs a look into the files with another tool: the record, the listing (`harness list`) and this
snippet's errors give them.

- **`boxes`**: `instance` or `semantic`, from what the label is to say; one raw can have a label of each. Left
  out, the array is the images, and a url that is no TIFF raises and says so.
- **`classes`** (with `boxes`, required): the class names in class id order, the first is id 0, from the record
  (`obj.names`, a data yaml, the deposit's description). The tables hold ids only. A row whose id has no name
  raises with the ids its table uses.
- **`images`** (with `boxes`, required): the urls of the raw array the label pairs with, as a list (one url may
  be given as a string). Left out, the error says what it takes; when tables and images do not pair, the error
  names the unpaired files, which is what the globs then have to leave out.
- **`shape`** (with `boxes`, optional): `[rows, columns]` of the images, for a set whose images all have one
  shape. The label is then painted without reading any image: only the listings and the tables are asked for.
  Its numbers are the y and x of the raw array (`harness smoke` reports them, and refuses a label whose shape
  is not its raw's). **It is a statement of the binding, not checked by this snippet**: say in the reason why
  all images share the shape (every header read, or equal file sizes of uncompressed TIFFs with the headers of
  some). An image of another shape would get its boxes on the wrong grid; the image array notices such a file
  when it reads it (below), so a crop of raw and label fails there, but a reader of the labels alone is not
  told. Without `shape` each plane is painted on the grid of its own image's TIFF header and an image that
  differs from the first raises at `read`.

## Cost

- Every file is taken whole with `io.fetch` and kept in the dataset cache: a zip member up to 8 MiB is one
  request, and a file fetched once is not asked for again, by any array of the job or by a later job with the
  same cache (`harness fetch` stages the urls of raw and labels; a job without the host then reads everything
  this snippet asks for, as the tests ran it). A deflated member cannot be read in part, which is why an image
  is staged even for its header.
- `open_array`: the listings its urls (and `images`) need, and the first file. For images that is the first
  TIFF; for tables the first table, and without `shape` the first image, the same file the raw's open staged.
- `read` of an image plane stages that file. Uncompressed contiguous strips (the example) are memory-mapped, so
  a region reads its own rows of the staged file; a compressed TIFF is decoded whole and kept while its plane
  is read. Each file's shape and dtype are checked against the first before its pixels are read.
- `read` of a table plane fetches its table (some hundred bytes) and paints the whole plane; the last plane is
  kept. Without `shape` it also needs its image for the header: free when the raw read that plane, as in every
  crop of a raw with its label, and the whole image (6 MB a plane in the example) for a reader of labels alone.
- On the example, `harness smoke` (raw and two labels with `shape`) fetched 7.2 MB: two zip directories, the
  first image and the first table.
- Waiting on a host's request limit (Zenodo answers 429 freely) is left to `io`, which waits as the host asks.

## Known limits

- `shape` is not checked against the images (above).
- One array has one shape: images of another shape are bound as an array of their own, by globs that tell the
  names apart. Shapes are not listed; an array learns of a differing image when `read` meets it.
- Pairing is by file name stem only. Two images (or two tables) with one stem in different folders raise; they
  need narrower globs, one array per folder. Stems are compared exactly but for the blanks around them: `a.tif`
  and `A.txt` do not pair.
- A missing table is an error, not an empty plane: a set that leaves out the tables of images without objects
  is not read by this snippet as it is.
- Images: single-series, single-page `YX` or `YXS` TIFF; no palette, planar (`SYX`) or multi-page TIFF, no
  JPEG or PNG, no pyramid levels. An RGBA TIFF reads as `zcyx` with four samples.
- YOLO variants with more than five fields per row (confidence, polygons, oriented boxes, track ids) raise.
  More than 65,535 boxes in one table raise. `classes.txt` / data yaml files are not read.
- Clipping has no bound: a table drawn slightly off its image is clipped like an object the frame cuts.
- Stored zip members, plain urls, grey and big-endian 16-bit images, compressed TIFFs, empty tables, clipped
  boxes and every error were exercised on hand-made files only; the example is deflated members of two zips,
  uncompressed RGB `uint8`, no empty table and no box past an edge.

## Example

`examples/zenodo-14947933-crcn-ne-micronucleus-lymphocytes.yaml`: Zenodo 14947933, binucleated lymphocytes of
the cytokinesis-block micronucleus assay. `Images.zip` (5.34 GB) holds 889 deflated TIFFs in `Images/`,
`Labels.zip` (234 kB) 889 deflated YOLO tables in `Labels/`. What was found while testing:

- **Listings.** The stems of the two folders are the same 889 but for one: `Images/BN627 .tif` (a blank before
  the extension) against `Labels/BN627.txt`. It is plane 420, between `BN626` and `BN628`; `BN53` is plane 320.
- **Images.** The zip's directory gives every one of the 889 members 9,437,492 bytes uncompressed. The headers
  of `BN00.tif`, `BN53.tif` and `BN627 .tif` were read: RGB `uint8`, 1536 x 2048, uncompressed, 10 contiguous
  strips after a 308-byte header (308 + 1536 * 2048 * 3 = 9,437,492). The other 886 headers were not read:
  Zenodo answered most requests of the test with 429. The binding states `shape: [1536, 2048]` on the equal
  sizes; a 2048 x 1536 image of the same size is what that leaves open, and the raw array would raise on it.
- **Tables.** All 889 were read: 1,419 rows of five fields, 1 to 6 a table, no empty table; class ids 0 (600
  rows), 1 (347) and 2 (472), which are BN, BNMN and MN of the record (the `BN<n>` tables hold 581 rows of id
  0 and two others, the `BNMN<n>` tables 346 of id 1, 471 of id 2 and 19 of id 0). No box reaches past its
  image.
- **Every label plane was compared.** All 889 planes of the `instance` and of the `semantic` label, read through
  this snippet (the harness loader, the real `io`, the example's urls and params), equal a rasteriser written
  apart that tests pixel centres against the box edges; no box is hidden by another. 256 x 256 region reads
  equal the same cut of the whole plane. Without `shape`, the planes of `BN53` and then `BN627` (each on its own
  image's header) are the same.
- **Raw planes** 320 (`BN53`) and 420 (`BN627 `) equal `tifffile`'s reading of the same members, whole and by
  region; `BN53` has the record's range 0..225. Drawn over these two images, the boxes of `Labels/BN53.txt` and
  `Labels/BN627.txt` lie around the binucleated cell of each.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
