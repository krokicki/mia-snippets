# png-zip-dark-threshold-masks-glob-i1114

Reads the PNG images of the folders a glob chooses in a zip as one array, one image per z plane, and the mask
file of each of those images as a binary mask on the same planes. The binding says which side of a threshold
is the object: `foreground: dark` for masks that draw the objects dark on a white background, `foreground:
bright` for white objects on black.

Why it exists: in `mendeley-hms3sjzt7f-anerbc-rbc-anemia` the "binary" masks are 8-bit RGB PNGs in which the
red blood cells are dark and the background is white (255, 255, 255). The cells are not 0 but a darkened
picture of themselves (values from 0 to about 120, R, G and B unequal in most files), with a rim one pixel wide
of lighter values around each. `png-zip-threshold-masks-glob-i440` reads such files but makes a pixel
foreground where it is at least the threshold, which marks the background, and has nothing to turn that round;
`tiff-png-zip-staged-glob-krokicki-39` inverts 1-bit masks only and stages the whole zip, here 7.95 GB. This
snippet is the reader of i440 with the side as a param; `foreground: bright` is i440's reading.

## What it returns

| form | chosen by | array |
|---|---|---|
| image | no `masks` | the stored samples: a grey file is one plane (`zyx`), an RGB file's R, G and B are the c axis (`zcyx`); `uint8` or `uint16` |
| mask | `masks`, `threshold` and `foreground` | `zyx`, `uint8`: 255 on the foreground, 0 elsewhere |

- **URLs.** Each url is a zip (a plain url). `glob` chooses the images among its members; every match is one z
  plane, sorted by name as strings, the zips in binding order. A glob may cross folders
  (`set/*_individuals/images/*.png`): the planes are then the folders' images in name order, folder by folder.
- **Pairing.** The label takes the raw's urls, `glob`, `skip` and `count`, and `masks: [old, new]`: the mask of
  an image is the member whose name is the image's with `old` replaced by `new`. Plane k of the label is
  therefore the mask of plane k of the raw. An image without a mask fails at open, which names it.
- **A mask pixel.** `threshold` parts the stored values: below it a pixel is dark, at or above it bright.
  `foreground: dark` makes the dark pixels 255 and the bright ones 0; `foreground: bright` the other way round.
  The dark values need not be 0 or one value, and the bright ones need not be 255. A grey file's pixel is its
  value. An RGB file's pixel is dark when its three samples are all below the threshold and bright when all are
  at least it; they need not be equal (123, 98, 120 is dark at 128). A pixel whose samples fall on both sides is
  not decided by the file: `read` raises, unless `rgb` says how such pixels are read. Grey and RGB masks may be
  mixed in one array.
- **Checks.** `open_array` reads the zip's directory and the first file (the first mask, in the mask form):
  its header gives the height, width and bit depth, and for images the colour type. Every other file is checked
  against it when its plane is read; one that differs raises there, naming the file, what it holds and the
  `skip` that leaves it out.
- **Access.** `plane`: one file is one z plane, inflated and decoded whole (`zipfile` checks its CRC). The last
  decoded plane is kept, so the patches and channels of one plane cost one decoding.
- **Requests.** The zip is read by range and never staged whole, where the server answers ranges (a server
  that does not is fetched whole, `NeedsFetch`). A file is asked for with one read over the 1 MiB blocks of the
  zip it lies in, which `io` gets in one request and keeps for the job.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

## Params and how they are chosen

Nothing here needs `harness describe`: each param answers an error of this snippet, which lists the choices.

- **`glob`** (needed): bind without it and the error lists the zip's folders with the number of files in each,
  the folder they all lie under named once, e.g. `... has under '<title folder>/AneRBC_dataset/': (the files
  directly in it) (2 files), AneRBC-I/Anemic_individuals/Binary_segmented/ (500 files),
  AneRBC-I/Anemic_individuals/CBC_reports/ (500 files), ...`. Take the images' folders,
  `*/<folder>/*.png`, the whole path from the first folder that tells them apart. A glob that matches nothing
  gives the same list.
- **`masks`** (label): the piece of an image's member name that differs from its mask's and what replaces it,
  `['/Original_images/', '/Binary_segmented/']`. `old` must occur exactly once in every image name. A mask that
  is not in the zip fails at open with the image, the name looked for and the folders.
- **`threshold`** (label, needed with `masks`): 128 for masks that are dark and white with smoothed edges, a
  pixel going to the nearer side. It is compared with the stored values (1 to 255 for 8 bit masks, to 65535 for
  16 bit). It is not a way to read class ids.
- **`foreground`** (label, needed with `masks`): `dark` or `bright`. The file does not say on which side its
  publisher drew the objects, so the snippet does not guess: bound without it, open fails with the two choices
  and what the first mask holds, e.g. (the example) `... The first mask, ...Binary_segmented/001_a.png, has
  407213 of its 1175040 pixels (0.347) below 128 and 767827 (0.653) at or above it`. Decide from the
  publisher's description of the masks, or from another file of the dataset that shows the objects: here the
  `RGB_segmented` picture of each image, which keeps the cells and has the background set to white, is white
  exactly where the mask is. The numbers alone do not decide it; the larger side is not always the background.
- **`rgb`** (label): leave it out first. A mask with pixels whose samples are on both sides of the threshold
  raises at `read`, e.g. (the example) `...Healthy_individuals/Binary_segmented/251_h.png: 17515 of the 1175040
  pixels have R, G and B on both sides of params.threshold 128 (in rows 0..959, columns 0..1223; first at y 0,
  x 409: 123, 98, 142), ... 'mean' (R + G + B < 3 x threshold is foreground, as params.foreground is 'dark')
  makes 8965 of them foreground, 'red' 9241, 'green' 17453, 'blue' 24. R, G and B differ on 556070 pixels of
  the file in all; ...`. Judge from the numbers: a few pixels in one place are a flaw of the file, and `mean`
  reads them without preferring a sample; pixels all over the file mean a coloured mask. Where such a mask is a
  dark or bright picture of the objects (the example) the undecided pixels are those near the threshold, on the
  objects' rims, and `mean` again prefers no sample; where one colour carries the mask, that colour is the
  choice; a file that is no mask is left out with `skip`. The choice changes nothing where the samples agree.
- **`skip`**: patterns over image member names, for an image that is, or whose mask is, of another size, bit
  depth or colour type than the first, or that has no mask. Give the raw and the label the same list.
- **`count`**: the number of planes, from a first open (smoke's `shapes`) or the folders' file counts.

## Known limits

- Only the first file is looked at when the array is opened. A later file that does not fit, and a mask with
  undecided pixels, show at `read` of their plane, so a binding is safe only once every plane has been read,
  or the files are known to be alike. `smoke` reads plane 0 only.
- That a mask has its image's height and width is not checked file by file: each mask is checked against the
  first mask, each image against the first image, and the harness compares the two arrays' shapes.
- An array has one height and width; files of other sizes are left out with `skip`, not padded or cropped.
- Palette PNGs, PNGs with an alpha sample or a transparent colour (`tRNS`), and 1, 2 and 4 bit PNGs raise.
- A mask is taken to have two sides. The snippet does not look for masks that are something else (ids, a
  greyscale picture): thresholding gives a binary mask from any of them. Small specks that a publisher's mask
  holds stay in the label; nothing is filtered by size.
- The whole directory of the zip is read at open (10.8 MB for the example's 43,002 members), once per job.
- On real data: 8-bit RGB images and 8-bit RGB masks with `foreground: dark`, deflated members of one zip
  behind a redirect, read by range. Grey masks, stored members, `foreground: bright`, `skip`, and the error
  paths other than the missing `foreground` and the undecided pixels were exercised on synthetic files only;
  16-bit files, several zips and a server that ignores Range on none (that code is i440's, unchanged).

## Example

`examples/mendeley-hms3sjzt7f-anerbc-rbc-anemia.yaml`: AneRBC-I, the 1000 smear images of 960x1224 (500 anaemic,
500 healthy) and their binary ground truth, in the Mendeley v1 zip (7,950,323,311 bytes, 43,002 members, all
deflated; `data.mendeley.com` answers with a 302 to S3). Raw `zcyx` [1000, 3, 960, 1224], label `zyx` [1000, 960,
1224], both `uint8`; planes 0..499 are `Anemic_individuals/001_a..500_a`, planes 500..999
`Healthy_individuals/001_h..500_h`. All 1000 images have their mask in the directory.

Measured on 14 masks (planes 0, 50, 100, 250, 300, 450, 500, 550, 650, 700, 750, 850, 900, 999), each extracted
independently of the snippet with `io.fetch` of the member, together with its `RGB_segmented` picture:

- every mask is an 8-bit RGB PNG of 960x1224. White (255, 255, 255) covers 0.51 to 0.87 of a plane;
- the white area of the mask is the white area of `RGB_segmented` (the cells in colour, the background removed)
  on every pixel of 13 files and on all but 4 pixels of `001_a`: white is the background, the rest the cells;
- inside the cells the values are low but not 0: the smallest is 0 to 13 per file, the median 14 to 72.
  `Anemic_individuals/001_a` (the record's sample) has R = G = B everywhere; the other 13 are coloured (R, G and
  B differ on 127,959 to 567,545 pixels, i.e. on most of the cells' area) and have 981 to 19,541 pixels with
  samples on both sides of 128;
- 0.017 to 0.068 of a plane is neither white nor below 128: in `001_a` and `251_h`, 0.986 and 0.965 of those
  pixels touch a white pixel and all lie within 2 pixels of one. They are the rim of the cells, which
  `threshold: 128` gives to the background;
- as bound (`rgb: mean`) the foreground is 0.098 to 0.439 of a plane, and no foreground pixel lies on the white
  of `RGB_segmented` in any of the 14. Read by one sample instead, the fraction moves by less than 0.01
  (plane 900: mean 0.4394, red 0.4308, green 0.4474, blue 0.4417).

Read through the snippet and compared with that extraction: the 14 label planes as bound are equal to
`R + G + B < 384`, a 256x256 patch of each to the same patch, and the same planes with `foreground: bright` to
the complement; raw planes 0 and 750 are equal to their members. Without `rgb`, plane 0 (`001_a`) reads and
plane 750 (`Healthy_individuals/251_h`) then raises the error quoted above; without `foreground`, open raises
the error quoted above.

`harness describe --binding` on planes 100/300/500/700/900: `fraction_nonzero` 0.102/0.370/0.341/0.345/0.429
(the draft read with i440 gave the complement, 0.898/0.630/0.659/0.655/0.571) with 5778/1053/1379/691/1116
components. A plane holds some hundreds to a thousand cells; plane 100 (`101_a`) also holds specks, which are in
the publisher's mask: its non-white area has 16,080 components of one pixel, the label 5,589.

Cost: opening both arrays reads the directory once (10.8 MB); an image is 1.3 to 2.3 MB compressed, a mask 0.3
to 1.6 MB. `smoke` fetched 16,797,295 bytes.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
