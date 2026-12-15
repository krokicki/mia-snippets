# tiff-name-boxes-zip-glob-i471

Reads bounding boxes that a set of image files carries in its **file names**, and rasterises them as a label: one
z plane per file, `uint8`, 1 inside the file's box and 0 outside.

```
04_bounding_box_expert/Ov(Pt)_0133[989, 1172, 1276, 1467].tif
04_bounding_box_expert/Ov_216[1137, 1375, 25, 205].tif
                       <stem>[n, n, n, n].<ext>
```

A name is a stem, four whole numbers in one pair of square brackets (commas between them, spaces allowed) and an
extension. The stem is the image the box belongs to; the numbers are the box's four edges. There is one box and
one file per image. No catalog snippet read a box from a file name before this one (the others read VOC XML, YOLO
tables, CSV, JSON).

Everything the label needs is in the listing, so with `shape` given the snippet fetches a zip's directory and
nothing else.

## urls

Zip members or the files of an HTTP directory, chosen by glob: `<zip url>::<glob>` or `<dir url>/::<glob>`,
several urls allowed. Every file the urls stand for must carry a box in its name: a name of another form raises,
and the error quotes it, so no file is passed over silently. Two files with the same stem in the same folder
raise as well (one box per image).

`[` opens a character class in a glob (`fnmatch`), and these names contain one. A glob such as
`04_bounding_box_expert/*.tif` is not affected. A url that names a single file writes the bracket as `[[]`:
`...::04_bounding_box_expert/Ov_216[[]1137, 1375, 25, 205].tif`.

## The array

- `zyx`, one plane per file; `yx` for a single file (as `tiff-jpeg-voc-zip-glob` returns a single image).
- `uint8`: 1 on the pixels of the box, 0 elsewhere. With one box per image the object number is 1 on every
  plane, so the label can be bound as `instance` (or `binary`). The box is a filled rectangle, not an outline of
  the object.
- `access: plane`: any part of a plane is computed from four numbers, and `read` makes only the part asked for.
- `voxel_size_nm: None`: a file name states no pixel size.

**Plane order.** Planes are sorted by the url up to the bracket, i.e. by folder and stem. An image reader that
sorts `<stem>.<ext>` by the url without its extension (`tiff-jpeg-voc-zip-glob`, `tiff-yolo-boxes-stems`) has
the same order, so plane k of the label belongs to plane k of the raw. Sorting the full names would not do: the
bracket changes the order where one stem begins another (`Ov_21[...` sorts after `Ov_216[...`, `Ov_21.tif` before
`Ov_216.tif`). The snippet sees only the label's files; that the two sets of stems are the same is for the
binding's author to check from the two listings (`harness list`), and the harness checks the plane count and the
grid against the raw.

## Params

All three are chosen from the names and from one look at a box; none needs `harness describe`.

- `order` (always needed): the names `y_min`, `y_max`, `x_min`, `x_max` in the order the four numbers stand in a
  name, e.g. `[y_min, y_max, x_min, x_max]`. Leave it out and the error lists what the names offer: the range of
  each of the four numbers, the grid, and every one of the 24 orders in which each name is a box of at least one
  pixel inside the grid. Often only one order is left, as in the tested dataset. Where several are left, the
  names cannot decide and a documented or drawn box must.
- `inclusive` (always needed): `true` when `y_max` and `x_max` are the last row and column inside the box (rows
  `y_min..y_max`), `false` when they are the first past it (rows `y_min..y_max - 1`). The names can tell the two
  apart only at the limits (a maximum equal to the grid size needs `false`, a box with equal minimum and maximum
  needs `true`); otherwise look at one box as drawn or documented. In the tested files the box is burned into
  each TIFF, which settled it.
- `shape` (optional): `[rows, columns]` of the images the boxes were drawn on, the y and x of the raw array
  (smoke prints the raw's shape). With it no file is fetched. Without it the grid is read from the files
  themselves, which must then be single-image TIFFs on the image's grid (copies of the image with the box drawn
  in): the first file's header at open, and each plane's own header when the plane is first read, which must
  state the same size. That costs the file where a zip member is deflated (it is staged whole for its header), so
  give `shape` when the grid is known; the harness compares the label's y and x with the raw's either way.

A box that does not lie inside the grid, or that is empty, raises at open with the names concerned.

## Tested on

`figshare-24712389-opisthorchis-viverrini-egg-detection`: 148 brightfield fields, 1920 x 2448 RGB, in
`03_obj_det_testing_dataset.zip` as `<stem>.tif`, and the expert's box for each in the member names of
`04_bounding_box_expert.zip`, `<stem>[a, b, c, d].tif` (each TIFF a copy of the field with the box drawn in red).
The deposit has no annotation file. What was checked on the data:

- All 148 expert TIFFs were decoded. Each is 1920 x 2448 x 3, and its red rectangle (colour 237, 28, 36, an
  outline 5 pixels thick) has the bounding box rows `a..b`, columns `c..d` exactly, with the pixel count of an
  outline whose two ends are inside. So the order is `[y_min, y_max, x_min, x_max]` and the upper numbers are
  inclusive. The record's guess `[y1, x1, y2, x2]` does not fit 39 of the names.
- Every label plane read through the binding is a filled rectangle whose extent equals that red rectangle's.
- The stems of the two zips are the same 148 (`Ov(Pt)_NNNN`, `Ov(Pt)_NNN`, `Ov_NNN`), and the raw array's and
  the label array's files pair stem for stem at every z. On three planes (0, 80, 147) the raw plane differs from
  the expert TIFF only on pixels inside the label's box (the red outline).
- `harness smoke`: raw `[148, 3, 1920, 2448]`, label `[148, 1920, 2448]`, no warnings or errors. With `shape`
  the label costs no bytes beyond the zip directory; without it, the first expert TIFF (about 7 MB).

## Limits

- One box per image and one image per stem. A deposit with several boxes for an image (several files with one
  stem) is not read; the error names the files.
- Whole, non-negative pixel numbers only, and only the form `[n, n, n, n]` directly before the extension: of
  several brackets in a name the last is the box and the others belong to the stem.
- The class of a box is not in the name: every box is painted 1, and the binding's label key names the class.
- With `shape` given the files are never opened, so a file whose image has another size is not noticed (the
  record says the shape does not vary; all 148 headers of the tested set were read once and agree).
- The rectangle is the annotator's box, not the object's outline.
