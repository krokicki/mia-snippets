# tiff-stack-mask-window-i888

Reads the 20 image stacks of BioStudies **S-BIAD2104** ("3D imaging of trout adipocytes ex situ", record
`s-biad2104-trout-adipocytes-ex-situ-confocal`) and their 20 Cellpose mask stacks, each pair on one grid. It reads
these 40 files and no others: what it knows about them, where each mask lies on its image, is a table in
`snippet.py` that was measured from their pixels.

Why it exists: each mask has its image's z planes but 25 to 130 fewer rows and columns (image 84x2754x552, mask
84x2724x522), by amounts that differ per pair and per axis. The mask is a window of the image, and neither the
ImageJ headers (calibration only: no origin, no ROI) nor a document of the deposit says where the window lies.
`tiff-zip-member-box-i733` reads both files, each on its own grid, so smoke fails with `label 0 zyx [84, 2724, 522]
does not match raw 0 zyx [84, 2754, 552] outside c`, and a box bound by hand would have to be guessed.

## What it presents

One url per array, a plain URL (or a zip member, `<zip url>::<member>`); no params.

- **An image** (`.../images/<name>.tif`, the raw): its planes cut to the mask's window,
  `array[z, y, x] = image[z, dy + y, dx + x]`, with the mask's y and x extent, in the file's dtype (uint8),
  `voxel_size_nm` from the image's own ImageJ header (x and y about 1154 nm, z 2998.2 nm). Pixels are stored
  values, none made: the rows and columns of the image outside the window, for which the deposit has no label, are
  not presented.
- **A mask** (`.../masks/<name>_cp_masks*_Filtre.tif`, the label): its planes as they are. The files store
  Cellpose instance ids as float32; they are presented as **uint32**, and every value read is checked to be a whole
  number from 0 to 4294967295. A read that meets anything else raises with the plane and the value; nothing is
  rounded. `voxel_size_nm` is what the mask's header says (1154.0 nm, z 2990 nm: the z spacing was typed as 2.99
  where the images say 2.9982; the raw's is the one to use).
- Both are `zyx` with the same shape, `access` `plane` (`file` for a deflated zip member or a server without
  Range). A plane is read by byte offset, only the rows a region asks for, and cut to its columns; a page that is
  not plain uncompressed rows would be decoded whole by tifffile and cut (none of the 40 is).

**Why the image is cut and the mask not padded.** Padding the mask to the image's shape would present up to 130
columns of "background" where nobody segmented anything. Cutting the image presents only pixels that have a label.

**How a file is known.** By its file name: what follows the last `/` of the url, `%20` read as a space. The
header must then show a z stack of one-sample planes with exactly the shape the pair's offset was measured on.
A url whose name is not one of the 40 is refused with the whole table (each image, its mask, both shapes and the
offset), and so is a file of one of these names with another shape: for such a file no offset is known. There is
no param to set an offset by hand; an offset comes from a measurement, and a new one is a new snippet.

Pairing is by the table, not by a rule. 18 masks are named `<image stem>_cp_masks_Filtre.tif`; pair 1's is
`..._cp_masks_Dia40_Filtre.tif` and pair 4's is `C1-2022-08-30_M19.lif-TAvisc_droite_2_Merging_cp_masks-1-edited_Filtre.tif`
(no spaces around the hyphen after `.lif`). A binding gives the image's url as the raw and its mask's url as the
label that pairs with it.

**Palette images.** The images are 8-bit with a colour map (photometric palette). The snippet presents the stored
indices and applies no colour map. It checks that the map is a ramp (every colour channel rising or level with the
index), so that an index is an intensity, and refuses any other palette. All 20 are linear ramps of one colour:
red in pairs 1 to 3 (Nile Red), green in the other 17 (Bodipy).

## The pairs and their offsets

`dy, dx` is the corner of the mask's window in the image, in pixels: `mask[z, y, x]` lies on
`image[z, dy + y, dx + x]`. The other columns are the measurement, explained below.

| # | image | image (z, y, x) | mask (y, x) | **dy, dx** | pooled peak, sub-pixel | r at peak | r at (0, 0) | planes on the offset; worst plane (worst with >= 1 % ids) | cells | mean local shift dy, dx | drift over the y, x extent |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `C1-2022-06-23_M12_TAvisc_559g_NR-CMdr_DAPI_Hdz.lif - TileScan_001_Merging_002.tif` | 231x992x1428 | 955x1403 | **17, 10** | 17.19, 9.97 | 0.828 | 0.635 | 3 of 4; 1 px (1 px) | 44 | +0.02, -0.09 | -0.10, -0.28 |
| 2 | `C1-2022-06-29_M12_NR-CMdr-DAPI.lif - puits1_sscut559g-NR-CMdr_Merging_GaussianBlur2X.tif` | 240x991x1425 | 954x1400 | **17, 10** | 16.95, 10.00 | 0.757 | 0.479 | 5 of 5; 0 px (0 px) | 130 | -0.04, -0.02 | +0.17, +0.01 |
| 3 | `C1-2022-06-29_M12_NR-CMdr-DAPI.lif - puits7_visc919g-NR-CMdr-DAPI_Merging.tif` | 244x987x1434 | 950x1409 | **17, 10** | 16.88, 10.21 | 0.856 | 0.643 | 3 of 5; 3 px (1 px) | 60 | -0.07, -0.08 | -0.47, -0.14 |
| 4 | `C1-2022-08-30_M19.lif - TAvisc_droite_2_Merging.tif` | 200x965x1853 | 935x1763 | **20, 40** | 20.09, 40.00 | 0.763 | 0.299 | 5 of 5; 0 px (0 px) | 272 | +0.07, +0.02 | -0.41, -0.21 |
| 5 | `C1-2022-08-30_M19.lif - TAvisc_gauche_1_Merging.tif` | 202x960x2298 | 930x2168 | **20, 90** | 20.10, 90.04 | 0.792 | 0.310 | 5 of 5; 0 px (0 px) | 297 | +0.07, +0.01 | -1.43, -0.19 |
| 6 | `M13.lif - Puits9_TAsscut1407g_Bdpy-CMdr-DAPI-_Merging.tif` | 205x981x1415 | 944x1390 | **17, 10** | 16.98, 10.17 | 0.641 | 0.175 | 5 of 5; 0 px (0 px) | 331 | -0.08, +0.03 | -0.39, -0.14 |
| 7 | `M13_TAVisc_874g_Bdpy-CMdr-DAPI_Merging_recadre.tif` | 203x1417x977 | 1380x952 | **17, 10** | 16.99, 9.94 | 0.786 | 0.591 | 4 of 5; 1 px (1 px) | 191 | -0.17, -0.10 | -0.97, +0.38 |
| 8 | `M13_TAVisc_1407g_Bdpy-CMdr_DAPI_Merging.tif` | 232x2757x551 | 2720x526 | **17, 10** | 17.38, 10.19 | 0.755 | 0.545 | 2 of 5; 1 px (1 px) | 78 | +0.18, -0.01 | +0.24, -2.74 |
| 9 | `M14_TAsscut_663g_Bdpy-CMdr-DAPIla2_Merging.tif` | 240x1414x969 | 1377x944 | **17, 10** | 16.90, 10.03 | 0.719 | 0.562 | 5 of 5; 0 px (0 px) | 272 | -0.10, -0.01 | -0.53, -0.14 |
| 10 | `M14_TAsscut_1432g_Bdpy-CMdr-DAPI_Merging.tif` | 249x1416x973 | 1386x943 | **20, 20** | 19.80, 19.94 | 0.739 | 0.376 | 5 of 5; 0 px (0 px) | 340 | -0.12, -0.17 | +0.00, -0.11 |
| 11 | `M14_TAvisc_663g_Bdpy-CMdr_DAPIla2_Merging.tif` | 225x3200x561 | 3163x461 | **17, 55** | 16.86, 54.84 | 0.687 | 0.544 | 0 of 5; 2 px (2 px) | 309 | -0.20, +0.03 | +0.42, -1.57 |
| 12 | `M14_TAvisc_1432g_Bdpy-CMdr_DAPIla2_Merging.tif` | 237x1416x966 | 1386x936 | **20, 20** | 20.02, 20.10 | 0.781 | 0.593 | 4 of 5; 1 px (1 px) | 228 | +0.00, -0.04 | -0.37, -0.66 |
| 13 | `M16-TAvisc_833g_Bdpy_CMdr_DAPIla2_M.tif` | 212x3205x561 | 3175x471 | **20, 50** | 20.12, 50.20 | 0.734 | 0.363 | 1 of 4; 2 px (1 px) | 390 | +0.12, +0.03 | -0.13, -1.92 |
| 14 | `M16-TAvisc_1250g_Bdpy_CMdr_DAPIla2_M.tif` | 237x2743x555 | 2713x485 | **20, 25** | 19.84, 25.01 | 0.800 | 0.594 | 4 of 5; 2 px (0 px) | 238 | +0.00, +0.02 | -0.78, -1.57 |
| 15 | `M16.lif - TAsscut_833g_Bdpy-CMdr-DAPI_Merging.tif` | 84x2754x552 | 2724x522 | **20, 20** | 19.91, 19.98 | 0.782 | 0.416 | 4 of 5; 1 px (0 px) | 129 | +0.01, +0.01 | +0.60, -0.49 |
| 16 | `M16.lif - TAsscut_1250g_Bdpy-CMdr-DAPI_Merging.tif` | 232x528x1402 | 498x1372 | **20, 20** | 20.01, 19.95 | 0.779 | 0.449 | 5 of 5; 0 px (0 px) | 81 | +0.04, +0.16 | -0.66, -0.57 |
| 17 | `M18_TAsscut_815g_Bdpy-CMdr-DAPIla2_M.tif` | 233x974x1412 | 944x1342 | **20, 25** | 20.05, 25.02 | 0.815 | 0.578 | 5 of 5; 0 px (0 px) | 212 | +0.12, +0.13 | -0.83, -0.32 |
| 18 | `M18_TAsscut_1309g_Bdpy-CMdr-DAPIla2_M.tif` | 189x1844x532 | 1814x492 | **20, 20** | 19.87, 20.15 | 0.732 | 0.487 | 3 of 5; 2 px (2 px) | 214 | -0.08, -0.01 | -0.64, -0.70 |
| 19 | `M18_TAvisc_815g_Bdpy-CMdr-DAPIla2_Merging.tif` | 232x2753x555 | 2723x455 | **20, 50** | 19.95, 49.92 | 0.754 | 0.336 | 4 of 5; 2 px (0 px) | 191 | -0.03, -0.11 | -0.07, -1.61 |
| 20 | `M18_TAvisc_1309g_Bdpysat-CMdrsat-DAPIla2_Merging.tif` | 195x3648x567 | 3618x477 | **20, 40** | 20.03, 40.04 | 0.785 | 0.435 | 3 of 5; 1 px (0 px) | 276 | +0.00, -0.08 | -0.12, -0.86 |

## How the offsets were measured

All through the harness `io` from `https://ftp.ebi.ac.uk/biostudies/fire/S-BIAD/104/S-BIAD2104/Files/trout_ex_situ_adipocytes/`,
on 2026-12-16. Per pair, five planes at 10, 30, 50, 70 and 90 % of z were read from both files (two pairs have no
ids on one of them, so 98 plane pairs in all).

1. **Sliding the mask.** For every corner (dy, dx) with `0 <= dy <= image y - mask y`, `0 <= dx <= image x - mask x`
   (every place the window can lie), the binary mask (id > 0) was laid on the image and two scores taken: the
   mean of the image inside the mask (cells are filled bright, the background is near 0), and the Pearson
   correlation r of the binary mask with the image window. Of the 98 planes the two peak at the same corner on
   84, one pixel apart on 9 and two apart on 5.
2. **Pooled peak.** The sums of all of a pair's planes give one r per corner; the table's offset is its peak.
   "Sub-pixel" is the vertex of a parabola through the peak and its two neighbours, per axis. Over the 20 pairs
   it lies -0.00 +- 0.13 px (dy) and +0.04 +- 0.10 px (dx) from the whole number, at most 0.38 px (pair 8, dy):
   the peaks sit on whole pixels, as a window cut out of the image does.
3. **Planes agree.** "Planes on the offset" counts the planes whose own r peak is exactly the pair's offset; the
   worst plane's distance follows, and in brackets the worst among planes with at least 1 % of their pixels in
   ids. No plane is more than 3 px off, none with >= 1 % ids more than 2 px, and low, middle and high planes show
   no trend: the offset does not change with z.
4. **One translation fits the plane.** For every cell of at least 300 px on those planes whose window lies
   inside the mask and whose best r is over 0.5 (4283 cells), the shift within +-6 px of the pair's offset at
   which r is highest in a window around the cell (its bounding box and 10 px) was taken. "Mean local shift" is
   its mean over the pair's cells: within 0.2 px of zero in every pair, median 0 in every pair. "Drift" is the
   slope of a line fitted to the local shift against the cell's position, times the mask's extent. In y it is
   under 1 px in every pair but pair 5 (-1.4 px over 930 rows). In x it is under 1 px in 15 pairs and -1.6 to
   -2.7 px in five of the strips some 500 columns wide (pairs 8, 11, 13, 14, 19; the largest is pair 8, from 78
   cells). Those five agree in sign; shading across a strip one tile wide would pull a brightness score that way,
   which is a guess and was not tested. No second offset or rotation is indicated, and a scale difference, if
   there is one, moves a label by about 1 px at the two ends of such a strip.
5. **Read back through this snippet**: on the middle plane of each pair the mean of the raw inside ids against
   outside is 140.5 / 0.7, 80.5 / 0.2, 149.7 / 1.6, 97.4 / 0.8, 98.5 / 1.0, 14.7 / 0.2, 93.0 / 0.8, 87.0 / 0.6,
   101.2 / 8.8, 40.8 / 1.0, 122.2 / 18.6, 92.3 / 1.8, 96.6 / 10.8, 86.0 / 5.2, 76.4 / 0.4, 71.4 / 0.7, 99.3 / 2.8,
   47.0 / 0.5, 82.1 / 3.8, 115.3 / 8.1 (pairs 1 to 20).

**No pair is left out.** The weakest is pair 11 (`M14_TAvisc_663g`, a dense field, up to 49 % of a plane in ids): its
planes' r peaks are dx 54 to 57 (dy 17, once 16) and none is exactly (17, 55). The pooled peak is 54.84, the mean of the
image inside the mask peaks at 54 to 57, an edge score (gradient of the image against gradient of the mask) peaks
at (17, 55) on all five planes, and the 309 cells' mean local shift from (17, 55) is -0.20, +0.03 px. Pair 18 has
one plane with over 1 % ids 2 px off (z 94: dx 22).

**The r peak is broad.** The cells are soft-edged blobs tens of pixels across, so the pooled r falls by
0.001 or less one
pixel from the peak and by 0.01 to 0.06 five pixels away. What fixes the offset to the pixel is not the height of
the peak but that pooled, per-plane and per-cell estimates agree, and that 20 independent peaks land within 0.4
px of whole numbers.

**The issue's check value** for `M16.lif - TAsscut_833g` (pair 15), "near dy 22, dx 17, +-3 px" from one cell on
plane 8: measured **20, 20** (sub-pixel 19.91, 19.98; planes 8, 25, 42, 58, 75 peak at (20, 19), (20, 20), (20, 20),
(20, 20), (20, 20)). That cell's own edges give dy 20 to 24 and dx 13 to 20.

**No rule.** The offsets follow the differences only in part: a y difference of 37 goes with dy 17 and one of 30
with dy 20 in all 20 pairs, but an x difference of 90 goes with dx 40 (pairs 4, 20) and with dx 50 (pair 13), and
one of 100 with 55 (pair 11) and 50 (pair 19). Hence a table by file name, and no offset for a file outside it.

**z.** Mask and image have the same number of planes, and plane z of the mask is taken to be plane z of the image.
This was looked at and could not be measured sharply: the r of the middle mask plane against image planes z - 3
to z + 3 at the offset changes by 0.02 to 0.15 over that range (the cells are many planes deep) and peaks between
-2 and +2 planes, with either sign (five pairs at 0, eight at +1, five at -1, one each at -2 and +2). No shift in z is
indicated and none is applied.

## Known limits

- **These 40 files only**, by name and shape. A renamed copy is refused; a re-uploaded file with another shape is
  refused. Nothing here generalises to another deposit (the companion S-BIAD2103 has its own files).
- **Whole-pixel offsets, measured, not stated by the authors.** Precision as above: to the pixel for the pair as a
  whole, with up to about 1 px of drift at the ends of the narrow strips.
- **z is assumed**, see above.
- **The image's margin outside the window is not readable** through this snippet (10 to 90 columns and 10 to 20
  rows per side). `tiff-zip-member-box-i733` reads the whole image, without labels.
- **uint32 ids.** The largest id met on the 98 planes read is 1959; the files' maxima were not read (23.3 GB). A
  value that is not a whole number in range stops the read that meets it.
- **The masks are automatic** (Cellpose, then the authors' filter step named in the file names), not ground
  truth; pair 4's name says it was edited by hand.
- Full-width rows are read for a box (a plane is at most 2298 px wide), then cut to its columns.
- A file with a time or channel axis, RGB pages or another shape is refused; nothing is guessed from it.
