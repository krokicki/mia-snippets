# imod-model-objects-mrc-grid-krokicki-460

Objects of an IMOD binary model (`.mod`, `IMODV1.2`: the models 3dmod saves) drawn on the grid of the MRC volume
the model belongs to: a `zyx` label with the volume's shape. Written for EMPIAR-11445 (issue #460): five joined
serial-section tomograms of presynaptic terminals, `volumes-models/<name>_join.mrc`, each with a model
`<name>.mod` that holds the synaptic vesicles as scattered points, the microtubules as open contours running
through sections, and the terminal membrane, active zone, mitochondria and endosomes as closed contours.

Each object is drawn as what it is, so one snippet reads every class of such a model:

| object (its flags) | drawn as | `draw` |
|---|---|---|
| scattered points | one sphere per point, of the radius the model states | absent, or `spheres` |
| closed contours | filled, section by section | absent, or `fill` |
| open contours | lines through x, y and z, one voxel wide | absent, or `lines` |
| closed contours, as an outline | closed lines, one voxel wide | `lines` |
| contours flagged open that outline a body on each section | filled | `fill` |

Several objects named in `objects` go into one label (the 32 endosome objects of a model are one class), with
the model url given once.

## `urls`: the model and the volume's MRC file

Two urls, told apart by their first bytes, so their order is free: the file that starts `IMODV1.2` is the model,
the other is the MRC file of the raw the label is paired with. Of the MRC only the 1024-byte header is read
(nx, ny, nz; mapc/mapr/maps 1 2 3 only; cell, sampling and origin). It is the grid, and the snippet refuses the
pair unless the model's points are voxel indices of that file:

- the model header's image dims must be the MRC's nx, ny, nz;
- the model's image reference (its `MINX` chunk: the pixel spacing and origin of the image it was saved on) must
  be the MRC's pixel spacing (cell / sampling, within 0.1 %) and origin (within half a pixel). 3dmod scales and
  shifts a model whose reference differs from the image it is loaded on (a volume trimmed or binned since), and
  this snippet does not do that: it says both and stops. A model without `MINX`, or an MRC without a cell, is
  taken by its dims alone.
- a model saved with the flipped-y/z flag is refused (`imod-model-mrc-grid-krokicki-272` draws such models as
  lines).

In EMPIAR-11445 all five pairs agree: e.g. t1 has dims 2350 x 3217 x 407 in both, spacing 20.52 in both, model
translation z 1559.52 and MRC origin z -1559.52.

## What a point means

A model point is `(x, y, z)` in pixels of the image. Pixel `i` covers `[i, i + 1)` in x and y; a point drawn on
section `k` has z = `k`, and a stored z lies on section `floor(z + 0.5)` (IMOD's rounding). The MRC is read in
file order by `mrc-http-3`, and IMOD's y counts the file's rows from the first, so **row = y**.
`imod-model-mask` takes row = ny - y, which is right for an image whose first row is the top one (a TIFF); on
an MRC raw its label is mirrored in y.

Checked on `t1_join.mrc`, plane 150, against the raw (13 px box mean minus 121 px box mean, in sd of that
difference on the plane, averaged over the label's pixels):

| label on plane 150 | as read (row = y) | rows mirrored |
|---|---|---|
| terminal outline (object 2, `draw: lines`, 2339 px) | -1.72 | -0.13 |
| active zone, filled (object 4) | -2.68 | 0.00 |
| vesicle centres (object 1, within 4 px) | -1.05 | 0.00 |

Under the vesicles the raw itself says the same: mean 5.6 within 4 px of the centres against -5.7 at 10 to 15 px
from them (a light lumen inside a dark membrane), and 1.8 against 1.8 with the rows mirrored. Overlays of the
spheres on t1 and of the filled mitochondria and endosomes on a4 (plane 150) lie on the structures.

## What is drawn

- **Spheres.** A point is the centre of a sphere. Its radius, in pixels, is what `imodPointGetSize` gives: the
  point's own size from the contour's `SIZE` chunk when it has one that is not negative, else the object's point
  size (the "sphere radius for points" of 3dmod's object dialog). A voxel is in the sphere when its centre is:
  `(i + 0.5 - x)^2 + (j + 0.5 - y)^2 + (zscale * (k - z))^2 <= r^2`, with the model header's `zscale`, as 3dmod
  draws a sphere through the sections (1.0 in EMPIAR-11445, so the spheres are round in voxels). A sphere smaller
  than a voxel still marks the voxel its centre is in. A point without a radius (no size of its own and an
  object point size of 0) is refused, and the error says what the model holds; `radius` then sets it.
- **Fill.** On each section, a pixel is 1 when its centre is inside an odd number of one object's contours
  (even-odd, as `imod-model-mask`), so a contour nested in another of the same object is a hole. Objects are
  filled one by one and joined, so two objects that overlap do not cancel. Contours of fewer than 3 points are
  left out. A contour that spans sections has no inside on a section and is refused (the error counts them).
  Without `draw`, a contour flagged open inside a closed object is drawn as a line.
- **Lines.** Each segment between two points is sampled every half voxel of its longest extent, in x, y and z,
  and each sample marks the voxel it falls in, so a contour running through sections (a microtubule) is drawn
  through them. The contours of a closed object are closed; a one-point contour marks one voxel. Lines are one
  voxel wide and are not thickened.
- Nothing is interpolated between sections: the model's meshes (`MESH` chunks) are skipped, and a section
  without a contour is empty. Voxels outside the volume are left out; a label none of whose points lies inside
  the volume is refused.

`ids` absent: uint8, 1 where anything is drawn. `ids: points`: every sphere has its own id, 1..N in the order
of the objects, contours and points in the model, so the ids of a model do not change between reads; uint16, or
uint32 above 65535 points. A voxel inside several spheres takes the id of the nearest centre (the lower id when
they are equally near).

`access` is `file`: `open_array` reads the first 1024 bytes of both urls and then the model whole (EMPIAR-11445:
10 to 30 MB), since what `objects` may name is in it; it keeps the contours of the named objects only. Reads
cost no bytes: the first sorts the contours by section, each read draws the rows it is asked for.
`voxel_size_nm` is `None`: the raw states it, and a model's pixel size is a display setting.

## Params

- `objects` (always needed): the 1-based numbers of the objects to draw, as 3dmod and `imodinfo` number them
  (the order of the `OBJT` chunks), separated by commas, a run as `first-last`: `'1'`, `'5,7-19,21'`.
  **How to choose it:** bind without it and run `harness smoke`. The error lists every object of the model:
  number, name, scattered points or open or closed contours, contours, points, z range, how many contours span
  sections, and for points the radius the model holds (the object's point size, and how many points have a size
  of their own and their range). Say in `reasons` which name each number is. Names are the modeller's and differ
  between models of one deposit (`Mito1`, `Mitocondria1`; `Endo1`, `Endosome1`), so choose them per model.
- `draw` (`spheres` | `fill` | `lines`; absent: each object by its flags, the table above). Set it when the
  flags do not say what the class is, with the reason:
  - `lines` for a closed-contour object that traces a thin structure (a membrane), which filled would be the
    region it encloses;
  - `fill` for an object flagged open whose contours outline a body section by section. The list shows it: an
    open-contour object with one contour per section over a run of sections and none that span sections
    (a4.mod object 3 `Mito1`: 200 contours, z 59..258), beside closed objects of the same kind;
  - `spheres` for a contour object whose points are to be balls.
  It holds for every object named, and is refused where it does not fit (scattered points have no line and no
  inside).
- `ids: points`: one id per sphere, for an instance label (`segmentation_type: instance`). Only when every
  object named is drawn as spheres.
- `radius` (pixels of the volume): the radius of every sphere, instead of the model's. Needed when the error
  says a point has none. Otherwise leave it out unless there is evidence that the model's point size is not the
  size of the structure: it is typed in by the modeller for display (EMPIAR-11445: 13 px in a2, a5 and t1, 20 px
  in a4, 15 px in t2, that is 17 to 31 nm), and the reason must say where the other value comes from.

## Known limits

- One model and one MRC per label. Several models of one volume, a model on a TIFF stack, and a model whose
  volume was trimmed, binned or flipped since are not read.
- The sphere radius is the model's display size, not a measurement of each vesicle: every vesicle of an object
  without per-point sizes has the same radius.
- Lines are one voxel wide: a microtubule or a membrane is its traced centre line, not its width.
- Even-odd fill: two contours of one object that overlap on a section leave their overlap empty.
- Contour flags other than "open" are ignored. Most contours here carry flag `0x20` (t1 `terminal`: 262 of 289),
  which looks like the mark of contours an interpolator generated between drawn ones; they are read like the
  others, so the snippet does not tell hand-drawn sections from interpolated ones.
- With `ids: points` the ids are per model: two labels of two volumes both start at 1.
- ASCII models and older binary versions are refused. The MRC header's axis order must be 1 2 3, as `mrc-http-3`
  requires of the raw.

## Example

`examples/empiar-11445-autaptic-synapse-sset.yaml`: the five volumes through `mrc-http-3`, each with six labels:
synaptic vesicles as instances, the terminal membrane as an outline, active zone, mitochondria (a4 with
`draw: fill` for its open-flagged `Mito1`), endosomes and microtubules. `harness smoke` on it opens all 35
arrays and reads a patch of raw 0 and its six labels (116.6 MB fetched: the five models and headers);
`harness crop --n 4` wrote four crops with their labels.

The binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
