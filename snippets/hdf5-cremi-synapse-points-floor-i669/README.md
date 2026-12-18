# hdf5-cremi-synapse-points-floor-i669

A label only. It reads the synapse annotations of one CREMI-format HDF5 file and marks each synaptic site as a
point on the grid of the file's `volumes/raw`, in the voxel that holds the site's location. The array is `zyx` with
that volume's shape; the voxel of a site holds the site's id + 1, every other voxel is 0.

Written for SynEM-Bench (`zenodo-24526059-synem-bench-synapse-partners`): 56 subvolumes of nine EM datasets in two
zips, each an `.hdf` with a raw volume and point annotations of presynaptic and postsynaptic sites. In the 40
files of `SynEM-Bench_anisotropic-em.zip` (ANT, BEE, CREMI, FAFB, H01; voxels of 50 x 8 x 8, 50 x 10 x 10,
40 x 4 x 4 and 33 x 4 x 4 nm) the locations are not whole multiples of the voxel size, and
`hdf5-cremi-synapse-points-i450`, which marks a site only at a whole voxel index, raises on them. This snippet
applies the rule the deposit states and reads all nine datasets, the 8 nm cubic ones included.

## What it reads

| dataset | in these files | meaning |
|---|---|---|
| `annotations/ids` | uint64 (N,) | the id of the site a row describes |
| `annotations/locations` | float64 (N, 3) | the site's position: z, y, x in nm |
| `annotations/types` | string (N,) | `presynaptic_site` or `postsynaptic_site` |
| `annotations/presynaptic_site/partners` | uint64 (M, 2) | one row per connection: (presynaptic id, postsynaptic id) |
| `volumes/raw` | uint8 (z, y, x) | the grid; attributes `resolution` (nm per voxel, z, y, x) and `offset` (nm) |

- **URL.** One file: a zip member (`<zip url>::<member>`) or a plain URL. It is opened by range (`io.open`); a
  deflated member is staged whole with `io.fetch`. Both SynEM-Bench zips store their members, so nothing is
  staged: opening a label reads the HDF5 metadata and the four tables, 1 to 9 MiB of 1 MiB blocks in the files
  of 22 to 306 MB and 33 MiB in H01's 1.85 GB files, a few of them blocks the raw's snippet reads too. No globs,
  one file per array.
- **Where a site is marked.** Voxel i of an axis covers the nm from `i * resolution` up to `(i + 1) * resolution`,
  so a site is in voxel

      floor((location + annotations.offset - volumes/raw.offset) / resolution)        for z, y, x

  with `resolution` and `offset` the attributes of `volumes/raw` and `annotations.offset` the attribute of the
  group `annotations`; an offset that is not stored is 0. That is the deposit's own rule, from the `README.md` in
  both zips: "`locations`: site positions in nm (Z, Y, X), relative to the first voxel of `volumes/raw`. Voxel
  index = `floor(location / resolution)`", and "`offset` is `(0, 0, 0)` in every file". The quotient is taken in
  float64 and then floored, as `numpy.floor(location / resolution)` does. A location that is a whole multiple of
  the voxel size is in the voxel of that index, so the files that `hdf5-cremi-synapse-points-i450` reads without
  a site on a face give the same voxels here. `resolution` is required; without it the snippet raises and lists
  the volume's attributes. The `resolution` attribute of the group `annotations` is not used: the locations are
  in nm.
- **A site outside the grid raises**, with its id, its location, the voxel that gives and the grid. The deposit
  says "Every annotated site lies inside the subvolume", and no site of the files read is outside (see *What was
  checked*), so none is moved onto a face or dropped: annotations that do not fit are not of this volume, or are
  in another order or unit.
- **Sites and ids.** Rows are joined by id: an id whose rows differ in location or type raises. A site's kind is
  its `annotations/types` entry, which must agree with the column of the partners table the id stands in (column
  0 presynaptic, column 1 postsynaptic); in a file without a types table the column alone decides, and an id in
  neither column or in both raises. A type other than the two, or a partner id that `annotations/ids` does not
  hold, raises.
- **Values.** The voxel holds the site's id + 1: ids start at 0 in the fib-sem files, and 0 is the background of
  a label image. So value v is the site that `annotations/presynaptic_site/partners` names as v - 1. Of several
  ids in one voxel the voxel holds the lowest. That is the usual case for presynaptic sites here: the files give
  a presynaptic site one id per partner, all at one location ("Several ids can share a location (e.g. one
  presynaptic site listed once per partner)"), so HEMIBRAIN's test file has 912 presynaptic ids at 270
  locations, and its `pre` label has 270 marked voxels, each with the lowest of its ids. The other ids of that
  site are the rows of `annotations/locations` with the same location.
- **`sites`** (must be set): `pre`, `post` or `both`, see below.
- **`radius_nm`** (optional, default 0: a site marks its voxel alone). With `radius_nm: R` every voxel whose
  centre is within R nm of the centre of a site's voxel holds the site's value too, the distance measured in nm
  with the volume's `resolution`: a ball in space whatever the voxels' proportions, cut at the volume's faces. On
  40 x 4 x 4 nm voxels R = 40 reaches 10 voxels in y and x and one plane each way in z; an R below the smallest
  voxel edge marks the points alone. A voxel in reach of several sites takes the nearest, and the lower id of two
  equally near; each voxel is decided on its own, so a region reads as the same voxels of the whole array.
- **Shape, dtype, voxel size.** `zyx`, the shape of `volumes/raw`. The dtype is the first of `uint16`, `uint32`,
  `uint64` that holds the largest id + 1 of the file, whatever `sites` chooses, so the `pre` and `post` labels of
  one file have one dtype. FAFB's ids are tens of millions (65402237 in `cube_10`), so its labels are `uint32`;
  the other test files are `uint16`. `voxel_size_nm` is the `resolution` attribute, e.g. `{z: 50, y: 8, x: 8}`.
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` reads the tables and the attributes of
  `volumes/raw` and closes the file; it never reads a voxel of a volume. `read` paints the region it is asked for
  from the sites in memory and keeps nothing.

## How the params are chosen

- `sites`: bind the file without it and read the error, which says what the file holds, e.g. `the file holds 56
  presynaptic sites and 138 postsynaptic sites (ids), joined by 138 rows of
  annotations/presynaptic_site/partners`. `pre` marks the presynaptic sites, `post` the postsynaptic ones (one
  per connection), `both` all of them in one label. The value is id + 1 in every case, so under `both` the value
  alone does not tell a presynaptic from a postsynaptic site: to keep the kinds apart, bind `pre` and `post` as
  two labels of the same raw, as the example does.
- `radius_nm`: leave it out unless a consumer needs more than the site's voxel. Nothing in the file chooses it:
  the tables state a position and no size. It is in nm so that one value means the same mark on every dataset of
  a deposit whose voxel sizes differ.

Neither needs `harness describe`. A file that is not CREMI-format (a table missing) raises a `KeyError` that
lists every dataset of the file with dtype and shape.

When to bind this snippet and not `hdf5-cremi-synapse-points-i450`: when the deposit says a location is in the
voxel that holds it (index times resolution is the voxel's corner), as SynEM-Bench does. Flooring is that
statement; it is not a way to make any fractional table fit. A deposit whose index times resolution is the
voxel's centre needs rounding to the nearest, which this snippet does not do.

## What was checked

- **The deposit's statements, on the tables of 52 of its 56 files** (all but the four H01 training files, each
  33 MiB of range requests at Zenodo's pace), read with h5py apart from this snippet: both offsets are
  `[0, 0, 0]` and the two `resolution` attributes agree in every file; every id stands in one row; every type is
  one of the two and agrees with its partners column; every site is in a partner pair; and
  `floor(location / resolution)` of every one of the 43313 sites is inside its volume, none at index -1 or n.
  The test files' counts are those of the deposit's README (HEMIBRAIN 270 presynaptic locations, 912
  postsynaptic, 912 pairs; CREMI 1115, 1115, 1115).
- **Fractional locations.** Every site of the BEE and CREMI files is off the voxel grid on some axis, all but
  one of ANT's 2054, and most of FAFB's and H01's (`cube_10`: 266 of 272 presynaptic, 266 of 273 postsynaptic;
  `h01_region_5`: 74 of 319 and 308 of 319). All locations of the 16 fib-sem files are whole multiples of
  8 nm. No location is so close below a whole voxel that the float64 quotient rounds up to it, and no two
  different locations of a kind fall in one voxel: the ids that share a voxel share a location.
- **The snippet against the tables**, on the 18 labels of the example (9 files, `pre` and `post`): every plane
  of each array was read, and its nonzero voxels are exactly the chosen sites at `floor(location / resolution)`
  with the lowest id + 1 of each voxel; 20 random 256 x 256 regions per label equal the same voxels. Reading all
  planes of a file takes 0.1 to 0.9 s, 5.4 s for H01 (111 planes of 4096 x 4096), and no bytes.
- **Files made for the purpose** (20 local tests over the harness's range server; not part of this directory,
  which a snippet PR may alone add): the five voxel sizes of the deposit and the sites the issue quotes (ANT id 1
  at `[4575, 4333, 4301]` nm is voxel `[91, 541, 537]`), `pre`, `post` and `both`, several ids in a voxel, ids
  that need uint32 and uint64, a site outside the grid below and above, the last nm of the last voxel, nonzero
  offsets, a file without a types table, each malformed table, a stored and a deflated zip member and a plain
  URL, 60 random regions per case (ints, slices, steps, reversed) against the whole array, and `radius_nm`
  against a brute-force nearest-site ball on six voxel sizes.
- **`harness smoke`** on the example passes (`ok: true`, no error): 9 raws and 18 labels, each label `zyx` on its
  raw's grid, `uint16` and `uint32` for FAFB. Its only warnings are the labels' dtypes, which are not the
  record's `float64` and `uint64` (the dtypes of the locations and partners tables).
- **`harness crop --n 4`** made 4 crops with no error, all of H01 `h01_region_5`, the largest volume. Of the two
  placed on an annotation, one holds a presynaptic and a postsynaptic site 26 pixels (about 100 nm) apart, which
  lie on the two sides of a dark membrane in the raw crop, and the other one postsynaptic site; the two placed at
  random hold none. That one crop is the only place where a mark was looked at on the image.

## Known limits

- **The rule is the deposit's statement, not a measurement.** These files hold no segmentation to test the
  placement against (as the neuron ids of the Octo cubes did for `hdf5-cremi-synapse-points-i450`), and a site is
  a mark inside a structure many voxels wide: a shift of one voxel would not show. That the columns are z, y, x
  in nm from the first voxel of `volumes/raw` is what the deposit's README and the CREMI format say.
- **Points are sparse.** A subvolume has tens to some two thousand sites in 10^7 to 10^9 voxels, each on one
  plane, so a 256 x 256 crop of one plane holds few marked pixels or none. `radius_nm` makes a site visible on
  more voxels; it is the binding's choice.
- **0 means "no annotated site at this voxel"**, nothing more. The deposit says the annotations are not
  guaranteed to be exhaustive ("some ANT and FAFB subvolumes contain unannotated synapses near their borders").
- **One voxel, one id.** Several ids in one voxel show as the lowest; under `both` a presynaptic and a
  postsynaptic site in one voxel show as the lower id of the two.
- Offsets other than zero follow the CREMI definition above and were tested on files made for the purpose, not on
  a published file: every file of this deposit stores `[0, 0, 0]` on the volume and on the annotations.
- `annotations/comments` is not read (the three CREMI files have comments, the others none).
- One file per array; a file is not paired with another file's volume (the grid is always its own `volumes/raw`).
- An id of 2^64 - 1 cannot be held as id + 1 and raises.

## Example

`examples/zenodo-24526059-synem-bench-synapse-partners.yaml`: the issue's draft binding with this snippet in
place of `hdf5-cremi-synapse-points-i450` on all 18 labels: one test subvolume of each of the nine datasets, the
four fib-sem ones first, each bound twice (`sites: pre` as `unknown-presynaptic_site-points`, `sites: post` as
`unknown-postsynaptic_site-points`) on the `volumes/raw` that `hdf5-zip-member-krokicki-134` reads from the same
file.

| file (test subvolume) | grid (z, y, x) | voxel nm | rows | pairs | `pre` ids | `pre` voxels | `post` ids | `post` voxels | dtype |
|---|---|---|---|---|---|---|---|---|---|
| WASP `..._vol0_...` | 400 x 410 x 400 | 8, 8, 8 | 1548 | 774 | 774 | 273 | 774 | 774 | uint16 |
| HEMIBRAIN `..._x15035-15635_...` | 600 x 600 x 600 | 8, 8, 8 | 1824 | 912 | 912 | 270 | 912 | 912 | uint16 |
| MANC `..._x23400-24000_...` | 600 x 600 x 600 | 8, 8, 8 | 2532 | 1266 | 1266 | 293 | 1266 | 1266 | uint16 |
| OCTO `OCTO_cube1_v2_...` | 622 x 664 x 682 | 8, 8, 8 | 932 | 596 | 336 | 336 | 596 | 584 | uint16 |
| ANT `eciton_FB_5_m` | 150 x 800 x 800 | 50, 8, 8 | 194 | 138 | 56 | 56 | 138 | 138 | uint16 |
| BEE `megalopta_fb_cube_3_m` | 100 x 500 x 500 | 50, 10, 10 | 238 | 165 | 73 | 73 | 165 | 165 | uint16 |
| CREMI `sample_C_20160501` | 125 x 1250 x 1250 | 40, 4, 4 | 2230 | 1115 | 1115 | 1115 | 1115 | 1115 | uint16 |
| FAFB `cube_10` | 126 x 1251 x 1251 | 40, 4, 4 | 545 | 273 | 272 | 272 | 273 | 273 | uint32 |
| H01 `h01_region_5` | 111 x 4096 x 4096 | 33, 4, 4 | 638 | 319 | 319 | 319 | 319 | 319 | uint16 |

"ids" are the sites `sites` chooses and "voxels" the voxels that hold one: fewer where ids share a location (a
presynaptic site listed once per partner; 12 postsynaptic ids of OCTO cube1 that share a location with a lower
one).

Not bound, as in the draft: the other 47 subvolumes (12 fib-sem, 35 anisotropic-em). Their tables were read in
the check above, all but the four H01 training files; no array of theirs was opened through the harness.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
