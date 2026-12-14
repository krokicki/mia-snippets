# imod-model-mask-krokicki-467

Draws objects of an IMOD binary model (`.mod`, `IMODV1.2`: the contour models 3dmod saves), or of several models
of one image, as one `zyx` uint8 mask of 0 and 1 on the models' own image grid. Supersedes
`imod-model-mask-krokicki-455`: it draws every binding of that snippet exactly as it does, and adds one value of
`between`. Written for EMPIAR-13387 (issue #467): six electron tomograms of budding *Plasmodium* sporozoites as
MRC files, each with a model of 8 to 35 objects (plasma membrane, inner membrane complex, nuclear envelope,
rhoptries, mitochondria, centriolar plaques and others).

## What was wrong with the rejected crops

The rejected binding read the models with `imod-model-mask`, which always takes row = ny - y. That is right for a
TIFF raw. An MRC file is stored bottom-up, IMOD's y starts at its first stored row and `mrc-http-3` returns rows
in stored order, so on an MRC raw row = y and every label of `imod-model-mask` is mirrored in y: a mask of the
right shape whose lines run beside and across the membranes, which is what the reviewer saw in every crop.
`imod-model-mask-krokicki-455` already has the remedy, the param `y_origin`, kept here unchanged.

Measured on all six pairs, raw through `mrc-http-3`, membrane outlines through this snippet. The statistic is the
raw's 5 px box mean minus its 61 px box mean, in standard deviations of that plane, averaged over the outline's
voxels: membranes are dark, so a line on its membrane is clearly negative and one beside it near 0.

| tomogram and model | objects | planes | `y_origin: top` (row = y) | `bottom` (as `imod-model-mask`) |
|---|---|---|---|---|
| 8A `Tomo_WT_Initiation` | 1, 6, 3, 8, 4, 10 | z 112, 162, 212, 261, 311 | -0.79 over 11211 voxels | +0.01 |
| 8B `Tomo_WT_elongation` | 1, 7, 6 | z 296, 348, 372, 420, 485 | -1.74 over 13533 | +0.04 |
| 8C `Tomo_SFA1KO_initiation` | 2, 1 | z 74, 134, 173, 224, 274 | -1.16 over 49284 | -0.02 |
| 8D `Tomo_SFA1KO_elongation_bin` | 4 | z 101 (3 px minus 41 px box) | -1.59 over 5250 | -0.08 |
| 8E `Tomo_SFA2KO_initiation_old` | 1, 2, 4 | z 64, 99, 144, 189, 234 | -1.28 over 41872 | -0.03 |
| 8F `Tomo_SFA2KO_elongation` | 1, 6, 9 | z 127, 253, 379, 508, 628 | -0.63 over 40602 | -0.02 |

Nothing else is off. Shifting the lines by every multiple of 4 px up to 80 px in x and y, the darkest position
is 0, 0 in 8A, 8B, 8C and 8E and 4 px in y in 8F. The sections are not mirrored (8A with the raw's plane
nz - 1 - z: -0.12). Each model's `MINX` chunk carries the origin and pixel size of its MRC header, and no model
has the flipped-y/z flag. 8D was checked section by section: of the 102 drawn sections 11..376 of
objects 4 and 7 with 300 or more line voxels, the plane of the bin tomogram that is darkest under the lines is
the section itself for 64 and within 2 planes of it for 34 more (-0.5 to -1.7 sd on the own plane). Of the other
four, z = 56 and 58 are as dark on their own plane within 0.1 sd, and two short ones are not clearly on theirs:
z = 165.25 (446 line voxels, +0.16 sd) and z = 376 (315 voxels, -0.21 sd).

## What imod-model-mask-krokicki-455 could not read

A modeller draws every 2nd to 5th section and has `imodmesh` join the contours of an object into a surface.
`-455` draws the sections between from that mesh (`between: mesh`) and refuses an object that has undrawn
sections and no mesh, naming `between: none`, which uses no mesh at all. In EMPIAR-13387 most classes are several
objects of which only some were meshed (8A: the inner membrane complex of one bud has a mesh, that of the next
has contours on 52 of 252 sections and none). A binding may name a label key once per raw, so such a class is one
entry, and with `-455` it either lost the meshes of all its objects or left objects out. `between: mesh-if-any`
draws each object by what it has.

The meshes are worth keeping: on sections that only the mesh joins, the lines are still on the membranes.

| label | on drawn sections | on sections only the mesh joins |
|---|---|---|
| 8A plasma membrane (1, 6) | -0.95 over 9123 voxels | -0.95 over 5511 |
| 8B plasma membrane and IMC (1, 7) | -1.80 over 22431 | -1.32 over 18511 |
| 8E plasma membrane (1) | -1.49 over 17572 | -0.80 over 14140 |

## What is drawn

Per chosen object, on section `k`:

| object | `draw: fill` (default) | `draw: outline` |
|---|---|---|
| closed, every contour on one section | inside of the contours of `k` (even-odd), or of the mesh's cut at `k` | the contours of `k` and the mesh's cut at `k`, as lines |
| open, every contour on one section | refused | the same lines; the mesh of such an object is a sheet and its cut a line |
| any contour running through z | refused | every contour as a 3D line; the mesh (a tube round each line) is not drawn |
| scattered points | refused | refused |

The mask is 1 where any chosen object of any model is drawn. An object without contours adds nothing and is left
out; if none of the chosen objects has a contour, the open fails.

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are pixel indices of that image: x in `[i, i+1)` is column `i`, and a point drawn on section `k` has z = `k`
  (a z is rounded as IMOD rounds it, `floor(z + 0.5)`). Smoke's label-against-raw shape check is the guard: bind
  a model only to the image it was drawn on. Several models must have the same dims.
- **Rows (`y_origin`).** `top`: row = y. `bottom`: row = ny - y.
- **Between drawn sections (`between`).** `mesh`: the triangles of the object's `MESH` chunks are cut by the plane
  z = `k` (a corner on the plane counts as above it), only the finest resolution the object has; on a section that
  carries contours the result is the union of the contours and the cut; nothing is drawn beyond the first and
  last drawn section. `mesh-if-any`: the same for each object that has a mesh, contours only for one without.
  `none`: contours only, for every object.
- **Fill** is even-odd, per object, by pixel centres. Two objects that overlap are both drawn (union).
- **Lines** are sampled every half voxel of each segment's longest extent; one voxel wide. Closed contours
  include their closing segment.
- **Outside the image.** Parts of a line outside the image are left out, and a section the image does not hold
  is not drawn. 8D's model has 21 drawn sections of object 4 and 4 of object 5 at z 383..423, beyond the 382
  sections of the tomogram it was drawn on: that end of the cell is not in the deposited file.
- **Voxel size.** `None`: a model's `pixsize` and `zscale` are display settings; the raw states its own.
- **Access.** `file`: every model is read whole at open (6.8 to 16.7 MB here) so that a param that does not fit
  can be answered with what the file holds. Reads cost no further bytes.

The opened array carries `objects` (per model url, number -> name of each object drawn), `drawn_sections` (per
url and object, the sections that carry a contour), `sparse` (per url, the objects whose sections between drawn
ones stay 0: no mesh, or `between: none`) and `outside` (per url and object, how many drawn sections the image
does not hold).

## Params

- `objects` (always needed). The objects to draw into one mask, separated by commas: a 1-based number as 3dmod
  and `imodinfo` number them (`3`), a range (`2-31`), or a pattern of object names with `*`, `?`, `[]`,
  case-sensitive, matched against the whole name (`*_SV.*`). An entry of digits is always a number. With several
  urls the list holds for every model, or give one list per model in url order, separated by `;`.
  **How to choose it:** bind without it and run `harness smoke`. The error lists every object of every model:
  number, name, closed / open / scattered points, contours, the sections they are on (or that they run through
  z) and whether it has a mesh. Names are typed by the modeller and differ from model to model (here `nuc`,
  `nucl 2`, `inner nucleus membrane left`, `CP 3`, `cp 9`): read them from each model's list, leave out what a
  name disowns (`measure`, `Apicoplast wrong`, `maybe rhoptries`), and say in `reasons` what each entry stands
  for. One binding entry per class.
- `y_origin` (always needed, no default): `top` or `bottom`. **How to choose it:** by the format of the raw the
  label pairs with, not by looking. `top` when the raw is an MRC file read in stored row order (`mrc-http-3` and
  the other MRC readers). `bottom` when the raw's rows are stored top-down: a TIFF, PNG or JPEG stack. Left out,
  the error says this. The measurement above is how to check it.
- `draw`: `fill` (default) or `outline`. A contour drawn around a body (a rhoptry, a mitochondrion) is filled. A
  contour that traces a thin structure (a membrane, a microtubule) is that structure only as an outline. Open
  objects, open contours and contours through z have no inside: the error for `fill` names the object, and the
  object list says `open` or `closed`.
- `between`: `mesh` (default), `mesh-if-any` or `none`. **How to choose it:** leave it out. If the open fails
  because a chosen object has undrawn sections and no mesh, the error names that object; set `mesh-if-any` when
  other objects of the entry have meshes (the object list says `with mesh` / `no mesh`), `none` when none has.
  With either, a section left 0 means "not drawn", not background: say so in `reasons`, with the objects the
  array lists as `sparse`.

A binding of `imod-model-mask-krokicki-455` is one of this snippet unchanged.

## Tested on

`empiar-13387-plasmodium-sporozoite-budding-et`, all six tomograms (zyx 384 x 3068 x 2986 down to
382 x 1274 x 1282, mode 0 with the IMOD stamp, read by `mrc-http-3` as uint8) and their models, 36 labels:

- `harness smoke` on the example: every label opens with its raw's shape, no errors.
- `harness crop --n 12`: 12 crops, 6 placed on annotations; the overlays show the lines on the membranes and
  round the organelles.
- Every label read on every 4th section of its z range (all rows): no read raised, values 0 and 1. A 256 x 256
  box and a single row equal the same part of the whole plane. The 26 labels with `between: mesh` or `none`
  equal what `imod-model-mask-krokicki-455` draws for the same params, on four sections each.
- The measurements in the tables above.

## Known limits

- One binary mask per binding entry: no instance ids, and objects of a class that touch are one component.
- The models annotate the budding cells of interest, not the whole tomogram: a crop elsewhere shows membranes
  with no label.
- `mesh-if-any` mixes two kinds of object in one mask: continuous in z where there is a mesh, drawn sections
  only where there is none. `sparse` says which; the mask does not.
- The mesh is the model's, not checked against its contours: one made before the contours were last edited is
  drawn as it is, and it interpolates straight between drawn sections (see the second table). Only triangle
  lists are read (index commands -25 and -23, all that `imodmesh` writes); another command raises and names
  `between: none`. A mesh whose cut is not closed on some row raises on a `fill` read of that row.
- Contour flags other than "open" are ignored: hand-drawn contours are not told from interpolated ones.
- `MINX` (the model-to-image transform) is not applied. A model saved on a binned or sub-area load of the image
  has other header dims and fails the shape check; it is not rescaled. 8D's model, at twice its coordinates,
  does not lie on the unbinned `Tomo_SFA1KO_elongation.mrc`, which is a different cut of the volume.
- Models with the flipped-y/z flag are refused (`imod-model-mrc-grid-krokicki-272` draws those), as are ASCII
  models and older binary versions. An object whose name is only digits cannot be chosen by name.
- `y_origin` is the binding's claim. The snippet reads only the model and cannot see the raw.

## Example

`examples/empiar-13387-plasmodium-sporozoite-budding-et.yaml`: the six tomograms and their models, five to seven
classes each. The binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
