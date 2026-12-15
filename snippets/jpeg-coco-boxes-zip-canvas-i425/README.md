# jpeg-coco-boxes-zip-canvas-i425

Reads a zip of JPEG images that **differ in height and width** and the one MS COCO JSON in the zip that lists
them, as arrays of one shape: one image per z plane, and the COCO `bbox` entries of each image painted on the
same plane. No `segmentation` is needed: the boxes are the label.

Other readers each do half. `jpeg-zip-canvas-glob` and `jpeg-voc-zip-canvas-krokicki-28` put images of differing
size on a canvas, but read no COCO boxes; `svs-coco-boxes-i308` paints COCO boxes, but of one image per array on
that image's own grid; `coco-json-polygons` refuses annotations without polygons. This snippet takes each
image's size from the COCO file's `images[]`, so **opening an array fetches no JPEG** but the first one's
header (for grey or colour), however many images it has.

**This snippet adds pixels the files do not hold.** Every plane is a canvas: the largest `height` and the
largest `width` that `images[]` state for the array's images. A file sits unchanged at the **top left** of its
plane (file pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of
the plane is 0, in the images and in the boxes. Nothing is cropped or resampled. See *What the fill means*.

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the harness's `fetch` and `stage`
  fetch every binding url, and the zip is one download in a few large requests where a member glob would be
  one request per file.
- **`images`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`)
  for the JPEGs. **`exclude`**: patterns for members that `images` matches and the array leaves out, each
  matched against the whole member name; one that leaves nothing out raises.
- **`annotations`** (needed by every array): the whole name of the member that is the COCO JSON.
- **Which image is which entry.** A member is the `images[]` entry whose `file_name` has its base name (the name
  without folders, so `images/a.jpg` and `C:\data\a.jpg` are `a.jpg`). A matched member that the COCO file does
  not list raises and is named, as do two `images[]` entries with one file name or one `id`, and an entry
  without a whole-number `id`, `height` and `width`. An `images[]` entry that no matched member has is simply
  not in the array (that is how a pattern selects part of a set). One folder per array: two matched members
  with one base name raise.
- **Planes.** The matched members in the natural order of their base names: digit runs compare as numbers, so
  `parasiteField2.jpg` comes before `parasiteField10.jpg`. An array of images and an array of boxes that are
  given the same `images`, `exclude` and `annotations` hold the same file in the same plane and have the same
  canvas.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; all files of an array are
  one or the other. A JPEG whose height and width are not what its `images[]` entry says raises (the first at
  open, from its header; the others at `read`): the canvas and the boxes are placed by that entry.
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based number among its image's annotations, in `annotations[]`
    order (ids restart in every plane); `boxes: semantic` with its `category_id`, the file's own id. A
    `category_id` that is not an id of `categories[]` in 1..65535 raises (semantic only).
  - A `bbox` is read as COCO defines it, `[x, y, width, height]` in the image's pixels, x right and y down from
    the top left corner. It covers **the pixels whose centre lies in it**: rows
    `[ceil(y - 0.5), ceil(y + height - 0.5))`, columns `[ceil(x - 0.5), ceil(x + width - 0.5))`, which moves
    each edge to the nearest pixel edge. Coordinates that are whole numbers but for float noise
    (`1036.999232`) therefore give the box that was drawn, not one a pixel larger.
  - A box that reaches past its image is cut to it; one that keeps no pixel (empty, negative, or wholly
    outside) raises, as does a `bbox` that is not four finite numbers.
  - Boxes are painted largest first (by `width * height` of the `bbox`), so where two overlap the smaller one
    is on top; of two equal boxes the later one in `annotations[]`. An overlapped pixel carries one value and
    the other box's claim to it is lost.
  - An image that the COCO file lists without annotations is an all-background plane. Annotations of images
    that are not in the array are not read. `segmentation`, `area`, `iscrowd` and every other key are ignored.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision. A COCO file that has
  polygons belongs to `coco-json-polygons`.
- **Access.** `plane`, for both. An image is decoded whole whatever the region, and the last plane built is
  kept, so the c planes of one image cost one decode. A plane of boxes costs no bytes (the JSON was read at
  open); it is `plane` so that the harness may take it whole and look for an annotation on it. The zip is read
  by range through `io.open` (its directory and the JSON at open, each image's bytes when `read` asks); a
  deflated inner zip or a server without Range raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None`; COCO states none and a JPEG's
  density is a print size.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, e.g.
  `'parasitoBank/*.json' (1), 'parasitoBank/images/*.jpg' (779)`. A pattern that matches nothing gives the same
  list.
- `annotations`: leave it out (or give a wrong name) and the error lists the zip's `.json` members.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `exclude`: only when the shape `harness smoke` prints shows a canvas far larger than most images (the
  record's `shape` is one image's): one outsized image sets the canvas for all. Bind it apart, with its own
  member name as `images`. The COCO file's `images[]` (it is a small text file) say which image it is.
- The canvas is not a param. The array's shape, which `harness smoke` prints, shows it.

## What the fill means

- The 0 beyond an image is not data, and an image may hold real 0 pixels too (a microscope's round field of
  view on black, as in the example). A plane's image extent is its `images[]` height and width; the plane does
  not carry it.
- The harness draws crops anywhere on the canvas. A crop can therefore show the right or bottom edge of an
  image with black beyond it, and its intensity stretch includes the fill. A crop that lies wholly in the fill
  is constant and the harness's content filter drops it; a crop aimed at an annotation always holds image.
- One large image sets the canvas for all; `exclude` is there to bind such an image apart.

## Known limits

- The fill, above. A set whose images share one shape needs no canvas and loses nothing here (the canvas is
  then the image).
- An image is found by its base name only: a set that keeps two images of one name in two folders needs one
  array per folder, and the COCO file must then list each name once.
- EXIF orientation is not applied: pixels are as stored, which is the grid the size check holds the COCO
  file to. A set whose boxes were drawn on rotated views would pass that check only for a half turn or a
  mirror; none of the example's files states an orientation other than 1.
- Sizes, dtype and grey/colour agreement of the JPEGs are checked at `read`, image by image (the first image's
  header at open).
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in (the example's JPEGs are 0.7 to 4.0 MB in the
  zip); reading every plane costs the zip's size.
- The whole JSON is parsed at open, for the images as for the boxes, and every box of a boxes array is kept in
  memory.
- More than 65,535 annotations on one image (instance) or a `category_id` above 65,535 (semantic) raise. No
  12-bit or four-sample JPEG, no PNG or TIFF, no polygons, RLE or keypoints.
- Grey files, file names with folders, boxes that reach past an image and a server without Range were
  exercised on synthetic zips only; the example is colour JPEGs with boxes inside them in a plain zip URL.

## Example

`examples/mendeley-725hpzpwzf-parasitobank-stool-parasites.yaml`: ParasitoBank, one 1.03 GB zip (all members
deflated) of 779 photographs of stool samples, each a round microscope field on black,
`parasitoBank/images/parasiteField<n>.jpg`, and `parasitoBank/ParasitoBank.json` with 779 `images[]`, 1,620
box annotations and 13 categories, no `segmentation`. 778 of the images are 1924 to 2269 pixels high and 1958
to 2476 wide (708 different shapes); one, `parasiteField52.jpg`, is 4239x4246. Bound as two `zcyx` raws,
`(778, 3, 2269, 2476)` without that image (`exclude`) and `(1, 3, 4239, 4246)` for it alone, each with a
`semantic` label of its boxes.

All 779 images and all 779 planes of boxes, `semantic` and `instance`, were read through the snippet from a
downloaded copy of the zip and compared with a separate reading of it (plain `zipfile`, `imagecodecs`, and a
per-pixel test of every box against pixel centres): every plane holds its file at the top left and 0 elsewhere,
every JPEG has the size its `images[]` entry states, and every plane of boxes equals the separate
rasterisation. The files the issue names are planes 0 and 1 of the first raw: `parasiteField1.jpg` (2035x2168)
with its one box of category 3 at rows 922..1054 and columns 1037..1167 (132x130 pixels), and
`parasiteField2.jpg` (2106x2067). `harness smoke` and `harness crop --n 4` ran against the S3 host. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
