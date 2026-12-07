# png-nucls-object-mask-krokicki-25

A label only. Reads one mask PNG of the NuCLS datasets (the `mask/` folders; HistomicsTK's "labeled object mask")
as one `yx` plane of nucleus instance ids or of nucleus class codes, on the grid of the mask's RGB image.

## The file

An 8-bit RGB PNG whose three samples are codes, not colours (the datasets' data-format page,
https://sites.google.com/view/nucls/data-format, "Mask format"):

- **sample 0** is the object's class code, from the table that page links (`nucleus_GTcodes.csv`):
  1 tumor, 2 fibroblast, 3 lymphocyte, 4 plasma_cell, 5 macrophage, 6 mitotic_figure, 7 vascular_endothelium,
  8 myoepithelium, 9 apoptotic_body, 10 neutrophil, 11 ductal_epithelium, 12 eosinophil, 99 unlabeled, and
  **253 fov**;
- **sample 1 × sample 2** is the object's id, unique within the mask;
- a pixel without an object is 0, 0, 0.

The **fov** (field of view) is one object like the others (code 253, factors 1 × 2 in the sample), but it is not
a nucleus: it is the rectangle the annotators were asked to fill, painted first, with the nuclei over it. This
snippet returns it as **0**, in both labels. Nuclei also lie outside it (the page: "nuclei may extend beyond the
FOV boundary"), so 0 means "no annotated nucleus here", inside the fov and outside alike.

## URLs

1. the mask PNG;
2. optional: the mask's RGB image (the file of the same name in `rgb/`), a PNG. Only its header is read, for its
   size.

Plain URLs or zip members (`<zip url>::<member>`, stored or deflated). A file is recognised by its first bytes,
so a URL needs no file name (`https://drive.usercontent.google.com/download?id=<file id>&export=download`). A
glob is accepted where it matches one file. One array is one field of view: the fields have different sizes, so
a binding lists each mask as its own `labels` entry, `pairs_with` naming its image.

## The grid: a mask smaller than its image

With the image as second url the array has the image's size. A mask of the same size is returned as it is. A mask
that is **one row and/or one column smaller** is placed at the image's top-left corner: mask row r is image row
r, mask column c is image column c, and the image's last row or column, which the mask lacks, is 0. Any other
difference (a larger mask, or more than one row or column missing) raises at open with both sizes; such a pair
is left out of the binding. Without the second url the array is the mask's own grid.

Why the last row, on the record's sample (field `TCGA-A1-A0SP-DX1_id-5ea4095addda5f8398977ebc_left-11371_top-54469_bottom-54761_right-11671`,
image 368 rows × 378 columns, mask 367 × 378):

- **The file name and the two sizes.** The name gives the field's extent on the slide: right − left = 300 and
  bottom − top = 292 slide pixels. The 378 columns are 300 × 1.26 exactly, so one slide pixel is 1.26 pixels
  here, and the 292 slide rows are 367.92 pixels. The image has that rounded up (368), the mask rounded down
  (367). Both start at the field's `top`, so they differ in whether the last, partial row exists. Placing the
  mask's row 0 on the image's row 1 instead would move every outline by one pixel to make up for a difference of
  0.08 pixel at the far edge.
- **The coordinate CSV** (the record's third sample url; coordinates "in pixel units", for "the corresponding
  image", per the data-format page). All 32 of its objects are in the mask at the same coordinates: for 29 the
  mask object's first row is the CSV's `ymin` and its last row is `ymax` − 1, and the other three are covered
  at one edge by an object painted over them (the mask holds that object's id at the outline's vertices there)
  and agree at the opposite edge. The columns, where image and mask have the same number, relate in the same
  way (`xmin`, `xmax` − 1). An offset of one row would show as `ymin` ± 1 throughout. The CSV's rows run from
  `ymin` 0 to `ymax` 367.
- **What this does not show.** The CSV and the mask are made from the same annotations, so their agreement
  places the mask on the image only as far as the page's statement that the CSV is in the image's pixels holds.
  The picture itself does not decide one row: the darkness of the image inside the outlines against a ring
  outside them changes slowly and without a peak over shifts of −4..+4 pixels, in x as in y (the outlines are
  hand-drawn and half of the objects are boxes). At ±20 pixels it does fall off in every direction, and drawn on
  the image the outlines lie on the nuclei. A missing column was not seen; it is placed by the same origin.

## Params

- **`label`**, must be set (`snippet.yaml` does not mark it required, so that a binding without it gets this
  snippet's error naming the choices):
  - `instance`: a nucleus pixel holds its object id, sample 1 × sample 2, `uint16`. Binding
    `segmentation_type: instance`.
  - `class`: a nucleus pixel holds its class code, sample 0, `uint8`, with the table above. Binding
    `segmentation_type: semantic`.

  Every mask holds both, so the choice is what the binding's label is to be, not something the file decides. A
  binding may list the same two urls twice, once with each.

## What is checked, and the errors

- At open: both files are PNGs (their first 33 bytes), the mask is 8-bit RGB, the sizes fit (above). An HTML
  page a host sends in place of a file raises here as "not a PNG file", with its first bytes.
- At `read`, on the decoded mask:
  - a pixel with a zero in one or two of its samples: not a NuCLS mask (an RGB image as first url, for example);
  - a sample-0 value outside the table: the error lists the file's codes with their pixel counts and the table.
    The codes are not passed through unnamed, because a class label is only as good as its table;
  - `instance` only: two objects whose factors differ and whose products agree (1 × 6 and 2 × 3). HistomicsTK
    numbers objects by pairs (1, 2), (1, 3), … (1, 255), (2, 3), …, so this takes 255 objects in one mask; the
    sample has 33. The documented id would merge two nuclei there, and the snippet raises instead.

## Reading

`access` is `file`: `open_array` reads the two headers (one range read each; for these small files `io`'s first
block is the whole file, and the image is the raw's file anyway), `read` gets the whole mask and decodes it
whatever the region, then returns a copy of the region asked for. The last two planes of the job are kept (the
instance and the class label of one mask), so several crops of a field cost one decode and memory does not grow
with the number of fields a binding lists. A host's `429 Too Many Requests` is waited on as `png-image` does it
(the response's `Retry-After` seconds, 60 s without it, 120 s at most, five times), since the raw of a pair is
read by that snippet from the same host. `voxel_size_nm` is `None`: the file states none (the dataset's page
says 0.2 µm per pixel).

## Known limits

- **Boxes are in the mask as filled rectangles.** The page: "unlike the csv files, masks do not distinguish
  between bounding boxes and segmentations". In the sample 15 of the 32 nuclei are rectangles and 17 outlines
  (the CSV's `type` column). A rectangle's id marks the box around a nucleus, not the nucleus. The mask alone
  does not say which is which, and this snippet does not read the CSV.
- **Objects overlap, and the mask keeps the one painted last.** A covered nucleus is smaller than it was drawn
  (three objects of the sample lost one to five rows or columns at an edge that way).
- **The fov is not returned.** Its region cannot be recovered exactly from the mask either: nuclei are painted
  over its border.
- **One field of view was read**, the record's sample: 32 nuclei, all class 1 (tumor), ids 3..34, each id one
  connected component, 48.3 % of the image's pixels nonzero; its last row (367) is 0. The other class codes, a
  missing column, ids above 255, zip members and all the errors were tested on synthetic masks only (through
  the loader over the harness's range server), the wait on a 429 on a fake `io`.
- **Other size differences are refused**, not guessed: a mask larger than its image, or two or more rows or
  columns smaller, was not seen and raises.
- The QC and noQC folders are on Google Drive, whose folder listing (`drive.google.com`) is not a host the job
  is granted, and `io.list` does not read it: a binding needs each file's id, as the record's sample has them.
