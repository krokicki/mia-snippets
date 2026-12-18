# tiff-rgb-zip-path-key-size-table-i1091

Reads true-colour TIFF files, one picture per file, members of one large zip in which **the same file name recurs
in many folders**, as one array: one file per z plane, red, green and blue as the c axis (`zcyx`, `uint8`). It is
for sets that the other readers refuse:

- **The same name in many folders.** `tiff-png-rgb-zip-canvas-glob-i418` keys a plane by its base name and raises
  on a glob over two folders that both hold `FOV001_40X_BF.tif`. Here a plane's key is its whole member path.
- **Several sizes under one pattern, stated by a table inside the zip.** `size` makes an array of the files of one
  size, each plane exactly its file; nothing is filled, cropped or resampled. The sizes come from a CSV with the
  columns `path`, `height` and `width`, so open reads no image. `tiff-rgb-zip-size-table-glob-i539` reads a table
  beside the zip with the columns `Name` and `Size`, keyed by base name, and refuses 4 samples a pixel.
- **3 and 4 samples a pixel in one array.** A fourth sample (alpha) is never returned. See *The fourth sample*.
- **Deflated members of a zip too large to stage.** A read fetches the one member its plane needs.

What it does:

- **URLs.** Image urls are member urls of a zip, `<zip url>::<member path or glob>` (`fnmatch` syntax, `*` also
  crosses `/`); the snippet matches the glob against the zip's directory (`io.list`). One more url, whose name
  ends in `.csv`, is the table: a member of the same zip (`<zip url>::preprocessing_reports/raw_inventory.csv`) or
  a plain url. The files of all image urls are one set; a file named twice raises. A plain zip url without `::`
  raises, and a glob that matches nothing raises with the zip's folders that hold `.tif`/`.tiff` members and the
  number in each (up to 40 folders).
- **The table.** A CSV, UTF-8 with a byte order mark or without, whose first row names its columns: `path`,
  `height` and `width` among them, in any order and letter case; other columns are passed over. Every other row
  states one image: its member path in the zip, as the zip's directory has it, and its height and width in
  pixels. A table without those columns raises with its first row; a file the urls stand for that has no row
  raises, naming it.
- **`size: [height, width]`.** With a table, the files the table states exactly this size for are the planes.
  Opened without `size`, a set of several sizes raises with each size and its number of files; a size that no
  file has raises with the same list; a set of one size needs no `size`. Without a table `size` is needed and is
  taken for every file. Either way a file whose own header states another size raises when it is read.
- **`key`** (optional) orders the planes. It is a regular expression matched against the whole member path,
  folders and extension included; a file's key is what its capture groups hold. Planes are ordered by key, digit
  runs comparing as numbers (FOV9 before FOV10). Without it the key is the member path. Give the arrays of two
  channel folders the same expression, one that captures every part of the path that names a picture and leaves
  out what names its channel: arrays with the same keys are then in the same order. A path the expression does
  not match raises with paths the urls stand for; two files with one key raise, naming both.
- **Files.** One page, PhotometricInterpretation RGB, 8-bit unsigned samples, 3 a pixel or 4, classic or
  BigTIFF, either byte order, any compression `tifffile` and `imagecodecs` decode, strips or tiles, the samples
  together or in separate planes. The page's own tags say what the file holds: its OME-XML is not read (two of
  the example's files state 3 samples there and hold 4). Grey, palette and 16-bit files, stacks and files that are
  no TIFF raise when they are read, naming the file and what it holds.
- **Axes.** `zcyx`; `z` is there for one file too, and `c` is red, green, blue, always 3. The z axis is a stack
  of independent pictures in key order, not depth.
- **dtype.** `uint8`, the samples as stored: no colour profile is applied, nothing is rescaled.
- **Access.** `plane`. Open reads the zip's directory and the table, and no image. A read fetches its plane's
  member with `io.fetch` (the harness inflates it, checks its length and CRC and keeps it in the cache), checks
  it, and decodes the strips or tiles that the region's rows and columns meet. A picture of 4 samples is decoded
  whole once, since its fourth sample is checked on every pixel, so that a file reads or raises the same whatever
  region is asked. The last file stays open: the regions and channels of one plane cost one fetch.
- **Voxel size.** `None`, always: no file is read at open, and the files of one array need not share a pixel
  size. (The example's files state 96 pixels per inch, a screen resolution.)

## The fourth sample

A picture of 4 samples a pixel holds red, green, blue and one more, which the TIFF's `ExtraSamples` tag calls
unassociated alpha, associated (premultiplied) alpha or unspecified. The array has three channels and no way to
say which pixels a file does not show, so:

- where the fourth sample is **255 on every pixel** of a picture, it says nothing and is left out (every 4-sample
  file of the example that was read);
- a picture with **other values** raises at `read`, whatever region is asked, with the number of such pixels,
  their alpha values, how many are 0, the rows and columns they lie in and the range of the colour samples under
  them;
- **`alpha: ignore`** reads the stored red, green and blue of every pixel as they are. Choose it from that error:
  where the colours under the transparent pixels are picture content, the picture is whole without the alpha;
  where they are a constant, the transparent part becomes a flat area; where the alpha is associated, the stored
  colours of partly transparent pixels are darkened by it. Give the reason in the binding.

## Choosing params

No param needs `harness describe`: the snippet says what the zip and the table offer.

- **urls**: the record's path pattern for one kind of picture as a member glob, and the table. A glob that
  matches nothing raises with the folders that hold TIFFs. Without a table and without `size` the error says
  what a table is; a deposit's table of its source files is usually among its top-level or report members
  (`harness list <zip url>`).
- **`size`**: open the array without it. One size: none is needed. Several: the error lists them as
  `[height, width] (n files)`, most frequent first; bind one array per size.
- **`key`**: leave it out for a single array. For arrays that should correspond plane for plane (a brightfield
  folder and its stain folders), write one expression for all of them from the paths: capture the folders above
  the channel folder and the part of the file name that numbers the field, match the channel folder and the
  suffix outside the groups. An expression that does not fit raises with the path it fails on; one that leaves
  out too much raises with the two files that share a key. Arrays are in the same order where their key sets are
  the same; where one holds fewer fields, its planes are a subsequence of the other's.
- **`alpha`**: leave it out. Give `ignore` only after a read raised for a picture that is not opaque.

## Known limits

- The table's columns must be called `path`, `height` and `width`, and `path` must be the member path as the
  zip's directory has it. A table with other names or with paths relative to another folder raises; bind without
  it and give `size` where the files share one.
- What open assumes about a file (its kind, and its size by the table or by `size`) is checked when the file is
  read, not at open. The table's other columns are not read.
- Without a table one array has one size for all its files, and a file of another size raises at read; there is
  no canvas. `tiff-png-rgb-zip-canvas-glob-i418` fills where one folder's pictures differ in size.
- A plane costs its whole member: a deflated member has no cheap part. A picture of 4 samples is decoded whole.
- The fourth sample is all or nothing per picture: opaque everywhere, or the binding ignores it for the array.
- 8-bit RGB only: no grey pictures, no 16-bit colour, no stacks, no JPEG or PNG members.
- No voxel size.
- `tifffile` logs a line for a tag it cannot read (`TiffTag 33560 ... invalid value offset` in two of the
  example's files); the tag is not one this snippet uses.
- The example is deflated members of a ZIP64 zip at a plain URL: little-endian classic TIFFs, uncompressed in
  strips of 64 rows with 3 or 4 samples, and two LZW files in strips of one row. Stored members, tiles, separate
  sample planes, big-endian and BigTIFF files, a horizontal predictor, pictures that are not opaque, the refused
  kinds of file, a table beside the zip and every error above were exercised on synthetic zips over a local
  range server only.

## Example

`examples/hf-yibinliu-mouse-brain-dura-virtual-staining.yaml`: Hugging Face dataset
`YibinLiu/mouse-brain-dura-virtual-staining`, `mouse_brain_dura_virtual_staining_v1.0.0.zip` (39.1 GB, 147,166
members, all deflated). Brightfield fields of mouse brain and dura mater and the fluorescence images of the same
fields, 4,526 TIFFs in 117 folders:
`raw_data/EXP01_M###/{PBS,LPS}/{Brain,Dura}/<region or stain set>/<channel>/FOV###_<mag>_<suffix>.tif`.

`preprocessing_reports/raw_inventory.csv` (1.8 MB, a row per TIFF, 21 columns) states five sizes: Brain 875x1400
(72 files), 891x1188 (360) and 891x1426 (933), Dura 1200x1600 (2,037) and 1200x1920 (1,124), two sizes inside 12
of the folders. Bound as 18 raws, one per tissue, channel folder name and size, which together hold every TIFF
once; all with the key `raw_data/(.+)/[^/]+/(FOV\d+_\d+X)_[^/]+\.tif`, which is the deposit's own `fov_key`.

Tested from huggingface.co by range requests:

- `harness smoke`: `ok`, 18 raws (`[24, 3, 875, 1400]`, `[120, 3, 891, 1188]`, `[311, 3, 891, 1426]` for each of
  Brain Bright_Field, DAPI, IBA1; `[564, 3, 1200, 1600]`, `[316, 3, 1200, 1920]` for Dura Bright_Field and DAPI;
  `[446, 3, 1200, 1600]`, `[255, 3, 1200, 1920]` CD206; `[279, 3, 1200, 1600]` LYVE1; `[184, 3, 1200, 1600]`,
  `[237, 3, 1200, 1920]` Neutrophil), no warnings, 29,498,652 bytes, 4 s. Opening all 18 arrays costs the zip's
  directory and the table, 26,273,321 bytes, once.
- `harness crop --n 4`: 4 crops of 4, 30,318,450 bytes.
- 57 planes, the first, middle and last of each array and five named files, read through the snippet and
  compared with the member fetched on its own and decoded by libtiff (`imagecodecs.tiff_decode`): equal, and
  their per-sample means equal the table's `mean_r`, `mean_g`, `mean_b`. Among them
  `.../Brain/Cortex/Bright_Field/FOV001_40X_BF.tif` and `.../Brain/Hippocampus/Bright_Field/FOV001_40X_BF.tif`
  of EXP01_M001/LPS (planes 0 and 17 of raw 0, two different pictures), the two LZW files of 4 samples
  (`EXP01_M007/LPS/Dura/CD206/CD206/FOV001_40X_IF.tif`,
  `EXP01_M010/LPS/Dura/Neutrophil_CD206/Neutrophil/FOV002_00X_Neutrophil.tif`) and a LYVE1 file with a
  Neutrophil suffix (`EXP01_M013/LPS/Dura/LYVE1_CD206/LYVE1/FOV001_00X_Neutrophil.tif`). The fourth sample is
  255 on every pixel of the 30 four-sample files among them.
- Order, on all 4,526 files against the two tables read outside the snippet: every array is in the order of
  `fov_key`; the Bright_Field, DAPI and IBA1 arrays of one tissue and size hold the same fields plane for plane;
  the CD206, LYVE1 and Neutrophil arrays hold a subset of their Bright_Field array's fields in the same order;
  each of the 3,191 pairs of `preprocessing_reports/pairs.csv` is a target plane and the Bright_Field plane of
  the same key and size.

Not read: the other 4,469 TIFFs. A file that is not what its row says, or a 4-sample picture that is not opaque,
raises when it is read, naming the file.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
