# jpeg-coco-boxes-zip-sizes-i486

Reads a zip of colour JPEG images that **differ in height and width** and the MS COCO JSON that lists them, as
arrays of one shape each: the images of one size are one array, one image per z plane, and the COCO `bbox`
entries of each image are painted on the same plane. No `segmentation` is needed: the boxes are the label.

Other readers each do part of it. `jpeg-coco-boxes-zip-canvas-i425` reads the same kind of set onto a canvas
(every plane padded to the largest image), needs the COCO file inside the zip and refuses a `category_id` of 0;
`svs-coco-boxes-i308` paints the boxes of one image per array; `coco-url-polygons-krokicki-30` needs polygons
and one size. This snippet differs in three ways:

- **One array per size, no canvas.** `size` chooses the images whose `images[]` entry states that height and
  width. No pixel is added, cropped or resampled; a set of nine sizes is nine arrays.
- **The COCO file is a url of its own**: a plain url beside the zip, or a member of it.
- **Category ids that start at 0.** `classes` gives the semantic values, so class 0 is not lost in the
  background.

**Open fetches no JPEG.** `open_array` reads the zip's directory and the COCO JSON; every plane's size comes
from `images[]`. A JPEG is fetched when its plane is read, as one zip member in one request, so a set in a zip
of many GB costs what is read from it.

- **URLs.** Two, in this order:
  1. the zip, a plain url. Its members are chosen by `images`, not by a `::<glob>` url, which raises: the
     harness's `fetch` fetches every binding url, and the zip is one download in large pieces where a member
     glob is one request per file (13,200 for the example, on a host that limits requests).
  2. the COCO JSON: a plain url, or `<zip url>::<member>` (whole member name, no glob) for a file inside a zip.
- **`images`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`)
  for the JPEGs.
- **`size`**: `[height, width]`. The array holds the matched images of that size. It is needed when the matched
  images differ in size, and may be left out when they have one.
- **Which image is which entry.** A member is the `images[]` entry whose `file_name` has its base name (the name
  without folders, so `data/a.jpg` and `C:\data\a.jpg` are `a.jpg`). A matched member that the COCO file does
  not list raises and is named, as do two `images[]` entries with one file name or one `id`, and an entry
  without a whole-number `id`, `height` and `width`. An `images[]` entry that no matched member has is simply
  not in the array (that is how a pattern selects part of a set). One folder per array: two matched members
  with one base name raise.
- **Planes.** The matched members of the array's size in the natural order of their base names: digit runs
  compare as numbers, so `image2.jpg` comes before `image10.jpg`. An array of images and an array of boxes that
  are given the same urls, `images` and `size` hold the same file in the same plane.
- **Images** (no `boxes`): baseline or progressive 8-bit three-sample JPEG, decoded by libjpeg (`imagecodecs`).
  Axes `zcyx`, c = R, G, B, `uint8`. At `read`, a JPEG whose height and width are not what its `images[]` entry
  says raises (the array's shape and the boxes are placed by that entry), as does a grey or four-sample JPEG
  and one whose Exif orientation is not 1 (its stored pixels are turned against the view the boxes may have
  been drawn on).
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based number among its image's annotations, in `annotations[]`
    order (ids restart in every plane).
  - `boxes: semantic` fills it with its class. Without `classes` that is its `category_id`, which must be an
    id of `categories[]` in 1..65535. With `classes`, a list of category names, it is the 1-based position of
    the box's category in the list: for a file whose ids are 0..10, the names in id order give
    `category_id + 1`. Each name must be the name of exactly one category, and a box whose category the list
    does not name raises: no box is left out by `classes`.
  - A `bbox` is read as COCO defines it, `[x, y, width, height]` in the image's pixels, x right and y down from
    the top left corner. It covers **the pixels whose centre lies in it**: rows
    `[ceil(y - 0.5), ceil(y + height - 0.5))`, columns `[ceil(x - 0.5), ceil(x + width - 0.5))`, which moves
    each edge to the nearest pixel edge. Coordinates that are whole numbers but for float noise
    (`222.00000000000003`) therefore give the box that was drawn, not one a pixel larger.
  - A box that reaches past its image is cut to it. A box that then keeps no pixel (it lies wholly outside the
    image, or between pixel centres) raises, and the error names all such boxes of the array with their `bbox`
    and image size; `outside: drop` leaves them out. A dropped box keeps its instance number, which no pixel
    then has, so a box's number does not depend on the params. A `bbox` that is not four finite numbers, or
    has no positive width and height, always raises.
  - Boxes are painted largest first (by `width * height` of the `bbox`), so where two overlap the smaller one
    is on top; of two equal boxes the later one in `annotations[]`. An overlapped pixel carries one value and
    the other box's claim to it is lost.
  - An image that the COCO file lists without annotations is an all-background plane. Annotations of images
    that are not in the array are not read. `segmentation`, `area`, `iscrowd` and every other key are ignored.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision. A COCO file that has
  polygons belongs to `coco-json-polygons` or `coco-url-polygons-krokicki-30`.
- **Access.** `plane`, for both. An image is decoded whole whatever the region, and the last plane built is
  kept, so the c planes of one image cost one fetch and one decode. A plane of boxes costs no bytes (the JSON
  was read at open); it is `plane` so that the harness may take it whole and look for an annotation on it.
- **Transport.** `io.list` for the zip's directory, `io.fetch` for the COCO file and for each JPEG as
  `<zip>::<member>`: the harness asks for the member's own bytes in one request, inflates it and checks its
  CRC, and keeps it in the dataset cache. Stored and deflated members read alike. Where a server gives no
  range (`NeedsFetch`), the zip is staged whole once and read from there, as it is in a job that has the zip in
  its cache and no host.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None`; COCO states none and a JPEG's
  density is a print size.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, e.g.
  `'test/data/*.jpg' (2200), 'test/data/irfanview/*.ini' (1)`. A pattern that matches nothing gives the same
  list.
- `size`: leave it out and, when the matched images differ, the error lists every `[height, width]` that
  `images[]` state with the number of images of each, most images first, e.g.
  `[4032, 3024] (541), [2822, 3024] (287), ...`. Bind one raw (and its labels) per size. A size that no image
  has gives the same list.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `classes`: bind `boxes: semantic` without it first. If a box has a `category_id` outside 1..65535 (0 in
  FiftyOne exports), the error lists the file's categories as `id: name` and as a ready `classes` list in id
  order. Give it also to make two COCO files of one dataset agree on values by name rather than by id.
- `outside`: only when the error asks for it. It names every box that covers no pixel of its image; look at
  them (a few stray boxes of a cropped image are dropped, a file whose every box lies outside has another
  coordinate convention and needs another reader).

## Known limits

- One array per size: a set in which almost every image has a size of its own becomes as many arrays as
  images; `jpeg-coco-boxes-zip-canvas-i425` reads such a set onto a canvas.
- An image is found by its base name only: a set that keeps two images of one name in two folders needs one
  array per folder, and the COCO file must then list each name once.
- Colour JPEGs only. Open reads no JPEG, so a grey or four-sample file, a size that differs from `images[]`
  and an Exif turn are found when the plane is read, not at open.
- Exif orientation is never applied: a file that states a turn raises, since the snippet cannot tell whether
  the boxes mean the stored pixels or the turned view.
- Each image is decoded whole; reading a z range stacks that many planes in memory.
- The whole JSON is parsed at open, for the images as for the boxes, by every array that names it (the
  example's 5.3 MB file takes a fraction of a second), and every box of a boxes array is kept in memory.
- The zip is a plain url: a zip nested in another zip is not read.
- More than 65,535 annotations on one image (instance), a `category_id` above 65,535 (semantic without
  `classes`) or more than 65,535 `classes` raise. No 12-bit JPEG, no PNG or TIFF, no polygons, RLE or keypoints.
- Stored members, a server without Range, a job without hosts reading a zip fetched before, fractional box
  edges, equal boxes and categories read by id were exercised on synthetic zips only; the example is deflated
  colour JPEGs with whole-number boxes on a host that answers Range.

## Example

`examples/zenodo-15866298-chula-parasiteegg-11-boxes.yaml`: Chula-ParasiteEgg-11 (ICIP 2022 challenge),
microscope photographs of parasite eggs from several cameras and smartphones.

- `Chula-ParasiteEgg-11.zip` (9.12 GB): 11,000 training JPEGs in `Chula-ParasiteEgg-11/Chula-ParasiteEgg-11/data/`
  and their COCO file `labels.json` beside that folder, a member of the same zip (11,000 `images[]`, 11,031
  annotations).
- `Chula-ParasiteEgg-11_test.zip` (2.44 GB): 2,200 test JPEGs in `test/data/`; their COCO file
  `test_labels_200.json` is a file of its own on the record (2,200 `images[]`, 2,228 annotations).

Both COCO files are FiftyOne exports with `bbox` and `area` only, and the same 11 categories with ids 0..10
(0 = Ascaris lumbricoides). The test images have 9 sizes and the training images 13 (twelve of 527 to 1,685
images and one image of 505x1546), so the binding has 22 raws, each with an `instance` and a `semantic` label.
`classes` lists the 11 names in id order, so a semantic value is `category_id + 1` in both files.

What the COCO files hold, read in full: every `bbox` is whole numbers but for float noise; 18 test boxes and
98 training boxes reach past their image and are cut to it (the images are crops of the photographs and the
boxes were not cut with them); 3 training boxes lie wholly outside their image, each the only box of its
image, and are dropped with `outside: drop` in the three arrays they are in (their planes are background);
3 pairs of test boxes and 13 pairs of training boxes overlap; no image has boxes of two categories.

See the binding's `reasons` for what was read from the host and compared.
