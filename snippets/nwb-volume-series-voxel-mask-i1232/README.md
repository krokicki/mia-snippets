# nwb-volume-series-voxel-mask-i1232

Reads one **image volume or volume series** of an NWB file (NWB 2 is HDF5) and, as a label, the ROIs of
PlaneSegmentation **`voxel_mask` tables** painted on its grid: one table for a volume, one table per frame for a
series. Written for DANDI 000541, *NeuroPAL microfluidic chip images and GCaMP activity of C. elegans* (21 files
`sub-<date>-<nn>/sub-<date>-<nn>_ses-<date>_ophys.nwb`, one worm each; `sub-20190924-01`, 1,455,547,324 bytes,
NWB 2.6.0, was read):

```
acquisition/CalciumImageSeries/                neurodata_type MultiChannelVolumeSeries (ndx-multichannel-volume)
  data                                         (962, 256, 128, 21) uint16, contiguous: frame, x, y, z
  starting_time                                0.0, rate 4.0 Hz
  imaging_volume -> /general/optophysiology/CalciumImVol
acquisition/NeuroPALImageRaw/                  neurodata_type MultiChannelVolume
  data                                         (512, 256, 21, 5) uint64, contiguous: x, y, z, channel
  imaging_volume -> /general/optophysiology/NeuroPALImVol
processing/CalciumActivity/CalciumSeriesSegmentation/Seg_tpoint_<n>/   n = 0 .. 960: 961 PlaneSegmentations
  voxel_mask                                   181 rows of (x u4, y u4, z u4, weight f4): one voxel per neuron
  voxel_mask_index                             1, 2, .. 181 (the row at which each ROI's voxels end)
processing/CalciumActivity/CalciumSeriesSegmentationdNMF/Seg_tpoint_<n>/   the same neurons placed by dNMF
processing/CalciumActivity/NeuronIDs/labels    181 neuron names, by ROI row ('AVBR', 'AWCR', 'ASEL', ..)
processing/CalciumActivity/SignalRawFluor/SignalCalciumImResponseSeries/data   (961, 181) float64 traces
processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons/voxel_mask   181 rows, in voxels of the NeuroPAL volume
general/optophysiology/{CalciumImVol,NeuroPALImVol}/grid_spacing      [0.26667, 0.26667, 1.5], unit 'micrometers'
```

It supersedes `nwb-volume-voxel-mask-krokicki-86`, which reads a volume and its one table and refuses a time
axis. A volume and its table open here as the same arrays: on this file's NeuroPAL volume and label the two
snippets were compared read by read.

## Urls

One: the NWB file, a plain URL. Nothing else is read.

## The array

- **Raw form** (no `voxel_mask`). The dataset at `key`, with its axes in **`tczyx` order whatever the storage
  order**. The calcium series, stored frame, x, y, z, is the one array `tzyx` `(962, 21, 128, 256)` with every
  frame; the NeuroPAL volume, stored x, y, z, channel, is `czyx` `(5, 21, 256, 512)`. `read` returns planes as
  (y, x), x across. Only the order of the axes changes: values and dtype are the dataset's (native byte order),
  nothing is cast, scaled or mirrored.
- **The frames are in the order they were taken**: frame `i` is index `i` of the dataset's first axis, which is
  what an NWB TimeSeries states (`starting_time` 0 with `rate` 4 Hz here; no `timestamps`). Nothing is sorted.
- **Label form** (`voxel_mask` given). The grid of the dataset at `key` without `c`: `tzyx`
  `(962, 21, 128, 256)` for the series, `zyx` `(21, 256, 512)` for the volume. `uint16` (`uint32` from 65,536
  ROIs). 0 is background; every voxel an ROI lists holds that ROI's **1-based number**, its row in the
  PlaneSegmentation, which in a series is the same neuron in every frame (ROI `k` is row `k - 1` of
  `NeuronIDs/labels`: 1 `AVBR`, 2 `AWCR`, 3 `ASEL`). A voxel that several ROIs list keeps the lowest number
  (332 times in this series, never in the volume). `weight` is not used (1.0 on every row). Names are not read.
- **An ROI here is one voxel**, a neuron's position: 181 marked voxels a frame, 172,969 in the series, not the
  neurons' extents. Background means "no marked position here". Nothing is grown.
- **Voxel size.** `grid_spacing` of the group that the image's group links to as `imaging_volume` (or
  `imaging_plane`), listed x, y, z, times its `unit` attribute: z 1500, y 266.67, x 266.67 nm for both images.
  The file states the same spacing for the NeuroPAL volume although it has twice the voxels in x and y; the
  snippet reports what the file says. Time has no entry. `None` when there is no such link or dataset, when it
  has fewer values than the array has spatial axes, an unknown unit or a value that is not positive.
- **Access.** `frame` for the calcium series: z is stored last, so the 21 planes of a frame lie interleaved in
  its 1,376,256 bytes and a box of one plane is cut from the x rows it spans, which hold every plane. The
  snippet reads those rows in one piece (`_hyperslab`; HDF5 would read value by value) and no other frame.
  `plane` for a contiguous volume, for a series stored with y and x last, and for every label; `chunk` for a
  chunked dataset; `file` when the server gives no ranges and the file is staged whole (`NeedsFetch`). A plane of
  the NeuroPAL volume, with z and c stored last, costs the x rows it spans of all 110 MB.
- **A label reads its tables at open** (961 tables, 4.6 s and about 12 MB of the file's metadata for the series)
  and paints the box it is asked for from memory.

## Which frame a table belongs to

`Seg_tpoint_<n>` is taken by its number `n`, never by the order of the names (`Seg_tpoint_10` sorts before
`Seg_tpoint_2`), and is painted on frame `n + frame_shift`. Where the tables are numbered 0 to frames − 1, one
per frame, the names say it all and `frame_shift` is 0 without being given. **This file has 961 tables for 962
frames**, so the names do not say which frame has none, and open raises until the binding sets `frame_shift`
(0 or 1 fit). The descriptions say "time point `n` in calcium image series", which reads as 0. Measured on
`sub-20190924-01`, it is **1: table `n` describes frame `n + 1`, and frame 0 has no table**:

| measurement | frame n − 2 | n − 1 | n | **n + 1** | n + 2 |
|---|---|---|---|---|---|
| the file's own trace row `n` against the 3×3 pixels under table `n`, mean correlation over 179 ROIs, tables 236–299 | 0.29 | 0.31 | 0.31 | **0.41** | 0.31 |
| the same for the dNMF tables and traces (176 ROIs) | 0.39 | 0.43 | 0.43 | **0.58** | 0.43 |

- Where one coordinate of a table position steps by a voxel from table `n` to `n + 1` (4,330 steps in tables
  238–298), the intensity centroid under it moves the same way between frames `n + 1` and `n + 2`
  (+0.0069 ± 0.0016 voxels) and between no other pair from `n − 2` to `n + 3` (−0.0024 to +0.0005). The dNMF
  tables: +0.0109 ± 0.0023 there, −0.0063 to +0.0035 elsewhere.
- Frame 0 is another scene: displaced 3 voxels in x from frame 1 (phase correlation), correlation 0.66 with it
  where frames 1/2, 2/3 and 240/241 have 0.995. Tables 0, 1 and 2 each score a mean z-score of 2.6 at their marks
  on frame 0 and 5.9 to 6.4 on frames 1 to 3, and table 0 lies a mean of under 0.3 voxels from table 1, so the
  tables do not follow that displacement.

The worm moves about 0.3 voxels a frame, so the mean brightness at the marks alone does not tell neighbouring
frames apart (6.5 either way); the three measurements above do. A frame no table falls on (frame 0 here) holds
no ROI. Only this one file was measured: for another file of the dataset the same measurement applies, and the
frame-0 check is the cheapest (four frames).

## Where a voxel goes

Row `(x, y, z, weight)` marks `label[z, y, x]` (of its frame): the fields are indices into the stored image's
x, y and z axes, counted from 0, unmirrored. The NWB schema calls them the voxel's x-, y- and z-coordinate and
says no more, so it was measured, as the mean z-score of the image at the marks:

| | as stored | x, y swapped | x mirrored | y mirrored | z mirrored | z − 1 | z + 1 |
|---|---|---|---|---|---|---|---|
| calcium series (as stored and z ± 1: 16 frames of 236–296; the others: frame 300) | **6.1** | −0.1 | 0.2 | 0.8 | 1.0 | 6.1 | 3.4 |
| NeuroPAL volume, 5 channels summed | **7.35** | 0.4 | 0.2 | 0.7 | 1.2 | 4.6 | 5.1 |

In the series the intensity centroid of the 9×9×5 window about a mark lies a median (−0.22, −0.30, −0.35)
voxels (x, y, z) from it: the marks sit on their neurons, a fraction of a voxel towards +x, +y, +z of the centre
(one plane lower scores the same). Nothing is shifted.

## Positions outside the volume

640 of the 173,941 rows of the series' tables lie past the grid: ROIs 13 and 140, in 353 tables, at x 256 or
257 (of 256) and z 21 to 23 (of 21). They are two tracked neurons that leave the imaged volume. By default a
voxel outside the grid raises, because a mask that is in voxels of another image does the same (the NeuroPAL
table on the calcium grid); the error gives the count, the tables and ROIs, the extent the tables reach and the
first such row. With `outside: drop` such a voxel is left out: the ROI is in no voxel of that frame.

## Params, and how each is chosen

None needs `harness describe`: a path that does not fit raises an error that lists what the file offers.

- `key` (required). The HDF5 path of the image dataset. A path that is not a dataset raises with the members of
  the last group reached and the file's image datasets (numeric, rank 2 or more; `specifications`, the cached
  schemas, is left out):

  ```
  params.key 'acquisition/CalciumImageSeries' is a group (it holds: data; device; dimension; imaging_volume;
  starting_time), not a dataset. The file's image datasets (numeric, rank 2 or more):
  acquisition/CalciumImageSeries/data (shape [962, 256, 128, 21] uint16, neurodata_type MultiChannelVolumeSeries);
  acquisition/NeuroPALImageRaw/data (shape [512, 256, 21, 5] uint64, neurodata_type MultiChannelVolume); ...
  ```

  A label takes the `key` (and `axes`) of the raw it pairs with: that is the grid it is painted on.
- `axes` (optional). The dataset's **storage** order, one of the letters `t`, `c`, `z`, `y`, `x` per dimension.
  By default it follows from the `neurodata_type` of the dataset's group and the dataset's rank, as the
  ndx-multichannel-volume 0.1.12 schema cached in the file defines `data`: `MultiChannelVolume` is `xyzc`,
  `MultiChannelVolumeSeries` is `txyz` (rank 4) or `txyzc` (rank 5), and the marks confirm x, y, z (above). For
  any other type the snippet does not guess: open raises with the shape and the type and asks for `axes`, which
  then comes from the record or the type's definition, with a reason in the binding.
- `voxel_mask` (optional; makes the array a label). For a volume, the HDF5 path of the `voxel_mask` column of a
  PlaneSegmentation. For a series, that path with one `*` in a group's name, standing for the number of each
  frame's table: `processing/CalciumActivity/CalciumSeriesSegmentation/Seg_tpoint_*/voxel_mask`. A table is 1-D
  and compound with whole-number fields `x`, `y` and, for a grid with z, `z`; `<path>_index` beside it (hdmf's
  VectorIndex) holds the row at which each ROI's voxels end, and without it every row is one ROI. A path that
  does not fit raises with the file's tables, those of a series as one path:

  ```
  The file's voxel mask tables (rows of x, y, ...):
  processing/CalciumActivity/CalciumSeriesSegmentation/Seg_tpoint_*/voxel_mask (961 tables, one per frame of a
  series, * = 0..960; e.g. .../Seg_tpoint_0/voxel_mask (181 rows of x, y, z, weight));
  processing/CalciumActivity/CalciumSeriesSegmentationdNMF/Seg_tpoint_*/voxel_mask (961 tables, ...);
  processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons/voxel_mask (181 rows of x, y, z, weight)
  ```

- `frame_shift` (optional; a series label). Table `n` is frame `n + frame_shift`. Asked for by open, with the
  values that fit, wherever the tables are not numbered 0 to frames − 1; chosen by the measurement above.
- `outside` (optional; a label). `raise` (default) or `drop`, chosen from the open error (above).

## Refused, at open

- more or fewer than one URL; a `key` or `voxel_mask` that is not a dataset (above);
- a dataset at `key` that is not integer or float, or whose group's type has no known axis order and no `axes`;
  `axes` with the wrong number of letters, a repeated letter, a letter outside `tczyx`, or without y and x;
- for a series: a `voxel_mask` without `*`, with several, or with `*` in the last name; a pattern that matches
  no group, or two groups of the same number; tables that are not numbered 0 to frames − 1 with no
  `frame_shift`, a `frame_shift` that puts a table on no frame, more table numbers than frames;
- for a volume: a `voxel_mask` with `*`, or `frame_shift`; for a raw: `frame_shift` or `outside`;
- a table that is not compound with a whole-number field for each spatial axis of the grid; a
  `<voxel_mask>_index` that does not rise, or whose last value is not the table's number of rows;
- a voxel outside the grid of `key` without `outside: drop`.

## Known limits

- **Pair a label with this snippet's raw form.** Another reader of the same dataset may return planes as (x, y).
- Only `sub-20190924-01` was read; the record gives no URL for the other 20 files, whose shapes it says vary.
  `frame_shift` and `outside` are properties of a file: a binding of another file measures them again.
- Frame 0 of this file is a different scene from the rest and has no annotation; it is presented, as the file
  stores it, with an empty label.
- One file per array, and the tables in the same file as the image. Frames stacked from several files are not
  read.
- `image_mask` and `pixel_mask` columns, `weight`, and neuron names are not read. Tables of several voxels per
  ROI, a series with a channel axis and chunked datasets were tested on synthetic files only.
- Voxel size only from `grid_spacing` behind the image's `imaging_volume` / `imaging_plane` link.
- Only positive slice steps in `read`. A region without `t` is every frame; the harness always names one.
- Zip members and `s3://` URLs go through the same `io` calls but were not tested; `containers` lists `http`.

## Example

`examples/dandi-000541-celegans-neuropal-microfluidic-gcamp.yaml` binds the calcium series with its per-frame
positions and the NeuroPAL volume with its table. On a cold cache `harness smoke` opens the four arrays and
reads a patch of the series and its label for 14,680,064 bytes in 9.5 s; `harness crop --n 4` made 4 crops for
18,874,368 bytes in 8.4 s and `--n 8` 8 for 17,825,792 bytes, and the 4 pass `harness verify` (with a licence in
the record; the issue's record block has none). The crops are 128×128, the series' extent in y, with the marks
on bright neurons. The label dtype warnings are expected (the record gives `unknown` for the tables). The
example's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that adds
it); a binding written by the worker names a commit that contains it.
