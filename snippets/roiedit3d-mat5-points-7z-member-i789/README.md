# roiedit3d-mat5-points-7z-member-i789

A label only. It marks the nucleus positions of a RoiEdit3D result, a MATLAB v5 MAT-file that is a member of a 7z
archive, on the grid of the TIFF stack the file belongs to (another member of the same archive), as `zyx` `uint32`
instance ids: 0 background and each row's number in the table (from 1, as MATLAB numbers rows) at its voxel.

Written for figshare 8341088 (Toyoshima et al., the C. elegans Neuron ID dataset), Dataset S2
(`DatasetS2_image_JN3039.7z`, https://ndownloader.figshare.com/files/20690427): 15 stacks as acquired
(`<image>.tif`, ImageJ ZCYX, 4 channels, uint16, 256 x 512 pixels, 128 to 175 slices) and their 15 tables
(`<image>_MODK*_edited*.mat`), 30 members of one solid LZMA2 folder.

## What the files hold

The archive is staged whole with `io.fetch` (no member of a 7z folder can be had by range; the paired raw,
`tiff-7z-member-krokicki-123`, stages the same file, so the label adds no bytes). The snippet parses the 7z header
itself and unpacks, over the standard library's `lzma`, only the MAT-file (about 70 kB) and the TIFF's header,
starting at the LZMA2 block before each. Copy, LZMA and LZMA2 folders are read, solid or not; filter chains, PPMd,
BZip2, Deflate and encrypted folders are refused by name.

The MAT-file (not HDF5) is parsed here as well, with numpy and zlib. Of its 33 variables the snippet reads:

| variable | class | what |
| --- | --- | --- |
| `data_edited` | cell N x 43 | the table, one row per nucleus (191 to 210 rows in Dataset S2) |
| `columnNames` | cell 1 x 43 | the names of its columns; `xc`, `yc`, `zc` are a row's position |
| `imname`, `imext` | char | the image the table belongs to: `181126_4023_agar_007`, `.tif` |
| `flagAlign` | logical | the tool shifted every slice in the plane before it showed the stack |
| `cum2` | double 2 x slices | those shifts: row 1 along x, row 2 along y, in pixels (up to 17.7) |
| `flagRotateX`, `flagRotateY` | logical | the tool turned the stack 180 degrees about x (y and z reversed), about y (x and z reversed) |
| `rotation` | number | radians (5.585 = 320 degrees): the tool turned the stack by this angle about x |
| `scaling` | double 1 x 3 | x, y, z micrometres per voxel, as the tool was told |
| `flagRotateZ`, `flagMirror`, `flagInterpZ` | logical | set in no file of Dataset S2; a file that sets one is refused |

The cells of a row are of mixed kinds (logicals, doubles, Java strings of MATLAB class "opaque" for `Name` and the
like), which is why no numeric-array reader takes the file. Columns are found by name.

## Where a row lies

`xc`, `yc`, `zc` are positions in the stack **as the tool showed it**, counted from 1 (the centre of the first
voxel is 1), x along the TIFF's columns, y along its rows, z along its slices. The TIFFs of Dataset S2 are the
stacks **as acquired**, and the tool aligned and turned each one before it showed it; the file says how. With
`grid: acquired`, the default, the snippet undoes those steps, the last one first (nz, ny, nx are the TIFF's
slices, rows and columns):

1. `rotation` r, about the centre of the stack, in micrometres:
   `u = y - (ny + 1) / 2`, `v = (z - (nz + 1) / 2) * scaling_z / scaling_y`, then
   `y = u cos r + v sin r + (ny + 1) / 2` and `z = (v cos r - u sin r) * scaling_y / scaling_z + (nz + 1) / 2`;
2. `flagRotateX`: `y = ny + 1 - y`, `z = nz + 1 - z`; `flagRotateY`: `x = nx + 1 - x`, `z = nz + 1 - z`;
3. `flagAlign`: `x = x - cum2[0, k]`, `y = y - cum2[1, k]`, k being the slice the row now lies in;

and a row lies at `index = floor(coordinate - 0.5)` per axis, 0-based.

None of this is stated in a document of the deposit that was read; it was measured on the pixels of all 15 pairs,
on channel 1 (the nuclear marker the tool detected on, `detopt.channel_use` 2), smoothed over 3 x 3 pixels. "At
the marks" is the mean there over the mean of the stack; "offset" is the median distance, per axis (x, y, z),
from a row to the brightest voxel within 5 pixels and 3 slices of it.

| image | steps the file names | rotation (degrees) | rows | at the marks, steps undone | at the marks, positions as they stand | offset, steps undone |
| --- | --- | --- | --- | --- | --- | --- |
| 181126_4023_agar_007 | Align, RotateX | 0 | 199 | 54.4 | 3.9 | 0, 0, 0 |
| 181126_4023_agar_009 | Align | 0 | 199 | 50.8 | 43.9 | 0, 0, 0 |
| 181126_4023_agar_011 | Align, RotateY | 0 | 204 | 67.3 | 4.5 | 0, 0, 0 |
| 181126_4023_agar_020 | Align, RotateY | 0 | 202 | 49.3 | 2.0 | -1, 0, -1 |
| 181219_4023_agar_006 | none | 0 | 209 | 39.8 | 39.8 | 0, -2, 0 |
| 181219_4023_agar_010 | Align | 320 | 199 | 56.0 | 2.9 | 1, -1, 0 |
| 181219_4023_agar_014 | Align | 0 | 191 | 63.7 | 51.9 | 0, 0, 0 |
| 181219_4023_agar_016 | Align | 0 | 193 | 69.9 | 5.7 | 1, 0, 0 |
| 181219_4023_agar_018 | none | 0 | 197 | 46.2 | 46.2 | -1, 1, 0 |
| 190104_4023_005 | Align, RotateX, RotateY | 0 | 204 | 59.6 | 2.3 | 0, 0, 0 |
| 190108_4023_005 | Align, RotateX | 330 | 204 | 51.6 | 2.6 | 0, 0, 0 |
| 190108_4023_007 | Align | 345 | 209 | 54.9 | 12.0 | -1, 0, -1 |
| 190108_4023_012 | Align, RotateX, RotateY | 0 | 204 | 40.4 | 3.2 | -1, 1, 0 |
| 190108_4023_014 | Align, RotateY | 0 | 206 | 43.8 | 1.1 | -1, 0, 0 |
| 190108_4023_017 | Align | 0 | 210 | 40.9 | 40.4 | 0, 0, 0 |

How each step was told apart from the others it could have been:

- **The shifts.** Of the 32 ways to apply `cum2` (either row to x, either sign of each, by the slice before or
  after the turns, in the frame before or after them) the one above is the best in each of the seven files with
  `flagAlign` and no rotation it was tried on (007, 009, 011, 014, 016, 017 and 190104_4023_005), and the only
  one that is (181219_4023_agar_016: 69.9 against 5.7 without). The stack is not padded: the best constant
  offset in x and y is within one pixel of 0.
- **The turns.** Reversing an axis as `n + 1 - c`; with both flags z is reversed twice, so x and y only.
- **The rotation.** The value is radians (5.585, 5.760, 6.021 are 320, 330 and 345 degrees to 13 digits; read as
  degrees no plane, sense or unit gives more than 14.4). Of the three planes and both senses only y-z in this
  sense fits (52 to 56 against at most 10.4 for any other); the ratio z to y of `scaling` (1.05) is the best of 0.9 to 1.15 in each of
  the three files (55.96 against 54.11 at 1.0 for 181219_4023_agar_010). A turn about x commutes with
  `flagRotateX`; with `flagRotateY` it does not, no file has both, and the snippet refuses such a file.

**The two files without `flagAlign`** (181219_4023_agar_006 and 181219_4023_agar_018, the
`*_MODK191002_edited_x_a.mat`) have no step to undo. Their rows lie on the nuclei (40 and 46 times the stack's
mean) but drift from them with z, by up to 5 pixels in x at the ends of the stack, and applying the file's `cum2`
does not remove it (31 and 48). The stacks drift between slices, and these two tables say nothing that undoes it.
They open; the example binding leaves them out.

## urls

One: the plain url of the 7z archive (not `<url>::<member>`, which is a zip member's address). No globs: one
label entry per image, with the same url as its raw.

## Params

None is found with `harness describe`; each comes from the snippet's own errors.

- `members`: always needed. The MAT-file's member name, or a glob that matches it alone. Left out, or matching
  none or several, open fails with the archive's `.mat` members, name and size.
- `image`: usually left out. The TIFF is then `<imname><imext>` in the MAT-file's folder, as the file names it.
  When the archive has no such member, open fails with the TIFF members whose names start with `imname`. It must
  be the member the paired raw reads.
- `grid`: `acquired` by default, as above; the TIFF must then be `<imname><imext>`. `displayed` takes the
  positions as they stand and ignores the flags, for a TIFF that already is the image as the tool showed it.
  That is what `<image>_aligned.tif` is in the tool's earlier deposit (figshare 3184546, where
  `roiedit3d-mat5-points-tiff-grid-i738` measured it) and what Dataset S1's readme says of its `*_aligned.tif`
  according to the record. **It was not tested on such a file here**: Dataset S1 is 62.9 GB, over the job's byte
  cap. On Dataset S2 it is wrong for every file with a flag set, as the table shows. Whoever binds it measures the
  marks against the pixels first.
- `radius`: 0 by default, a row marks exactly its voxel. With `radius: r` every voxel within r voxels is marked
  (a ball, cut at the grid's faces; a voxel in reach of several rows takes the nearest, the lower row number of
  two equally near). A mark for the eye: the table's `S_11` .. `S_33` (the fitted ellipsoid) are not painted.

## What the array is

- `axes` `zyx`, `shape` the TIFF's slices, rows, columns (its channels are not an axis), `dtype` `uint32`.
- A marked voxel holds the row's number in `data_edited`, from 1. It is not `uniqueID` (the tool's own number,
  with gaps: 5 to 299 for 199 rows), nor the neuron's name (`Name`, a Java string, is not read).
- Of several rows in one voxel the lowest row number is painted (in none of the 15 tables).
- A row outside the grid is left out, not clipped: a nucleus fitted at a face, or moved over it when a shift is
  undone (one row each in 181219_4023_agar_006, _014 and _018, none in the others). More than 5% of the rows
  outside is refused: the TIFF is then not the table's image.
- `voxel_size_nm` is the TIFF's ImageJ calibration (x 240.3, y 239.8, z 251.8 nm), as the raw reports it, `None`
  when the TIFF states none. The MAT-file's `scaling` is not used for it: it says z 0.2 and 0.18 micrometres in
  the four 181126 files, against 0.2518 in their TIFFs. It is used for the rotation, where the tool used it.
- `access` is `plane`: the table is read at open, so a read costs no bytes and paints only the region asked for.

## Limits

- One image per entry. Opening costs unpacking up to one LZMA2 block (256 MiB here; 2 to 6 s per label).
- Refused, with what the file says: `flagRotateZ`, `flagMirror` or `flagInterpZ` set, and `flagRotateY` with a
  `rotation` (their effect or order was not measurable: no file has them). Not refused, and not undone:
  whatever a file does not state, as in the two files without `flagAlign`.
- A table with rows of several time frames (column `frame`) is refused; the tables here have frame 1 only.
- Little-endian MAT v5 files only; a v7.3 file (HDF5) is refused by name. The TIFF must be a stack with z, y and
  x (channels allowed and ignored).
- Labels are single voxels: about one marked voxel per slice, so a crop must be taken where they are.
- The positions are the tool's fit of each nucleus, corrected by hand; a row lies within a voxel or two of the
  brightest voxel of its nucleus, not on it.
