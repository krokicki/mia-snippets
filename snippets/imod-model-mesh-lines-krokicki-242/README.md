# imod-model-mesh-lines-krokicki-242

Draws objects of one IMOD binary model (`IMODV1.2`: what 3dmod saves, whatever the file is called) as a `zyx`
uint8 mask of 0 and 1 on the model's own image grid. Written for EMPIAR-12955 (issue #242), whose
"segmentation .mrc" is such a model beside an MRC tomogram. It does three things `imod-model-mask` does not:

- **The sections between drawn ones are filled from the model's meshes.** A modeller draws a contour every few
  sections and lets `imodmesh` join them into a surface, stored in the model as `MESH` chunks. This snippet cuts
  those triangles at every section, so an object is continuous in z. Without that, a section that carries no
  contour reads as background inside the object.
- **Contours that run through z are drawn as 3D lines** (traced filaments: microtubules), one voxel wide.
- **Several objects of one model make one mask** (`objects: "13,14,15,16"`), from one url.

It reads one url, the model. The model is read whole at open (17.7 MB for the tested one) so that a param that
does not fit can be answered with what the file holds; reads cost no further bytes (`access: file`).

## What is drawn

Per object, on section `k`:

| object | `draw: fill` (default) | `draw: outline` |
|---|---|---|
| closed, every contour on one section | inside of the contours of `k` (even-odd), or of the mesh's cut at `k` | the contours of `k` and the mesh's cut at `k`, as lines |
| open, every contour on one section | refused | the same lines; the mesh of such an object is a sheet and its cut a line |
| any contour running through z | refused | every contour as a 3D line; the mesh (a tube round each line) is not drawn |
| scattered points | refused | refused |

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are taken as pixel indices of that image: x in `[i, i+1)` is column `i`, and a point drawn on section `k` has
  z = `k` (a z is rounded as IMOD rounds it, `floor(z + 0.5)`). Smoke's label-against-raw shape check is the
  guard: bind the model only to the image it was drawn on. `MINX` (the model-to-image transform) is not applied.
- **Rows (`y_origin`).** IMOD's y counts up from the bottom of the image as 3dmod shows it. In an MRC file that
  is the first stored row, so for an MRC raw read in stored order (`mrc-http-3`) row = y: `top`, the default. A
  TIFF's rows are stored top-down and 3dmod flips them, so there row = ny - y: `bottom`, which is what
  `imod-model-mask` always does. Chosen by the raw's format, not by looking; the wrong one mirrors the mask.
- **The mesh's cut.** A triangle is cut by the plane z = `k`; a corner lying on the plane counts as above it, so
  a surface through the contour points of section `k` cuts into the same closed lines there. Only the meshes
  of the finest resolution the object has are used (3dmod's low-resolution meshes are left out when a full one
  exists). On a section that carries contours the result is the union of the contours and the cut: the cut
  alone would miss a body that begins on that section, the contours alone a body drawn on neighbouring sections
  only. `imodmesh` caps a body with a cone ending half a section beyond its last contour, so nothing is drawn
  beyond the first and last drawn section.
- **Fill** is even-odd, for contours and for the cut: a pixel is 1 when its centre is inside an odd number of
  the closed lines, so a contour nested in another is a hole. Contours with fewer than 3 points are not filled.
- **Lines** are sampled every half voxel of each segment's longest extent, in x, y and z, and mark the voxels
  they fall in. Closed contours include their closing segment.
- **Voxel size.** `None`. A model's `pixsize` and `zscale` are display settings typed by the modeller (the
  tested model has pixsize 2.236 nm, as the raw says, and z scale 1.09); the raw's header is the calibration.

The opened array carries `object_names` and `drawn_sections` (per object number, the sections that carry a
contour point): what was drawn, as opposed to what the mesh joins.

## Params

- `objects` (str): the 1-based numbers of the objects to draw into one mask, comma-separated. Leave it out, or
  give a number the model does not have, and the error lists every object: number, name, closed / open /
  scattered points, its contours, the sections they are on (or that they run through z), and whether it has a
  mesh. Nothing else is needed to choose: say in `reasons` which name each number is. One binding entry per
  class; several numbers only where the model holds one class as several objects.
- `draw` (str): `fill` or `outline`. A contour drawn around a body (an organelle) is filled. A contour that
  traces a thin structure (a membrane) is that structure only as an outline; filled it is what the membrane
  encloses. Open contours and contours through z have no inside: the error for `fill` says so.
- `between` (str): `mesh` (default) or `none`. `none` draws the sections that carry a contour and leaves the
  rest 0, which then means "not drawn", not background (the binding's reasons must say so). It is needed for an
  object without a mesh, and the error for that names it.
- `y_origin` (str): `top` (default) for an MRC raw, `bottom` for a raw stored top-down, as above.

## Known limits

- The mesh is the model's, not checked against its contours: a mesh made before the contours were last edited
  is drawn as it is. In the tested model object 20 has only a low-resolution mesh whose vertices are on sections
  1100..1208 every 4, while its 12 contours are on 1099..1209 every 10; the two agree (below), but they are two
  versions of one drawing.
- Only triangle lists are read from a mesh (index commands -25 and -23, all that `imodmesh` writes); another
  command raises. A mesh whose cut is not closed on some row raises on a `fill` read of that row rather than
  filling the row to the image's edge; `outline` still draws it.
- Even-odd fill: two bodies of one object that overlap are 0 where they overlap.
- An object that has both planar contours and contours through z is drawn as lines only, without its mesh.
- Lines are one voxel wide: a traced filament's axis, not its body.
- Models with the flipped-y/z flag, ASCII models and older binary versions are refused. A model saved on a
  binned or sub-area load of the image has other header dims and fails the shape check; it is not rescaled.
- One model per label. The same class in several models (one model per cell) is `imod-model-mask`'s case.

## Tested on

`empiar-12955-plasmodium-ookinete-sset`: the tomogram `Pb_ookinete_full_tomogram_bin2_kh.mrc` (zyx
1423 x 3789 x 1477, read by `mrc-http-3`) and the model `Pb_ookinete_full_segmentation_bin2_kh.mrc` (22 objects,
image 1477 x 3789 x 1423).

- **The model is drawn on this file.** Its `MINX` chunk holds the scale, origin and rotation of the image it was
  saved on: 22.36 A per pixel, translation (-0.4203, 0.5582, 1678.66), rotation (0.4000, 0.6000, -0.0042). The
  MRC header has cell / samples 22.36 A, origin (0.4203, -0.5582, -1678.66) and the same angles.
- **Rows.** Raw minus its 33 x 33 local mean under the outline of object 1 (cell membrane), in standard
  deviations of that image: with `top` -0.97 (plane 624, drawn), -0.86 (800, between drawn sections 799 and
  824), -0.68 (880, between), -0.89 (1149, drawn); with `bottom` 0.03, 0.03, -0.02, -0.04. The outlines of the
  mitochondria, micronemes and inner nucleus membrane show the same on those planes and on 1085 (`top` -0.27 to
  -1.32, `bottom` -0.09 to 0.03). An overlay of
  plane 800, where none of them has a contour, shows each line on its membrane.
- **The mesh against the contours.** Of the vertices of the meshes used, 99.8% to 100% per object are a contour
  point of that object or a cap's tip; object 20's are not (0 of 424). Where an object has contours on sections
  its mesh skipped (objects 3, 9-12, 17, 18, 22: the mesh was made from every 2nd to 4th drawn section), the cut
  and the contours' fill on those sections agree with a median intersection over union of 0.89 (object 22) to
  0.99 (object 17); object 20's older mesh agrees with its 12 contours at 0.98. No cut of any closed object was
  unclosed on any of its planes.
- **What it fills.** Planes of the object's z range that are nonzero, with `between: mesh` against the sections
  that carry a contour: cell membrane 1404 / 85, mitochondria 976 / 222, micronemes 1202 / 413, crystalloid
  body 421 / 60, inner nucleus membrane 581 / 31, vesicle 110 / 12, apical ring 95 / 42, apicoplast 2.0
  293 / 63. Nucleus pores stay 392 of 593 planes (separate small bodies), and apicoplast 2.0's mesh ends 5
  sections inside its first and last contour.
- **Lines.** Object 2 (82 contours through z) is on all 1349 planes of z 74..1422, 224,639 voxels; objects
  13-16 as one mask on 424 planes of z 692..1263. Read after object 17, a planar closed object, in one process.
- **Cost.** One whole plane of the cell membrane (3789 x 1477) filled: about 35 ms. Object 2's lines, all planes: 4 s.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
