# imod-models-mrc-grid-i532

A label only. Draws objects of one or several IMOD binary models (`IMODV1.2`, what 3dmod saves) as one `zyx`
uint8 mask of 0 and 1 on the grid of the MRC volume they were drawn on: the contours as lines one voxel wide,
and between the drawn sections the cut of the model's own meshes, so a traced membrane is a continuous line on
every stored plane. Written for EMPIAR-13540 (issue #532), where neither IMOD snippet could read 7 of 16 models.
It draws an ordinary model exactly as `imod-model-mesh-lines-krokicki-242` does with `draw: outline` and its
default `y_origin: top`, and adds two things:

- **Models with the flipped-y/z flag**, placed on the stored grid of their volume (below).
- **Several models of one image in one mask**, each with its own object numbers.

## Urls

The IMOD models of one image **and the MRC volume they were drawn on**, in any order: the files are told apart
by their first 8 bytes (`IMODV1.2` or not). The volume is the raw the label pairs with; only its 1024-byte
header is read, for the grid (`nx, ny, nz` -> shape `(nz, ny, nx)`, as `mrc-http-3` opens it), the voxel size
(cell / samples, as `mrc-http-3` computes it) and the tilt angles IMOD keeps there. The models are read whole at
open (4 KB to 37 MB in the tested dataset) so that a param that does not fit can be answered with what they
hold; reads cost no further bytes (`access: file`).

## How a model is placed on the volume

Decided per model from three things the files state, and refused when they do not agree:

1. **The model's flip flag** (model flags bit 16). 3dmod sets it when the model was drawn on a volume loaded
   with `-Y`: a tomogram as Tilt writes it, stored with xz sections (x, thickness, y), shown with y and z
   exchanged. The model's header dims and points are then the display's: x, y, z = stored x, stored z, stored y.
   The snippet exchanges y and z back. Without the flag the points are the stored image's.
2. **The rotation of the image the model was saved on** (the `MINX` chunk's current rotation) **against the
   volume's own** (current tilt angles, bytes 184..195 of a header with the IMOD stamp). Tilt writes (90, 0, 0);
   `clip rotx` / `trimvol -rx`, which turns the volume so that its sections are xy planes, makes them (0, 0, 0).
   Equal angles: the points are the volume's. Model (90, 0, 0) and volume (0, 0, 0): the volume was rotated by
   -90 degrees about x after the model was saved, and the points are rotated with it: new y = old z, new z =
   (old rows) - old y. That is what 3dmod does when it loads such a model on the rotated volume.
3. **The two grids.** After 1 and 2 the model's image must be the volume's `nx, ny, nz`. Otherwise the error
   states both grids, both angle triples and what is read. When the model has no `MINX` chunk or the MRC no IMOD
   stamp, there is nothing to compare in 2 and the grids alone must agree (as stored, or exchanged by the flag).

So the layout is not assumed from the flag. In the tested dataset:

| model | flag | model image x, y, z; saved on | volume x, y, z; angles | placed |
|---|---|---|---|---|
| CLDN15 P1-P7, P9-P11 | no | = volume; (0, 0, 0) | xy sections (label `clip: rotx`; P2 has none); (0, 0, 0) | as stored |
| CLDN15 P8, qKO P2-P4 | yes | 4092, 5760, 1134 (960, 1200, 1820); (90, 0, 0) | 4092, 1134, 5760; (90, 0, 0) | y and z exchanged: contours lie on the volume's xz planes |
| qKO P1 | yes | 4092, 5760, 1248; (90, 0, 0) | 4092, 5760, 1248; (0, 0, 0), label `clip: rotx` of July 2025 after a reconstruction of February | exchanged, then rotated: stored section = 1247 - model z |

qKO P1 is the case to note: model dims and volume dims are equal, yet the model is **not** on that grid as it
is written. Reading it directly puts every membrane on the section mirrored through the middle of the volume.

**Half voxels.** IMOD counts x and y from a pixel's edge (pixel `i` is `[i, i+1)`) and z from a section's
middle (a point on section `k` has z = `k`). A flipped model's z is a row of the stored image. The models here
write it in two ways, each within 0.01 for every point: `k + 0.5` (CLDN15 P8, qKO P2, P3: the stored image's
coordinates with y and z exchanged) and `k` (qKO P1, P4: the display's own). When the larger part of a flipped
model's contour points have a z nearer a whole number than a half, half a voxel is added to z and taken from y;
either way a contour of display section `k` lands in stored row `k`. Which of the two a file means is an
inference from its numbers; it moves the mask by at most one voxel.

## What is drawn

On stored section `k`, for every chosen object, the union of:

- **its contours**, as lines through the volume, sampled every half voxel of each segment's longest extent and
  marking the voxels they fall in. For a flipped model these lie on xz planes, so a stored section holds the
  few voxels where each contour crosses it. A closed object's contours include the closing segment;
- **its mesh's cut** by the plane of section `k` (`between: mesh`): the triangles of the object's finest `MESH`
  chunks that the plane crosses, each cut to a segment, drawn the same way. A corner on the plane counts as
  above it. For a flipped model this is what makes a line at all: on plane 2880 of CLDN15 P8 the contours alone
  are 124 voxels on 60 rows, with the mesh 1624 voxels on 549 of the 621 rows between the first and last
  contour (the rest is where the model's own mesh has gaps).

An object whose contours all run through z (a traced filament) is its lines; its mesh, a tube, is not drawn.
Scattered-point objects and objects without contours are refused. Nothing is filled: this snippet draws lines.
`voxel_size_nm` is the volume's; a model's `pixsize` is a display setting. The opened array carries
`object_names` and `placed` (per model url, how it was put on the grid).

## Params

- `objects` (str): the 1-based numbers of the objects to draw, as 3dmod numbers them. One model: `"2,3"`.
  Several models: one entry per model, separated by `;`, each `<end of the model's url>:<numbers>`, e.g.
  `"P2_seg_1.mod:1; P2_seg_2.mod:1"`; an entry's key must be the end of exactly one model url, so it does not
  depend on the order of the urls. Leave the param out, or give something that does not fit, and the error
  lists every model with its image dims, its flip flag and every object: number, name, closed / open /
  scattered points, contours, the model sections they are on, and whether it has a mesh. Nothing else is needed
  to choose; say in `reasons` which name each number is. One label per class; several objects or models in one
  label only where they are one class.
- `between` (str): `mesh` (default) or `none`. `none` draws the contours alone; every other voxel is 0, which
  then means "not drawn", not background (the binding's reasons must say so). It is needed for an object
  without a mesh, and the error for that names it.

## Known limits

- Lines one voxel wide: the traced line of a membrane, not its thickness. No fill; a body to be filled on an
  unflipped model is `imod-model-mesh-lines-krokicki-242`'s `draw: fill`.
- The raw must be an MRC read in stored row order with `mapc/mapr/maps` 1 2 3 (`mrc-http-3`). Row = y: for a
  raw stored top-down (TIFF) the mask would be mirrored, and this snippet has no param for it.
- Two orientations are read: the volume as the model saw it, and the volume rotated by `clip rotx` since. A
  volume flipped (`clip flipyz`) or rotated otherwise after the model was saved is refused when its header
  angles say so, and cannot be told when they do not: the grid check is then the only guard, and it passes for
  a mirrored model.
- An unflipped model saved before a `clip rotx` takes the same rotation by the same code; no file of the tested
  dataset is such a model.
- `MINX` scale and translation are not applied: a model of a binned or cut-out load has other dims and is
  refused, not rescaled.
- The mesh is the model's, not checked against its contours, and only triangle lists are read from it (index
  commands -25 and -23, all that `imodmesh` writes).
- ASCII models and older binary versions are refused.

## Tested on

`empiar-13540-claudin15-tight-junction-cryoet`: all 16 models of the dataset on their 15 tomograms (`harness
smoke`: 17 raws, 15 labels, every label shape equal to its raw's; 142.6 MB fetched), CLDN15 P4 (ordinary)
before CLDN15 P8 (flipped) in one process.

- **Ordinary models.** CLDN15 P4, objects 1,2, planes 188, 300, 431, 559 and 700: the same voxels as
  `imod-model-mesh-lines-krokicki-242` with `draw: outline` (5678, 6320, 8035, 7523 and 0 of them).
- **Flipped, volume as the model saw it (CLDN15 P8).** Raw (9 x 9 mean minus 65 x 65 mean, in standard
  deviations of that image) under the lines of objects 2,3 on stored planes 1500 and 4000: -0.38 and -0.27 as
  placed; +0.00 and +0.12 with the stored y mirrored, +0.20 and +0.17 with z mirrored, -0.05 and -0.06 with
  both. Membranes are dark; only the placement used puts the lines on them.
- **Flipped, volume rotated since (qKO P1).** The volume is noise at full resolution (int16 clipped at both
  ends, neighbouring pixels uncorrelated), so the test smooths more: row means removed, 49 x 49 mean minus
  257 x 257 mean, rows 500..3499 of stored planes 500 and 800, objects 1,2. As placed -0.34 and -0.26; read
  directly (section = model z) +0.05 and +0.12; y mirrored +0.02 and +0.00; both -0.10 and -0.05. With 25 x 25
  minus 129 x 129: -0.10 and -0.10 as placed against +0.12 and +0.15 read directly.
- **Two models (CLDN15 P2).** `objects: "P2_seg_1.mod:1; P2_seg_2.mod:1"` on plane 610: 12082 voxels, the
  union of the two models opened alone (5526 and 6556).
- **Reads.** A 256 x 256 window of CLDN15 P8 plane 2880 equals the crop of the whole plane, and the same plane
  out of a 3D read. Every 240th plane of P8 holds 147 to 2125 line voxels.
- **Cost.** The first read prepares the chosen objects: 0.3 s for CLDN15 P8, 8 s for qKO P2 and P3 (37 and
  22 MB, up to 600,000 triangles per object); a further whole plane takes 10 ms.
- **Errors**: no `objects`, bare numbers for two models, an empty object, an object without a mesh (CLDN15
  P9), a model with another tomogram's volume, and no volume among the urls each name what the files offer.

Not tested against pixels: qKO P2-P4 (placed as CLDN15 P8 is, by the same flag, angles and grids), and the
half-voxel rule above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
