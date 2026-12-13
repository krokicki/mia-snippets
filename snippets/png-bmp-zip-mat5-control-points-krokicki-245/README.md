# png-bmp-zip-mat5-control-points-krokicki-245

Reads the image pairs of a registration set and the landmarks that join them, all members of one zip:

- **raw**: RGB images chosen by pattern, one image per z plane, R, G, B as the c axis (`zcyx`, `uint8`). Each file
  is an 8-bit RGB or RGBA PNG or an uncompressed 24 or 32 bit Windows BMP, told apart by its first bytes.
- **label** (with `params.points`): the control points of each of those images, read from one MATLAB v5 MAT-file
  per image pair and marked on the image's grid (`zyx`, `uint16`): 0 where there is no point, and the point's row
  number in its table, counted from 1, at its pixel.

It was written for the SuperCUT registration sets (Zenodo 8162985): three zips, each with a folder of screening
microscope images (`registration/*.png`), a folder of 63x LMD microscope images of the same places (`LMD63x/*.png`
or `lmd63x/*.BMP`) and a folder of `.mat` files (`annotations/` or `annotation/`), one per pair, that hold the two
tables MATLAB's Control Point Selection tool (cpselect) saves: `fixedPoints` and `movingPoints`, each N rows of
(x, y), row i of one being the same landmark as row i of the other. Painting row numbers as ids keeps that: **id i
in a pair's two images is the same landmark**.

No other snippet reads either part: the MAT readers return a variable as an image, not as points on another
file's grid, and the BMP readers take 24 bits per pixel only (the BMPs here are 32).

## Params

- **URL.** One url: the zip, and nothing inside it (a `::` part raises). The patterns go in params, so that the
  url is the zip and one zip is one download for `harness fetch`.
- **`images`** (needed always): `fnmatch` pattern over the zip's member names (`*` also crosses `/`) that chooses
  the images of one folder, e.g. `HeLa/lmd63x/*.BMP`. Planes are in the order of the member names sorted **as
  strings** (`..._m1_`, `..._m10_`, `..._m100_`, `..._m2_`). Without it, or when nothing matches, open fails and
  lists the zip's folders with the number of files of each extension.
- **`tables`**: pattern that chooses the `.mat` files, e.g. `HeLa/annotations/*.mat`. With it the array holds only
  the images that have a `.mat`; without it, every image of `images`. A raw that has a label takes the same
  `images`, `tables` and `pair_by` as the label, so plane k of both is the same image.
- **`pair_by`**: how an image finds its `.mat`. By default the two file names (without folders and extension) are
  equal. Where they differ, `pair_by` is a regular expression searched in both names: an image and a `.mat` belong
  together when it finds the same text (of its groups, when it has any). It must find something in every chosen
  file, and two images (or two tables) with the same text raise, naming both. When nothing pairs, the error shows
  the name of one image and of one table, which is what the expression is written from.
- **`unpaired: true`** (raw only): the images that have **no** `.mat` instead, for binding a set's unannotated
  images as a raw of their own, without a label.
- **`points`**: makes the array a label; the name of the variable to paint, the same in every `.mat`. See
  *Choosing points*.
- **`radius`** (label only, default 0): paint each point on every pixel within this many pixels of its own, a disc
  cut at the image's edge. Where discs meet, a pixel takes the nearer point, the earlier row on a tie. The files
  state a position, not an extent: a radius is a mark size for the eye.
- **`count`**: the number of planes the array must have; open fails on another number, and says how many images
  the pattern matches and how many of them have a table.

## Choosing points

The tables do not say which image they were marked on, and nothing in `harness describe` does either. The snippet
gives what there is to go by: with a name the file does not hold (`points: "?"`), or a table that has a point
outside the image, open fails with every variable of the first `.mat` (class, size, and for a point table the
range of its x and y columns) beside the image's height and width:

```
...annotations/p1_wA1_t1_m1020_c1_z1_l1_o0.mat: 6 of the 12 points of 'fixedPoints' lie outside the image, the
first is row 2: x=1070.75 y=551.75. The table was not marked on this image (the pair's other image has the other
table). The file holds (class [rows, columns]): 'fixedPoints' (double [12, 2]: column 1 (x) from 652.25 to
1840.25, column 2 (y) from 340.25 to 1139.75), 'movingPoints' (double [12, 2]: column 1 (x) from 222 to 753,
column 2 (y) from 234 to 598). Its image Renal_cancer_tissue/registration/p1_wA1_t1_m1020_c1_z1_l1_o0.png is
1024x1024 pixels (height x width): a table marked on it has x from 0.5 to 1024.5 and y from 0.5 to 1024.5
```

A table that reaches past one image belongs to the other. **A table whose points all fit both images cannot be
told apart this way** (here `movingPoints` fits the larger 63x images too, and painting it there raises nothing):
the larger image's table is found by the error above, and the other table is then the other image's.

For Zenodo 8162985 this was settled on the files, for all three zips:

| | on the 63x LMD image (1440x1920) | on the screening image (`registration/`) |
|---|---|---|
| table | `fixedPoints` | `movingPoints` |

- Ranges over every `.mat` that holds only the two tables (107 renal, 93 HeLa, 79 skin): `fixedPoints` x reaches
  1896 (renal), 1756 (HeLa), 1912 (skin) and y 1425, 1434, 1422, inside 1920x1440 and outside every screening
  image's width (1024, 1024, 1200); `movingPoints` stays inside the screening images. x is therefore column 1:
  a y of 1896 fits no image.
- 26 HeLa `.mat` files (about 15 to 18 MB each) also hold the cpselect session's images. In
  `HeLa/annotations/p1_wA1_t1_m192_c1_z1_l1_o0.mat`, variable `M` (the moving image, 1360x1024x3) equals
  `HeLa/registration/p1_wA1_t1_m192_c1_z0_l1_o0.png` pixel for pixel, and `F` (the fixed image, 1440x1920x3)
  equals `HeLa/lmd63x/p1_wA1_t1_m192_c1_z0_l1_o0_1.BMP` as this snippet decodes it.
- One pair of skin (m28) and of HeLa (m1): the screening image warped onto the 63x image by the affine map fitted
  to the two tables read as (x, y) shows the same cells in the same places; with the columns swapped it does not.

## Coordinates

cpselect writes x (column 1) and y (column 2) in MATLAB's pixel coordinates: counted from 1, whole numbers at
pixel centres, so pixel k covers [k - 0.5, k + 0.5). A point is painted at row `floor(y - 0.5)`, column
`floor(x - 0.5)`, counted from 0; a point exactly on the far edge (x = width + 0.5) goes to the last pixel. Most
points here are fractional (cpselect lets a point be placed between pixels of a zoomed view); the fraction is
dropped by the painting and stays in the `.mat`. A point outside [0.5, size + 0.5], or NaN, raises. Two points in
one pixel leave the earlier row's id there (it happens in none of the 562 tables, 6,332 points, of the 281 files
parsed here).

## What the files are, and what is read of them

- **PNG**: 8-bit RGB or RGBA (colour type 2 or 6), decoded by `imagecodecs.png_decode`. The alpha sample is
  dropped without being looked at: the colour samples are the stored ones. (The four RGBA files checked here have
  alpha 255 everywhere.) Grey, palette and 16-bit PNGs raise, naming the kind.
- **BMP**: uncompressed 24 or 32 bits per pixel (BITMAPINFOHEADER or later, `BI_RGB`), read by the snippet: B, G,
  R are reordered to R, G, B, a 32 bit pixel's fourth byte is dropped (`BI_RGB` leaves it unused; it is 0 in the
  three files checked), row padding is dropped, and a file with positive height (bottom row first) is turned so
  row 0 is the top. Palette, 16 bit, RLE and BITFIELDS BMPs raise with header size, bits and compression.
- **Sizes.** An array has one shape: the first image's height and width, from its header at open. Another image
  of a different size raises when `read` reaches it, naming both sizes; nothing is padded or resampled. Only the
  first header is read at open (each header of a deflated 1.5 to 11 MB member costs one of `io`'s 1 MiB blocks).
- **MAT**: level 5, little-endian (`MATLAB 5.0 MAT-file`, endian indicator `IM`), parsed with `struct` and `zlib`:
  compressed (`miCOMPRESSED`) and plain (`-v6`) variables, values stored in a narrower type than their class (as
  MATLAB does for whole numbers), small data elements. A point table is a real numeric variable of N rows and 2
  columns, N up to 65535 (N = 0 gives an empty plane). Other variables are passed over: their first 4 KiB say
  what they are, for the error's list. v7.3 (HDF5) and big-endian files raise.
- **When the tables are read.** At open, every `.mat` of at most 64 KiB (a file of two tables is under 1 KB) and
  the first one whatever its size: a wrong `points`, a missing variable or a point outside the image fails open,
  for all of those files. A longer `.mat` is read when `read` reaches its plane, because the member is deflated
  and its tables lie behind the images it holds: each of the 26 long HeLa files costs its 15 to 18 MB. Their
  errors therefore come at read. (Of the 26, m192 was read through the snippet and compared with an independent parse.)
- **Access.** `plane`: an image is a deflated zip member and a PNG or BMP inside it, so any region costs the whole
  member (its CRC is checked). The last plane built is kept, so the c planes and patches of one image cost one
  decoding. The zip is read by range (its directory at open); a server without Range raises `NeedsFetch` and the
  zip is staged whole.
- **Voxel size.** `None`. The PNGs carry no calibration, the BMPs' pixels-per-metre fields are print sizes, and
  the `.mat` files hold pixels. The two images of a pair differ in scale (by the affine maps fitted to the tables, one
  screening pixel spans about 2.2 pixels of the 63x image in the renal set, 2.1 in skin and 1.7 in HeLa, the
  medians over the pairs), so no one size holds for both.

## Known limits

- One zip per array, not nested in another archive.
- Pairing is by file name only. In HeLa, 26 `.mat` files are named `..._z1_...` while every image is `..._z0_...`:
  whole-name pairing silently finds 93 of 119 (which `count` shows), and `pair_by: "_m(\\d+)_"` finds all 119.
  That those 26 belong to the image of the same `m` number was checked on m192 (above), not on all 26.
- A point is one pixel in a 1024 to 1920 pixel image: most 256x256 crops hold none or one, and the label says where
  a landmark was marked, never that there is nothing to mark elsewhere. `segmentation_type: instance` is the
  nearest the binding schema has; ids are landmark numbers within one image pair, not objects.
- The landmarks join two arrays of different shape and scale, which a binding cannot express: each label pairs
  with its own raw, and the correspondence between raws is by plane (the pair, when both raws take the same
  `tables` and `pair_by` and every `.mat` has both images, as in all three zips here) and by id.
