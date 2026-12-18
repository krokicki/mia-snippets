# hdf5-zip-member-signed-as-unsigned-i910

Reads one dataset of one HDF5 file with `h5py`, from a zip member (`<zip url>::<member>`) or a plain URL
(https, public `s3://`). Exactly one URL per array. A MATLAB v7.3 MAT-file is an HDF5 file and is read the
same way, each variable a dataset.

Supersedes `hdf5-zip-member-krokicki-134`. A binding written for that snippet reads the same pixels here:
`key`, `planes`, `axes`, `flip`, `background` and `ignore_voxel_size` are unchanged, and the code on the path
of a read is the same. One thing is new:

**`unsigned: true` presents a dataset that the file declares as a signed integer as the unsigned type of the
same width**, the stored bytes unchanged: int8 becomes uint8, so that -128 reads 128 and -1 reads 255.

It was written for the tomograms of `zenodo-14232607-inner-ear-ribbon-synapse-tomograms`. Every `raw` there is
declared int8; in 21 of the 28 files its bytes are grey values 0..255, and in the other 7 they are signed as
declared. A reviewer rejected the crops that the superseded snippet made of the first kind: "the signed/unsigned
wraparound pattern (likely uint8-like data read as int8) … the geometry is fine but the values are wrong". The
files bear that out, file by file (below). The superseded snippet returned what each file declares, so the fix
is this param, set in the binding on the files that need it; the labels are read as before.

## The tomograms of zenodo-14232607

`inner-ear-ribbon-synapse-tomgrams.zip` (5 019 364 085 bytes) on `zenodo.org`: 28 HDF5 members, all deflated,
so each is fetched whole (`access: file`), 25 to 335 MB. Each holds `raw` (int8, gzip chunks) and `labels/PD`,
`labels/PSD`, `labels/membrane` and `labels/ribbon` (0/1; uint8 under `rat/`, uint32 elsewhere); the files
under `tether/` and `vesicle_pools/` also hold `labels/vesicles` (uint32, one id per vesicle, 17 to 52 a
file). Every label has its raw's shape. The root attribute `filename` is the only metadata (`3` in every
`rat/` file, an acquisition name like `r14wt1stim12x` elsewhere); there is no voxel size.

All 28 were fetched and every voxel of every `raw` was counted, with h5py on the fetched members, outside the
snippet. Two counts per file decide the reading:

- **the histogram of the stored bytes**, 0..255: where its one peak is, and what share lies below 128 (the
  bytes that int8 reads as 0..127 and the rest as -128..-1);
- **the pairs of neighbouring voxels along x that differ by 128 or more**, half the range, under each
  reading. A tomogram is smooth at that scale, so the reading that tears values apart at its wrap has many
  such pairs and the other has next to none.

| member (`tomogram-NNN.h5`) | `raw` zyx | peak (byte) | % of bytes below 128 | pairs ≥ 128 as int8 | as uint8 | reading |
|---|---|---|---|---|---|---|
| `rat/000` | 167 × 1336 × 1336 | 180 | 0.0081 | 14 059 | 81 | uint8: `unsigned: true` |
| `rat/001` | 149 × 1336 × 1336 | 28 | 90.9034 | 69 | 29 689 725 | int8, as stored |
| `rat/002` | 148 × 1336 × 1336 | 176 | 0.0585 | 61 223 | 0 | uint8: `unsigned: true` |
| `rat/003` | 201 × 1336 × 1336 | 181 | 0.0031 | 3 476 | 0 | uint8: `unsigned: true` |
| `rat/004` | 211 × 1336 × 1336 | 168 | 0.2995 | 1 493 804 | 2 | uint8: `unsigned: true` |
| `rat/005` | 113 × 1336 × 1336 | 154 | 6.8652 | 19 610 736 | 1 | uint8: `unsigned: true` |
| `rat/006` | 135 × 1336 × 1336 | 48 | 99.9870 | 21 | 31 271 | int8, as stored |
| `rat/007` | 114 × 1336 × 1336 | 192 | 0.0009 | 603 | 28 | uint8: `unsigned: true` |
| `rat/008` | 125 × 1336 × 1336 | 177 | 0.0032 | 2 454 | 0 | uint8: `unsigned: true` |
| `rat/009` | 168 × 1336 × 1336 | 49 | 99.9869 | 0 | 11 382 | int8, as stored |
| `rat/010` | 191 × 1336 × 1336 | 154 | 1.2484 | 5 300 147 | 0 | uint8: `unsigned: true` |
| `rat/011` | 179 × 1336 × 1336 | 166 | 0.0136 | 11 444 | 0 | uint8: `unsigned: true` |
| `rat/012` | 181 × 1336 × 1336 | 121 | 62.9334 | 98 773 396 | 182 | uint8: `unsigned: true` |
| `rat/013` | 176 × 1336 × 1336 | 50 | 99.9886 | 0 | 8 584 | int8, as stored |
| `rat/014` | 175 × 1336 × 1336 | 54 | 99.9944 | 0 | 4 982 | int8, as stored |
| `rat/015` | 185 × 1336 × 1336 | 60 | 99.9967 | 0 | 3 924 | int8, as stored |
| `rat/016` | 179 × 1336 × 1336 | 138 | 31.0486 | 81 185 639 | 10 | uint8: `unsigned: true` |
| `rat/017` | 226 × 1336 × 1336 | 131 | 42.7366 | 117 509 131 | 12 | uint8: `unsigned: true` |
| `rat/018` | 201 × 1336 × 1336 | 133 | 40.4975 | 105 150 951 | 40 | uint8: `unsigned: true` |
| `tether/000` | 165 × 508 × 496 | 185 | 0.0081 | 1 122 | 0 | uint8: `unsigned: true` |
| `tether/001` | 165 × 508 × 496 | 185 | 0.0081 | 1 122 | 0 | uint8: `unsigned: true` (not bound: the same file as 000) |
| `tether/002` | 132 × 1014 × 728 | 190 | 0.0148 | 4 336 | 0 | uint8: `unsigned: true` |
| `vesicle_pools/000` | 109 × 1336 × 1336 | 15 | 71.1504 | 51 | 46 686 767 | int8, as stored |
| `vesicle_pools/001` | 152 × 1336 × 1336 | 172 | 0.0506 | 52 934 | 0 | uint8: `unsigned: true` |
| `vesicle_pools/002` | 132 × 1336 × 1336 | 173 | 0.3645 | 564 458 | 16 | uint8: `unsigned: true` |
| `vesicle_pools/003` | 181 × 1336 × 1336 | 197 | 0.0017 | 1 972 | 5 | uint8: `unsigned: true` |
| `vesicle_pools/004` | 235 × 856 × 747 | 186 | 0.0040 | 2 462 | 0 | uint8: `unsigned: true` |
| `vesicle_pools/005` | 116 × 1336 × 1336 | 187 | 0.0146 | 11 565 | 0 | uint8: `unsigned: true` |

**21 files (20 different ones) hold unsigned bytes.** Read as int8 they have 603 to 117 509 131 such pairs,
read as uint8 0 to 182. As bytes 0..255 each histogram is one peak, at 121 to 197, with thin tails, and where
the tails end shows the scale:

- they cross 127 | 128 without a break: in `rat/tomogram-002.h5` 3243 voxels hold 127 and 3304 hold 128, and
  in each of the 20 files the two counts are within 22 % of each other. Read as int8 these are +127 and
  -128, the two ends of the scale;
- they end at 0 and at 255 with the pile-up of values that were clipped there: in `rat/tomogram-002.h5` 354
  voxels hold 0 where 38 hold 1, and 306 hold 255 where 57 hold 254. 18 of the 20 files pile up so at 0 and
  19 at 255 (`vesicle_pools/tomogram-004.h5` reaches neither end). Read as int8, 255 and 0 are -1 and 0, the
  middle of the scale.

What int8 does to their crops depends on where the peak is. In `rat/tomogram-012`, `016`, `017` and `018` it
is at 121 to 138, so 31 to 63 % of the voxels sit on the far side of the wrap and the plain background of a
crop is torn into the two ends of the scale: the black and white speckle the reviewer saw, with only the
darker structures left in one piece. In the other 16 the peak is at 154 to 197 and the bulk reads as the
same picture 256 lower; what wraps (0.001 to 6.9 % of a file's voxels) is the darkest of the tomogram, the
gold beads and the densest stain, which come out as the brightest values, and a crop that holds more than a
few of them is stretched over the whole type, its tissue squeezed into a dark band. Plane 4 of
`rat/tomogram-002.h5`, rows 448..831, columns 704..1087, a field of gold beads, through this snippet:

| reading | min | max | stretch lo..hi (0.1 and 99.9 %) | the beads |
|---|---|---|---|---|
| without `unsigned` (int8) | -128 | 127 | -124..122 | white cores inside black rims, on dark grey |
| `unsigned: true` (uint8) | 0 | 255 | 30..236 | black all through, on light grey |

2158 of its 147 456 pixels are below 128.

**7 files are signed, as declared**: `rat/tomogram-001`, `006`, `009`, `013`, `014`, `015` and
`vesicle_pools/tomogram-000`. Read as int8 they have 0 to 69 pairs, read as uint8 3 924 to 46 686 767. Their
peak is at +15 to +60 and their tails run through 0 into the negative values without a break: in
`rat/tomogram-001.h5` -2, -1, 0 and 1 are held by 1 565 351, 1 940 303, 2 074 075 and 2 213 410 voxels, and
the ends of the signed scale, -128 and 127, by 1085 and 770. `unsigned` on these would do to them what int8
does to the others. The two kinds are not told apart by the folder or by any attribute, only by the counts.

**Where it comes from.** These are IMOD tomograms converted to HDF5. MRC mode 0 is a signed byte in the
MRC2014 format and an unsigned one as IMOD wrote it for years, and a conversion that goes by the mode alone
gets int8 for both. This is the likely history, not something the HDF5 files state; the evidence is the
counts above.

**Two members are one file.** `tether/tomogram-000.h5` and `tether/tomogram-001.h5` have the same size
(26 914 673 bytes) and CRC-32 (`ac3e07f3`) in the zip's directory, the same `filename` attribute and the
same counts. The example binds the first only: both would put one tomogram into the crops twice.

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
- **dtype** is the dataset's own, and nothing is cast. With `unsigned: true` it is the unsigned integer type
  of the dataset's width and byte order, and each block that h5py returns is taken as that type in place
  (`ndarray.view`): no value is scaled, shifted or clipped, and a value of the lower half of the signed type
  (0..127 for int8) is the same number under both. A dataset that is not an array of numbers (MATLAB cell
  references, text, a compound) is refused.
- **Planes.** With `planes: [start, stop]` the array's z has `stop - start` planes and its plane `i` is the
  dataset's plane `start + i`, counted in the dataset's z as presented, that is after `flip`.
- **Background.** With `background`, every value of the block that equals a named value is set to 0; all
  other values are returned as they are. The values are those of the array's dtype, so with `unsigned` a
  background stored as int8 -1 is named `255`.
- **Voxel size**, in nm per spatial axis, from the first of these that the file has: `element_size_um` on
  the dataset (ImageJ HDF5 plugin / ilastik convention, µm); `resolution` on the dataset (nm, as the CREMI
  file format defines it); `element_size_um` on the file root (µm). Each is in storage order, one value per
  spatial dimension (or one per dimension, the channel's dropped). `None` when the file has none of them
  (the tomograms here have none), when the one found has another length or holds a value that is not a
  positive number, or when the binding sets `ignore_voxel_size`.

## Params

- `key` (optional): HDF5 path of the dataset, e.g. `raw` or `labels/ribbon`. Left out, the file's one array
  of numbers is read; a file that holds several, or none, raises `params.key is needed … the file holds 6
  arrays of numbers …` followed by the list below. A key that is not a dataset of the file raises the same
  list, the file's numeric datasets with dtype and stored shape. For `tether/tomogram-000.h5` bound with
  `key: "?"`:

  ```
  no dataset '?' in the file; datasets (dtype, stored shape): labels/PD (uint32 [165, 508, 496]),
  labels/PSD (uint32 [165, 508, 496]), labels/membrane (uint32 [165, 508, 496]), labels/ribbon (uint32 [165, 508, 496]),
  labels/vesicles (uint32 [165, 508, 496]), raw (int8 [165, 508, 496])
  ```

  The image is the dataset of the record's shape; a label is one whose shape is its raw's. The dtypes in
  this list are where a signed image shows (`raw (int8 …)`).
- `unsigned` (optional, bool): `true` presents a signed integer dataset (int8, int16, int32, int64) as the
  unsigned type of the same width. `false`, or left out, changes nothing. Refused at open, with the
  dataset's dtype and the file's list of datasets: `true` for a dataset that is unsigned already or is not
  an integer (`params.unsigned true does not fit dataset 'labels/PD' of dtype uint32: …`), and any value
  that is not `true` or `false`.

  **How to choose `unsigned`.** The file states the signed type and nothing else, so this is set on
  evidence from the pixels, given in `reasons`, and **for each file on its own**: the files of one dataset
  need not agree (here 21 do and 7 do not; the table above says which, and the example binding sets it so).
  It is a question only for an image declared as a signed
  integer (the `key` error and `harness smoke`'s report name the dtype), and it changes a crop only where
  the image holds values on both sides of the signed type's wrap (for int8: bytes below 128 and bytes from
  128 up).

  1. Bind the image without it and make crops (`harness crop`, then `harness preview`). Each `crop.json`
     has `stats` (min, p1, p50, p99, max) and `mapping` (the stretch's lo and hi). The sign of the wrong
     reading is a crop whose `min` and `max` are the two ends of the type (-128 and 127) while `p1` to
     `p99` is a narrow band on one side of 0: the values leave the bulk in one direction only and arrive
     at the far end of the scale. In its picture the darkest objects have cores of the brightest value,
     each inside a rim of the darkest (or the reverse for an image whose bulk is positive), with no grey
     between rim and core.
  2. Bind it with `unsigned: true` and crop with the same `--seed`: the same boxes. Under the right
     reading the cores join their rims (a bead is dark all through) and `min`..`max` no longer needs both
     ends of the type; under the wrong one the rims and cores appear.
  3. `harness describe --binding` measures one plane per raw, the middle one, and shows this only if that
     plane holds wrapped values: on the middle planes of three tomograms here it gave -106..-51 without
     `unsigned` and 150..205 with it, the same picture either way. A plane without both sides of the wrap
     decides nothing, and for such a file the choice makes no difference to its crops beyond the constant.

  4. Where a judgement by eye is not enough, count: over a plane or a volume read both ways, the pairs of
     neighbouring pixels that differ by half the type's range or more. The right reading has next to none
     and the wrong one many (the table above; in every file here the two counts differ by a factor of 20
     or more).

  Genuinely signed data (a volume whose values lie on both sides of 0, as the 7 files here, a difference
  image, a signed distance) reads smoothly as signed: as unsigned it gets the same rims and cores, or the
  same speckle. Leave it as it is.
- `planes` (optional): `[start, stop]`, whole numbers with `0 <= start < stop <=` the dataset's z planes;
  `stop` is not included. For a label stored as one volume where its raw is several files along z: when the
  label's y and x are the raw's and its z is the sum of the raw files' planes (`harness smoke` gives each
  array's shape, the `key` error the stored shapes), bind the label once per raw file (`pairs_with` that
  raw), with `start` the sum of the planes of the files before it in the order the dataset's own
  description gives for putting them together, and `stop` that plus its own. Refused, with the dataset's
  number of planes: anything that is not two whole numbers, a run outside the dataset, an empty or reversed
  run, a dataset without a z axis. Neither `harness smoke` nor `harness describe --binding` shows a label
  bound to the wrong run; look at a `harness preview` overlay of a plane with structure.
- `background` (optional, for labels): the stored values that mean "no object", as a list, e.g.
  `[18446744073709551615]`; each is a whole number that the array's dtype can hold, or the word `max` for
  the dtype's largest value. A single value may be given without the brackets. How to choose it: bind the
  label without it and run `harness describe --binding`; a label that the record describes as sparse and
  that measures `fraction_nonzero` 1.0 on every plane, with the same `id_max` on every plane and few `ids`,
  has its background stored as that `id_max`. Refused: a value the dtype cannot hold, at open, with the
  dtype's range; a region that stores 0 as well as a nonzero background, at read, unless 0 is named too
  (the snippet cannot tell a second "no object" from an object's id 0).
- `axes` (optional): one `czyx` letter per dataset dimension, in **storage** order, `y` and `x` among them.
  Use it only when the default by rank is wrong (a `zcyx` file; a MATLAB array whose third dimension is a
  channel: `cxy`). The stored shape in the `key` error, set against the raw's shape, says which dimension is
  which when the sides differ. A value that does not fit the dataset's rank is refused with the stored
  shape.
- `flip` (optional): letters of the dataset's axes whose index is reversed, e.g. `y`: index `i` then reads
  stored index `n - 1 - i`. For a label whose rows (or columns, or planes) run opposite to the paired raw's
  as that raw's snippet returns them. The file cannot say this; it is set by looking: read one whole plane
  of the raw and of the label, away from the middle of z, where the label has an outline that a visible
  structure should explain, and see which direction puts the outline on it. A letter the dataset does not
  have is refused with its axes. With `flip: z` and `planes`, the planes are counted in the flipped order.
- `ignore_voxel_size` (optional, bool): `true` reports `voxel_size_nm: None` although the file has
  `element_size_um` or `resolution`, for files whose attribute is known to be wrong.

Each of `unsigned`, `planes`, `background`, `axes`, `flip` and `ignore_voxel_size` needs its reason in the
binding's `reasons`.

## Known limits

- `unsigned` is the binding's claim. The snippet checks that the dataset is a signed integer, not that its
  values are unsigned ones: set on data that is genuinely signed it reads every negative value as a large
  positive one.
- `unsigned` was run on real data for int8 only (the 20 different tomograms here that need it). int16, a big-endian one
  included, was read on synthetic files, where the values came back as the unsigned numbers written.
- It is one choice for a whole array and does nothing else to the values: an image stored with an offset
  or a scale (`uint8 - 128`, a float in 0..1) is not put right by it. The raws of one binding then differ
  in dtype (uint8 and int8 here); `harness smoke` and `harness crop` take that, and each crop is stretched
  by its own percentiles.
- The snippet does not measure which reading a file needs, and holds no list of files: opening an array
  must not read its voxels, and the dtype has to be known then. The counts in this README were made
  outside it.
- One file per array. Files that make up one volume along z are one raw each; the snippet does not join
  them, so a crop never crosses from one file into the next.
- `planes`, `background` and `flip` are the binding's claims, checked only as far as the file allows (the
  run lies inside the dataset; the dtype can hold the value and no unnamed 0 is merged with it in the region
  read; the letter is an axis).
- A file that h5py cannot open (not HDF5, or cut short) is reported with its url and is not read in part.
- `key` left out reads the one numeric dataset wherever it is in the file; finding it walks every group.
- `resolution` is taken as nm on the CREMI definition; a file that uses the name with another unit reads a
  wrong voxel size (set `ignore_voxel_size`). No other voxel-size convention is read, and `offset` is not.
- One dataset per array; soft or external links to other files and virtual datasets are not resolved beyond
  what h5py does by default. A rank 3 MATLAB array whose last dimension is a channel, and any of rank 4 or
  more, needs `axes`.
- The files the superseded snippets were tested on (`drp-362-mrccm-complex-carbonates-microct`, `cremi`)
  were not read again with this one: their hosts were not this job's. Without `unsigned` the two snippets
  returned equal arrays (dtype, shape and values) for every region tried on synthetic files, with `flip`,
  `planes`, `background` and `axes` among the params.

## Example

`examples/zenodo-14232607-inner-ear-ribbon-synapse-tomograms.yaml`: the 27 different tomograms as raws, 20
with `unsigned: true` and 7 without, and their 116 labels (`labels/PD`, `PSD`, `membrane`, `ribbon` as binary
for each, `labels/vesicles` as instance ids for the 8 under `tether/` and `vesicle_pools/`). It is the
rejected binding with the new snippet, `unsigned` where the table says, and `tether/tomogram-001.h5` left out.

- `harness smoke`: ok, 27 raws and 116 labels opened, each label of its raw's shape, no error, 16 s. 96
  warnings, all of two kinds: `raw N: dtype uint8 is not the record's ['int8']` for the 20 raws read with
  `unsigned`, which is the point of it, and `label N: dtype uint8 is not the record's ['uint32']` for the 76
  labels of the `rat/` files (the record read one `tether/` file). `bytes_fetched` 0 in that run: the
  members were already in the job's cache, fetched before it for the counts above (5 019 357 887 bytes, all
  28). A cold run of this binding fetches the 27 members, 4 994 311 231 bytes, since smoke opens every
  array and every member is deflated.
- `harness crop --n 12 --seed 910`: 12 crops, 8 of `rat/tomogram-012.h5` and 4 of `rat/tomogram-002.h5`,
  no error (one draw rejected for having no label). Those of `rat/tomogram-012.h5`, one of the four files
  whose int8 reading is speckle, measure min 0..37, p1 51..79, p50 116..122, p99 161..174, max 192..240: one
  range around the peak, where int8 has two. The one looked at (plane 51) shows membranes on an evenly grey,
  noisy background. `harness verify` found each crop's files in order and
  one fault, `crop.json has no licence`: the Record block of the issue, which is all this test had of the
  record, carries no `license`.
- `harness describe --binding` (on `tether/tomogram-000`, `rat/tomogram-002` and
  `vesicle_pools/tomogram-005`, five planes each): `labels/PD` and `labels/ribbon`, the two looked at, hold
  the one id 1 where they are not empty; `labels/vesicles` holds 1 to 16 ids a plane, each one 4-connected component (one id in two on one
  plane): instance ids.
- Synthetic files through the loader and the harness's range server (plain url, stored and deflated zip
  member; chunked and contiguous datasets): `unsigned` returned the unsigned numbers written for int8 and
  big-endian int16, alone and with `flip`, `planes`, `axes` and `background`; without it every array and
  region equalled the superseded snippet's; the refusals read as quoted above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
