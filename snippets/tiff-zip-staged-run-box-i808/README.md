# tiff-zip-staged-run-box-i808

Reads a z/y/x box of a run of the numbered single-page grey TIFF members of one or several zips as one `zyx`
stack, one member per plane. Each zip is staged whole with `io.fetch(<zip url>)` and the members are read from
the local file, for a server that cannot serve a zip member by range.

- `first` / `last` / `count` keep the members between two file numbers: the box along z;
- `y_first` / `y_last` and `x_first` / `x_last` keep a window of the rows and columns of every plane.

It is for a volume deposited as slice files whose label stacks are sub-volumes cut out of it, one folder per
particle, each of its own size. The raw is bound once per label folder, as the box that folder was cut from,
and the label stacks are bound with no box. The member selection and the run are
`tiff-zip-staged-run-flip-i804`'s; its `flip` is left out and the y/x window is new.

## What the catalog could not bind

`opara-234-mechano-fusion-alumina-ps-microct` is three micro-CT volumes of alumina particles coated with
polystyrene, one zip per experiment. `Experiment3-3000rpm-20min.zip` holds `Raw_Images/0001.tiff ... 0946.tiff`
(975 x 942 uint16) and `Segmented_Images/Particle1 ... Particle9/`, each with `Alumina/Alumina0000.tif ...`,
`Polystyrene/PS0000.tif ...` and `Polystyrene_Split/PS_Split0000.tif ...`: 0 / 255 uint8 masks, 71 to 125 slices
of 56 to 141 columns per particle. `tiff-zip-staged-run-flip-i804` opens every stack, and smoke refuses the
pair: `label 0 zyx [71, 116, 56] does not match raw 0 zyx [946, 975, 942]`. Where a particle's crop lies in the
raw volume is in no file: README.txt, Header.txt and the reconstruction info give no offsets, and the label
TIFFs carry ImageJ's unit and resolution only. This round measured it.

## What was measured

The zip was staged whole (1,136,342,214 bytes) and every slice read as stored. Alumina is bright (mean 43,100
to 44,900) against the embedding (32,300 to 32,400); polystyrene is hardly brighter than the embedding
(33,300 to 34,000) but each blob sits in a dark ring (28,700 to 29,300 in the 2-voxel shell around the mask).

1. **Every placement, eight mirrorings.** The raw was made binary at 38,600 and the phi coefficient (Pearson
   correlation of two binary volumes) of it with the Alumina mask was taken over the crop's box at every
   placement in the volume, for the mask as stored and mirrored in z, y, x and their combinations: at half
   resolution by FFT, then the 6 best separate peaks of each mirroring climbed to their maximum at full
   resolution with the exact score, 48 candidates per particle. (A first pass with the grey-value correlation
   also turned the mask by quarter turns in the plane; no turn came first for any particle.)
2. **Polystyrene at every candidate.** Alumina alone does not tell near-spherical particles apart (Particle3:
   0.8886 at its place, 0.8882 for the z-mirrored mask on another particle). The Polystyrene mask does: its
   contrast, (mean raw in the mask - mean raw in the 2-voxel shell around it) / sd of both, is high only where
   the small blobs on the particle's surface lie on the raw's blobs.
3. **The voxel.** Around the candidate that wins both scores, the contrast at all 343 shifts of up to 3 voxels
   per axis, and a test of x that a cut mask cannot bias: the shift at which the raw's mean on the Alumina
   mask's last voxels towards -x equals that on its last voxels towards +x.

| Particle | crop zyx | alumina phi, best | next candidate (mirroring) | best mirrored | polystyrene contrast there | best other candidate | origin zyx bound | contrast at it | best one voxel off | x by the surface balance | mask voxels on the crop's x = 0 face |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 100, 152, 141 | 0.910 at (139, 533, 273) | 0.708 (z) | 0.708 | 1.176 | 0.350 | **139, 533, 273** | 1.176 | 1.069 | 273 - 0.03 | 0 |
| 2 | 103, 166, 89 | 0.925 at (226, 694, 379) | 0.891 (z) | 0.891 | 0.702 | 0.389 | **226, 694, 381** | 1.163 | 1.089 | 379 + 1.70 | 4,286 |
| 3 | 71, 116, 56 | 0.889 at (341, 748, 392) | 0.888 (z) | 0.888 | 0.647 | 0.319 | **341, 748, 394** | 1.173 | 1.105 | 392 + 2.68 (40 voxels) | 1,923 |
| 4 | 110, 184, 121 | 0.938 at (377, 318, 298) | 0.860 (y) | 0.860 | 1.039 | 0.255 | **377, 318, 299** | 1.181 | 1.076 | 298 + 0.97 | 4,064 |
| 5 | 100, 156, 79 | 0.935 at (417, 710, 418) | 0.912 (y) | 0.912 | 1.022 | 0.366 | **417, 710, 419** | 1.150 | 1.042 | 418 + 1.40 | 4,674 |
| 6 | 100, 174, 94 | 0.933 at (431, 504, 362) | 0.924 (z) | 0.924 | 0.669 | 0.441 | **431, 504, 364** | 1.191 | 1.076 | 362 + 2.53 (279 voxels) | 4,729 |
| 7 | 125, 160, 105 | 0.935 at (535, 194, 344) | 0.916 (y) | 0.916 | 1.031 | 0.237 | **535, 194, 345** | 1.183 | 1.084 | 344 + 1.10 | 6,856 |
| 8 | 82, 162, 92 | 0.937 at (586, 718, 459) | 0.914 (none) | 0.912 | 1.188 | 0.356 | **586, 718, 460** | 1.298 | 1.196 | 459 + 1.15 | 2,247 |
| 9 | 91, 172, 103 | 0.930 at (735, 252, 354) | 0.928 (z) | 0.928 | 1.163 | 0.303 | **735, 252, 355** | 1.277 | 1.175 | 354 + 1.20 | 1,865 |

Origins are 0-based indices into the stack as stored: z index k is `Raw_Images/<k + 1 as 4 digits>.tiff`.

What it says:

1. **One placement per particle.** The unmirrored mask at one place is first by alumina and first by
   polystyrene for all nine. The alumina margin is small for round particles (0.0004 for Particle3); the
   polystyrene contrast is not: 0.65 to 1.19 at that candidate, at most 0.44 at any of the other 47.
2. **No mirroring, no turn, no rescaling.** Every mirrored mask scores below the stored one and has no
   polystyrene contrast (Particle9's z-mirrored mask on the same particle, two planes away: 0.114 against
   1.163). Particle1, which its crop does not
   cut, fits to the voxel by all three scores at once, and its mask's two sides balance at -0.03 columns. The
   label TIFFs state 2.405 pixels per micron, which is the raw's 0.4158 um. The crops' origins rise with the
   particle number along z.
3. **The Orientation tag.** The raw slices carry Orientation 4 (row 0 at the bottom), the label slices none.
   The labels fit the rows as stored, so the tag is not what the crops were cut against; the snippet does not
   apply it and the boxes are in stored rows.
4. **Cut masks, and the x origin.** The Alumina mask of Particles 2 to 9 ends flat on the crop's x = 0 face
   (1,865 to 6,856 voxels on it): the crop cuts through the particle, which goes on in the raw to the left of
   the box. The masks are a little fatter than the bright region, so a score of alumina alone gains by sliding
   a cut mask towards the cut, where there is no surface to lose: it puts these eight 1 or 2 columns too far
   left. The polystyrene blobs are closed shapes and cannot slide: their contrast peaks 1 column right of the
   alumina's best for Particles 4, 5, 7, 8, 9 and 2 columns right for 2, 3, 6 (1.15 to 1.30 there, 1.04 to 1.20
   one voxel off in any direction), with no shift in z or y. The surface balance, which uses alumina only and
   no cut face, agrees for the six particles with more than 300 surface voxels towards -x (+0.97 to +1.70
   columns; +1.70 and +1.40 are bound as +2 and +1, where the polystyrene peaks) and gives +2.5 and +2.7 from
   279 and 40 voxels for the other two. The boxes bound are the polystyrene's. What is left uncertain is one
   column of x for Particles 2, 3, 5 and 6, where the two tests are half a column apart.

A crop drawn through the binding shows the outlines on the particle and on its blobs (`harness preview`).

## Not bound

- **`Polystyrene_Split`** (`Polysstyrene_Split` in some Experiment1 folders): the Polystyrene mask with zero
  lines between the parts of a 3D watershed, still 0 / 255 (Particle1: every Split voxel is a Polystyrene
  voxel, 4,995 Polystyrene voxels are not Split). As a binary label it is a second mask of the same class; as
  instances it needs a reader that numbers the connected parts in 3D. This snippet opens it like any stack.
- **Experiment2** (`.../bitstreams/04ba0b31-6675-4882-bc00-dd8640d657da/content`, 1,098,908,488 bytes, raw
  949 x 975 x 944). Measured the same way: Particles 2, 3, 4, 5, 6 and 8 each have one unmirrored placement
  that wins both scores (alumina phi 0.866 to 0.940, polystyrene contrast 0.73 to 0.91 against at most 0.54
  at another candidate; Particle4's list repeats its best placement and has no second value), at zyx (90, 542, 593), (100, 577, 459), (349, 514, 360), (512, 480, 239), (538, 558, 464),
  (704, 540, 745) for crops of (150, 153, 154), (98, 103, 142), (159, 150, 206), (131, 128, 169),
  (121, 76, 120), (126, 192, 113). The masks of Particles 2 to 6 are cut by the crop's last row (Particle8's
  by its x = 0 face, with no shift), the polystyrene moves four of them one row (the y of 3, 4, 5, 6 above
  includes it), and no balance test along y was made, so they are not bound: a round that confirms the row binds them with this snippet. Particles 1 and 7 have Alumina
  and Polystyrene stacks of different shapes ((135, 159, 161) and (156, 159, 163); (78, 168, 170) and
  (79, 152, 155)), so each class needs a box of its own.
- **Experiment1** (`.../bitstreams/48913355-31e9-434b-94fc-2f04edb5cb50/content`, 1,095,531,221 bytes, raw
  950 x 976 x 944). Not measured. The Alumina and Polystyrene stacks of Particles 3, 5, 6, 7 and 9 differ in
  rows (Particle3: (159, 169, 210) and (159, 210, 210)), so there too a class is measured and bound by itself.

## What it reads

- **Urls.** `<zip url>::<member or glob>`, one or several; a glob is `fnmatch` syntax over the member names,
  its `*` crossing `/`. The snippet calls `io.fetch(<zip url>)`, once per zip, and expands the globs against
  the staged zip's own directory; it never asks `io` for a member. macOS sidecars (`__MACOSX/`, `._*`) are
  never matched; a glob that matches nothing is refused with what the zip holds, per folder.
- **Order.** A member's number is the last run of digits of its file name, folders left out
  (`Raw_Images/0342.tiff` is 342, `Alumina/Alumina0035.tif` is 35). Members are stacked in the order of their
  numbers; a chosen member without a number, or two with one number, are refused. Several zips are
  concatenated in the order the urls first name them, and their numbers must go on rising.
- **Box.** `first` and `last` keep the members whose numbers lie between them, ends included, and `count` is
  what the run must hold. `y_first` / `y_last` and `x_first` / `x_last` are 0-based indices of stored rows and
  columns, ends included. A bound outside the plane is refused with the plane's shape. Every raw of a deposit
  that shares a zip stages it once.
- **Members.** One page, grey (`YX`), any integer or float dtype tifffile decodes, compressed or not; RGB,
  palette and multi-page members are refused. Every member's header is read at open (no pixels), and a run
  whose members differ in shape, dtype, photometric interpretation or Orientation tag is refused with the
  layouts found. One member is `yx`, more are `zyx`.
- **Pixels as stored.** Row 0 of the pixel data first; the Orientation tag is read, so that a run of mixed
  orientations is refused, and **not applied**.
- **Access.** `plane`: a read inflates and decodes the one member under it (the zip is local, so it costs no
  bytes) and takes the window and the region from it; the member decoded last is kept for the next box.
- **Voxel size.** None is reported. Here `Raw_Images/Header.txt` gives it (Pixel Size 0.415804 um for
  Experiment3), and it differs per experiment.

## Params

All are optional. None needs `harness describe`: the snippet's own errors say what the zips offer.

- `first`, `last` (integers): file numbers of the run's first and last member. Each must be the number of a
  member the urls choose; another value is refused with the count, range and gaps of the numbers on offer
  (`946 members numbered 1 ('.../Raw_Images/0001.tiff') to 946 ('.../Raw_Images/0946.tiff'), every number
  between them present`), which is also how they are found: bind `first: 0`. They are file numbers, not
  indices: in a folder numbered from 0001, z index k is number k + 1.
- `count` (integer): the number of members the run must have. Set it on the raw box and on its labels, so
  that a missing member or a changed zip fails at open instead of shifting z.
- `y_first`, `y_last`, `x_first`, `x_last` (integers): the window. An index outside the plane is refused with
  `the members are uint16 yx (975, 942) ...: rows 0 to 974 of the stored plane`.

How the box is chosen. It is a fact about the deposit: take it from a readme, a table of offsets or file names
where there is one. Where nothing states it, it is measured on the staged zip as above: a search of every
placement and mirroring with one class, a second class or structure to tell look-alike placements apart, and
a check of the voxel that a mask cut by its crop cannot bias. Bind a box only where one placement wins every
score; two placements that tie, a mirrored mask that wins, or classes that disagree by more than a voxel are
findings to report. Smoke compares shapes only and passes any box of the right size, so a guessed box is never
bound.

## Tested on

`examples/opara-234-mechano-fusion-alumina-ps-microct.yaml`: nine raw boxes of `Experiment3-3000rpm-20min.zip`,
one per particle, each with its Alumina and Polystyrene stack (18 labels). `harness smoke` passes with no
warnings (1,136,342,214 bytes for the zip, 0 once it is cached); `harness crop --n 4` writes 4 crops with both
labels; `harness describe --binding` reads every array. Read through the snippet, Particle3's raw box, regions
of it, its Alumina stack, the whole raw stack and a one-member window are equal to the members read directly.

## Limits

- Every zip is fetched whole before anything is read (1.1 GB here); the job's byte cap must allow it.
- A read decodes a whole member, also for a small box; members of whole-slide size need another reader.
- The crops are small (56 to 141 columns here), so a 256 x 256 patch does not fit and the harness crops each
  box at its own extent.
- The number is the last run of digits of the file name; a series with two counters is not ordered.
- No mirroring or turning of a stack: `tiff-zip-staged-run-flip-i804` mirrors a whole run, without a window.
- No channel axis and no RGB members.
