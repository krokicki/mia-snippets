# bdv-hdf5-mastodon-spots-i828

A raw or a label, by what its urls are:

- **raw**: one timepoint of a **BigDataViewer HDF5** image at a plain URL, read by range as `zyx`;
- **label**: the spots of one timepoint of a **Mastodon project** (`.mastodon`), painted on the `zyx` grid that the
  image's BigDataViewer XML describes, as an instance label.

Written for issue 828 (Zenodo 4630933, the supplementary data of ELEPHANT), whose three sequences no snippet read:

```
Fluo-N3DH-CE_01.h5   2.1 GB   250 timepoints, zyx 35 x 512 x 708     Fluo-N3DH-CE_01.xml   .mastodon  23,829 spots, t 0..194
Fluo-N3DH-CE_02.h5   2.6 GB   250 timepoints, zyx 31 x 512 x 712     Fluo-N3DH-CE_02.xml   .mastodon  22,550 spots, t 0..189
PH-li13-T4.h5        4.8 GB   504 timepoints, zyx 12 x 500 x 1024    PH-li13-T4.xml        .mastodon 260,600 spots, t 0..503
```

## Urls

Plain urls, no globs. The snippet tells the files apart by their **first bytes**, not their names (Zenodo's urls
end in `?download=1`), so the order does not matter:

| entry | urls | what is read |
|---|---|---|
| raw | the `.h5`, and optionally the `.xml` of the same sequence | the HDF5 by range; the XML whole, for the voxel size |
| label | the `.mastodon` and the `.xml` of the same sequence | the project's `model.raw` (and `tags.raw` with `tags`) and the XML, whole; no image |

Anything else (two images, a project without its XML, a file that is none of the three) raises an error that says
what each url was found to be. A label reads no image file: its grid is the XML's, so it pairs with any raw entry
that reads the same sequence at full resolution, whichever file that raw comes from.

## The raw: BigDataViewer HDF5

A BDV file holds one dataset per timepoint, setup and resolution level, `t<5 digits>/s<2 digits>/<level>/cells`,
three-dimensional in the order z, y, x. The array is that dataset: axes `zyx`, access `chunk` (the tested files:
chunks 16 x 16 x 16, gzip), and `read` hands h5py the region it is asked for, so only the chunks under it are
fetched.

- **dtype.** BigDataViewer writes unsigned 16-bit values into an **int16** dataset. The snippet presents them as
  the `uint16` they are (the same bits): the tested timepoints reach 65,279 and 65,280, which int16 shows as
  negative. A dataset of another integer type is presented as it is; anything else is refused.
- **Voxel size** comes from the XML's `<ViewSetup><voxelSize>` (unit and x y z size), multiplied by the level's
  downsampling factors (`s<NN>/resolutions`). Without the XML, or with a unit that is not a length (`pixel`), it is
  `None`: the HDF5 file itself states none. With the XML, a level-0 dataset whose shape is not the setup's `<size>`
  is refused (the XML is another file's).
- **One timepoint is looked up by name.** The root's link table of a file with hundreds of timepoints lies
  scattered through the whole file; listing it took dozens of range requests on the tested file, and Zenodo
  answers about five a minute. Only the error for a `t` the file does not have lists the timepoints.

Measured on Zenodo: opening one timepoint takes about 40 s, and reading a whole CE timepoint 22 s more, 11.5 MB in all.

## The label: Mastodon spots

A `.mastodon` project is a zip. Its `model.raw` is a Java object stream whose primitive data is: a count, that
many **spots** of 84 bytes, a count of links, and 16 bytes a link. A spot is position x y z (3 doubles), timepoint
(int), covariance (6 doubles: xx xy xz yy yz zz) and the squared radius of its bounding sphere (double); these
bytes are little-endian (the byte order of the machine that wrote them) while the stream's own counts are
big-endian. A `model.raw` that does not add up to exactly that layout is refused, as is one whose spots do not read
as finite positions and timepoints from 0. Checked on the tested files: the graph data is exactly the two counts,
the spots and the links; the stored bounding radius equals the largest eigenvalue of the covariance read this way
(to 1e-15), and every link joins a spot to one a timepoint later.

**Where a spot goes.** Positions are not voxel indices. They are in the space that the XML's `<ViewRegistration>`
of that timepoint and setup maps voxel indices into (here a scaling by the voxel size without an offset: 0.09,
0.09, 1.0 µm for CE, 0.312, 0.312, 2.48 µm for PH). The snippet takes the registration's `<affine>` (the product of
its ViewTransforms, in the order listed), inverts it, and marks

```
voxel = floor(inverse(position) + 0.5)        a whole index is a voxel's centre, as BigDataViewer has it
```

The grid is the setup's `<size>` (x y z, presented as `zyx`), the voxel size its `<voxelSize>`.

Measured on the pixels of the three bound timepoints (raw through this snippet):

| sequence, t | spots | raw at the marked voxels (mean) | raw, whole volume (mean) | marks with x and y swapped | intensity centroid about the marks, zyx voxels |
|---|---|---|---|---|---|
| CE_01, 194 | 363 | 46,712 | 10,836 | 22,388 | +0.05, −0.02, −0.14 |
| CE_02, 189 | 363 | 41,151 | 11,231 | 12,889 | +0.03, −0.15, −0.16 |
| PH, 0 | 382 | 24,471 | 1,724 | 4,734 | −0.11, 0.00, −0.01 |

The mean raw at the marks is highest where they are and falls on both sides when they are shifted along z (by a
plane), y or x; mirrored in x or in y they read half or less.

**Values.** 0 for background; a spot holds **1 + its index in `model.raw`**, the number the file's links use for
it, so the same nucleus has another id at the next timepoint (the links, which say which spot follows which, are
not painted). dtype `uint16`, or `uint32` when the file has 65,536 spots or more (PH), decided by the whole file
so that every timepoint of a project has the same type. Access `plane`: once the model is read a plane costs no
bytes, and `read` paints only the region it is asked for.

**`mark`.**
- `point` (default): the one voxel the centre falls in. Two spots in one voxel (2 pairs among PH's 260,600 spots,
  none in CE) leave the lower id.
- `ellipsoid`: every voxel whose centre `g` (through the affine) lies inside the spot's ellipsoid,
  `(g − p)ᵀ C⁻¹ (g − p) ≤ 1` with the spot's position `p` and covariance `C`, which is the ellipsoid Mastodon draws.
  A voxel inside several ellipsoids takes the spot for which that distance is smallest (the lower id of two equal),
  and a spot always holds its centre voxel. A covariance that is not positive definite is refused. On the bound
  timepoints the ellipsoids cover 8.4 % (CE_01) and 3.1 % (PH) of the volume, a typical one spanning
  40 x 39 x 10 voxels (CE) and 22 x 21 x 3 (PH); mean raw inside 31,612 / 23,761 / 16,140 against 8,924 / 8,745 /
  1,271 outside. It is the annotation's approximation of a nucleus, not a segmentation of it.

**`tags`.** A project's `tags.raw` holds its tag sets and which spot carries which tags. `tags:
"<tag set>:<tag>,<tag>"` keeps the spots that carry one of the named tags of that set. The tested projects carry
ELEPHANT's sets; of `Detection` only `tp`, `fn` and `unlabeled` are on any spot (no `fp`, `tn`, `tb`, `fb`), so
every spot is a nucleus and the example binds without `tags`:

| | Detection: tp | fn | unlabeled | Tracking: Approved | unlabeled |
|---|---|---|---|---|---|
| CE_01 | 44 | 439 | 23,346 | 340 | 23,489 |
| CE_02 | 0 | 494 | 22,056 | 494 | 22,056 |
| PH | 32,147 | 7,592 | 220,861 | 260,600 | 0 |

## What is refused

- **A spot at `t` outside the grid**: not dropped and not clipped. The error counts them and names the first with
  its position and voxel. No spot of any timepoint of the three projects is outside.
- **A timepoint without spots** (after `tags`), or past the XML's range: the label would be empty.
- An XML that is not a `<SpimData>` with `<Timepoints type="range">`, that has no registration for the timepoint
  and setup, or whose registration is not `<affine>` transforms of 12 numbers; a DOCTYPE or entity declaration.

## Params, and how each is chosen

None needs `harness describe`; each misfit raises an error that lists what the file offers.

- **`t`** (required): the timepoint, 0-based: the index into the sequence's timepoints. That is what a spot states,
  and for a sequence starting at 0 the number in the HDF5 group name (with the XML bound, the group is
  `t<first + t>`; without it, `t<t>`). A raw and its label get the same `t`. Open with any `t`: past what the file
  holds, the raw's error lists the timepoints the HDF5 file has, the label's the timepoints the project has spots
  at, as runs (`0..194`), beside the XML's range. Bind a timepoint that has spots: CE_01 has none after 194 and
  CE_02 none after 189, though both are imaged to 249.
- **`setup`** (optional): the view setup's id. Left out when the file has one, as here; with several, the error
  lists them (with the XML's names and sizes).
- **`level`** (raw only, default 0): the resolution level. A level the setup lacks lists the levels and their
  factors (here 0, 1 and 2: 1, 2 and 4 times in x, y and z). A label is on the level-0 grid.
- **`mark`** (label only): `point` or `ellipsoid`, above.
- **`tags`** (label only): above. A value that is not `<tag set>:<tag>,...` of the project lists its tag sets and
  the tags that spots carry, each with the number of spots in all and at `t`.

## Known limits

- One timepoint per entry; neither array has a time axis.
- The spots' layout is the one of the tested files (Mastodon project version 0.3). Another layout is refused,
  not guessed. A project from a big-endian machine would be refused.
- `Timepoints` must be a `range`; a `pattern` list is refused.
- The whole `model.raw` is read at every open of a label (PH: about 26 MB inflated; 504 opens of it took 14 s
  from a local copy) and limited to 512 MiB; the XML to 16 MiB.
- An HDF5 file with a user block before its signature, a project inside another zip, and a `.mastodon` on a host
  without range requests for its zip directory are not read.
- Spot labels (names) and feature values of the project are not read.

## Tested on

`zenodo-4630933-elephant-parhyale-ce-tracking`: `harness smoke` on the example binding (three raws, CE_01 t 194,
CE_02 t 189 and PH t 0, each with its spots) is ok. Beyond smoke: regions read from the HDF5 equal the same
slices of the whole timepoint; every timepoint with spots of the three projects opens as a label (0..194, 0..189,
0..503) with no spot outside the grid; for both marks, 40 random regions (ints, slices, steps) of three timepoints
equal the same slices of the whole label; and the ellipsoids of 25 spots per timepoint equal a brute-force test of
every voxel centre of the grid, apart from voxels a nearer spot holds.
