# png-zip-canvas-picture-folder-masks-i939

PNG pictures of differing height and width in one zip, and their per-object masks where **every picture has a
masks folder of its own**: one binary PNG per object, of its picture's size, under a name that need not say whose
it is. One picture per z plane; its masks merged into one plane of instance ids.

Written for the training set of the 2018 Data Science Bowl (BBBC038), `stage1_train.zip`, 82.9 MB with 30,131
deflated members, read by range:

```
<image id>/
  images/<image id>.png      670 pictures, 8-bit RGBA with alpha 255 everywhere, 9 sizes from 256x256 to 1040x1388
  masks/<nucleus hash>.png   29,461 masks, 8-bit grey holding 0 and 255, 1 to 375 per picture, each of its picture's size
```

A mask's name is a hash that holds neither its picture's name nor a number, so a mask belongs to a picture by the
folder it is in. (Masks of several pictures in one folder, told apart by the picture's name in the file name, are
what `png-zip-canvas-folder-masks-i484` reads; it shares this snippet's canvas and ids.)

## What it returns

- Without `masks`: the pictures, `zcyx` uint8, c being R, G, B, one per z plane, sorted by member name.
- With `masks`: `zyx` uint16, plane k holding the masks of picture k as instance ids, 0 where no mask is.

Both have the shape `(pictures, [3,] canvas height, canvas width)`. `access` is `plane`, `voxel_size_nm` is None
(a PNG's pHYs is a print size, and these files have none).

**Pictures** are 8-bit PNGs: RGB, RGBA whose alpha is 255 everywhere (dropped; any other alpha raises), grey and
grey+alpha (given as R = G = B). Values are as stored. Here 562 of the 670 pictures hold R = G = B (fluorescence
saved as colour) and 108 are in colour; all are read the same way.

**Every plane is a canvas.** The pictures differ in size and an array has one shape, so a picture sits unchanged
in the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, and the rest is 0. Its masks
are put at the same place. Nothing is cropped or resampled; a picture larger than the canvas raises when read.

**A mask must have its picture's height and width**, which the label array reads from the picture's header (the
start of the member). Any other size raises, naming both: nothing says where such a mask would lie.

**A mask is one object**: a one-sample PNG that holds 0 outside the object and one other value inside (0 and 255
here). A file with more values raises with the values found; it is a label image, a mask with soft edges or a
picture, and this snippet guesses no threshold.

**Ids.** The masks of a picture are numbered 1, 2, ... in the order of their file names (as strings), and a pixel
holds the number of the mask that covers it. An id says which object of its picture, nothing else. Where masks
overlap, the one covering fewer pixels is on top (of two that cover as many, the later in name order). In this
dataset no two masks of a picture overlap and none is empty, so every plane holds exactly as many ids as its
folder has files. An empty mask file takes its number, and that id does not occur.

**A picture without masks is a plane of zeros**, and nothing is read for it. That says no object was drawn, not
that there is none. (Every picture of this dataset has masks.)

## Params

- `glob`: fnmatch pattern over the zip's member names for the pictures (`*` also crosses `/`), here
  `*/images/*.png`. It must not take the masks. Without it, or when it matches nothing, the error lists the zip's
  folders with their file counts by extension, folders of one name as one entry:
  `*/masks/ (29461 .png in 670 folders, the first '0007…/masks/'); */images/ (670 .png in 670 folders, …)`.
- `masks` (label form): the pattern of a picture's mask files, from the picture's own folder: folders without
  wildcards, each leading `../` one folder up, then an fnmatch pattern for the file names. `../masks/*.png` names,
  for `<id>/images/<id>.png`, the files `<id>/masks/*.png`. `{stem}` in a folder name stands for the picture's
  file name without extension: `../masks/{stem}/*.png` names `masks/<id>/*.png` for `images/<id>.png`. The file
  pattern takes no `{stem}`. Two pictures that name the same masks folder raise with both. Only files directly
  in the folder count. Chosen from the folders of the `glob` error; when the pattern finds no mask at all, the
  error says where the first picture's masks would be and lists the folders around that picture with their file
  counts.
- `unclaimed` (label form): **what is done with files in a masks folder that the file pattern does not fit.**
  Every file directly in a picture's masks folder (a picture of the array aside) must be a mask. If some are not,
  open raises with them listed (the first 24 by name, and the count), with how many pictures have masks and how
  many have none, and with the number to give. Giving that number as `unclaimed` leaves those files out; open
  raises again whenever the number found differs. Read the list first: masks under another spelling want a wider
  pattern, not this param. This dataset has none.
- `canvas`: `[height, width]`, the same for the raw and its labels. Leave it out once: open then reads the header
  of every picture and raises with the sizes and the canvas that holds them all (here `[1040, 1388]`).

No param needs `harness describe`.

## Requests

Each url is a zip (`io.expand` resolves a glob over zips; a zip whose server does not answer ranges is fetched
whole). Open reads the zip's directory (6.4 MB here, for 32,141 entries) and nothing else. A picture is one read
of the zip from its local header to the next member's. The masks of a picture are one read of the stretch of the
zip from the first of them to the last when that is at most 8 MiB (here a picture's masks lie one after the other,
146 KB at most), otherwise one read each. A label plane also reads the first 64 KiB of its picture for the header.
`io` keeps what it reads in blocks of 1 MiB, so neighbouring pictures and masks share requests. Members are
inflated here and checked against the directory's size and CRC.

Measuring the canvas (open without `canvas`) reads the start of every picture; in a zip of small pictures spread
through the file that is nearly the whole zip (76.5 MB of 82.9 MB here), once.

## Limits

- One zip holds a picture and its masks. Masks are PNGs, one object per file, binary, of the picture's size, each
  picture's in a folder of its own.
- 8-bit PNG pictures only; a palette or 16-bit PNG, or a JPEG, raises.
- The fill around a picture is 0 in both arrays and cannot be told from data by its value. With pictures of very
  different sizes most of a plane is fill: here 334 of the 670 pictures are 256x256 on a 1040x1388 canvas, and
  89% of all pixels of the array are fill. A crop at a picture's edge holds some of it.
- Ids are per picture, in name order; with hash names that order means nothing.
- A picture is decoded whole for any region of its plane, and all its masks for any region of a label plane; the
  last plane built is kept.
