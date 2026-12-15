# ilastik-pixel-labels-zip-i563

Reads the brush labels of an ilastik **Pixel Classification** project (`.ilp`, an HDF5 file) that is a member of
a zip, as one array: one plane per image file of the same zip (`zyx`, or `yx` for one file), the planes in the
order of the files' names, so that the array pairs with a raw that reads those files by glob.

It supersedes `ilastik-pixel-labels-zip-krokicki-368` and reads what that snippet reads, with the same result
(checked on its dataset, see below). It was written for `zenodo-23857687-mitofi-mitochondria-morphology-labels`,
whose project `mitofi_scribbles/mitofi_scribbles.ilp` (ilastik 1.4.2, 31 grey fields) that snippet refuses:

- **Label blocks with a channel axis the image does not have.** The lanes here state axes `yx` and a shape of
  two entries (`[1024, 1024]`), and their label blocks have three: `blockSlice` `[345:506,252:504,0:1]`, shape
  `[161, 252, 1]`. A block now has its lane's axes, or those and one channel axis after them, which must be `0:1`.
- **One image as `yx`** (`axes`), for a raw whose snippet gives a single file no z axis.
- **Images of several sizes** on a canvas (`canvas`), beside one array per size.
- **The order of the planes** (`order`), where sorting names as strings and sorting them with numbers as numbers
  differ.
- **The pixel size**, where the lanes state one.

## How ilastik stores the labels

- `Input Data/infos/laneNNNN/Raw Data` describes input image NNNN (a "lane"): `filePath` (relative to the
  project, or absolute; here `fields\field_00_leica.tif`), `nickname` (the file name without its extension,
  unless a user changed it), `shape` and `axistags` (vigra's JSON; the keys in order are the image's axes: `y`,
  `x` here, `y`, `x`, `c` for an RGB image). Each axis has a `resolution`, 0 when unknown, and `axis_units` names
  its unit (`{"y": "um", "x": "um"}`).
- `PixelClassification/LabelSets/labelsNNN` is the label set of lane NNN. It holds datasets `block0000`,
  `block0001`, ... (uint8), each the bounding box of the painted pixels in one tile of the image, with a
  `blockSlice` attribute: the block's place in the image, one `start:stop` per axis. Labels have one channel, so
  a block of an image with a `c` axis is `0:1` along it, and a block of an image without one has that channel as
  an axis more, after the image's. A lane nobody painted on has an empty group.
- `PixelClassification/LabelNames` names the values: 0 is not labelled, k is the k-th name.

## What it reads

- **URL.** Exactly one, `<zip url>::<member>.ilp`. A deflated member is staged whole with `io.fetch`
  (`access: file`; the project here is 27 MB, 6.7 MB deflated); a stored one is opened by range with `io.open`
  and h5py's file-object driver (`access: plane`). `io.list` reads the zip's directory for the image names. No
  image file is read: sizes come from the project.
- **Planes.** `params.images` is a glob over the zip's member names; its matches are the planes, sorted by member
  name as strings (`order: name`, how `jpeg-png-zip-rgb-glob` stacks a raw) or by file name with runs of digits
  compared as numbers (`order: natural`, how `tiff-zip-staged-glob-krokicki-53` and the canvas glob readers do).
  For zero-padded names the two are one order and `order` is not needed; where they differ, open raises until the
  binding says which.
- **Which lane is a file's plane.** A lane names a file when the last part of its `filePath` is the file's name
  (either kind of slash), or its `nickname` is the file's name with or without the extension. The order of the
  lanes is never used. Where pixels depend on it the naming has to be unambiguous, and anything else raises with
  the lanes concerned:
  - every matched file must be named by a lane, so a glob that matches something the project does not know
    (the `.ilp` itself, another folder's images) is refused and not read as empty planes;
  - a file may be named by one lane that holds labels at most;
  - a lane that holds labels may name one of the matched files only.

  Lanes without labels paint nothing, so which file they stand for changes no pixel and they are not held to
  this.
- **A plane** is zeros of the image's height and width with the lane's blocks written at their `blockSlice`.
  A file whose lane has no labels is a plane of zeros (`field_26_leica` here). The size is the one the project
  states for the lanes of the matched files (`shape` read through `axistags`).
- **Sizes.** Without `canvas` the matched images must have one size; if not, open raises with every size and its
  files, from which the globs of one array per size are written (the example binding does this: 12 arrays for
  nine sizes). With `canvas: [height, width]` every plane has that size and an image's labels lie where the
  canvas readers of a raw put the image: its corner at row `(height - h) // 2` and column `(width - w) // 2`,
  0 around it. An image larger than the canvas raises at open; nothing is cropped or resampled.
- **Axes.** `zyx`, one z plane per file, also for one file (z of 1). `axes: yx` gives the one matched file
  without a z axis. z is the order of the files, not a depth.
- **Values** are returned as stored, in the blocks' dtype (`uint8`): 0 not labelled, k the k-th of
  `LabelNames` (here 1 `Mitochondria`, 2 `Background`). These are scribbles, not a segmentation: most pixels of
  an image are 0, which means nobody said what they are. A value above the number of names raises at read.
- **Reads.** Only the parts of the blocks that lie under the requested region are read from the file, into
  the smallest window that holds the region; ints, slices of either direction and any step give what numpy
  gives on the whole array. A whole plane is cheap (a few small blocks), which is why the array reports
  `plane` or `file` and never `chunk`: the harness then searches a plane for its sparse strokes.
- **Checked at open** (attributes and shapes only, no label values): each block's `blockSlice` is
  `[a:b,...]` with one range per image axis, or one more for the channel; the dataset has that extent and lies
  inside the image, is the plane `0:1` of every axis but y and x, holds whole numbers, and no two blocks of a
  lane overlap.
- **Voxel size.** `{"y": ..., "x": ...}` in nm when every lane that names a matched file states the same pixel
  size: a `resolution` above 0 for y and x in its `axistags` and a unit in `axis_units` that is `nm`, `um`
  (`µm`, `micron`, `micrometer`) or `mm`. Otherwise `None`: no resolution (0 is vigra's "unknown", as in the
  project of `zenodo-4311473`), another unit, or images of differing pixel size in one array. Here every field
  has its own (`field_00_leica` 72.15 nm, the Allen fields 108.333 nm; the same numbers as the TIFFs'
  XResolution), so the arrays of one file report it and those of several fields report `None`. There is no z
  entry.

## Params

- `images` (always needed; declared optional so that a binding without it gets this snippet's error, which
  lists the zip's members): the glob of the image files, e.g. `mitofi_scribbles/fields/field_1[2-5]_*.tif`. Use
  the paired raw's glob. `*` also crosses `/`, so anchor it at the folder. No match raises with the zip's members;
  a match that no lane names raises with every lane's `filePath`, `nickname` and number of label blocks, which
  is also the way to see which images were painted on.
- `count` (optional): the number of files `images` must match, the paired raw's count. Open fails on another
  number.
- `axes` (optional, `zyx` or `yx`): `yx` when the paired raw is one image that its snippet reads as `yx`
  (smoke reports the raw's shape with two entries; `tiff-zip-staged-glob-krokicki-53` does this for a single
  member). `images` must then match one file; with more, open raises and lists them.
- `order` (optional, `name` or `natural`): only when open asks for it. The error shows the first plane at which
  the two orders differ; take the order the raw's README states for its planes.
- `canvas` (optional, `[height, width]`): only for images of differing size bound as one array, with a raw read
  on the same canvas by a snippet that centres each image (`tiff-png-zip-canvas-glob-i393`,
  `tiff-grey-lut-zip-canvas-glob-i493` and the like; the raw's README says where it puts an image): y and x of
  the raw's shape as smoke reports it. The size error names the smallest canvas that holds every image.

None needs `harness describe`: the errors above list what the zip and the project offer.

## Tested

- `zenodo-23857687-mitofi-mitochondria-morphology-labels` (the example binding, 12 raw/label pairs): every
  label array equals an independent painting of the blocks with h5py, every raw array is the same files in the
  same order, 720 regions equal numpy indexing; the strokes lie on the structures of their own image (see the
  binding's reasons).
- The same 31 fields as one array on a canvas: with `tiff-png-zip-canvas-glob-i393` as the raw
  (`glob: mitofi_scribbles/fields/field_*.tif`, zyx `[31, 1024, 1024]`) and `canvas: [1024, 1024]` on the label,
  each plane's labels equal the per-file labels at the corner where the raw has the file's pixels, and nothing
  lies in the margin.
- `zenodo-4311473-ilastik-intestinal-organoid-brightfield`, the dataset of the superseded snippet (RGB lanes
  `yxc` with blocks `yxc`): with its binding's params both snippets give the same array, zyx
  `[20, 1552, 2080]` uint8, 21450 labelled pixels, voxel size `None`.
- Synthetic projects: lanes stored `xy` (transposed), `cyx` and `yxc`, a stored (not deflated) project, `order`
  on `img_2`/`img_10`, and the refusals listed under "Checked at open".

## Known limits

- Pixel Classification brush labels only. An Object Classification project labels objects, one value per object
  of a segmentation, and has no `PixelClassification/LabelSets`; it is refused with its `workflowName` and
  top-level groups. Autocontext and other workflows that keep label sets under another group are not read either.
- The project must be a member of the zip that holds the images, and not of a zip inside a zip. A project at a
  plain URL, or one whose images are in another archive, needs another snippet.
- 2D images only: a lane with a z or t axis longer than one plane (a volume, a time series, or a stack loaded
  as one lane) raises when it holds labels. The one extra block axis accepted is a channel after the image's
  axes, of length 1; any other extra axis raises.
- A lane whose `Raw Data` info has no `shape` and `axistags` (projects of older ilastik versions) gives no
  image size. Such a lane that holds labels raises; without labels its file is a plane of zeros of the size the
  other files state, or of the canvas. The image files are not opened to find out.
- A file is matched by name only. A project whose images were renamed after labelling, or copied into the
  project (`location: ProjectInternal`) under a changed nickname, is refused, not guessed.
- Two labelled lanes for one file (the same image loaded twice and painted twice) raise; they are not merged.
- The canvas places an image by the size the project states for it. A raw whose snippet pads in another way
  (image in a corner) does not pair with it.
- With `canvas`, crops can fall on the margin of a small image; one array per size has no margin.
- The classifier, feature selection and the prediction export settings in the project are not read.
