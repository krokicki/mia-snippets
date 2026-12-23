# tiff-grey-zip-glob-id-mask-components-i1685

Single-page grey TIFFs of one height and width in a zip, chosen by glob, one file per z plane; folders that mix
files of 8 and 16 bits; and id masks among them read as one instance id per connected component.

It is the TIFF counterpart of `png-grey-zip-id-mask-components-i1630` (`components`), with the pairing of
`tiff-tiles-canvas-glob` (`pair`, `count`), and it finds what cannot be read **at open, from the zip's
directory**: 0-byte members and files without a partner. It reads the pictures and the masks of a dataset alike,
so both arrays have one plane order.

## What it reads

Each url is `<zip url>::<member glob>` (`fnmatch` syntax, `*` also crosses `/`) or `<zip url>::<member>`; every
file the urls choose is one z plane, `zyx`. A file must be a single-page grey TIFF (one sample a pixel,
photometric MINISBLACK) of 8 or 16 unsigned bits, and every file must have the first file's height and width.
Stored and deflated members are read alike.

**Open** reads the zip's directory (its names and sizes, by range reads of the zip's tail) and the first file of
the array, for the height, width and type. Nothing else is read at open: no other header and no pixel. Every
other file is checked when it is read: a file that is no such TIFF, or of another height and width, raises there
and names the file.

| bound with | the array |
|---|---|
| urls alone | the stored values, in the first file's type; a file of another type raises when read |
| `dtype: uint16` | the stored values as uint16; 8-bit files widened, values unchanged |
| `components: true` | one id per 4-connected component of one stored nonzero value, per plane; 8- and 16-bit files alike; uint16 for planes up to 131,070 pixels, else uint32, or `dtype` |

**Plane order and `pair`.** `pair: [this, other]` gives two parts of the url: `['/output/', '/input/']` on the
array bound to `<zip>::set/*/output/*.tif` and `['/input/', '/output/']` on the one bound to
`<zip>::set/*/input/*.tif`. `this` must occur exactly once in every url, and the url with `other` in its place is
the partner folder, taken from the same directory listing. A file's key is its url without that part (what is
before it and what is after it), and both arrays are sorted by key, as text. So plane k of the masks is the file
of the same name as plane k of the pictures, by construction and not by the luck of two listings sorting alike.
Without `pair` the planes are sorted by url. Several urls are merged into the one order.

**What is not a plane.** From the directory, open sorts the chosen files into: files of 0 bytes; with `pair`,
files whose partner has 0 bytes; with `pair`, files without a partner. If there is any, open **fails** and says
how many there are of each kind, the first names, and how many files remain. `leave_out: [empty]` leaves the
first two kinds out, `leave_out: [empty, unpaired]` all three. With the mirrored `pair` and the same `leave_out`
on a raw and its labels, both leave out the same images. `count` pins the number of planes that remain; open
fails on another number, so a changed listing is noticed instead of shifting z.

**`dtype`.** Without it (and without `components`) every file must have the first file's type; a file of
another raises when it is read, and the error names the two ways on. `dtype: uint16` is for a folder that mixes 8
and 16 bits and whose values are to be kept: 8-bit files are returned as uint16, the same numbers. A file of more
bits than `dtype` raises. With `components` it is the type of the ids: a plane with more components than the type
holds raises when it is read; nothing wraps.

**`components`.** With `components: true` a plane is decoded whole and every 4-connected component of one stored
nonzero value gets its own id: two pixels belong together when they hold the same value and are joined through
pixels of that value that share an edge. Ids are 1..n in the order of each component's first pixel (row, then
column) and 0 stays 0. Ids are per plane, as the stored ones are per file; the stored values are not kept.

`voxel_size_nm` is None (the files of one array need not share a pixel size; masks written by tifffile carry
a resolution of 1 with no unit). `access` is `plane`: one member is one plane, fetched with `io.fetch` in one
request (the member's bytes only, inflated and CRC-checked by `io`, kept in the cache). Of that file only the
strips under the rows asked for are decoded (an LZW picture in strips of 11 rows: the strips of the box); with
`components` the whole plane is decoded, since a component may reach any row, and the last plane is kept.

## How the params are chosen

None needs `harness describe`'s format parsers; each is chosen from this snippet's own errors and from
`harness describe --binding`, which measures the bound array.

- **urls**: a url without `::<glob>`, or a glob that matches nothing, fails with the zip's file counts by folder
  and extension, the 0-byte files counted (`'SkBr3/test/output/': 175 .tif (175 of 0 bytes)`). Anchor the glob at
  the folders, one array per zip and side.
- **`pair`**: whenever pictures and masks have the same names in sibling folders. The two parts are the folder
  names as they stand in the url.
- **`leave_out`**: bind without it. If the open error lists 0-byte files, partners of 0-byte files or files
  without a partner, decide whether the array is still wanted without them, and name the kinds. Give both arrays
  the same list.
- **`count`**: the number the open error gives as remaining, or the z of the shape smoke reports.
- **`dtype`**, without `components`: when a read fails with "is of uint8 and the array of uint16, the type of its
  first file" (or the reverse), the folder mixes bits: `dtype: uint16`.
- **`components`**: bind the masks without it (with `dtype: uint16` where the folder mixes bits) and run
  `harness describe --binding --planes 6`. Planes on which `one_component_ids` is below `ids` hold values that
  cover several separate regions. Two or three values in many components each are classes: leave it out. Many
  values of which some lie in several components are ids used for more than one object: `components: true`.
  With it, `dtype: uint16` where the record's type is to be kept and a plane cannot hold 65,535 objects.

## Known limits

- **An object stored as 0 is background.** Where ids above 255 were written into 8 bits, an object whose id was
  a multiple of 256 is stored as 0. The file does not hold it any more, and no reading restores it.
- **Objects that touch and share a stored value stay one instance.** A component is all the file tells apart.
- **Every small region of another value becomes an instance.** Where a file stores other values along the
  borders of its objects (below: slivers between touching cells), each such region is a component with its own
  id, down to single pixels. The snippet removes and merges nothing; a consumer that wants cells only filters by
  size.
- An object whose pixels of one value are joined only across a corner, or not at all, becomes several instances.
- Files of one height and width only; no canvas. Single-page grey TIFF of 8 or 16 unsigned bits only: no colour,
  no palette, no MINISWHITE, no float or signed masks, no stacks.
- Only the first file is looked at when the array opens. A file of another size, type or kind raises when a crop
  reaches it, not at open. (Reading every header at open would cost every member: these zips deflate their
  members, and the pictures keep their tags after the pixels.)
- `pair` compares names in one zip directory listing; it cannot tell whether same-named files show the same
  thing, so the binding's `reasons` say why the names pair. The partner folder must be in the zip the url names.
- Zip in zip is not read. Planes are sorted as text (`_10` before `_2`); the same on both arrays, and z is the
  order of the names, not depth or time.
- Ids are per plane: the same id on two planes is two objects.

## Tested on

`zenodo-10277106-livecell-by-cell-type`: eight zips, one per cell type, each with `<CellType>/{train,test}/input/`
(phase-contrast pictures, uint8, LZW in strips of 11 rows, tags after the pixels) and `.../output/` (masks written
by tifffile, uncompressed), all 520x704, every member deflated. One raw and one label array per zip, over both
splits.

What the zip directories say (all eight read):

- The masks are 366,336 bytes (8 bits) or 732,416 bytes (16 bits). Every `test/output` mask is 16-bit; the
  `train/output` folders mix them: A172 388 of 8 bits and 68 of 16, BT474 429/75, BV2 386/70, Huh7 335/65, MCF7
  469/82, SHSY5Y 206/322, SKOV3 211/93, SkBr3 268/260.
- `SkBr3/test/` is unusable: all 175 masks and 162 of the 175 pictures are 0-byte members. Of the 13 pictures
  with bytes, 12 have a 0-byte mask and `SkBr3_Phase_G3_1_00d00h00m_1.tif` has none; the mask
  `SkBr3_Phase_G3_1_00d12h00m_2.tif` has no picture. With `leave_out: [empty, unpaired]` the SkBr3 arrays are the
  528 pairs of `train/`. In the other seven zips every picture has its mask and no file is empty.

What was read through the snippet and compared with the files decoded apart (tifffile on the whole file, and a
flood fill written for the test):

- `A172/test/output/A172_Phase_C7_1_00d00h00m_1.tif` (uint16) and then
  `A172/train/output/A172_Phase_A7_2_01d00h00m_2.tif` (uint8) in one array: without params the second raises and
  names `dtype` and `components`; with `dtype: uint16` both planes equal the stored values; with `components` both
  equal the flood fill (126 stored values in 337 components; 95 in 103).
- Ten label planes with `components` (SkBr3 z 308, 44, 5; A172 z 152, 300; SKOV3 z 354, 100; SHSY5Y z 410, and the
  two above): every plane and a 256x256 box of it equal the flood fill, ids 1..n in the order of first pixels.
  The raw planes of the same z, whole, as boxes and as single rows, equal tifffile's decode.
- Open over `SkBr3/test/output/*.tif` fails naming the 175 empty files, and with `leave_out` says that no file
  is left; the raw and label arrays over `SkBr3/*/` hold the same 528 names in the same order.
- The strip reader on synthetic files: little- and big-endian, uint8 and uint16, uncompressed, deflate with
  predictor and LZW strips, and a tiled file (decoded whole).

What the masks hold, on those planes:

| plane | file type | stored values | components | of them under 10 px |
|---|---|---|---|---|
| SkBr3 z 308 | uint8 | 255 | 352 | 6 |
| A172 z 300 | uint8 | 255 | 521 | 36 |
| A172 z 152 | uint16 | 68 | 68 | 0 |
| SKOV3 z 100 | uint16 | 99 | 103 | 1 |
| SHSY5Y z 410 | uint16 | 496 | 960 | 392 |
| SKOV3 z 354 | uint16 | 535 | 7,348 | 6,719 |

- The 8-bit masks use every value from 1 to 255 and hold more cells than that (SkBr3 z 308: 346 components of
  50 pixels or more; A172 z 300: 485), so a value
  covers several cells, which `components` tells apart where they do not touch. This is what ids above 255
  written into 8 bits give, and then a cell whose id was a multiple of 256 is stored as 0 and missing from the
  label (first limit above). How many are missing cannot be measured from the files.
- The masks of crowded pictures store other values in thin regions along the borders of touching cells: on SKOV3
  z 354, 7,113 components are under 50 pixels (half of all components are single pixels), beside 235 of 50
  pixels or more; on SHSY5Y z 410, 471 beside 489. Their
  values are other cells' ids or no cell's, which is why the stored values are not instance ids there either
  (`harness describe --binding` on the stored values: 56 of 535 ids of one component). They are not the sums of
  the neighbouring cells' ids (31 of 5,394 tested). With `components` each is a tiny instance (third limit
  above); the cells themselves stay whole.
- `harness describe --binding --planes 6` on the example binding: `one_component_ids == ids` on every label
  plane it measures (48 planes), and no warning: raws uint8, labels uint16 as the record says.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
