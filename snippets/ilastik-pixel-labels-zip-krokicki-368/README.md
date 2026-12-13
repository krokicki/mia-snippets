# ilastik-pixel-labels-zip-krokicki-368

Reads the brush labels of an ilastik **Pixel Classification** project (`.ilp`, an HDF5 file) that is a member of
a zip, as one array: one z plane per image file of the same zip (`zyx`), the planes in the order of the files'
names, so that the array pairs with a raw that reads those files by glob. Written for
`zenodo-4311473-ilastik-intestinal-organoid-brightfield`, where the 20 edge images of
`Ilastik1_PixelClass_Edges.zip` are the raw and `Ilastik1_Edges_PixelClass.ilp` beside them holds what was
painted on them. `hdf5-zip-member-krokicki-134` reads one dataset per key, which here is one block of one
image's labels (60 x 13 pixels).

## How ilastik stores the labels

- `Input Data/infos/laneNNNN/Raw Data` describes input image NNNN (a "lane"): `filePath` (relative to the
  project, or absolute), `nickname` (the file name without its extension, unless a user changed it), `shape`
  and `axistags` (vigra's JSON; the keys in order are the image's axes, here `y`, `x`, `c` for
  `[1552, 2080, 3]`).
- `PixelClassification/LabelSets/labelsNNN` is the label set of lane NNN. It holds datasets `block0000`,
  `block0001`, ... (uint8, the image's axes with one channel), each the bounding box of the painted pixels in
  one tile of the image, with a `blockSlice` attribute such as `[759:945,766:1008,0:1]`: the block's place in
  the image, one `start:stop` per axis. A lane nobody painted on has an empty group.
- `PixelClassification/LabelNames` names the values: 0 is not labelled, k is the k-th name.

## What it reads

- **URL.** Exactly one, `<zip url>::<member>.ilp`. A deflated member is staged whole with `io.fetch`
  (`access: file`; the project here is 4.7 MB); a stored one is opened by range with `io.open` and h5py's
  file-object driver (`access: plane`). `io.list` reads the zip's directory for the image names. No image file
  is read: sizes come from the project.
- **Planes.** `params.images` is a glob over the zip's member names; its matches, sorted by name as strings,
  are the planes. This is how `jpeg-png-zip-rgb-glob` and the other zip glob readers order a raw's planes, so
  the same glob gives the same order.
- **Which lane is a file's plane.** A lane names a file when the last part of its `filePath` is the file's name
  (either kind of slash), or its `nickname` is the file's name with or without the extension. The order of the
  lanes is never used. Where pixels depend on it the naming has to be unambiguous, and anything else raises with
  the lanes concerned:
  - every matched file must be named by a lane, so a glob that matches something the project does not know
    (the `.ilp` itself, another folder's images) is refused and not read as empty planes;
  - a file may be named by one lane that holds labels at most;
  - a lane that holds labels may name one of the matched files only (its `filePath` saying one file and its
    `nickname` another, or two matched files of one name in different folders, leaves the image open).

  Lanes without labels paint nothing, so which file they stand for changes no pixel and they are not held to
  this. The project here needs that: `lane0011` has the nickname `Exp261_03_d01_...` and the `filePath` of
  `lane0012`, `Exp261_03_d02_..._edges.png`. It holds no labels, so plane 11 (`..._03_d01_...`) is empty
  whichever image the lane showed, and plane 12 is `lane0012`'s labels, the only lane with labels that names
  that file.
- **A plane** is zeros of the image's height and width with the lane's blocks written at their `blockSlice`.
  A file whose lane has no labels is a plane of zeros (11 of the 20 here). The size is the one the project
  states for the lanes of the matched files (`shape` read through `axistags`); all of them must state the
  same one.
- **Values** are returned as stored, in the blocks' dtype (`uint8`): 0 not labelled, k the k-th of
  `LabelNames` (here 1 `Background`, 2 `Object`). These are scribbles, not a segmentation: most pixels of an
  image are 0, which means nobody said what they are. A value above the number of names raises at read.
- **Reads.** Only the parts of the blocks that lie under the requested region are read from the file, into
  the smallest window that holds the region; ints, slices of either direction and any step give what numpy
  gives on the whole array. A whole plane is cheap (a few small blocks), which is why the array reports
  `plane` or `file` and never `chunk`: the harness then searches a plane for its sparse strokes.
- **Checked at open** (attributes and shapes only, no label values): each block's `blockSlice` is
  `[a:b,...]` with one range per image axis, the dataset has that extent and lies inside the image, is the
  plane `0:1` of every axis but y and x, holds whole numbers, and no two blocks of a lane overlap.
- **Voxel size:** `None`. The lanes' `axistags` carry `resolution: 0`, which is vigra's "unknown".

## Params

- `images` (always needed; declared optional so that a binding without it gets this snippet's error, which
  lists the zip's members): the glob of the image files, e.g. `Ilastik1_PixelClass_Edges/*_edges.png`. Use the
  paired raw's glob. `*` also crosses `/`, so anchor it at the folder. No match raises with the zip's members; a
  match that no lane names raises with every lane's `filePath`, `nickname` and number of label blocks, which
  is also the way to see which images were painted on.
- `count` (optional): the number of files `images` must match, the paired raw's count. Open fails on another
  number.

Neither needs `harness describe`: the errors above list what the zip and the project offer.

## Known limits

- Pixel Classification brush labels only. An Object Classification project (as `Ilastik2_MinProject_ObjectClass.ilp`
  of the same record, 782 MB) labels objects, one value per object of a segmentation, and has no
  `PixelClassification/LabelSets`; it is refused with its `workflowName` and top-level groups. Autocontext and
  other workflows that keep label sets under another group are not read either.
- The project must be a member of the zip that holds the images, and not of a zip inside a zip. A project at a
  plain URL, or one whose images are in another archive, needs another snippet.
- 2D images only: a lane with a z or t axis longer than one plane (a volume, a time series, or a stack loaded
  as one lane) raises when it holds labels.
- A lane whose `Raw Data` info has no `shape` and `axistags` (projects of older ilastik versions) gives no
  image size; if that leaves the matched files without one stated size, or such a lane holds labels, open
  raises. The image files are not opened to find out.
- A file is matched by name only. A project whose images were renamed after labelling, or copied into the
  project (`location: ProjectInternal`) under a changed nickname, is refused, not guessed.
- Two labelled lanes for one file (the same image loaded twice and painted twice) raise; they are not merged.
- Nothing says which image a plane's labels were painted over except those names. For the tested project the
  `Object` strokes of every labelled plane lie on the dark rings of its own edge image and not on those of the
  next plane or of the image flipped (see the example binding's reasons).
- The classifier, feature selection and the prediction export settings in the project are not read.
