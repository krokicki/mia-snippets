# hdf5-zip-member-krokicki-134

Reads one dataset of one HDF5 file with `h5py`, from a zip member (`<zip url>::<member>`) or a plain URL
(https, public `s3://`). Exactly one URL per array. A MATLAB v7.3 MAT-file is an HDF5 file and is read the
same way, each variable a dataset.

Supersedes `hdf5-zip-member-krokicki-103`. A binding written for that snippet reads the same pixels here:
`key`, `axes`, `flip`, `background` and `ignore_voxel_size` are unchanged. Three things are new, all met in
the processed volumes of DRP-362 (`drp-362-mrccm-complex-carbonates-microct`):

1. **A run of z planes as the array: `planes: [start, stop]`.** The segmentation of the Indiana Limestone is
   one variable of 3552 planes (`ILS_seg_hr.mat`, `newl`), and the grey volume it labels is cut along z into
   files of 888 planes (`ILS1.mat` … `ILS4.mat`). A label has to have its raw's shape, so with one array per
   file the label matched no raw: `label 0 zyx [3552, 1520, 1520] does not match raw 0 zyx [888, 1520, 1520]`.
   The label is now bound once per raw file, each time with the planes that file holds.
2. **`key` may be left out** for a file that holds exactly one array of numbers. Each of those files names
   its variable differently (`l1`, `l2`, `l3`, `newl`, `new_seg`) and is 0.5 to 4.1 GB to fetch, so a
   round spent on learning a name is expensive.
3. **A file that h5py cannot open** is reported with its url, its size and what the HDF5 library said.
   `ILS4.mat` of that archive is cut short (below).

Why not one array of several files, concatenated along z: every member of that archive is deflated and is
fetched whole, and an array has to know every file's shape when it is opened. The three readable HR files of
one rock are 9.96 GB, more than the 5 GB a job was given here, so such an array could not be opened, let
alone tested. One array per file costs a job only the files it binds.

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
  backward slice read forward, z counted from `planes`' start), then reversed and transposed in memory.
  Nothing outside the region's chunks is decoded. Slices of either direction and any step are read.
- **Planes.** With `planes: [start, stop]` the array's z has `stop - start` planes and its plane `i` is the
  dataset's plane `start + i`. Planes are counted in the dataset's z as presented, that is after `flip`.
  `shape`, and every other axis, are otherwise the dataset's.
- **Background.** With `background`, every value of the block that equals a named value is set to 0, in the
  dataset's own dtype; all other values are returned as stored. Without it nothing is changed.
- **Voxel size**, in nm per spatial axis, from the first of these that the file has:
  1. `element_size_um` on the dataset (ImageJ HDF5 plugin / ilastik convention), in µm;
  2. `resolution` on the dataset, in nm. The attribute carries no unit. The CREMI file format
     (`file_format` 0.2 on the root) defines it as nm per dimension, `(z, y, x)` for a volume;
  3. `element_size_um` on the file root, in µm.

  Each is in storage order, one value per spatial dimension (or one per dimension, the channel's dropped).
  `None` when the file has none of them (a MATLAB variable has none), when the one found has another length,
  holds a value that is not a positive number, or when the binding sets `ignore_voxel_size`. An unusable
  attribute is not passed over for the next one.
- **dtype** is the dataset's own; nothing is cast. A dataset that is not an array of numbers (MATLAB cell
  references, text, a compound) is refused.

## Params

- `key` (optional): HDF5 path of the dataset, e.g. `volumes/raw`, `/label`, `mibModel`, or a MATLAB
  variable's name. Left out, the file's one array of numbers is read; a file that holds several, or none,
  raises `params.key is needed … the file holds 7 arrays of numbers …` followed by the list below. A key
  that is not a dataset of the file raises the same list, the file's numeric datasets with dtype and stored
  shape. For `ILS_seg_hr.mat` bound with `key: "?"`:

  ```
  no dataset '?' in the file; datasets (dtype, stored shape): newl (uint16 [3552, 1520, 1520])
  ```

  The image is the dataset of the record's shape and dtype; a label is one whose shape is its raw's (in
  some order), or a whole number of times its raw's along z (then `planes`). MATLAB's `#refs#` group is
  left out of the list.
- `planes` (optional): `[start, stop]`, whole numbers with `0 <= start < stop <=` the dataset's z planes;
  `stop` is not included. For a label stored as one volume where its raw is several files along z.

  How to choose it. Open the raw files and the label without it (`harness smoke`: its `shapes`, or the
  label-does-not-match-raw error, give each array's shape; the stored shapes are in the `key` error too).
  When the label's y and x are the raw's and its z is the sum of the raw files' planes, bind the label
  once per raw file (`pairs_with` that raw), with `start` the sum of the planes of the files before it and
  `stop` that plus its own: for files of 888 planes `[0, 888]`, `[888, 1776]`, `[1776, 2664]`. The order
  of the files is the one the dataset's own description gives for putting them together (here "ILS1 … ILS4,
  concatenate along the z-axis"); a file that cannot be read still takes up its planes. Give that source in
  `reasons`.

  The file cannot say which planes belong to which raw file, and neither `harness smoke` nor
  `harness describe --binding` shows a label bound to the wrong run: the shapes match all the same. Where
  the label follows the image's grey values it can be measured (see *Example*); otherwise look at a
  `harness preview` overlay of a plane with structure.

  Refused, with the dataset's number of planes: anything that is not two whole numbers, a start or stop
  outside the dataset, an empty or reversed run (`params.planes [0, 4000] does not fit dataset 'newl', which
  has 3552 z planes (axes 'zxy', stored as [3552, 1520, 1520]): it takes [start, stop] with 0 <= start <
  stop <= 3552, …`), and a dataset without a z axis.
- `background` (optional, for labels): the stored values that mean "no object", as a list, e.g.
  `[18446744073709551615]`. Each is a whole number that the dataset's dtype can hold, or the word `max` for
  the dtype's largest value (the same as 18446744073709551615 for uint64, for a binding that passes through
  a tool which cannot hold 64-bit integers exactly). A single value may be given without the brackets.

  How to choose it. Bind the label without it and run `harness describe --binding`. A label that the record
  describes as sparse (synapses, nuclei, a few organelles) and that measures `fraction_nonzero` 1.0 on every
  plane, with the same `id_max` on every plane and few `ids`, has its background stored as that `id_max`:
  name it (the clefts of `cremi`, uint64 max). A label that is dense by nature needs none: a full neuron
  segmentation, or a semantic label in which every voxel has a class, as the three rock phases here
  (`fraction_nonzero` 1.0, ids 1–3 on every plane).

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

  With `flip: z` and `planes`, the planes are counted in the flipped order.
- `ignore_voxel_size` (optional, bool): `true` reports `voxel_size_nm: None` although the file has
  `element_size_um` or `resolution`. For files whose attribute is known to be wrong (a placeholder
  `[1, 1, 1]`, a `resolution` in another unit than nm), with the reason in the binding.

## The processed volumes of DRP-362

`DRP-362_archive.zip` (106.7 GB) on `web.corral.tacc.utexas.edu`. Every member is deflated, so each file
is fetched whole (`access: file`), an HR file in about a minute here. All are MATLAB v7.3 files with one variable,
`MATLAB_class` uint16, gzip chunks, MATLAB size (rows, columns, slices) stored reversed; the snippet
presents them as `zyx`. None carries a voxel size (the metadata: 2.68 µm for HR, 10.72 µm for LR).

| member (under `DRP-362/`) | fetched | variable | zyx as presented | read here |
|---|---|---|---|---|
| `Indiana Limestone (ILS)/ILS HR (.mat) volumes/ILS1.mat` | 3.32 GB | `l1` | 888 × 1520 × 1520 | yes; label planes [0, 888) |
| `…/ILS2.mat` | 3.33 GB | `l2` | 888 × 1520 × 1520 | yes; label planes [888, 1776) |
| `…/ILS3.mat` | 3.31 GB | `l3` | 888 × 1520 × 1520 | yes; label planes [1776, 2664) |
| `…/ILS4.mat` | 0.43 GB | (`l4`) | – | **no: cut short**, see below |
| `Indiana Limestone (ILS)/ILS HR Segmented Volume (.mat) file/ILS_seg_hr.mat` | 0.54 GB | `newl` | 3552 × 1520 × 1520 | yes |
| `Indiana Limestone (ILS)/ILS LR Volume (.mat) file/ILS_LR.mat` | 0.21 GB | `lo` (record) | 888 × 380 × 380 (record) | not fetched here |
| `Middle Eastern Carbonate (MEC)/MEC HR (.mat) volumes/MEC1.mat` | 4.14 GB | `l1` | 1025 × 1520 × 1520 | yes; label planes [0, 1025) |
| `…/MEC2.mat`, `MEC3.mat`, `MEC4.mat` | 4.14, 4.14, 4.13 GB | not read | not read | not fetched here |
| `Middle Eastern Carbonate (MEC)/MEC HR Segmented Volume (.mat) file/MEC_HR_Seg.mat` | 1.15 GB | `new_seg` | 4100 × 1520 × 1520 | yes |
| `Middle Eastern Carbonate (MEC)/MEC LR Volumes (.mat) file/MEC_LR.mat` | 0.25 GB | `x` (record) | 1025 × 380 × 380 (record) | not fetched here |

- **The label's values.** `newl` stores 1, 2 and 3 and nothing else: every voxel of its 3552 planes was
  counted, 8.9 % are 1, 78.3 % are 2 and 12.7 % are 3 (per quarter 8.5–9.1 %, 77.4–79.4 %, 12.0–13.6 %).
  The metadata lists the phases as "(1) macropores, (2) solid grains, (3) microporosity", and the grey
  values under each agree: mean 11 700–12 100 under 1 (darkest), 15 000–15 200 under 2 (brightest),
  13 700–13 900 under 3, on the planes measured below. The metadata's mercury macroporosity of the
  limestone is 9.17 %. No value is background, so no `background` is set. `new_seg` stores the same three
  values and nothing else (every voxel of its 4100 planes counted: 19.3 %, 66.0 % and 14.7 %; mean grey
  values in `MEC1.mat` 12 800–13 100, 18 200–18 400 and 16 300–16 400).
- **`ILS4.mat` is cut short in the archive.** It is 427 632 187 bytes where its three siblings are 3.3 GB
  (the member inflates to exactly that and passes the zip's CRC, so this is the file as archived, not a
  failed download). Its first 512 bytes, where MATLAB writes its text header, are zero, and its HDF5
  superblock states an end 836 235 bytes past the end of the file. h5py refuses it, and the snippet reports:

  ```
  OSError: …/ILS HR (.mat) volumes/ILS4.mat (427632187 bytes as fetched) is not an HDF5 file that h5py can
  open: Unable to synchronously open file (truncated file: eof = 427631675, sblock->base_addr = 512,
  stored_eof = 428467910). A file that is cut short … holds no array this snippet can read; bind the
  dataset's other files without it
  ```

  Looked at once outside the snippet, on a copy padded with zeros to the stated end: a variable `l4`
  declared 888 × 1520 × 1520 with 8261 of its 65 360 chunks written, the look of a save that was
  interrupted. Each chunk spans all planes, so what is there is a strip of every plane, not a run of whole
  planes. The snippet does not read it: planes [2664, 3552) of the Indiana Limestone label have no raw in
  this archive. They are still planes of the label, so `ILS3.mat` is `[1776, 2664]` whatever becomes of
  `ILS4.mat`.
- **The HR chunks span all of z.** `l1`–`l3` are stored in chunks of (888 planes, 36 columns, 1 row), and
  MEC1's `l1` in (1025, 31, 1). A 256 × 256 patch of one plane inflates 2048 chunks of 64 kB (131 MB),
  and a whole plane inflates the whole variable (4.1 GB). With the files in the cache, `harness crop --n 4`
  took 11 s and `harness describe --binding`, which reads one whole raw plane, 32 s. The labels are stored
  in chunks of (1 plane, 1520, 21), so a plane of the label costs that plane.
- **What a job costs.** A raw file and its label are fetched whole: 3.87 GB for an ILS file with
  `ILS_seg_hr.mat`, 5.29 GB for a MEC file with `MEC_HR_Seg.mat`. Under the 5 GB a job had here, a binding
  can hold one ILS file with its label, and no MEC file with its label. The MEC pair was therefore not
  run through `harness smoke`; `MEC1.mat` and `MEC_HR_Seg.mat` were each fetched in a job of their own and
  measured from the cache. `ILS1`–`ILS3`, `MEC1`–`MEC4` and the two labels come to 28 GB.

## Known limits

- One file per array. Files that make up one volume along z are one raw each; the snippet does not join
  them, so a crop never crosses from one file into the next.
- `planes` is the binding's claim. The snippet checks that the run lies inside the dataset, not that it is
  the run the paired raw shows.
- `planes` selects along z only, in whole planes with step 1. A label cut differently from its raw in y or
  x, or at another scale (the LR volumes here are the same domain at a quarter of the resolution), is not
  put on the raw's grid.
- A file that h5py cannot open is not read in part, whatever intact chunks it may hold.
- `key` left out reads the one numeric dataset wherever it is in the file; finding it walks every group,
  which over Range costs a 1 MiB block per region touched (the predecessor measured 57 MB for listing a
  CREMI file with its annotation tables; nothing extra for a file that was fetched whole).
- `background` is the binding's claim. The snippet checks only that the dtype can hold the value and that
  no unnamed 0 is merged with it; a wrong value leaves the array as stored, which `describe --binding`
  shows (`fraction_nonzero` still 1.0). The 0 check covers the region read, not the volume.
- `resolution` is taken as nm on the CREMI definition. A file that uses the same attribute name with
  another unit reads a wrong voxel size; set `ignore_voxel_size` there. `offset` is not read: a CREMI
  `*_padded_*` label is not on its raw's grid, and this snippet does not place it.
- One dataset per array; groups, soft/external links to other files and virtual datasets are not resolved
  beyond what h5py does by default (external links need a file h5py cannot reach through `io`).
- The MATLAB default is for image arrays as MATLAB holds them, rows first. A rank 3 MATLAB array whose last
  dimension is a channel or time, and any of rank 4 or more, needs `axes`.
- `flip` is the binding's claim; the snippet cannot check it against the raw.
- No other voxel-size conventions (`pixelResolution`, OME-NGFF-in-HDF5, a MIB model's `BoundingBox`) are
  read. Material and class names are not exposed through the array; the class list comes from the record.
- The files of `cremi`, which the superseded snippet was tested on, were not read again with this one
  (`cremi.org` was not a host of this job). Without `planes` and with `key` given, the code on the path of
  a read is the predecessor's; on synthetic files the two returned equal arrays for every region tried.

## Example

`examples/drp-362-mrccm-complex-carbonates-microct.yaml`: `ILS1.mat` (`l1`) as raw and planes [0, 888) of
`ILS_seg_hr.mat` (`newl`) as its semantic label. One HR file only, because a second would pass the job's
5 GB.

- `harness smoke`, from an empty workspace: ok, raw and label `zyx` `[888, 1520, 1520]` uint16,
  3 867 158 433 bytes fetched, 3 min 19 s. One warning, `label 0: dtype uint16 is not the record's
  ['unknown']` (the record had not read the label).
- **Which planes.** Through the snippet, a 512 × 512 window (y, x from 500) of four planes of each raw
  file against the label read at each candidate run, as the share of the grey values' variance that the
  label's three classes explain:

  | raw | planes measured | [0, 888) | [888, 1776) | [1776, 2664) | [2664, 3552) |
  |---|---|---|---|---|---|
  | `ILS1.mat` | 0, 37, 444, 887 | **0.83–0.90** | ≤ 0.01 | ≤ 0.01 | ≤ 0.04 |
  | `ILS2.mat` | 0, 37, 444, 887 | ≤ 0.01 | **0.79–0.90** | ≤ 0.01 | ≤ 0.01 |
  | `ILS3.mat` | 0, 37, 444, 887 | ≤ 0.01 | ≤ 0.01 | **0.79–0.89** | ≤ 0.03 |

  At the right run, the label one plane off explains 1–4 points less and two planes off 4–11 points less;
  with z reversed within the run, y or x reversed, or y and x exchanged it explains at most 0.07 (apart
  from the middle plane, which z reversed leaves one plane away). `MEC1.mat` against `MEC_HR_Seg.mat`
  (planes 0, 37, 512, 1024): 0.86–0.87 at [0, 1025), at most 0.01 at the three other runs of 1025.
- `harness describe --binding`: label `fraction_nonzero` 1.0, 3 ids (1–3) on each of 5 planes, each id in
  292–508 components at the median: semantic. Raw plane 444: min 10 555, p1 11 351, p50 14 959,
  p99 15 625, max 16 077. `voxel_size_nm` null for both.
- `harness crop --n 4`: 4 crops (planes 297, 631, 659, 821), no rejection, no error; `harness verify` then
  found each crop's files in order and one fault, `crop.json has no licence`: the record block of the
  issue, which is all this test had of the record, carries no `license`. In the `harness preview` overlays
  the outlines run along the edges of the black pores and enclose the grey, finely textured patches
  between pore and grain.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
