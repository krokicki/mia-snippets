# jpeg-coco-category-boxes-zip-canvas-i542

Reads a zip of JPEG images that **differ in height and width** and an MS COCO JSON in the zip that lists them,
as arrays of one shape: one image per z plane, and the COCO `bbox` entries of each image painted on the same
plane, **of every category or of the categories a binding names** (`categories`), so that each class can be a
label array of its own. No `segmentation` is needed: the boxes are the label.

It is `jpeg-coco-boxes-zip-canvas-i425` with the param `categories` added, and supersedes it: without
`categories` it reads the same files to the same arrays (compared plane by plane on the example, see *Example*).
That snippet paints all boxes of an image into one array, so a file with two kinds of object (white blood
cells and parasites in the example) gave one label where the dataset has two, and a box of one class hid the
part of a box of the other that it overlapped. `coco-json-polygons` has `categories`, but needs every image of
an array to have one size; `jpeg-coco-boxes-zip-sizes-i486` makes one array per image size, which is one array
per image for a set in which nearly every image has a size of its own.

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
- **`annotations`** (needed by every array): the whole name of the member that is the COCO JSON of those
  images. **One COCO file per array**: a zip that keeps a file per split (`train_images/train.json`,
  `val_images/val.json`, ...) is one raw per split, each with the labels of its own file. Each array has the
  canvas of its own images, so the arrays of two splits may differ in shape.
- **Which image is which entry.** A member is the `images[]` entry whose `file_name` has its base name (the name
  without folders, so `images/a.jpg` and `C:\data\a.jpg` are `a.jpg`). A matched member that the COCO file does
  not list raises and is named, as do two `images[]` entries with one file name or one `id`, and an entry
  without a whole-number `id`, `height` and `width`. An `images[]` entry that no matched member has is simply
  not in the array (that is how a pattern selects part of a set). One folder per array: two matched members
  with one base name raise.
- **Planes.** The matched members in the natural order of their base names: digit runs compare as numbers, so
  `2.jpeg` comes before `10.jpeg`. Arrays that are given the same `images`, `exclude` and `annotations` hold the
  same file in the same plane and have the same canvas, whatever their `boxes` and `categories`.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; all files of an array are
  one or the other. A JPEG whose height and width are not what its `images[]` entry says raises (the first at
  open, from its header; the others at `read`): the canvas and the boxes are placed by that entry.
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - **`categories`**: a list of category names, e.g. `[Parasite]`. Only the annotations whose `category_id` is
    the id of one of them are read; the others are neither painted nor counted, and what they hold is not
    looked at. Each name must be the `name` of exactly one entry of `categories[]` (matched exactly, case
    included). With `categories`, an annotation of the array's images whose `category_id` is not an id of
    `categories[]` raises: it cannot be said whether it is one of the chosen. Without `categories` the boxes
    of all categories are read. It is a param of the boxes only: on an array without `boxes` it raises.
  - `boxes: instance` fills each box with its 1-based number among its image's **read** boxes, in
    `annotations[]` order (ids restart in every plane). With `categories: [Parasite]` the parasites of an image
    are 1, 2, 3, ... whatever other boxes the image has, so a box's number depends on `categories`.
  - `boxes: semantic` fills it with its `category_id`, the file's own id. A `category_id` that is not an id of
    `categories[]` in 1..65535 raises. With one category named, the array holds that one value.
  - A `bbox` is read as COCO defines it, `[x, y, width, height]` in the image's pixels, x right and y down from
    the top left corner. It covers **the pixels whose centre lies in it**: rows
    `[ceil(y - 0.5), ceil(y + height - 0.5))`, columns `[ceil(x - 0.5), ceil(x + width - 0.5))`, which moves
    each edge to the nearest pixel edge.
  - A box that reaches past its image is cut to it; one that keeps no pixel (empty, negative, or wholly
    outside) raises, as does a `bbox` that is not four finite numbers. Only read boxes are checked.
  - Boxes are painted largest first (by `width * height` of the `bbox`), so where two overlap the smaller one
    is on top; of two equal boxes the later one in `annotations[]`. An overlapped pixel carries one value and
    the other box's claim to it is lost. Boxes of categories that are bound as separate arrays do not hide
    one another.
  - An image without a box of the read categories is an all-background plane (in the example most images have
    no white blood cell). Annotations of images that are not in the array are not read. `segmentation`,
    `area`, `iscrowd` and every other key are ignored: a file whose `segmentation` is a real outline, not the
    box again, belongs to `coco-json-polygons`.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`, for both. An image is decoded whole whatever the region, and the last plane built is
  kept, so the c planes of one image cost one decode. A plane of boxes costs no bytes (the JSON was read at
  open); it is `plane` so that the harness may take it whole and look for an annotation on it. The zip is read
  by range through `io.open` (its directory and the JSON at open, each image's bytes when `read` asks); a
  deflated inner zip or a server without Range raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None`; COCO states none and a JPEG's
  density is a print size.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, e.g.
  `'ROLEX_COCO_V4_TWO_CLASSES/val_images/*.jpeg' (29), 'ROLEX_COCO_V4_TWO_CLASSES/val_images/*.json' (1)`. A
  pattern that matches nothing gives the same list.
- `annotations`: leave it out (or give a wrong name) and the error lists the zip's `.json` members. Take the
  one in the folder of the images, or the one named after their split; a member of `images` that the chosen
  file does not list raises and is named.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `categories`: give it when the record's classes are different kinds of object that should be labels of
  their own, one label array per class, each with one name. Any wrong name (`categories: ['?']`) raises with
  the file's categories and the number of boxes each has on the array's images, e.g.
  `1: 'WBC' (14), 2: 'Parasite' (412)`. Leave it out for one array of all boxes.
- `exclude`: only when the shape `harness smoke` prints shows a canvas far larger than most images (the
  record's `shape` is one image's): one outsized image sets the canvas for all. Bind it apart, with its own
  member name as `images`.
- The canvas is not a param. The array's shape, which `harness smoke` prints, shows it.

## What the fill means

- The 0 beyond an image is not data, and an image may hold real dark pixels too (a microscope's round field of
  view on black, as in the example). A plane's image extent is its `images[]` height and width; the plane does
  not carry it.
- The harness draws crops anywhere on the canvas. A crop can therefore show the right or bottom edge of an
  image with black beyond it, and its intensity stretch includes the fill. A crop that lies wholly in the fill
  is constant and the harness's content filter drops it; a crop aimed at an annotation always holds image.
- One large image sets the canvas for all; `exclude` is there to bind such an image apart.

## Known limits

- The fill, above. A set whose images share one shape needs no canvas and loses nothing here (the canvas is
  then the image).
- One COCO file per array, and an image is found by its base name only: a set split over folders with a COCO
  file each is one array per folder.
- A category is chosen by its name, which must be unique in `categories[]`; there is no choice by id or by
  `supercategory`. A named category without a box on the array's images gives an array of background and no
  error (the error for a wrong name shows the counts).
- Instance numbers restart in every plane and depend on `categories`; they are not the file's annotation ids.
- EXIF orientation is not applied: pixels are as stored, which is the grid the size check holds the COCO
  file to. None of the example's files has an Exif segment.
- Sizes, dtype and grey/colour agreement of the JPEGs are checked at `read`, image by image (the first image's
  header at open).
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in (the example's JPEGs are 0.8 to 1.5 MB in the
  zip); reading every plane costs the zip's size.
- The whole JSON is parsed at open, for the images as for the boxes, and every read box is kept in memory.
- More than 65,535 read annotations on one image (instance) or a `category_id` above 65,535 or below 1
  (semantic) raise; a file that numbers its categories from 0 is read with `boxes: instance` (`categories`
  takes its names all the same), or as class values by `jpeg-coco-boxes-zip-sizes-i486`. No 12-bit or
  four-sample JPEG, no PNG or TIFF, no polygons, RLE or keypoints.
- Grey files, an annotation with an unknown `category_id`, two categories of one name, boxes that reach past
  an image and a server without Range were exercised on synthetic zips only; the example is colour JPEGs with
  boxes inside them in a plain zip URL.

## Example

`examples/zenodo-14327165-malaria-rouleaux-rbc-coco.yaml`: thin blood smears with red cells in rouleaux, one
320.8 MB zip (all members deflated) of 291 colour photographs, each a round microscope field on a dark
surround, in three folders with a SuperAnnotate COCO export each: `train_images/` (232 JPEGs, `train.json`,
4,165 boxes), `val_images/` (29, `val.json`, 426) and `test_images/` (30, `test.json`, 538). The categories are
1 `WBC` (130 boxes, on 97 of the images) and 2 `Parasite` (4,999 boxes, on all 291). The images are 2284 to
2452 pixels high and 2278 to 2452 wide, 268 different shapes among the 291. Bound as three `zcyx` raws, one per
folder, `(232, 3, 2452, 2452)`, `(29, 3, 2440, 2443)` and `(30, 3, 2417, 2413)`, each with two `instance`
labels: `categories: [Parasite]` and `categories: [WBC]`.

All 291 images and every plane of boxes, for `instance` and `semantic` each without `categories`, with
`[Parasite]`, with `[WBC]` and (instance) with both, were read through the snippet from a downloaded copy of the
zip and compared with a separate reading of it (plain `zipfile`, `imagecodecs`, and a per-pixel test of every
box against pixel centres): every plane holds its file at the top left and 0 elsewhere, every JPEG has the size
its `images[]` entry states, and every plane of boxes equals the separate rasterisation. Without `categories`
every plane of boxes, and every tenth image plane, equals what `jpeg-coco-boxes-zip-canvas-i425` reads. The
record's sample image `val_images/326.jpeg` (2378x2372) is plane 4 of the second raw, with 25 parasite boxes
and no white blood cell. `harness smoke` and `harness crop --n 4` ran against zenodo.org. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
