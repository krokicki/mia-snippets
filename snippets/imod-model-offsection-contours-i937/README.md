# imod-model-offsection-contours-i937

A label only. Draws the objects of one IMOD binary model (`IMODV1.2`, what 3dmod saves) that a binding chooses
by their names, as a `zyx` label on the model's own image grid: a uint8 mask of 0 and 1, or instance ids, one per
object. Written for Zenodo 5525883 (issue #937): four FIB-SEM stacks of *C. elegans* anterior sensilla, each with
a model of 245 to 577 MB that holds one object per cell.

It is `imod-model-object-names-i408` (names, `exclude`, `others`, `ids`, `draw`, `between`, `y_origin`, the same
drawing code) with three differences:

- **Contours between whole sections are drawn** (`off_section: nearest`) when they lie one level to a section.
  i408 refuses every object that has a contour more than 0.05 from a whole section. In `L1_E4v.mod` all 106
  cells are like that, and the model is still on its image: see *Contours between sections*.
- **Where instance objects overlap, the smaller one stays** (`overlap`, default `smaller`). i408 keeps the
  later object, which erases every cell that a later object encloses: see *Overlap*.
- **Objects that are single points are named as such** (`points only`) and not filled. i408 lists them as "no
  mesh, sections skipped", which reads as if their sections could be filled in between.

With `overlap: later` and no object between sections it returns what i408 returns (checked, below).

It reads one url, the model, whole at open, so that a param that does not fit can be answered with what the file
holds. Reads cost no further bytes (`access: file`). The raw is bound separately (here the zip of TIFF sections,
`tiff-single-plane-glob-i540`); smoke's shape check holds the two together.

## Params

- `names` (str): patterns for the names of the objects to draw, separated by `;`. `fnmatch` syntax with case
  kept: `*` any run of characters, `?` one character, `[..]` one of a set. A pattern is compared with the whole
  name, blanks around either removed. `#7` is object 7 by its 1-based number, as 3dmod numbers them (the order
  of the `OBJT` chunks): for an object without a name, one of two with the same name, or a list of single
  objects. An object is taken once however many patterns fit it; a pattern that fits no object is not an error,
  a label that takes no object is.
  **How it is chosen:** leave `names` out. The error states the model's image size and what its header says of
  scale (pixel size, z-scale, offsets), then the model's name forms, each run of digits written `N`, with the
  number of objects of that form and their numbers, and then every object as `number: 'name'`, followed in
  brackets by whatever limits how it can be drawn. Nothing else is needed.
- `exclude` (str): patterns, as in `names`, for objects that `names` fits and the label leaves out
  (`Cuticle*; M. -*`: the cuticle and the measurement objects of a model whose other objects are cells).
- `others` (str): patterns for every object the label does **not** draw. When set, an object that the label does
  not draw and `others` does not fit is an error that lists those objects. It never changes what is drawn.
- `ids` (str): `binary` (default), 1 where any chosen object is; or `instance`, where each chosen object's voxels
  hold its 1-based number in the model (uint16, or uint32 for a model of more than 65535 objects). Numbers of
  objects not chosen stay unused. Choose `instance` where the model holds one object per instance (a cell each).
- `overlap` (str): with `ids: instance`, which object stays where two cover the same pixel: `smaller` (default)
  or `later`, see *Overlap*. Leave it at the default unless a label must be the same as one made with i408.
- `draw` (str): `fill` (default) or `outline`. A contour drawn around a body is filled. `outline` draws the lines
  only: for a traced membrane, and the only choice for open objects, open contours, contours through z and
  `points only` objects. The error for `fill` names the objects it cannot fill.
- `between` (str): `mesh` (default): a section without a contour holds the cut of the object's mesh; an object
  without a mesh whose contours skip sections is refused. `none`: the contours alone; a section without one is
  0, which then means "not drawn".
- `y_origin` (str): `top` (default) for an MRC raw read in stored row order, `bottom` for a raw whose rows are
  stored top-down (a TIFF stack, which 3dmod flips at load). Chosen by the raw's format. The wrong choice gives a
  label of the right shape, mirrored in y.
- `off_section` (str): `refuse` (default) or `nearest`. **How it is chosen:** leave it out. If the label takes
  objects with contours between sections, the error lists them, each with the furthest any contour is from its
  section and either `one level per section` or the number of sections on which several levels fall. Set
  `nearest` when the objects say `one level per section` and the model's image, stated in the same error, is the
  raw's grid; say so in `reasons`. Objects with several levels on a section cannot be drawn under either value.

## Contours between sections

A contour drawn in 3dmod on section `k` has z = `k`. i408 takes a model with other z values as one that is not in
pixels of its image, because that is what it met: in four models of EMPIAR-13028 every point is 1/15.588 of a
pixel coordinate and the contours are 0.064 apart in z, some fifteen levels to a section.

`L1_E4v.mod` is a different case. The record says the L1_E4 stack was resliced and rescaled; the model is in
the pixels of the published stack, and only its z values are off:

- The header gives the image 2380 x 1713 x 3754, the TIFF series' grid, with scale 1, 1, 1 and offset 0, 0, 0,
  and the `MINX` chunk holds no transform (current scale 1, translation 0; its "old" fields are not numbers of
  any use). Nothing in the file asks for a rescaling.
- x, y and z of the objects span that image (cells from about z 460 to 3470, the body wall cuticle on x 229
  to 2180).
- The z of a contour is a function of its section alone: `k` + (-0.2, 0, 0.2, 0.4, -0.2, 0, 0.2, -0.4) for
  `k` mod 8, on 242,847 of the model's 243,244 contour levels, whatever the object (the other 397 are on
  whole sections). So contours are 1.2 or 0.4 apart, eight to every eight sections, and floor(z + 0.5) gives every
  level a section of its own. All but 49 of the sections in the 106 cells' ranges have a level.

The z values are what a model drawn on every section comes back with after its z was scaled to another section
thickness and back with rounding. So with `off_section: nearest` each contour is drawn on the section 3dmod
shows it on, floor(z + 0.5), which is also how i408 assigns sections; nothing is moved in x or y. A section of an
object without a level takes the cut of its mesh, as in any model.

The test for "one level per section" is made per object: on no section do two contours lie at levels more than
0.05 apart, both off a whole section. An object that fails it has levels closer than sections, is not in the
sections of this image, and is refused whatever `off_section` says (the EMPIAR models above). An object that
passes it may still belong to another image of the same size; the snippet cannot see that, which is why
`nearest` is a choice with a reason and not the default.

**Checked on the pixels.** The raw under the lines between ids, minus its 33 x 33 local mean, in standard
deviations of that difference, for the label of section `k` laid on raw section `k + d` (membranes are dark):

| L1_E4 section | d = -40 | -12 | -4 | 0 | 4 | 12 | 40 | d = 0, rows mirrored |
|---|---|---|---|---|---|---|---|---|
| 800 | -0.01 | -0.28 | -0.48 | -0.58 | -0.58 | -0.41 | 0.00 | -0.02 |
| 1500 | -0.05 | -0.32 | -0.50 | -0.56 | -0.58 | -0.45 | -0.09 | -0.03 |
| 2400 | -0.10 | -0.34 | -0.46 | -0.50 | -0.50 | -0.43 | -0.09 | 0.02 |
| 3100 | -0.09 | -0.43 | -0.58 | -0.58 | -0.57 | -0.42 | -0.13 | 0.00 |

The lines lie on the membranes of the section they are drawn on, to within a few sections (cells change slowly
along z, so the measure cannot tell one section from the next), and an overlay shows each outline on its cell.

## Overlap

In these models a sheath cell is drawn as one outline around everything it wraps, without holes, and the
dendrites inside it are objects of their own. Painted in the model's order, the later object stays: on section
800 of `dauer_E2v.mod`, 19 objects of the neurons AWA, AWB, AWC, AFD, ASE, ADF, ASG, ASH, ASI, ASJ, ASK and ADL
are under object 30 'AMsh(L/R)' (18 wholly, AFDL to 99 %), and the ids of those 18 are not in the plane at all;
on section 1000 of `L1_E4v.mod` AWAL, AWAR, AWCL and AWCR are wholly under AMshL and AMshR, and OLQVR under
OLQshVR.

With `overlap: smaller` (default) the objects of a section are painted from the largest to the smallest, so an
object inside another one's outline stays and the outer one is what is left around it. An object's size on a
section is what its contours there enclose (each contour's own area, summed, so a hole counts with the body:
the size orders objects, it is not a measurement), for the whole section whatever window is read, so the same
pixel gets the same id in every read. A section of the object that has no contour of its own takes a size in
proportion between the nearest ones that have; an object without any contour to fill (mesh only) takes the box
of all it draws. Two objects of the same size keep the model's order. After it, no object on those sections
(E2 485 and 800, L1_E4 1000 and 2400) is wholly hidden. What still loses more than a tenth of its outline are
the sheath cells, by the 10 to 27 % that the cells inside them cover, and CEPVL on L1_E4 section 1000 (19 %):
two neighbours whose outlines overlap a little are decided the same way, the smaller takes the shared pixels.

`overlap: later` is i408's order.

## What is drawn

Per chosen object, on section `k`:

| object | `draw: fill` | `draw: outline` |
|---|---|---|
| closed, contours on single sections, with a mesh | inside of its contours of `k` (even-odd) or of the mesh's cut at `k` | the contours of `k` and the mesh's cut, as lines |
| closed, contours on single sections, no mesh | inside of its contours of `k`; refused if they skip sections of its range | the contours of `k` |
| contours between sections, one level per section | refused, or with `off_section: nearest` as the two rows above | the same |
| contours between sections, several levels on a section | refused | refused |
| a mesh and no contour | inside of the mesh's cut | the cut, as lines |
| open object, or closed with open contours | refused | the same lines |
| any contour running through z | refused | every contour as a 3D line; no mesh |
| points only: every contour one or two points, no mesh | refused | a voxel per point, a line for two |
| a contour with a coordinate that is not a finite number | refused | refused |
| scattered points | refused | refused |
| no contour and no mesh | nothing: the object is taken and its id never appears | nothing |

A refusal is an error at open that lists the objects concerned by number and name; `exclude` leaves them out.

- **Grid.** `shape` is the image size in the model header (`xmax, ymax, zmax` -> `(z, y, x)`). Model coordinates
  are pixel indices of that image: x in `[i, i+1)` is column `i`. `MINX` is not applied.
- **A contour's section** is the one most of its points round to (floor(z + 0.5)). A contour whose points lie on
  two neighbouring sections is filled on the section holding most of them; one that reaches further runs
  through z.
- **Rows (`y_origin`).** IMOD's y counts up from the bottom of the image as 3dmod shows it: the first stored row
  of an MRC file (`top`), the last row of a TIFF (`bottom`: row = ny - y).
- **`between: mesh`.** A triangle of the object's mesh is cut by the plane z = `k`; a corner on the plane counts
  as above it. Only the meshes of the finest resolution the object has are used. On a section that carries
  contours the result is the union of the contours and the cut.
- **Fill** is even-odd within one object: a pixel is set when its centre is inside an odd number of the object's
  closed lines. Contours of fewer than 3 points are not filled.
- **Points only.** `dauer_E3v_s.mod` holds 88 of its 112 cells as one point every 20 sections or so: the nodes
  of a CATMAID skeleton (the deposit's README says so). A point has no outline; there is nothing to fill and
  nothing to interpolate between two of them but a line. They are refused by `fill` with that explanation.
- **Voxel size.** `None`: a model's pixel size and z-scale are entered by its author for display and
  measurement. They are stated in the listing, for the binding's reasons: 5 nm with z-scale 1.6 in the three
  dauer models (the record's 5 x 5 x 8 nm), 5 nm with z-scale 1 in `L1_E4v.mod`.

The opened array carries `objects` (number -> name of what is drawn) and `not_taken` (the rest of the model).

## Known limits

- **`off_section: nearest` trusts the image the header states.** It checks that the levels are one to a section,
  not that the model was drawn on the raw it is paired with; smoke's shape check and a look at the crops do
  that. The z of what is drawn is right to the section, not to a fraction of one.
- **Memory and time.** The model is held whole and every chosen object is built at the first read:
  `L1_E4v.mod` (577 MB, 106 cells, 11.5 million contour points, 16.7 million triangles) takes 4 s to open from
  the cache, 8 s to build and 2.0 GB at its peak; a whole 1713 x 2380 plane then takes 0.2 s and a
  32 x 256 x 256 block 0.8 s. A cold open fetches the whole model.
- The mesh is the model's, not checked against its contours. Only triangle lists are read from it (index
  commands -25 and -23); another command raises. A mesh whose cut is not closed on some row raises on a `fill`
  read of that row, naming the object (none in the four models here, on the planes read below).
- Even-odd fill: two bodies of one object that overlap are 0 where they overlap.
- `overlap: smaller` orders by enclosed area. Two objects that cross without one holding the other are split
  by size, which is a rule and not knowledge of which cell the pixels belong to.
- A cell held as several objects ('AWBL part2', three 'FLPL ?') has several ids.
- Matching is by name only; `#N` takes single objects.
- Models with the flipped-y/z flag, ASCII models and older binary versions are refused. Scattered-point objects
  are not drawn.
- One model per label, read from a plain url by range requests.

## Tested on

`s-biad1908-celegans-dauer-sensilla-fib-sem` (Zenodo 5525883). The example binds all four stacks, `dauer_E2`
first (an ordinary model) and `L1_E4` after it, each to its model.

- **Smoke.** `harness smoke` on the example: ok; the four label grids equal their raws, (971, 1743, 1857),
  (3754, 1713, 2380), (2000, 3468, 2940), (2300, 1986, 2284), all uint16.
- **Crop, describe.** `harness crop --n 4`: 4 crops (3 draws rejected for content), and `harness preview` shows
  the outlines on the cell membranes. `harness verify` finds the PNGs in order; its one complaint, "crop.json
  has no licence", is the test record's, which was the issue's Record block and has no licence field.
  `harness describe --binding --planes 3`: a median of 1 component per id on 11 of the 12 planes measured (2 on
  one plane of E3), 11 to 93 ids per central 1024 x 1024 window.
- **Every model, through the real loader**, whole planes with the example's params:

  | model | objects drawn | planes read | errors | ids seen | fraction nonzero |
  |---|---|---|---|---|---|
  | `dauer_E2v.mod` (245 MB) | 111 | every 5th, 195 | 0 | 111 | 0.17 |
  | `L1_E4v.mod` (577 MB) | 106 | every 5th, 751 | 0 | 106 | 0.11 |
  | `dauer_E1v.mod` (504 MB) | 112 | every 7th, 286 | 0 | 112 | 0.07 |
  | `dauer_E3v_s.mod` (263 MB) | 24 | every 7th, 329 | 0 | 24 | 0.04 |

- **Against i408.** `dauer_E2v.mod` with `overlap: later`: identical to `imod-model-object-names-i408` on every
  plane compared (195 planes before `overlap` was added, 11 after). i408 shows 109 of the 111 ids on those 195
  planes: 4 'AWBL part2' and 5 'AWBR' are under the sheath on every one. With the default all 111 are there.
- **Rows.** The measure of the table above at d = 0 on `dauer_E2`, sections 200, 485, 800: -0.35, -0.40, -0.21
  with `y_origin: bottom`, 0.04, -0.01, -0.01 with `top`.
- **The error** for `L1_E4v.mod` (117 objects) without `off_section` is 20 KB: the 106 objects it refuses,
  what `nearest` does, and the listing.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
