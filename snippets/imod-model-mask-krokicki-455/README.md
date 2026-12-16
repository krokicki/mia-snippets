# imod-model-mask-krokicki-455

Draws objects of an IMOD binary model (`.mod`, `IMODV1.2`: the contour models 3dmod saves), or of several models
of one image, as one `zyx` uint8 mask of 0 and 1 on the models' own image grid. Supersedes `imod-model-mask`.
Written for EMPIAR-13028 (issue #455): cryo-electron tomograms of synaptosomes as MRC files, each with a model
that holds the plasma membrane, one object per synaptic vesicle, and other organelles.

## What imod-model-mask got wrong

`imod-model-mask` always takes row = ny - y. That is right for a TIFF raw, whose rows are stored top-down and
which 3dmod turns over when it loads it (its own example, EMPIAR-10553). An MRC file is stored bottom-up: IMOD's
y starts at its first stored row, and `mrc-http-3` returns rows in stored order, so there row = y. On an MRC raw
every label of `imod-model-mask` is mirrored in y. It has the right shape, so no check sees it: a reviewer of
EMPIAR-13028's crops found the membrane line running through the inside of the synaptosome and the vesicle
circles on plain ice.

Measured on `DA/0056_0` (raw through `mrc-http-3`, outlines through this snippet, planes z = 66, 75, ... 165).
The raw's 5 px box mean minus its 61 px box mean, in standard deviations of that plane, averaged over the
outline's voxels: membranes are dark, so a line on its membrane is clearly negative and one beside it near 0.

| class (objects) | `y_origin: top` (row = y) | `y_origin: bottom` (row = ny - y, as `imod-model-mask`) |
|---|---|---|
| plasma membrane (1) | -1.89 over 9822 voxels | -0.07 |
| vesicles (2-31) | -1.65 over 7928 voxels | -0.02 |
| side structures (32-34) | -1.87 over 1995 voxels | -0.02 |

Taking the raw's plane nz - 1 - z instead (the contours of z = 66, 72, ... 162, row = y) gives -0.55, -0.15 and
+0.02 against -1.97, -1.68 and -1.85 on plane z: the sections are not flipped.
An overlay of plane 128 shows the membrane line on the synaptosome's membrane and every vesicle on a vesicle.

So this snippet has no default for the row direction: the binding states it (`y_origin`), by the raw's format.

## What is drawn

Per chosen object, on section `k`:

| object | `draw: fill` (default) | `draw: outline` |
|---|---|---|
| closed, every contour on one section | inside of the contours of `k` (even-odd), or of the mesh's cut at `k` | the contours of `k` and the mesh's cut at `k`, as lines |
| open, every contour on one section | refused | the same lines; the mesh of such an object is a sheet and its cut a line |
| any contour running through z | refused | every contour as a 3D line; the mesh (a tube round each line) is not drawn |
| scattered points | refused | refused |

The mask is 1 where any chosen object of any model is drawn. An object without contours adds nothing and is
left out (the deposit has some, e.g. `DA/0092_2` object 23); if none of the chosen objects has a contour, the
open fails.

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are taken as pixel indices of that image: x in `[i, i+1)` is column `i`, and a point drawn on section `k` has
  z = `k` (a z is rounded as IMOD rounds it, `floor(z + 0.5)`). Smoke's label-against-raw shape check is the
  guard: bind a model only to the image it was drawn on. Several models must have the same dims.
- **Rows (`y_origin`).** `top`: row = y. `bottom`: row = ny - y. See above and under Params.
- **Between drawn sections (`between: mesh`).** A modeller draws or interpolates contours and `imodmesh` joins
  them into a surface, stored as `MESH` chunks. The triangles are cut by the plane z = `k` (a corner on the
  plane counts as above it), only the finest resolution the object has. On a section that carries contours the
  result is the union of the contours and the cut. Nothing is drawn beyond the first and last drawn section. An
  object without a mesh is drawn from its contours alone when every section of its z range carries one (all 14
  objects of `DA/0251_16`), and is refused when sections are missing, naming `between: none`.
- **Fill** is even-odd, per object: a pixel is 1 when its centre is inside an odd number of the closed lines, so
  a contour nested in another of the same object is a hole. Two objects that overlap are both drawn (union).
- **Lines** are sampled every half voxel of each segment's longest extent and mark the voxels they fall in; one
  voxel wide. Closed contours include their closing segment. Parts outside the image are left out.
- **Voxel size.** `None`: a model's `pixsize` and `zscale` are display settings; the raw states its own.
- **Access.** `file`: every model is read whole at open (0.5 to 19 MB in EMPIAR-13028) so that a param that does
  not fit can be answered with what the file holds. Reads cost no further bytes. An object far from the rows and
  section of a read is skipped, so a model of 618 objects costs what the objects under the box cost.

The opened array carries `objects` (per model url, number -> name of each object drawn) and `drawn_sections`
(per model url and object, the sections that carry a contour, as opposed to what the mesh joins).

## Params

- `objects` (always needed). The objects to draw into one mask, separated by commas. Each entry is
  - a 1-based number, as 3dmod and `imodinfo` number them (the order of the `OBJT` chunks): `3`;
  - a range of numbers: `2-31`;
  - a pattern of object names, with `*`, `?` and `[]` as in a glob, case-sensitive, matched against the whole
    name: `DA.001` (that name only), `*_SV.*`, `*.ves.*`. An entry of digits is always a number.

  With several urls the list holds for every model; or give one list per model, in the binding's url order,
  separated by `;` (`1,2;4`) when the models number or name a class differently. **How to choose it:** bind
  without it and run `harness smoke`. The error lists every object of every model: number, name, closed / open /
  scattered points, contours, the sections they are on (or that they run through z) and whether it has a mesh;
  a run of objects whose names differ only in their digits (one object per vesicle) is one row,
  `2-31: 30 objects 'DA.001_SV.001' .. 'DA.001_SV.030' closed, ...`. Names are per model and typed by the
  modeller: read them from each model's list, and say in `reasons` what each entry stands for. One binding entry
  per class.
- `y_origin` (always needed, no default): `top` or `bottom`. **How to choose it:** by the format of the raw the
  label pairs with, not by looking. `top` when the raw is an MRC file read in stored row order (`mrc-http-3` and
  the other MRC readers). `bottom` when the raw's rows are stored top-down: a TIFF, PNG or JPEG stack. Left out,
  the error says this. The wrong one gives a mask of the right shape, mirrored in y; the measurement above is
  how to check it.
- `draw`: `fill` (default) or `outline`. A contour drawn around a body (a vesicle, an organelle) is filled. A
  contour that traces a thin structure (a membrane) is that structure only as an outline; filled it is what the
  membrane encloses. Open objects, open contours and contours through z have no inside: the error for `fill`
  names the object.
- `between`: `mesh` (default) or `none`. `none` draws only the sections that carry a contour and leaves the rest
  0, which then means "not drawn", not background (the binding's reasons must say so).

A binding of `imod-model-mask` becomes one of this snippet by adding `y_origin: bottom` and `between: none`;
`object: N` becomes `objects: "N"`, and its `objects: "2,4"` for two urls becomes `"2;4"`.

## Tested on

`empiar-13028-cryo-et-da-glu-synaptosomes`, tomogram `DA/0056_0` (zyx 256 x 1024 x 1024, mode 0 with the IMOD
stamp, read by `mrc-http-3` as uint8) and its model (34 objects, image 1024 x 1024 x 256):

- `harness smoke` on the example: all three labels open with the raw's shape. `harness crop --n 8`: 8 crops, 4
  placed on annotations; their overlays show the lines on the membranes.
- The measurement in the table above, and the same reads through `harness describe --binding`: plasma membrane
  nonzero 0.091% at z = 76 and 0.110% at z = 128; vesicles 3 components at z = 76, 9 at z = 128, 1 at z = 179.
- A box read equals the same box of a whole-plane read; a z slice and a single row agree with it.

The deposit has 132 tomogram folders. Besides `DA/0056_0`, 13 models from its four groups (DA, GLU, DHS,
DA-PSD; 7 to 618 objects) were opened with every closed object filled and with every object outlined, with
`between: mesh` and `none`, and read on every 7th section of their z range: no read failed. What they hold that
`DA/0056_0` does not:

- Model dims equal the MRC's in all 14 (1024 x 1024 x 256, or 928 x 960 x 600), none has the flipped-y/z
  flag, and each model's `MINX` chunk states the pixel size and origin of its MRC header.
- Names differ from model to model: vesicles are `DA.001_SV.NNN`, `GLU.001_SV.NNN`, `DA.001.ves.NNN`,
  `GLUT.001.ves.NNN`, `INT.001_SV.NNN`; membranes `DA.001`, `GLU.001-POST.001`, `POST.001-GLU.001`,
  `DA.001.PM`; also `_AZ`, `.MVB.`, `_SIDE.`, `.weird.`. A pattern has to be read from each model's list.
- An open object (`GLU/0075_5` object 3, `GLU.001_AZ`) and a closed object with open contours (`DA/0109_8`
  object 1): `outline` only. Objects with sections that carry no contour (`GLU/0077_10`: 37 objects) need
  their mesh. Contours that reach past the image (five models) are cut at its edge.
- **`DA-PSD/0056_4.mod` is not on its tomogram's grid as deposited.** Its points span x 25..46, y 22..43 and
  z 301..310 of a 928 x 960 x 600 image, with contours at fractional z 0.064 apart: the coordinates of a
  synaptosome divided by the pixel size, 15.588. Its `MINX` chunk is the same as that of the other models of
  this size, so nothing in the file says how to undo it, and the snippet draws it as stored: a mask a few
  voxels wide. Do not bind this model.

Only `DA/0056_0` was compared with its raw. The row direction of the others rests on the format: all are MRC
files read by the same reader.

## Known limits

- One binary mask per binding entry. The snippet builds no instance ids, so a model's vesicles, one object each,
  come out as their union; vesicles that touch are one component.
- The mesh is the model's, not checked against its contours: one made before the contours were last edited is
  drawn as it is. Only triangle lists are read from a mesh (index commands -25 and -23, all that `imodmesh`
  writes); another command raises and names `between: none`. A mesh whose cut is not closed on some row raises
  on a `fill` read of that row rather than filling the row to the image's edge.
- Contour flags other than "open" are ignored: hand-drawn contours are not told from ones IMOD's interpolator
  generated (in `DA/0056_0` contours carry flags `0x0` and `0x20`).
- `MINX` (the model-to-image transform) is not applied. A model saved on a binned or sub-area load of the image
  has other header dims and fails the shape check; it is not rescaled.
- Models with the flipped-y/z flag are refused (`imod-model-mrc-grid-krokicki-272` draws those on an MRC
  tomogram), as are ASCII models and older binary versions.
- An object whose name is only digits cannot be chosen by name; use its number.
- `y_origin` is the binding's claim. The snippet reads only the model and cannot see the raw.

## Example

`examples/empiar-13028-cryo-et-da-glu-synaptosomes.yaml`: `DA/0056_0` with its plasma membrane as a line, its
30 vesicles and its 3 side structures filled. The binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
