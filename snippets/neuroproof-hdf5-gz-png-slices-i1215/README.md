# neuroproof-hdf5-gz-png-slices-i1215

Reads the two kinds of volume a NeuroProof example stack is made of
([janelia-flyem/neuroproof_examples](https://github.com/janelia-flyem/neuroproof_examples): FlyEM FIB-SEM cubes of the
Drosophila medulla), each as one `zyx` array. The first bytes of the first URL say which kind a source is: a PNG
signature is a stack of slices, a gzip header a wrapped HDF5 label file. Anything else fails with its first bytes.

## Grey PNG slices (the raw)

One 8- or 16-bit grey PNG per z plane under consecutively numbered plain URLs
(`grayscale_maps/iso.2600.png` … `iso.2849.png`). `raw.githubusercontent.com` serves files and no directory
index, and a binding with one URL per slice (1,020 for this record) was too large for the match agent to draft, so:

- **`last`.** The binding gives one URL, the first slice, and `params.last`, the number of the last one. The counter
  is the last run of digits in the file name (`2600` in `iso.2600.png`); it is counted up by 1 to `last` inclusive
  with the same zero padding (`iso.03490.png`, `last: 4009` ends at `iso.04009.png`). z index k is the file numbered
  first + k: the record gives the z order as the file number.
- **How `last` is chosen:** from the record's listing (`path_pattern` and the number range in the layout tree). The
  host cannot be listed, so the snippet cannot offer the choices; it checks the one it is given. At open it reads
  the header of the first and of the last file: a `last` whose file does not exist fails there with the URL it
  stands for, and so does a last file of another size or bit depth. A `last` short of the real end opens as a
  shorter stack, which the harness refuses against its label (`label … does not match raw …`, with both shapes).
- **Without `last`**, two or more URLs are stacked in the order of the numbers in their names, whatever order the
  binding lists them in. One URL without `last` is an error that says the above.
- **Reads.** `open_array` reads headers only (33 bytes of a file). `read` gets the files of the planes it is asked
  for, all of a box's planes in one `io.read_many` call where the harness has it, and decodes each whole.
  `access` is `plane`. A file between the first and the last that is missing, or that decodes to another shape or
  dtype, fails the read that meets it and names the URL.
- **dtype** `uint8` or `uint16`, as stored. RGB, palette, alpha and 1/2/4-bit PNGs are refused at open with what
  the file is.

## Label volume in a gzip-wrapped HDF5 file

`groundtruth.h5.gz` (and, opened once while this was written, `oversegmented_stack_labels.h5.gz` with a `uint64`
table and `results/segmentation.h5.gz`, which has a `stack` and no table): an HDF5 file gzipped whole
("the h5 files … need to be unzipped before using"). The repository's README gives the format: *"The h5 file
contain segmentation as a combination of two datasets: 'stack' and 'transforms'. 'stack' is a 3D volume (z,y,x) of
supervoxel labels. 'transforms' is a mapping of supervoxels to bodies. In some cases, 'transforms' is simply an
identity and 'stack' represents the final segmentation or ground truth."*

- **`ids`** (`body` | `supervoxel`). By default, where the file has `transforms` beside `stack`, every stored id is
  replaced by its body: the array is the segmentation, not the over-segmentation it was built from. In
  `training_sample2/groundtruth.h5.gz` the stack holds 21,317 supervoxel ids and the table maps them to 526 bodies;
  in `validation_sample/groundtruth.h5.gz` the table is the identity (2,084 bodies). `ids: supervoxel` reads the
  ids as stored; choose it only where the over-segmentation itself is the label wanted. The table's rows are
  (supervoxel, body) in any order; a supervoxel listed twice fails at open, and an id of the volume that the table
  does not list fails the read with the ids (the snippet does not guess a body for it; none occurs in the two
  ground-truth files).
- **`key`.** The dataset to read, default `stack`. No tool is needed to choose it: a key that is not a dataset of
  the file (or a file without `stack` when `key` is left out) fails with every dataset of the file, its dtype and
  shape, e.g. `stack (int32, 250 x 250 x 250), transforms (int64, 21317 x 2)`. The dataset must be a volume of
  numbers with three dimensions, read as z, y, x.
- **Reads.** A gzip stream starts only at its first byte, HDF5 is read by offset, and the `transforms` table and
  its header lie behind the volume, so the file is taken whole with `io.fetch` (1.2 MB and 14.5 MB here) and
  inflated once at open to index it: the inflater's state is kept every 4 MiB of inflated bytes, nothing of the
  1.1 GB the validation file inflates to is written or held beyond the last 8 spans (32 MiB), and that pass takes
  about 2 s. h5py then reads through the index, so a read inflates only the spans its box touches (a plane of the
  validation volume is 2.2 MB). `access` is `file`: no byte of the volume is reached before the whole gzip file is
  there. Arrays of one job that name the same URL share the staged file, its index and the table.
- **dtype.** With body ids: the stack's own type where every body id of the table fits it (`int32` and `int64` for
  the two files here, as the record has them), the table's type where one does not. With stored ids: the dataset's.
- **Orientation.** The label is on the raw's grid as stored: `stack[k]` belongs to slice file first + k, with no
  flip. Checked when this snippet was written: on five slices of training_sample2 and three of validation_sample,
  the grey value on body boundaries is 24 to 41 levels darker than elsewhere for that pairing, against at most 8
  for any other of the 16 flips, transposes and z reversals (but for the two middle slices, whose mirror in z is
  the slice next to them).

**Voxel size** is `None` for both kinds: no file states it (the samples' `README.txt` say 10 nm isotropic, which
the record carries).

## Known limits

- Plain file URLs only: no zip member, glob, query or fragment.
- Slices: step 1 only; the files between the first and `last` are not checked at open. Only the first file is a
  binding URL, so the harness records validators for it alone, and a re-stage from the cache with no network
  cannot read the other planes.
- HDF5: only gzip-wrapped files, only three-dimensional datasets (so not a prediction volume with a channel per
  class), and the table is applied to `stack` only. The whole gzip file is fetched whatever the region. The
  `synapse-annotations` dataset of the validation file (a JSON text) is not read.
- No scales are offered.

## Example

`examples/fib-25-drosophila-medulla-fib-sem-groundtruth.yaml`: the three raw stacks (training_sample2 and
training_sample1, 250 slices of 250 x 250; validation_sample, 520 slices of 520 x 520) and the two ground truths
as body ids, paired with their raws. The example binding's `snippets_commit` is the commit before this snippet's
own (a binding can't name the commit that adds it); a binding written by the worker names a commit that contains
the snippet.
