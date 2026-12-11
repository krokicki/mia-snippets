# imaris-ims-channel-krokicki-169

Reads one channel of one Imaris image file (`.ims`, the HDF5 layout Imaris has written since version 5.5) as a
`zyx` volume, from a zip member (`<zip url>::<member>`) or a plain URL (https, public `s3://`). Exactly one URL
per array; a file with an image channel and three mask channels is bound four times, once per `channel`.

Written for `zenodo-11198528-giardia-sbf-sem`. An `.ims` file is HDF5, and `hdf5-zip-member-krokicki-103` opens
it, but reads the wrong extent: Imaris pads every stored array to whole chunks, so that snippet returned
`[288, 1536, 2304]` for an image of `[276, 1284, 2140]` (26 % of the stored volume is padding) and reported no
voxel size.

## What it reads

```
/                                   ImarisVersion = 5.5.0
DataSet/
  ResolutionLevel 0/
    TimePoint 0/
      Channel 0/                    ImageSizeX = 2140, ImageSizeY = 1284, ImageSizeZ = 276,
                                    HistogramMin = 0.000, HistogramMax = 255.000
        Data                        uint8 (288, 1536, 2304), chunks (16, 256, 256), gzip
        Histogram                   uint64 (256,)
      Channel 1/ ...
  ResolutionLevel 1/ ...            ImageSize 1070 x 642 x 138, Data (144, 768, 1280)
DataSetInfo/
  Image                             X = 2140, Y = 1284, Z = 276, Unit = um,
                                    ExtMin0..2 = 0, ExtMax0 = 17.12, ExtMax1 = 10.272, ExtMax2 = 13.8
  Channel 0 ...                     Name, Description, Color, ...
Scene, Scene8, Thumbnail, ...       surfaces and other objects; not read
```

- **Attributes are text, one character per array element** (`X` is `'2','1','4','0'`), numbers included. The
  snippet joins them; a scalar string or a number, as other writers store them, is read too.
- **The array.** `DataSet/ResolutionLevel L/TimePoint T/Channel C/Data`, a 3D dataset stored `(z, y, x)`, presented
  as `zyx` in the dtype it is stored in (uint8, uint16, uint32 or float32 in Imaris's files). Nothing is cast,
  scaled or flipped: plane `z` is the stored plane `z`, row `y` the stored row `y`.
- **The image size, not the stored shape.** `shape` is `ImageSizeZ/Y/X` of the Channel group, which every
  resolution level has, and at level 0 also `Z/Y/X` of `DataSetInfo/Image`. `read` resolves a region against
  that size, so no index reaches the padding (an index past the image is an `IndexError`, as in numpy). What
  is refused, each with the stored shape in the error:
  - neither place states a size (`... does not state its image size`): the image cannot be told from the padding;
  - the two places disagree at level 0 (`the file states two sizes`);
  - the stated size is larger than the stored array.
- **Voxel size.** `(ExtMax - ExtMin) / size` per axis from `DataSetInfo/Image` (`0` is x, `1` is y, `2` is z), in
  its `Unit`, in nm; `size` is the image size of the level that is read, so level 1 of the test file reports
  `z 100, y 16, x 16`. Units known: `nm`, `um` (also `µm`, `micron`, `microns`), `mm`, `cm`, `m`. `None` when the
  file has no `DataSetInfo/Image`, another or no unit, an extent that is missing or not positive, or when the
  binding sets `ignore_voxel_size`. The value is rounded to 9 significant digits (the extents are decimal text;
  17.12 / 2140 is 8 nm, not 8.000000000000002).
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open` and
  handed to h5py's file-object driver: the superblock, the groups on the way to the channel and the chunks
  under the requested region are fetched (`access: chunk`; Imaris always chunks `Data`). A deflated member (or a
  server without Range) raises `NeedsFetch`; the snippet stages the whole file with `io.fetch` (`access: file`)
  and opens the local path.
- **Reads.** A region is one h5py hyperslab: only the chunks it touches are inflated. Slices of either direction
  and any step are read.
- A file that is not HDF5, or an HDF5 file without `DataSet/ResolutionLevel <n>`, is refused by name with what
  its top level holds.

## Params

None of them needs `harness describe`: bind the file without `channel` (or with any wrong number) and
`harness smoke` reports the error that lists what the file offers.

- `channel` (int, from 0): the `Channel C` group. Required when the file has more than one channel. Missing, or
  not in the file, the error lists the channels of the chosen level and time point: number, the `Name` (and
  `Description`, unless it is Imaris's "(description not specified)") that `DataSetInfo/Channel C` gives it, the
  dtype, and what the stored `Histogram` says about the values. For the test file:

  ```
  params.channel is required, the file has 5 channels; channels of ResolutionLevel 0/TimePoint 0:
  0 name '(name not specified)', uint8, 256 different stored values in 0..255;
  1 name '(name not specified)', uint8, stored values 0 (0.924 of the voxels), 255 (0.0764 of the voxels) only;
  2 name '(name not specified)', uint8, stored values 0 (0.997 of the voxels), 255 (0.00331 of the voxels) only;
  3 name '(name not specified)', uint8, stored values 0 (0.995 of the voxels), 255 (0.00466 of the voxels) only;
  4 name '(name not specified)', uint8, stored values 0 (0.997 of the voxels), 255 (0.00328 of the voxels) only
  ```

  How to choose. The image is the channel with many different values; a channel with two values is a mask, and
  its share of the voxels says how large the structure is. Where the channels have names, the names decide.
  Where they do not, as here, set the shares against what the record says was segmented (a whole cell is larger
  than its nuclei), then look: `harness describe --binding` gives each bound label's fraction and
  components on planes through z, and a preview shows whether the outline sits on the structure. Two channels may hold
  versions of the same mask (2 and 4 here); the binding says which it took and why. The histogram is the file's
  own summary, written by Imaris, not a measurement by this snippet; for the test file it agrees with the voxels
  (every voxel of channels 1-4 was counted: 57,971,498, 2,509,029, 3,536,462 and 2,491,054 are 255, exactly the
  histograms' last bins). The values are named only when the histogram has one bin per integer value; otherwise
  the row gives the range and the number of bins filled, and a file without a histogram gives the dtype alone.
- `resolution_level` (int, default 0): the `ResolutionLevel L` group. 0 is the image as acquired; higher levels
  are Imaris's downsampled copies for display, each with its own image size and voxel size. Bind level 0 unless
  there is a reason not to, and give the reason. A level the file does not have is refused with the list:
  `no ResolutionLevel 9 in the file; resolution levels (z, y, x): 0 [276, 1284, 2140]; 1 [138, 642, 1070];
  2 [69, 321, 535]; 3 [34, 160, 267]; 4 [17, 80, 133]`. A label and its raw must be bound at the same level.
- `timepoint` (int, default 0): the `TimePoint T` group, for a time series; one array per time point. A time
  point the file does not have is refused with the list (`time points of ResolutionLevel 0: 0`).
- `ignore_voxel_size` (bool): `true` reports `voxel_size_nm: None` although the file states extents and a unit.
  For a file whose extents are known to be wrong, e.g. an image that was imported without its calibration, with
  the reason in the binding.

A number may also be written `1.0` or `"1"`; anything else (a negative number, a name, a list) is refused with
the same lists.

## The tested file

`https://zenodo.org/records/11198528/files/DataSet_03.zip::01_Dataset_03_video_03_model.ims` (744,273,479
bytes, deflated to 718 MB in the zip), written by Imaris x64 10.0 from a TIFF series. Five channels, one time
point, five resolution levels, all uint8 with gzip chunks:

| level | image size (z, y, x) | stored | chunks | voxel size nm (z, y, x) |
|---|---|---|---|---|
| 0 | 276, 1284, 2140 | 288, 1536, 2304 | 16, 256, 256 | 50, 8, 8 |
| 1 | 138, 642, 1070 | 144, 768, 1280 | 16, 256, 256 | 100, 16, 16 |
| 2 | 69, 321, 535 | 128, 384, 640 | 64, 128, 128 | 200, 32, 32 |
| 3 | 34, 160, 267 | 64, 256, 384 | 64, 128, 128 | 405.9, 64.2, 64.1 |
| 4 | 17, 80, 133 | 32, 128, 256 | 32, 128, 128 | 811.8, 128.4, 128.7 |

The padding of level 0 (planes 276-287, rows 1284-1535, columns 2140-2303) was read once, directly from the
file: 0 in all five channels.

| channel | values | what | evidence |
|---|---|---|---|
| 0 | 0..255 | the SBF-SEM image | the only channel that is not a mask |
| 1 | 0 / 255, 7.64 % | whole cell | largest mask, z 3-273; contains all of channel 3; the Scene's surface from it is shown half transparent |
| 2 | 0 / 255, 0.33 % | ventral disc, earlier version | 2,490,059 voxels shared with channel 4, 18,970 only here, 995 only in 4; its surface is hidden in the Scene |
| 3 | 0 / 255, 0.47 % | the two nuclei | z 112-202, inside the cell; its surface has two objects and is red, as the description says of the nuclei |
| 4 | 0 / 255, 0.33 % | ventral disc cytoskeleton | z 85-250, a thin band on the substrate side; its surface is yellow and shown, as the description says of the disc |

"The Scene" is the file's `Scene8/Content/MegaSurfaces0..3` (each `CreationParameters` names its
`mSourceChannelIndex`, 1 to 4) and the XML in `Scene/Data` (each surface's colour and `isHidden`). This snippet
does not read them; they were read by hand for the example binding, together with the dataset's description
(`DataSet_03_description_20240513.docx` in the same zip).

## Known limits

- The format before Imaris 5.5 (`.ims` files that are not HDF5) is not read.
- One channel per array: there is no `c` axis. A multi-channel raw is bound as one raw per channel.
- The Scene is not read: surfaces, spots and filaments are not drawn as labels. This file's segmentation is
  stored as mask channels as well, which is what the binding reads.
- Channel names and colours are not exposed through the array, only listed in the `channel` error.
- The histogram line of the `channel` error repeats what the file states. A file whose histogram is stale would
  list wrong shares; the array itself is not affected.
- Rows are returned in stored order. Whether row 0 is the top of the image as it was acquired is not something
  the file says; raw and labels of one file agree with each other either way.
- `ignore_voxel_size` is the only remedy for wrong extents; the snippet cannot tell an uncalibrated image from a
  calibrated one whose voxels happen to be one unit.
- At levels above 0 the voxel size is the full extent over that level's size, so it is not an exact multiple of
  level 0's where Imaris rounded the size down (level 3 above).
- Over Range (a stored member or a plain URL), h5py's walk through the groups costs one 1 MiB block per region
  of the file it touches. This was tested on small synthetic files only; the real file is a deflated member and
  is fetched whole (719 MB once per job, 0 bytes from the cache after).
- External links and virtual datasets are not resolved beyond what h5py does by default.

## Example

`examples/zenodo-11198528-giardia-sbf-sem.yaml`: channel 0 as raw, channels 1, 3 and 4 as binary labels
(`manual_gt-cell-semantic`, `manual_gt-nucleus-semantic`, `manual_gt-ventral_disc-semantic`).

- `harness smoke`: ok, raw and the three labels `[276, 1284, 2140]`, no errors; warnings only that the record
  has no dtype (`unknown`) to compare uint8 with. 719,137,464 bytes on the first run, 0 from the cache.
- `harness describe --binding --planes 24`: `voxel_size_nm` `{z: 50, y: 8, x: 8}` and `access: file` for all
  four arrays; raw p1 16, p50 148, p99 254 on plane 138; every label has the single id 255 where it is nonzero.
- `harness crop --n 6`: 6 crops, none rejected, `extent_um` 2.048 x 2.048. `harness verify` of them reports one
  error per crop, `crop.json has no licence`: the record block of the issue carries no licence field. It reports
  nothing about the pixels.
- Looked at: the crop previews, and whole planes read through the snippet at level 1 (z 30, 66, 90, 107) with
  the outlines of channels 1, 3 and 4 drawn over channel 0. The cell outline follows the cell's membrane, the
  nucleus outline encloses a round organelle inside the cell, and the disc outline lies on the thin dark band
  between the cell body and the substrate.
- Synthetic Imaris files (padded storage, character-array attributes, two levels, three time points) through
  the loader over a local range server: plain URL, stored and deflated zip members, regions with negative
  indices, backward and stepped slices, every refusal above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
