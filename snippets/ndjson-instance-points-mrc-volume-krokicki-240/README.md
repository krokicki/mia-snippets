# ndjson-instance-points-mrc-volume-krokicki-240

A label only. Reads the points of one **CryoET Data Portal instance-points file** and marks them on the grid of
the **MRC tomogram** they were placed on, as a `zyx` instance label of the tomogram's shape that keeps the file's
`instance_id`. Written for deposition 10330 (SynapseNet's synaptic vesicle segmentations of 70 tomograms of portal
dataset 10443), whose files are

```
10443/<run>/Reconstructions/VoxelSpacing4.990/
  Tomograms/100/<run>.mrc                                             float32, zyx 370 x 1264 x 1264
  Annotations/101/synaptic_vesicle-1.0_segmentationmask.mrc           int8, the same grid (read with mrc-http-3)
  Annotations/101/synaptic_vesicle-1.0_instancesegmentation.ndjson
```

and whose points file is one JSON object per line:

```
{"type": "instancePoint", "location": {"x": 624.0015768763436, "y": 1182.5449536335104, "z": 82.96726073464578}, "instance_id": 0}
```

The portal calls the file an instance segmentation, but it holds positions, not voxels: here one point per
vesicle, near its centre. `ndjson-points-mrc-volume-krokicki-35` reads the portal's two other point shapes
(`orientedPoint`, `point`), numbers its points by line and refuses this one, because an `instance_id` is not a line
number: several lines may share one, and ids may skip.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram of the same run and voxel spacing, normally the URL of the raw the label pairs
with. Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header is read (one range request of
`io`'s 1 MiB block; a server without Range has the file staged whole), for `nx, ny, nz` and the voxel size. The
points file is read whole at open (5,660 B here). The raw is bound with `mrc-http-3`.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an `instance_id` is 65,535 or more). Access `plane`: a plane costs no bytes once the file is
  open, so the harness can search a whole plane for a point. `read` paints the region it is asked for and keeps
  nothing.
- **Values.** 0 for background; a point's voxel holds **`instance_id + 1`**. The file's ids count from 0 (the
  tested file has 0 to 42) and 0 is the label's background, so the id itself cannot be the value. The 1 is added
  to every id of every file, whatever its lowest id is: a value `v` is always the file's `instance_id` `v - 1`,
  and the same instance has the same value in every read. Lines that share an `instance_id` are points of one
  instance and hold one value. Ids restart in every file. Background means "no point here": every voxel of a
  vesicle but one is background.
- **Voxel size**: the MRC header's (cell / m, Å to nm), as `mrc-http-3` reports it, because the points are in
  that tomogram's voxels; `None` when the header's cell is 0. The points file states none.
- **Which lines.** Objects whose `type` is `instancePoint`, with a `location` of three finite numbers and an
  `instance_id` that is a whole number from 0 (`3.0` counts as 3). Other keys are not read.

## Where a point goes

| voxel index | from | |
|---|---|---|
| plane `z` | `floor(location.z)` | |
| row `y` | `floor(location.y)` | **counted from the first row the MRC stores**, i.e. row `y` of the array `mrc-http-3` returns; no flip |
| column `x` | `floor(location.x)` | |

The voxel the location lies in, voxel `i` covering `[i, i + 1)` on every axis: where Neuroglancer, the portal's
viewer, draws a position. The file does not say which way its axes run nor where a voxel starts. The frame (no
flip, no swap) was checked on the tested run against the run's vesicle mask, and the choice of `floor` rests on
the same measurement, which cannot tell one voxel from the next (below, and known limits).

## Params, and how each is chosen

No param is needed to read a file, and none needs `harness describe`.

- `radius` (optional, voxels, 0 to 512, default 0). 0: a point is its one voxel. `r > 0`: every voxel whose
  distance to a point's voxel is `<= r` holds that point's value, a ball `2r + 1` voxels across cut at the
  volume's faces; a voxel in reach of several points takes the nearest, the lower `instance_id` of two equally
  near. The file gives a position and an instance but **no size**, so a ball is the binding's choice of a mark
  that can be seen or trained on, not the instance's extent; it is chosen by a person or from the record, not
  from the file. It is measured in voxels, so it is round only where the voxels are cubic (they are here:
  0.499 nm). A value that is not a whole number from 0 to 512 raises.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- a line of another `type` (`orientedPoint`, `point`, a segmentation mask's metadata, ...): the error lists the
  types the file has with their line counts;
- an `instancePoint` without an `instance_id` that is a whole number from 0 to 4,294,967,294: the error lists the
  line's keys;
- a point outside the tomogram (`z`, `y` or `x` index outside `nz, ny, nx`): the points are not in voxels of this
  MRC, e.g. the tomogram of another run or voxel spacing was bound. The error gives the grid and the first such
  point;
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); a points file over 256 MiB.

## Binding it

One label per run: `urls` the run's ndjson and the run's tomogram, `pairs_with` that tomogram's raw,
`segmentation_type: instance` (the binding schema has no points type). With `radius` 0 a 256 x 256 crop holds
at most a few marked voxels and most planes hold none: of this run's 370 planes, 41. Bound beside a mask of the
same raw, as in the example, the harness aims its crops at either label, and they land on the mask (2.1 % of the
volume here) far more often than on one of 43 voxels.

## Known limits

- One voxel of uncertainty. Whether a location is counted from a voxel's corner or its centre is not stated by
  the file or the portal. A file whose writer puts voxel centres at whole numbers is marked up to one voxel low
  on an axis where the location's fraction is 0.5 or more.
- The points of one instance are not joined. Where an instance is a line of points (a filament traced point by
  point), the label holds its points, or a ball at each, not the line between them. The tested file has one
  point per instance.
- Two points in one voxel: the lower `instance_id` keeps it and the other is not in the label (with a radius, it
  has no voxel nearer to it than to the first). Not seen in the tested file.
- A point just outside the volume refuses the whole file; there is no param to drop it.
- `instance_id + 1`, not `instance_id`: a consumer that wants the file's id subtracts 1.
- Only an MRC gives the grid. The portal's OME-Zarr copy of the tomogram, or a tomogram at another voxel
  spacing than the points', needs another snippet.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of points a tomogram has, slow for millions.

## Tested on

`examples/czcdp-10330-synaptosome-vesicle-synapsenet-cryoet.yaml`: run `24sep24a_Position_108`, the 4.99 Å
denoised tomogram (`mrc-http-3`, 370 x 1264 x 1264 float32, 0.499 nm), its vesicle mask (`mrc-http-3`, int8) and
its 43 instance points, no params. The record names URLs for this run only and the host has no directory index,
so the deposition's 69 other runs were not read.

- **The file**: 43 lines, all `instancePoint` with the keys `type`, `location`, `instance_id`; ids 0 to 42, each
  once, so the label's values are 1 to 43 on 43 voxels of 41 planes (z 46 to 356).
- **Frame**, against the run's mask MRC (downloaded whole, 591 MB, outside the harness). Points whose voxel is a
  mask voxel, of 43; the mask covers 2.1 % of the volume:

  | frame | points inside the mask |
  |---|---|
  | as read (z, y, x) | **42** |
  | y mirrored (`row = 1263 - y`) | 2 |
  | x mirrored | 5 |
  | z mirrored (`plane = 369 - z`) | 12 |
  | x and y swapped | 2 |

  The 43rd point (`instance_id` 24) is 5.8 voxels from the nearest mask voxel.
- **Where in a vesicle.** For the 35 points whose mask component stands alone (not merged with a neighbour, not
  cut by the volume's faces; a median of 84 voxels across), the marked voxel was compared with the component's
  centroid: 1.6 voxels from it on average (2.5 at most) with `floor`, 2.3 (3.1 at most) with the nearest voxel.
  The locations are not exactly the mask's centroids (they lie 0.3, 1.3 and 1.7 voxels above them in z, y and x
  on average), so this places the points at the vesicles' centres and does not decide between the two roundings.
- **Harness.** `smoke` ok from an empty cache, 3,151,388 bytes fetched: three 1 MiB blocks of the two MRCs (their
  headers, and the patch of raw and mask) and the 5,660 B points file; the one warning is the points label's
  dtype, which the record gives as `unknown`. `crop --n 4` of the example with three seeds made 12 crops;
  `verify` reports only `crop.json has no licence` (the Record block of the issue has no licence field). Every
  crop's `labels/auto_pred-vesicle-points.png` (16-bit) was compared with the file: it holds exactly the file's
  points of its box. In these 12 that is none, the aimed crops having landed on the mask. With the points as the
  raw's only label, three seeds made 12 crops of which 4 were placed on a point, holding `instance_id` 10, 34, 13
  and 3 as 11, 35, 14 and 4 at their voxels. With `radius: 6` beside the mask (one seed, 4 crops) one crop held a
  ball, all 109 of its pixels on mask pixels. With `radius: 40` all four held balls, and in the two `preview`
  overlays looked at each ball's outline is concentric with the outline of its vesicle's mask; of the ball pixels
  of each crop 7,642 of 7,642, 4,766 of 5,048, 885 of 1,397 and 0 of 49 are mask pixels. In the last two the ball
  is larger than what the mask has of the vesicle on that plane (a vesicle 65 voxels across, cut 23 planes from
  its centre; and one that the volume's last plane cuts short, 10 planes past the mask): a ball is a mark, not an
  extent.
- **Synthetic files** over the harness's local range server (41 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50 and 200 random points with shared
  ids; shared and skipped ids, two points in one voxel, and the same label whatever the order of the lines; both
  url orders; BOM, CRLF, blank lines and a missing final newline; an empty points file; ids of 65,535 and more;
  a big-endian header; a header without a cell; a server without Range; stored and deflated zip members; and
  every error named above but the 256 MiB limit.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
