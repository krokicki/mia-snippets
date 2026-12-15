# hdf5-dataset-zip-glob-i436

Reads **one 2-D dataset of each HDF5 file, one file per z plane**: the files are zip members or directory files
chosen by glob (or listed one by one), and `key` names the dataset.

Why it exists: some sets keep one image per HDF5 file and its masks beside it as further datasets of the same
file (here `raw_data`, `rosettes_binary`, `rosettes_individual` and `segmentation_outlines` in each of 268
files). `hdf5-zip-member-krokicki-134` reads any one of those files but takes exactly one url per array, so the
set would be 268 raw and 804 label entries. This snippet binds the set as one stack per dataset: the raw and
each label are entries with the same urls and their own `key`, so plane k of every array is the same file.

- **URLs.** A glob over a zip's members (`<zip url>::<glob>`) or over an HTTP directory index
  (`<dir url>/::<glob>`), `fnmatch` syntax where `*` also crosses `/`; single members and plain file urls work
  too. A glob is expanded with `io.expand` and its matches are sorted by name as strings; several urls are
  concatenated in binding order, and a file named twice raises. Every file the urls name is a plane: nothing
  is skipped, so a glob must match the HDF5 files and nothing else (a macOS zip also holds
  `__MACOSX/<folder>/._<name>.h5` resource forks, which a glob anchored at the data folder, such as
  `training_data/*/processed_data_*.h5`, does not match; one that does match them fails where a fork is
  opened, "not an HDF5 file"). A glob that matches nothing raises with what the zip or directory holds, as
  `<folder>/*.<extension>` patterns and their counts.
- **`key`** (the only param, and needed): the HDF5 path of the dataset, the same in every file, e.g. `raw_data`
  or `labels/cells`. How it is chosen: bind without it, or with a guess, and `harness smoke` fails with the
  first file's numeric datasets, e.g. `the file's datasets of numbers (dtype, shape): raw_data (uint16 [1024,
  1024]), rosettes_binary (uint8 [1024, 1024]), ...`; the key is one of those names. `snippet.yaml` declares
  it `required: false` only so that this list is reached: the loader refuses a binding that lacks a required
  param before any file is opened.
- **What a dataset must be.** An array of numbers (bool, integer or float) with two dimensions, not empty. A
  missing key, a group, text, references or a compound, and a dataset of another rank each raise with the reason
  and the same list of the file's numeric datasets.
- **Axes.** `zyx`, or `yx` when the urls name one file. A dataset's first dimension is `y` and its second `x`.
  The z axis is the files in name order: a stack of independent images, not depth.
- **dtype and values.** The first file's dtype, in the native byte order; values are returned as stored, nothing
  is scaled or cast.
- **Open.** `open_array` expands the urls and opens the first file: the array's height, width and dtype are its
  dataset's. No other file is touched, and no pixel is read.
- **Read.** `read` opens the files of the z planes it is asked for and reads the region asked for from each;
  h5py decodes the chunks that region covers and no others. Each file is checked against the first: a dataset
  of another shape or dtype raises at `read` of its plane, naming the file, what it holds and what the array's
  planes are; so does a file without the key (with its own datasets listed) and a file that is not HDF5. The
  last file opened is kept open, so the patches of one plane open it once.
- **How a file is reached.** Through `io.open` and h5py's file-object driver where the file can be read by
  range (a stored zip member, a plain url); staged whole with `io.fetch` where it cannot (a deflated member, a
  server without Range). `io` keeps what it fetched, so the four arrays of one file cost one download.
- **Access.** `plane` when the first file had to be staged whole or its dataset is stored in one piece: one
  file is one plane, and any region of it costs the file. `chunk` when the first file is read by range and its
  dataset is chunked. The first file decides for the array; a file stored the other way is still read
  correctly, at its own cost.
- **Voxel size.** `None`, always. The files this was written for carry no calibration (their root attributes
  are `num_cells`, `num_rosettes` and `sample_name`), and no attribute convention is read here.

## Known limits

- Only the first file is looked at when the array is opened. `smoke` reads plane 0, so a later file that differs
  shows when its plane is read: in a crop round, or with `harness describe --binding ... --planes N` for label
  arrays. The example's 268 files were all read (below).
- An array has one height, width and dtype. A set with files that differ is bound as several arrays: urls that
  leave the odd files out (narrower globs, or members one by one), and the odd files as arrays of their own.
  There is no param to skip a file.
- 2-D datasets only. A `(z, y, x)` or `(y, x, channel)` dataset raises with its shape; one volume in one file
  belongs to `hdf5-zip-member-krokicki-134`.
- A MATLAB v7.3 variable (a dataset with a `MATLAB_class` attribute) is refused: its dimensions are stored in
  reverse, and this snippet does not transpose.
- Arrays are paired by position in the sorted listing. Two arrays bound with the same urls pair file for file;
  arrays bound with different globs pair only when both give the same stems in the same order. Names with
  unpadded numbers do not sort numerically (`T0_10` comes before `T0_2`), which does not matter for a stack of
  independent images.
- Over HTTP every deflated member is its own request, made when its plane is first read. Zenodo limits the
  requests of a client address and the harness waits when a window is nearly used up, so reading many planes
  from there is slow, not wrong.
- Float values that are not finite are returned as stored.

## Example

`examples/zenodo-20308039-nematostella-epidermis-rosette-masks.yaml`: the rosette identification training data
of a study of cell extrusion in the epidermis of *Nematostella vectensis*, 268 confocal frames in
`rosetteID_training_data.zip` (406 MB) as `training_data/<sample>/processed_data_<sample>.h5`, about 1.5 MB
each, every member deflated. Each file holds four gzip-chunked 1024x1024 datasets:

| dataset | dtype | chunks | bound as |
| --- | --- | --- | --- |
| `raw_data` | `uint16` | 64x128 | the raw |
| `rosettes_binary` | `uint8`, 0/1 | 128x128 | `unknown-rosette-semantic`, binary |
| `rosettes_individual` | `uint16`, one id per rosette | 64x128 | `unknown-rosette-instance`, instance |
| `segmentation_outlines` | `uint8`, 0/1 | 128x128 | `unknown-cell_outline-semantic`, binary |

The binding reads each as `zyx` `[268, 1024, 1024]` with the glob `training_data/*/processed_data_*.h5`,
access `plane`. The zip has 1076 entries: the 268 files, their folders, `training_data/.DS_Store` and the
`__MACOSX/` resource forks of all of them; the glob matches the 268 files only.

What was checked, through the snippet:

- `harness smoke` on the binding: ok, raw and three labels `[268, 1024, 1024]`, no warning, 1,454,254 bytes
  fetched (the zip's directory and the first member).
- The frames `T0_9_3_z3` (plane 155) and `R2_T0_2` (plane 8): each of the four datasets, as a whole plane and as
  a 256x256 patch of the stack and of the single member bound alone (`yx`), is identical to a plain h5py read of
  the staged file.
- All 268 files, every plane of the four arrays read whole (406 MB): no file is refused, so all have the
  first file's shape and dtype for each key. `raw_data` spans 122 to 4095. `rosettes_binary` holds 0 and 1,
  and is all 0 in 23 frames (frames without a rosette); `rosettes_individual` is nonzero exactly where
  `rosettes_binary` is 1, in every file, with 0 to 23 ids a frame, 1,388 in all, the largest 1138, not
  consecutive. `segmentation_outlines` holds 0 and 1 in every file and covers 6.2% to 12.3% of a frame.
- Orientation and pairing: the raw and its masks are datasets of one file and are read the same way, so they
  cannot differ in orientation. As a check on the data, the mean of `raw_data` under the outline mask is higher
  than outside it in all 268 frames (median ratio 2.0, lowest 1.23): the outlines lie on the bright cell
  boundaries of the same plane.
- `harness describe --binding` on 5 planes: every `rosettes_individual` id is one 4-connected component;
  `rosettes_binary` is one id in 1 to 7 components; `segmentation_outlines` one id in 164 to 340 components.

The snippet's own behaviour was tested with HDF5 files written for the purpose and served by the harness's
range server: stored and deflated members, plain urls and a directory glob, chunked and contiguous datasets,
regions with steps, reversed slices, negative and out-of-range indexes, big-endian, float and bool datasets,
several urls, and the refusals above (missing and wrong keys, a group, text, a 3-D dataset, a MATLAB variable,
a later file of another shape or dtype, without the key, or not HDF5, a glob without a match). Those tests are
not part of the snippet directory. The example binding's `snippets_commit` is the commit before this snippet's
own (a binding can't name the commit that adds it); a binding written by the worker names a commit that
contains the snippet.
