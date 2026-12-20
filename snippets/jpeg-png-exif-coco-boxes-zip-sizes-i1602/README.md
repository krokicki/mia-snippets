# jpeg-png-exif-coco-boxes-zip-sizes-i1602

Reads a zip of colour photographs that **differ in height and width** and the MS COCO JSON that lists them, as
arrays of one shape each: the images of one size are one array, one image per z plane, and the COCO `bbox`
entries of each image are painted on the same plane. No `segmentation` is needed: the boxes are the label.

It is `jpeg-coco-boxes-zip-sizes-i486` (same two urls, same params `images`, `size`, `boxes`, `classes`,
`outside`, same planes and boxes), which it supersedes, with two things that reader refuses:

- **A JPEG is read as its Exif Orientation shows it.** A phone held turned stores its pixels as the sensor
  gives them (3096x4128, say) and writes the turn into the Exif Orientation tag. A browser shows the picture
  turned, so does an annotation tool that runs in one (VIA), and a COCO file written from there states the
  turned height and width (`4128x3096`) and places its boxes in that frame, some of them beyond the stored
  height. This snippet applies the tag to the decoded pixels (2 mirrored left to right, 3 half turn, 4 mirrored
  top to bottom, 5 transposed, 6 quarter turn clockwise, 7 transposed and half turn, 8 quarter turn
  anticlockwise), and then **requires the picture as shown to have the height and width of its `images[]`
  entry**. A file without the tag, or with 1, is read as stored. It raises
  - when the sizes still differ after the turn (the error gives the stored size, the tag, the size as shown
    and the entry; an entry equal to the stored size of a quarter-turned file says the COCO file was written
    from the stored pixels, a frame this snippet does not read such a file in);
  - when a file is stored as the transpose of its entry and states no turn: which way it was turned is then
    not known, and is **not guessed**.
- **A PNG among the JPEGs is read.** A file is decoded as what its first bytes say it is, whatever its name
  ends in: a set that was converted in part keeps PNGs under `.jpg` names. A PNG must be 8-bit RGB and is read
  as stored; one whose `eXIf` chunk states a turn raises (programs differ in whether they show a PNG turned).

As in i486: **one array per size, no canvas** (`size` chooses the images whose `images[]` entry states that
height and width; no pixel is added, cropped or resampled), **the COCO file is a url of its own** (a plain url
beside the zip, or a member of it), and **category ids may start at 0** (`classes` gives the semantic values, so
class 0 is not lost in the background). `jpeg-coco-boxes-zip-canvas-i425` reads such a set onto a canvas instead.

**Open fetches no image.** `open_array` reads the zip's directory and the COCO JSON; every plane's size comes
from `images[]`. A file is fetched when its plane is read, as one zip member in one request, so a set in a zip
of many GB costs what is read from it. The Orientation of a JPEG is therefore known when its plane is read, not
at open: the array's shape is the COCO file's, and a file that does not fit it raises then.

- **URLs.** Two, in this order:
  1. the zip, a plain url. Its members are chosen by `images`, not by a `::<glob>` url, which raises: the
     harness's `fetch` fetches every binding url, and the zip is one download in large pieces where a member
     glob is one request per file (3,604 for the example, on a host that limits requests).
  2. the COCO JSON: a plain url, or `<zip url>::<member>` (whole member name, no glob) for a file inside a zip.
- **`images`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`)
  for the images. The names say nothing about the format: `*.jpg` may match PNGs.
- **`size`**: `[height, width]`, of the picture as shown (what the COCO file states). The array holds the matched
  images of that size. It is needed when the matched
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
- **Images** (no `boxes`): baseline or progressive 8-bit three-sample JPEG, or 8-bit RGB PNG (colour type 2),
  decoded by libjpeg and libpng (`imagecodecs`). Axes `zcyx`, c = R, G, B, `uint8`. At `read`, a JPEG is turned
  as its Exif Orientation says (the tag 0x0112 of the first Exif segment's first image directory, one SHORT; a
  value outside 2..8 or a tag of another type states no turn), and the picture as shown must have the height
  and width of its `images[]` entry, as above. A grey or four-sample JPEG, a PNG of another bit depth or colour
  type and a file that is neither raise. An Exif profile that ImageMagick keeps in a PNG's text chunk (`Raw
  profile type exif`) and its `orNT` chunk are passed over: no viewer turns a picture by them.
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based number among its image's annotations, in `annotations[]`
    order (ids restart in every plane).
  - `boxes: semantic` fills it with its class. Without `classes` that is its `category_id`, which must be an
    id of `categories[]` in 1..65535. With `classes`, a list of category names, it is the 1-based position of
    the box's category in the list: for a file whose ids are 0..10, the names in id order give
    `category_id + 1`. Each name must be the name of exactly one category, and a box whose category the list
    does not name raises: no box is left out by `classes`.
  - A `bbox` is read as COCO defines it, `[x, y, width, height]` in the image's pixels, x right and y down from
    the top left corner of the picture as shown (the Exif turn applied). It covers **the pixels whose centre lies in it**: rows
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
- **Access.** `plane`, for both. An image is decoded whole whatever the region (neither format has a part
  that is read alone, and a turn exchanges rows and columns), and the last plane built is kept, so the c planes of one image cost one fetch and one decode. A plane of boxes costs no bytes (the JSON
  was read at open); it is `plane` so that the harness may take it whole and look for an annotation on it.
- **Transport.** `io.list` for the zip's directory, `io.fetch` for the COCO file and for each image as
  `<zip>::<member>`: the harness asks for the member's own bytes in one request, inflates it and checks its
  CRC, and keeps it in the dataset cache. Stored and deflated members read alike. Where a server gives no
  range (`NeedsFetch`), the zip is staged whole once and read from there, as it is in a job that has the zip in
  its cache and no host.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None`; COCO states none and a JPEG's or
  PNG's density is a print size.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, e.g.
  `'set/train/*.jpg' (831), 'set/*.json' (2)`. A pattern that matches nothing gives the same list.
- `size`: leave it out and, when the matched images differ, the error lists every `[height, width]` that
  `images[]` state with the number of images of each, most images first, e.g.
  `[3096, 4128] (546), [4128, 3096] (285)`. Bind one raw (and its labels) per size, the upright ones too: a
  size that is the transpose of another is the same camera held turned, and its files carry the turn. A size
  that no image has gives the same list.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `classes`: bind `boxes: semantic` without it first. If a box has a `category_id` outside 1..65535 (0 in
  FiftyOne exports), the error lists the file's categories as `id: name` and as a ready `classes` list in id
  order. Give it also to make two COCO files of one dataset agree on values by name rather than by id.
- `outside`: only when the error asks for it. It names every box that covers no pixel of its image; look at
  them (a few stray boxes of a cropped image are dropped, a file whose every box lies outside has another
  coordinate convention and needs another reader).
- There is no param for the turn, and nothing to look up before binding: the tag is read from each file. An
  error at `read` says what the file states. "stored as the transpose ... no Exif Orientation tag" means the
  deposit lost the tags (re-encoded files) and nothing in the file says how to turn it: that array cannot be
  read by this snippet, and the direction is a question for the deposit's documents. "the entry is the stored
  size" means the COCO file describes stored pixels, a frame this snippet does not read a turned file in.

## Known limits

- One array per size: a set in which almost every image has a size of its own becomes as many arrays as
  images; `jpeg-coco-boxes-zip-canvas-i425` reads such a set onto a canvas.
- An image is found by its base name only: a set that keeps two images of one name in two folders needs one
  array per folder, and the COCO file must then list each name once.
- Colour JPEGs and 8-bit RGB PNGs only. Open reads no image, so a grey or four-sample file, a size that
  differs from `images[]` and a turn that does not lead to the entry's size are found when the plane is read,
  not at open: a crop job meets them at the plane that holds one.
- **A turn that keeps the size is not checked by it.** Orientation 2, 3 and 4 (and any turn of a square
  picture) leave height and width as they are, so the size check cannot tell a COCO file written from the
  picture as shown from one written from the stored pixels. The snippet reads the picture as shown, as every
  browser does; a set annotated in a program that ignores the tag would get its boxes on the wrong pixels.
  Look at a preview of such an array: for the example this was done (below).
- Orientation 6 and 8 give the same size; the snippet applies the one the file states and cannot check it.
- A PNG is never turned: one with an `eXIf` Orientation other than 1 raises.
- Each image is decoded whole; reading a z range stacks that many planes in memory.
- The whole JSON is parsed at open, for the images as for the boxes, by every array that names it (the
  example's files are 76 to 674 KB), and every box of a boxes array is kept in memory.
- The zip is a plain url: a zip nested in another zip is not read.
- More than 65,535 annotations on one image (instance), a `category_id` above 65,535 (semantic without
  `classes`) or more than 65,535 `classes` raise. No 12-bit JPEG, no 16-bit, grey, palette or alpha PNG, no
  TIFF, no polygons, RLE or keypoints.
- Exercised on synthetic zips only: Orientation 2, 4, 5, 7 and 8, big-endian Exif, an Exif segment before the
  JFIF one, every refusal (transposed without a tag, sizes that differ after the turn, a PNG with an `eXIf`
  turn, grey and alpha files), stored members, fractional box edges and `outside`. The example has Orientation
  3 and 6 (little-endian Exif from one phone), JPEGs without Exif, PNGs without `eXIf`, deflated members and a
  host that answers Range.

## Example

`examples/zenodo-7813183-giardia-cryptosporidium-cysts.yaml`: brightfield photographs of Giardia cysts and
Cryptosporidium oocysts, taken with a microscope camera (`brightfield_*`, 480x640) and with a smartphone microscope
(`smartphone_*`; the Exif names a Samsung SM-G610F, 3096x4128 or 2322x4128), one zip of 5.31 GB with five subsets,
each a folder of images and its `<subset>_coco_annos.json` (boxes only, `segmentation` empty; categories
0 Crypto, 1 Giardia; `file_name` is an absolute path on the authors' machine and is matched by its base name).

Ten raws, one per subset and size that `images[]` state, each with an `instance` and a `semantic` label
(`classes: [Crypto, Giardia]`, so 1 = Crypto, 2 = Giardia): 3,604 images, every `.jpg` of the zip.

| raw | subset | size [height, width] | images | what the files read were |
|---|---|---|---|---|
| 0 | brightfield_reference | [480, 640] | 830 | 38 members under 60 KB (3 looked at: JPEG, no Exif), 792 over 200 KB (7 looked at: PNG) |
| 1 | brightfield_sample | [480, 640] | 1006 | 4 looked at: PNG; 2 looked at: JPEG, no Exif |
| 2 | brightfield_sample | [423, 463] | 1 | `BS0939.jpg`, a JPEG (no Exif) |
| 3 | smartphone_reference | [3096, 4128] | 546 | stored 3096x4128, **Orientation 3** |
| 4 | smartphone_reference | [4128, 3096] | 285 | stored 3096x4128, **Orientation 6** |
| 5 | smartphone_sample | [3096, 4128] | 379 | stored 3096x4128, Orientation 3 |
| 6 | smartphone_sample | [4128, 3096] | 356 | stored 3096x4128, Orientation 6 |
| 7 | smartphone_sample | [4128, 2322] | 8 | stored 2322x4128, Orientation 6 |
| 8 | smartphone_sample_test | [3096, 4128] | 108 | stored 3096x4128, Orientation 3 |
| 9 | smartphone_sample_test | [4128, 3096] | 85 | stored 3096x4128, Orientation 6 |

What was found in the files, which the issue could only infer:

- **Every smartphone JPEG looked at carries an Orientation, the upright ones too.** The headers of 20 were
  read (`SR0000`, `0002`, `0003`, `0800`, `SS0000`, `0005`, `SS_TEST0001`, `0002`: Orientation **3**, all listed
  3096x4128; `SR0001`, `0096`, `0123`, `0124`, `0400`, `SS0001`, `0003`, `0766`, `0767`, `0777`, `SS_TEST0000`,
  `0003`: Orientation **6**, all listed 4128x3096 or 4128x2322). So `SR0000.jpg`, the "ordinary" file of the
  issue, is stored upside down against its boxes, and i486 raises on it as on the portrait ones.
- **The turn was checked on the pixels, not only by size.** `SR0000` (Orientation 3; one box) was decoded and
  its box drawn on the picture as stored and as shown: as stored it lies on empty background, after the half
  turn on a cyst. `SR0001` (6; one box) and `SR0124` (6; three boxes) were turned a quarter clockwise (6) and
  anticlockwise (8): every box lies on a cyst clockwise, and on background the other way. Read through the
  snippet, the boxes of `SS0766` (6, stored 2322x4128; five boxes) and `SS0001` (6; three boxes) lie on cysts
  too. The half turn is the case the size cannot check, and here the picture as shown is the right frame.
- **Most brightfield `.jpg` files are PNGs.** `BR0066.jpg`, the record's sample ("JPEG", 488 KB), starts with
  the PNG signature, as do 10 other brightfield files looked at; all are 8-bit RGB 640x480 without `eXIf`
  (`BS0000` keeps the camera's Exif, without Orientation, in a `Raw profile type exif` text chunk; `BR0066` has
  an `orNT` chunk of 1). `BR0000`, `0811`, `0829`, `BS0600`, `0800`, `0939` are JPEGs without Exif. Their boxes
  lie on the cysts as stored (`BR0000`, `BR0066`, `BS0939` looked at).

The other files were not fetched (the host answers most requests with 429): a smartphone file whose tag is
missing or does not lead to its entry's size, or a PNG of another kind, raises at the plane that holds it.

See the binding's `reasons` for the planes read through the snippet.
