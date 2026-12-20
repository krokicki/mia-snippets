# hdf5-dataset-zip-glob-mixed-dtype-i1573

Reads **one 2-D dataset of each HDF5 file, one file per z plane, where the files may store that dataset under
different numeric dtypes**: the files are zip members or directory files chosen by glob (or listed one by one),
`key` names the dataset, and the array has one dtype that holds every file's values without loss.

Why it exists: `hdf5-dataset-zip-glob-i436` reads such a set (one image per HDF5 file, its masks beside it as
further datasets) but takes the first file's dtype for the array and refuses a later file that differs. The
Covid-IF ground truth stores its raw channels as `float32` in 48 files and as `uint16` in one, so that snippet
opens it, passes `smoke` (plane 0) and fails at the plane of the other kind. Its remedy, arrays of their own
for the files that differ, splits one channel into arrays by how a file happens to be stored, and needs the
dtype of every file before a binding can be written. This snippet supersedes it: it reads everything that one
reads, the same way, and a file of another dtype is a plane like any other.

- **URLs.** A glob over a zip's members (`<zip url>::<glob>`) or over an HTTP directory index
  (`<dir url>/::<glob>`), `fnmatch` syntax where `*` also crosses `/`; single members and plain file urls work
  too. A glob is expanded with `io.expand` and its matches are sorted by name as strings; several urls are
  concatenated in binding order, and a file named twice raises. Every file the urls name is a plane: nothing
  is skipped, so a glob must match the HDF5 files and nothing else. A glob that matches nothing raises with
  what the zip or directory holds, as `<folder>/*.<extension>` patterns and their counts.
- **`key`** (needed): the HDF5 path of the dataset, the same in every file, e.g. `raw/nuclei/s0` or
  `labels/cells/s0`. How it is chosen: bind without it, or with a guess, and `harness smoke` fails with the
  first file's numeric datasets, e.g. `the file's datasets of numbers (dtype, shape): labels/cells/s0 (int64
  [1024, 1024]), ..., raw/nuclei/s0 (float32 [1024, 1024]), ...`; the key is one of those names.
  `snippet.yaml` declares it `required: false` only so that this list is reached: the loader refuses a binding
  that lacks a required param before any file is opened.
- **`dtype`** (optional): the dtype of the array, one of `bool`, `uint8`, `int8`, `uint16`, `int16`, `uint32`,
  `int32`, `uint64`, `int64`, `float16`, `float32`, `float64`. Left out, the array has the first file's dtype.
  How it is chosen, without any other tool:
  - Where every file stores the dataset alike, leave it out.
  - Where the files are known to differ, name the narrowest dtype that holds every value of each stored dtype:
    `float32` for `uint16` and `float32` files, `int64` for `int32` and `int64` ids, `float64` for `uint32`
    and `float32`. A label array needs an integer or `bool` dtype (the harness refuses any other).
  - Where it is not known, bind without it and read: a file the array's dtype cannot present raises at `read`
    of its plane, and the error names the dtype to set, e.g. `...::gt_image_000.h5: dataset 'raw/nuclei/s0' is
    stored as float32 here and the region read holds a value (432.4602355957031) that the array's dtype uint16
    (the first file's) does not hold without loss; the files opened so far (2 of 2) store it as: uint16 (first
    in gt_image_007.h5), float32 (first in gt_image_000.h5); float32 holds every value of those types: set
    params.dtype to it. Files not opened yet may store others`.
  - A value that is not one of the twelve names is refused at open, with the names and the first file's dtype.
- **What "without loss" means.** For each file the snippet compares the dtype it stores with the array's.
  - The same: the values are returned as stored.
  - A stored dtype the array's dtype holds whole (every value the type can have: `uint16` in `float32`,
    `int32` in `int64`, `bool` in anything, `float32` in `float64`): converted, nothing to check. Whole numbers
    count as held by a float up to its digits: 2^11 for `float16`, 2^24 for `float32`, 2^53 for `float64`, so
    `uint16` is held by `float32` and `int32` by `float64`, but `int32` not by `float32` and `int64` not by
    `float64` (numpy's "safe" casting would let the last through).
  - Any other: the values of the region read are checked, and converted only when each of them is a value of
    the array's dtype: an integer in its range, a float that is whole, finite and in range for an integer
    dtype, 0 or 1 for `bool`, a float that comes back the same from a narrower float (NaN stays NaN, infinity
    stays infinity), a whole number a float represents exactly. Otherwise the read raises, naming the file,
    its stored dtype, one value that does not fit, the array's dtype and where it came from (`params.dtype`
    or the first file), every stored dtype met in the files opened so far with the file it was first met in,
    and the narrowest dtype that holds them all by type, or that there is none (`uint64` with `int64`).
    So a mask stored as floats is presented as integers with `dtype: int32`, `uint64` ids below 2^63 read as
    `int64`, and nothing is ever rounded, clipped or wrapped.
  The check is on what is read, so one region of a file may read and another be refused; a dtype that holds
  the stored types whole never refuses.
- **What a dataset must be.** An array of numbers of one of the twelve dtypes (either byte order) with two
  dimensions, not empty. A missing key, a group, text, references or a compound, and a dataset of another rank
  each raise with the reason and the same list of the file's numeric datasets.
- **Axes.** `zyx`, or `yx` when the urls name one file. A dataset's first dimension is `y` and its second `x`.
  The z axis is the files in name order: a stack of independent images, not depth.
- **Open.** `open_array` expands the urls and opens the first file: the array's height and width are its
  dataset's, and its dtype too unless `dtype` is set. No other file is touched, and no pixel is read.
- **Read.** `read` opens the files of the z planes it is asked for and reads the region asked for from each;
  h5py decodes the chunks that region covers and no others. Each file's shape is checked against the first: a
  dataset of another shape raises at `read` of its plane, naming the file, what it holds and what the array's
  planes are; so does a file without the key (with its own datasets listed) and a file that is not HDF5. The
  last file opened is kept open, so the patches of one plane open it once.
- **How a file is reached.** Through `io.open` and h5py's file-object driver where the file can be read by
  range (a stored zip member, a plain url); staged whole with `io.fetch` where it cannot (a deflated member, a
  server without Range). `io` keeps what it fetched, so the arrays of one file cost one download.
- **Access.** `plane` when the first file had to be staged whole or its dataset is stored in one piece: one
  file is one plane, and any region of it costs the file. `chunk` when the first file is read by range and its
  dataset is chunked. The first file decides for the array; a file stored the other way is still read
  correctly, at its own cost.
- **Voxel size.** `None`, always: no attribute convention is read here. The files this was written for carry
  display attributes only (`Alpha`, `Color`, `ContrastLimits`, `ScaleFactors`, `Skip`, `Visible`, on the groups).

## Known limits

- Only the first file is looked at when the array is opened, and `smoke` reads plane 0. A later file that the
  array's dtype cannot present, or of another shape, shows when its plane is read: in a crop round, or with
  `harness describe --binding ... --planes N`. With a `dtype` that holds the stored types whole no file is
  refused for its dtype.
- The array's dtype is the binding's or the first file's; the snippet does not look through the files for the
  one that fits all, since that is a download per file. The error at the file that does not fit says which.
- Values are presented, never rescaled: a set whose float files hold corrected intensities and whose integer
  files hold camera counts stays that mixture, plane by plane, in one dtype.
- An array has one height and width. Files of another shape are bound as arrays of their own (urls that leave
  them out), and which files those are is learnt by reading: the error at a file of another shape names it and
  both shapes. The example's 49 files were all opened for that. There is no param to skip a file.
- 2-D datasets only. A `(z, y, x)` or `(y, x, channel)` dataset raises with its shape; one volume in one file
  belongs to `hdf5-zip-member-signed-as-unsigned-i910`.
- A MATLAB v7.3 variable (a dataset with a `MATLAB_class` attribute) is refused: its dimensions are stored in
  reverse, and this snippet does not transpose.
- Arrays are paired by position in the sorted listing. Two arrays bound with the same urls pair file for file;
  arrays bound with different globs pair only when both give the same stems in the same order. Names with
  unpadded numbers do not sort numerically, which does not matter for a stack of independent images.
- Over HTTP every deflated member is its own request, made when its plane is first read. Zenodo limits the
  requests of a client address and the harness waits when a window is nearly used up, so reading many planes
  from there is slow, not wrong.
- Float values that are not finite are returned as stored where the array is a float; an integer or `bool`
  array refuses them.

## Example

`examples/zenodo-5092850-covid-if-vero-e6-cell-annotations.yaml`: the Covid-IF ground truth, immunofluorescence
images of Vero E6 cells infected with SARS-CoV-2 with cell and nucleus segmentations, 49 files
`gt_image_000.h5` ... `gt_image_048.h5` in `covid-if-groundtruth.zip` (514 MB), 5.0 to 11.1 MB each, every
member deflated. Each file holds one image as gzip-chunked (256x256) 2-D datasets:

| dataset | stored as | bound as |
| --- | --- | --- |
| `raw/nuclei/s0` | `float32` in 48 files, `uint16` in `gt_image_007.h5` | raw; `dtype: float32` in the group with `gt_image_007.h5` |
| `raw/serum_IgG/s0` | the same | raw, the same |
| `raw/marker/s0` | the same | raw, the same |
| `labels/cells/s0` | `int64` in all 49 | `unknown-cell-instance`, pairs with `raw/serum_IgG` |
| `labels/nuclei/s0` | `int32` in all 49 | `unknown-nucleus-instance`, pairs with `raw/nuclei` |
| `labels/infected/nuclei/s0` | `int64` in all 49, values 0, 1, 2 | not bound: the classes are not named |

The `float32` files hold values with fractions (373.2 to 86008.6 over the three channels, so not camera counts
in a wider type); the `uint16` file holds 490 to 36347. `float32` holds every `uint16` exactly.

The images are not all one size, which the record does not say: the datasets are `[1024, 1024]` in 37 files
(000 to 002, 007, 008, 014 to 045) and `[930, 1024]` in 12 (003 to 006, 009 to 013, 046 to 048). An array has
one shape, so the binding has two groups of urls, each a list of globs, and every dataset is bound once per
group: 6 raws and 4 labels, `zyx` `[37, 1024, 1024]` and `[12, 930, 1024]`, access `plane`. In the first
group plane 0 is `gt_image_000.h5` (`float32`) and plane 3 is `gt_image_007.h5` (`uint16`).

What was checked, through the snippet:

- `harness smoke` on the binding: ok, the ten arrays with the shapes above, 21,300,488 bytes fetched (the
  zip's directory and the first member of each group). Its six warnings are `raw N: dtype float32 is not the
  record's ['uint16']`: the record took its dtype from `gt_image_007.h5`.
- The issue's case, `raw/nuclei/s0` of `gt_image_007.h5` read after `gt_image_000.h5`, in that order: as
  planes 0 and 3 of the first group, with `dtype: float32` and without it, and as the two members bound alone
  (`[2, 1024, 1024]`). Both planes come out `float32`; plane 0 is identical to a plain h5py read of the file,
  and the `uint16` plane equals the file's values and is identical to it when cast back to `uint16`. A 256x256
  patch over both planes agrees too. `harness describe --binding --planes 2` on the two members, which failed
  with the superseded snippet at plane 1, is ok: `float32`, plane 1 from 490 to 10833, the record's range.
- All 49 files: every plane of the six datasets, read whole through the snippet for both groups, is equal to a
  plain h5py read of the staged file, in the array's dtype (498.5 MB). 36 planes of each raw of the first
  group are stored `float32` and one `uint16`; all 12 of the second are `float32`; no label differs in dtype.
  `labels/cells/s0` holds 148 to 770 ids a plane and `labels/nuclei/s0` 149 to 770.
- The refusals, on the real files: the two members in the other order without `dtype` (a `uint16` array) raise
  at the `float32` plane with the message quoted above; `dtype: uint16` on the first group raises at plane 0
  the same way and reads plane 3; one glob `gt_image_*.h5` over the 49 files opens as `[49, 1024, 1024]` and
  raises at plane 3, `gt_image_003.h5: dataset 'raw/nuclei/s0' is float32 [930, 1024] (y, x), but the planes
  of the array are [1024, 1024], as the first file ... is`; no `key`, a group as `key` and `dtype: single`
  each raise with what the file offers.
- `harness describe --binding` on 12 planes of each label: the ids are instance ids (median 1 component per
  id on every plane; at least 99% of a plane's nucleus ids and 81% of its cell ids are one 4-connected
  component, and a cell id has 28 pieces at most).
- `harness crop --n 8` on the binding: 8 crops, none rejected.
- `labels/infected/nuclei/s0`, not bound: in all 49 files the mean of `raw/marker` under value 1 is higher
  than under value 2 (median ratio 1.37), and so is its mean in the cells that `tables/infected_labels/cells`
  gives `infected_label` 1 against 2. That suggests 1 is infected and 2 is not; the table also has an
  `infected_label` 3 in every file, and nothing in the files names the classes.

The snippet's own behaviour was tested with HDF5 files written for the purpose and served by the harness's
range server: a `uint16` file after a `float32` one and the reverse, as stored and as deflated members, with
and without `dtype`; `int32` and `int64` labels in both orders; `uint64` ids as `int64`; a float mask as
integers, with a fraction, NaN, infinity, a negative and an out-of-range value each refused (2^63 against
`int64` included); `float64` as `float32` with NaN and infinity kept and 0.1 and 1e300 refused; whole numbers
past a float's digits (2^24 + 2 read as `float32`, 2^24 + 1 refused; 2^60 as `float64`, 2^60 + 1 refused;
70000 as `float16` refused); `bool` to and from integers and floats; a region that fits read from a file
whose other region is refused; a `dtype` that is not one of the names; and what the superseded snippet was
tested on (plain urls, one file as `yx`, contiguous and big-endian datasets, regions with steps, reversed
slices, negative and out-of-range indexes, several urls, missing and wrong keys, a group, text, a 3-D dataset,
a MATLAB variable, a later file of another shape, without the key, or not HDF5, a glob without a match, a file
named twice). Those tests are not part of the snippet directory. The example binding's `snippets_commit` is
the commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
