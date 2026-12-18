# hdf5-patch-class-vector-i740

Reads the **per-patch class vector** of an HDF5 file and presents it as a label on the grid of the file's
stack of image patches: plane `k` of the label is filled with the class number of patch `k`. A MATLAB v7.3
MAT-file is an HDF5 file and is read the same way, each variable a dataset. One URL per array: a zip member
(`<zip url>::<member>`) or a plain URL (https, public `s3://`).

It is for a labelled patch set stored as two datasets of one file:

| dataset | what it is | read by |
|---|---|---|
| a rank 3 array, one patch per plane (`allData`, uint16, stored `[21777, 97, 97]`) | the images | `hdf5-zip-member-krokicki-134`, `key: allData` |
| one number per patch (`allTraining`, float64, stored `[21777, 1]`) | the annotation: a class per patch | this snippet |

A generic HDF5 reader returns the second as a float64 `yx [1, 21777]` image, which is no label (`label 0:
dtype float64 is not an integer type; label 0 yx [1, 21777] does not match raw 0 zyx [21777, 97, 97]`). This
snippet returns `zyx [21777, 97, 97]` `uint8`, the shape the patches have, so the two pair; a class is painted
over the whole of its patch, as `jpeg-tile-class-csv-i290` paints a tile's class over its tile. The patches
themselves are not read by this snippet, only their shape.

## What it reads

- **Access.** A stored member or a plain file on a server with Range is opened with `io.open` and h5py's
  file-object driver; a deflated member (or a server without Range) raises `NeedsFetch` and the file is staged
  whole with `io.fetch`. The array reports `access: file` when the file was fetched whole and `chunk`
  otherwise (a box costs nothing, see next point).
- **When.** The vector is read once, in `open_array`: it is the annotation the array's dtype and its check
  against `values` come from, 174 kB of floats for 21,777 patches. The patch stack is only asked for its
  shape. The file is closed before `open_array` returns, and `read` touches no file: it indexes the vector
  with the region's z and repeats each number over the y and x the region asks for. Any int, slice, step and
  direction is read; an index outside the array raises `IndexError`.
- **Shape.** `zyx`: z is the patch, in the file's order; y and x are the patch's height and width as
  `hdf5-zip-member-krokicki-134` presents the stack: its first stored dimension is the patch, the other two
  are y, x, or x, y for a MATLAB variable (a dataset with the `MATLAB_class` attribute), whose dimensions are
  stored reversed.
- **dtype.** The stored numbers (floats in a MATLAB file, any numeric type otherwise) are cast to the smallest
  of `uint8`, `uint16`, `uint32` that holds the largest. A number that is not whole, is negative, NaN or
  infinite, or exceeds 2^32 - 1 is refused with the list of what the file holds: such a dataset is not a class
  vector.
- **Values.** Returned as stored: class `n` is id `n`. Nothing is renumbered, and nothing is made background;
  a stored 0, if a file has it, is "no class" to the harness.
- **Voxel size.** `None`: a class vector has none (and a MATLAB variable carries none for the patches either).

## Params

All three are needed; each is chosen from this snippet's own error, with no other tool.

- `key`: the dataset with one number per patch. Left out, or not a dataset of the file, the error lists the
  file's numeric datasets with dtype and stored shape (MATLAB's `#refs#` group left out):

  ```
  params.key is needed, the HDF5 path of a dataset (got None); datasets (dtype, stored shape): allData (uint16
  [21777, 97, 97]), allTraining (float64 [21777, 1]). params.key is the one with one number per patch,
  params.patches the rank 3 stack of patches it annotates
  ```

  The vector is the one stored as `[N, 1]`, `[1, N]` or `[N]`. A dataset of another shape is refused (`not a
  vector with one number per patch`).
- `patches`: the stack the vector annotates, i.e. the `key` the paired raw is bound with. The same list is
  raised without it. It must be rank 3 with `N` as its first stored dimension; otherwise the error gives both
  stored shapes (`params.patches 'x' is stored as [50, 4, 4], and params.key 'allTraining' holds 51 numbers …`).
- `values`: the class numbers the vector holds, each once, e.g. `[1, 2, 3, 4, 5, 6, 7, 8, 9]`. The file has
  no class names, so a class list always comes from somewhere else (a paper, a README), and this param is where
  the binding states which numbers that list stands on. It must be exactly the file's. Left out:

  ```
  params.values is needed, the class numbers that dataset 'allTraining' holds, each once, as a list of whole
  numbers (got None). The dataset holds 9 distinct numbers, each with the patches that have it: 1 (x8928),
  2 (x268), 3 (x1158), 4 (x2076), 5 (x2234), 6 (x102), 7 (x1023), 8 (x184), 9 (x5804). Name exactly these,
  [1, 2, 3, 4, 5, 6, 7, 8, 9], with the source of what each number means in the binding's reasons: the file
  names no class
  ```

  A list that differs is refused with the same counts and both differences (`in the file and not named: [9];
  named and on no patch: [12]`), so a class list of ten names over a file of nine numbers, or the reverse, is
  found when the array is opened. Copy the list and the counts into `reasons`, with the source of the names.

## spineDetectionDataset_25June2022.mat (Zenodo 6985022)

`SpineDetectionLabeledData.zip` (319,118,964 bytes) holds one member,
`SpineDetectionLabeledData/spineDetectionDataset_25June2022.mat` (319,529,073 bytes, deflated, so it is
fetched whole: 319,470,003 bytes over the network, about a minute here). Its first bytes: `MATLAB 7.3 MAT-file,
Platform: MACI64, Created on: Sat Jun 25 11:23:04 2022 HDF5 schema 1.00`, in a 512 byte userblock before the
HDF5 superblock. The record's "MATLAB 7 … not HDF5-based" is that header misread.

- `allData`: uint16, stored `[21777, 97, 97]`, gzip chunks of `(3, 97, 97)`, `MATLAB_class` uint16.
- `allTraining`: float64, stored `[21777, 1]`, gzip chunks of `(7259, 1)`, `MATLAB_class` double.

**What `allTraining` holds** (every number counted): nine whole numbers and nothing else, 21,777 in all.

| number | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|
| patches | 8928 | 268 | 1158 | 2076 | 2234 | 102 | 1023 | 184 | 5804 |

The patches are not sorted by class: the first 265 are class 5 and the number changes 8389 times along the
vector.

**What the numbers mean is not confirmed by the file.** The record lists nine classes with ids 1 to 9 (spine
head, multiple spines, spine-dendrite edge, dendrite edge, dendrite, spine neck, spine head side, axon/bouton,
noise) and says they are from the paper (Argunşah et al., Sci Rep 12, 12405, 2022), which counts 26,705
patches where this file holds 21,777. The file carries no names, no class order and nothing else to tie its
number `n` to the record's class `n`; the Zenodo description names none either, and the paper's host was not
reachable from this job. What could be measured: on up to 300 patches per number, the mean of the central
17 × 17 pixels over the mean of the outer 8 rows is 2.6, 2.8, 3.6, 2.7, 4.0, 2.1, 1.5, 2.6 and 1.1 for 1 to 9.
Number 9 has nothing at its centre, which fits "noise"; twelve patches of each number, looked at, did not settle
the other eight. Until someone reads the mapping from the paper or the authors' code (the trained network
`net_9Class_22062022.mat` of the same record may carry its class names), the ids are the file's numbers and
the names are the record's claim.

## Known limits

- The label says what class a patch is, not where the feature is in it: every pixel of a plane has the same
  id. `harness describe --binding` therefore measures `fraction_nonzero` 1.0 and one id in one component on
  every plane, and the `labelled` filter of a stage passes every patch.
- The pairing of number `k` with plane `k` is the file's order of the two datasets. The snippet checks that
  there are as many numbers as planes, nothing more.
- The patch axis is the first stored dimension of the stack, as `hdf5-zip-member-krokicki-134` reads it by
  default (MATLAB's last dimension). A stack bound there with an `axes` override that puts the patch elsewhere
  is not followed.
- `values` checks numbers, not meanings: a binding whose class list is in another order than the file's
  numbering passes.
- One vector per array. A file whose annotation is a one-hot matrix, a table of names or a cell array is not
  read (text and references are refused with the list of numeric datasets).
- A MATLAB file older than v7.3 is not HDF5 and is refused with its url.
- The vector is read whole at open; one of more than 2^26 numbers is refused.

## Example

`examples/zenodo-6985022-spines-dendritic-feature-labels.yaml`: `allData` as raw 0 through
`hdf5-zip-member-krokicki-134`, `allTraining` as its semantic label through this snippet. With
`MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[21777, 97, 97]`, label `[21777, 97, 97]`; one warning, `label 0: dtype uint8 is
  not the record's ['unknown']` (the record had not read the label); 319,470,003 bytes fetched from an empty
  cache.
- `harness describe --binding`, 5 planes (z 2177, 6533, 10888, 15243, 19599): `fraction_nonzero` 1.0 and one
  id on each, ids 5, 3, 9, 1, 1, which are `allTraining[z]`; label `uint8`, `access: file`, `voxel_size_nm`
  null.
- `harness crop --n 4 --seed 1`: 4 crops (planes 1449, 12464, 1150, 16598; a 97 × 97 raw is cropped whole),
  no rejection. Each label PNG holds one value, 1, 9, 4 and 1, equal to `allTraining` at its plane as h5py
  reads it, and each raw PNG is `allData` at that plane, transposed. `harness verify` found one fault per
  crop, `crop.json has no licence`: the record block of the issue, all this test had of the record, carries
  no `license`.
- The draft binding of the issue also lists three unlabelled time-series stacks (zips 2, 3 and 4, read by
  `tiff-zip-member-i566`). Smoke passed with them too (`[31, 1024, 1024]`, `[60, 1024, 1024]`,
  `[29, 1024, 1024]`; 69,731,657 bytes more). They are left out of the example because crops are drawn in
  proportion to a raw's crop positions, 21,777 for the patches against 71 million for the three stacks: with
  them all 4 test crops fell on `3.zip` and none showed the label.
- On synthetic files (MATLAB and plain HDF5, vectors stored `[N, 1]`, `[1, N]` and `[N]`): 240 regions
  (ints, slices, steps, backward slices, numpy ints) equal to the reference array; uint8, uint16 and uint32 by
  the largest class; every refusal above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
