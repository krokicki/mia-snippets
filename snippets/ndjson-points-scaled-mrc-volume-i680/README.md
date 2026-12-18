# ndjson-points-scaled-mrc-volume-i680

A label only. Reads the points of one **CryoET Data Portal points file** and marks them on the grid of an **MRC
tomogram**, as a `zyx` instance label of the tomogram's shape, each point holding its number in the file. The
tomogram may be one of **another voxel spacing** than the one the file's locations are counted in: `scale` says how
many of its voxels one unit of location is. Written for portal dataset 10445 (the public test set of the CryoET
Object Identification Challenge), whose files are

```
10445/<run>/Reconstructions/
  VoxelSpacing10.012/Tomograms/102/<run>.mrc, <run>.zarr          float32, zyx 184 x 630 x 630, 10.012 A
  VoxelSpacing4.990/Annotations/100/membrane-1.0_segmentationmask.zarr   int8, 368 x 1260 x 1260
  VoxelSpacing4.990/Annotations/101/ferritin_complex-1.0_point.ndjson    this snippet
```

and whose points file is one JSON object per line:

```
{"type": "point", "location": {"x": 81.86380761523044, "y": 1025.3900200400801, "z": 332.053627254509}}
```

A points file holds positions, not voxels: it says where the centre of a particle is, not which voxels it covers.
There is no tomogram at the spacing the points are filed under, so they have to be laid on the 10.012 A one.

`ndjson-points-mrc-volume-krokicki-35` reads the same lines but has no scale (38 of these 40 points are outside
the tomogram for it); `ndjson-instance-points-mrc-volume-i416` has a scale but reads `instancePoint` lines only.

## Urls

Two, in either order, told apart by their first bytes: the points file (text that starts a JSON object, or an
empty file) and the MRC tomogram the label is laid on, the MRC of the raw the label pairs with (the portal ships
it beside the OME-Zarr copy, same grid). Plain URLs or zip members; no globs. Of the MRC only the 1024-byte header
is read (one range request of `io`'s 1 MiB block; a server without Range has the file staged whole), for
`nx, ny, nz` and the voxel size. The points file is read whole at open (4,200 B here).

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the MRC header. `uint16` (`uint32` from 65,536 points). Access `plane`:
  a plane costs no bytes once the file is open, so the harness can search a whole plane for a point. `read`
  paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; point `k` holds `k`, its 1-based number among the file's points (blank lines are
  not counted; the tested file has none, so `k` is the line number). The file has no ids of its own, and ids
  restart in every file. Background means "no centre here": every voxel of a particle but one is background.
- **Voxel size**: the MRC header's (cell / m, A to nm), because the label is on that tomogram's grid; `None` when
  the header's cell is 0. The points file states none.
- **Which lines.** Objects whose `type` is `point` or `orientedPoint`, with a `location` of three finite numbers.
  `xyz_rotation_matrix` and other keys are not read.

## Where a point goes

| voxel index | from | |
|---|---|---|
| plane `z` | `floor(location.z * scale + 0.5)` | the nearest voxel on every axis: a whole number is a voxel's centre |
| row `y` | `floor(location.y * scale + 0.5)` | **counted from the first row the MRC stores**, i.e. row `y` of the array `mrc-http-3` returns for the MRC and `ome-zarr2-http-i381` for the zarr; no flip |
| column `x` | `floor(location.x * scale + 0.5)` | |

The file does not say this. The frame and the scale were measured on the tested run (below). Whether a whole
number is a voxel's centre or its corner could not be measured (half a voxel on particles 12 voxels across); the
nearest voxel is what `ndjson-instance-points-mrc-volume-i416` measured on another deposition of the portal.

## Params, and how each is chosen

No param is needed to read a file whose locations are in voxels of the bound tomogram, and none needs
`harness describe`.

- `scale` (optional, a number > 0, default 1): voxels of the bound tomogram per unit of the file's locations.
  **On the portal it is the quotient of two voxel spacings: the one the points file is filed under
  (`.../VoxelSpacing<a>/Annotations/...` in its URL) over the tomogram's (`.../VoxelSpacing<b>/Tomograms/...` in
  its URL, and cell / n of its MRC header): `a / b`.** For dataset 10445 that is 4.99 / 10.012 = **0.4984019**.
  It is 1, and left out, when both are under the same spacing. Where the two are not the same and `scale` is
  absent, points beyond the volume are refused, and the error gives the grid, the span of the file's locations
  and, for portal URLs, this quotient worked out from the points URL and the MRC header.

  **Do not take it from the ratio of two grids.** In 10445 the membrane mask filed under the same
  `VoxelSpacing4.990` is 1260 x 1260 x 368, exactly twice the tomogram, which suggests 0.5. That is right for the
  mask and wrong for the points: the mask is a 2x grid of the 10.012 A tomogram (5.006 A voxels, whatever its
  directory and metadata say; measured below), while a point's location is its position in Angstrom divided by
  4.99. Every one of the file's 120 coordinates times 4.99 is a number of four decimals to within 1.5e-8 (line 1:
  408.5004, 5116.6962, 1656.9476), and a tomogram voxel is 10.012 A. With 0.5 every point is 0.32 % too far from
  the origin, up to 2 voxels in x and y here, and nothing refuses it: all 40 are still inside the volume.
- `radius` (optional, voxels of the bound tomogram, default 0). 0: a point is its one voxel. `r > 0`: every voxel
  whose distance to a point's voxel is `<= r` holds that point's id, a ball `2r + 1` voxels across cut at the
  volume's faces; a voxel in reach of several points takes the nearest, the lower id of two equally near. The
  file gives a position and **no size**, so a ball is the binding's choice of a mark that can be seen or trained
  on, not the particle's extent; it is chosen by a person or from the record (an apoferritin shell is about
  12 nm across, 12 voxels here), not from the file. Round only where the voxels are cubic (they are here). A
  value that is not a whole number `>= 0` raises.

## Refused, at open

The whole points file is checked at open, and each error names the file and the line:

- a point outside the tomogram after scaling (`z`, `y` or `x` index outside `nz, ny, nx`): the error gives the
  grid, the first such point, the range of the file's locations on each axis and, when the points URL has a
  `VoxelSpacing<a>` directory, the scale that `a` and the MRC header's voxel size give;
- a line that is not JSON, or a point without finite numbers `x`, `y`, `z` in `location`;
- a line of another `type` (the portal's `instancePoint`, a segmentation mask's metadata, ...): the error lists
  the types the file has with their line counts, and names the snippet that reads `instancePoint`;
- urls that are not exactly one points file and one MRC (the error shows how each starts); an MRC whose mode is
  not 0, 1, 2, 6 or 12 or whose axis order is not 1 2 3 (what `mrc-http-3` reads); a points file over 64 MiB;
  a `scale` that is not a number `> 0`.

## Binding it

One label per points file: `urls` the ndjson and the MRC of the run's tomogram, `pairs_with` that tomogram's raw
(read from the MRC with `mrc-http-3` or from its OME-Zarr copy with `ome-zarr2-http-i381`: same grid),
`segmentation_type: instance` (each point its own id; the binding schema has no points type), `scale` as above.
With `radius` 0 a 256 x 256 crop holds at most a few marked voxels and most planes hold none: this run has 40
marked voxels, on 29 of its 184 planes.

## Known limits

- `scale` is not checked against anything when the scaled points fit the volume: 0.5 passes here and is wrong,
  and points of a coarser spacing laid on a finer tomogram without `scale` are all inside it. The URL's
  `VoxelSpacing` directory is only read for the hint of the out-of-volume error, never to scale.
- Half a voxel of uncertainty (centre or corner of a voxel at a whole number), and z was not measured at all:
  the particles are smeared along z and the two scales differ by half a voxel at most along it (the file's z
  ends at 332), so only x and y tell 0.4984 from 0.5.
- `scale` was measured on one run, TS_100_3, and one object, ferritin. The other runs and the five other objects
  (Annotations/102-106) are written by the same ingestion, but their files were not read: the record names this
  URL only and the host has no directory index.
- One scale for the three axes; a tomogram whose voxels are not cubic needs another snippet.
- Two points in one voxel: the lower id keeps it and the other is not in the label (with a radius, it has no
  voxel nearer to it than to the first). Not seen in the tested file.
- A point just outside the volume refuses the whole file; there is no param to drop it.
- Only positions: orientation matrices are dropped, and an `instancePoint` file is refused.
- Only an MRC gives the grid; `orientedPoint` lines were read on synthetic files only.
- The points are kept in memory and a read looks at each point near its region, in a Python loop: fine for the
  thousands of picks a tomogram has, slow for millions.

## Tested on

`examples/czii-10445-cryoet-public-test.yaml`: run `TS_100_3`, level 0 of the denoised 10.012 A tomogram's
OME-Zarr (`ome-zarr2-http-i381`, 184 x 630 x 630 float32, 1.0012 nm), level 1 of its membrane mask (same snippet,
int8) and its 40 ferritin points with `scale: 0.4984019`. The tomogram's MRC (292 MB) was downloaded once for the
measurements below; the snippet reads only its header.

A **blob score** stands in for "there is a particle here": the mean of the 9 x 9 x 9 voxels around a voxel minus
the mean of the 21 x 21 x 21 around it, in standard deviations of that difference over the volume. Protein is
dark, so a particle scores negative: 2.7 % of the volume is below -2 and 7.6 % below -1, and random voxels
average -0.03.

- **Scale.** Mean score at the 40 points' voxels, for one scale on all axes:

  | scale | 0.494 | 0.496 | 0.497 | 0.498 | **0.4984** | 0.499 | 0.500 | 0.502 | 0.504 |
  |---|---|---|---|---|---|---|---|---|---|
  | mean score | -1.60 | -2.44 | -3.09 | -3.61 | **-3.65** | -3.35 | -2.54 | -1.30 | -0.64 |

  Scaling one axis and keeping the two others at 0.4984 (scores interpolated between voxels), x is best at 0.498 (-3.57, against -2.77 at 0.500)
  and y at 0.498 (-3.56, against -3.20); z does not tell (-3.59 at 0.498, -3.54 at 0.500). At 0.4984019,
  33 of the 40 marks score below -2 and 38 below -1; at 0.5, 23 and 31, and 0.5 does as well as it can only
  when shifted by -1.5 voxels in x and in y. Drawn on the tomogram, the marks at 0.4984 are in the hole of
  ring-shaped particles about 12 voxels across (apoferritin shells); at 0.5 they are displaced towards the
  ring's lower right (larger y and x).
- **Frame**, at 0.4984: as read -3.65; y mirrored (`row = 629 - y`) 0.04; x mirrored -0.01; z mirrored -1.05;
  x and y swapped -0.07.
- **Half a voxel.** Shifting the scaled locations along x: -3.60 at -0.5, -3.58 at 0, -3.37 at +0.5; along y:
  -3.56, -3.58, -3.48. `floor(v)` in place of the nearest voxel gives -3.75 and 37 of 40 below -1. Not decided.
- **The membrane mask is on another scale than the points**, though filed under the same directory: the 43,991
  voxels of its level 1 (184 x 630 x 630, stated 9.98 A), their indices multiplied by a factor, against a finer
  score of the tomogram (3-voxel box minus 15-voxel box): 0.9968 (= 9.98 / 10.012) -0.71; 1.000 -0.84; 1.002
  -0.87; 1.0032 -0.86; 1.005 -0.71. The mask lies on the tomogram's grid (factor 1), so its level 0 is a 2x grid
  and its level 1 pairs with the raw voxel for voxel, as the example binds it.
- **Through the snippet.** 40 marked voxels, ids 1 to 40, on 29 planes; the first points land on (z, y, x) =
  (165, 511, 41), (165, 507, 53), (49, 511, 304). Without `scale` the error reads: "38 of its 40 points lie
  outside the 630 x 630 x 184 voxels (x, y, z) of ...TS_100_3.mrc, the first on line 1: x 81.8638, y 1025.39,
  z 332.054; the file's locations span x 71.7751 to 1208.92, y 173.128 to 1157.2, z 19.6188 to 332.054. ... The
  points file's url is under VoxelSpacing4.990: the portal counts a location in units of that spacing (4.990 A)
  and the tomogram's voxels are 10.012 A by its header, so scale = 4.990 / 10.012 = 0.4984019."
- **Harness.** `smoke` ok from an empty cache, 45,391,256 bytes fetched; shapes 184 x 630 x 630 for the raw and
  both labels; the one warning is this label's dtype, uint16, where the record gives the ndjson's as float64
  (its coordinates). `crop --n 4` with seeds 1, 2 and 3 made 4 crops each (220 to 253 MB fetched: the harness
  searches label planes for annotation). Two of the twelve hold a point, each at the voxel the file gives:
  value 25 at pixel (136, 190) of the 16-bit `labels/unknown-ferritin_complex-points.png` of plane 98, box
  y 335, x 299, which is voxel (98, 471, 489); value 35 at voxel (92, 295, 528). `verify` reports only
  `crop.json has no licence`: the Record block of the issue has no licence field. (With the raw bound by its
  directory URL, as in the issue's draft, it also reported `crop.json has no source validators`; the example
  binds the level's `.zarray` object, as `ome-zarr2-http-i381`'s README advises.)
- **Synthetic files** over the harness's local range server (12 tests, not part of this directory since a
  snippet PR adds nothing outside it): the whole array and any region (ints, slices, steps, reversed, empty)
  against an independent painting of the volume, for radius 0, 1, 2, 5 and 50 with 60 points at scale 0.5;
  scales 1, 4.99 / 10.012 and 1 / 3; both url orders; `orientedPoint` lines; BOM, CRLF, blank lines and a
  missing final newline; an empty points file; two points in one voxel; more than 65,535 points; a big-endian
  header and one without a cell; that only one block of the MRC is fetched; a server without Range; stored and
  deflated zip members; and every error named above, with the scale hint for cubic, non-cubic and unstated
  voxel sizes and for a URL without a `VoxelSpacing` directory.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
