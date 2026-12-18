# png-rgba-coco-boxes-zip-canvas-region-i1157

Reads a zip of PNG images that **differ in height and width** and may carry an **alpha sample** as stacks on a
canvas, one image per z plane, and paints the `bbox` annotations of an MS COCO JSON on the same planes. The COCO
file is a file of its own or a member of **any zip, the images' or another**. Where the COCO file says that only a
rectangle of an image was annotated (`annotated_xyxy`), a plane can hold that rectangle alone.

Written for a set of IHC regions of interest released as RGBA PNGs of some hundred different sizes in
`images.zip`, with their cell boxes in COCO files inside `annotations.zip`, a third of the images being test
regions with a border of context around the annotated part. Other readers each do part of it:
`png-coco-boxes-zip-canvas-glob-i411` has the canvas and refuses RGBA; `png-rgba-coco-boxes-zip-i768` reads RGBA
and binds one array per image size, with no canvas; `png-coco-folder-boxes-zip-canvas-i429` looks for the COCO file
inside the images' zip. None knows `annotated_xyxy`.

## URLs

1. The zip of the PNGs, a plain url. Its members are chosen by `glob`, not by a `::<glob>` url, which raises: the
   harness fetches every binding url, and the zip is one download where a member glob is one request per file.
2. The COCO JSON: a plain url, or `<zip url>::<member>` (the whole member name) for a file inside a zip, which may
   be another zip than the first url's. Every array needs it, the images too: its `images[]` state each file's
   height and width. Left out, the error lists the `.json` members of the images' zip; with a member that its zip
   does not have, the error lists that zip's `.json` members.

## Params

- **`glob`** (needed by every array): an `fnmatch` pattern over the member names of the first url's zip (`*` also
  crosses `/`). Every match is one z plane, sorted by member name. Anchor it at one folder
  (`images/pdl1/nuclei/*.png`). Left out or matching nothing, the error lists the zip's folders as patterns with
  their file counts. Every match must be the `file_name` (without folders) of exactly one `images[]` entry: a file
  that is not listed raises and is named, so a COCO file that lists part of a folder needs a glob for that part.
- **`canvas`** (needed): `[height, width]` of every plane. A picture sits unchanged in the centre of its plane, at
  row `(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is 0. Nothing is resampled or cut to
  fit. Left out, the error gives the number of pictures, the range of their heights and widths, the smallest
  canvas that holds them all, and how many of them up to five smaller canvases hold (the heights and widths at
  a quarter, half, three quarters, 90% and 99% of the pictures), from which size classes are chosen. A picture
  larger than the canvas raises at open with the same figures.
- **`region`**: needed when an `images[]` entry of the array has an `annotated_xyxy` smaller than its image; the
  error says how many have and shows one. `annotated` makes each plane's picture the annotated rectangle of its
  image; `image` makes it the whole image (see below). Left out where no entry states an `annotated_xyxy`; given
  there, it raises.
- **`larger_than`** `[height, width]`: only the pictures that do not fit in it are in the array.
- **`oversize: skip`**: the pictures that do not fit the canvas are left out instead of raising.
  Together the two divide one glob into size classes with tight canvases: one array with `canvas: A` and
  `oversize: skip`, the next with `larger_than: A` and `canvas: B`, and so on.
- **`count`**: the number of planes the array must have. Open fails on another number and says the one it found,
  so the arrays that divide a glob can be added up, and a changed zip is noticed.
- **`boxes`**: `instance` or `semantic` makes the array the boxes instead of the PNGs (below). With `semantic`, a
  `category_id` that is not an id of `categories[]` raises and the error lists the categories.

None of these needs `harness describe`: the folder patterns, the sizes, the smallest canvas, the number of
partly annotated images and the categories come from this snippet's errors, and `harness list <zip url>` shows
the member names.

## `annotated_xyxy` and `region`

`annotated_xyxy` is not a COCO key. The files this snippet was written for give every `images[]` entry one,
`[x0, y0, x1, y1]` in whole pixels with x1 and y1 exclusive: `[0, 0, width, height]` for an image annotated
throughout, a smaller rectangle for a test region released with a border of context. Nobody annotated the
context: it shows cells and has no boxes.

- `region: annotated`: a plane holds rows `y0 .. y1 - 1` and columns `x0 .. x1 - 1` of its PNG, centred on the
  canvas; the context is in no plane. Boxes are moved by `(-x0, -y0)` and cut to the rectangle. `canvas`,
  `larger_than` and `oversize` go by the rectangles' heights and widths.
- `region: image`: a plane holds the whole PNG. Right for images bound without labels; in a plane of boxes the
  context is 0, which a consumer reads as background although cells are there.

An entry without the key is its whole image. A rectangle that is not inside its image raises. Images and their
boxes take the same `region`, or they do not show the same pixels.

## The arrays

- **PNGs** (no `boxes`): 8- or 16-bit, grey (`zyx`) or RGB (`zcyx`, c = R, G, B), `uint8` or `uint16`, the samples
  as stored. An alpha sample is not a channel: a pixel of alpha 0 is 0 in every colour sample, every other pixel
  keeps its stored samples (PNG does not multiply them by alpha). The first file's header gives the array's bit
  depth and colour samples and every other file must agree; alpha may come and go. Palette, 1-, 2- and 4-bit
  PNGs raise, because the decoder would rescale or recolour them; so does a PNG that decodes with a sample its
  header does not announce (`tRNS`), and one whose header is not of the height and width `images[]` state.
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - `instance` fills each box with its 1-based number among its image's annotations, in `annotations[]` order.
    Numbers restart in every plane. `semantic` fills it with its `category_id`, an id of `categories[]` in
    1..65535.
  - A `bbox` is COCO's `[x, y, width, height]` in the image's pixels, whole or fractional, x right and y down from
    the top left corner. It covers the pixels whose centre lies in it, rows `ceil(y - 0.5) .. ceil(y + height -
    0.5) - 1` and the columns likewise, which for whole numbers is rows `y .. y + height - 1`.
  - A box that reaches past its picture is cut to it. A box that keeps no pixel of it (no width or height, or
    wholly outside) raises and is named; no box is left out.
  - Boxes are painted largest first, so where two overlap the smaller one is on top, and of two equal boxes
    the later one in `annotations[]`. An overlapped pixel carries one value, and an instance number can be
    hidden altogether.
  - An image without annotations is an all-background plane. `segmentation`, `area`, `iscrowd` are not read.
  - Give the boxes the urls, `glob` (of the images), `canvas`, `region`, `larger_than`, `oversize` and `count` of
    the images' array: the same params choose the same files in the same order.
- **The labels are boxes, not outlines.** A filled square says where a cell was marked, not what its shape is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access** `plane`. An image is decoded whole whatever the region asked for, since a PNG is one deflate stream,
  and the last plane built is kept, so the c planes of one image cost one fetch and one decode. A region that
  selects nothing of a plane's picture (it lies in the 0 around it) is answered without fetching the PNG. A plane
  of boxes costs no bytes.
- **Voxel size** `None`: COCO states none and a PNG's `pHYs` chunk is a print density.

## What open and read cost

Open reads the images' zip directory by range, the COCO file whole (one request for a zip member, kept in the
cache) and, for an array of PNGs, the start of its first file (one short range read) for the bit depth and
samples. All sizes come from `images[]`. Read fetches each PNG it needs with one `io.fetch` of
`<zip>::<member>`, which the harness inflates, checks against the zip's CRC and caches. Where a server gives no
range (`NeedsFetch`) the zip is staged whole once and read from there.

Each array parses the COCO file again: a file of 76 MB with 845,509 annotations takes a few seconds per array.

## Limits

- A canvas pads: planes whose pictures differ much in size are mostly 0 around the small ones. Size classes
  reduce that; they do not remove it, and a crop can lie on the 0 beside a picture.
- One fnmatch pattern chooses the files, and each must be listed in the COCO file. A COCO file that lists some
  files of a folder (a split, a set of readers) is read only if a pattern separates those files.
- Multi-reader files, where categories stand for readers, paint as any other: one value per pixel, the smaller
  or later box on top. That is not a faithful picture of several readers' overlapping boxes.
- `annotated_xyxy` is read as described above and no other key of that kind is known.
- Interlaced PNGs decode, but nothing here was tested on one.

## Tested on

`zenodo-15674785-ignite-nsclc-he-pdl1` (`examples/`): `images.zip` (5.7 GB, Zenodo) with 135 and 344 RGBA PNGs of
PD-L1 IHC regions, 315 to 4994 pixels high and 395 to 7295 wide, and `annotations.zip` with their boxes in
`nuclei_annotations.json` (83,498 boxes, one category) and `pdl1_annotations.json` (845,509 boxes, three
categories); 32 and 99 of the images are annotated in a rectangle only. Bound in three and five size classes with
`region: annotated`. The example holds the arrays this snippet reads; the dataset's H&E images and masks are
read by `tiff-png-zip-canvas-mask-values-i721`.
