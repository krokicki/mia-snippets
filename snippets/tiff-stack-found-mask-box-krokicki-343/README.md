# tiff-stack-found-mask-box-krokicki-343

Reads one uncompressed TIFF stack from a plain URL by byte range, and pairs an image with an id mask that is a
smaller box of it at an offset no file states: the offset is found from the data.

Written for `s-biad2102-trout-adipocytes-3d-confocal` (issue 343): 24 RGB confocal stacks
(`image/<stem>_RGB.tif`, zyx + 3 samples, uint8) and their Cellpose instance masks
(`masks/<stem>_RGB_cp_masks_Filtre.tif` or `..._filtre.tif`, zyx float32). Each mask has its image's z count and
is 15 to 65 px smaller in y and in x. The ImageJ headers, the study text and the file list do not say where the
mask lies inside the image, and it differs from pair to pair, so `tiff-zip-member-box-i90` could cut the image
only with offsets that would be guesses.

## What it presents

Exactly one plain URL per array (no zip members, no globs). The file must be a stack whose planes lie in the
file one after another, uncompressed, with whole-byte samples stored pixel by pixel: what ImageJ writes, both
the stacks with one IFD per plane and the ones past 4 GB that have a single IFD (`images=N` in the description
and the data in one run; tifffile reports both as one series, and the snippet checks the run fits the file). Any
other TIFF raises with what the file is.

- **A file without samples** (tifffile `ZYX`) is an id mask, `zyx`. Float ids are presented as `uint32`; every
  value read is checked to be a whole number >= 0, and a read that meets another value raises. Integer files
  are presented as they are. No params.
- **A file with samples** (`ZYXS`, RGB) is an image, `zyxc`, in the file's dtype. Without params it is presented
  whole. With `mask_url` it is cut to the box of that mask: shape `(z, mask y, mask x, c)`, index 0 in y and x
  being the image's row and column at which the mask's first row and column lie.

Bind the image with `mask_url` as the raw and the mask with no params as its label. Both are then on the
mask's grid, voxel for voxel, and every voxel of the raw has the label the file gives it. The other way round
(the mask padded to the image's frame) would call the margin background, where the image shows cells that
were never segmented.

`voxel_size_nm` is what each file's ImageJ header says: `unit` with `XResolution`/`YResolution` for y and x,
`spacing` for z. The masks of the four M12 stacks have no `spacing`, so those labels report y and x only.

`access` is `plane`. A read fetches only the rows it covers (the rows are contiguous in the file; a 256-row box
of a 1371-px-wide float32 plane is 1.4 MB of its 5.1 MB, rounded up to `io`'s 1 MiB blocks), and nothing is
decoded: the bytes are the samples.

## How the offset is found

Nothing is read at open beyond the two headers. On the first `read` of a cut image (or the first look at
`array.meta`) the snippet reads, on five planes at 30, 40, 50, 60 and 70 % of the stack, the middle 512 rows of
the mask and the image rows that any shift could put under them. For each plane it marks the mask's
**boundaries**: the pixels whose 4-neighbour holds another value, that is the outlines of the cells and the thin
background gaps between them. For every shift `(dy, dx)` with `0 <= dy <= Yimage - Ymask` and
`0 <= dx <= Ximage - Xmask` it computes the Pearson correlation between that boundary map and the image's
`boundary_channel` under it, pooled over the five planes (computed for all shifts at once with an FFT). The
offset is the shift with the highest correlation.

It must be a clear maximum. The read raises, with the scores of every plane, unless all three hold:

1. the best pooled correlation is at least 0.05;
2. every shift more than 4 px from the best scores under 90 % of it (no second place that fits as well; a
   membrane is a few px wide, so the nearest shifts are close to the best by nature);
3. at least three of the five planes, each scored alone, put their own best shift within 1 px of the pooled
   one.

A wrong `boundary_channel`, a mask of another image and a blank mask all fail these and raise; nothing is
guessed and there is no param to force an offset. A mask of the image's own size needs no search (offset 0, 0).

The search costs about 30 MB per pair for the 20 smaller stacks and about 60 MB for the four M12 stacks
(measured with the headers: 40 and 65 MB), once per process and pair (the bytes are cached by `io` like any others). It is repeated in every process, on
the same planes, so it gives the same offset each time.

`array.meta` reports the result: `offset` (`y`, `x`), `score`, `best_elsewhere` (the best score more than 4 px
away), `searched` (the shifts the sizes allow), `rows` and, per plane, `z`, its own `best` shift and `score`.
The harness does not show it; the table below is what it said for this dataset.

## Params

- `mask_url` (on the image only): the plain url of the image's mask, the same url the paired label entry
  binds. Which mask belongs to which image is the dataset's naming rule and comes from the directory listing
  (`harness list <dir url>/`): here mask = image stem + `_cp_masks_Filtre.tif` or `_cp_masks_filtre.tif`,
  whichever the listing has. Set on a file without samples it raises and says where it goes; a mask with
  another z count, or larger than the image, raises with both shapes.
- `boundary_channel` (with `mask_url`; default 1): the image channel that is bright along the cell boundaries.
  It is chosen from what the record says about the stains, not from a file probe: here green (index 1, 5-DTAF,
  membranes), while red (0, Nile Red) fills the cells and blue (2) is empty. An index the image does not have
  raises with the image's channels; a channel that does not follow the boundaries leaves no clear maximum,
  and that error names the channels too.

No param needs `harness describe`.

## What it found on S-BIAD2102

All 24 pairs were searched through this snippet (`io` on `ftp.ebi.ac.uk`); all 24 pass the three conditions.
`max` is the largest shift the sizes allow, `planes` how many of the five agree alone within 1 px.

| image (`image/<stem>_RGB.tif`) | image y, x | mask y, x | max | offset y, x | score | best_elsewhere | planes |
|---|---|---|---|---|---|---|---|
| `2022-03-17_M12_TA ss cut 919g_zoneB` | 1960, 2879 | 1914, 2839 | 46, 40 | **25, 20** | 0.156 | 0.112 | 5 of 5 |
| `2022-03-18_M12_TA ss cut 559g` | 1967, 2839 | 1921, 2799 | 46, 40 | **24, 20** | 0.250 | 0.177 | 5 of 5 |
| `2022-03-31_M12_TA VISC_919g` | 1952, 2858 | 1906, 2818 | 46, 40 | **25, 20** | 0.388 | 0.253 | 5 of 5 |
| `2022-04-01_M12_TA VISC_559g` | 1970, 2864 | 1905, 2824 | 65, 40 | **35, 19** | 0.237 | 0.167 | 5 of 5 |
| `2022-04-07_M13_TA SSCUT_1407g` | 985, 1427 | 930, 1390 | 55, 37 | **29, 17** | 0.210 | 0.096 | 5 of 5 |
| `2022-04-07_M13_TA SSCUT_874g` | 990, 1436 | 948, 1406 | 42, 30 | **22, 20** | 0.212 | 0.144 | 5 of 5 |
| `2022-04-08_M13_TA VISC_1407g` | 983, 1430 | 951, 1410 | 32, 20 | **15, 10** | 0.326 | 0.157 | 5 of 5 |
| `2022-04-08_M13_TA VISC_874g` | 989, 1429 | 959, 1409 | 30, 20 | **15, 10** | 0.372 | 0.170 | 5 of 5 |
| `2022-04-14_M16_TA ss cut_1250g` | 985, 1429 | 925, 1389 | 60, 40 | **30, 20** | 0.330 | 0.160 | 5 of 5 |
| `2022-04-14_M16_TA ss cut_833g` | 1431, 979 | 1411, 959 | 20, 20 | **15, 9** | 0.061 | 0.036 | 4 of 5 |
| `2022-05-02_M16_TA visc_1250g` | 985, 1430 | 955, 1410 | 30, 20 | **15, 10** | 0.385 | 0.173 | 5 of 5 |
| `2022-05-02_M16_TA visc_833g` | 962, 1391 | 932, 1371 | 30, 20 | **15, 10** | 0.363 | 0.162 | 4 of 5 |
| `2022-05-05_M18_TA Visc_1309g` | 987, 1428 | 957, 1408 | 30, 20 | **15, 10** | 0.205 | 0.111 | 5 of 5 |
| `2022-05-06_M18_TA Visc_815g` | 985, 1429 | 955, 1409 | 30, 20 | **15, 10** | 0.359 | 0.178 | 5 of 5 |
| `2022-05-19_M18_TA sscut_1309g` | 986, 1424 | 941, 1399 | 45, 25 | **20, 9** | 0.176 | 0.106 | 5 of 5 |
| `2022-05-19_M18_TA sscut_815g` | 1427, 978 | 1397, 953 | 30, 25 | **15, 10** | 0.239 | 0.103 | 5 of 5 |
| `2022-05-20_M14_TA sscut_1342g` | 983, 1425 | 948, 1400 | 35, 25 | **15, 10** | 0.280 | 0.129 | 5 of 5 |
| `2022-05-20_M14_TA sscut_663g` | 1430, 985 | 1405, 940 | 25, 45 | **10, 20** | 0.301 | 0.137 | 5 of 5 |
| `2022-05-20_M14_TA visc_1342g` | 1430, 982 | 1405, 947 | 25, 35 | **15, 15** | 0.216 | 0.105 | 5 of 5 |
| `2022-05-20_M14_TA visc_663g` | 980, 1427 | 955, 1402 | 25, 25 | **15, 10** | 0.296 | 0.143 | 4 of 5 |
| `2022-06-16_M19_TAsscut_1052g` | 983, 1424 | 958, 1409 | 25, 15 | **10, 10** | 0.275 | 0.156 | 5 of 5 |
| `2022-06-16_M19_TAsscut_661g` | 977, 1419 | 952, 1404 | 25, 15 | **10, 10** | 0.309 | 0.132 | 5 of 5 |
| `2022-06-16_M19_TAvisc_1052g` | 986, 1426 | 949, 1401 | 37, 25 | **17, 10** | 0.326 | 0.137 | 5 of 5 |
| `2022-06-16_M19_TAvisc_661g` | 984, 1424 | 949, 1399 | 35, 25 | **15, 10** | 0.272 | 0.127 | 5 of 5 |

The weakest is M16 ss cut 833g (score 0.061, few cells in the middle rows of its planes): its planes say x 9
(two), x 10 (two) and x 12 (one), all y 15, so its x is 9 or 10. Every other pair scores 0.156 or more.

The offsets differ from pair to pair and are mostly not the centre of the allowed range, so no rule replaces
the search. Many are round numbers (15/10, 30/20, 10/20), which is what a margin cut off by a pipeline looks
like, and which the search was not told.

**The acceptance pair of the issue** (M16 visc 833g, read after M13 VISC 1407g in the example binding) comes out
at **y 15, x 10**, not inside the range the issue expected (y 16-19, x 11-12, measured by eye on one plane).
The evidence for 15/10:

- it is the best shift on four of the five planes alone (the fifth, z 80 with few cells, says 17/8). Checked
  apart from the snippet with a simpler score (green under the mask's background against green under its
  cells, whole planes 133 and 170 cut into 3 x 3 tiles, each tile searched alone over a wider range): 14 of the
  18 tiles say 15/10 and none agrees on anything else, so the mask is a plain box of the image, not a rescaled
  copy;
- the snippet's score on the whole plane 133 runs 0.300, 0.346, **0.357**, 0.338, 0.282 through the maximum
  for x 8..12 and 0.301, 0.346, **0.357**, 0.334, 0.276 for y 13..17: nearly symmetric about 15/10, so the
  sub-pixel maximum is there too;
- the image's own channels are not on one grid: the dark lines of the red channel lie between 1 and 2 px further
  down (y) than the bright lines of the green channel (correlating the two channels of one plane, z 133 and
  170). Placing the mask by the red channel instead gives y 16-17, x 10 with a nearly flat maximum, which is
  probably what the measurement by eye followed. The snippet uses green, as the issue asks.

So against the green membranes the offset is 15/10 to within a pixel; a reviewer who wants the mask placed by
the red channel would get one row more.

## Limits

- Plain URLs on a host that serves byte ranges only. A zip member, or a host without ranges (`NeedsFetch`),
  is not read: these stacks are 1 to 8 GB.
- The mask must be an axis-aligned box of the image at whole-pixel offset, same z count and same pixel size:
  no z offset, scale or rotation is searched.
- The image needs a channel that is bright between the objects, and the mask needs objects that touch or
  nearly touch; a mask of a few scattered objects has too few boundaries to place.
- The offset is found to within a pixel, not better: membranes are a few px wide, and on two M12 pairs the
  two best neighbouring shifts score within 1 % of each other; M16 ss cut 833g above is the same in x.
- Float ids are checked on the values a read returns, not on the whole file.
