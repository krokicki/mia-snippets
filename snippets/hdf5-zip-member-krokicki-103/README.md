# hdf5-zip-member-krokicki-103

Reads one dataset of one HDF5 file with `h5py`, from a zip member (`<zip url>::<member>`) or a plain URL
(https, public `s3://`). Exactly one URL per array; the dataset is chosen by the required `key` param, so a
file holding a raw volume and two label volumes is bound three times, once per key. A MATLAB v7.3 MAT-file is
an HDF5 file and is read the same way (a Microscopy Image Browser `.model` is one, its label volume at
`mibModel`).

Supersedes `hdf5-zip-member-krokicki-94`. A binding written for that snippet reads the same pixels here
(`key`, `axes` and `flip` are unchanged; `ignore_element_size_um` is now `ignore_voxel_size`). Two things
are new, both met in the files of the CREMI challenge (`cremi`):

1. **A label's background that is not stored as 0.** `volumes/labels/clefts` stores "no cleft" as
   18446744073709551615 (uint64 max) and its clefts as ids from 604 up; no voxel is 0. Read as stored, every
   pixel is nonzero and the background is one more object, the largest. `background` names the stored
   value and `read` returns it as 0.
2. **The voxel size in a `resolution` attribute.** The predecessor read `element_size_um` only and reported
   `voxel_size_nm: None` for these files, whose datasets carry `resolution = [40.0, 4.0, 4.0]`.

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  and handed to h5py's file-object driver: only the superblock, the object headers h5py walks and the chunks
  under the requested region are fetched, through `io`'s 1 MiB block cache. The array reports
  `access: chunk` for a chunked dataset and `access: plane` for a contiguous one. A deflated member (or a
  server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole file with
  `io.fetch` (`access: file`) and opens the local path.
- **Axes.** Storage order by rank: 2 → `yx`, 3 → `zyx`, 4 → `czyx`; for a MATLAB variable (a dataset with
  the `MATLAB_class` attribute) 2 → `xy`, 3 → `zxy`, since MATLAB writes its dimensions reversed. Any other
  rank, or another storage order, needs `params.axes`. The array's own `axes` and `shape` are those letters
  sorted into `czyx` order, and `read` returns its block in that order.
- **Reads.** The region is turned into one h5py hyperslab in storage order (a flipped axis mirrored, a
  backward slice read forward), then reversed and transposed in memory. Nothing outside the region's
  chunks is decoded. Slices of either direction and any step are read.
- **Background.** With `background`, every value of the block that equals a named value is set to 0, in the
  dataset's own dtype; all other values are returned as stored. Without it nothing is changed.
- **Voxel size**, in nm per spatial axis, from the first of these that the file has:
  1. `element_size_um` on the dataset (ImageJ HDF5 plugin / ilastik convention), in µm;
  2. `resolution` on the dataset, in nm. The attribute carries no unit. The CREMI file format
     (`file_format` 0.2 on the root) defines it as nm per dimension, `(z, y, x)` for a volume;
  3. `element_size_um` on the file root, in µm.

  Each is in storage order, one value per spatial dimension (or one per dimension, the channel's dropped).
  `None` when the file has none of them, when the one found has another length, holds a value that is not
  a positive number, or when the binding sets `ignore_voxel_size`. An unusable attribute is not passed over
  for the next one.
- **dtype** is the dataset's own; nothing is cast. A dataset that is not an array of numbers (MATLAB cell
  references, text, a compound) is refused.

## Params

- `key` (required): HDF5 path of the dataset, e.g. `volumes/raw`, `/label`, `mibModel`. An empty key, or
  one that is not a dataset of the file, raises an error that lists the file's numeric datasets with dtype
  and stored shape. For `sample_A_20160501.hdf`:

  ```
  no dataset '?' in the file; datasets (dtype, stored shape): annotations/comments/target_ids (uint64 [17]),
  annotations/ids (uint64 [432]), annotations/locations (float32 [432, 3]),
  annotations/presynaptic_site/partners (uint64 [216, 2]), volumes/labels/clefts (uint64 [125, 1250, 1250]),
  volumes/labels/neuron_ids (uint64 [125, 1250, 1250]), volumes/raw (uint8 [125, 1250, 1250])
  ```

  The image is the dataset of the record's shape and dtype; a label is one whose shape is its raw's (in
  some order). MATLAB's `#refs#` group is left out of the list. The loader refuses a binding without `key`
  before the file is opened, so to see the list bind any key, e.g. `key: "?"`.
- `background` (optional, for labels): the stored values that mean "no object", as a list, e.g.
  `[18446744073709551615]`. Each is a whole number that the dataset's dtype can hold, or the word `max` for
  the dtype's largest value (the same as 18446744073709551615 for uint64, for a binding that passes through
  a tool which cannot hold 64-bit integers exactly). A single value may be given without the brackets.

  How to choose it. Bind the label without it and run `harness describe --binding`. A label that the record
  describes as sparse (synapses, nuclei, a few organelles) and that measures `fraction_nonzero` 1.0 on every
  plane, with the same `id_max` on every plane and few `ids`, has its background stored as that `id_max`:
  name it. Before the param, the clefts of `cremi` measured `fraction_nonzero` 1.0, 2–11 ids and `id_max`
  18446744073709551615 on all 15 planes; with it, `fraction_nonzero` 0.0005–0.011 and 1–10 ids. A label
  that is dense by nature (a full neuron segmentation: many ids, no shared `id_max`) needs no background;
  `volumes/labels/neuron_ids` is bound without one.

  What is refused:
  - a value the dtype cannot hold, at open, with the dtype's range:
    `params.background [18446744073709551615] does not fit dataset 'volumes/raw' of dtype uint8: it takes
    whole numbers 0..255, or 'max' for 255, …`. A value that lost its last digits on the way
    (`1.8446744073709552e+19`) is refused the same way; write `max`.
  - a region that stores 0 as well, at read: `dataset … stores 0 as well as the background … in the region
    read (n of m values): returning the background as 0 would merge the two`. The snippet cannot tell from
    the file whether that 0 is a second way of saying "no object" (an unlabelled margin, the fill value of
    chunks that were never written) or the id of an object. If it is the first, name both:
    `background: [18446744073709551615, 0]`. If it is an object's id, this snippet cannot return it apart
    from the background. Naming only `0` changes nothing.
- `axes` (optional): one `czyx` letter per dataset dimension, in **storage** order, `y` and `x` among them.
  Use it only when the default by rank is wrong (a `zcyx` file; a MATLAB array whose third dimension is a
  channel: `cxy`), and give the reason in the binding's `reasons`. The stored shape in the `key` error, set
  against the raw's shape, says which dimension is which when the sides differ. A value that does not fit
  the dataset's rank is refused with the stored shape.
- `flip` (optional): letters of the dataset's axes whose index is reversed, e.g. `y`: index `i` then reads
  stored index `n - 1 - i`. For a label whose rows (or columns, or planes) run opposite to the paired raw's
  as that raw's snippet returns them. A letter the dataset does not have is refused with its axes. The file
  cannot say this, since it depends on how the raw is read, so it is set on evidence given in `reasons`:
  - a MIB model (`mibModel`) over an MRC volume read by `mrc-http-3`, or another reader that returns rows
    in stored order: `flip: y` (the model's row 0 is the MRC's last stored row; measured on
    `figshare-31894429-anaeramoeba-symbiosome-fib-sem`);
  - otherwise by looking: read one whole plane of the raw and of the label, away from the middle of z,
    where the label has an outline that a visible structure should explain, and see which direction puts
    the outline on it. Neither `harness smoke` nor `harness describe --binding` shows a reversed axis.
- `ignore_voxel_size` (optional, bool): `true` reports `voxel_size_nm: None` although the file has
  `element_size_um` or `resolution`. For files whose attribute is known to be wrong (a placeholder
  `[1, 1, 1]`, a `resolution` in another unit than nm), with the reason in the binding.

## CREMI files

`sample_{A,B,C}_20160501.hdf` (training) and `sample_{A+,B+,C+}_20160601.hdf` (test), 151–175 MB each,
root attribute `file_format: 0.2`:

| dataset | what |
|---|---|
| `volumes/raw` | the ssTEM volume, uint8 `[125, 1250, 1250]` (z, y, x), gzip chunks `[8, 79, 157]` |
| `volumes/labels/neuron_ids` | training files only: one id per neuron, uint64, gzip chunks `[4, 79, 79]`. Dense: neither 0 nor uint64 max is stored (ids 885–191978 in A, 1770–748571 in B, 10878–20303 in C) |
| `volumes/labels/clefts` | training files only: one id per synaptic cleft, uint64, same chunks. Background stored as 18446744073709551615, 99.8 %, 99.8 % and 99.3 % of A, B and C; 123, 131 and 165 cleft ids (604–884, 1458–1769, 10612–10877); no 0 |
| `annotations/…` | tables of the synaptic partner annotations (ids, types, locations, pre/post pairs); not images |

Each of the three volumes carries `resolution = [40.0, 4.0, 4.0]` and no `element_size_um`. Bind raw and
`neuron_ids` with `key` alone and `clefts` with `key` and `background: [18446744073709551615]`.

## Known limits

- `background` is the binding's claim. The snippet checks only that the dtype can hold the value and that
  no unnamed 0 is merged with it; a wrong value leaves the array as stored, which `describe --binding`
  shows (`fraction_nonzero` still 1.0).
- The 0 check covers the region read, not the volume. Of the `cremi` clefts every voxel was read once for
  this test; a file that stores a 0 somewhere fails only the reads that meet it.
- `resolution` is taken as nm on the CREMI definition. A file that uses the same attribute name with
  another unit (µm, or dots per inch) reads a wrong voxel size; set `ignore_voxel_size` there.
- `offset` is not read. The CREMI format lets a volume carry one (nm, relative to the other volumes of the
  file), and the `*_padded_*` files use it: in `sample_A_padded_20160501.hdf` the raw is
  `[200, 3072, 3072]` and the labels are `[125, 1250, 1250]` with `offset = [1520, 3644, 3644]`. Such a
  label is not on its raw's grid, which the harness's shape check refuses; this snippet does not place it.
- One dataset per array; groups, soft/external links to other files and virtual datasets are not resolved
  beyond what h5py does by default (external links need a file h5py cannot reach through `io`).
- The MATLAB default is for image arrays as MATLAB holds them, rows first. A rank 3 MATLAB array whose last
  dimension is a channel or time, and any of rank 4 or more, needs `axes`.
- `flip` is the binding's claim; the snippet cannot check it against the raw.
- No other voxel-size conventions (`pixelResolution`, OME-NGFF-in-HDF5, a MIB model's `BoundingBox`) are
  read. Material and class names are not exposed through the array; the class list comes from the record.
- Over Range, h5py's metadata walk (superblock, object header, chunk B-tree) costs one 1 MiB block per
  distinct region it touches. Opening the twelve arrays of `cremi` and reading one patch of three took
  19 MB. Listing the datasets for a `key` error walks every group and cost 57 MB of
  `sample_A_20160501.hdf`.

## Example

`examples/cremi.yaml`: the six cropped CREMI volumes as raw (`volumes/raw`), and for the three training
volumes `volumes/labels/neuron_ids` (instance) and `volumes/labels/clefts` (instance, with
`background: [18446744073709551615]`), all on `https://cremi.org/static/data/`.

- `harness smoke`: ok, all twelve arrays `zyx` `[125, 1250, 1250]`, raw uint8, labels uint64, 19 MB.
- `harness describe --binding`: `voxel_size_nm` `{z: 40, y: 4, x: 4}` for every array; clefts
  `fraction_nonzero` 0.0005–0.011 with 1–10 ids per plane (743–10854), all but one id of one component;
  neuron_ids `fraction_nonzero` 1.0 with 86–406 ids per plane.
- `harness crop --n 8`: 8 crops over samples A, B, C and B+, `extent_um` 1.024 × 1.024, no errors; in the
  previews the neuron outlines run along the membranes. No crop of that draw held a cleft (they cover
  0.2–0.7 % of a volume and the dense neuron label already satisfies a crop aimed at an annotation), so
  the clefts were looked at separately: 256 × 256 regions read through the snippet around the largest cleft
  of plane z = 87 of A (id 854), z = 112 of B (ids 1628, 1633) and z = 112 of C (id 10836), with the label
  outline drawn over the raw. Each outline encloses the dark density between two neurites at a synapse,
  and everything else in the region is 0.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
