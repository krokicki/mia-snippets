# hdf5-sample-axis-i847

Reads **one sample** of an HDF5 dataset that stacks independent volumes along a **sample axis**, and presents
it as the volume it is. One URL per array: a plain URL (https, public `s3://`) or a zip member
(`<zip url>::<member>`).

It is for a training set written as one dataset per kind of array, every sample stacked along the first stored
dimension:

| dataset of `data_d4.h5` (Zenodo 19929571) | stored | one array of this snippet |
|---|---|---|
| `lr_cube` | float32 `[4490, 5, 256, 256]` | `key: lr_cube, index: 17` → `zyx [5, 256, 256]`, cube 17 |
| `hr_denoise_cube` | float32 `[4490, 20, 256, 256]` | `key: hr_denoise_cube, index: 17` → `zyx [20, 256, 256]` |

The first stored dimension counts 4490 cubes cut from many places of the specimen. It is none of c, z, y, x: a
reader that names dimensions with those letters only (`hdf5-zip-member-krokicki-134`, rank 4 → `czyx`) opens
`lr_cube` as one volume of 4490 channels, and joining the cubes along z would put the last plane of one cube
next to the first of another as if they were neighbours. Here the sample axis is chosen with `index` and is not
an axis of the array.

**One sample per array, and no run of samples.** An `Array` has the letters `czyx` and nothing else, so several
cubes in one array would have to be channels or one long z, which is what this snippet exists to avoid. A
binding that wants several samples binds the dataset once per sample (same url and `key`, another `index`);
the harness draws crops across the entries. Entries of one file cost no bytes twice within a job: every block
comes through `io`'s cache.

## What it reads

- **Access.** `io.open` with h5py's file-object driver: range requests, in `io`'s 1 MiB blocks. A deflated zip
  member (or a server without Range) raises `NeedsFetch` and is staged whole with `io.fetch`; the array then
  reports `access: file`. Otherwise `chunk` for a chunked dataset and `plane` for an unchunked one.
- **Never walks the file.** `key` is followed one path component at a time. No `visititems`, and no
  `H5Oget_info` (h5py's `get(..., getclass=True)`): on a chunked dataset that call measures the chunk index,
  which for `dino_lr_cube` of this file was more than 380 MiB of scattered 1 MiB blocks before it was stopped.
  When `key` is missing or wrong, the error lists the member names of the one group reached (link names, read
  from the group alone) and opens the first 12 members for their dtype and stored shape; nothing below that
  group is visited.
- **When.** `open_array` reads the superblock, the groups on the path and the dataset's header: 2 MiB (two
  blocks) for this file, whichever dataset and index. No chunk is read before `read`.
- **`read`** hands h5py the hyperslab of the region at the sample: only the chunks under it are fetched and
  inflated. Ints, slices, steps and backward slices are read as numpy would; an index outside the array raises
  `IndexError`, an axis the array does not have `KeyError`.
- **Shape and axes.** The dataset without its sample axis, in `czyx` order whatever order the file stores.
  Default storage order by rank: `nyx` (a `yx` image per sample), `nzyx` (`zyx`), `nczyx` (`czyx`); `axes` names
  another.
- **dtype.** The stored type, in native byte order. Text, references and compounds are refused.
- **Voxel size.** From the first of: `element_size_um` on the dataset (µm), `resolution` on the dataset (nm, the
  CREMI convention), `element_size_um` on the file's root; one value per spatial dimension or one per stored
  dimension, in storage order. `None` when the file has none of them (this file has no attribute at all) or
  the one found does not fit. That part is tested on synthetic files only.

## Params

Each is chosen from this snippet's own errors; no other tool is needed.

- `key`: the dataset. Left out:

  ```
  params.key is needed, the HDF5 path of the dataset to read (got None); the file's root holds 4 members (a
  dataset with its dtype and stored shape): dino_lr_cube (float32 [4490, 5, 256, 1024]), hr_denoise_cube
  (float32 [4490, 20, 256, 256]), lr_cube (float32 [4490, 5, 256, 256]), vae_hr_cube (float32 [4490, 20, 8, 32,
  32]). A group's members are listed by naming the group as key
  ```

  A member that is not there gets the same list for the last group reached (`params.key 'train/raw': there is
  no member 'raw'; group 'train' holds 3 members ...`), and a key that ends at a group lists that group. This
  cost 0 bytes beyond the 2 MiB of an open here.
- `index`: the sample, from 0. Left out, or outside the dataset:

  ```
  params.index 4490 is outside the dataset; dataset 'lr_cube' is stored as [4490, 5, 256, 256] (axes 'nzyx',
  float32, in chunks of [281, 1, 16, 16]): 4490 samples along stored dimension 0, each zyx [5, 256, 256]. index
  takes a whole number 0..4489
  ```

  Arrays that belong together (an input and its target) get the same `index`. The chunk shape in the error
  says what an index costs, see below.
- `axes`: only when the file stores another order than `nyx` / `nzyx` / `nczyx`: one letter per stored
  dimension, `n` for the sample axis and letters of `czyx` for the rest, e.g. `ncyx` for
  `[samples, channels, y, x]` or `zyxn` for a sample axis stored last. The file does not say which dimension
  is which, so the choice comes from the record (cube size, number of cubes) and the stored shape in the
  errors above; it needs a reason in the binding.

## data_d4.h5 (Zenodo 19929571)

One file, 45,119,819,394 bytes, plain HDF5 (no userblock), served by zenodo.org with range requests. Four
datasets in the root, all float32, gzip 6 with shuffle, no attributes anywhere, so no voxel size:

| dataset | stored shape | chunks | read as |
|---|---|---|---|
| `lr_cube` | `[4490, 5, 256, 256]` | `(281, 1, 16, 16)` | `zyx [5, 256, 256]` per index |
| `hr_denoise_cube` | `[4490, 20, 256, 256]` | `(141, 2, 16, 16)` | `zyx [20, 256, 256]` per index |
| `dino_lr_cube` | `[4490, 5, 256, 1024]` | `(141, 1, 8, 64)` | not an image, see below |
| `vae_hr_cube` | `[4490, 20, 8, 32, 32]` | `(562, 3, 1, 4, 8)` | not an image, see below |

- **`lr_cube` and `hr_denoise_cube` are the pair** the record describes: the low-quality input and its
  denoised high-quality target, 4490 cubes each. They share y and x (256 × 256) and not z: 5 planes against 20.
  They are both raws; a binding cannot pair them as raw and label (not the same grid, and not a segmentation).
  What was measured about the pairing by index is under Example.
- **`dino_lr_cube` and `vae_hr_cube` are not bound.** Their names and shapes (256 × 1024 per plane of an `lr`
  cube; 8 × 32 × 32 per plane of an `hr` cube) read as precomputed network features (DINO tokens, VAE latents)
  of the two cubes, not as micrographs. That is an inference from names and shapes: no pixel of them was read.
  The snippet opens them if asked (`vae_hr_cube` needs `axes: nzcyx`).
- **Values.** The four planes read (plane 0 of cubes 0 and 4489 of both datasets) are finite, with minimum 0
  and maximum 1 exactly and means of 0.38 to 0.42, and so are the four planes of the test crops: the
  intensities are stored scaled to [0, 1] (per plane or per cube; which was not measured), not as detector
  counts.
- **What a read costs.** The file was chunked for none of its samples: a chunk of `lr_cube` holds a 16 × 16
  tile of one plane of **281 consecutive cubes** (288 kB of floats before gzip). A 256 × 256 plane of one cube
  is therefore 256 chunks. Fetched from an empty cache, in `io`'s 1 MiB blocks, chunk index included:

  | plane 0 of | bytes |
  |---|---|
  | `lr_cube` cube 0 | 60,817,408 |
  | `lr_cube` cube 4489 | 60,817,408 |
  | `hr_denoise_cube` cube 0 | 58,720,256 |
  | `hr_denoise_cube` cube 4489 | 111,149,056 |

  The format makes this, not the reader: the hyperslab is as small as the region (one 16 × 16 tile of cube
  281 cost 3 MiB, its chunk and the index blocks that lead to it). What follows from it:
  - cubes 0..280 of `lr_cube` lie in the same chunks (then 281..561, and so on; 0..140, 141..281, ... of
    `hr_denoise_cube`), so further samples of a run cost no bytes at the planes already read: plane 0 of cube
    280 after plane 0 of cube 0 fetched nothing;
  - a chunk of `hr_denoise_cube` holds two planes, so planes 2k and 2k+1 of a cube cost the same bytes
    (planes 0..1 of a cube as one box fetched nothing after plane 0);
  - a whole `lr` cube is 5 planes of chunks, a whole `hr` cube 10 layers of them;
  - zenodo.org answered about half of the range requests with 429 during these tests; `io` waits and asks
    again, and 10 to 30 MiB a minute got through.

## Known limits

- One sample per array (see above). All 4490 cubes of both datasets are 8980 binding entries; `open_array`
  costs each of them only cached blocks, but nothing here makes a run of samples one array.
- Which stored dimension is the sample axis is the binding's statement (the default is the first). A dataset
  stored `[samples, channels, y, x]` has the same rank as `[samples, z, y, x]` and is read as `zyx` unless
  `axes: ncyx` says otherwise.
- A dataset without a sample axis is not for this snippet (`hdf5-zip-member-krokicki-134` reads those), and a
  rank 3 stack of 2D patches that should stay one `zyx` array is read by that snippet too.
- MATLAB v7.3 variables (dimensions stored reversed) get no special default: name the order with `axes`.
- The listing in a key error describes 12 members and names 40; a larger group is cut, with its count and last
  name. It is one level: to see inside a group, name it as `key`.
- h5py's chunk cache is left at its default (1 MiB a dataset), so reading the same chunks through a second
  array inflates them again; the bytes come from `io`'s cache.

## Example

`examples/zenodo-19929571-microdiffuse3d-srs-3dsr-train.yaml`: cubes 0 and 4489 (the first and the last) of
`lr_cube` and of `hr_denoise_cube`, four raws, no labels. With `MIA_HARNESS_JOB_BYTES=5000000000
MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok, no errors; raws `[5, 256, 256]`, `[5, 256, 256]`, `[20, 256, 256]`, `[20, 256, 256]`;
  four warnings, `raw N: record has no dtype for role 'raw'` (the record lists no arrays); 62,914,560 bytes
  fetched from an empty cache in 1 min 42 s (4 min on an earlier run): 2 MiB to open the four arrays and
  60,817,408 bytes for the one patch smoke reads, plane 0 of raw 0.
- Read through the loader and `io` (not through smoke, which reads a patch of the first raw only): plane 0 of
  each of the four arrays, `float32 [256, 256]`, equal to h5py's `f[key][index, 0]` on the same file; boxes,
  a backward stepped slice and a box over planes 0..1 (`hr_denoise_cube`) and 0..2 (`lr_cube`) equal to the
  same indexing of the dataset. 299,892,736 bytes in 17 min for all of it.
- **Same index, same place.** Correlation of plane 0 of `lr_cube[i]` with plane 0 (plane 1) of
  `hr_denoise_cube[j]`:

  | | `hr[0]` | `hr[4489]` |
  |---|---|---|
  | `lr[0]` | 0.548 (0.571) | 0.017 (0.022) |
  | `lr[4489]` | 0.063 (0.088) | 0.608 (0.649) |

  So sample `i` of one dataset is the low-quality view of sample `i` of the other, for the two cubes tested.
  Which planes of the 20 a plane of the 5 corresponds to was not measured.
- `harness crop --n 4 --seed 1`: 4 crops, none rejected (raw 2 plane 1, raw 3 plane 9, raw 0 planes 1 and 4,
  each the whole 256 × 256 plane); 232,783,872 bytes in 15 min 37 s. The 16-bit PNGs show tissue: dark round
  cell bodies among bright fibres, sharper in the `hr_denoise_cube` crops than in the `lr_cube` ones.
  `harness verify` found one fault per crop, `crop.json has no licence`: the record block of the issue, all
  this test had of the record, carries no `license`.
- On synthetic files over the harness's range server, through the loader (39 tests): every sample of chunked,
  gzip and unchunked datasets against the reference array for ints, slices, steps, backward and empty slices;
  rank 3 (`yx`), rank 5 (`czyx`, big-endian floats returned native); `axes` `zyxn`, `ncyx`, `nzxy`; a stored
  and a deflated zip member; the voxel size attributes; only the blocks under a region fetched; a root of 61
  members listed without visiting a subgroup; and every refusal above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
