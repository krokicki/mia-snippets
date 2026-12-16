# imod-model-mrc-grid-krokicki-272

Objects of an IMOD binary model (`.mod`, `IMODV1.2`: the contour models 3dmod saves) drawn as lines on the grid
of the MRC tomogram they were traced on: a `zyx` uint8 label of 0 and 1 with the tomogram's shape. Written for
EMPIAR-13540 (issue #272): 17 cryo-electron tomograms of tight junctions, `P<n>_rec.mrc`, with the two membranes
of each junction traced in 3dmod (`P<n>_seg.mod`). Ten of its models are ordinary; five were saved while 3dmod
showed the volume with y and z flipped, which `imod-model-mask` refuses.

## `urls`: the model(s) and the tomogram's MRC file

The files are told apart by their first bytes, so their order is free: every file that starts `IMODV1.2` is a
model, and there must be exactly one other, the MRC file the label is paired with. Of the MRC only the 1024-byte
header is read (nx, ny, nz; mapc/mapr/maps 1 2 3 only): it is the grid, so the label has its raw's shape, and
with the model's header it says how the model's points lie in the file. Several models of one tomogram (one per
membrane, say) are drawn into one mask.

## What a point means

A model point is `(x, y, z)` in the image 3dmod showed. Pixel `i` covers `[i, i + 1)` in x and y, and a point
drawn on section `k` has z = `k`. The MRC is read in file order by `mrc-http-3`, and IMOD's y counts the file's
rows from the first, so **row = y**. (`imod-model-mask` takes row = ny - y, which is right for an image whose
first row is the top one, a TIFF; on an MRC raw its label is mirrored in y. Measured below.)

The model header has the size of the image the model was saved on and a flag, bit 16, set when that image was
shown with y and z flipped (3dmod `-Y`, or its automatic flip of a reconstruction whose thickness lies along
y). The two headers give three layouts, kept on the opened array as `layouts`, one per model:

| model flag | model dims x, y, z | MRC nx, ny, nz | layout | file voxel of a model point |
|---|---|---|---|---|
| clear | (a, b, c) | (a, b, c) | `same` | x, y, section `floor(z + 0.5)` |
| set | (a, b, c) | (a, c, b) | `flipped` | x, file y = `floor(z + 0.25)`, file z = y |
| set | (a, b, c) | (a, b, c) | `flipped-rotated` | x, y, file z = `c - 1 - floor(z + 0.25)` |

- `same`: an ordinary model on its tomogram, as `imod-model-mask` places it but for the row.
- `flipped`: the tomogram is stored as the reconstruction wrote it, thickness along the file's y. The view's y
  is the file's z, and the view's section is the file's y. Contours drawn on the view's sections lie on planes
  of constant file y, so a z plane of the label holds, for each contour, the few pixels where it crosses that
  plane: a membrane shows as a dotted line along y, one dot per traced section.
- `flipped-rotated`: the tomogram was turned by -90 degrees about x after the model was saved on the unturned
  one (`clip rotx`, `trimvol -rx`: new y = old z, new z = ny - 1 - old y), so the view's section `k` is the
  file's z = `c - 1 - k`.

A flipped model stores a section as `k` or as `k + 0.5` (both occur in EMPIAR-13540, with the same flags), and
a `k` that 3dmod transformed can come out a little under (qKO Tomogram 1: 407.99982 for 408), so the section
of a flipped point is `floor(z + 0.25)`: `k` for every stored z in `[k - 0.25, k + 0.75)`. That reading puts every contour of the five models inside its
volume (qKO Tomogram 3 has stored z up to 1199.5 of 1200 sections) and on the round section numbers a person
picks in 3dmod, counted in the rotated volume the other ten models were drawn on (qKO Tomogram 4: stored 170,
220, ... are sections 1650, 1600, ... as 3dmod numbers them from 1).

Any other pair of shapes is refused, with both stated: the MRC is then not the model's tomogram, or it was
binned or trimmed since. The model's `MINX` chunk (the image's origin, scale and tilt angles when it was saved)
is not used: the MRC headers here do not carry the angles that would say which volume is which (both the
rotated and the un-rotated files have all six at 0), and the shapes do.

## What is drawn

Every contour of the chosen objects, as a line through its points in x, y and z: each segment is sampled every
half voxel of its longest extent in the file, and each sample marks the voxel it falls in. Contours of a closed
object are closed (unless the contour is flagged open); a one-point contour marks one voxel. So a contour that
spans sections is drawn too (qKO Tomogram 4 has one). Nothing is filled and lines are one voxel wide. Voxels
outside the tomogram are left out; a label with no voxel inside it is refused.

`access` is `file`: `open_array` reads the first 1024 bytes of each url; the first `read` reads every model
whole (EMPIAR-13540: 0.2 to 37 MB) and keeps the line voxels, sorted by plane. Later reads cost no bytes.
`voxel_size_nm` is `None`: the raw states it, and a model's pixel size is a display setting.

## Params

- `objects` (always needed): the 1-based numbers of the objects to draw, as 3dmod and `imodinfo` number them
  (the order of the `OBJT` chunks), e.g. `'1,2'`. The mask is 1 where a contour of any of them passes. With
  several models the list holds for each of them; give one list per model, in url order, separated by `;`
  (`'2,3;1'`) when they number the class differently. **How to choose it:** bind without it, or with any number,
  and run `harness smoke`. The error lists every object of every model: number, name, open or closed contours or
  scattered points, contours, points, stored z range. Say in `reasons` which name each number is. An object
  with no contours or of scattered points is refused with the same list.
- `tomogram` (`unrotated` | `rotated`): only for a flipped model whose image has as many rows as sections,
  where `flipped` and `flipped-rotated` have the same shape. The error asks for it and says what each means;
  the MRC's last header label usually tells (`clip: rotx - rotation by -90 around X` on a rotated file).
  Refused when the shapes decide.

## How the layouts were checked

Membranes are dark in these tomograms. For a plane of the raw, take its 13 px box mean minus its 121 px box
mean, divide by that difference's standard deviation on the plane, and average it over the label's voxels on
the plane: the darkness under the lines, in sd. A label that lies on the membranes is clearly negative, one that
does not is near 0. Raw through `mrc-http-3`, label through this snippet, both through the loader:

| tomogram, objects | layout | planes | as read | rows mirrored | sections mirrored | both |
|---|---|---|---|---|---|---|
| CLDN15 Tomogram 1, 1 and 2 | `same` | z 400, 700 | -0.96 | -0.00 | +0.02 | +0.02 |
| CLDN15 Tomogram 8, 2 and 3 | `flipped` | 39 planes, z 398 to 5202 | -0.36 | +0.01 | -0.02 | -0.03 |
| qKO Tomogram 1, 1 and 2 | `flipped-rotated` | z 349, 449, 649, 749 (as read), 498, 598, 798, 898 (mirrored); 29 px box | -0.12 | -0.02 | +0.00 | +0.03 |

"Rows mirrored" is the label with its rows reversed, which for `same` is what `imod-model-mask` draws;
"sections mirrored" is the label of plane nz - 1 - z. qKO Tomogram 1 is the noisiest (0.168 nm voxels, contours
running in every direction of the plane); its MRC header's last label, `clip: rotx - rotation by -90 around X`,
says the same as the measurement. Its row uses a 29 px box mean, about the width of a membrane at that voxel size;
with the 13 px box of the other rows it reads -0.05, -0.02, +0.02, +0.02, and seven of the eight contours on
those planes are darker under the line than beside it.

**Not confirmed: qKO Tomograms 2, 3 and 4.** They have the layout of CLDN15 Tomogram 8 (`flipped`, a
reconstruction as `tilt` wrote it) and the same model flags, and are read by the same rule. Tomograms 2 and 3
were not measured. Tomogram 4 was, and the measurement did not decide which way its sections run along the
file's y: its membranes lie almost in the stored z planes (a contour moves one plane in about ten pixels of x),
so they cut a plane as a band wider than the box the statistic compares against. On 16 planes between z 2500
and 3625 (29 px box) the darkness was +0.03 as read, -0.08 with rows mirrored, -0.01 and -0.02 for the other
two, over about 3000 label voxels each. Profiles along z across two of its contours (800 columns, 9 rows about
the contour's row, in sd of the band) did not decide either: on section 1020 of 1820 the dip is -0.27 at 8
planes from the line for file y = k against -0.20 at 6 planes for file y = ny - 1 - k (the two rows are 221
apart, near mid-thickness); on section 320 neither row shows a dip at the line. So for these three labels the
row direction rests on CLDN15 Tomogram 8 and on qKO Tomogram 1, whose model stores its sections as Tomogram 4's
does (whole numbers) and reads right. If a review of their crops shows the lines beside the membranes, the
sections run the other way in those files and a successor of this snippet needs a param for it.

## Known limits

- Lines only. Closed contours are not filled (`imod-model-mask` fills planar ones, on an image whose first row
  is the top one); meshes are skipped, so nothing is interpolated between traced sections: a section without a
  contour is empty.
- A flipped model on a tomogram that was flipped (`clip flipyz`, `trimvol -yz`) instead of rotated has the
  shape of `flipped-rotated` and would be read as such, mirrored in z. Nothing in the two headers tells them
  apart; the MRC's header labels do, and the measurement above does.
- A sub-voxel question stays open for flipped models: whether a stored `k + 0.5` is section `k` (taken here) or
  a rounding of `k + 1`. One voxel of 0.168 nm against a membrane 30 voxels thick could not be measured.
- A model saved on a binned or sub-area load of the tomogram is refused by its shape, not rescaled.
- ASCII models and older binary versions are refused; scattered-point objects are refused; contour flags other
  than "open" are ignored; all objects go into one binary mask, with no ids per object or contour.
- The MRC header's axis order must be 1 2 3, as `mrc-http-3` requires of the raw.

## Example

`examples/empiar-13540-claudin15-tight-junction-cryoet.yaml`: the 17 tomograms through `mrc-http-3` and the 15
that have models, each with both membranes in one label. The binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a
commit that contains the snippet.
