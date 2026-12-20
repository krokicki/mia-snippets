# hdf5-targettrack-frames-points-i1197

Reads a **Targettrack keypoint recording**: one HDF5 file that holds a 3D+t movie as one group per time point and
the tracks of its neurons as a table. Two arrays, from one plain URL (https, public `s3://`):

- without params, **the movie**: `tczyx` `(T, C, D, H, W)`, every frame of the file, read by range;
- with `table`, **the points label** on the same grid: `tzyx` `(T, D, H, W)`, `uint16`, one voxel per neuron and
  frame holding the neuron's number, 0 elsewhere.

Written for issue 1197, `zenodo-10008744-targettrack-celegans-neurons` (the training recordings of Park et al.,
Targettrack): six files `keypoint-tracking-data-<n>.h5`, 1.6 to 5.0 GB. `hdf5-float-mask-channel-i1078` reads
`0/frame` of such a file as one `czyx` volume, one time point of 1326 without a t axis; this snippet presents the
series. It does not set `supersedes`: that snippet reads other layouts and stays what it was tested as.

## The file

`keypoint-tracking-data-137.h5` (1,615,389,904 bytes), as read through this snippet:

```
/                    attrs C 2, W 320, H 192, D 20, T 1326, N_neurons 91, N_points 91, pixel_scale [1, 1, 4],
                           pointdat True, name '137', dset_path_from_GUI '../../TrackingGUI/data/137.h5'
/0/frame .. /1325/frame    uint8, stored (2, 320, 192, 20) = (C, W, H, D), chunks (1, 80, 48, 5), lzf
/points              float32 (1326, 92, 3), contiguous     85,353 rows set, the others NaN
/pointdat            float32 (1326, 92, 3), contiguous     every value NaN
/neuron_presence     bool (1326, 92)                       every value False       not read
/ci_int, /cluster_params, /seg_params                                              not read
```

## The movie

- **Axes.** A frame is stored `(c, x, y, z)` with the sizes of the root attributes `C, W, H, D`, and is presented
  `(c, z, y, x)`; every `<t>/frame` a read opens is checked against those sizes and refused when it differs.
  That the stored order is c, x, y, z is the attributes' (W before H, as stored) and is confirmed by the table
  below, whose x, y, z land on the nuclei only in that order.
- **The order of the frames** is the file's own index: frame `t` is the group whose name is `t` written as a
  decimal number, for `t = 0 .. T-1`, `T` the root attribute. The names are never sorted (as text `10` comes
  before `2`) and never listed. At open the snippet looks up `0/frame` and `<T-1>/frame`, which must exist, and
  the group `<T>`, which must not: a file with a frame past its `T` is refused, a frame missing in between is a
  `KeyError` at the read that asks for it.
- **Reads.** `access` is `chunk`. A read names one frame (`t` an index), looks that group up by name, asks
  HDF5 where the chunks under the box lie, fetches them with one `io.read_many` call (chunks side by side in the
  file are one request) and lets h5py decode them (lzf, through HDF5's own filter). A box on one plane of one
  channel touches at most 16 of a frame's 128 chunks.
- **The root group is not listed.** It has 1332 links whose index lies in pieces all over the file; listing them
  fetched over 94 MiB before it was stopped (the record's probe needed ~215 MB). Looking a name up costs a few
  blocks. Zenodo answered about 10 requests a minute to this job (the others 429, which `io` waits out), so
  requests are what a read costs here, not bytes: `harness smoke` of the example binding from an empty cache
  fetched 11,068,624 bytes in 26 s, `harness crop --n 4` 28,894,416 bytes.
- **`voxel_size_nm` is `None`.** The file gives only `pixel_scale [1, 1, 4]`, the ratio of the z step to the pixel,
  no length.
- **Values.** The frames are background-subtracted: in ten frames of 137.h5, 96.5 % of channel 0 and 99.5 % of
  channel 1 is 0, and channel 0 is about ten times brighter at the neurons (mean 80 against 12). The harness'
  content filter (one value may fill 95 % of a crop) passed 175 of 600 crops of channel 0 laid over those frames
  and none of channel 1; `harness crop --n 4` made its 4 crops with 6 rejected for content. The snippet returns
  the values as stored.

## The label

`table` names the root dataset that holds the positions. Row `t` is frame `t`, column `i` is neuron `i`, the three
numbers are **x, y, z in voxels of the frame's (W, H, D)**, and NaN means the neuron is not set in that frame. A
set row marks the voxel

```
z, y, x = floor(column 2 + 0.5), floor(column 1 + 0.5), floor(column 0 + 0.5)
```

with **the number of its column**, the same in every frame, so a neuron keeps its id through the movie. Column 0
is empty in all six files (ids count from 1, as `N_neurons` = columns - 1 says) and a file that sets it is
refused, 0 being the background. Where two neurons of a frame share a voxel the lower number keeps it (it does not
happen in the six files). A row with some of its three numbers and not all is refused.

The record says the order and units of the columns are not documented, and github.com (the Targettrack code) was
not reachable from this job, so all of this is **measured on the pixels** of 137.h5: ten frames (1, 132, 386, 423,
510, 694, 900, 1103, 1276, 1301) read whole through this snippet, 901 set rows of `points`.

| reading of the three columns | rows inside the grid | channel 0 at the marks (mean) |
|---|---|---|
| **x, y, z** | 901 of 901 | **80.5** |
| y, x, z | 600 of 901 | 1.5 |
| the four orders that put column 0 or 1 on z | 0 of 901 | - |
| x, y, z with x mirrored / y mirrored / z mirrored | 901 | 6.6 / 8.4 / 14.7 |
| a random voxel of those frames | | 0.41 |

- **On the nuclei.** 98.6 % of the marks are on a voxel that is not 0, against 3.5 % of all voxels. The mean of
  channel 0 along each axis about the marks peaks at the mark and falls to half about 2.5 voxels away in x and y
  and 1 plane away in z (x: 53, 75, **83**, 74, 53; z: 15, 50, **83**, 41, 12).
- **Row t is frame t.** Row `t` on frame `t` gives 80.5; row `t+1` 24.1, row `t-1` 15.8, rows `t±2`, `t±10` and
  `t±50` 7.3 to 9.6. The table's first axis is `T` long, and the snippet refuses one that is not.
- **Nearest voxel, not floor.** `floor(v + 0.5)` gives 80.5, `floor(v)` 65.6, `ceil(v)` 59.4. The centre of mass
  of channel 0 in a 9 x 9 x 5 window about a mark lies at (x, y, z) = -0.01, +0.11, -0.11 voxels from the table's
  position (892 marks; standard error 0.03): a whole number is a voxel's centre. The tables' z run from -0.33 to
  15.4997 where D is 16 (185.h5, 184.h5): the range [-0.5, D - 0.5) of such indices.

**`points` or `pointdat`.** The file does not say which table holds what; its rows do, and the error for a
`table` that does not fit lists them. In all six files `points` holds the tracks of the whole movie. `pointdat`
(the table the record names) is all NaN in 137, 153, 184 and 185, and in `184_5GT` and `184_15GT` it holds 5 and
15 frames, equal to `points` there value for value: the few frames given as ground truth to train on. So the
tracks are `points`. `neuron_presence` is not read: it is all False in four files, equals the set rows of
`pointdat` in `184_5GT`, and has 82,311 True in 2995 frames in `184_15GT` where `pointdat` has 1165 rows in 15,
so it does not say which rows of either table are set; a row is set when its three numbers are finite.

`access` is `plane`: the table (1.5 MB here) is read whole at open and a read costs no bytes, so the harness
searches a plane for marks. The dtype is `uint16` (`uint32` past 65,535 columns).

## Params

- `table` (str): the root dataset of positions; with it the array is the label, without it the movie. No tool is
  needed to choose: bind the label with any name (`table: '?'`) and `harness smoke` reports

  ```
  params.table '?' is not a table of positions of https://zenodo.org/records/10008744/files/keypoint-tracking-data-137.h5:
  a root dataset of floats shaped (T, columns, 3) with T = 1326. The file offers (`table`: the name of a root
  dataset; row t = frame t, column i = neuron i, the three numbers x, y, z in voxels of the frames' (W, H, D) =
  [320, 192, 20], NaN where not set): 'points': float32 [1326, 92, 3], 85353 rows set, in 1185 of 1326 frames
  (1..70, 72..74, 78..166, 169..211, 217..218, 225, 228..255, 259..432, ...) and the columns 1..91; 'pointdat':
  float32 [1326, 92, 3], no row set (all NaN).
  Without `table` the array is the movie itself.
  ```

  A table with no set row is refused with the same list. The list names the two datasets Targettrack files keep
  positions in (the root is not listed, see above); any other root dataset of that shape can be named.
- `outside` (`refuse`, the default, or `drop`): a set row whose voxel is outside the grid. Refused, the error
  gives the number of such rows, their frames and columns and the first eight; `drop` leaves them unmarked. None
  in 137.h5. In 185.h5, 7 of 234,870 rows are outside, all of column 26 in frames 1 to 14 (x up to 341, y up to
  243): with `outside: drop` its other marks are on the nuclei as in 137.h5 (frame 1955: 84 marks, channel 0 mean
  41.5 at them against 0.77 over the frame).

## The six recordings

Each opened through this snippet (movie and label), one frame read and compared with its marks:

| file | T | C, W, H, D | chunks | `points`: set rows (frames) | `pointdat`: set rows (frames) | channel 0 at the marks / over the frame |
|---|---|---|---|---|---|---|
| 137 | 1326 | 2, 320, 192, 20 | 1, 80, 48, 5 | 85,353 (1185), columns 1..91 | 0 | 80.5 / 0.41 (ten frames) |
| 153 | 1331 | 2, 320, 192, 20 | 1, 80, 48, 5 | 120,923 (1324), 1..97 | 0 | 78.4 / 0.43 (frame 0) |
| 184 | 3002 | 2, 256, 160, 16 | 1, 64, 40, 8 | 210,336 (2937), 1..84 | 0 | 57.5 / 0.46 (frame 0) |
| 184_5GT | 3002 | 2, 256, 160, 16 | 1, 64, 40, 8 | as 184 | 399 (5) | as 184 |
| 184_15GT | 3002 | 2, 256, 160, 16 | 1, 64, 40, 8 | as 184 | 1165 (15) | as 184 |
| 185 | 3428 | 2, 320, 192, 20 | 1, 80, 48, 5 | 234,870 (3382), 1..87; 7 outside | 0 | 41.5 / 0.77 (frame 1955) |

`184`, `184_5GT` and `184_15GT` are one movie (frame 0 reads alike) with three `pointdat` tables.

## Limits

- One file per array, a plain URL: the time points are groups of the file. No zip members, no globs.
- The frames must be whole numbers stored `(C, W, H, D)` under `<t>/frame`, and the root attributes `T, C, W, H, D`
  must be there; anything else is refused with the root attributes the file has.
- Points, not extents: one voxel per neuron and frame, on one of the frame's planes. No radius is drawn.
- `ci_int` (calcium traces), `neuron_presence`, `cluster_params` and `seg_params` are not read, and neither is
  `volumetric-tracking-data-and-videos.zip::Targettrack/epfl10_CZANet_Final.h5`, a recording with masks.
- Whether the tracks were set by hand or corrected from a tracker's output the file does not say; the label key
  is the binding's, from the record.
- The pixel measurements are of 137.h5 (ten frames) and one frame of each other file.
