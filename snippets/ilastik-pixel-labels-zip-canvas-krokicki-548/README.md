# ilastik-pixel-labels-zip-canvas-krokicki-548

Reads the brush labels (scribbles) of an ilastik **Pixel Classification** project (`.ilp`, an HDF5 file) that is
a member of a zip, as one array: one z plane per image file of the same zip (`zyx`), the planes in the order of
the files' names, so that the array pairs with a raw that reads those files by glob. Written for
`zenodo-23857687-mitofi-mitochondria-morphology-labels`, where `MitoFI_scribbles_ilastik.zip` holds 31 field
TIFFs and `mitofi_scribbles.ilp`, the project that was painted on them.

`ilastik-pixel-labels-zip-krokicki-368` reads such a project when its images have one size and a channel axis.
This project has neither, and that snippet refuses it twice:

- **The images differ in size** (21 of 1024x1024, 3 of 512x512, 7 of their own sizes from 251x357 to 371x276).
  Here each image's labels lie unchanged in the centre of a `canvas` the binding gives, as the canvas readers of
  the images place them (`tiff-png-masks-zip-canvas-glob-krokicki-309` reads these fields), and `skip_larger` /
  `skip_fitting` choose the images by size as that reader does, so a project binds as size classes.
- **The images have no channel axis** (grey 2D, `axistags` y, x), and ilastik's label image always has one: the
  blocks are `[161, 252, 1]` with `blockSlice` `[345:506,252:504,0:1]` for an image of `[1024, 1024]`. The last
  axis is the channel the image lacks and is dropped.

## How ilastik stores the labels

- `Input Data/infos/laneNNNN/Raw Data` describes input image NNNN (a "lane"): `filePath` (relative to the
  project, or absolute; here `fields\field_00_leica.tif`, written on Windows), `nickname` (the file name without
  its extension, unless a user changed it), `shape` and `axistags` (vigra's JSON; the keys in order are the
  image's axes, here `y`, `x`, each with a `resolution`), and `axis_units` (JSON, here `{"y": "um", "x": "um"}`).
- `PixelClassification/LabelSets/labelsNNN` is the label set of lane NNN. It holds datasets `block0000`,
  `block0001`, ... (uint8), each the bounding box of the painted pixels in one tile of the image, with a
  `blockSlice` attribute: the block's place in the label image, one `start:stop` per axis. The label image has
  the image's axes and one channel; an image without a channel axis gets one at the end. A lane nobody painted
  on has an empty group.
- `PixelClassification/LabelNames` names the values: 0 is not labelled, k is the k-th name.

## What it reads

- **URL.** Exactly one, `<zip url>::<member>.ilp`. A deflated member is staged whole with `io.fetch`
  (`access: file`; the project here is 27 MB, 6.7 MB deflated); a stored one is opened by range with `io.open`
  and h5py's file-object driver (`access: plane`). `io.list` reads the zip's directory for the image names. No
  image file is read: sizes come from the project.
- **Planes.** `params.images` is a glob over the zip's member names; its matches, sorted by name as strings,
  are the candidate planes, and the size params below keep some or all of them, in that order. The zip glob
  readers of the images sort the same way, so the same glob and the same size params give the same files in the
  same order.
- **Which lane is a file's plane.** A lane names a file when the last part of its `filePath` is the file's name
  (either kind of slash), or its `nickname` is the file's name with or without the extension. The order of the
  lanes is never used. Where pixels depend on it the naming has to be unambiguous, and anything else raises with
  the lanes concerned:
  - every matched file must be named by a lane, so a glob that matches something the project does not know
    (the `.ilp` itself) is refused and not read as empty planes;
  - a file may be named by one lane that holds labels at most;
  - a lane that holds labels may name one of the matched files only.

  Lanes without labels paint nothing; they only state their file's size.
- **An image's size** is the one its lane states (`shape` read through `axistags`): the labelled lane's, or for
  a file without labels the one size the lanes that name it state. A file without a stated size raises.
- **A plane** is zeros of the canvas's height and width; the image's corner is at row `(height - h) // 2` and
  column `(width - w) // 2`, and the lane's blocks are written at their `blockSlice` from there. A file whose
  lane has no labels is a plane of zeros (`field_26_leica.tif` here). Without `canvas` the images of the array
  must have one size and the planes are the images.
- **Values** are returned as stored, in the blocks' dtype (`uint8`): 0 not labelled, k the k-th of
  `LabelNames`, here 1 `Mitochondria`, 2 `Background`. The binding repeats the names in `label_names` and open
  fails when the project states others, so what a value means is said in the binding and checked against the
  file. These are scribbles, not a segmentation: most pixels are 0, which means nobody said what they are, and
  `Background` (2) is a class somebody painted, not the absence of a label. A value above the number of names
  raises at read.
- **Reads.** Only the parts of the blocks that lie under the requested region are read from the file, into the
  smallest window that holds the region; ints, slices of either direction and any step give what numpy gives on
  the whole array. A whole plane is cheap (a few small blocks), which is why the array reports `plane` or
  `file` and never `chunk`.
- **Checked at open** (attributes and shapes only, no label values): each block's `blockSlice` is `[a:b,...]`
  with one range per axis of the lane's image, or one more, last, for the channel axis an image without one
  lacks; the dataset has that extent and lies inside the image, is the plane `0:1` of every axis but y and x,
  holds whole numbers, and no two blocks of a lane overlap.
- **Voxel size.** `{"y", "x"}` in nm when the lanes of every image of the array state the same pixel size (a
  positive `resolution` in `axistags` with a unit of length in `axis_units`: nm, um, µm, micron, mm), otherwise
  `None`: a resolution of 0 is vigra's "unknown", and one array has one voxel size. z is the order of the images
  and has no length. Here the 1024 and 512 fields differ from field to field (49.7 to 180.4 nm) and those arrays
  report `None`; the seven small fields all state 108.333 nm.

## Params

- `images` (always needed; declared optional so that a binding without it gets this snippet's error, which
  lists the zip's members): the glob of the image files, e.g. `mitofi_scribbles/fields/field_*.tif`. Use the
  paired raw's glob. `*` also crosses `/`, so anchor it at the folder. No match raises with the zip's members; a
  match that no lane names raises with every lane's `filePath`, `nickname`, image size and number of label
  blocks, which is also the way to see which images were painted on.
- `label_names` (always needed; declared optional so that a binding without it gets the names): the project's
  `LabelNames` in order, e.g. `[Mitochondria, Background]`. Bound without it, or with other names, open fails and
  states `1 = 'Mitochondria', 2 = 'Background'` and the list to give.
- `canvas` (needed when the images of the array differ in size): `[height, width]` of every plane. Bound
  without it, open fails and states each size with its number of files, how many fit 64x64, 128x128, ... and the
  smallest canvas that holds them all. Give the paired raw's canvas. An image larger than the canvas raises
  unless `skip_larger` is true.
- `skip_larger` (optional): `true` leaves the images larger than the canvas out of the array.
- `skip_fitting` (optional): `[height, width]`; the images that fit this size are left out of the array, for
  another array to hold.
- `count` (optional): the number of planes the array must have after the size params, the paired raw's count.
  Open fails on another number and lists the files.

`canvas`, `skip_larger`, `skip_fitting` and `count` mean what they mean in
`tiff-png-masks-zip-canvas-glob-krokicki-309`, so a label takes its raw's values. None of the params needs
`harness describe`: the errors above list what the zip and the project offer.

## Known limits

- The sizes are the ones the project states, and the image files are not opened: an image file that was
  replaced by one of another size after labelling would be placed by the old size. For the tested project the
  31 lanes' shapes equal the 31 TIFFs' sizes.
- The raw has to be read by a snippet that orders its files by name as strings and centres them the same way
  (`(height - h) // 2`, `(width - w) // 2`); a raw placed in a corner of its canvas does not pair.
- Pixel Classification brush labels only. An Object Classification project labels objects, one value per object
  of a segmentation, and has no `PixelClassification/LabelSets`; it is refused with its `workflowName` and
  top-level groups. Autocontext and other workflows that keep label sets under another group are not read
  either.
- The project must be a member of the zip that holds the images, and not of a zip inside a zip.
- 2D images only: a lane with a z or t axis longer than one plane raises when it holds labels.
- A lane whose `Raw Data` info has no `shape` and `axistags` (projects of older ilastik versions) gives no image
  size; a matched file left without one raises.
- A file is matched by name only. A project whose images were renamed after labelling is refused, not guessed.
- Two labelled lanes for one file raise; they are not merged.
- Nothing says which image a plane's labels were painted over except those names. For the tested project the
  `Mitochondria` strokes of each of the 26 fields that have them lie on pixels brighter than their surroundings
  (the ring 3 to 8 pixels around the strokes), by 46 to 2826 grey values, and by less on every field when the labels are
  flipped in y, in x or in both (see the example binding's reasons).
- The classifier, feature selection and the prediction export settings in the project are not read.
