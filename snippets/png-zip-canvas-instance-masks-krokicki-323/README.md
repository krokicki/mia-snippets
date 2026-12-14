# png-zip-canvas-instance-masks-krokicki-323

Reads a set of 8 bit RGB images that **differ in height and width**, members of one zip, as one array (one image
per z plane), and the **instance masks** of those images, stored as one binary grey PNG per object **of its own
image's height and width**, as a label array on the same planes. `png-zip-canvas-instance-masks-krokicki-56`
needs every mask to be the canvas; `png-instance-masks-zip` needs every plane to have one shape and gives an
image without a mask file no plane.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image of `h x w` sits unchanged at row `(H - h) // 2` and column
`(W - w) // 2` of its plane and the rest of the plane is 0. The ids of its masks are placed the same way, so raw
and label stay on one grid. Nothing is cropped or resampled.

## What it reads

- **URLs.** Every url is `<zip url>::<member name or glob>` (`fnmatch` syntax, case-sensitive, `*` also crosses
  `/`), all of one zip. Several urls are a union: each matching member once, sorted by member name. A url
  without `::`, or a glob that matches nothing, raises and lists the zip's folders with their file counts.
- **Raw form** (no `images`). The urls name the images: 8 bit RGB, a PNG (colour type 2, or 6 with an alpha
  that is 255 everywhere) or a JPEG. The first bytes say which, not the name: the example's camera photos are
  JPEGs called `.png`. Axes `zcyx` with R, G, B as c, `uint8`. A grey, palette, 16 bit or transparent file raises
  at read and says what it is.
- **Label form** (`images` given). The urls name the mask files; `images` holds the member globs of the raw's
  images (the part after `::` of each of its urls), so plane k of both arrays is the k-th image by member name.
  Axes `zyx`, `uint16`.
- **Which mask belongs to which image.** A mask of the image `<stem>.<ext>` is named `<stem>_<n>.<ext>` or
  `<stem>_<n>_.<ext>` (both occur in the example), and the two files' folders lie in the same folder
  (`.../train/Images/a.png` and `.../train/Annotation/a_1.png`). The stem is the file name without its last
  extension, whatever it holds (spaces, commas, parentheses, `.svs`), and `<n>` the digits after the last `_`.
- **An image without a mask file is a background plane**, so a label has as many planes as its raw.
- **A mask file without an image has no plane.** Files the urls name that are the mask of none of the images
  (no image of that name beside them, or a name without `_<n>`) make open fail and are listed with the reason
  for each, unless `unpaired` gives their number: they are then left out knowingly, and not read.
- **Both:** `z` is a stack of independent images in name order, not depth. `access` is `plane`; voxel size
  `None` (nothing in these files is read as a pixel size).

## Label values

- A pixel holds `<n>` of the mask that covers it, the dataset's own numbering, and 0 where none does. Ids
  restart in every plane and may have gaps. Two masks of one image with the same number raise at open.
- A mask file is a grey PNG, 0 outside its object and one value inside (255, 249 and 251 occur). A pixel is in
  the object when its value is **more than half the file's largest value**. Other values are allowed on at most
  1% of a file's pixels (the soft edge of a resampled mask, 11 files of the example); more of them, or a colour
  PNG, raises: such a file is an image or a label image, not one object's mask. An all-zero mask adds nothing.
- **Where masks overlap, the mask covering fewer pixels is on top**; of two that cover as many, the higher
  number. The smaller object is whole and the larger one is cut by it.
- **A mask is on its image's grid.** At read, the image's own header gives the height and width its masks must
  have; a mask of another size raises, naming both. The label is therefore placed exactly as the raw is.

## Choosing params

Everything can be chosen from this snippet's errors (`harness smoke` shows them) and `harness list <zip url>`.

- `canvas`: `[height, width]`, the same for a raw and its labels. Bind without it and open fails stating the
  images' sizes from their headers: the most frequent sizes with counts, the tallest and the widest image, and
  the canvas that holds them all. That costs one request per image. An image larger than the canvas raises at
  read, naming the file and its size.
- Urls of a raw: images much smaller than the canvas are mostly fill. Urls that choose images of like size by
  name make one array each, as the example's three do.
- `images` (label form): the raw's member globs, copied.
- `unpaired`: bind without it; the error lists the files that have no image and why. Give their number if they
  are to be left out, or change the urls or `images` if they should have been paired.
- `count`: the number of images from a complete listing, so a changed zip fails at open.

## Known limits

- The fill around a smaller image is 0 and is not data; an image may hold real 0 pixels too.
- Overlapping objects are flattened to one id per pixel. A consumer that needs each object whole needs the files.
- JPEG pixels are the decoder's (`imagecodecs`); Exif orientation is not applied (it is 1 in the three photos
  looked at). Whether a file is lossy is not reported.
- Checked at `read`, not at `open`: each image's kind and size, each mask's size and values. `open_array` reads
  the zip's directory only.
- The zip is read by range through `io`'s 1 MiB blocks: an image costs the blocks it lies in, in one request
  per 8 MiB, and the masks of one image one request when they lie within 8 MiB of each other. A label plane also
  reads the first block of its image, for the header; a plane without masks reads nothing. Each file is decoded
  whole; the last plane decoded is kept, so the patches and c planes of one image cost one decoding, and a
  raw region that lies on fill costs none once the image's size is known. Members staged one by one by
  `harness fetch` are not used: the zip must be readable by range or cached whole.
- Pairing is by name. Nothing checks that a mask shows an object of its image.
- A stored (uncompressed) zip, several urls, RGBA PNGs, a JPEG whose frame header lies beyond its first 256 KiB,
  and the errors were exercised on synthetic data only.

## Example

`examples/zenodo-23677445-normal-colon-crypt-segmentation.yaml`: Zenodo 23677445, one 7.8 GB zip of 6,856
deflated members, of which the binding reads `training/raw_patches_wsi/{train,valid,test}/` (293 images, 1.9 GB;
2,489 masks, 9 MB). Three raws by image name, each with a crypt label (`Annotation/`) and a gland label
(`Annotation_gland/`):

| raw | images | canvas | fill |
| --- | --- | --- | --- |
| 0 | the 131 camera photos `50HD####.png`, all 1536x2048 | [1536, 2048] | none |
| 1 | 86 ROIs of slides 1005466.svs, 1005467, 1005474.svs, 1005475 (379x1378 to 1834x2244) | [1834, 2244] | most planes partly |
| 2 | the other 76 (slides 1005479.svs, 1005481.svs, 1005491.svs, 2019_*, `multi*`, `im*`, `sonni*`, `1`-`5`) | [6281, 5773] | 76% |

What the files are:

- **Masks, all 2,489 read**: 8 bit grey PNGs; the masks of one image agree in size, and every one of the 293
  images has a crypt or a gland mask, which is where the sizes above come from. 2,457 hold {0, 255}, 19 hold
  {0, 249} or {0, 251}, 2 are all 0, and 11 have a soft edge (other values on at most 0.09% of their pixels).
  171 gland masks are named `<stem>_<n>_.png`; no image has two masks of one number. 0.75% of the pixels a
  crypt mask covers and 0.55% of those a gland mask covers lie under more than one mask (82 and 66 images).
- **No mask**: 3 images have no crypt mask (`50HD0065`, `sonni1rotated`, one `2019_09_19` ROI) and 104 no gland
  mask; their planes are background.
- **No image**: 7 mask files (`unpaired`), named in the binding's reasons. One of them,
  `train/Annotation/1005467 (1, 8330, 22110, 1367, 609).png`, has no `_<n>`: it is a mask (609x1367 grey, 0 and
  255, one object of 84,915 pixels), not a copy of an image, and no image of that name exists in any split.
  There is therefore no plane of it to read; the snippet lists it and reads on.
- **The size in a name is not always the file's**: `1005479.svs (1, 5323, 37119, 4149, 6193).png` is 3240x4149
  and `... 6194).png` 3457x4112 (image header and masks agree). The snippet takes sizes from the files.
- **Images**: the three photos looked at (`test/50HD0003`, `train/50HD0065`, `valid/50HD0084`) are JPEGs with
  Exif under a `.png` name; the two ROIs looked at are RGB PNGs. How many of the 293 are JPEG was not counted.

Read through the snippet from `zenodo.org` and compared with a separate decoding of the same members: 5 raw
planes and 14 label planes of 7 images (the three photos above after and before ROIs of other sizes,
`test/1005466.svs (1, 12698, 31042, 1037, 529)` at 529x1037, `test/1005479.svs (1, 19081, 47977, 2674, 2270)`
with gland masks of both name forms, and the labels of the two 1005479 ROIs above). Every raw plane is its file's
pixels at the stated place and 0 elsewhere, every label plane the masks merged by the rule above, and the planes
without masks are 0. Zenodo answered most requests from this address with 429 during the work (the harness
waits them out), so the other 288 images were not decoded: their kind is checked when they are read. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
