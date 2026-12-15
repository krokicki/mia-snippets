# tiff-yolo-boxes-image-urls-krokicki-445

Reads a set of files as one array, one file per z plane (`z` is kept for a single file). The files of one array
are either

- **images**: single-page TIFF, grey (`zyx`) or RGB with the samples kept as `c` (`zcyx`, c = R, G, B); or
- **YOLO box tables**: text, one row per box, `class_id x_center y_center width height`, the four numbers as
  fractions of the image's width and height. Rasterised to `zyx`, `uint16`, on the grid of the TIFF with the
  same stem among the images that `params.images` names **by url**.

The urls of an array, and the urls of `images`, are zip members, plain urls, or globs over a zip's members
(`<zip url>::<glob>`) or an HTTP directory index (`<dir url>/::<glob>`); `io.expand` resolves them. So the
tables and their images need not lie together: they may be members of two zips, which is what no other snippet
of the `tiff-yolo-boxes-*` family reads (`tiff-yolo-boxes-stems` looks beside the table,
`tiff-yolo-boxes-sibling-folder-krokicki-291` in the sibling `images` folder of the same zip,
`tiff-yolo-boxes-rar5-krokicki-149` in a second RAR 5 archive). The painting of the tables and the params
`boxes` and `classes` are those of that family.

It was written for `zenodo-14947933-crcn-ne-micronucleus-lymphocytes`: `Images.zip` (5.3 GB, 889 TIFFs under
`Images/`) and `Labels.zip` (234 kB, 889 tables under `Labels/`).

## Stems, pairing and plane order

A file's **stem** is its name without its folder and its last extension, and without the whitespace around what
is left. `Images/BN627 .tif` (a space before the extension, as it is in `Images.zip`) has the stem `BN627`, and
so is the image of `Labels/BN627.txt`. Nothing else is folded: case and inner spaces count.

- The planes of an array are in the order of their stems (plain string order: `BN100` before `BN53`). An image
  array over `Images/*.tif` and the table array painted on those images therefore hold the same planes in the
  same order.
- Two files of one array with the same stem raise (`a/x.tif` and `b/x.tif`, or `x.tif` and `x .tif`): bind one
  folder per array.
- Tables and images (after `skip`) must **pair one to one**; otherwise open raises and lists the tables without
  an image and the images without a table. A table without an image has no grid to be painted on; an image
  without a table is not taken for one annotated as empty, because nothing in the files says it was annotated.
- The snippet cannot check that a label and the raw it `pairs_with` were bound with the same files: give
  `images` the raw's urls and both the same `skip`, and say so in the binding's `reasons`.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **No params**: the urls are images.
- **`boxes`, `classes`, `images`**: all three say the urls are tables, and all three are required for them.
  Bound with one or two of them, open raises, says what each is, and gives the class ids of the first table
  and the files of its zip that YOLO datasets name their classes in (`data.yaml`, `classes.txt`, `obj.names`,
  `*.names`), if any.
  - `images`: the urls of the TIFF images the tables were drawn on, written as an array's `urls` are; normally
    a copy of the `urls` of the raw array the label pairs with. A glob that matches nothing raises with the
    names its zip or directory holds. A url that is not a TIFF raises with its first bytes.
  - `classes`: every class name in class id order (the dataset's description, a data yaml, `classes.txt`).
    A row whose class id has no name raises with the id and the table, in both modes, so a list that is too
    short is found by the plane that needs it.
  - `boxes: semantic` fills each box with its class id + 1. `boxes: instance` fills it with its 1-based row
    number among the table's boxes (blank lines are not counted); ids restart in every table (plane).
  - Background is 0; a table without rows is an all-background plane. Where boxes overlap the smaller one is
    on top (of two of one size, the later row). An edge is rounded to the nearest pixel boundary and cut at
    the image edge; a box thinner than a pixel keeps the pixel its middle lies in. A row raises when it is not
    five fields, its class id is not a whole number, a number is not finite, the centre is outside 0..1, or a
    width or height is not above 0 and at most 1 (pixel coordinates are not read).
- **`skip`**: stems left out of the array, as strings (quote a stem of digits). For a table without an image,
  an image without a table, or an image whose shape or dtype is not the first file's, which is then bound as
  an array of its own. All are found from errors: open lists the stems that do not pair, and `read` names the
  file that differs from the first with its stem. For a table array `skip` leaves out the table and the image
  of each stem, and every entry must be the stem of a table or of an image; for an image array every entry
  must be an image's stem. Give the raw the image stems its label skips, so the two keep the same planes.

## How it reads

- `open_array` reads the listings (one per zip or directory), the first image's header, and for a table array
  the first table; no pixels. Every other file is read when `read` asks for its plane, and is then checked
  against the first: an image of another shape or dtype raises and names itself.
- An image that can be read by range (a stored zip member, a plain url) is: its header, then the strips of the
  rows asked for. A table array then costs each plane's table and the header of its image.
- A deflated zip member cannot be read by range (`NeedsFetch`): it is staged whole with `io.fetch`, once for
  the table that takes its grid from it and the raw plane that reads its pixels. Of the staged file, `read`
  decodes the strips of the rows asked for. A tiled page is decoded whole.
- `access` is `plane`: a y/x region costs at most its one file.
- A table is one small read (by range, or staged when deflated).

## Limits

- Images: single-series, single-page `YX` or `YXS` (samples interleaved) TIFF, photometric MINISBLACK or RGB,
  integer or float samples, stored top row first (Orientation 1 or no tag; another orientation raises, as a
  table's fractions could then count either the stored or the displayed rows). An RGBA TIFF reads as `zcyx`
  with c = R, G, B, A. All files of an array must have the first file's shape and dtype.
- `voxel_size_nm` is always `None`: TIFF resolution tags describe print size, and a YOLO table has none.
- Stems are taken from the url as written: a percent-escape in a plain url (`BN627%20.tif`) is not decoded.
- One request per table and one per image: a host that limits requests (Zenodo) makes a pass over every plane
  slow, though a crop job reads a handful of planes.
- Filled boxes are detection boxes, not outlines; a consumer must not take them for pixel-accurate masks, and
  whether an `instance` array of them may be published as instance segmentation is the binding's and the
  reviewer's call.

## Tested

On `zenodo-14947933-crcn-ne-micronucleus-lymphocytes` (the example binding), through the loader and the real
zips:

- `harness smoke`: raw `zcyx` (889, 3, 1536, 2048) uint8, label `zyx` (889, 1536, 2048) uint16, ok.
- Plane 320, the ordinary pair `Images/BN53.tif` + `Labels/BN53.txt`, then plane 420, `Images/BN627 .tif` +
  `Labels/BN627.txt`, then plane 547, `Images/BNMN10.tif` + `Labels/BNMN10.txt` (two rows, classes 2 and 1):
  the raw planes equal `tifffile.imread` of the members, the label planes equal the tables' boxes rasterised
  independently (semantic and instance), whole and by region. Drawn over the images, the boxes frame the
  binucleated cells, and the MN box of `BNMN10` the micronucleus inside its cell's box.
- `harness crop --n 4` wrote four crops with their labels; `harness describe --binding` read five label
  planes spaced through z.

On hand-made zips over the harness's range server: deflated and stored members; pages in one strip, in
several, deflate-compressed strips and tiles; a stored 9 MB image whose table plane cost under 3 MB (the
header's block); grey uint16 images at plain urls in file order other than stem order; a table without rows;
the smaller of two overlapping boxes on top; every error named above.
