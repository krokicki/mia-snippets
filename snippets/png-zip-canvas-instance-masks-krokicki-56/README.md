# png-zip-canvas-instance-masks-krokicki-56

Reads a set of RGB PNG images that **differ in height and width**, members of a zip, as one array (one image per
z plane), and the **instance masks** of those images, stored as one binary mask file per object, as a label
array on the same planes. It was written for image crops cut smaller where a cell lies at the edge of the
field, whose masks were all drawn on one frame with each image centred in it.

**The raw form adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane and the rest of the
plane is 0. The label form adds nothing: a mask file is already the canvas.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The image pattern is a param and not a `::<glob>` part of the URL so that the
  URL is the zip: the harness's `fetch` and `stage` fetch every binding URL, and one zip is one download where a
  member glob is one request per image. A URL with two `::` raises with that explanation.
- **Raw form** (no `masks`). `glob` chooses the images: 8 or 16 bit RGB PNGs (IHDR colour type 2), any height
  and width up to the canvas, sorted by member name as strings. Axes `zcyx` with R, G, B as c, or the samples
  `samples` names (`zyx` when it names one). dtype is the first image's (`uint8` or `uint16`) and every image must
  have it. A grey, palette or alpha PNG, or a file that is not a PNG, raises and says what the file is.
- **Label form** (`masks` given). Same urls, `glob` and `canvas` as the raw it labels, so plane k of both is the
  k-th image; the images themselves are not read. The masks of an image are the members matching `masks` with
  `{stem}` replaced by the image's file name without folders and extension. A mask file is a single-sample PNG
  or a single-page TIFF, told apart by its first bytes and not by its name (the example's masks are TIFFs named
  `.png`), holding 0 and at most one other value, and exactly `canvas` in height and width. Axes `zyx`, `uint16`.
- **Both:** `z` is there for one image too; it is a stack of independent images in name order, not depth.
  `access` is `plane`; voxel size `None` (neither file kind states one).

## Label values

A pixel holds the 1-based number of the mask that covers it, among its image's masks sorted by member name as
strings (`a-1.png` sorts before `a.png`); 0 where no mask does. Ids restart in every plane.

**Where masks overlap, the mask covering fewer pixels is on top**; of two that cover equally many, the later
in name order. A plane holds one id per pixel, so the part of a larger object that lies under a smaller one is
not in the array: the smaller object is whole, the larger one is cut by it. A mask that another covers entirely
(a duplicate file, for example) leaves no pixel, so an id can be absent from its plane.

An image none of whose masks exist is a background plane, and so is the contribution of an all-zero mask.

## Choosing params

- `glob`: the images of one array, anchored at their folder (`data/images/train/*.png`). Without it, or when it
  matches nothing, the error lists the zip's folders with the number of files in each.
- `canvas`: `[height, width]` of every plane.
  - With masks: the masks' height and width. Open without `canvas` names the first mask's size; a mask of
    another size raises at read, naming the file and its size.
  - Without masks: the largest height and the largest width among the images. Open without `canvas` names the
    first image's size; an image larger than the canvas raises at read with its size, and nothing is cropped,
    so a canvas that is too small cannot give a wrong plane.
- `masks`: the member name of one image's masks as a pattern, `{stem}` once and wildcards only after it:
  `data/masks/train/{stem}_RoiRegion_*.png`. `harness list <zip url>` shows the names. The snippet checks it at
  open, from the zip's directory alone: a pattern that matches no member raises listing the folders; a member
  the pattern can match (with any stem) that belongs to none of the bound images raises naming it, so a pattern
  over another split's masks, or a glob that leaves images out, is noticed; a mask that fits two images raises.
- `samples`: only when some samples are empty or unwanted. Bind without it and `harness describe --binding`
  gives each channel's min and max on a plane; a channel that is 0 everywhere (an image saved through a
  single-colour lookup table) is left out by naming the others, e.g. `r`.
- `count`: the number of images from a complete listing, so a changed zip fails at open.

## What the placement means

- An image of `h x w` occupies rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w` of its
  `H x W` plane. That is where an image is when a set of images is made a stack by centring (ImageJ's "Images to
  Stack", copy centre), and it is this snippet's one assumption about how masks drawn on a common frame relate
  to an image smaller than that frame. It is not stated in any file: check it on the data, as the example did,
  before binding another dataset. Masks of the image's own size are not handled (they raise).
- The 0 around a smaller image is not data, and an image may hold real 0 pixels too.
- The canvas is where the masks are, so a label can in principle lie on fill. In the example none does.

## Known limits

- Overlapping objects are flattened to one id per pixel (above). A consumer that needs each object whole needs
  the mask files themselves.
- The placement of an image whose size differs from the canvas by an odd number of pixels is rounded down, half
  a pixel from the centre; the masks of such an image cannot be said to be better aligned than one pixel.
- Checked at `read`, file by file, not at `open`: the size and kind of every image but the first, and every
  mask's size and values. `open_array` reads each zip's directory and, in the raw form, decodes the first image.
- Each file is inflated and decoded whole; a label plane reads all the masks of its image. The last plane built
  is kept, so the patches and c planes of one image cost one decoding.
- Read by range, a file costs the 1 MiB blocks it lies in; reading every plane costs the zip's size. A deflated
  inner zip, or a server ignoring Range, is fetched whole at open.
- RGB PNGs only; a grey PNG raises. 16 bit images, `samples` of more than one letter, PNG masks, nested zips
  and a server without Range were exercised on synthetic data only.
- The pairing of masks and images is by name. Nothing checks that a mask shows the object of its image.

## Example

`examples/ssbd-443-demem-seg-yeast-prospore-membranes.yaml`: SSBD 443 (DeMemSeg), `OriginalData_MMdetDataset.zip`
(27.5 MB, 9,729 deflated files), prospore membranes (PSMs) in sporulating yeast cells, one cell per image.
Three raws and three labels, one per split folder (train 1,706, val 213, test 214 images).

What the files are, measured on all of them (the record describes one sampled crop):

- **Images**: 2,133 8-bit RGB PNGs whose green and blue samples are 0 in every pixel; the data is the red
  sample (0..255), bound with `samples: r` as `zyx`. 2,003 are 200x200; 130 (103 / 14 / 13 per split) are
  smaller in height (152..199) or in width (149..199), never both. 75% of all image pixels are 0: each crop is
  blanked outside its cell.
- **Masks**: 7,593 files named `<image stem>_RoiRegion_<n>-<n>-<n>.png` (8 of them `...-<n>-1.png`). Every one is
  an uncompressed 8-bit single-page TIFF written by `tifffile`, 200x200 whatever its image's size, holding
  {0, 255}. 2 to 5 per image; every image has masks and every mask has its image.
- **Placement**: the masks of the 130 smaller images fit the image centred in the 200x200 frame. With that
  placement all 130 have every mask pixel inside the image's extent (122 with the image at the top left, 126 at
  the bottom right), and 1,125 mask pixels lie on fill or on blanked image pixels (5,799 and 6,675). The offset
  along the short axis that best correlates the masks' union with the image is within one pixel of
  `(200 - size) // 2` for 104 of the 130 (the same estimate on 303 full-size images cut on one side by a known
  amount is within one pixel for 276); averaged over the images, the correlation is symmetric about the centre
  for even differences and highest at the rounded-down centre for odd ones.
- **Overlap** is the dataset's subject: 14.0% of the pixels any mask covers are covered by more than one
  (1,869 of the 2,133 images), and keep the smallest mask's id. The 8 `-1.png` masks are pixel for pixel their
  sibling without `-1`, so their id has no pixel.
- **The COCO files are not used.** Their polygons were traced from these masks on the 200x200 frame, while
  `images[].height`/`width` state each image's own size: 10 annotations of smaller images have coordinates
  beyond the stated size, so filling them on the image's own grid shifts them by up to 25 pixels against the
  image. 4 masks (2 to 5 pixels each) have no annotation.

All 2,133 image planes and 2,133 label planes were read through the snippet from `ssbd.riken.jp` (27.5 MB, the
whole zip) and compared with a separate decoding of the downloaded zip: every raw plane is its file's red
sample at the stated place and 0 elsewhere, and every label plane equals the masks merged by the rule above.
Train plane 11 is `..._Series002_360min_..._CellPoseID_53-0.png` (200x180: 10 columns of fill on each side),
read after the 200x200 plane 10. The example binding's `snippets_commit` is the commit before this snippet's own
(a binding can't name the commit that adds it); a binding written by the worker names a commit that contains
the snippet.
