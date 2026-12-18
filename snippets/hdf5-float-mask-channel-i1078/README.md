# hdf5-float-mask-channel-i1078

Reads one dataset of one HDF5 file with `h5py`, from a zip member (`<zip url>::<member>`) or a plain URL
(https, public `s3://`). Exactly one URL per array. A MATLAB v7.3 MAT-file is an HDF5 file and is read the
same way, each variable a dataset.

What it is for: **a mask that the file stores as floats**, alone or as one channel per class.

- `ids: true` presents a float dataset whose values are whole numbers (0.0 and 1.0, class ids as float64) as
  **int32**, each value unchanged. A label has to be of an integer type (SPEC §2); `harness smoke` refuses a
  float one with `label 0: dtype float64 is not an integer type`. Nothing is rounded: every value a read
  returns is checked, and a value that is not a whole number is refused with the values that were met.
- `channel: k` presents index `k` of the dataset's channel axis as the array, which then has no channel
  axis. A mask stored one channel per class (stored `(n, y, x, 2)`: one 0/1 channel for the background and
  one for the objects) becomes a label of its raw's shape. The file names no channel, so a missing or
  unfitting `channel` is refused with what each channel holds.

Without `ids` and `channel` a dataset is returned as stored, in its own dtype, so the float images beside
the masks are read by the same snippet.

It was written for `zenodo-14927582-cobalt-oxide-nanocrystal-hrtem`, whose two sets of labels are float64
and were refused by every reader of plain HDF5 datasets (`hdf5-zip-member-krokicki-134` and its successors
return a dataset in its own dtype).

## The files of zenodo-14927582

Four files on `zenodo.org`. No dataset and no file root carries an attribute, so nothing states a voxel size
(the record: 0.033–0.086 nm per pixel, differing between images), an axis order or a channel name.

| file | dataset | stored | layout | read here |
|---|---|---|---|---|
| `training_images.h5` (537 MB) | `images` | float64 (256, 512, 512) | contiguous, read by range | planes 0, 64, 128, 191, 255 measured |
| `training_labels.h5` (1.07 GB) | `labels` | float64 (256, 512, 512, 2) | contiguous, read by range | the same planes, both channels |
| `TEM_images.zip::<cond>_TEM_images.h5` (10 members, deflated; Co0_2 is 645 MB in the zip, 671 MB inflated) | `images` | float64 (5, 4096, 4096) for Co0_2 | contiguous; fetched whole | Co0_2, all 5 planes |
| `Segmented_images.zip::<cond>_segmented_images.h5` (10 members, deflated; Co0_2 is 3.3 MB in the zip, 671 MB inflated) | `labels` | float64 (5, 4096, 4096) for Co0_2 | contiguous; fetched whole | Co0_2, all 5 planes |

`<cond>` is one of Co0_2, Co0_4, Co0_5, Co0_7, Co0_8, DW0_43, DW0_6, DW0_7, DW0_85, DW1_0. Only Co0_2 was
fetched; the other nine members were not opened. Both zips also hold `__MACOSX/._<name>` members, which are
not HDF5.

**The images** are standardised: each plane read has mean 0 to within 1e-13 and values from about -21 to
+13, not whole numbers. They are a raw as stored.

**`training_labels.h5` is one channel per class.** On the five planes read, each channel holds 0.0 and 1.0
only, and the two add up to 1 at every pixel: channel 0 is 1 on 61.1 % of the pixels and channel 1 on
38.9 %. **Channel 1 is the nanocrystals, channel 0 the film around them**:

| plane | share of channel 1 | image mean where channel 1 is 1 | where channel 0 is 1 |
|---|---|---|---|
| 0 | 43.1 % | -0.54 | +0.41 |
| 64 | 21.1 % | -0.60 | +0.16 |
| 128 | 15.1 % | -0.64 | +0.11 |
| 191 | 56.2 % | -0.40 | +0.52 |
| 255 | 59.0 % | -0.44 | +0.64 |

Nanocrystals are darker than their support film in bright-field TEM, and on planes 64 and 255, looked at as
pictures, the regions where channel 1 is 1 are the dark cuboids with lattice fringes, outline on outline;
channel 0 is the same picture inverted. The share of nonzero pixels does not decide it here: the
nanocrystals cover 15 to 59 % of a patch.

**`Co0_2_segmented_images.h5` is a 0/1 mask of its micrographs.** Every pixel of its five planes is 0.0 or
1.0, 37.8 to 43.5 % of a plane being 1. It lies on `Co0_2_TEM_images.h5` as stored, 1 on the nanocrystals:
on each of the five planes the micrograph is 0.73 to 0.82 darker under 1 than under 0, and that difference
is under 0.03 with the mask flipped in y, flipped in x, transposed, or taken from the next plane. A 700 ×
700 window of plane 0 shows the white regions on the dark nanocrystals.

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  and handed to h5py's file-object driver: only the superblock, the object headers h5py walks and the bytes
  under the requested region are fetched, through `io`'s block cache. The array reports `access: chunk` for
  a chunked dataset and `access: plane` for a contiguous one. A deflated member (or a server without Range)
  raises `NeedsFetch`; the snippet then stages the whole file with `io.fetch` (`access: file`) and opens
  the local path.
- **Axes.** Storage order by rank: 2 → `yx`, 3 → `zyx`, 4 → `czyx`; for a MATLAB variable (a dataset with
  the `MATLAB_class` attribute) 2 → `xy`, 3 → `zxy`, since MATLAB writes its dimensions reversed. Any other
  rank or storage order needs `params.axes`. The array's `axes` and `shape` are those letters sorted into
  `czyx` order, less `c` when `channel` is set, and `read` returns its block in that order.
- **Reads.** The region is turned into one h5py hyperslab in storage order (a backward slice read forward
  and reversed in memory), then transposed. Slices of either direction and any step are read. Nothing
  outside the region is decoded, with one exception that is deliberate: where `channel` is set and the
  channel dimension lies inside the rows of a contiguous dataset (stored after y or x, as in `zyxc`), the
  region is read with all its channels, each row as one run of bytes, and the channel is taken in memory.
  One channel of such a row is every n-th number of it. For the two channels here that is twice the
  bytes of the channel (4 MB for a 512 × 512 plane). A chunked dataset, and one whose channels are whole
  planes (`czyx`, `zcyx`), is asked for the one channel only.
- **dtype.** The dataset's own, nothing cast; with `ids: true` on a float dataset, `int32`.
- **The check under `ids`.** Each block read from a float dataset is tested before it is returned: every
  value must be finite, equal to its rounded self and within int32 (±2147483647). Otherwise the read
  raises. `training_images.h5` bound as a label with `ids: true`, in `harness smoke`:

  ```
  ValueError: dataset 'images' (float64) is no mask of whole numbers: 65536 of 65536 values in the region
  read are not whole numbers that int32 holds (-2147483648..2147483647): -10.956382869725719,
  -7.209186611835357, -4.0844564711102205, -3.935446435437953, -3.856005056338518, -3.832550129058234,
  -3.7849768367743164, -3.6508335751287664 and 64311 more (the region's values run from -10.956382869725719
  to 4.048953490777385). params.ids presents whole numbers stored as floats (0.0, 1.0, 2.0, ...) as
  integers and rounds nothing: a dataset with other values holds intensities or probabilities, which this
  snippet does not turn into a label
  ```

  It lists up to 8 of the different offending values, smallest first (NaN and the infinities among them).
  The check covers what is read, not the file: a dataset is refused at the first read that meets such a
  value.
- **Voxel size**, in nm per spatial axis, from the first of these that the file has: `element_size_um` on
  the dataset (ImageJ HDF5 plugin / ilastik convention, µm); `resolution` on the dataset (nm, as the CREMI
  file format defines it); `element_size_um` on the file root (µm). Each is in storage order, one value per
  spatial dimension (or one per dimension, the channel's dropped). `None` when the file has none of them
  (the files here have none), when the one found has another length or holds a value that is not a
  positive number, or when the binding sets `ignore_voxel_size`.

## Params

- `key` (optional): HDF5 path of the dataset. Left out, the file's one array of numbers is read; a file
  that holds several, or none, raises `params.key is needed … the file holds N arrays of numbers …` and the
  list below. A key that is not a dataset of the file raises the same list, the file's numeric datasets
  with dtype and stored shape. For `Co0_2_segmented_images.h5` bound with `key: "?"`:

  ```
  no dataset '?' in the file; datasets (dtype, stored shape): labels (float64 [5, 4096, 4096])
  ```

  The image is the dataset of the record's shape and dtype; a label is one whose stored shape is its raw's,
  or its raw's with one more dimension that counts classes (then `axes` and `channel`).
- `ids` (optional, bool): `true` on every label array. A float dataset is then presented as int32 and
  checked on every read (above); an integer or boolean dataset is returned as stored either way. `false`,
  or left out, returns the dataset's own dtype, which a raw wants. Anything but `true` or `false` is refused.

  How to choose it. A label is an array the record gives the role `label`; where its dataset is a float
  (the dtype is in the `key` error and in the record), set `ids: true`. Whether its values are whole
  numbers needs no other tool: the `channel` error lists the values of each channel, and for a dataset
  without channels `harness smoke` reads a patch of the first raw's labels, `harness crop` every crop it
  writes, and a dataset of fractions fails there with its values named. A float dataset that fails so is
  not a mask of ids (a probability map, a distance map), and this snippet does not threshold it.
- `channel` (optional, whole number): the index along the dataset's c axis, from 0, of the channel that
  becomes the array. Needed with `ids` wherever the dataset has a c axis; allowed without `ids` to read
  one channel of an image as stored. Refused for a dataset without a c axis, with its axes and stored shape.

  How to choose it. Bind the label with `ids: true`, the right `axes`, and no `channel`. The error counts
  each channel on the central 512 × 512 pixels of 5 planes spread evenly along z (26 MB fetched for
  `training_labels.h5`, in blocks of 1 MiB; the first 16 channels of a dataset with more). In
  `harness smoke`, for `training_labels.h5`:

  ```
  ValueError: params.channel is needed: with params.ids the array is a label, which has no channel axis,
  and dataset 'labels' has one of 2 (axes 'zyxc', stored as [256, 512, 512, 2]; where another dimension is
  the one that counts channels, say so with params.axes). It takes one whole number 0..1, the index along c
  of the channel that becomes the array. The file names no channel; counted on planes z = 0, 64, 128, 191,
  255 of 256 (the central 512 x 512 pixels of each): channel 0: values 0, 1; 61.1 % of its pixels are not
  0; channel 1: values 0, 1; 38.9 % of its pixels are not 0
  ```

  Read it so:
  - two channels of values 0 and 1 whose shares add up to 100 % are a class and its complement, object and
    background. One of them is the label, and the other holds nothing more: bind one.
  - which of the two is the object is not in the file. Take it from the dataset's own description where it
    states the channel order. Otherwise from the pictures: bind one channel and run `harness crop` and
    `harness preview`; with the object channel the outlines enclose the objects, with the background
    channel they enclose what lies between them. Where the objects are sparse by nature (isolated cells,
    particles on a film at low coverage) the smaller share is the object channel, but that is a
    presumption: here the nanocrystals fill up to 59 % of a patch.
  - more than two channels of 0 and 1 are one class each; bind each as a label of its own
    (`segmentation_type: binary`), all with the same url.
  - a channel reported as `more than 8 different values, a to b (intensities or probabilities, or ids of
    many objects)` is no mask of a few classes. With `ids` it is read only if its values are whole numbers.
- `axes` (optional): one `czyx` letter per dataset dimension, in **storage** order, `y` and `x` among them.
  Needed where the default by rank is wrong: a stack of images with a trailing channel dimension is `zyxc`
  (the default for rank 4 is `czyx`, which takes the first dimension for the channels). The stored shape,
  set against the raw's shape, says which dimension is which: the one the raw does not have counts the
  channels. Under a wrong `axes` the `channel` error shows it, counting "the central 512 x 2 pixels" of far
  too many channels. A value that does not fit the dataset's rank is refused with the stored shape.
- `ignore_voxel_size` (optional, bool): `true` reports `voxel_size_nm: None` although the file has
  `element_size_um` or `resolution`, for files whose attribute is known to be wrong.

`ids`, `channel`, `axes` and `ignore_voxel_size` each need their reason in the binding's `reasons`. No param
needs `harness describe`: every choice above rests on the snippet's own errors, on the record and on crops.

## Known limits

- One dataset of one file per array. Files that are parts of one volume are one array each.
- `ids` presents whole numbers, it does not make them: no threshold, no rounding, no argmax over channels. A
  mask stored as probabilities is refused, and a label that is the argmax of several class channels (ids
  1..n in one array) is not built; each channel is a binary label of its own.
- The whole-number check covers the regions read. A float dataset that holds a fraction somewhere no read
  reaches is not refused.
- int32 is the one integer type offered. Ids beyond ±2147483647 stored as floats are refused, not widened.
- `channel` is the binding's claim. The snippet checks that the index exists, not that it is the object
  class; the count in its error is of 5 planes' central windows, not of the dataset.
- With `channel` on a contiguous dataset whose channel dimension is stored after y or x, a read fetches all
  channels of the region (above). That is cheap for a few classes and not for hundreds of channels.
- A deflated zip member is fetched whole: 645 MB for one `<cond>_TEM_images.h5` here, and all ten are
  6.4 GB, more than the 5 GB a job had. The example binds one condition.
- Not carried over from `hdf5-zip-member-krokicki-134`: `planes`, `flip` and `background`. A float mask
  that also needs one of them is not read by either snippet.
- `resolution` is taken as nm on the CREMI definition; a file that uses the name with another unit reads a
  wrong voxel size (set `ignore_voxel_size`). No other voxel-size convention is read.
- Soft or external links to other files and virtual datasets are not resolved beyond what h5py does by
  default. A file that h5py cannot open (not HDF5, or cut short) is reported with its url.
- The MATLAB default is for arrays as MATLAB holds them, rows first; it was run on synthetic files only.

## Example

`examples/zenodo-14927582-cobalt-oxide-nanocrystal-hrtem.yaml`: `training_images.h5` with channel 1 of
`training_labels.h5` as its label, and `Co0_2_TEM_images.h5` with `Co0_2_segmented_images.h5` as its label.
It is the issue's draft with this snippet on every array, `channel: 1` and `ids: true` added.

- `harness smoke`, from a cache without the zip members: ok, raws `zyx` `[256, 512, 512]` and
  `[5, 4096, 4096]` float64, labels the same shapes int32, no error, 648 803 748 bytes fetched, 5 min 46 s
  (645 MB of it `Co0_2_TEM_images.h5`, fetched whole). Two warnings, which are the point of `ids`:
  `label 0: dtype int32 is not the record's ['float64', 'unknown']` and the same for label 1.
- `harness crop --n 8 --seed 1078`: 8 crops, all of `Co0_2_TEM_images.h5` (planes 0 to 4), no rejection,
  no error. So that the training pair is cropped as well, the same binding cut down to it, `--n 4`: 4 crops
  of planes 21 and 34, no error. `harness verify` found each crop's files in order and one
  fault, `crop.json has no licence`: the Record block of the issue, which is all this test had of the
  record, carries no `license`. In the `harness preview` overlays looked at (one of each pair) the outlines
  run round the dark nanocrystals.
- `harness describe --binding`: label 0 on planes 25, 76, 128, 179, 230: one id (1), `fraction_nonzero`
  0.07 to 0.50, in 3 to 21 components a plane; label 1 on its five planes (the central 1024 × 1024): one id
  (1), `fraction_nonzero` 0.35 to 0.44, in 83 to 114 components. A binary mask of many particles, as bound.
  Raw 0 plane 128: min -11.1, p1 -2.38, p50 0.006, p99 2.34, max 5.16; raw 1 plane 2: min -4.36, p1 -2.29,
  p50 0.001, p99 2.63, max 6.11. `voxel_size_nm` null for all four.
- Synthetic files through the harness's loader (plain file and fetched-whole path; contiguous and gzip
  chunked datasets; float64, float32, big-endian float32, uint16; `zyxc`, `czyx`, `zcyx`, `yxc`, a MATLAB
  variable): every region kind (single plane, windows, steps, backward slices, an index in y or x, empty)
  equalled numpy's on the written array, with `channel`, with `ids`, with both and with neither; refused,
  each with the message its case calls for: fractions, NaN and infinities, a value beyond int32, a missing
  or unfitting `channel`, `channel` without a c axis, an unfitting `axes`, an unknown `key`, a file that
  is not HDF5, two urls. The two refusals quoted above are from the real files, in `harness smoke`.
- Not run through the harness: channel 0 of `training_labels.h5` as a label (read directly through the
  snippet on the five planes of the table), and the nine other conditions' members.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
