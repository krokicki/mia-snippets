# imaris-ims-cell-objects-krokicki-335

Reads the cells of one Imaris **Cells object** of an `.ims` file (the HDF5 layout Imaris has written since version
5.5) as a `zyx` uint32 instance label on the grid of the file's image, from a zip member (`<zip url>::<member>`) or
a plain URL (https, public `s3://`). Exactly one URL per array. A voxel is `1 + ID` of the cell it is in and `0`
outside every cell of the object.

Written for `zenodo-7675365-maize-ovule-primordia-3d-part-ii`. The cell segmentation of such a file is not a channel
of `DataSet/`, which is all `imaris-ims-channel-krokicki-169` reads. A generic HDF5 reader can open one of the file's
140 uint32 mask images (`DataSet1`..`DataSet140`), but its values are not cell ids and nothing it reads says which of
the 140 belongs to which object: `DataSet1` has no 0 at all and up to 84 components per value.

## What it reads

```
/                                       NumberOfDataSets = 141
DataSet/ResolutionLevel 0/TimePoint 0/
  Channel 0/                            ImageSizeZ/Y/X = 261, 512, 512        the image: the label's grid
DataSetInfo/Image                       ExtMin0..2, ExtMax0..2, Unit           the voxel size
Scene8/Content/
  Cells0/                               Name = "Cells 1", ImageMasksId = 27384
    Cells/Cell                          table: ID, IDMaskImage, IDMaskImageIndex, IDMaskImageTime; one row per cell
    LabelValues, LabelGroupNames, LabelSets, LabelSetLabelIDs, LabelSetObjectIDs      the cells' label values
    Nuclei/Nucleus, StatisticsValue, ...                                              not read
  ImageMasks0/                          ImageMasksId = 27384
    Label                               table: Label, Color
    MaskStatistics                      table: Label, NumberOfVoxels, ...   (read for the error's list only)
DataSetInfo131/Channel 0                Name = "27384"
DataSet131/ResolutionLevel 0/TimePoint 0/Channel 0/
  Data                                  uint32 (320, 512, 512), chunks (64, 64, 64), gzip      the mask image
```

How the three places make a label, each step checked on the test file:

1. **The object.** `Scene8/Content/Cells<K>`; its `Cells/Cell` table has one row per cell. `ID` is the number Imaris
   shows for the cell and the one its statistics and label values use. `IDMaskImage` is the object's `ImageMasksId`,
   `IDMaskImageIndex` is the cell's *label* in that mask image. (It is not a `DataSet<N>` number, as the issue
   guessed.)
2. **The mask image's values are not labels.** The regions of a mask image overlap (label 1 of every large mask
   image of the test file is the whole volume, and each cell lies inside it), so a voxel stores a "color": a number
   that stands for a *set* of labels. `ImageMasks<J>/Label` lists the sets as `(Label, Color)` rows: `(1, 2), (5, 2)`
   says a voxel of value 2 is inside labels 1 and 5. A value is a cell's when its set holds that cell's label;
   everything else, value 1 = `{1}` included, is 0 here. Check: summed over the colors of each label, the voxel
   counts equal `MaskStatistics.NumberOfVoxels` for all 333, 232 and 41 labels of the three mask images read whole,
   and the voxels of each of the 113 cells of `Cells0` equal Imaris's own statistic `Cell Number of Voxels`.
3. **Which `DataSet<N>`.** The mask image of `ImageMasksId` M is the `DataSet<N>` whose `DataSetInfo<N>/Channel 0`
   has `Name` = M. Imaris appends a new copy of every mask image with each save and keeps the old ones: the test
   file's 140 are 10 mask images in up to 19 copies (recording dates 2022-10-10 to 2023-01-13) and two that no
   object uses. The copy with the **highest N** is read; `DataSet131`..`DataSet140` are the ten of the last save.
   Earlier copies can differ (`16963` holds values up to 167 in its first six copies and up to 211 since; its Label
   table describes 0..211). The lookup goes from the last data set down and stops at the first match, so it costs
   as many small reads as the scene has mask images, not 140. A copy whose `HistogramMax` is above the Label
   table's values is refused.
4. **Several cells on one voxel.** Cells of one object can overlap: the voxel gets the highest `ID`, the cell made
   last. In the test file this is 15 voxels in 3 colors of `Cells2`, none in the object bound.
5. **Several mask images of one object** do not occur in the test file: every object's cells share one
   `IDMaskImage`, at one time point. An object whose cells do not is refused, with the ids.

- **Output.** `uint32`, `1 + ID`: Imaris numbers cells from 0 and 0 is the background here, so cell `ID 10` in
  Imaris is 11. IDs are not consecutive (113 cells with IDs 0..128 in the test object).
- **Grid.** `shape` is the image's size, `ImageSizeZ/Y/X` of the first channel of `DataSet/ResolutionLevel 0/TimePoint
  0` (else `Z/Y/X` of `DataSetInfo/Image`), the same as `imaris-ims-channel-krokicki-169` reports for a channel.
  Imaris pads stored arrays to whole chunks (the mask image is stored `(320, 512, 512)`); the padding is never read.
- **The mask image is read index for index**: its voxel `(z, y, x)` is the image's voxel `(z, y, x)`. Some mask
  images are larger than the image and state another origin: `DataSet133` (`Cells2`, "Cells 1 duplication") is
  514 x 514 x 263 with `ExtMin` one voxel below the image's on each axis, `DataSet135` (`Cells4`) 518 x 518 x 267 with
  three. The voxels do not follow those extents. Measured on `Cells2`: 105 of its cells are voxel for voxel cells of
  `Cells0` (whose mask image is exactly the image's size) at index offset 0 and none at offset 1; the mean of the
  cell wall channel on the faces between two cells is highest at offset 0 (1288, against 1246 and 1244 at +1 and
  -1), as for `Cells0` (1262 at 0, 1221 and 1220 beside it). So the rows, columns and planes a mask image has past
  the image's size are cut (they hold no cell in the test file), and voxels of the image that a smaller mask image
  would not have read as 0. `Cells4` has too few cell faces to measure and is read the same way; this is the one
  thing here that rests on a measurement and not on what the file states.
- **Voxel size.** `(ExtMax - ExtMin) / size` per axis from `DataSetInfo/Image` in its `Unit` (`nm`, `um`, `mm`,
  `cm`, `m`), in nm, rounded to 9 significant digits; the same value as the channel snippet gives the raw. `None`
  without a known unit or a positive extent, or with `ignore_voxel_size`.
- **Access.** A plain file on a server that honours Range, or a stored zip member, is opened with `io.open`
  (`access: chunk`): the scene's two tables, the lookup of step 3 and the chunks under a region are fetched. A
  deflated member raises `NeedsFetch` and is staged whole (`access: file`). Opening the test object and reading one
  256 x 256 patch from an empty cache fetched 55,574,528 bytes, 53 blocks of 1 MiB, nearly all of it at open: the
  metadata of a file with 567 top-level groups lies all through it. Only the folders that are read are opened
  (`ImageMasks<K>` is tried first for `Cells<K>`, and the id decides).
- **Reads.** A region is one h5py hyperslab of the mask image, mapped through a table of one entry per color; slices
  of either direction and any step are read, an index past the image is an `IndexError`. A value the Label table
  does not describe raises an error.

## Params

Neither needs `harness describe`: bind the file without `object` and `harness smoke` reports the list.

- `object` (text): the folder in `Scene8/Content` (`Cells0`) or the name Imaris shows (`Cells 1`). A value that is a
  folder is taken as the folder; otherwise it must be the name of exactly one object. Folders count from 0 and
  Imaris's default names from 1, so "Cells 1" is usually the folder `Cells0`, and the folder `Cells1` is "Cells 2":
  name the folder when in doubt. Required when the file has more than one Cells object. Missing or naming none,
  the error lists every object. For the test file (cut):

  ```
  params.object is required, the file has 10 Cells objects; Cells objects of Scene8/Content (image z, y, x
  [261, 512, 512]; name one by its folder or its name):
  Cells0 name 'Cells 1': 113 cells (IDs 0..128) of 4287670 voxels in all (0.0627 of the image), mask image 27384 =
    DataSet131, label values (on how many cells) group 'ovule': 'L1' on 42, 'L2apical' on 7, 'L2basal' on 15,
    'L2central' on 3, 'L3' on 14, 'L3central' on 7, 'L4' on 13, 'L4central' on 2, 'MMC contact' on 11, 'Rib zone' on
    6, 'dome' on 16;
  Cells1 name 'Cells 2': 5 cells (IDs 42..52) of 66771 voxels in all (0.000976 of the image), mask image 8363 =
    DataSet132, no label values;
  Cells2 name 'Cells 1 duplication': 201 cells (IDs 278..488) of 4190954 voxels in all (0.0613 of the image), mask
    image 16963 = DataSet133, label values (on how many cells) group 'layers': 'L1' on 9, 'L2' on 5, 'L3' on 5, 'nd'
    on 1; group 'radial': 'central_L2_cell' on 1, 'contact_1' on 18, 'nd' on 1; group 'specific_cells':
    'central_L3_cell' on 1;
  ...
  ```

  How to choose. The segmentation of a sample is the object with many cells that cover a real share of the image;
  objects of a handful of cells are single cells picked out for a measurement. The label values say what an object
  was curated for: here `Cells0` carries the layer and position values the record describes on 105 of its 113 cells.
  Two objects with nearly the same voxels are a segmentation and its edited copy; bind one, and say which in the
  binding's reasons. The voxel count is the sum over the object's cells of `MaskStatistics.NumberOfVoxels`; a label
  value is counted once per cell that carries it (a cell can carry several), and values no cell carries are left
  out.
- `ignore_voxel_size` (bool): report `voxel_size_nm` `None` when the extents of `DataSetInfo/Image` are known to be
  wrong.

## Limits

- Cells only. Nuclei and vesicles of a Cells object (`Nuclei/Nucleus`, with their own `IDMaskImageIndex`) are not
  read; the error's list says how many nuclei an object has. Surfaces (`MegaSurfaces<K>`) are meshes, not mask
  images, and are not read either.
- The label values (L1, L2apical, ...) are listed, not returned: a cell can carry several values of one group, so
  they are not one class per voxel.
- Full resolution only (`ResolutionLevel 0` of the mask image), one time point: an object whose cells are at
  several time points or in several mask images is refused.
- `Scene8` only, the scene Imaris has written since version 8; the older `Scene/Content` tables (`MasksCount`,
  `MasksIds`, `TimeId`) hold the same relations in another form and are not read.
- The list in the error reads every object's tables and `MaskStatistics`; opening a named object does not.
- Index alignment of a mask image that is larger than the image is measured, not stated by the file (see above).
- A table of colors longer than 2^24 entries is refused.
