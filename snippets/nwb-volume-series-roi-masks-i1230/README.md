# nwb-volume-series-roi-masks-i1230

Reads one **image** of an NWB file (NWB 2 is HDF5), a volume or a **series of volumes as one array with a `t`
axis**, and, as labels, the ROIs of a PlaneSegmentation: its **`image_mask`** column, or its **`voxel_mask`
table** painted on a volume's grid. Written for DANDI 000776, *Whole-brain imaging in freely moving C. elegans
with NeuroPAL neuron identities* (38 files `sub-<date>-<n>-SWF702_ses-<date>_behavior+image+ophys.nwb`, 26.3 to
27.0 GB each; `sub-2022-06-14-13-SWF702`, 26,939,654,811 bytes, was read, by range):

```
acquisition/CalciumImageSeries/               neurodata_type MultiChannelVolumeSeries (ndx-multichannel-volume)
  data                                        (1599, 322, 212, 80, 2) uint16, gzip, chunks (2, 41, 27, 20, 1):
                                              frame, x, y, z, channel
  starting_time                               0.0, rate 1.7 (Hz); no timestamps
  imaging_volume -> /general/optophysiology/CalciumImVol
acquisition/NeuroPALImageRaw/                 neurodata_type MultiChannelVolume
  data                                        (287, 97, 57, 3) uint64, gzip, chunks (36, 13, 15, 1): x, y, z, channel
  imaging_volume -> /general/optophysiology/NeuroPALImVol
processing/NeuroPAL/NeuroPALSegmentation/NeuronSegmentationROIs/     neurodata_type PlaneSegmentation
  image_mask                                  (1, 287, 97, 57) uint16, contiguous: one ROI row; x, y, z; ids 0..206
  imaging_plane -> /general/optophysiology/NeuroPALImVol
processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons/            neurodata_type PlaneSegmentation
  voxel_mask                                  98 rows of (x u4, y u4, z u4, weight f4), one per ROI
  voxel_mask_index, id, ID_labels             1..98; 0..97; each ROI's neuron name ('I1L', .. or '')
  ROI_IDs                                     98 x int64: each ROI's id in the image_mask above
processing/CalciumActivity/CalciumSeriesSegmentation/Aligned_neuron_coordinates/   PlaneSegmentation
  voxel_mask, voxel_mask_index, ID_labels     134 rows (below: not in the voxels of the calcium frames)
general/optophysiology/{CalciumImVol,NeuroPALImVol}/grid_spacing     [0.54, 0.54, 0.54], unit 'um'
```

It supersedes `nwb-volume-voxel-mask-krokicki-86`, which read one volume and a voxel mask and refused a time
axis. What that snippet read, this one reads the same way: on this file's NeuroPAL volume and its voxel mask, and
on a synthetic file laid out as DANDI 000714's (contiguous, x, y, z, channel), the two return equal arrays with
equal axes, dtype, access and voxel size. One thing differs: a voxel mask row of weight 0 is no longer painted
(000714 has none).

## Urls

One: the NWB file, a plain URL (here the bucket URL of the DANDI blob; a DANDI asset download URL redirects to
it). Nothing else is read. The file is opened with `io.open` and h5py's file-object driver and is never walked:
opening an array reads the groups on the path of its `key` and what it links to (2.8 to 5.9 MB of this file for
each of the example's four arrays, from an empty cache), and only an error lists the file (below).

## The array

The axes are reported and returned in **`tczyx` order whatever the storage order**. Only the order of the axes
changes: values and dtype are the dataset's (native byte order), nothing is cast, scaled or mirrored. A stored
x, y plane comes back as (y, x), x across.

- **A series** (`key` of a dataset with a frame axis, no `voxel_mask`). `acquisition/CalciumImageSeries/data`,
  stored (frame, x, y, z, channel), is the array `tczyx` `(1599, 2, 80, 212, 322)` uint16: the whole series as
  one array, a `read` taking `t` as an index like any other axis.
- **Frame order.** Frame `i` is index `i` along the dataset's stored frame dimension. That is what an NWB
  TimeSeries is: its `data` is stored in time order along its first dimension (`frame` in the schema cached in
  the file), frame `i` taken at `starting_time + i / rate` (here 0.0 s and 1.7 Hz, so 1,599 frames over 15.7
  minutes) or at `timestamps[i]`. Where the series' group has a `timestamps` dataset the snippet reads it at
  open and refuses a series whose timestamps fall anywhere: its frames are then not stored in the order they
  were taken, and the snippet reorders nothing. This file's series has no `timestamps`. No label of this
  snippet has a `t` axis (below), so no label frame has to be matched to a raw frame.
- **A volume** (`key` of a dataset without a frame axis, no `voxel_mask`). `acquisition/NeuroPALImageRaw/data`,
  stored (x, y, z, channel), is `czyx` `(3, 57, 97, 287)` uint64 (the file's type; values 0 to 2,705).
- **Channels.** `c` is the stored channel index. This file does not say which fluorophore a channel is in a way
  that can be read: both imaging volumes share one `order_optical_channels` list of four entries, for a series
  of two channels and a NeuroPAL volume of three (whose `RGBW_channels` is 0, 1, 2, 3). Nothing of it is read.
  (In frames 0 and 800 of the series, channel 0 has a mean of 150 and channel 1 of 204.)
- **An image_mask label** (`key` of the `image_mask` column of a PlaneSegmentation, no `voxel_mask`). The first
  stored dimension is the ROI rows and is no axis of the array; the others are the mask's grid:
  `(1, 287, 97, 57)` is the label `zyx` `(57, 97, 287)`. What a voxel holds depends on the table:
  - **one row of whole numbers** (this dataset): the row's values as stored, with its dtype (uint16). Here that
    row is an instance segmentation of the NeuroPAL volume, ids 1 to 206 (7 to 256 voxels each, median 49;
    0.8 % of the volume) and 0 for background: "Segmentation of NeuroPAL volume. IDs found in NeuroPALNeurons."
    For a table of one ROI stored as 0 and 1 this is that ROI's number, 1;
  - **several rows, or one row of floats or booleans** (the standard form, a mask per ROI): `uint16` (`uint32`
    from 65,536 rows), 0 for background and at every other voxel the **1-based number of the first row** whose
    mask is finite and not zero there (the schema: "members of the ROI are finite non-zero"), so ROI `k` is row
    `k - 1` of the table's `id`. A read takes the box of every row, 64 MiB of rows at a time.
- **A voxel mask label** (`voxel_mask` given; `key` is the volume whose grid it is painted on). The grid of the
  dataset at `key` without `c`: `zyx` `(57, 97, 287)`. `uint16` (`uint32` from 65,536 ROIs). 0 is background;
  every voxel an ROI lists holds that ROI's **1-based number**, its row in the PlaneSegmentation: ROI `k` is row
  `k - 1` of `id`, `voxel_mask_index`, `ID_labels` and `ROI_IDs`. A voxel that several ROIs list keeps the
  lowest number. A row whose `weight` is 0 or not finite is no voxel of its ROI, and an ROI without voxels is in
  no voxel. The neuron names are not read: an array has no place for them.
- **Voxel size.** `grid_spacing` of the group that the dataset's group links to as `imaging_volume` or
  `imaging_plane` (an image's, or the PlaneSegmentation's of an image_mask), listed x, y, z, times its `unit`
  attribute (`meters`, `micrometers`/`microns`/`um`, `nanometers`): here z 540, y 540, x 540 nm for every array.
  `None` when there is no such link or dataset, when it has fewer values than the array has spatial axes, an
  unknown unit or a value that is not positive. Time has no entry.
- **Access.** `chunk` for a chunked dataset (both images here), `plane` for a contiguous one (the image_mask
  here) and for every voxel mask label, `file` when the server gives no ranges and the file is staged whole
  (`NeedsFetch`; not an option for a 26 GB file under a byte cap).

## What a read costs

- **The series.** HDF5 inflates the chunks under the box and no others: a chunk is 2 frames x 41 x 27 x 20 planes
  of one channel (88,560 values), so a 212 x 212 box on one plane of one frame inflates 48 or 56 chunks, in
  about a tenth of a second once their bytes are there. The bytes are another matter: the file stores the chunks of a pair
  of frames interleaved (every channel and every 20-plane slab of a pair run through the same 26 to 28 MB), and
  `io` fetches whole 1 MiB blocks, so **the first box in a pair of frames fetches nearly the pair, about
  26 MB**, and every later box in those two frames costs nothing. `harness smoke` on the example reads one
  patch for 27,951,771 bytes in 7 s; `harness crop --n 4` drew four frames and fetched 100,303,515 bytes in
  11 s. That is the file's layout, the same however it is read.
- **The NeuroPAL volume** is read whole for 2 MB.
- **The image_mask** is contiguous with z stored last, so the values of one z plane are 57 values apart all
  through the dataset. HDF5 reads such a selection value by value, so the snippet reads the stored rows whole,
  at most 64 MiB at a time, and cuts the plane from them: 3.2 MB for a plane of this file, in one read. A
  contiguous image whose c or z is stored after y and x is read the same way (DANDI 000714's volumes).
- **A voxel mask** is read at open (98 rows) and painted from memory.

## Where a voxel goes

Everything rests on the stored x, y, z being one orientation for the volume, the image_mask and the voxel
tables, unmirrored and counted from 0. Measured on this file:

- **voxel_mask against the volume.** With the three channels of `NeuroPALImageRaw` summed, the mean z-score of
  the volume at the 98 centres of `NeuroPALNeurons` is **6.5** as stored, against -0.3 with x and y swapped and
  0.7 with z mirrored.
- **image_mask against the voxel_mask.** `ROI_IDs` gives each centre's id in the image_mask. Read as (ROI, x, y,
  z), the mask holds that id at **72 of the 98** centres, and for 24 of the other 26 within one voxel of the
  centre; read in any of the five other orders of its three axes it does at 2 centres at most.
- **image_mask against the volume.** The summed volume has a mean z-score of 5.4 inside the mask and -0.04
  outside.

In the example, label 1 (the centres) holds ROI numbers 1..98 and label 0 (the segmentation) the ids of the
image_mask; `ROI_IDs[k - 1]` is the id of ROI `k`. 97 voxels are marked: ROIs 10 and 30 list the same one.

## The tables of DANDI 000776, and why a voxel mask is not painted on a series

A PlaneSegmentation has no frame axis, and no field of an NWB file says that its voxels are those of every
frame of a series, so the snippet **refuses `voxel_mask` with a `key` that has a `t` axis**, whatever the table.
The record asks this of `processing/CalciumActivity/CalciumSeriesSegmentation/Aligned_neuron_coordinates`
(134 ROIs, which the record calls "for the calcium volumes" with the alignment unknown). The file settles it:
**that table is not in the voxels of any calcium frame.**

- Its description is "Neuron center coordinates in aligned space", and its `imaging_plane` link names
  `CalciumImVol`, which says nothing about frames.
- It has 134 rows, as the calcium traces have 134 columns (`SignalCalciumImResponseSeries`, 1600 x 134). 98 rows
  have weight 1, and each of those is a voxel that `NeuroPALNeurons` lists as a centre **of the NeuroPAL
  volume** (98 of 98; x up to 232, y up to 76, z up to 50, inside the NeuroPAL grid of 287 x 97 x 57). The other
  36 rows are (0, 0, 0) with weight 0 and an empty name: neurons with a trace and no NeuroPAL match.
- The worm moves freely, and the calcium volume is not bright at those voxels: the mean z-score at the 98 rows
  is -0.25 and -0.01 (channels 0 and 1) in frame 0, and -0.18 and -0.07 in frame 800.

So the table says which NeuroPAL neuron each trace is, in NeuroPAL voxels. It can be painted on the grid of
`acquisition/NeuroPALImageRaw/data` (97 marks, each numbered by its row among the 134, all on centres that the
`NeuroPALNeurons` label marks too; its rows of weight 0 mark nothing), which adds nothing to that label and is
not in the example. The calcium series has no label in this file.

## Params, and how each is chosen

None needs `harness describe`: a path that does not fit raises an error that lists what the file offers. The
listing walks the file's groups (hard links, without the cached schemas under `specifications`, at most 4,000
members, saying so if it stops there); on this file that is 7 MB and a second.

- `key` (required). The HDF5 path of the dataset: an image, or the `image_mask` column of a PlaneSegmentation.
  A path that is not a dataset raises with the members of the last group reached and the file's image datasets
  (numeric or boolean, rank 2 or more, with the neurodata_type of their group), e.g. for
  `key: acquisition/CalciumImageSeries`:

  ```
  params.key 'acquisition/CalciumImageSeries' is a group (it holds: data; device; dimension; imaging_volume;
  starting_time), not a dataset. The file's image datasets (numeric, rank 2 or more):
  acquisition/CalciumImageSeries/data (shape [1599, 322, 212, 80, 2] uint16, neurodata_type
  MultiChannelVolumeSeries); acquisition/NeuroPALImageRaw/data (shape [287, 97, 57, 3] uint64, neurodata_type
  MultiChannelVolume); processing/BF_NIR/BrightFieldNIR/data (shape [20049, 968, 732] uint8, neurodata_type
  ImageSeries); processing/CalciumActivity/SignalRawFluor/SignalCalciumImResponseSeries/data (shape [1600, 134]
  float64, neurodata_type RoiResponseSeries); processing/NeuroPAL/NeuroPALSegmentation/NeuronSegmentationROIs/
  image_mask (shape [1, 287, 97, 57] uint16, neurodata_type PlaneSegmentation image_mask)
  ```

  Raws take the image datasets the record names, and a label the dataset marked `PlaneSegmentation image_mask`.
  A voxel mask label takes the `key` (and `axes`) of the raw it pairs with: that is the grid it is painted on.
- `axes` (optional). The dataset's **storage** order, one of the letters `t`, `c`, `z`, `y`, `x` per dimension
  (`txyzc`); for an image_mask one of `z`, `y`, `x` for each dimension after the ROI rows (`xyz`). By default it
  follows from the `neurodata_type` of the dataset's group and the dataset's rank, as the schemas cached in the
  file define them and as the measurements above confirm for this file:

  | group | rank | storage order | from |
  |---|---|---|---|
  | `MultiChannelVolume` | 4 | `xyzc` | ndx-multichannel-volume 0.1.12: x, y, z, channel |
  | `MultiChannelVolumeSeries` | 5 | `txyzc` | the same: frame, x, y, z, channel; the group's description here: "(t, x, y, z, C)" |
  | `MultiChannelVolumeSeries` | 4 | `txyz` | the same: frame, x, y, z |
  | `PlaneSegmentation`, its `image_mask` | 4 | `xyz` after the ROI rows | NWB core 2.7.0: num_roi, num_x, num_y, num_z |

  For anything else the snippet does not guess (an `ImageSeries` or `TwoPhotonSeries`, an image_mask of planes:
  the schema says x before y there and files differ): open raises with the shape and the type and asks for
  `axes`, which then comes from the record or the file's own documents, with a reason in the binding. A value
  that does not fit the dataset's rank raises.
- `voxel_mask` (optional; makes the array a label on the grid of `key`). The HDF5 path of the `voxel_mask` (or
  `pixel_mask`) column of a PlaneSegmentation: a 1-D compound table with whole-number fields `x`, `y` and, for a
  grid with z, `z`. The dataset `<path>_index` beside it (hdmf's VectorIndex) holds the row at which each ROI's
  voxels end; without it every row is one ROI. A path that is not such a table raises with the file's tables:

  ```
  params.voxel_mask 'processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons' is a group (it holds: ID_labels;
  ROI_IDs; id; imaging_plane; reference_images; voxel_mask; voxel_mask_index), not a dataset. The file's voxel
  mask tables (rows of x, y, ...): processing/CalciumActivity/CalciumSeriesSegmentation/
  Aligned_neuron_coordinates/voxel_mask (134 rows of x, y, z, weight); processing/NeuroPAL/NeuroPALSegmentation/
  NeuroPALNeurons/voxel_mask (98 rows of x, y, z, weight)
  ```

  Which table belongs on which volume is not something the links say (above: the table whose `imaging_plane` is
  the calcium volume is in NeuroPAL voxels); it comes from the table's description and the record.

## Refused, at open

- more or fewer than one URL; a `key` or `voxel_mask` that is not a dataset (above);
- a dataset at `key` that is not integer or float (an image_mask may be boolean), or whose group's type and rank
  have no known axis order and no `axes`; `axes` with the wrong number of letters, a repeated letter, a letter
  outside `tczyx` (`zyx` for an image_mask), or without y and x;
- a series whose `timestamps` fall (the error names the first frame where they do);
- `voxel_mask` with a `key` that has a `t` axis, or that is an image_mask;
- a `voxel_mask` that is not a compound table with a whole-number field for each spatial axis of the grid;
- a `<voxel_mask>_index` that does not rise, or whose last value is not the table's number of rows;
- a voxel of weight other than 0 outside the grid of `key`: the mask is not in voxels of that image. The error
  gives the count, the grid and the first such voxel.

## Known limits

- **Pair a label with this snippet's raw.** Another HDF5 reader given the same dataset returns planes as stored,
  (x, y), where these labels are (y, x): the two would be transposed against each other.
- Only `sub-2022-06-14-13-SWF702` was read; the record gives no URL for the other 37 files, whose frame counts
  it says differ. Nothing in the snippet depends on a shape.
- A one-row image_mask of whole numbers is returned as stored. That is right for a volume of ids and for a 0/1
  mask; a single ROI stored as whole-number weights above 1 would come back as those weights.
- Tested on synthetic files only: an image_mask of several rows or of planes, a series without channels
  (`txyz`), a contiguous series, falling timestamps, `axes` given for other types, voxel masks of several
  voxels per ROI. `pixel_mask` tables go through the `voxel_mask` param untested.
- A label never has a `t` axis: an NWB file with a mask per frame is not read as one.
- The fluorophore of a channel, the neuron names (`ID_labels`), the traces and the behaviour series are not
  read. `processing/BF_NIR/BrightFieldNIR/data`, the behaviour camera's movie (20049, 968, 732), is not in the
  record and was not opened; as an `ImageSeries` it would need `axes`.
- One file per array: a series spread over several files is not joined.
- Only positive slice steps in `read`.
- Zip members and `s3://` URLs go through the same `io` calls but were not tested; `containers` lists `http`.

## Example

`examples/dandi-000776-celegans-freely-moving-neuropal.yaml` binds the calcium series and the NeuroPAL volume as
raws and, paired with the NeuroPAL volume, the image_mask segmentation and the neuron centres. `harness smoke`
opens the four arrays and reads a patch of the series: ok, no warnings, shapes raw `[1599, 2, 80, 212, 322]`
and `[3, 57, 97, 287]`, labels `[57, 97, 287]` twice, 27,951,771 bytes. `harness crop --n 4` made 4 crops of
212 x 212 (the series' y extent), all from the series, which holds 99.9 % of the positions the sampler draws from,
so the labels were tested with a binding of the NeuroPAL volume alone: 4 crops of 97 x 97
with both labels, two aimed at an annotation, 10 MB. Both sets pass `harness verify` with a licence added to the
record (the issue's record block has none, and `crop.json has no licence` is the only error without it). The
example's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that adds
it); a binding written by the worker names a commit that contains it.
