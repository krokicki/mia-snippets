# hdf5-pair-label-coarser-z-grid-i1352

Reads one zyx dataset of an HDF5 file from a plain URL by range, alone or as one of a **pair of files that are one
field on two grids**: an image, and a label volume that holds one plane for every `z_step` planes of the image and
may be a few rows or columns short of it. Both arrays are then the voxels the two files share.

Why it exists: **pytc/BvEM** on Hugging Face (record `hf-pytc-bvem-blood-vessel-segmentation`), six files that
each hold one gzip-chunked dataset `main` and no attribute:

| file | `main` (z, y, x) | dtype | chunks |
|---|---|---|---|
| `macaque_mpi_176-240nm.h5` (475 MB) | 450 x 1271 x 995 | uint8 | 29 x 80 x 63 |
| `macaque_mpi_176-240nm_bv_gt_cc.h5` | 450 x 1271 x 995 | uint8, ids 1, 2 | 29 x 80 x 63 |
| `mouse_microns-phase2_256-320nm_crop.h5` (19.6 GB) | 2495 x 3571 x 5145 | uint8 | 39 x 56 x 161 |
| `mouse_microns-phase2_256-320nm_crop_bv_v4.h5` (47 MB) | 624 x 3570 x 5144 | uint8, 0/1 | 20 x 112 x 161 |
| `human_h01_256-264nm_crop.h5` (39.9 GB) | 661 x 7752 x 13500 | uint8 | 11 x 122 x 422 |
| `human_h01_256-1056nm_bv_gt_crop_cc.h5` (63 MB) | 166 x 7752 x 13500 | uint16, ids up to 1551 | 3 x 122 x 422 |

`hdf5-float-mask-channel-i1078` returns each dataset as stored, so smoke refuses the mouse and human labels
(`label 1 zyx [624, 3570, 5144] does not match raw 1 zyx [2495, 3571, 5145] outside c`). The catalog's readers of
labels on a coarser grid are for TIFF.

## What it presents

- **One url**: the dataset as stored, axes `zyx` in storage order, the file's dtype.
- **Two urls**, the file to present and then the other file of its pair. The file with more planes is the finer
  one (equal planes: more rows, then more columns). Voxel `(r, y, x)` of the coarser file lies on voxel
  `(r * z_step + z_shift, y + y_shift, x + x_shift)` of the finer, and the array is:
  - the coarser file first (the label): its stored voxels that have a voxel in the finer file;
  - the finer file first (the image): the planes, rows and columns of it that a voxel of the coarser lies on.

  The two arrays have one shape. The image planes between two annotated planes are in neither array: nobody
  annotated them, and presenting the label on the image's grid would hand them on as background. Nothing is
  interpolated and no voxel is made up. Of the second url only the header is read (its dataset's shape).
  Two files of one shape with `z_step: 1` are one grid, as stored.
- `voxel_size_nm` is `None`: these files state none (their names do, and the record).
- `access` is `chunk` (`plane` for an unchunked dataset, `file` for a deflated zip member or a server without
  Range, which is fetched whole). A read decodes the chunks under its box through h5py, in one call for a box
  several planes deep; a box k planes deep of the image spans k * `z_step` stored planes.
- Refused, with the file's datasets listed (dtype, stored shape): a key that is not there, a file with several
  datasets and no key, a dataset that is not numbers, or not of three dimensions. A float dataset is returned as
  stored (a float label is for `hdf5-float-mask-channel-i1078`).

**Nothing walks the file.** A dataset is opened by its key; the datasets an error lists are found by opening
group members one at a time. h5py's `visit`/`visititems` (and `harness describe` on these files, whose header
probes timed out for the record) make HDF5 compute each object's metadata size, which reads the whole chunk index
of a dataset: 1.1 GB of range requests into the mouse image before it was stopped. Through this snippet each of
the six files opens in under a second and smoke of the whole binding fetched 15.2 MB.

## Params

- **`key`**: the dataset's HDF5 path in the first url. Left out, the file's one numeric dataset. The error for a
  wrong or missing one lists what the file holds.
- **`other_key`** (two urls): the same for the second url; default `key`.
- **`z_step`** (two urls, always needed): planes of the finer file for one of the coarser. No file states it.
  Without it the error gives both shapes, their ratio and the steps at which the counts cover each other
  (`... 3.998 planes for one. The steps at which the plane counts cover each other: z_step 4: 2495 planes at one
  in 4 are 623 or 624`). The record or the file names (a z voxel size for each file) say which it is.
- **`z_shift`, `y_shift`, `x_shift`** (two urls): where index 0 of the coarser file lies in the finer, as whole
  voxels of the finer; negative where the first coarse voxels have none. The same values go in the label's and
  the raw's source. A shift defaults to 0 where the extents cover each other (z: the coarser has exactly
  ceil(fine / z_step) planes; y, x: equal counts). Otherwise it is needed, since no file says which voxels have
  no partner, and the error lists the shifts that keep every voxel of the smaller extent with what each keeps
  and drops (`x_shift 0: 5144 columns, the coarser file's 0..5143 on the finer's 0..5143, the finer's first 0 and
  last 1 have none in the coarser; x_shift 1: ...`). Any other whole number that leaves an overlap is taken.
  It is chosen by measuring the label against the image, as below, never from a header.

## What was measured (2026-12-18, through the harness `io`)

Score: the correlation (NCC) between the label mask (id > 0) and the image's grey values in a window, the vessel
lumen being brighter than the tissue around it; label plane `i` against image plane `4i + o`, mask row `y`
against image row `y + dy`.

**Mouse, z.** 12 label planes (20 .. 620), the 768 x 768 window with the most mask edge of each. Mean NCC by
`o`: -8 0.240, -4 0.313, -2 0.345, **-1 0.360, 0 0.357**, +1 0.339, +2 0.342, +4 0.296, +8 0.205. On the 37 tiles
of 128 x 128 where the mask changes most from one label plane to the next (5 planes): -9 0.309, -4 0.448,
-1 0.507, 0 0.509, **+1 0.516**, +2 0.511, +3 0.502, +4 0.484, +9 0.361. The peak stays at 4i from plane 20 to
plane 620, so the step is 4, and it lies between -1 and +2: `z_shift` 0, the default (624 = ceil(2495 / 4)).
Image planes 0, 4, .. 2492 are presented.

**Mouse, y and x.** Same 12 windows, image planes 4i-1 .. 4i+2. Mean NCC by `dy` (at `dx` 0): -4 0.3441,
-3 0.3493, **-2 0.3517, -1 0.3516**, 0 0.3492, +1 0.3438, +2 0.3351; by `dx` (at `dy` 0): -4 0.3433, -3 0.3489,
**-2 0.3514, -1 0.3515**, 0 0.3492, +1 0.3442, +2 0.3356; both: (-2, -2) 0.3546, (-1, -1) 0.3539, (0, 0) 0.3492,
(+1, +1) 0.3387. The curves are symmetric about -1.5 in both directions. The label is made of 4 x 4 blocks (plane
100: 90 % of its mask edges lie at rows 0 mod 4 and 89 % at columns 2 mod 4), which is what a mask drawn on every
4th pixel and repeated 4 times looks like: a block then sits 1.5 pixels past the pixel it was drawn on. So the two
shifts the plain reading offers are both off: the label's origin on the image's origin (0) by 1.5 pixels, the
image's first row and column unlabelled (+1) by 2.5. -1 and -2 fit alike (0.5 pixel); the binding takes
`y_shift: -1, x_shift: -1`, which drops less: label rows 1..3569 on image rows 0..3568 and columns 1..5143 on
0..5142, shape 624 x 3569 x 5143. The first label row and column and the last two image rows and columns are in
neither array. The differences are small (a label block is 4 pixels wide) and a reviewer who prefers the plain
origin sets 0 in both sources.

**Human.** Same rows and columns in both files, and the mask outlines the vessels on image planes 400, 404, 408
and 412 with label planes 100 to 103 (looked at). Along z the label has less than its 166 planes: planes
(1, 2), (3, 4), .. (163, 164) are pairs that agree in 96 to 100 % of their mask (intersection over union), while
neighbours of different pairs agree in 44 to 57 % (from plane 4 on); plane 0 stands alone and plane 165 is all but empty. So an
annotation covers 8 image planes, and z cannot be measured finer than that: over 16 label planes the NCC is flat
(0.189 to 0.202 for `o` -14 .. +16), and on the tiles of 7 planes where the mask changes most it is level from -5 to +8
(0.242 to 0.255) and falls outside (0.200 at -14, 0.211 at +12). `z_shift` 0, the default, is the one shift at
step 4 that keeps all 166 planes (4 * 165 = 660, the image's last plane), and it lies within what was measured.
The step 4 is the file names' (1056 nm against 264 nm). Image planes 0, 4, .. 660 are presented.

**Macaque.** One shape in both files; bound with one url each.

## Limits

- Three of four image planes of the mouse and human volumes are never presented: they have no annotation.
- The human label's planes repeat in pairs and its last plane is almost empty; that is the file.
- Only whole-voxel shifts and a step along z. A label scaled in y or x is another snippet's
  (`tiff-stack-label-on-coarser-zyx-grid-i1259` does it for TIFF).
- Datasets of three dimensions in z, y, x order only; no `axes` param, no channel axis.
- No voxel size is read from attributes.
