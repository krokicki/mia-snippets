# png-zip-canvas-mixed-masks-krokicki-324

Reads a set of grey PNG images that **differ in height and width**, members of a zip, as one array: one image per
z plane. With `masks` it reads the mask file of each of those images on the same planes as a **binary mask**,
where the mask files of one folder **differ in PNG layout**: 1-bit grey, 8-bit grey and 8-bit RGB with alpha in
the example, drawn by different people with different tools.

It was written for a folder of SEM micrographs (561x800 to 1800x2560 pixels) with one hand-drawn mask per image.
`png-zip-canvas-glob-krokicki-73` reads the images, but wants every mask of an array to have the first one's bit
depth and colour type and returns their stored values; `png-zip-grey-glob-krokicki-92` wants one size and 8 or 16
bit files.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given; always 0 in a mask). Nothing is cropped or resampled. Size classes
(`skip_larger`, `skip_fitting`) keep the fill small: an array per group of sizes.

**The label form does not return the masks' stored values.** It returns 0 and 255, decided by a threshold (see
*How a mask file becomes a binary mask*).

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The image pattern is a param and not a `::<glob>` part of the URL so that the
  URL is the zip: the harness's `fetch` and `stage` fetch every binding URL, and one zip is one download where a
  member glob is one request per image. A URL with two `::` raises with that explanation.
- **Images** (`glob`). 8 or 16 bit grey PNGs (colour type 0), stored or deflated in the zip, sorted by member name
  as strings. All images of one array have one bit depth; an image of another layout (RGB, palette, alpha, fewer
  bits) or a file that is not a PNG raises at open, and the error counts the images of each layout.
- **Raw form** (no `masks`). Plane k is the k-th chosen image, as stored. dtype `uint8` or `uint16`.
- **Label form** (`masks: [old, new]`). Same urls, `glob`, `canvas`, `skip_larger`, `skip_fitting` and `count`
  as the raw it labels. The planes are chosen from the *images'* headers exactly as in the raw form, so plane k
  of both is the k-th image; plane k is then read from that image's mask, the member whose name is the image's
  with `old` replaced by `new`, and placed where its image is. dtype `uint8`, values 0 (background) and 255
  (foreground).
  - The header of **every mask** is read at open: a mask of another height or width than its image raises there,
    as does a layout that is not read (a palette PNG, 16-bit samples), and that error counts the masks of each
    layout.
  - Layouts read, mixed freely in one array: grey of 1, 2, 4 or 8 bits; 8-bit grey with alpha, RGB, and RGB with
    alpha.
- **Both:** axes `zyx`; `z` is there for one image too: it is a stack of independent images in name order, not
  depth. `access` is `plane`. Voxel size `None`: nothing in a PNG is read as a pixel size.

## How a mask file becomes a binary mask

Each mask is first brought to one brightness per pixel on the 8-bit scale, 0 (black) to 255 (white):

| the mask file | brightness of a pixel |
|---|---|
| 8-bit grey | its sample |
| 1, 2 or 4 bit grey | its sample scaled to 0..255 by the PNG decoder: 1-bit 0/1 is 0/255, 2-bit 0..3 is 0, 85, 170, 255, 4-bit 0..15 is 0, 17, ..., 255 |
| RGB | the value of its three samples, which must be equal: a pixel whose R, G and B differ raises at read (colours that stand for classes are not this snippet's) |
| with alpha (stored, or from a transparent colour) | as above, and every pixel must be opaque (alpha 255): a mask with a transparent pixel raises at read, because the file does not say whether transparent means background |

Then **a pixel is foreground (255 in the array) when its brightness is at least `threshold`, and background (0)
below it**. `threshold` is 128 when the binding does not give one.

Why a threshold and not "every nonzero pixel": a hand-drawn mask is black and white, but its edges are often
smoothed by the drawing tool or by resampling, and a saved file then holds a few greys along the outline. Half of
full scale reads each such pixel as the nearer of black and white. In the example, 79 of the 147 8-bit grey masks
hold values between 1 and 254: 405,960 pixels, 0.09% of the pixels of those 147 masks, 80% of them within one
pixel of the outline that the threshold draws (85% within two). The foreground of the 147 masks is 13.499% of
their pixels at threshold 1, 13.460% at 128 and 13.412% at 255, so the choice moves outlines by a pixel and
nothing else. The record's notes for the example say to threshold at 128. The 1-bit masks and the RGB-with-alpha
masks hold only black and white and read the same at every threshold.

The harness writes `segmentation_type: binary` labels as `value != 0`, so the 255 of this array is its
foreground. A binding that gave the stored values to the harness instead would mark every grey pixel, also a
brightness of 1, as foreground.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); `harness list <zip url>`
shows the member names.

- `glob`: the images of one array, anchored at their folder (`data/full/image/*.png`), which keeps out copies in
  other folders such as `__MACOSX/` (`*` crosses `/`). It is `fnmatch` syntax, so a `[` in a folder name is
  written `[[]` and a `]` as `[]]`. Without it, or when it matches nothing, the error lists the zip's folders with
  the number of files in each.
- `canvas`: bind without it and the error lists the sizes with the number of images of each, e.g. (the example)
  `the 237 images are 561 to 1800 pixels high and 800 to 2560 wide (height x width: 126 are 900x1280, 57 are
  1800x2560, 39 are 898x1280, 7 are 899x1279, 4 are 1080x1536, 2 are 561x800, 1 is 850x1280, 1 is 1794x2560)`.
  A canvas smaller than the largest image gives the same list and names one image that does not fit.
  - Where the sizes are close (898x1280 and 900x1280), one canvas of the largest holds them with a few rows of
    fill.
  - Where they are far apart, bind size classes, one array per group, so that no plane is mostly fill: the
    smallest group with `canvas: <its largest size>, skip_larger: true`, each next one with its own canvas,
    `skip_larger: true` and `skip_fitting: <the canvas of the group below>`; the largest needs no `skip_larger`.
    Every image is then in exactly one array. An array whose canvas is no larger than the crop size is cropped
    whole, one image per crop.
- `skip_larger`, `skip_fitting`: as above. Give the label the same values as its raw.
- `fill` (raw form): 0 unless the images have a uniform background of another value, which the plane then
  continues. With size classes that hold their images nearly exactly it does not matter.
- `masks`: the piece of an image's member name that differs from its mask's, and what replaces it
  (`['/image/', '/label/']`). A mask that is not in the zip raises at open, naming the image and the member
  looked for.
- `threshold` (label form): leave it out, which is 128, for masks that are black and white with or without
  smoothed edges. Give 1 where the publisher says that every nonzero pixel belongs to the object, or another
  level where the publisher documents one. It is not a way to read class ids or a probability map: masks whose
  values are ids need a snippet that returns stored values.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The planes are independent images. z is the order of the member names.

## Known limits

- **Open costs a 1 MiB block per image.** A PNG's size is in the file only, so `open_array` reads the first bytes
  of every image the glob matches, and in the label form of every mask. `io` reads in 1 MiB blocks: for images
  larger than that, as in the example (1.5 MB on average), it is one block per image (192 MB for the example's
  237 images and their masks, once per job: blocks are cached, and the arrays of one job share them). Headers
  closer together than 1 MiB are read in one request of up to 64 MiB.
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the patches of
  one image cost one decoding. A region that lies on the fill reads nothing.
- Read by range, a file costs the 1 MiB blocks it lies in. A deflated inner zip, or a server ignoring Range, is
  fetched whole at open.
- The size classes are rectangles given by the binding; an image no class holds is in no array.
- Images are grey only (no RGB c axis); masks of palette PNGs and 16-bit masks are not read.
- That R, G and B are equal and alpha is opaque is checked when a mask is read, not at open: a mask that fails it
  raises in the middle of a job. The headers cannot say it.
- A mask is taken to be black and white. The snippet does not look for masks that are something else (ids, a
  greyscale copy of the image): thresholding gives a binary mask from any of them.
- On real data: 8-bit grey images, and 1-bit grey, 8-bit grey and 8-bit RGB-with-alpha masks, all deflated
  members of a plain zip URL. 16-bit images, 2 and 4 bit grey, grey-with-alpha and RGB masks, transparent
  colours, stored members, nested zips and the error paths were exercised on synthetic files only.

## Example

`examples/mendeley-z6459vntbr-microplastics-sem.yaml`: Mendeley Data z6459vntbr, `dataset1.zip` (758 MB, 1,999
members), SEM micrographs of microplastic particles and fibres with a mask of the plastic in each. The folder
`dataset1/[datasets_full]_Exp1_Exp4/` holds 237 images in `image/` and 237 masks of the same names in `label/`.

Measured on all 474 files (the record describes one sampled pair):

- **Images**: 8-bit grey PNGs, values 0..255. Eight sizes: 126 of 900x1280, 57 of 1800x2560, 39 of 898x1280, 7 of
  899x1279, 4 of 1080x1536, 2 of 561x800, 1 of 850x1280 and 1 of 1794x2560 (height x width).
- **Masks**: each exactly its image's size. 147 are 8-bit grey (68 hold only 0 and 255, 79 also values between,
  as under *How a mask file becomes a binary mask*; every one holds 255), 83 are 1-bit grey (41 `polyester_*`, 20 `PAN_*`,
  12 `PE_*`, 10 `PP_*`), 7 are 8-bit RGB with alpha (`p8`, `p12`, `p13`, `p23`, `p26`, `p29` and
  `p31polyester_fibre.png`: R = G = B, 0 or 255, alpha 255 in every pixel).
- 103 `._*` files under `__MACOSX/dataset1/[datasets_full]_Exp1_Exp4/` are not matched by the glob, which is anchored at
  `dataset1/`.

Bound as four raws and four labels, one pair per size class, so that all 237 images are bound and at most 5.6% of
a plane is fill:

| raw / label | canvas | images | sizes in it | fill |
|---|---|---|---|---|
| 0 | 900x1280 | 173 | 900x1280, 898x1280, 899x1279, 850x1280 | 0.09% |
| 1 | 1800x2560 | 58 | 1800x2560, 1794x2560 | 0.006% |
| 2 | 1080x1536 | 4 | 1080x1536 | none |
| 3 | 561x800 | 2 | 561x800 | none |

All 237 raw planes and 237 label planes were read through the snippet from the S3 host (359 MB) and compared with
a separate decoding of the downloaded zip, the planes chosen there independently: every raw plane is its image at
the stated place and 0 elsewhere, every label plane is 255 where its mask's brightness is at least 128 and 0
elsewhere. Among them, as the issue asks: label 0 plane 0 is `Dove_men_acrylates_copolymer_microbeads_002.png`
(8-bit grey; 249,252 foreground pixels, where 250,579 are nonzero in the file), plane 52 `PAN_01_2kV.png` (1-bit
grey; 335,213) and plane 128 `p12polyester_fibre.png` (RGB with alpha, 899x1279; 244,742); label 3 plane 0 is
`PS_Isopropyl_Alcohol_Suspension_0082.png` (561x800; 67,615, where 69,911 are nonzero) and label 1 plane 12
`Particle_2_No0001.png` (1800x2560; 1,031,954, where 1,036,084 are nonzero). `harness describe --binding` on
every label plane it measures (100 of 173, 58, 4 and 2) finds one id, 255, on each; `harness crop --n 4` made 4
of 4 crops with no rejection, and `harness verify` passed them with a record that names a licence (the issue's
record block has no `license`, without which verify reports `crop.json has no licence`).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
