# jpeg-yolo-polygons-boxes-zip-glob-i527

Reads a YOLO set (the layout Roboflow and Ultralytics export) from a zip, where the label files **mix polygon
rows and box rows**: a folder of JPEG images and, beside it, one `.txt` per image. One array is either

- **the images** (no `labels` param): one image per z plane, decoded with `imagecodecs`; an RGB JPEG's samples
  are the c axis (`zcyx`, c = R, G, B), a grey JPEG has none (`zyx`), and with `samples: grey` a grey image
  saved as RGB is read as its one plane (`zyx`); or
- **their labels** (`labels: instance | semantic`): for each of the same images, the rows of its label file
  filled on that image's grid (`zyx`, `uint16`, 0 = background).

A label row is a class id and then either

| numbers after the class id | row | painted as |
|---|---|---|
| 6 or more, an even count | polygon `x1 y1 x2 y2 ...` (YOLO segmentation) | its fill |
| 4 | box `x_center y_center width height` (YOLO detection) | its filled rectangle |

all as fractions of the image width and height. Roboflow writes both kinds into one file when one object was
annotated with the rectangle tool among objects drawn as outlines; in the example four files open with
`4 0.84326171875 0.91796875 0.21337890625 0.00927734375` (the scale bar) above their polygon rows. The catalog's
YOLO polygon snippets (`jpeg-yolo-polygons-zip-glob`, `jpeg-yolo-polygons-glob`, `yolo-polygons-glob`) refuse a
4-number row and its YOLO box snippets refuse a row that is not 5 fields, so none reads such a file. For the
rest this snippet behaves as `jpeg-yolo-polygons-zip-glob`, whose image reading it keeps.

## Params, and how each is chosen

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in
  binding order. The pattern for the images is a param, not a `::` part of the URL: the zip is opened once
  through `io.open` and read in `io`'s cached blocks, far fewer requests than one fetch per member.
- **`glob`** picks the **images**, also for a label array: an `fnmatch` pattern over member names (`*` also
  crosses `/`), matches sorted by name. Anchor it at the folder (`set/train/images/*.jpg`); a bare `*.jpg` also
  matches macOS sidecars (`__MACOSX/.../._x.jpg`), which are not JPEGs and make open fail saying so. Bind
  without `glob`, or with one that matches nothing, and open fails with the zip's folders that hold `.jpg` /
  `.jpeg` members, the number of files in each and a first name: the glob is chosen from that list. A raw and
  its label given the same `glob` (and `shape`) hold the same images in the same order by construction.
- **`samples: grey`** (images only) reads a three-component JPEG as the one plane its R, G and B samples are
  identical copies of. Choose it when the record says the images are grey stored as RGB; an image with a pixel
  whose samples differ raises when it is read, so a colour image is never silently reduced. A one-component
  JPEG is read as it is, so a set mixing both kinds reads as one grey array. Without it, three-component
  images give a c axis and every image must have the first one's number of samples.
- **`labels`** makes the array the labels. The label file of `<dir>/images/<stem>.jpg` is
  `<dir>/labels/<stem>.txt`: the last `images` folder of the path becomes `labels` and the extension `.txt`, the
  rule Ultralytics uses. `instance` fills each row with its 1-based line number in its file (blank lines count),
  so ids restart in every plane. `semantic` fills it with its class id + 1. An empty file and a missing file are
  both an all-background plane (YOLO's convention for an image without objects); when none of the images has a
  label file, open raises and names the file it looked for.
- **`classes`** (needed with `labels`) is the number of classes, `nc` in the set's `data.yaml`. Bind without it
  and open fails with every class id the label files of the array use, how many polygon rows and box rows carry
  each, and the `nc` and `names` entries of the `data.yaml` above the images, e.g. for the example's train split:
  `the label files use class id 0 (461 polygon rows, 0 box rows), ..., 4 (43 polygon rows, 4 box rows);
  annotation_nano-1024/data.yaml in the zip says: nc: 5 names: ['LCN', 'MCV', 'TMCV', 'V', 'scal_bar']`. A row
  whose class id is not in `0..classes-1` fails open with the same list, so a class the binding does not know is
  found, not painted.
- **`leave_out`** (with `labels`) lists class ids, 0-based as in the files, whose rows are not painted: `[4]`
  for a scale bar annotated among the objects, so that an instance label holds the objects only. The other rows
  keep their values (line numbers, or class id + 1), so a left-out row's line number is simply absent. Choose it
  from the class names in the error above. An id outside `0..classes-1` raises with the same list.
- **`shape: [Y, X]`** keeps only the images of that shape. An array has one shape, so a folder of mixed shapes
  is bound as one array per shape that is worth binding. With `shape`, open reads every matched image's JPEG
  frame header (its first 64 KiB, nothing decoded); when no image has that shape the error lists the shapes
  there are. Without `shape` only the first image's header is read, every image must have its shape, and one
  that differs raises at `read` naming itself and its shape (for a label plane the image's header is read then,
  since the fractions are of that image's width and height).

## How rows become pixels

- A pixel belongs to a row when its centre lies inside the closed outline (even-odd rule), with vertex (x, y)
  at `(x * width, y * height)` and pixel `(row, col)` spanning `[col, col + 1) x [row, row + 1)`. A box is the
  outline of its rectangle `x_center ± width / 2`, `y_center ± height / 2` under the same rule, so a box row
  and a 4-vertex polygon row of the same rectangle paint the same pixels.
- Rows are painted largest first, so where two overlap the smaller one is on top and the other's claim to
  those pixels is lost.
- **Every label file of a label array is read and checked at open** (text only, nothing rasterised): the files
  of one `labels/` folder lie together in a zip, so this costs about their size in `io`'s 1 MiB blocks. Open
  fails, naming file and line (the first 5 and the count), on a row that is neither kind (3, 5 or an odd number
  of numbers: keypoints and oriented boxes with extra fields are not read), a class id that is not a whole
  number, a field that is not a number, a number outside `[0, 1]`, or a box whose edge leaves the image by more
  than `1e-6` of its width or height (the rounding of six decimals; within that the edge is clipped to the
  image). So `harness smoke` on one patch already answers for every plane's label file.
- **Access.** `plane`: an image is decoded, or a label file rasterised, whole whatever the region; the last
  plane is kept, so the c planes of one image cost one decode. A zip that `io.open` cannot read by range (a
  deflated inner zip, a server ignoring Range) raises `NeedsFetch` and is staged whole with `io.fetch`.
- **dtype.** `uint8` images (a 12-bit JPEG raises), `uint16` labels (a label file of more than 65535 lines
  raises at open). **Voxel size:** `None`; a JPEG's JFIF density is a print size and the label files carry none.

## Known limits

- **The label ids are fills, not the annotator's own raster.** A training pipeline that rasterises with OpenCV
  (`fillPoly` on rounded vertices, edges included) can differ from this by a pixel along outlines. A polygon or
  box thinner than a pixel can enclose no pixel centre; its id is then absent from the plane.
- A box row is painted as its whole rectangle: the file says no more about the object's outline than that.
  A 4-vertex polygon row (8 numbers) is a polygon, also when an oriented-box export wrote it.
- Instance ids are line numbers per file: the same object in two images has unrelated ids.
- Images of a shape that `shape` does not name are not in the array.
- JPEG is lossy; Exif orientation is not read (the decoder returns the stored pixel grid, which is what
  Roboflow exports, with "auto-orientation" applied and Exif stripped, are annotated on).
- PNG or TIFF images are not read. The class names of `data.yaml` are only quoted in errors; the binding's
  reasons carry them.
- Image shape and sample checks beyond the first image happen at `read`, not at open (unless `shape` is given).

## Example

`examples/zenodo-14995364-polymer-nanoparticles-tem-yolo.yaml`: one 19.7 MB zip at zenodo.org, a Roboflow
YOLOv8 export of 65 TEM images of polymer nanoparticles (1024x1024, grey stored as RGB) split 47 / 11 / 7 into
train / valid / test, with 5 classes (`LCN`, `MCV`, `TMCV`, `V`, `scal_bar`) in 3,063 rows: 3,059 polygons and
4 boxes, the boxes being the scale bar of train's `25_png`, `26_png`, `27_png` and `32_png` (z 13, 14, 15, 23).
Bound as three grey `zyx` raws, three semantic labels (ids 1-5) and three instance labels with the scale bar
left out.

Tested on all of it: every plane of the nine arrays was read through the snippet and compared with an
independent rasterisation of the same files (a full-grid even-odd test for polygons, a pixel-centre interval
test for boxes; images against `imagecodecs` directly), `harness smoke`, `harness describe --binding --planes 47`
(every plane of every label, including the four with a box row after ordinary all-polygon planes) and a test
`harness crop --n 4` pass. In the semantic planes the scale bar's id lies on the black bar of each image (mean
grey 4 inside it, 128 in the background, over the 65 planes), and train z 14's box row fills rows 935-944,
columns 754-972, the rectangle the row gives (x 754.25-972.75, y 935.25-944.75). The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
