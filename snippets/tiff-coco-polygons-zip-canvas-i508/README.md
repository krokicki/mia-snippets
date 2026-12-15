# tiff-coco-polygons-zip-canvas-i508

Reads a folder of multi-channel grey TIFF files of **differing height and width**, members of one zip, where each
annotated image has a **COCO JSON of its own beside it** (`<stem>.tif` and `<stem>.json`): one image per z plane
with its channels as c, or the polygons of its JSON painted on the same plane. Written for the HFinder training
set (Zenodo 17091805), whose folders mix sizes, channel counts and pixel sizes under file names that tell none
of them apart.

The same snippet reads the images and the labels, so both place a file the same way: bind a raw and its labels
with the same url and the same `images`, `exclude`, `channels`, `canvas`, `skip_larger` and `skip_fitting`, and
add `labels` (and `categories`) to the label.

## What it returns

- **Images** (no `labels`): axes `zcyx`, the file's dtype, stored values as they are. z is the files, sorted by
  name as strings; they are independent images, not depth. c is the pages of a file in file order (ImageJ
  channels; 1 for a one-page file). A page stored with an ImageJ lookup table (photometric palette) is read as
  its stored grey values, not as colours.
- **Labels** (`labels: instance` or `semantic`): axes `zyx`, `uint16`, 0 where no polygon is. Plane k is the JSON
  of image k.
- **Planes are the TIFFs that have a JSON.** A TIFF without a `<stem>.json` beside it is not in the array, raw
  or label: in the HFinder set such images are labelled by intensity thresholds listed elsewhere, not known to
  be empty. To read every TIFF without labels use `tiff-zip-channel-pages-canvas-krokicki-137`.
- **Placement.** Every plane is `canvas` (or the files' own size where the array's files all have one). A file
  sits unchanged at the top left of its plane: file pixel (y, x) is plane pixel (y, x), so COCO coordinates are
  plane coordinates. The rest of the plane is 0 in both arrays. Nothing is cropped or resampled.
- **Voxel size**: the ImageJ calibration (XResolution/YResolution with the description's `unit`: micron, um, nm,
  mm, cm) as nm per pixel, when every file of the array states the same one; otherwise `None`. Files of one
  height and width often differ in pixel size, so an array that mixes them reports `None`.
- **Access** `plane`: the members are deflated, so any region of a file costs inflating it whole. A region that
  lies on the fill reads no file.

## Polygons

- A JSON must be one image's own: one `images[]` entry, whose `height` and `width` must be the TIFF's (checked at
  open for every plane). All its annotations must carry that entry's `id`. `file_name` is **not** compared: the
  JSON is found by the member's name, and in this set `file_name` often spells the number differently
  (`...-1.tif` for `...-001.tif`).
- `segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels, x right and y down from the image's top
  left corner. Pixel (y, x) is inside an annotation when its centre (x + 0.5, y + 0.5) is inside one of the
  annotation's rings (even-odd rule per ring). The part of a polygon beyond the image is cut; an annotation
  wholly outside its image raises. `bbox` and `area` are not read.
- `labels: instance` gives each annotation its 1-based number among its image's annotations of the chosen
  categories, in `annotations[]` order; ids restart in every plane. `labels: semantic` gives it its
  `category_id` (the files must then agree on their categories' ids).
- Where annotations overlap, the one covering fewer pixels is on top, of equals the later one. A polygon that
  encloses no pixel centre leaves its id unused.
- A plane whose JSON has no annotation of the chosen categories is all background. That says only that the JSON
  draws none there (one JSON of the `Nucleus` folder holds chloroplast polygons alone).
- Run-length masks (`iscrowd` 1 or an RLE object), a ring of fewer than 3 points and an unknown `category_id`
  raise with the file and annotation.

## Z-stacks and time series

A TIFF whose ImageJ description states slices or frames (tifffile axes `ZCYX`, `TCYX`, ...) and that has a JSON
raises at open, with the files named: the JSON states one width and height and not which slice or time point its
polygons were drawn on, so this snippet does not place them on any (and it does not project: a snippet returns
stored pixels). Leave such files out with `exclude`. In the HFinder set none of the 12 stacks has a JSON, so they
are left out as unannotated.

## Choosing params

No param needs another tool: open's errors state what the zip offers.

- **`images`**: the pattern of the TIFFs, e.g. `Arabidopsis_Hpa/*.tif`. Left out, the error lists the zip's
  folders and extensions with their file counts.
- **`channels`**: only where the paired TIFFs differ in their channel count; the error gives the number of files
  of each count. It keeps the files with that count, so a folder is bound as one array per count.
- **`canvas`**, **`skip_larger`**, **`skip_fitting`**: only where the files differ in size. The error lists every
  height x width with its number of files and the pixel sizes they state, and the smallest canvas that holds
  them all. Either give that canvas (smaller files are then padded with 0 to the right and below), or bind the
  sizes as arrays of their own, which has no fill: `canvas: [h, w]` with `skip_larger: true` and
  `skip_fitting: [h', w']` of the next smaller size keeps exactly the files larger than h' x w' and no larger
  than h x w. A crop that crosses an image's edge on a padded plane shows 0 beyond it, in the raw and the label.
- **`exclude`**: files to leave out by name (a stack with a JSON, a JSON that is not COCO).
- **`labels`**, **`categories`**: from what the labels are to say; category names are in every JSON's
  `categories[]`, and a wrong name raises with them. A choice with no annotation in the whole array raises with
  the number of annotations of each category.

## Reading and limits

- The url is the zip itself (one url). `open_array` reads the zip's directory, each paired JSON and the first
  4096 inflated bytes of each paired TIFF (its first IFD; a TIFF that is not a classic ImageJ file is read
  whole through tifffile). Where those reads would be as many requests as the whole zip takes in 8 MiB pieces,
  the zip is fetched whole with `io.fetch` instead (the HFinder zips are 60 to 300 MB with members of a few MB):
  Zenodo limits requests, and answers a few long ones sooner than many short ones.
- `read` verifies that the decoded file has the axes, shape and dtype its first IFD stated at open.
- One series per file; pages that are not channels (`QYX`, `IYX`, RGB samples) raise. All files of an array have
  one dtype. Labels have at most 65535 annotations per image.
- Tested on `Arabidopsis_Hpa.zip` (30 pairs, all planes compared with a separate tifffile reading, painted pixel
  counts within 1% of the COCO `area` of all 529 annotations) and opened on the other five image zips of the
  record.
