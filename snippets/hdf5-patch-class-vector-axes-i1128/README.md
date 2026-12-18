# hdf5-patch-class-vector-axes-i1128

Reads the **per-patch class vector** of an HDF5 file and presents it as a label on the grid of the file's
stack of image patches, whatever the rank of that stack: plane `k` of the label is filled with the class of
patch `k`. A MATLAB v7.3 MAT-file is an HDF5 file and is read the same way. One URL per array: a plain URL
(https, public `s3://`) or a zip member (`<zip url>::<member>`).

It is for a labelled patch set stored as two datasets of one file:

| dataset | what it is | read by |
|---|---|---|
| the patches, with or without a channel dimension (`X`, float32, stored `[204000, 64, 64, 3]`) | the images | `hdf5-zip-member-krokicki-134`, `key: X`, `axes: zyxc` |
| one number per patch (`Y`, float32, stored `[204000]`) | the annotation: a class per patch | this snippet |

`hdf5-patch-class-vector-i740` does this for a rank 3 stack whose first stored dimension is the patch, and
returns the stored numbers as ids. Two things are different here:

- **The stack may have a channel dimension, anywhere.** `axes` is the storage order of the stack, the same
  string the paired raw is bound with: `z` is the patch, `y` and `x` a patch's rows and columns, `c` the
  channel. The label is `zyx`, the channel left out, so it pairs with the raw's `czyx` (`[3, 204000, 64, 64]`
  against `[204000, 64, 64]`).
- **A class the file numbers 0 keeps an id.** 0 is "no class" to the harness. `classes` lists the stored
  numbers in class id order and a plane holds the 1-based position of its patch's number in that list: with
  `[0, 1, …, 10]` stored 0 is id 1 and stored 10 is id 11. For a file numbered from 1, `[1, 2, 3]` leaves the
  numbers as they are.

## What it reads

- **Access.** A plain file on a server with Range, or a stored member, is opened with `io.open` and h5py's
  file-object driver; a deflated member (or a server without Range) raises `NeedsFetch` and the file is staged
  whole with `io.fetch`. The array reports `access: file` when the file was fetched whole and `chunk`
  otherwise (a box costs nothing, see next point).
- **When.** The vector is read once, in `open_array`: the array's dtype and the check against `classes` come
  from it, 816 kB of floats for 204,000 patches. The stack is asked for its stored shape only; none of its
  pixels are read. The file is closed before `open_array` returns, and `read` touches no file: it indexes the
  ids with the region's z and repeats each over the y and x the region asks for. Any int, slice, step and
  direction is read; an index outside the array raises `IndexError`.
- **Shape.** `zyx` `[patches, height, width]`: z is the patch, in the file's order; height and width are the
  stack's dimensions that `axes` names y and x. That is what `hdf5-zip-member-krokicki-134` presents for the
  same `axes`, less the channel.
- **dtype.** The stored numbers (floats here, any numeric type otherwise) must be whole; the ids are in the
  smallest of `uint8`, `uint16`, `uint32` that holds the number of classes. A vector with a number that is not
  whole, NaN or infinite is refused with the list of what it holds: it is not a class vector.
- **Values.** Id `i` is the class whose stored number is `classes[i - 1]`. No plane is 0: every patch of the
  file has a number and every number is a class.
- **Voxel size.** `None`: a class vector has none.

## Params

All are chosen from this snippet's own errors, with no other tool. `key`, `patches` and `classes` are always
needed, `axes` unless the stack is rank 3.

- `key`: the dataset with one number per patch. Left out, or not a dataset of the file, the error lists the
  file's numeric datasets with dtype and stored shape (MATLAB's `#refs#` group left out; a MATLAB variable is
  marked):

  ```
  params.key is needed, the HDF5 path of a dataset (got None); datasets (dtype, stored shape): X (float32
  [204000, 64, 64, 3]), Y (float32 [204000]). params.key is the one with one number per patch, params.patches
  the stack of patches it annotates
  ```

  The vector is the one stored as `[N]`, `[N, 1]` or `[1, N]`; a dataset of another shape is refused (`not a
  vector with one number per patch`).
- `patches`: the stack the vector annotates, i.e. the `key` the paired raw is bound with. The same list is
  raised without it.
- `axes`: one letter of `czyx` per stored dimension of the stack, in storage order: **copy it from the paired
  raw's `axes`**. z, y and x must be among them, and the dimension named z must be as long as the vector. A
  rank 3 stack defaults as `hdf5-zip-member-krokicki-134` does (`zyx`; `zxy` for a MATLAB variable, whose
  dimensions are stored reversed). For any other rank it is needed, and the error says where z goes:

  ```
  params.axes is needed: params.patches 'X' is stored as [204000, 64, 64, 3], rank 4, and only a rank 3 stack
  has a default order ('zyx', 'zxy' for a MATLAB variable). Give one letter of 'czyx' per stored dimension, the
  order the paired raw is bound with (its `axes`): z the patch, y and x a patch's rows and columns, c the
  channel, e.g. 'zyxc' for [patches, height, width, channels]. params.key 'Y' holds 204000 numbers, and
  dimension 0 of the stack (counted from 0) is that long, so z goes there; datasets (dtype, stored shape): …
  ```

  An order whose z is not as long as the vector is refused the same way (`params.axes 'czyx' puts z, the patch,
  on dimension 1 of params.patches 'X', stored as [204000, 64, 64, 3]: that is 64 planes. …`). Which of two
  equal dimensions is y and which x is not something the file says (the tiles here are square); the label
  has one value per plane, so it is the same either way, and the choice is the raw's.
- `classes`: the numbers the vector holds, each once, in class id order. It must be exactly the file's. Left
  out:

  ```
  params.classes is needed, the numbers that dataset 'Y' holds, each once, in class id order, as a list of
  whole numbers (got None): a plane holds the 1-based position of its patch's number in the list. The dataset
  holds 11 distinct numbers, each with the patches that have it: 0 (x36000), 1 (x12000), 2 (x12000), 3 (x12000),
  4 (x12000), 5 (x36000), 6 (x36000), 7 (x12000), 8 (x12000), 9 (x12000), 10 (x12000). Name exactly these, [0, 1,
  2, 3, 4, 5, 6, 7, 8, 9, 10] in the file's order (stored 0 is then id 1), with the source of what each number
  means in the binding's reasons: the file names no class. The file numbers a class 0 and 0 is 'no class' to
  the harness, which is why ids are positions in this list, from 1: stored 0 is not id 0
  ```

  A list that differs is refused with the same counts and both differences (`in the file and not named: [0];
  named and on no patch: [11]`). The file has no class names, so a class list always comes from somewhere else
  (a paper, a README), and this param is where the binding states which stored number each of its classes is:
  the class list of the label is `classes` read from left to right, ids 1, 2, 3 … Copy the list and the counts
  into `reasons`, with the source of the names, or say that there is none.

## outoffocus2017_patches5Classification.h5 (Zenodo 1134848)

One file of 10,027,826,144 bytes, read by range. Two datasets, both contiguous, uncompressed, without
attributes:

- `X`: float32, stored `[204000, 64, 64, 3]`, at byte 2,144 (10,027,008,000 bytes).
- `Y`: float32, stored `[204000]`, at byte 10,027,010,144 (816,000 bytes, the end of the file).

**What `Y` holds** (every number counted): eleven whole numbers and nothing else, 204,000 in all.

| stored number | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| tiles | 36000 | 12000 | 12000 | 12000 | 12000 | 36000 | 36000 | 12000 | 12000 | 12000 | 12000 |
| id with `classes: [0, …, 10]` | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 |

The tiles are not sorted by class: the number changes 172,379 times along the vector and no run is longer than
9 tiles. They are not evenly mixed either: 1 and 7 stop near tile 102,900, 8 at 112,703, 2 at 138,566, 4 and 10
near 156,000, 3 and 9 near 177,000, and only 0, 5 and 6 reach the end, so the last 26,885 tiles hold those
three alone.

**0 is a class.** 36,000 tiles have it, as many as 5 and as 6, and it is mixed with the others from tile 18
on. Returned as stored it would be "no class" on 17.6 % of the tiles; hence `classes`.

**What the numbers mean is not confirmed by the file.** The file and the Zenodo record name no class; the
record on mia-buffers says the paper (Senaras et al., PLoS ONE 2018) has 8 focus offsets, an in-focus plane and
a binary in-focus/blurry label, which does not account for eleven numbers. The paper and the authors'
repository (cialab/DeepFocus) could not be reached from this job. What could be measured, on 2,400 tiles (8
runs of 300 consecutive tiles in the first 100,000, read through `hdf5-zip-member-krokicki-134`): the mean
absolute Laplacian of a tile's grey image, a measure of how sharp it is, per stored number.

| stored number | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| tiles measured | 257 | 280 | 191 | 125 | 165 | 290 | 277 | 308 | 256 | 109 | 142 |
| mean abs Laplacian | 0.0327 | 0.0218 | 0.0208 | 0.0120 | 0.0137 | 0.0344 | 0.0293 | 0.0177 | 0.0141 | 0.0105 | 0.0090 |
| the same over the tile's std | 0.294 | 0.226 | 0.220 | 0.151 | 0.179 | 0.306 | 0.267 | 0.186 | 0.161 | 0.134 | 0.113 |

The three numbers with 36,000 tiles each, 0, 5 and 6, are the sharpest, and every number with 12,000 tiles is
blurrier than each of them. That fits 0, 5 and 6 being in focus (or nearly) and the other eight being the
out-of-focus offsets, 108,000 tiles against 96,000, but it is a measurement on 1 % of the tiles, not a
statement of the file. Among the eight, sharpness does not follow the number (1 and 2 are the sharpest, 9 and 10
the blurriest, 3 is blurrier than 4), so which offset each stands for cannot be read off here. Until someone
reads the mapping from the paper or the authors' code, the ids are the file's numbers plus one and nothing more.

## Known limits

- The label says what class a patch is, not where anything is in it: every pixel of a plane has the same id.
  `harness describe --binding` therefore measures `fraction_nonzero` 1.0 and one id in one component on every
  plane, and the `labelled` filter of a stage passes every patch.
- Every stored number is a class. A file whose vector uses a number for "not annotated" has no way to say so
  here: it would need a snippet that presents that number as 0.
- `classes` must be exactly the file's numbers; a class of the binding's list that no patch has cannot be
  given an id.
- `classes` checks numbers, not meanings: a binding that lists the numbers in another order than its class
  names passes.
- The pairing of number `k` with plane `k` is the file's order of the two datasets. The snippet checks that
  the vector is as long as the stack's z, nothing more.
- `axes` must be the paired raw's. The snippet cannot see that binding; an `axes` that names another
  dimension of equal length z, or swaps two equal sides, is not noticed (the label is the same for swapped
  sides).
- The paired raw's `flip` or `planes` (params of `hdf5-zip-member-krokicki-134`) are not followed: a raw bound
  with a reversed or cut z does not pair plane for plane with this label.
- One vector per array. An annotation stored as a one-hot matrix, a table of names or a cell array is not read
  (text and references are refused with the list of numeric datasets).
- A MATLAB file older than v7.3 is not HDF5 and is refused with its url. MATLAB files were tested on synthetic
  files only (a rank 3 variable, default `zxy`).
- The vector is read whole at open; one of more than 2^26 numbers is refused.

## Example

`examples/zenodo-1134848-deepfocus-wsi-focus-patches.yaml`: `X` as raw 0 through
`hdf5-zip-member-krokicki-134` with `axes: zyxc`, `Y` as its semantic label through this snippet. With
`MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[3, 204000, 64, 64]`, label `[204000, 64, 64]`; one warning, `label 0: dtype uint8
  is not the record's ['float32']` (the record describes `Y` as stored); 2,391,008 bytes fetched from an empty
  cache, 10 s.
- `harness describe --binding`, 5 planes (z 20400, 61200, 102000, 142800, 183600): `fraction_nonzero` 1.0 and
  one id on each, ids 3, 6, 7, 6, 7, which are `Y[z] + 1`; label `uint8`, `access: chunk`, `voxel_size_nm`
  null.
- `harness crop --n 4 --seed 1`: 4 crops (planes 178346, 135187, 102670, 195341; a 64 × 64 raw is cropped
  whole, one channel per crop), no content rejection. Each label PNG holds one value, 7, 1, 5 and 7, equal to
  `Y[z] + 1` as h5py reads `Y` (6, 0, 4, 6): the crop of plane 135187 is a tile the file numbers 0 and its
  label is 1, not empty. Each raw PNG is `X[z, :, :, c]` (correlation 1.0; with the tile transposed -0.04 to
  0.62). `harness verify` found one fault per crop, `crop.json has no licence`: the record block of the issue,
  all this test had of the record, carries no `license`.
- The whole label against the file: `read({"y": 0, "x": 0})` over all 204,000 planes equals `Y + 1`.
- Every refusal quoted under Params is the snippet's answer on this file, through `harness smoke`.
- On synthetic files (plain HDF5 and MATLAB; stacks stored `zyxc`, `czyx`, `zcyx`, `zxyc`, `yxcz`, `zyx`,
  `yxz`; vectors stored `[N]`, `[N, 1]` and `[1, N]`; opened by range and fetched whole): 4,032 regions (ints,
  negative ints, numpy ints, slices, steps, backward and empty slices) equal to the reference array; ids by
  the order of `classes`, negative stored numbers included; uint8, uint16 and uint32 by the number of classes;
  every refusal above, and a vector of fractions or with a NaN.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
