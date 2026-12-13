# kitti-txt-boxes-tiff-grid-krokicki-243

Reads **box tables in the KITTI object-label layout** as label planes: a headerless text file per image with one
row per box,

```
type truncated occluded alpha left top right bottom height width length x y z rotation_y
Cell 0 0 0 900 293 975 361 0 0 0 0 0 0 0
```

Each file is rasterised (`uint16`, filled boxes, 0 background) on the pixel grid of **the TIFF with the same
stem**, which the binding names in `params.images` and which may live in another zip or folder than the tables
(BBBC042: `positions.zip::positions/462.txt` and `images.zip::images/462.tif`). The table holds no image size,
so a plane cannot be made without its image.

The other box snippets each expect another layout: `tiff-yolo-boxes-stems` YOLO rows (5 fields, fractions of
the image) beside a same-stem TIFF in the same folder, `tiff-jpeg-voc-zip-glob` Pascal VOC XML, the `csv-*`
ones tables with a header.

- **URLs.** `urls` are the tables and `params.images` the images. Each entry is a plain file, a zip member
  `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob over an HTTP directory index
  `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`), expanded with `io.expand`. A glob's matches
  under a `__MACOSX/` folder or named `._*` are left out: they are the AppleDouble sidecars macOS's Archive
  Utility adds for every member (`__MACOSX/positions/._462.txt`), binary files that a pattern such as `*.txt`
  matches. A sidecar named without a glob is read, and fails as "not a text file".
- **Pairing.** A table belongs to the image with its **stem**: the file name without its folder and last
  extension (`462`). Within the tables, and within the images, a stem must be one file's. The two sets must
  have the same stems; if not, `open_array` raises and lists the images without a table and the tables without
  an image. An image without a table is not taken for an image without boxes: nothing says so.
- **Planes and their order.** One plane per image, **in the order of the images**: each glob's files sorted
  by url without the extension, then the extension, as strings (`1, 10, 100, 1000, ...`), several entries
  concatenated in binding order. That is how `tiff-jpeg-voc-zip-glob` orders the same urls as a raw array, so
  write `params.images` exactly as that raw's `urls` and the label has its raw's planes by construction. The
  order of `urls` plays no part. A single image is `yx`; several are `zyx`.
- **Grid.** Every plane takes its height and width from the header of its own image, a single-page `YX` or
  `YXS` (RGB) TIFF; no pixel is decoded. All images of one array must have the first one's size; another
  raises at `read` and names the file.
- **Rows.** Exactly 15 whitespace-separated fields; blank lines are skipped, a UTF-8 BOM and CRLF are accepted.
  Fields 2-15 must be numbers and fields 5-8 whole numbers. A row with another number of fields (a KITTI
  results file has a 16th, the score; a YOLO row has 5) raises with its line number. A file without rows is an
  **all-background plane**.
- **What the columns mean, and how that is checked.** Only field 1 (`type`) and fields 5-8 are used. They are
  read as `left top right bottom`, **0-based pixel indices with the far ones included**: the box covers
  columns `left..right` and rows `top..bottom`. Every row is checked against its own image:
  `0 <= left <= right <= X-1` and `0 <= top <= bottom <= Y-1`, else the read raises with the row and the
  image's size. BBBC042's deposit does not document its columns, and this is what its files show (all 14,989
  rows of the 1,117 tables, each against its own 990x708 image):
  - every row passes that check; `left` and `top` reach 0 (345 and 409 rows) and `right` and `bottom` reach 989
    and 707 (301 and 332 rows) and never 990 or 708. Corners that stop at `X-1` as often as they start at 0 are
    indices of the last pixel, not edges after it, hence the inclusive far corner;
  - they are not `x y width height`: `left + right` exceeds 989 in 7,330 rows;
  - field 2 is 1 in 623 rows, and each of them has a box on the image border: KITTI's `truncated` (the object
    leaves the image). Fields 3, 4 and 9-15 are 0 throughout;
  - drawn over images/462.tif, each of the 20 boxes frames one dark, star-shaped cell.
- **Boxes** (`boxes` and `classes`, both needed):
  - `classes`: every row type whose boxes are painted. A row of a type that is not listed raises and lists the
    types of its file with their row counts, so a type the record does not know is found, not dropped. Without
    `classes` the error lists the first table's types.
  - `boxes: instance`: each box is filled with its 1-based row number in its file (blank lines not counted);
    ids restart in every plane. `boxes: semantic`: with the 1-based position of its type in `classes`.
  - Boxes are painted largest first, so where two overlap the smaller one is on top (of two of one area, the
    later row). An overlapped pixel carries one id; the other box's claim to it is lost.
- **The labels are boxes, not masks**: where a box was drawn around a cell, not the cell's outline. Whether a
  binding may call that `instance` is a human's decision (see the example binding's `reasons`).
- **Access.** `plane`: a region of a plane costs its table and its image's header. Both are read through
  `io.open`; a deflated zip member raises `NeedsFetch` and is staged whole with `io.fetch`, so the header of a
  deflated image costs that image (the same staged file the raw array then reads, fetched once).
  `open_array` lists both sets and reads the first table and the first image's header; the others are read
  when `read` asks for their plane. The last painted plane is kept.
- **dtype.** `uint16` (more than 65,535 rows in a file raise). **Voxel size:** `None`: the table has none and
  TIFF resolution tags describe print size.

## How the params are chosen

- `images`: the `urls` of the raw array the label pairs with, copied. A set that does not pair is answered with
  the stems that are left over on either side.
- `boxes`: `instance` for one id per box, `semantic` for one id per type.
- `classes`: from the record's classes; leave it out (or get it wrong) and the error names the types the table
  holds with their row counts.

No param needs `harness describe`.

## Known limits

- KITTI's `DontCare` rows (regions to ignore) are not special: listed in `classes` they are painted like any
  type, not listed they raise.
- Boxes with fractional corners (as in the KITTI benchmark's own labels) raise: nothing here says which pixels
  half a pixel covers.
- `truncated`, `occluded` and the 3D fields are not read into the labels.
- Images are TIFF only; no multi-page, planar (`SYX`) or multi-series TIFF.
- The pairing is by stem alone: `a/1.txt` pairs with `b/1.tif` whatever the folders are, and a wrong pair of
  the same size whose boxes happen to fit gives boxes in the wrong place.
- Two rows with the same box leave the earlier one without a pixel (BBBC042 has none).
- Tested on deflated zip members. Stored members, plain URLs, a single file, grey images, empty tables,
  `semantic`, the sidecar filter and the refusals were exercised on synthetic files only.

## Example

`examples/bbbc042-rat-astrocytes-brightfield.yaml`: BBBC042, brightfield images of rat brain
sections with a box around each annotated astrocyte. The raw is `images.zip::images/*.tif` read by
`tiff-jpeg-voc-zip-glob` (`zcyx`, 1117x3x708x990 `uint8`); the label is `positions.zip::positions/*.txt`
(`zyx`, 1117x708x990 `uint16`, `boxes: instance`, `classes: [Cell]`). The files are numbered 1 to 1120 without
200, 639 and 1050, the same 1,117 stems in both zips. Every table has between 1 and 34 rows (14,989 in all);
2,759 pairs of boxes overlap, in 818 of the planes, and no box is left without a pixel. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
