# tiff-lobe-masks-obj-bbox-tiff-grid-i832

A label only. Places **binary mask TIFFs that were rasterised from OBJ surface meshes and cropped to them** on
the grid of the **image TIFF the meshes were drawn in**, as one `zyx` label of the masks' type that holds their
values (0/255 here), the union of all masks given.

Written for BioStudies S-BIAD2441 (light-sheet stacks of human fetal lungs), where each specimen folder holds

```
Biomarker/<specimen>_<marker>.tif    the image: an ImageJ stack, e.g. SM8_Epcam.tif 215 x 938 x 903 uint16
Mask/<specimen>_<lobe>[_<n>um].tif   one mask per lobe: an ImageJ stack of 0/255 uint8 with its own isotropic
                                     voxel size (7 um in SM8), cropped to the lobe: SM8_LL.tif is 47 x 87 x 59
Mesh/<specimen>_<lobe>.obj           the surface the mask was rasterised from: Meshlab text, `v x y z` in um
```

A mask on its own cannot be paired with the image: it has another voxel size and another shape, and no file
states where its crop lies. The mesh does: the mask is the voxelisation of the mesh's bounding box.

## urls

In any order, told apart by their first bytes (TIFF magic, or text with `v x y z` lines):

- **one image TIFF**, the grid. Only its header is read: sizes and ImageJ calibration (`unit`, `spacing`,
  `XResolution`, `YResolution`). A channel axis is passed over; the one other axis longer than 1 is z, whatever
  tifffile calls it (the 215 pages of SM8_Epcam.tif are tagged as frames and are z steps). Two such axes are
  refused.
- **for every mask TIFF, the OBJ it was rasterised from.** A mask and its mesh pair by *name key*: the file name
  without extension and without a `_<n>um` suffix, lower case, letters and digits only. `SM8_LL.tif` pairs with
  `SM8_LL.obj`, `REN972_LL_7um.tif` with `REN972_LL.obj`, `EH3822LU_4um.tif` with `EH3822_LU.obj`. The image is
  the one TIFF that no mesh pairs with.

No globs. A mask without a mesh, a mesh without a mask, or no image is refused with a list of every url: what
it is, its shape and voxel size or its vertex extents, and its name key.

The raw is read by another snippet (`tiff-zip-member-timepoint` with `axes: zyx` for SM8_Epcam.tif); the image
url is given to this one as well, for its grid.

## The mapping

Mesh coordinates are um from the corner of the image's first voxel, x the column, y the row, z the page.

- **Mask to mesh.** With s the voxel size in the mask's ImageJ header (per axis, never a constant) and `min` the
  smallest x, y and z of the mesh's vertices, mask voxel (page k, row j, column i) is the mesh's inside test at
  `min + ((i + 0.5) sx, (j + 0.5) sy, (k + 0.5) sz)`: it covers `[min + s i, min + s (i + 1))` on each axis.
- **Image to mesh.** Image voxel (z, y, x) has its centre at `((x + 0.5) vx, (y + 0.5) vy, (z + 0.5) vz)`, v the
  image's voxel size: its ImageJ calibration, or `voxel_um`. With `flip`, a centre c on a named axis lies at
  `size x v - c`.
- **Label.** An image voxel takes the value of the mask voxel that covers its centre (nearest neighbour, no
  interpolation): the largest where masks overlap, 0 where none lies.

`open_array` checks, for every mask, that it *is* its mesh's bounding box: on each axis the mask's size must be
the mesh's extent / s rounded up (59, 87, 47 for SM8_LL: extents 409.3, 607.8, 323.7 um / 7). A mask that is not
is refused with both sets of numbers, since nothing else says where it lies. A mesh that leaves the image by more
than one mask voxel is refused too, with the mesh's and the image's extents: it was drawn in another image, or
with another voxel size.

### What was measured (SM8)

None of this is stated by a file. On the mask side it is exact; on the image side it is measured on pixels.

| question | measurement | answer |
|---|---|---|
| is a mask its mesh's bounding box, and where does it start? | SM8_LL.obj and SM8_RU.obj filled at `min + (i + 0.5) x 7` give SM8_LL.tif (29,929 voxels) and SM8_RU.tif (11,909) with **no voxel differing**; sampled at `min + i x 7` the Dice is 0.94 and 0.92 | yes; voxel i covers `[min + 7 i, min + 7 (i + 1))` |
| axis directions | all five masks placed on SM8_Epcam.tif (z step 3.0): correlation r of log intensity with the label, and mean EpCAM inside it (382 outside): as stored **0.482 / 2591**; z mirrored 0.157 / 990; y 0.100 / 698; x 0.151 / 936 | no flip |
| z step | r for a z step of 2.8, 2.9, 2.95, **3.0**, 3.05, 3.1, 3.5, 4.0 um: 0.436, 0.477, 0.486, **0.482**, 0.466, 0.445, 0.269, 0.149 (mean inside 948 at 4.0) | 3.0 um, not the header's 4.0 |
| y, x scale | r at 1.6, **1.625**, 1.65 um: 0.457, **0.482**, 0.448 | the header's 1.625 um |
| origin | r at a shift of -7, -3.5, 0, +3.5, +7 um: x 0.476, 0.481, **0.482**, 0.481, 0.477; y 0.473, 0.479, 0.482, 0.483, 0.480; z 0.462, 0.473, 0.482, 0.486, 0.484 | 0 in x; flat over 0 to +3.5 um in y and 0 to +7 um in z, under one mask voxel: 0 kept |

With a z step of 3.0 the mask outlines lie on the airway walls in planes 60, 100 and 130 of SM8_Epcam.tif; with
4.0 they lie beside them. REN972, the other specimen looked at (`REN972_FOXP1-SOX2.tif`, 534 x 2 x 1249 x 1903,
header spacing 4.0; five `_7um` masks, all of which pass the bounding-box check), says the same on five planes:
mean of channel 0 inside the label 2059 at a z step of 3.0, between 1583 and 1836 at 3.25 to 3.75, 1635 at 4.0
(1045 outside).

## Params

- **`voxel_um`** `[z, y, x]`: the image's voxel size in um in the meshes' frame, each entry a number or `null`
  for what the image's header states. Left out: the header's. It is chosen by measuring, as above: place the
  masks with the header's values and with the candidates the study names, and keep the one for which the image is
  clearly brightest inside the label and the outlines lie on the structure (a crop's preview shows them). SM8
  and REN972 need `[3.0, null, null]`. An image without ImageJ calibration needs all three, and the error says what its header
  has.
- **`flip`**: letters of `zyx`, the axes on which the mesh frame runs against the image's. Left out: none (SM8).
  Chosen the same way: an orientation is right when the image is clearly brightest inside the label for it alone.

A value that does not fit raises an error that says what the files have (the image's layout and calibration, the
mesh's and the image's extents).

## Reading

- `open_array` reads the image's header, each mask's header and **each OBJ whole**, in pieces of 8 MiB of which
  only the running minimum and maximum are kept (a bounding box is nowhere but in the vertices). SM8: 5 MB for
  all eleven files. Other specimens' OBJ files are up to 520 MB; a 190 MB OBJ is scanned in under 2 s once it is
  on disk.
- `read` computes, per mask, which of the voxels asked for it covers, and reads from the mask only the rows of
  the pages under them: by offset when the mask is stored uncompressed in one piece (every mask seen), whole
  pages through tifffile otherwise.
- `access` is `plane`: a whole plane costs the rows of one page per mask.
- `dtype` is the masks' (all must share one; integer or boolean). `voxel_size_nm` is what the **image header**
  states (z 4000 nm for SM8), not `voxel_um`: the label is on the raw's grid and reports the raw's voxel size.
  Which of the header's 4.0 um and the meshes' 3.0 um is the physical z step is not decided here.

## Known limits

- **Only masks that have a mesh of their own.** In S-BIAD2441 that is 21 of the 101 masks, in 13 of the 43
  specimens (by `Files list_masks.tsv` and `Files list_Meshes.tsv`: SM8 and REN972 with five lobes each, and
  EH3138, EH3381, EH3419, EH3580, EH3822, EH3879-1, EH4189, EH4295, EH4326, EH4335, EH4358 with one). The other
  80 masks come with a mesh of several lobes (`_LW`, `_RW`, `_LU_LL`, `_FULL`, branch meshes `_B<n>`), whose
  bounding box is not the mask's: nothing in the deposit says where those masks lie, and this snippet refuses
  them.
- **The lobe masks are not the whole airway tree.** In SM8 about a quarter of the whole-lung mesh
  `SM8_FULL.obj`, filled at 7 um (32,775 of 129,423 voxels: the trachea and the main bronchi), lies in no lobe
  mask and is background in the label. `SM8_FULL.obj` is served at its url and listed in
  `Files list_Meshes.tsv`, but is not in the `Mesh/` directory index.
- The label is as coarse as the masks: 7 um voxels on a 1.625 x 1.625 x 3 um grid, so its outline has steps of
  about four pixels in a plane.
- Only SM8 was measured in full and REN972 on five planes; another specimen's `voxel_um` and `flip` are to be
  measured, not copied.
- A mask whose header does not state its voxel size (ImageJ `unit`, `spacing` and resolution) is refused; the
  `_<n>um` of a file name is not read as one.
