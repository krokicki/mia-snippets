# npy-patches-at-regions-i915

Reads **annotated patches that are kept apart from the volume they were cut from**, as two NumPy `.npy` files, and
presents them as a label volume on the volume's grid:

- a `(n, h, w)` array, n patches of one size, each holding class values (here float32 `(100, 256, 256)` of 0.0
  and 1.0);
- a `(3, n)` array of whole numbers, one column per patch: **row 0 the row of the patch's first pixel (y), row 1
  its column (x), row 2 the plane it lies on (z), all counted from 0**.

The array is `zyx` uint8 of the size `params.shape` names, the raw volume's. Patch k fills rows
`r[0, k] .. r[0, k] + h - 1` and columns `r[1, k] .. r[1, k] + w - 1` of plane `r[2, k]`, as stored (no transpose),
and every other voxel is 0.

Why it exists: the manual segmentations of Zenodo 4317170 (FIB-SEM of porous polymer films) are 100 patches of
256 x 256 per volume, `manual_segmentation_HPC<nn>.npy`, with `segmentation_regions_HPC<nn>.npy` saying where in
the 200 x 2247 x 3372 volume each was drawn. `npy-volume-i633` reads the patch file as a `(100, 256, 256)` float
volume, which is neither on the raw's grid nor an integer label, and no snippet read the second file.

## Label values

**A patch pixel is its stored value + 1; 0 is a voxel outside every patch.** In a patch every pixel is annotated,
the stored 0 included, while 0 in a label volume means that nothing was annotated there (the harness looks for
nonzero pixels to place a crop on an annotation). Adding 1 keeps the two apart and keeps the stored order:

| stored | label id | in Zenodo 4317170 |
|---|---|---|
| (outside the patches) | 0 | not annotated |
| 0 | 1 | pore |
| 1 | 2 | solid (the polymer) |

Stored values must be whole numbers 0..254 (bool, integer, or float such as 0.0 / 1.0); a patch that holds anything
else raises when it is read, with its smallest and largest value. Nothing else is changed.

That stored 0 is pore in Zenodo 4317170 is from the files and the deposit's code: the share of zeros in the three
patch files is 21.7 %, 29.5 % and 44.9 % for the films with 22 %, 30 % and 45 % HPC leached out (HPC22, HPC30,
HPC45), which is the pore space; `extract_data_training.py` balances the classes under the comment "Extract pore
and solid pixels" as `M == False` and `M == True`; and the raw is darker under the zeros (the pores are the dark
regions of the slices).

## What the three rows mean, and how that was settled

Neither file documents the rows. For Zenodo 4317170 they were settled three ways, which agree:

1. **The deposit's Python code.** `preprocess_data.py` loads slice file `HPC<nn>_<z+1>.tif` into
   `data[:, :, z]`, an array `(2247, 3372, 200)` = (rows, columns, slices). `extract_data_regions.py` cuts, for
   patch k of `segmented_regions = np.load(segmentation_regions_HPC<nn>.npy)`,
   `data[r0 - 128 : r0 + 256 + 128, r1 - 128 : r1 + 256 + 128, r2 - 5 : r2 + 6]`: a margin of 128 pixels and 5
   slices around a patch whose first pixel is row `r0`, column `r1` of slice index `r2`, counted from 0. So the
   rows are (y, x, z), a corner and not a centre.
2. **The deposit's Matlab copy.** `manual_segmentation_HPC22.mat` holds the same 100 patches (`M{k}` equals patch
   k of the `.npy`, rows and columns as stored) and `region_coord_list`, which is the `.npy` array **plus 1 in every
   entry** of all three rows. Matlab counts from 1, and `postprocessing.m` cuts
   `(r1 : r1 + 255, r2 : r2 + 255, r3)` with it. So the `.npy` counts from 0 on all three axes.
3. **The raw under the patches.** For 10 patches of HPC22, the correlation of the mask with the raw (smoothed
   over 5 x 5 pixels) is on average 0.512 on plane `r2`, against 0.463 one plane before, 0.476 one plane after
   and 0.425 two before; plane `r2` is the best of the four for 9 of the 10. Within the plane, of the shifts of
   -4..4 pixels in y and x the average is highest at no shift. Plane index `r2` is the slice file
   `HPC<nn>_<r2 + 1>.tif`, the file names counting from 0001.

`extract_data_training.py` takes its training neighbourhoods one pixel up and left of the labelled pixel
(`number_of_pixels_margin - 1 + rows`). That is how the deposit's networks were trained, not where the patches
lie: the three checks above place them without that shift.

The three volumes of the deposit share one `(3, 100)` array (the three files hold the same numbers): the patches
were drawn at the same 100 places of each film. They lie on 81 of the 200 planes and none overlaps another.

## What it reads

- **URLs.** Exactly two files, the patches and the array that places them, in either order: they are told
  apart by their number of dimensions (3 and 2). Each is a plain URL or a zip member (`<zip url>::<member>`); a
  glob is taken when it stands for one file.
- **Files.** What `np.save` writes, format 1.0, 2.0 or 3.0, C or Fortran order, either byte order. The headers
  are parsed with `numpy.lib.format` and the values taken from the bytes; nothing is unpickled and an object
  array is refused. The patches are bool, integer or float; the placing array is `(3, n)` for the patch file's n,
  of whole numbers from 0 (integers, or floats that are whole).
- **Array.** `zyx`, uint8, `params.shape`. `voxel_size_nm` is `None`: an `.npy` file states none.
- **Open** reads the two headers and the `(3, n)` array (728 bytes here), and checks that the two files fit each
  other and that every patch lies inside `shape`. No patch value is read. A deflated zip member cannot be read by
  range and is fetched whole at open, as `npy-volume-i633` does: the three patch files of Zenodo 4317170 are
  deflated members of 26 MB each that take 138 to 166 KB of the zip each.
- **Read** fills the region with the patches it meets and reads only those: a patch is one stretch of a
  C-ordered file (`h * w` values), read by range where the file is a plain URL or a stored member. A region
  that meets no patch reads nothing. A Fortran-ordered patch file is read whole on the first read. Patches read
  once are kept as uint8 (n * h * w bytes at most, 6.5 MB here).
- **Access** is `plane` (a read costs the patches of its planes), and `file` when the patch file had to be
  fetched whole. It is never `chunk`: the harness searches the whole plane of a label that is not chunked for
  annotation, which is how it finds a 256 x 256 patch on a 2247 x 3372 plane; a plane is cheap to give whole.

## Params and how they are chosen

Nothing here needs `harness describe`.

- **`shape`**: `[z, y, x]`, the size of the volume the patches were cut from. Always needed: neither file states
  it. It is the shape of the raw array the label pairs with, which `harness smoke` reports under `shapes.raw`
  (and names in its error when a label does not match its raw). Left out, open raises with what the files do say:

  ```
  params.shape is required: [z, y, x], the size of the volume the patches were cut from, which is the shape of
  the raw array this label pairs with (...). Neither file states it. The 100 patches of 256 x 256 (float32) of
  <patches url> lie on planes 3..195, rows 285..1981 and columns 256..3075 by <regions url>, so the volume is at
  least [196, 1982, 3076]
  ```

  A shape too small for a patch raises the same account; a shape that holds the patches but is not the raw's is
  smoke's error for the pair. Rows kept in another order (x, y, z) can show there
  too, as a volume that the raw's shape does not hold; the files cannot say more (see Limits).

## Limits

- The row order (y, x, z), the count from 0 and the corner are fixed, as Zenodo 4317170 keeps them. A deposit
  that keeps centres, counts from 1 or orders the rows otherwise needs another snippet; the files cannot say
  which they do, so it has to be settled from the deposit's code and the raw, as above.
- All patches have one size and lie on one plane each. Where two patches overlap on a plane, the later one in
  the file is on top (none overlaps in Zenodo 4317170).
- The label is sparse: 0.43 % of the voxels of a Zenodo 4317170 volume are annotated, and 119 of its 200 planes
  hold no patch. A crop drawn at random is unlabelled; crops aimed at annotation (the harness's plane search, a
  stage rule's `labelled` filter) find the patches.
- Classes above 254 are not read (uint8 ids).

## Tested on

`zenodo-4317170-polymer-film-fib-sem` (`examples/`): three raw volumes of 200 x 2247 x 3372 with the 100 patches
of each as its label. `harness smoke` is ok and fetched 46.3 MB, nearly all of it the first slice of each raw; the
six `.npy` members are 0.45 MB of the zip. Read through the snippet plane by plane, the label volumes hold
1,423,601 / 5,129,999 (HPC22), 1,935,918 / 4,617,682 (HPC30) and 2,940,209 / 3,613,391 (HPC45) voxels of id 1 /
id 2, the counts of 0 / 1 in the patch files, and patch 0 reads back at plane 31, rows 873..1128, columns
256..511. `harness crop --n 4` placed two of four crops on a patch (`placement: annotation`), where the overlay
shows the patch's edge and the pore outlines on the dark regions of the slice; with a seed whose first ten planes
hold no patch the harness's skips ran out and the four crops were unlabelled, which is the label's sparseness
and not a failed read.
