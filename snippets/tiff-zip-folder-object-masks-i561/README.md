# tiff-zip-folder-object-masks-i561

TIFF images in one zip, each in a folder of its own, and the per-object masks that lie in a subfolder of that
folder: one binary PNG per object, of the image's size, named by a number. One image per z plane; the masks of
one subfolder merged into one plane of instance ids.

Written for "Dataset with segmentations of 75 stained cell images over P3HBV polymer films" (Zenodo 13378559),
one zip of 131.8 MB with 8,895 deflated members, read by range:

```
P3HBV_scan_masks/<1.0|1.5|2.0|2.5|3.0>/<n>/
  <name>_ch00.tif          one RGB image per folder, 1440x1920x3 uint8, LZW (75 in all)
  cell_masks/<k>.png       one mask per cell, 8-bit grey, 0 and 255 (4,412 in all); the folder is
                           cell_mask/, without the s, in 1.5/13
  nuclei_masks/<k>.png     one mask per nucleus (4,408 in all)
```

The masks are named `1.png`, `2.png`, ... and hold nothing of their image's name. A mask belongs to the image in
whose folder its subfolder lies; that is the only tie, and it is what `masks` follows.

## What it returns

- With `masks` (labels): `zyx` uint16, plane k holding the masks of image k as instance ids, 0 where no mask is.
- With `sample` (raw): `zyx` uint8, plane k being that one sample of image k (0 red, 1 green, 2 blue).

Both have the shape `(images, height, width)` and the same plane order: the images that `glob` chooses, sorted by
member name as strings, which is the order `io.expand` gives the glob url `<zip>::<glob>` (so the labels also lie
plane for plane on an array of `tiff-zip-glob-rgb` over that url). Here plane 0 is `1.0/1/`, plane 1 `1.0/10/`,
plane 8 `1.0/3/`, plane 19 `1.5/13/`. z counts images; it is not depth. `access` is `plane`.

`voxel_size_nm` is None. Open reads no image, so it could not report a calibration; these TIFFs have none (the
record found none in the header, and none is published).

**Ids.** The masks of an image are numbered 1, 2, ... in name order, runs of digits compared as numbers (`2.png`
before `10.png`), and a pixel holds the number of the mask that covers it. In this zip every one of the 150 mask
folders holds `1.png` to `n.png` without a gap (from the zip's directory), so id k is file `k.png`. A folder with
gaps would be numbered through, and the file's number would not be kept. An id says which object of its image and
of its kind: cell 17 and nucleus 17 of an image are not stated to be the same cell, and 52 of the 75 images have
different numbers of cell and nucleus masks.

**Where masks overlap**, the one covering fewer pixels is on top; of two that cover as many, the later in name
order. A small object therefore stays whole on a larger one it lies in.

**What counts as inside a mask.** A mask is a PNG with one sample per pixel; the object is where the value is at
least half the file's largest (255 of 0/255). A file of zeros is an empty mask: it takes its number, and that id
does not occur in the plane. A file with more than 5% of its pixels between 0 and its largest value raises (a
picture or a label image, not one object), and so does a PNG with several samples per pixel.

**An image and every mask must have `shape`.** A mask of another size raises when read, naming the file: nothing
says where it would lie. An image of another size or dtype raises too; nothing is resized or rescaled.

**An image without masks raises at open**, and is not read as a plane of background. The error names the image
and lists what its folder holds, the subfolders with their file counts. With `cell_masks/*.png` here:
`... finds no file for 1 of the 75 images ... The folder of 'P3HBV_scan_masks/1.5/13/3-3_Image019_ch00.tif' holds:
cell_mask/ (47 .png); nuclei_masks/ (46 .png).` An image that truly has no masks is left out with `glob`, in the
raw as well.

## Params

- `glob`: fnmatch pattern over the zip's member names that fits the images and nothing else (`*` also crosses
  `/`), the same for raw and labels. Without it, or when it matches nothing, the error says how many files of each
  extension the zip holds, with one name each, and lists its largest folders.
- `masks` (label form): the pattern of an image's mask files from the image's own folder, `<folder>/<files>`.
  Each step is an fnmatch pattern that stays within its step (a `*` does not cross `/` here), so
  `cell_mask*/*.png` names `<image folder>/cell_masks/<k>.png` and `<image folder>/cell_mask/<k>.png`. One label
  array is one kind of object: a pattern that fits files in two subfolders of one image (`*/*.png`) raises with
  both. Chosen from the folder names in the `glob` error and in the error for an image without masks.
- `sample` (raw form): which sample of the images, counted from 0. Left out, open reads the first image and
  raises with what each sample holds; here `sample 0: values 0 to 0, 0.0% of the pixels nonzero; sample 1: values
  0 to 255, 99.3% ...; sample 2: values 0 to 255, 87.0% ...`. Red is empty, green is FITC, blue is DAPI.
- `shape`: `[height, width]` of every image and mask, the same for raw and labels. Left out, open reads one file
  (the first image's first mask, or the first image) and raises with the size to give.
- `count`: the number of images the glob chooses. Open raises when the zip gives another number.

`masks` and `sample` are exclusive; an array with neither raises as the raw form does, with the samples. No param
needs `harness describe`.

## Requests

Each url is a zip, without `::` (a zip that cannot be read by range is fetched whole). A `harness fetch` of the
binding therefore caches the zip, and the masks with it; a glob url would cache the images only.

Open reads the zip's directory through `io.open` (here 795 kB at the end of the zip, which `io` takes as its last
two 1 MiB blocks, 1.8 MB) and, with `shape` given, nothing else. A label plane is one read of the zip from the
first to the last mask of that image's folder. In this zip the masks of a folder were written one after the
other with nothing between them, in all 150 folders (from the directory's offsets): the 39 cell masks of `1.0/3/`
are one stretch of 59,628 bytes, and a folder's stretch is 2 kB to 175 kB. So a plane's masks come in one
request, not one each. Masks further apart than 64 KiB would be read as separate stretches, and a stretch is at
most 8 MiB. An image is one read from its local header to the next member's (0.86 to 2.9 MB here). `io` asks for
whole 1 MiB blocks and keeps them for the job, and an image and its two mask folders lie together in the zip
(3.1 MB at most), so the raw plane and both label planes of one image cost 1 to 4 blocks together. Members are
inflated here and checked against the directory's size and CRC.

## Limits

- One image per folder, its masks in subfolders of that folder, all in one zip. Masks in the image's own folder,
  or tied to it by name, are other layouts.
- Images are single-page TIFFs with a sample axis (RGB, contiguous or as separate planes), uint8. A grey TIFF,
  a stack or another dtype raises when read, with what the file is.
- A wrong `sample`, a wrong `shape` and a file that is not a mask are found when a plane is read, not at open.
- An image and its masks are decoded whole for any region of the plane; the last plane built is kept.
- Ids are per image and per masks folder. Overlaps are resolved as above, so a covered part of a larger object is
  not in the plane.
