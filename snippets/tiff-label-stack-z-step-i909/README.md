# tiff-label-stack-z-step-i909

Reads a label stack that has a whole number of z planes for every plane of its raw, and presents it on the raw's
z grid: one stored plane in `z_step`.

Why it exists: two of the four masks of BioStudies **S-BIAD2103** ("3D imaging of mouse adipocytes in situ", record
`s-biad2103-mouse-adipocytes-3d-confocal`) are Cellpose outputs of a copy of their image that was denoised and
scaled x2 in z (`..._denoised-scaleZx2_cp_masks_Filtre.tif`), while the deposited images are not scaled:

| pair | image (z, y, x), header z spacing | mask (z, y, x), header z spacing |
|---|---|---|
| Series001 | 56x512x512 RGB, 5.0008 um | 112x512x512 float32, 2.5 um |
| Series003 | 82x512x512 RGB, 5.0008 um | 164x510x492 float32, 2.5 um |

`tiff-zip-member-box-i733` reads each file on its own grid, so smoke fails with `label 2 zyx [112, 512, 512] does
not match raw 2 zyxc [56, 512, 512, 3] outside c`. The other two pairs of the deposit (the mosaics, whose images
are the scaled copies themselves) have equal shapes and need nothing new.

## What it presents

One url: the label stack, a plain URL or a zip member (`<zip url>::<member>`). The raw is bound on its own with the
snippet that reads it.

- `array[z, y, x] = file[z_first + z * z_step, y, x]`, axes `zyx`: a stored plane, never a mix of two, with every
  row and column as stored. With `z_step: 2` the 112 planes become 56 and the 164 become 82.
- **dtype.** Ids stored as floats (these files: float32) are presented as **uint32**. Every value a read decodes is
  checked to be a whole number from 0 to 4294967295; a read that meets anything else raises with the plane and
  the value. Nothing is rounded. An integer or boolean stack keeps its dtype.
- `voxel_size_nm` from the label's ImageJ header (`unit`, X/YResolution, `spacing`), z multiplied by `z_step`:
  1155.0 nm in y and x and 5000 nm in z here (the images say 1155.5 and 5000.8; the raw's is the one to use).
- `access` `plane` (`file` for a deflated zip member or a server without Range). A plane is read by byte offset,
  only the rows a region asks for, then cut to its columns; a page that is not plain uncompressed rows is decoded
  whole by tifffile and cut.
- Refused, with what the file is: a single plane, RGB or palette pages, a stack with a channel or time axis, an
  ImageJ stack behind one IFD (over 4 GiB), more or fewer than one url.

## Params

- **`z_step`** (always needed). How many stored planes the file has for one plane of the raw. Without it, or with
  one that does not divide the file's plane count, the error states the file (`the file has 112 z planes of
  512x512 (y, x), float32, header voxel size z 2500 nm, y 1155 nm, x 1155 nm`) and lists every choice with the
  planes it leaves (`z_step 1: 112 planes; z_step 2: 56 planes; z_step 4: 28 planes; ...`). Choose the one whose
  plane count is the raw's z, which smoke's mismatch error gives. The header spacings are a second witness (2.5 um
  under 5.0008 um), not needed for the choice.
- **`z_first`** (0 to `z_step` - 1, default 0). Which of the `z_step` stored planes under an array plane is kept.
  No header says it; it is 0 unless the label was measured against its raw and another plane fits better. For
  the two files here it was measured (below) and is 0.

**A mask with fewer rows and columns than its image** (Series003: 510x492 under 512x512) is not this snippet's
param. The mask is a window of the image and the binding cuts the raw to it with the box of
`tiff-zip-member-box-i733` (`y_first: 2, y_last: 511, x_first: 10, x_last: 501`), so that only pixels with a label
are presented and no background is made up for the 2 rows and 20 columns nobody segmented. The corner is stated
nowhere (the mask's header has calibration only) and was measured, below.

## What was measured

All four files were read whole through the harness `io` on 2026-12-16 (image red channel = Nile Red, which fills
the cells: mean 176.6 inside ids against 15.0 outside on Series001's middle plane; green 15.3 against 9.0; blue
is 0 everywhere). Both masks hold whole numbers only: Series001 25 ids, largest 71; Series003 41 ids, largest 46.

**z: stored plane 2z lies on image plane z (`z_first` 0).**
- Edges of the cells. Where the mask enters a cell going down the stack, the image's z-derivative is largest at
  image z = j/2 + 0.75 (Series001; j the mask plane) and j/2 + 1.0 (Series003); where it leaves a cell, the
  derivative is most negative at j/2 - 1.0 in both. The mask is thus about one image plane taller than the bright
  cell at each end, and its middle lies at image z = j/2 - 0.1 and j/2 + 0.0: mask plane 2z on image plane z, to
  about a quarter of an image plane. Plane 2z + 1 is half an image plane deeper.
- Whole planes. The Pearson r of the binary mask (id > 0) with the image, pooled over the planes both have, for
  mask plane 2z + b against image plane z: Series001 0.565, 0.564, 0.557, 0.545 for b = -2, -1, 0, +1; Series003
  0.612, 0.612, 0.609, 0.600. Of the two planes the file has for an image plane, 2z fits better than 2z + 1 in
  both. The peak lies one to two mask planes earlier; a signal that fades with depth (a cell brighter at its top)
  would pull this score that way, which is a guess and was not tested. The edges, where top and bottom pull
  opposite ways, are what decides.
- It matters little: planes 2z and 2z + 1 carry the same id on 92.7 % of the pixels that are in an id on either.

**Series003 y/x: the mask's corner is at row 2, column 10 of the image.** The binary mask was slid over the image
on every third image plane. The pooled r peaks at (dy 2, dx 10): 0.6173, against 0.5552 at (0, 0); vertex of a
parabola through the peak 2.12, 10.15; r one column either side 0.6162 and 0.6167, four columns away 0.602. The low,
middle and high third of z each peak at (2, 10). dx 10 is the middle of the 20 columns; dy 2 is the end of the range
a 510-row window has in 512 rows (0 to 2). The same search on Series001 (equal shapes, shifts of -10 to +10 allowed
on a trimmed mask) peaks at (0, 0), 0.5217.

**Read back through the binding** (raw by `tiff-zip-member-box-i733`, label by this snippet), mean of the raw's red
channel inside / outside the ids: Series001 166.6 / 5.5, 176.6 / 15.0, 155.8 / 33.9 on planes 14, 28, 35;
Series003 196.3 / 6.9, 172.1 / 23.0, 146.6 / 31.4 on planes 20, 41, 51. Every plane of both labels read through the
snippet equals the file's plane 2z.

## Known limits

- **The masks are about 1 to 2 % larger than their images in y and x, and no reader can undo that.** Found while
  measuring: the local shift of single cells (33 on Series001, 59 on Series003; median 0, 0 in both) drifts across
  the picture by -4.7 px (dy over the rows) and -4.6 px (dx over the columns) on Series001, and by -5.4 px and
  -1.0 px on Series003. A search over a scale about the centre agrees, by r and by an edge score: a mask pixel at
  distance D from the centre lies on the image at 0.985 to 0.99 D (Series001, both axes; Series003 0.98 to 0.985
  in y, 0.995 in x). Labels are therefore right at the centre and up to 3 to 5 px outward of their cells at the
  borders (a cell's cross-section is 70 px across at the median, 30 to 93 px from the 10th to the 90th percentile). Where it comes from is not known (the masks were made on a denoised copy
  that is not deposited). For Series003 it also means the quarters of the picture peak at dy 5 (top) and dy 1
  (bottom) instead of 2; 2 is the pooled peak and the largest a window allows. A person may decide that this
  leaves the two Series pairs out; the snippet resamples nothing (SPEC §2).
- **The offsets are measured, not stated by the authors**, and the r peaks are broad (soft-edged cells tens of
  pixels across): whole-pixel precision for the pair as a whole, not per cell.
- **z to a quarter of an image plane**, and the mask is about one image plane taller than the cell at each end.
- **Deep planes are weak**: in the last third of z the image fades and r at the offset falls to 0.22 (Series001,
  where the y/x search no longer has a peak inside +-8 px) and 0.31 (Series003, still peaking at 2, 10), against
  0.75 to 0.81 in the other thirds.
- **The masks are automatic** (Cellpose, then the authors' filter step named in the file names), not ground truth.
- The planes left out (`2z + 1`) are not readable through an array with `z_step: 2`.
- `z_step` must divide the plane count; a label that is not a whole multiple of its raw in z is not this
  snippet's. Full-width rows are read for a box, then cut to its columns.
