# nwb-volume-voxel-mask-krokicki-86

Reads one **image volume** of an NWB file (NWB 2 is HDF5) and, as a label, the ROIs of a PlaneSegmentation's
**`voxel_mask` table** painted on that volume's grid. Written for DANDI 000714, *Segmented and labeled NeuroPAL
structural images* (nine files `sub-N/sub-N_ophys.nwb`, one animal each; `sub-8`, 49,172,084 bytes, was read):

```
acquisition/NeuroPALImageRaw/                  neurodata_type MultiChannelVolume (ndx-multichannel-volume)
  data                                         (563, 388, 28, 4) uint16, contiguous: x, y, z, channel
  imaging_volume -> /general/optophysiology/NeuroPALImVol
processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons/      neurodata_type PlaneSegmentation
  voxel_mask                                   118 rows of (x u4, y u4, z u4, weight f4)
  voxel_mask_index                             118 x uint8: 1, 2, .. 118 (the row at which each ROI's voxels end)
  id                                           0 .. 117
  ID_labels, ID_labels_index                   each ROI's neuron name, one character per row ('CEPVL', .. or '')
general/optophysiology/NeuroPALImVol/grid_spacing              [0.33, 0.33, 1.0], unit 'micrometers'
```

A `voxel_mask` is a table of voxel coordinates, not an image: `hdf5-zip-member` returns it as stored (`[118]`,
which has no y and x). And the volume is stored x first, which a reader that returns it as stored hands on as
(x, y) planes.

## Urls

One: the NWB file, a plain URL (the DANDI asset download URL, which redirects to the bucket). Nothing else is read.

## The array

- **Raw form** (no `voxel_mask`). The dataset at `key`, with its axes in **`czyx` order whatever the storage
  order**: `(563, 388, 28, 4)` stored x, y, z, c is the array `czyx` `(4, 28, 388, 563)`, and `read` returns
  planes as (y, x), x across. Only the order of the axes changes: values and dtype are the dataset's (native
  byte order), nothing is cast, scaled or mirrored. `c` is the stored channel index. The file names the channels
  in `general/optophysiology/NeuroPALImVol/order_optical_channels/channels` (here mNeptune 2.5, CyOFP1, mTagBFP2,
  Tag RFP-T) and says which are shown as R, G, B, W in `RGBW_channels` (0, 1, 2, 3); neither is read.
- **Label form** (`voxel_mask` given). The grid of the dataset at `key` without `c`: `zyx` `(28, 388, 563)`.
  `uint16` (`uint32` from 65,536 ROIs). 0 is background; every voxel an ROI lists holds that ROI's **1-based
  number**, its row in the PlaneSegmentation: ROI `k` is row `k - 1` of `id`, of `voxel_mask_index` and of
  `ID_labels_index` (here `id` is 0..117, so the label is `id + 1`, and ROI 1 is the neuron `CEPVL`). A voxel
  that several ROIs list keeps the lowest number. An ROI without voxels is in no voxel. `weight` is not used
  (1.0 on every row here). The neuron names are not read: an array has no place for them.
- **In DANDI 000714 an ROI is one voxel**, the neuron's centre (the PlaneSegmentation's description: "Neuron
  centers for multichannel volumetric image. Weight set at 1 for all voxels"). The label is 118 marked voxels in
  6.1 million, 0 to 15 on a plane (none on planes 0, 2, 3, 26, 27), not the neurons' extents. Background means
  "no marked centre here". The snippet paints what the table lists and does not grow a mark.
- **Voxel size.** `grid_spacing` of the group that the image's group links to as `imaging_volume` (or
  `imaging_plane`), listed x, y, z, times its `unit` attribute (`meters`, `micrometers`/`microns`/`um`,
  `nanometers`): here z 1000, y 330, x 330 nm, for both forms. `None` when there is no such link or dataset,
  when it has fewer values than the array has spatial axes, an unknown unit or a value that is not positive.
- **Access.** `plane` for a contiguous dataset and for every label, `chunk` for a chunked dataset, `file` when
  the server gives no ranges and the file is staged whole (`NeedsFetch`). The file is opened with `io.open` and
  h5py's file-object driver. The label reads the table at open (118 rows) and paints the box it is asked for
  from memory.
- **What a plane costs.** With c and z stored after y and x, the values of one (z, c) plane are 224 bytes apart
  all through the dataset, so any plane needs every 1 MiB block of the x rows it spans: 22 MB for a 256-pixel
  box in x, the whole 49 MB file for a full plane. That is the layout's cost, the same however it is read.
  HDF5 reads such a selection value by value (65,536 reads of two bytes for a 256x256 box, 218,444 for a
  plane; through `io`, `harness smoke` took 32 s that way and `harness crop --n 4` 174 s), so for a contiguous
  dataset the snippet reads the stored rows whole, at most 64 MiB at a time, and cuts the plane from them (256
  reads for the box, one for a plane of this file; smoke in 4 s, the crops in 2.5 s). It holds those rows while
  it cuts: for a plane of this file, the 49 MB dataset. A chunked dataset, or one with y and x stored last, is
  read as h5py reads it.

## Where a voxel goes

Row `(x, y, z, weight)` marks `label[z, y, x]`: the fields are indices into the stored volume's first three
axes, counted from 0, unmirrored. The NWB schema cached in the file calls them the voxel's x-, y- and
z-coordinate and says no more, so this was measured on `sub-8` with the four channels summed, as the mean
z-score of the volume at the 118 marks: **12.4** as stored, against −0.1 with x
and y swapped (23 marks then fall outside the volume), 1.4 with x mirrored, 1.1 with y mirrored, 3.2 with z
mirrored, and 9.1 and 10.3 one plane below and above. The intensity centroid of the 9x9x5 window around a
mark lies a median (−0.45, −0.69, +0.05) voxels (x, y, z) from it, so the marks sit on their neurons, about
half a voxel towards +x and +y of the centre (a neuron is several voxels across). Nothing is shifted.

## Params, and how each is chosen

None needs `harness describe`: a path that does not fit raises an error that lists what the file offers.

- `key` (required). The HDF5 path of the image dataset. A path that is not a dataset raises with the members of
  the last group reached and the file's image datasets (numeric, rank 2 or more; `specifications`, the cached
  schemas, is left out), e.g. for `key: acquisition/NeuroPALImageRaw`:

  ```
  params.key 'acquisition/NeuroPALImageRaw' is a group (it holds: RGBW_channels; data; description;
  imaging_volume), not a dataset. The file's image datasets (numeric, rank 2 or more):
  acquisition/NeuroPALImageRaw/data (shape [563, 388, 28, 4] uint16, neurodata_type MultiChannelVolume)
  ```

  A label takes the `key` (and `axes`) of the raw it pairs with: that is the grid it is painted on.
- `axes` (optional). The dataset's **storage** order, one of the letters `c`, `z`, `y`, `x` per dimension
  (`xyzc`). By default it follows from the `neurodata_type` of the dataset's group: `MultiChannelVolume` is
  `xyzc`, as the ndx-multichannel-volume 0.1.12 schema cached in the file defines its `data` (dims x, y, z,
  channel) and as the marks confirm (above). For any other type the
  snippet does not guess: open raises with the shape and the type and asks for `axes`, which then comes from
  the record or the extension's definition, with a reason in the binding. A value that does not fit the
  dataset's rank raises.
- `voxel_mask` (optional; makes the array a label). The HDF5 path of the `voxel_mask` column of a
  PlaneSegmentation: a 1-D compound table with whole-number fields `x`, `y` and, for a grid with z, `z`. The
  dataset `<path>_index` beside it (hdmf's VectorIndex) holds the row at which each ROI's voxels end; without
  it every row is one ROI. A path that is not such a table raises with the file's tables:

  ```
  params.voxel_mask 'processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons' is a group (it holds: ID_labels;
  ID_labels_index; id; imaging_plane; reference_images; voxel_mask; voxel_mask_index), not a dataset. The
  file's voxel mask tables (rows of x, y, ...): processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons/voxel_mask
  (118 rows of x, y, z, weight)
  ```

## Refused, at open

- more or fewer than one URL; a `key` or `voxel_mask` that is not a dataset (above);
- a dataset at `key` that is not integer or float, or whose group's type has no known axis order and no `axes`;
  `axes` with the wrong number of letters, a repeated letter, a letter outside `czyx`, or without y and x (a
  time axis is not read);
- a `voxel_mask` that is not a compound table with a whole-number field for each spatial axis of the grid;
- a `<voxel_mask>_index` that does not rise, or whose last value is not the table's number of rows;
- a voxel outside the grid of `key`: the mask is not in voxels of that image. The error gives the count, the
  grid and the first such row.

## Known limits

- **Pair the label with this snippet's raw form.** `hdf5-zip-member` with `axes: xyzc` opens the same volume
  with the same named sizes, so the harness's grid check would pass, but it returns planes as (x, y) where this
  label returns (y, x): the two would be transposed against each other.
- Only `sub-8` was read; the record gives no URL for the other eight files, which it says differ in shape
  (563x388 or 565x408, 28 to 31 planes) and ROI count (113 to 125). Nothing in the snippet depends on either.
- `image_mask` and `pixel_mask` columns, `weight`, and the names in `ID_labels` are not read. Masks of several
  voxels per ROI and shared voxels were tested on synthetic files only: this dataset has neither.
- One file per array, and the mask in the same file as the image. No time axis (`MultiChannelVolumeSeries`,
  `TwoPhotonSeries`): one volume.
- Voxel size only from `grid_spacing` behind the image's `imaging_volume` / `imaging_plane` link.
- Only positive slice steps in `read`.
- Zip members and `s3://` URLs go through the same `io` calls but were not tested; `containers` lists `http`.

## Example

`examples/dandi-000714-neuropal-celegans-labeled-neurons.yaml` binds the `sub-8` volume and its 118 neuron
centres. `harness smoke` opens both and reads a patch of each for 24,006,260 bytes; `harness crop --n 4` fetched
the file once (49,172,084 bytes) and made 4 crops in 2.5 s, and `--n 8` made 8, all passing `harness verify` (with a
licence in the record; the issue's record block has none). The two crops of the first run that were aimed at an
annotation hold 7 and 3 marked pixels, on neurons. The label dtype warning is expected (the record gives `unknown` for the table). The example's
`snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that adds it); a
binding written by the worker names a commit that contains it.
