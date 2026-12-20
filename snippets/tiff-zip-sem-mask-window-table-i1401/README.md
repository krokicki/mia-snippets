# tiff-zip-sem-mask-window-table-i1401

Reads the FIB-SEM slices and two HR-SEM cross-sections of Zenodo 8350566 (`ResearchData.zip`, NVP/C sodium-ion
battery particles) together with their segmentations, each pair on one grid. A segmentation is a window of its
image at a place no file states (`FinalSegmentation/Readme.txt` names the grey values only, `ASV.log` the
milling steps). This round measured the windows on the pixels and the snippet holds them, by member name.

| urls (`<zip url>::` + ) | array | what it is |
|---|---|---|
| `FIB-SEM-tomography-imagestack/NVP_8_SV_*.tif` (all 200) | zyx (200, 576, 865) uint8, `plane` | plane k = slice file k + 1, `slice[306 + SHIFT_Y[k] + y, 158 + SHIFT_X[k] + x]` |
| `FinalSegmentation/FIB-SEM_segmented_image_data_3D.tif` | zyx (200, 576, 865) uint8, `file` | 1 where the file holds 255 (NVP), else 0; the file's rows 0 to 575 and columns 0 to 864 |
| `HR-SEM-x-sections/NVP2_6500VSz_007.tif` | yx (722, 670) uint8, `plane` | rows 154 to 875, columns 354 to 1023 of the image, one of its three equal samples |
| `HR-SEM-x-sections/NVP2_6500VSz_008.tif` | yx (852, 1010) uint8, `plane` | rows 0 to 851, columns 0 to 1009 |
| `FinalSegmentation/NVP2_6500VSz_007_segmented.tif`, `..._008_segmented.tif` | yx as its image, uint8, `plane` | 1 where the file holds the value of `class`, else 0 |

## What the catalog could not bind

`tiff-zip-staged-run-box-i808` opens the slices (200 x 884 x 1024) and `tiff-zip-member-box-i733` the mask
(200 x 578 x 866), and smoke refuses the pair: `label 0 zyx [200, 578, 866] does not match raw 0 zyx
[200, 884, 1024] outside c`. Two more things came out of the measurement that no box param covers: the mask does
not lie at one place on every slice, and it holds 11,564 voxels of 127.5 besides 0 and 255, which
`dtype: uint8` of i733 refuses as soon as a read meets one (11,327 of them are in plane 198).

## What was measured (FIB-SEM)

The zip was staged whole (413,222,140 bytes); slices and mask were decoded with tifffile.

1. **Every placement, per plane.** A plain grey-value correlation finds nothing (the bright platinum and the
   charging beside the particle outweigh the pores). Both pictures were therefore high-passed (the picture
   minus its mean over 21 x 21 pixels) and the mask was correlated with the slice of the same z at every
   placement, the slice padded by 128 pixels so that a window reaching beyond it could win too: 563 x 415
   placements on each of the 200 planes, scores as z-scores over the placements. On every plane from 5 to 199
   the best placement is within 2 rows and 1 column of **(306, 158)**, the bottom-right corner of the slice
   (884 - 578, 1024 - 866): z-score 18.7 (plane 5) to 86.3, against at most 14.4 for the best placement more
   than 6 pixels away (best / next at least 3.4). Planes 0 to 4 hold 87 to 4,739 NVP voxels; planes 3 and 4
   still peak at (306, 158) and (305, 158) with 6.7 and 12.4, planes 0 to 2 have no peak.
2. **z, mirrorings.** At the window, mask plane k against every slice (planes 5, 25, ..., 199): slice k or a
   neighbour whose score is within 0.02 of it is first (r 0.09 to 0.50), the slice at the reversed index gives
   at most 0.011 (plane 100 aside, whose reversed index is its neighbour 99) and the mask mirrored in y, x or
   both at most 0.011. With the shift of point 4 allowed, slice k
   is first on 165 of the planes 6 to 199 and k - 1 or k + 1 on the other 29 by a small margin (the structure
   changes little over 20 nm). File number = z index + 1, no reversal, no mirroring.
3. **No rescaling or rotation.** The window was cut into 3 x 3 blocks and each block's best shift taken by
   itself (planes 40, 100, 150, 199): all blocks of a plane agree to within a pixel (plane 150: (0, 1) in all
   nine; plane 100: (1, -1) in six, (0, -1) in three). A scale or a turn would move opposite blocks apart.
4. **The per-plane shift.** The exact correlation at the 81 shifts of up to 4 pixels about the corner, per
   plane: (0, 0) is best on 100 of the planes 6 to 199 and a shift of one pixel (twice of 2 rows: planes 134,
   157; once of -2: 112) on the other 94. The shifts are real: all blocks of a plane share them (point 3); they
   follow the slices' own jitter (the shift between slice k and k - 1, measured without the mask, correlates
   with the difference of the two planes' mask shifts at 0.77 in y and 0.65 in x); and they matter (plane 134:
   r 0.282 at the corner, 0.421 at (2, 1); median over the planes 0.328 at the corner, 0.351 at the table). A
   second high-pass (9 x 9) gives the same shift on 188 of 194 planes and one a pixel off on six. So the slices
   jitter by a pixel from one to the next and the mask does not (it was made on aligned or 3D-smoothed data);
   the stack's larger breaks are in the mask too (planes 49 and 71 hardly correlate with the plane before at
   any shift of up to 4 pixels; mask plane 49 fits slice 49 at 0.216 and slice 48 at 0.056). Planes 0 to 4,
   where nothing can be measured, are bound at the corner.

`SHIFT_Y` / `SHIFT_X` in `snippet.py` are that table. Because the window sits in the slice's corner, a plane
shifted down or right would need rows or columns beyond the slice, so both arrays leave out the mask's last
2 rows and last column (576 x 865 of 578 x 866): every plane's window then lies inside its slice. What is left
uncertain is one pixel on the six planes where the two high-passes differ.

**127.5.** The Readme says 255 is NVP and 0 its complement. The 11,564 voxels of 127.5 are in no class and are
presented as 0. A value other than 0, 127.5 or 255 is refused when the mask is read.

## The HR-SEM pairs

The images are 943 x 1024 RGB with three equal samples; rows 884 to 942 are the instrument's data bar. Each
segmentation was searched, high-passed as above, at every placement on each of the three images (padding 96):

| segmentation | on 006 | on 007 | on 008 | bound |
|---|---|---|---|---|
| `_007_segmented` (722 x 670) | 4.2 | **51.8 at (154, 354)**, next 11.1 | 4.7 | image 007, rows 154 to 875, columns 354 to 1023 |
| `_008_segmented` (852 x 1010) | 4.1 | 3.7 | **32.0 at (0, 0)**, next 6.6 | image 008, rows 0 to 851, columns 0 to 1009 |
| `_009_segmented` (884 x 1022) | 3.8 | 4.7 | 3.8 | none: its image is not in the zip |

A segmentation belongs to the image of its own number. At the bound corner the segmentation's values correlate
with the grey values at 0.849 (007) and 0.840 (008), against 0.836 and 0.826 one pixel off; the mean grey is
122 / 90 / 75 (007) and 106 / 77 / 64 (008) in NVP / pores / carbon. Both windows end above the data bar.
`_009_segmented` and image 006 stay unbound, and the snippet refuses them. Each file also holds 24 (007) and 51
(008) pixels of 127, which no document names: they are in no class.

## Params

- `class` (`nvp`, `pores` or `carbon`): only for an HR-SEM segmentation, and required there. The file holds the
  three classes as 255, 128 and 0 (`FinalSegmentation/Readme.txt`); the array is the 0 / 1 mask of the one
  named, so a binding has one label entry per class, all paired with the same image. Without it the open fails
  and lists the three. Nothing else is chosen: the member names choose the array, and an url that names
  anything else is answered with the list of what the snippet reads. No param needs `harness describe`.

## What it reads, and limits

- **Urls.** `<zip url>::<member or fnmatch glob>`, one zip. The snippet calls `io.fetch(<zip url>)` once and
  reads members from the staged file (zipfile checks each member's CRC-32); it never asks `io` for a member,
  since all are deflated and zenodo.org limits requests. The slices must be all 200, numbered 001 to 200: the
  window is held per plane.
- **Shapes are checked.** Every slice's header is read at open; a member whose shape, dtype or page count is
  not what the window was measured on is refused. The snippet is for this deposit and no other.
- **Access.** Slices `plane` (a read inflates and decodes one 0.9 MB member; the last one is kept). The mask is
  `file`: its member is one deflated stream of 400 MB with no way in but from its start, so the first read
  inflates it once and keeps the planes as uint8 (100 MB).
- **Voxel size.** The images report y and x from the FEI tag the microscope wrote (16.66 nm for the slices,
  5.0 nm for the HR-SEM images). No file states the slice thickness (20 nm in the record, from the paper), so
  the stack reports no z; the segmentations report none.
- **Pixels as stored**: no file here carries an Orientation tag.
- Not read: `VirtualStructures` (simulated), `TEM-images`, `EDX-data`.
