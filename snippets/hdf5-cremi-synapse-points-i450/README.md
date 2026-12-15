# hdf5-cremi-synapse-points-i450

A label only. It reads the synapse annotations of one CREMI-format HDF5 file and marks each synaptic site as a
point on the grid of the file's `volumes/raw`. The array is `zyx` with that volume's shape; the voxel of a site
holds the site's id + 1, every other voxel is 0.

Written for the Octo evaluation dataset (`zenodo-22832866-octo-larva-em-evaluation`): three cubes of a
*Drosophila* L1 larva EM volume, `Evaluation data.zip::Evaluation data/Synapses/OCTO_cube{1,2}_v2_*.hdf` and
`OCTO_cube3_calyx_v2_*.hdf`, whose synapse ground truth is point tables and not the cleft volume
(`volumes/labels/clefts`) that the record expected; no file has one.

## What it reads

A CREMI file keeps its volumes under `volumes/` and its synapses as tables under `annotations/`:

| dataset | in these files | meaning |
|---|---|---|
| `annotations/ids` | int64 (N,) | the id of the site a row describes |
| `annotations/locations` | float32 (N, 3) | the site's position: z, y, x in nm |
| `annotations/types` | S17 (N,) | `presynaptic_site` or `postsynaptic_site` |
| `annotations/presynaptic_site/partners` | uint32 (M, 2) | one row per connection: (presynaptic id, postsynaptic id) |
| `volumes/raw` | uint8 (z, y, x) | the grid; attributes `resolution` [8, 8, 8] and `offset` [0, 0, 0], nm |

- **URL.** One file: a zip member (`<zip url>::<member>`) or a plain URL. It is opened by range (`io.open`); a
  deflated member, which these are, is staged whole with `io.fetch` (310 to 330 MB each, 2.5 to 2.7 GB on disk),
  the same file the raw's snippet stages, so a job that reads both pays for it once. No globs, one file per array.
- **Sites.** The files write two rows per connection, the presynaptic site and then the postsynaptic one, so a
  presynaptic site with several partners has several identical rows (cube1: 1196 rows, 934 sites). Rows are
  joined by id: an id whose rows differ in location or type raises. A site's kind is its `annotations/types`
  entry, which must agree with the column of the partners table the id stands in (column 0 presynaptic, column 1
  postsynaptic); in a file without a types table the column alone decides, and an id in neither column or in
  both raises. A type other than the two, or a partner id that `annotations/ids` does not hold, raises.
- **Where a site is marked.** At voxel

      (location + annotations.offset - volumes/raw.offset) / resolution        for z, y, x

  with `resolution` and `offset` the attributes of `volumes/raw` and `annotations.offset` the attribute of the
  group `annotations`; an offset that is not stored is 0 (these files store `[0, 0, 0]` on the volume and none on
  the annotations). That the three columns are z, y, x in nm is the CREMI format's definition and is stated by
  no attribute of the file, so it was measured: see *How the placement was checked*. The result must be a whole
  number (within 0.001 voxel): every location of the three files is a whole multiple of 8 nm. A location between
  voxels raises, because choosing its voxel would be a guess between "index times resolution is the voxel's
  corner" and "is its centre". `resolution` is required; without it the snippet raises and lists the volume's
  attributes.
- **A site just outside the grid.** The locations run from 0 to the volume's extent *inclusive*: 2, 3 and 4
  postsynaptic sites of cubes 1, 2 and 3 lie at index n on an axis of n voxels (e.g. z = 4976 nm = plane 622 of
  622 in cube1). Such a site, one voxel outside a face, is marked on the face (index n - 1), 8 nm from where the
  table puts it. A site more than one voxel outside raises, with its id, its location and the grid: the
  annotations are then not of this volume, or not in this order or unit.
- **Values.** The voxel holds the site's id + 1: the ids start at 0 (and run to 933, 1171 and 1166 without gaps
  in the three cubes), and 0 is the background of a label image. So value v is the site that
  `annotations/presynaptic_site/partners` names as v - 1. Two sites at one voxel mark it once, with the lower
  id: 12, 6 and 5 postsynaptic sites of the three cubes share their voxel with a lower-numbered postsynaptic
  site and do not appear (no presynaptic site does).
- **`sites`** (must be set): `pre`, `post` or `both`, see below.
- **`radius`** (optional, default 0). With `radius: r` every voxel within r voxels of a site's voxel holds the
  site's value too: a ball 2r + 1 voxels across, cut at the volume's faces. A voxel in reach of several sites
  takes the nearest, and the lower id of two equally near; each voxel is decided on its own, so a region reads as
  the same voxels of the whole array.
- **Shape, dtype, voxel size.** `zyx`, the shape of `volumes/raw`. `uint16` while the largest id + 1 fits
  (65535), else `uint32`, by all the ids of the file, so the `pre` and `post` labels of one file have one dtype.
  `voxel_size_nm` is the `resolution` attribute, `{z: 8, y: 8, x: 8}` here.
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` reads the four tables and the
  attributes of `volumes/raw` (a few tens of kB) and closes the file; it never reads a voxel of `volumes/raw` or
  of any other volume. `read` paints the region it is asked for from the sites in memory (a whole cube in
  0.1 s) and keeps nothing.

## How the params are chosen

- `sites`: bind the file without it and read the error, which says what the file holds, e.g. `the file holds 336
  presynaptic sites and 598 postsynaptic sites, joined by 598 rows of annotations/presynaptic_site/partners`.
  `pre` is one point per synapse (the T-bar of a fly's polyadic synapse; 1.8 to 3.2 partners each here), `post`
  one point per connection, `both` all of them in one label. The value is id + 1 in every case, so under `both`
  the value alone does not tell a presynaptic from a postsynaptic site: to keep the kinds apart, bind `pre` and
  `post` as two labels of the same raw, as the example does.
- `radius`: leave it out unless a consumer needs more than the site's voxel. Nothing in the file chooses it:
  the tables state a position and no size. For scale, the two sites of a connection are 6.4 voxels apart at the
  least and 19 to 21 at the median in these cubes.

Neither needs `harness describe`. A file that is not CREMI-format (a table missing) raises a `KeyError` that
lists every dataset of the file with dtype and shape.

## How the placement was checked

Nothing in the files says that the columns of `locations` are z, y, x, that they are nm, or that they count from
the volume's origin. Each cube also holds `volumes/labels/neuron_ids` (a neuron id in every voxel), which gives a
test that needs no eye: the two sites of a connection lie in two different neurons, a few voxels apart. For
every partner pair, the neuron id at the presynaptic and at the postsynaptic voxel were compared, and the raw
intensity at the presynaptic voxel was taken (in standard deviations of the cube from its mean; a T-bar is
dark), with the columns read in each order and with each axis mirrored:

| reading of `locations` / 8 nm | cube1 | cube2 | cube3_calyx |
|---|---|---|---|
| **z, y, x (as this snippet reads)**: pairs in two neurons | **99.7 %** | **99.6 %** | **99.5 %** |
| raw at the presynaptic voxel | **-1.50** | **-1.49** | **-1.48** |
| the five other column orders: pairs in two neurons | 50 to 58 % | 45 to 52 % | 47 to 52 % |
| raw at the presynaptic voxel | -0.17 to +0.03 | -0.14 to +0.07 | -0.09 to +0.10 |
| z, y or x mirrored: pairs in two neurons | 52 to 55 % | 50 to 53 % | 50 to 54 % |
| raw at the presynaptic voxel | -0.08 to +0.07 | -0.02 to +0.09 | -0.12 to +0.03 |
| the pairs moved to random places: pairs in two neurons | 53 % | 50 % | 50 % |

So the rows are z, y, x in nm from the volume's origin, in the volume's own orientation. The same measure with
the sites shifted by one or two voxels along an axis (cube1, each axis, both directions) stays between 99.3 and
99.8 % and -1.34 to -1.53: a site is a mark inside a structure many voxels wide, and this test cannot tell a
shift of one voxel. That is the limit of what was checked, and why a site at index n put on the face, one voxel
from its stated place, is not a visible error. Pairs with a site outside the grid (0.3 to 0.5 %)
are left out of the table.

The snippet itself was compared with the tables read independently: for `pre`, `post` and `both` on each cube,
the nonzero voxels of the whole array are exactly the tables' sites at `location / 8` with the values id + 1
(the shared voxels and the face sites as described), 40 random regions per case (ints, slices, steps, reversed)
equal the same voxels of the whole array, and `radius: 3` equals a brute-force nearest-site ball.

## Known limits

- **Points are sparse.** A cube has 277 to 336 presynaptic and 598 to 895 postsynaptic sites in some 300
  million voxels, each on one plane. A 256 x 256 crop of one plane rarely holds one: of 12 test crops (`harness
  crop --n 12`; all 12 fell in cubes 2 and 3) one held a single marked pixel, a presynaptic site. The harness places every other crop on an
  annotation, but the cubes' `neuron_ids` label is paired with the same raw and is nonzero everywhere, so the
  search is satisfied anywhere. `radius` makes a site visible on 2r + 1 planes; it is the binding's choice.
- **0 means "no annotated site at this voxel"**, nothing more. Whether a cube is annotated throughout is not
  stated in the file, and the label cannot show it.
- Offsets other than zero follow the CREMI definition above and were tested on files made for the purpose, not
  on a published file: these three have none. Check the placement as above before binding a file that has one.
- The annotations' other CREMI tables (`annotations/comments`) are not read; these files have none.
- One file per array; a file is not paired with another file's volume (the grid is always its own `volumes/raw`).
- Under `both`, and with several sites at one voxel, the lower id is the one kept.
- The deflated zip member must be staged whole to read a few kB of tables; that is the container's cost.

## Example

`examples/zenodo-22832866-octo-larva-em-evaluation.yaml`: the issue's draft binding with the three cubes'
synapses added, each cube bound twice with this snippet (`sites: pre` as `proofread-presynaptic_site-points`,
`sites: post` as `proofread-postsynaptic_site-points`) beside its `neuron_ids` volume, and with
`tiff-zip-member-i396` in place of the superseded `tiff-zip-member-krokicki-17`.

| cube | grid (z, y, x) | rows | partner rows | `pre` sites | `post` sites | post sharing a voxel | on a face |
|---|---|---|---|---|---|---|---|
| OCTO_cube1_v2 | 622 x 664 x 682 | 1196 | 598 | 336 | 598 | 12 | 2 |
| OCTO_cube2_v2 | 669 x 670 x 679 | 1790 | 895 | 277 | 895 | 6 | 3 |
| OCTO_cube3_calyx_v2 | 699 x 636 x 664 | 1724 | 862 | 305 | 862 | 5 | 4 |

`harness smoke` passes (`ok: true`): the six points labels open as `zyx` `uint16` on their raws' grids, for
1.79 GB in all (the whole binding; the three cubes are 0.96 GB of it and are fetched for their raws anyway). Its
only warnings are the `uint64` dtype of the three `neuron_ids` volumes, which the record does not list. `harness
crop --n 12` made 12 crops with no error.

Not bound, as in the draft: 355 of the 356 `Neurons` block pairs. They read as the first pair does, one array per
256^3 block; writing them out is a matter of the binding and not of this snippet.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
