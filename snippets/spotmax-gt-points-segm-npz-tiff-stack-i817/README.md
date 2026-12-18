# spotmax-gt-points-segm-npz-tiff-stack-i817

Reads one position of a **SpotMAX / Cell-ACDC ground-truth folder** (`<subset>/.../Position_N/Images/`), as the
SpotMAX ground-truth deposit S-BIAD3750 lays them out: one TIFF z-stack per channel, spot-centre tables
(`<stem>_<annotator>_<channel>_gt_manual.csv`) and a cell segmentation (`<stem>_segm.npz`). The urls of an array
say what it is:

| urls | array |
|---|---|
| the TIFF | the stack: `zyx` (one page: `yx`), the file's dtype |
| the TIFF + a spot table | points label on the stack's grid: 0, or the spot's id in the voxel nearest its centre |
| the TIFF + a `segm.npz` | cell ids on the stack's grid; a 2-D mask is **the same plane at every z** |
| any of these + `<stem>_metadata.csv` | the same array, with the voxel size the metadata table states |

Written because no catalog snippet places a `z, y, x` table of this header on a multi-page stack, and the `.npz`
readers hand a 2-D mask on as `yx`, which cannot pair with a `zyx` raw.

## URLs

- Each url is a plain URL, a zip member `<zip>::<member>`, or a **glob url** (`<dir>/::<glob>`, `<zip>::<glob>`),
  which must come to the files of one array: `.../Position_1/Images/::*_MDN1.tif` is fine,
  `.../Images/::*.tif` matches every channel and is refused with the list of what it matched.
- Order does not matter. A file is recognised **by its first bytes**, never by its name: TIFF magic, zip magic
  (the `.npz`), otherwise text; a text table whose header line is `Description,values` is the metadata table, any
  other is a spot table.
- An array is **exactly one TIFF**, at most **one annotation** (a table or an `.npz`) and at most one
  metadata table. Anything else raises and says what each url turned out to be.
- **One annotation per array.** A position with three annotators (the C. elegans subsets:
  `<stem>_dimitra_gt_manual.csv`, `..._pablo_...`, `..._timon_...`) is three label arrays, each with the same stack
  url and `pairs_with` the same raw. They need different `label_key`s (the binding schema refuses one key twice
  on a raw); the snippet knows nothing of annotators.
- **Empty and mislabelled files.** The deposit holds eleven `.tif` files of 0 bytes and several `<stem>_3.tif`
  of about 1 kB that are ImageJ results tables (text), not images. A 0-byte url raises
  `<url>: the file is 0 bytes, an empty placeholder in the deposit and not a stack; bind another channel's file`;
  a text file alone raises with `text table` against its url.
- **A url the server has no file at.** `Yeast_mito/mtDNA/Position_140/Images/ASY15-1_60nM-14_s14_segm.npz` is in
  the BioStudies file list (1,744 bytes) but is an empty directory on the server: the url redirects to an HTML
  index. A url whose bytes start as HTML raises with `an HTML page, not a file: the server has a directory or an
  error page at this url`; that position has no segmentation to bind.
- A file that cannot be read by range (a deflated zip member, a server without Range) is staged whole with
  `io.fetch`.

## The stack

- The first series of the TIFF (`tifffile`). It must be a z-stack of single-sample planes: `ZYX` (tifffile's `Q`
  and `I` count as z) gives `zyx`, one page gives `yx`; size-1 axes other than y and x are dropped. Channels,
  RGB samples and time points are refused at open with the file's axes and shape (Cell-ACDC keeps one channel
  per file).
- Plane `z` is page `z`. A page stored **uncompressed in one run of bytes** (every file looked at in this
  deposit) is read by rows: a read fetches the rows it is asked for and nothing else, and `access` is `chunk`.
  Any other page is decoded whole by `tifffile` when a part of it is asked for (`access: plane`). `file` when
  the TIFF was staged whole.
- `dtype` is the file's (uint16 and uint8 here), values unchanged, in the machine's byte order.
- **Voxel size**: ImageJ's calibration when its unit is a length (`micron`, `um`, `µm`, `nm`, `mm`): y and x
  from the `YResolution`/`XResolution` tags, z from `spacing`. Some subsets' stacks carry none (SUT509: `None`);
  add the metadata table for those (below). OME metadata is not consulted.
- An ImageJ stack over 4 GB (one IFD for all planes) is refused at open.

## The spot table (TIFF + csv)

- **File.** Comma-separated text, UTF-8 (a BOM is skipped), `\n` or `\r\n`, blank lines skipped, first line the
  column names. Columns are found **by name**, lowercase as SpotMAX writes them: `y`, `x`, and `z` when the grid
  is a stack. The headers met in the deposit are `frame_i,Cell_ID,z,y,x,id`, `frame_i,Cell_ID,z,y,x` (no ids)
  and `spot_id,z,y,x,is_in_segm_mask,PhysicalSizeZ,PhysicalSizeY,PhysicalSizeX,Cell_ID`. A table without these
  columns raises with the columns it has.
- **Placement.** `z`, `y`, `x` are indices into the stack's array, counted from 0, a whole number being a
  voxel's centre (numpy / napari / `regionprops` centroids, which is how Cell-ACDC and SpotMAX write them).
  Whole numbers mark that voxel; fractional ones (clicks in napari, centroids of a spot mask; `z` too in the
  third header) mark the **nearest** voxel, `floor(v + 0.5)`. Nothing is scaled, mirrored or shifted.
- **Ids** (`params.ids`): the table's `id` column when it has one, else its `spot_id` column, else the row's
  1-based number among the data rows. A column used for ids must hold a different whole number from 1 in every
  row, or open raises and says to set `ids: row`. Three tables of the deposit repeat ids in their `id` column
  (`JF669HaloCOSA1_pachy_04_timon`, `COSA1mNG_pachy_02_timon`, `COSA1mNG_pachy_03_timon`) and need that.
  `uint16`; `uint32` when an id exceeds 65,535.
- **`frame_i`**, when the table has it, must be 0 in every row (a single z-stack; time-lapse positions are not
  read). **`Cell_ID`** (the cell of the segmentation a spot lies in; 0 for none) and every other column are not
  used.
- **Every row is checked at open** (the table is read whole, at most 64 MiB): a cell that is not a finite
  number, or a spot outside the grid after rounding, raises with the count and the first rows. A table of
  another position or in other units therefore fails at open as long as some spot leaves the grid.
- **Spots in one voxel.** The lowest id keeps the voxel. After open the array has `n_points` (rows) and
  `n_hidden` (rows whose voxel a lower id holds); none in the files tested.
- **`access: file`**: the table is parsed at open; `read` builds only the region asked for and costs no bytes.
  Of the TIFF only the header is read.

## The segmentation (TIFF + npz)

- **File.** A NumPy `.npz`: a zip with one `<key>.npy` member per array. Cell-ACDC writes one, `arr_0`,
  deflated (`np.savez_compressed`). The zip directory and the `.npy` header are read at open with `zipfile` and
  `numpy.lib.format`; **nothing is unpickled**. Integer and boolean arrays in C order only (a label is an
  integer type; signed `int32` occurs and is handed on as stored).
- **3-D, `(z, y, x)` equal to the stack's shape**: the label as stored (the C. elegans subsets: uint16
  `(48..66, 2048, 2048)`).
- **2-D, `(y, x)` equal to the stack's plane**: Cell-ACDC segmented the cells on one plane or projection of the
  stack (`segm_isSegm3D,False` in `<stem>_metadata.csv`; the plane used is in `<stem>_segmInfo.csv`). The array
  is presented on the stack's grid as **the same plane at every z**: a cell's id fills its outline through the
  whole depth of the stack. That is an extrusion, not a measured 3-D shape: it says where a cell is in y and x
  and nothing about where it begins or ends in z. The array's attribute `every_z` is `True` then.
- Any other shape (a time-lapse segmentation with frames first, another position's mask) raises with the two
  shapes that would fit and the arrays the file holds.
- **Reading.** A stored member is read by rows (`access: chunk`). A deflated member has no way to a row but
  through the bytes before it, so `read` inflates from the nearest point it holds an inflater state for (the
  start, where the last read ended, and plane boundaries it has passed, at most 256) up to the last row asked
  for, and keeps the rows of the plane read last (`access: plane`). Reading the 48 planes of a 400 MB (inflated)
  mask in turn, then four planes again out of order, took 0.2 s; the `.npz` itself is 0.6 MB.

## The metadata table (optional, with any of the above)

`<stem>_metadata.csv`, rows `Description,values`. When given, `PhysicalSizeZ`, `PhysicalSizeY`, `PhysicalSizeX`
(micrometres per voxel, Cell-ACDC's unit) are the array's `voxel_size_nm` **instead of** the TIFF's calibration,
and `SizeZ` (and `SizeY`, `SizeX` where the table has them) must equal the stack's, so another position's table
raises. Without it the voxel size is the TIFF's own. Where both exist they agree to rounding in three of the
four positions tested (72.0635 against 72.06350 nm); in the mito position the table says x 67.5 nm against the
TIFF's 67.25 in x and y, so the choice is the binding's, with a reason.

## Params

- `radius` (int, optional, default 0; spot table only): `0` marks exactly the voxel nearest a centre. With
  `r > 0` every pixel **of that plane** within `r` pixels of the voxel is marked too (a disc `2r + 1` across;
  other planes untouched), a pixel in reach of several spots taking the nearest, the lowest id on a tie; discs
  are clipped at the edge. The table gives centres and no sizes, so a disc is a drawing aid. Chosen without
  looking at the file: leave it out unless the consumer needs marks larger than a voxel.
- `ids` (str, optional; spot table only): `row`, or `id` / `spot_id` where the table has that column. Default
  as under *Ids*. Chosen from the error: a value that does not fit raises with the choices **this table**
  offers and its columns (`params.ids takes 'row' ... or 'id' (the table's own column); the table's columns
  are [...]`). Set `row` when the tables of several annotators should all be numbered the same way.
- `key` (str, optional; `.npz` only): the array's name. Not needed for a file of one array. A file of several
  without it, or a name it does not have, raises with the file's arrays, dtypes and shapes.

A param given to the wrong kind of array (`radius` without a table, `key` without an `.npz`) is refused.
Nothing here needs `harness describe`.

## Known limits

- A 2-D mask at every z is an extrusion (above). A consumer that needs cells bounded in z must not use it as
  one; the spot tables' `Cell_ID` refers to the same 2-D outlines.
- A spot is one voxel on one plane; `radius` widens it in y and x only.
- A coordinate is taken as an array index at voxel centres. A table written with pixel corners as whole
  numbers would land at most one voxel off; the files do not say, and the check below (brightness at the marked
  voxels) cannot tell half a voxel.
- Time-lapse positions (`frame_i` other than 0, 4-D TIFFs, segmentations with frames first) are refused, as are
  multi-channel TIFFs, one-IFD stacks over 4 GB and Fortran-ordered or non-integer `.npz` arrays.
- The other files of a position are not read: SpotMAX's own output (`*_spots_segm_mask_*.npz`, `*.h5`,
  `spotMAX_output/`), `*_acdc_output.csv`, `*_segmInfo.csv`, the `.ini` parameters. A table of another kind
  with `z, y, x` columns (`*_manual_coords.csv` has them) opens as a spot table; which tables are ground truth
  is the binding's knowledge.
- Not exercised on real files: a one-page TIFF, a stored (uncompressed) `.npz` member, a compressed or striped
  TIFF page (the `tifffile` path), a zip container, more than 65,535 ids. The inflater and the row reader were
  run on real files only in the layouts named below.

## Example

`examples/s-biad3750-spotmax-3d-spot-gt.yaml`: Yeast smFISH `MDN1_gene/Position_1`, the MDN1 channel stack as
raw (ImageJ `ZYX` (25, 700, 700) uint16, 72.06 x 72.06 x 290 nm), `..._dimitra_MDN1_gt_manual.csv` (36 spots)
and `..._segm.npz` (2-D uint32, 14 cells) as its labels. `harness smoke` passes and `harness crop --n 4` writes
four crops with both labels.

Checked through the harness loader on real files of four subsets (MDN1 Position_1, SUT509 Position_1, mtDNA
Position_1, C. elegans mNeonGreen Position_1):

- the stack equals `tifffile`'s own read voxel for voxel, whole and on random regions (ints, slices, steps,
  reversed), for the three yeast stacks; for the 2048 x 2048 x 48 C. elegans stack three 256 x 256 crops equal
  `tifffile`'s page, each read fetching 2 MiB (two of `io`'s blocks) where the page is 8 MiB;
- each of the six spot tables equals an independent parse (id at `floor(v + 0.5)`), whole and on random
  regions, with discs of radius 1 and 4 against a brute-force painter and with `ids: row`; whole and fractional
  coordinates, with and without an id column, `spot_id` with fractional `z`;
- the frame: every spot of all six tables (36, 6, 33, 132, 126, 126) lies in the cell of `segm.npz` that its
  `Cell_ID` names, and the raw's mean in a 3 x 3 window at the marked voxels is the highest as read: MDN1 1204.8
  against 1038.6 with z reversed, 918.9 with x and y exchanged, 894.7 / 905.3 mirrored, 1157.4 / 1196.5 a plane
  below / above (stack mean 896.7); mtDNA 35.0 against 6.3, 0.3, 0.5 / 0.2, 24.4 / 20.9; SUT509 3375.3 against
  3071.3, 1079.6, 1065.3 / 1395.8, 3247.8 / 3281.9;
- each `segm.npz` equals `numpy.load` (broadcast over z for the three 2-D masks: uint32, uint16, int32; as
  stored for the 3-D uint16 one), whole and on random regions, every plane of the 3-D one in turn and planes
  out of order;
- the refusals: a 0-byte `.tif`, a text file named `.tif`, the `segm.npz` url that is a directory, a glob over
  every channel, two tables, another position's table, mask and metadata table, and params that do not fit, each
  with the message described above.

Across the deposit (every `*_gt_manual.csv`, `*_metadata.csv` and `*_segm.npz` read, without their stacks):

- the 287 spot tables have one of the three headers above: `frame_i,Cell_ID,z,y,x,id` in 79 (MDN1 11, SUT509
  30, C. elegans 38), `frame_i,Cell_ID,z,y,x` in 19 (C. elegans, one annotator) and the `spot_id` header in the
  189 mtDNA tables. `frame_i` is 0 in every row of every table. `z` is whole everywhere but in 185 mtDNA tables;
  `y` and `x` are fractional in 209 tables. No coordinate is below -0.5, and no `z` reaches the `SizeZ` of its
  position's metadata table (five mtDNA tables state no `SizeZ`). Ids are a different whole number from 1 in
  every row, except in the three tables named under *Ids*;
- the 248 `segm.npz` that are files each hold one deflated C-ordered `arr_0`: 3-D uint16 in the 19 C. elegans
  positions, with as many planes as `SizeZ`, and 2-D in the 229 yeast ones (uint16, uint32, and int32 in mtDNA).
  The 249th is the directory named under *URLs*;
- every metadata table states `PhysicalSizeZ/Y/X`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
