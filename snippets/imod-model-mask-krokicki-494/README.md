# imod-model-mask-krokicki-494

Draws objects of an IMOD binary model (`IMODV1.2`: the contour models 3dmod saves), or of several models of one
image, as one `zyx` uint8 mask of 0 and 1 on the models' own image grid. Supersedes
`imod-model-mask-krokicki-467`: it draws every binding of that snippet as it does, and reads what that snippet and
`imod-model-mask` could not. Written for EMPIAR-10201 (issue #494): an SBEM volume of one microglia cell in two
TIFF stacks, `Dataset1.tif` (389 sections) and `Dataset2.tif` (515), each with a model of 13 objects
(`Dataset1Model`, `Dataset2Model`, 140,544,763 B each).

## What the two models hold

Both files are the same model of the whole 904-section stack (389 + 515), each shifted to its own file. The header
of each states the image of its file, and the contours go beyond it:

| | header x, y, z | z of the contours |
|---|---|---|
| `Dataset1Model` | 3172, 2380, 389 | 0..903 |
| `Dataset2Model` | 3172, 2380, 515 | -389..514 |

So a section of a model is the plane of its own TIFF, and only the sections 0..nz-1 are drawn. The objects, as the
snippet lists them (the same 13 in both models; sections given for `Dataset1Model`, subtract 389 for the other):

| number | name | colour | contours | sections | in Dataset1 | in Dataset2 |
|---|---|---|---|---|---|---|
| 1 | Microglia | rgb(249,204,130) | 26898 | 0..903 | yes | yes |
| 2 | Nucleus | rgb(0,0,14) | 411 | 432..803 | no | yes |
| 3 | Mitochondria | rgb(228,88,39) | 2441 | 84..903 | yes | yes |
| 4 | Golgi apparatus | rgb(12,103,152) | 157 | 681..763 | no | yes |
| 5 | Early endocytic compartment | rgb(31,29,154) | 945 | 48..846 | yes | yes |
| 6 | Phagolysosomes | rgb(127,70,150) | 635 | 17..776 | yes | yes |
| 7 | Centrioles | rgb(144,175,109) | 33 | 713..742 | no | yes |
| 8 | Clathrin coated pit | rgb(0,0,0) | 319 | 51..896 | yes | yes |
| 9 | Autophagosome of branch | rgb(0,255,255) | 327 | 66..808 | yes | yes |
| 10 | Multivesicolar Bodies | rgb(0,93,234) | 280 | 3..849 | yes | yes |
| 11 | Tubular endosomes | rgb(0,99,47) | 983 | 0..860 | yes | yes |
| 12 | Small lvesicles | rgb(255,0,0) | 342 | 9..872 | yes | yes |
| 13 | Dark endosomes | rgb(255,220,0) | 368 | 58..874 | yes | yes |

All are closed objects with a mesh. The names decide the class. `additional_details.txt` names colours of the
Blender video (cell body dark grey, nucleus blue, mitochondria orange, lyso-phagosomes purple); the model's colours
agree for mitochondria and phagolysosomes and not for the cell body.

## What the earlier snippets could not do, and what this one does

1. **A contour with a point on the wrong section.** Object 1 has one contour of 58 points whose first point is on
   section 0 and whose other 57 are on section 1 (3dmod flags it `ICONT_WILD`); the x and y of that point lie on
   the line of the others. `imod-model-mask` refused the object for it, and `-467` took the object for 3D lines
   and refused to fill it. Here a contour of which at most a tenth of the points round to another section is
   drawn on the section of the others, with all its points. A contour with more points elsewhere runs through z,
   as before. The list of objects says how many such contours an object has, and the opened array has them as
   `stray`.
2. **Sections the image does not hold** (z < 0 or >= nz) are dropped, never refused. A label whose chosen objects
   all lie on such sections would be 0 everywhere and is refused at open, naming the sections: the nucleus is
   not in `Dataset1.tif`, which is why the mask of object 2 of `Dataset1Model` measured 0 on every plane.
3. **Names and colours before binding.** The error for a missing `objects`, or for one that does not fit (a
   number that is not in the model, `objects: "99"`), lists every object: number, name, colour, closed / open /
   scattered points, contours, the sections they are on and how many of those the image holds, mesh. It is read
   from the `OBJT` chunks by walking the whole model: the format has no index, each of the 34,492 contours has to
   be stepped over, so the file is read whole (140 MB, 0.2 s to walk).
4. **A hole in a mesh.** On sections 167 and 171 of `Dataset2Model` the mesh of object 1 is not closed: its cut
   is a line with two loose ends, 23 and 50 rows apart. `-467` raised there when the plane was read. Here the
   mesh is left out on the rows between the loose ends and the contours of the section, which every section of
   this object has, are drawn. The array counts such rows in `unclosed` as they are read.
5. **Memory.** `-467` kept every model's bytes and every object's points for each opened label. Here one model
   at a time is held whole, and only the contours and meshes of the chosen objects stay (object 1: 124 MB; about
   1.1 GB while its planes are drawn).

## Is the mask on the image

Measured with the raw read through `tiff-zip-member-krokicki-17` and outlines through this snippet. The statistic
is the raw's 5 px box mean minus its 61 px box mean, in standard deviations of that plane, averaged over the
outline's voxels: membranes are dark, so a line on its membrane is clearly negative and one beside it near 0.

| model section | objects (line voxels) | raw plane | `y_origin: bottom` | `top` |
|---|---|---|---|---|
| Dataset2Model 230 | 2 Nucleus (2104) | Dataset2 230 | -0.93 | -0.04 |
| | | 225 / 231 / 232 / 235 / 240 | -0.35 / -0.77 / -0.61 / -0.11 / -0.01 | |
| Dataset2Model 230 | 3 Mitochondria (735) | Dataset2 230 | -1.33 | -0.30 |
| | | 220 / 225 / 231 / 235 | -0.30 / -0.63 / -0.97 / -0.48 | |
| Dataset2Model 230 | 6 Phagolysosomes (381) | Dataset2 230 | -0.31 | +0.05 |
| Dataset2Model 230 | 1 Microglia (11163) | Dataset2 230 | -0.17 | +0.02 |
| Dataset1Model 300 | 3, 5, 6, 8-13 (715) | Dataset1 300 | -0.63 | -0.23 |
| | | 290 / 295 / 301 / 305 / 310 | -0.03 / -0.27 / -0.62 / -0.21 / -0.18 | |

So rows are `bottom` (a TIFF raw) and a model's section is the plane of its own file, with no shift. The outline of
the cell is weak by this measure (its membrane is thin and lies against other membranes); drawn over the raw it
follows the cell, as the outlines of the nucleus, mitochondria and phagolysosomes do theirs.

The two files are one stack in this order: plane 388 of `Dataset1.tif` and plane 0 of `Dataset2.tif` correlate as
neighbouring sections do (0.66; 387 and 388 of Dataset1: 0.60; 0 and 1 of Dataset2: 0.68; plane 388 against the
last plane of Dataset2: -0.05), and the cell mask continues across them (IoU of Dataset1 section 388 and Dataset2
section 0: 0.76; of Dataset2 sections 0 and 1: 0.71).

## What is drawn

Per chosen object, on section `k`:

| object | `draw: fill` (default) | `draw: outline` |
|---|---|---|
| closed, every contour on one section | inside of the contours of `k` (even-odd), or of the mesh's cut at `k` | the contours of `k` and the mesh's cut at `k`, as lines |
| open, every contour on one section | refused | the same lines; the mesh of such an object is a sheet and its cut a line |
| any contour running through z | refused | every contour as a 3D line; the mesh (a tube round each line) is not drawn |
| scattered points | refused | refused |

The mask is 1 where any chosen object of any model is drawn. An object without contours adds nothing and is left
out; if none of the chosen objects has a contour, or all of them lie outside the image's sections, the open fails.

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are pixel indices of that image: x in `[i, i+1)` is column `i`, and a point drawn on section `k` has z = `k`
  (a z is rounded as IMOD rounds it, `floor(z + 0.5)`). Smoke's label-against-raw shape check is the guard: bind
  a model only to the image it was drawn on. Several models must have the same dims.
- **One section per contour.** A contour is on the section most of its points round to when at most a tenth of
  them round elsewhere; it is then drawn there whole. Otherwise it runs through z.
- **Rows (`y_origin`).** `top`: row = y. `bottom`: row = ny - y.
- **Between drawn sections (`between`).** `mesh`: the triangles of the object's `MESH` chunks are cut by the plane
  z = `k` (a corner on the plane counts as above it), only the finest resolution the object has; on a section that
  carries contours the result is the union of the contours and the cut; nothing is drawn beyond the first and
  last drawn section. `mesh-if-any`: the same for each object that has a mesh, contours only for one without.
  `none`: contours only, for every object. In EMPIAR-10201 the mesh matters where a contour of a branch was not
  drawn: section 9 of `Dataset2Model` object 1 has 40,849 voxels with the mesh and 32,975 without; over all 515
  sections it adds 0.4 %.
- **Fill** is even-odd, per object, by pixel centres. Two objects that overlap are both drawn (union). A row on
  which the mesh's cut is not closed gets nothing from the mesh (`unclosed`).
- **Lines** are sampled every half voxel of each segment's longest extent; one voxel wide. Closed contours
  include their closing segment.
- **Outside the image.** Parts of a contour outside the image are left out (object 1 reaches x -8..3187 and y up
  to 2425 of 3172 x 2380), and a section the image does not hold is not drawn.
- **Voxel size.** `None`: a model's `pixsize` and `zscale` are display settings; the raw states its own. (These
  models say 0.01 um and z scale 2.5, the record's 10 x 10 x 25 nm.)
- **Access.** `file`: every model is read whole at open, so that a param that does not fit can be answered with
  what the file holds. Reads cost no further bytes. A whole plane of object 1 takes 0.2 s, the first one 1.7 s.

The opened array carries `objects` (per model url, number -> name of each object drawn), `colours` (number ->
r, g, b), `drawn_sections` (per url and object, the sections that carry a contour), `sparse` (per url, the objects
whose sections between drawn ones stay 0: no mesh, or `between: none`), `outside` (per url and object, how many
drawn sections the image does not hold), `stray` (per url and object: contours with a few points on another
section, and how many such points) and `unclosed` (per object and section, the rows read so far on which its mesh
had a hole).

## Params

None of them needs `harness describe`: the snippet's own errors say what a model offers.

- `objects` (always needed). The objects to draw into one mask, separated by commas: a 1-based number as 3dmod
  and `imodinfo` number them (`3`), a range (`2-31`), or a pattern of object names with `*`, `?`, `[]`,
  case-sensitive, matched against the whole name (`Mito*`). An entry of digits is always a number. With several
  urls the list holds for every model, or give one list per model in url order, separated by `;`.
  **How to choose it:** bind without it, or with a number no model has (`"99"`), and run `harness smoke`. The
  error lists every object of every model: number, name, colour, closed / open / scattered points, contours, the
  sections they are on, how many of those the image holds, and whether it has a mesh. Take each class of the
  record by its name; where the dataset describes its classes by colour only, compare the colours, and say in
  `reasons` when they disagree. An object the list marks `none of them in the image` is left out for that image.
  One binding entry per class and raw.
- `y_origin` (always needed, no default): `top` or `bottom`. **How to choose it:** by the format of the raw the
  label pairs with, not by looking. `bottom` when the raw's rows are stored top-down: a TIFF, PNG or JPEG stack
  (EMPIAR-10201). `top` when the raw is an MRC file read in stored row order (`mrc-http-3` and the other MRC
  readers). Left out, the error says this. The measurement above is how to check it.
- `draw`: `fill` (default) or `outline`. A contour drawn around a body (a cell, a nucleus, a mitochondrion) is
  filled. A contour that traces a thin structure (a membrane, a microtubule) is that structure only as an
  outline. Open objects, open contours and contours through z have no inside: the error for `fill` names the
  object, and the object list says `open` or `closed`.
- `between`: `mesh` (default), `mesh-if-any` or `none`. **How to choose it:** leave it out. If the open fails
  because a chosen object has undrawn sections and no mesh, the error names that object; set `mesh-if-any` when
  other objects of the entry have meshes (the object list says `with mesh` / `no mesh`), `none` when none has.
  With either, a section left 0 means "not drawn", not background: say so in `reasons`, with the objects the
  array lists as `sparse`.

A binding of `imod-model-mask-krokicki-467` (or `-455`) is one of this snippet unchanged. Two things differ, both
where `-467` did not draw: a label whose objects all lie outside the image's sections is refused instead of read
as zeros, and a read on a row where a mesh has a hole draws the contours instead of raising.

## Tested on

`empiar-10201-microglia-sbem`, both stacks and both models, 7 labels (cell, mitochondria and phagolysosomes on
each raw, the nucleus on Dataset2; Dataset1's labels start with object 3 and then object 1, as the issue asks):

- `harness smoke` on the example: `ok`, every label opens with its raw's shape (389 and 515 x 2380 x 3172), no
  errors, 292,178,132 bytes fetched. With `objects: "99"` the error is the list above.
- `harness describe --binding`: every label is 0 and 1; fraction nonzero of the central 1024 x 1024 on five
  planes, cell on Dataset2: 0.019, 0.061, 0.158, 0.139, 0.021; nucleus: 0.0004, 0.009, 0.114, 0.048, 0.
- `harness crop --n 8`: 8 crops, 4 placed on annotations, no errors; `harness verify` finds nothing but the
  missing licence of the test record. The overlays follow the cell's outline.
- Every section read whole, no read raised, values 0 and 1: object 1 on all 389 sections of `Dataset1Model`
  (10,874,759 voxels) and all 515 of `Dataset2Model` (65,333,074); objects 3 and 6 on all sections of both;
  object 2 on all 515 of `Dataset2Model` (20,381,108). Outlines of 1 on every 4th section of Dataset1 and of
  1, 2, 3, 6 together on every 7th of Dataset2.
- A 256 x 256 box, a single row, a row index, stepped and reversed slices and negative indices equal the same
  part of the whole plane (50 regions, sections 167 and 171 among them).
- The measurements above, and a 1000 x 1000 overlay of the four classes on plane 230 of `Dataset2.tif`.
- All 36 labels of `-467`'s example (`empiar-13387-plasmodium-sporozoite-budding-et`, six models): the opened
  arrays' `objects`, `drawn_sections`, `sparse` and `outside` are those of `-467`, and 204 whole planes and 36
  boxes are equal to what `-467` draws.

## Known limits

- One binary mask per binding entry: no instance ids, and objects of a class that touch are one component.
- Only one cell of the volume is modelled. 0 means "not this cell's": other cells, their nuclei and mitochondria
  are unlabelled.
- The tenth is a rule for a slip of the hand, not a measurement: a contour drawn half on one section and half on
  the next is a line through z and refused for fill.
- A hole in a mesh is seen only on the rows where its cut has an odd number of crossings. On a section without
  contours those rows stay 0 for that object.
- Each open reads its models whole (140 MB each here; the bytes come from the job's block cache after the first
  open) and a label of object 1 takes about 1.1 GB while it is drawn.
- Models with the flipped-y/z flag are refused (`imod-model-mrc-grid-krokicki-272` draws those on an MRC).
