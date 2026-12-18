# zarr2-zip-array-points-csv-i755

Reads a **plain Zarr v2 array stored as members of a zip**, with no NGFF metadata, and marks the **points of a CSV
table** on that array's grid. Written for issue 755 (Zenodo 23478267, the CochleaNet training data), whose
`synapses_v1.zip` no snippet read: `ome-zarr2-zip-i303` needs an NGFF image group above the array, and no points
snippet takes this table.

```
synapses_v1.zip (Zenodo, 329 MB, 1530 files; all deflated but the 15 .zgroup)
  synapses_v1/README.md, crops.tsv
  synapses_v1/<train|val>/images/<name>.zarr/.zgroup            {"zarr_format": 2}; no .zattrs anywhere
  synapses_v1/<train|val>/images/<name>.zarr/raw/.zarray        15 arrays: the CtBP2 stain
  synapses_v1/<train|val>/images/<name>.zarr/raw/<i>.<j>.<k>    blosc lz4 chunks
  synapses_v1/<train|val>/images/<name>.zarr/raw_ihc/.zarray    7 arrays: a second stain, larger than raw
  synapses_v1/<train|val>/labels/<name>.csv                     15 tables, 34 to 704 synapses each
```

## Two forms, told apart by the urls

| urls | what is read | role |
|---|---|---|
| one: `<zip url>::<array dir>` (or `<zip url>::<array dir>/.zarray`) | the array, as stored | raw (or a label stored as an array) |
| two, in either order: a table and `<zip url>::<array dir>/.zarray` | the table's points on that array's grid | label |

In the label form the grid is the url that names a `.zarray`; the other url is the table. Bind the `.zarray` of
the array the paired raw entry reads, so the label has the raw's grid. No globs: one table annotates one array.
A store that is not a zip is refused. A url that is not an array of the zip (a group, a wrong name) raises an
error that **lists the arrays** below it, or of the whole zip, as the members to bind.

## The array (one url)

- **Metadata** is the array's `.zarray` alone: `shape`, `chunks`, `dtype` (any byte order; bool, integer or
  float), `compressor` (null, `blosc` with any inner codec, `zlib`, `gzip`, `zstd`), `order` (C or F),
  `dimension_separator` (`.` when absent, or `/`) and `fill_value`. `filters` must be null. Anything else is
  refused with what was found. No `.zattrs` and no group document is read: an array inside an NGFF image group
  is `ome-zarr2-zip-i303`'s, which takes the axes and the voxel size from the group.
- **Axes.** A plain Zarr v2 array names none. Three dimensions are read as `zyx` and two as `yx`; `params.axes`
  says otherwise, and is required for any other number of dimensions. For the tested arrays the archive's README
  gives "axis order Z-Y-X".
- **Voxel size** is `None`: the store states none (the README of the tested archive gives 0.38 µm, which is the
  record's to carry).
- **Reading.** A chunk is one zip member, taken by range where the zip stores it and staged whole where it is
  deflated (every chunk, .zarray and table of the tested zip is), then decoded once and kept (the most recently used 128 MB of
  decoded chunks). `read` decodes only the chunks under the region it is asked for. A chunk member the zip does
  not hold reads as `fill_value`. Access is `chunk`, or `plane` when one chunk spans a whole plane.
- **Cost**, measured on `M_27R_crop_apex_CTBP2/raw` (40 × 120 × 146, 8 chunks): opening costs the zip's
  directory (1.15 MB, once for all arrays and tables of the zip) and the `.zarray`; a plane then costs the two
  chunks under it (364 kB), and further planes of the same chunks nothing.

The 15 `raw` arrays of the tested zip are `uint16` (one, `M_26L_crop_mid_CTBP2`, `uint8`), 40 × 120 × 146 to
578 × 239 × 573, in 4 to 128 chunks (every one a member of the zip) whose shape need not divide the array's (chunks at the far faces are stored
full size and cut on reading).

## The points (two urls)

Comma-separated text whose first line names the columns, one `axis-<k>` per dimension of the array, and one point
per line:

```
axis-0,axis-1,axis-2
13.499990129020013,15.507568833463996,31.309366659267756
```

`axis-<k>` is the point's position along **dimension k of the array as stored**, in voxels. Columns are placed by
name, so a table with other columns (napari's `index`, features) reads alike and none of those is read. A BOM,
CRLF line ends, quoted cells and blank lines are accepted. Every line after the first must have as many cells as
the first names columns and finite coordinates; anything else raises an error that names the line. A table
without the axis columns raises an error that lists the columns it has. A table with a header and no points is an
all-background label.

The label is `zyx` with the array's z, y, x sizes (whatever order the store keeps them in, by `params.axes`),
`uint16` (`uint32` past 65,535 points), access `plane` (a plane costs no bytes once the table is read). **A marked
voxel holds the point's 1-based row number** among the table's points; every other voxel is 0. Background means
"no annotated point here". Of the store only the `.zarray` is read, never a chunk. `read` paints the region it is
asked for and keeps nothing.

### Which voxel a coordinate names: `params.voxel`

No table states whether a whole number is a voxel's corner or its centre.

- `floor` (default): voxel `floor(c)`. Voxel i spans i to i + 1 and its centre is at i + 0.5.
- `round`: voxel `floor(c + 0.5)`. Voxel i spans i − 0.5 to i + 0.5 and a whole number is its centre (napari's
  data coordinates). A coordinate exactly on .5 goes up.

**The tested tables are `floor`**, although their column names are napari's. Three measurements on all 15 crops
(3996 points) say so:

1. *The range.* On every axis the coordinates run from 0.5 (the lowest is 0.499999) to size − 0.5 (the highest
   is 890.5008 in an array of 891), and they gather at .5: 260, 386 and 179 of the z, y and x values lie within
   0.01 of it and none is whole. That is the range of voxel centres when voxel i spans i to i + 1. With `round`
   8 points of 3 crops fall one voxel outside their arrays; with `floor` none does and no two share a voxel.
2. *The brightness of the marked voxels* (the stain is the synapses' own), per crop median:

   | crop | points | `floor` | `round` | random voxels (median, 99th percentile) |
   |---|---|---|---|---|
   | `M_27R_crop_apex_CTBP2` | 43 | 796 | 706 | 176, 402 |
   | `M_26L_crop_mid_CTBP2` (uint8) | 220 | 137 | 118 | 19, 157 |
   | `M_26L_crop_base_CTBP2` | 417 | 876 | 746 | 134, 443 |
   | `M_01R_crop_apex_CTBP2` | 102 | 1406 | 1212.5 | 124, 379 |

   `floor` is the brighter in all 12 crops where both open, by 5 to 19 %; in the other three `round` is refused.
3. *Where the punctum is.* The brightness centroid of the 7 × 7 × 7 voxels around the rounded coordinate (after
   subtracting the window's 90th percentile) lies −0.37, −0.40, −0.39 voxels (z, y, x) from the coordinate when
   voxel centres are counted as whole numbers; a window around the floored voxel gives −0.48, −0.50, −0.51. The
   brightest voxel of the window is `floor(c)` for 48 % of the points and `round(c)` for 7 %.

Read as z, y, x the points lie on the stain; with any two axes exchanged 42 to 76 % of them fall outside the
arrays and the rest read as background (per-crop medians 131 to 192, against 796 as bound).

### What is refused

- **A point outside the grid**, not dropped and not clipped: the error counts them, names the first with its
  line, gives the range the grid covers beside that of the table, and says how many lie outside under the other
  `voxel`.
- **Two points in one voxel**: one row number would be lost. The error names both lines.
- An array that does not have exactly the dimensions z, y and x (the label form marks points of three
  dimensions), and a table whose `axis-<k>` columns are not one per dimension of the array.

## Params, and how each is chosen

None is required and none needs `harness describe`.

- **`axes`** (both forms; default `zyx` for three dimensions, `yx` for two): one letter of c, z, y, x per
  dimension, in stored order. The store cannot say, so it comes from the dataset's documentation; an array of
  another rank raises an error that gives its shape and asks for it. A wrong order shows on the pixels as above:
  points off the stain or outside the grid.
- **`voxel`** (label form; default `floor`): see above. Choose `round` for tables that napari or a tool with its
  convention wrote from whole-number centres; the signs of `floor` are coordinates from 0.5 to size − 0.5 that
  gather at .5. Where the choice is wrong for points near a face, the out-of-grid error says how many points the
  other choice leaves outside.
- **`radius`** (label form; default 0): a point marks one voxel. With radius r every voxel whose centre lies
  within r voxels of the marked voxel's centre is marked too, cut at the array's faces; a voxel in reach of
  several points takes the nearest, the earlier row of two equally near. In voxels, since the store gives no
  voxel size (the tested voxels are cubic). The table states no size, so a ball is the binding's choice of mark.

`voxel` or `radius` with a single url is refused: they belong to the label form.

## Known limits

- The store must be a zip. A Zarr v2 store on a plain HTTP directory, and Zarr v3 (`zarr.json`), are refused
  with what was found.
- No NGFF, xarray (`_ARRAY_DIMENSIONS`) or other attribute is read: axes are the param's or the default, and
  the voxel size is never reported.
- `filters` other than null, structured, string and object dtypes, and compressors other than the five above
  are refused.
- A chunk is decoded whole (the unit Zarr gives); a chunk larger than the job's memory cannot be read.
- The label form marks points of three dimensions on a z, y, x grid; one table and one array per entry. The
  table is read whole at every open (2 to 39 kB here); one over 64 MiB is refused.
- With `round`, a coordinate exactly between two voxel centres goes up.

## Tested on

`zenodo-23478267-cochleanet-light-sheet-training`: `harness smoke` on the example binding is ok (two TIFF pairs
through `tiff-zip-member-i566`; raw zyx 40 × 120 × 146 `uint16` and 106 × 136 × 347 `uint8` with their point
labels, `uint16`). `harness crop` places crops on annotated planes of both synapse crops.

- Four arrays (`raw` of `M_27R_crop_apex`, `M_26L_crop_mid`, `M_26L_crop_apex`, and `raw_ihc` of
  `M_26L_crop_mid`) equal zarr-python's reading of the extracted members, voxel for voxel; all 15 `raw` arrays
  were read whole.
- All 15 tables open on the array of their own name and paint as many voxels as they have rows and as the
  archive's `crops.tsv` counts synapses: 3996 in all, each row number at `floor` of its coordinates.
- Regions (single planes, boxes, steps, single voxels) equal the same slices of the whole array, for the arrays
  and for the labels, and a radius paints what a brute-force nearest-point search over the whole volume paints.
- Synthetic stores written by zarr-python cover what the tested zip does not have: F order, big-endian, `/`
  keys, zlib, gzip, zstd and uncompressed chunks, a missing chunk with a non-zero fill value, stored zip members
  (read by range), two and four dimensions, a store kept as x, y, z.
