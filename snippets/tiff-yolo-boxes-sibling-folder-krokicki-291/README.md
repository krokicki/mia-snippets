# tiff-yolo-boxes-sibling-folder-krokicki-291

Reads a set of 2D files as one array, one file per z plane (`z` is kept for a single file). The files of one
array are either

- **images**: single-page TIFF tiles, grey (`zyx`) or with interleaved samples kept as `c` (`zcyx`; c = R, G, B
  for an RGB tile); or
- **YOLO box tables**: text, one row per box, `class_id x_center y_center width height`, the four numbers as
  fractions of the image's width and height. Rasterised to `zyx`, `uint16`, on the grid of the TIFF each table
  annotates.

It is `tiff-yolo-boxes-stems` for the YOLO dataset layout, where a table does not lie beside its image but in a
sibling folder: `<split>/labels/<stem>.txt` annotates `<split>/images/<stem>.tif`. `jpeg-yolo-boxes-glob` and
`yolo-txt-boxes-image-url` know that layout for JPEG images only.

`params.boxes` and `params.classes` say the files are tables; an array without both is an array of images. The
first file's bytes are checked against that (TIFF magic or not), and the error says which params to set or drop.

## URLs

Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob
over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`). Globs are expanded
with `io.expand`.

## Which image a table belongs to

The image of a table is the one file named `.tif` / `.tiff` (any case) with the table's stem (file name without
its last extension) in the table's **image folder**: the table's own path with its **last folder named `labels`
read as `images`**, as YOLO tools pair the two. So

- `data/train/labels/a.txt` -> `data/train/images/a.tif`
- `data/labels/train/a.txt` -> `data/images/train/a.tif`
- `data/obj_train_data/a.txt` (no `labels` folder on its path) -> `data/obj_train_data/a.tif`, beside the table

in the same zip, or on the same host for plain URLs. The folder's files come from `io.list` (the zip's listing,
read once; an HTTP directory's index, once per folder), so **every table of the array is matched to its image at
open**, at no request per table. A table with no such image, or with two (`a.tif` and `a.tiff`), raises there;
the error names the folder that was searched, the TIFF stems it holds and the tables without an image. Only the
image's TIFF header is used.

## Order of the planes, and pairing

Images are ordered by their url without its last extension; tables are ordered by the same key **of their
image**. A raw array and a label array that stand for the same stems therefore have the same plane order
whatever their folders are called, and the harness checks that both have as many planes. What the snippet cannot
check is that the two arrays were given the same stems: the binding's `reasons` must say why they are.

## Params, and how each is chosen

None of them needs `harness describe`'s format parsers.

- **`boxes`** (tables only, required for them): `instance` fills each box with its 1-based row number among the
  file's boxes (blank lines are not counted; ids restart in every file), `semantic` fills it with its class id +
  1. Background is 0. It is the binding's choice of what the label says; a dataset whose tables use several
  class ids is usually bound twice, once each way.
- **`classes`** (tables only, required for them): every class name in class id order, so the semantic id is the
  position from 1. They are in the dataset's `data.yaml` (`names`), `classes.txt` or `obj.names`, which are text:
  `harness describe '<zip>::<path>/data.yaml' --text FILE` writes it out. When `classes` is missing, the error
  lists the class ids the first table uses and the files of the zip that may name the classes. A row whose class
  id has no name raises (at open for the first table, at `read` for the others) and names the line and the id;
  **the first table need not use every class**, so count the names in the class file, not the ids of one table.
  The names only set how many ids are allowed; they are not written into the array.
- **`skip`**: files left out of the files the URLs stand for, each named by its stem (`image_56` for
  `image_56.tif` or `image_56.txt`), or by the end of its path without the extension (`train/images/image_56`)
  when a glob crosses folders that hold the same stem. Each entry must name exactly one file; otherwise the error
  lists the stems the URLs stand for. Use it for
  - an **image that has no table**: skipped in the raw, so that the raw has the planes of its tables. When the
    counts differ, `harness smoke` reports `label ... does not match raw ...` with both plane counts, and
    `harness list '<zip>::<split>/images/*'` against `harness list '<zip>::<split>/labels/*'` shows the stems
    that have one file only. Whether such an image is unannotated (skip it) or simply has no object is not in
    the files: look at it. This snippet never invents an all-background plane for a missing table;
  - a **table that has no image**: skipped in the label array (the open error names them);
  - a **file of another shape**: an array has one shape, so the file is skipped here (the image in the raw, its
    table in the labels) and bound as another array.

## How a table is painted

- A box spans `(x_center ± width / 2) * X` and `(y_center ± height / 2) * Y` pixels. Each edge is rounded to the
  nearest pixel boundary, so a pixel is painted when its centre lies in the box, and boxes written from
  whole-pixel rectangles come back exactly. A box thinner than one pixel keeps the pixel its middle lies in.
- Edges that leave the image are clipped to it (YOLO tools clip them too). A centre outside 0..1, a size of 0 or
  less or above 1 (each with 1e-6 of slack for the rounding of the decimals) is not a box in fractions of the
  image, pixel coordinates for example, and raises with its line.
- Boxes are painted largest first (by painted area), so where two overlap the smaller one is on top; of two
  boxes of one size the later row is. An overlapped pixel carries one value; the other box's claim to it is
  lost.
- A table without rows is an all-background plane (an image annotated as empty). Blank lines and `\r\n` line
  ends are read; a UTF-8 byte order mark is dropped.
- A row that does not have exactly five fields (a whole class id, four finite numbers) raises and names its
  line: tables with a confidence, polygons (`jpeg-yolo-polygons-zip-glob`, `yolo-polygons-glob`), oriented
  boxes or track ids are not read.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where the object's outline is.

## Images

Every file must be a single-page TIFF with axes `YX` or `YXS` (samples interleaved), photometric MINISBLACK or
RGB, integer or float samples; the samples of a `YXS` page become `c` in file order (an alpha sample would be a
fourth `c`). Multi-page files, separate sample planes (`SYX`), palette, MINISWHITE, YCbCr and CMYK pages raise
and say what the file is. All files of one array must have the first file's shape and dtype; one that differs
raises at `read`, before its pixels are decoded, and names itself. dtype is the file's own, in native byte
order; `uint16` for tables. `voxel_size_nm` is `None`: TIFF resolution tags describe print size, and a table
has none.

## Access and cost

- `access` is `plane`: one file is one plane (all of its `c`).
- An image is **staged whole** with `io.fetch`, once per job and dataset cache: these are tiles, a deflated
  member cannot be read by range at all, and a small member costs one request, header and data together. The
  header a table asks for and the pixels its raw reads are the same staged file. Of the staged file, `read`
  decodes only the strips the asked rows lie in (a tiled page is decoded whole); the rows decoded last are
  kept, so the `c` planes of one region decode once.
- A table is read by range with `io.open` (which also reads an empty stored member); a deflated member is
  staged with `io.fetch`. Of a table, only the asked rows are painted.
- `open_array` reads the first file only: an image array its first image, a table array its first table and
  that table's image. Counted on the example (members deflated): the zip's HEAD and directory once per job, one
  request per image array, one per table array (its first image is the raw's, already staged; the second
  `boxes` mode of the same tables costs none), then one request per new image and one per new table read.
- The harness waits out a host's request limit itself (Zenodo answers 429 when the limit of an address is
  spent); this snippet makes no request the harness does not make for it.

## Known limits

- Tiles only: an image is fetched whole, so a large TIFF costs all of its bytes for one crop. Use a tiled or
  pyramid TIFF snippet for whole slides.
- Shape, class id and row checks beyond the first file happen at `read`, not at open: opening would otherwise
  cost a request per file.
- A table's grid costs its whole image where a header would do. That is free when the raw is read too, as in
  every crop or stage of a paired label.
- The image folder rule is fixed (`labels` -> `images`, else beside the table); other folder names, images in
  another zip than their tables, and JPEG or PNG images are not read.
- `data.yaml` is not read; `classes` comes from the binding.
- More than 65,535 boxes in one file raise.

## Example

`examples/zenodo-15106534-mole-rat-oocyte-yolo.yaml`: Mallory-stained mole-rat ovary sections cut into 640x640
RGB tiles, one zip (283 MB, all members deflated) in the YOLOv5 layout
`datasetYOLO640_tiff/{train,validation}/{images,labels}/image_<n>.{tif,txt}`. While testing, the whole zip was
read once:

- All 265 TIFFs are 640x640x3 `uint8`, photometric RGB, uncompressed, one strip, no resolution tags.
- The 264 tables hold 2,628 boxes (validation 706, train 1,922). Their class ids are 0 (2,474 rows), 1 (127)
  and 2 (27), **not 0 only** as the record's one sampled table suggested. `data.yaml` says `nc: 3` and lists
  `0: oocyte`, `0: oocyte2`, `0: oocyte3` (the key 0 three times), bound as ids 0, 1, 2.
- 20 validation tables have no row. One box (train `image_147`) leaves the tile by 1e-17, float noise. No box
  is hidden whole by smaller ones.
- `train/images/image_56.tif` has no table, and the tile is full of oocytes: it was not annotated, so the
  train raw skips it (174 planes).
- Every plane of the binding's two raws and four labels was compared with an independent read (tifffile's
  whole-page decode; a second rasterisation of the tables): all 264 image planes and 528 label planes are equal,
  and label plane k is the table of raw plane k.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
