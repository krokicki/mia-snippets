# tiff-rgb-zip-inventory-size-krokicki-383

Reads a set of single-page colour TIFF files (uint8, RGB or RGBA) that **differ in height and width**, members of
one zip, where the zip also holds a **CSV table with every file's size**. The files of one height and width are
one array: one file per z plane in name order, R, G and B as the c axis (`zcyx`), or one of the three with
`sample` (`zyx`). No pixel is added, cropped or resampled, so a set of five sizes is five arrays.

## Why the sizes come from a table

In the deposit this was written for, every TIFF is **deflated** in the zip (the first file is 3,224,210 stored
bytes for 5,049,939) and keeps its image file directory (IFD) **at the end of the file**, behind the pixels (at
byte 5,046,498 of those 5,049,939). A deflated member is read from its start, so a file's height and width cannot
be read without fetching and inflating the whole file. Reading every file's IFD at open, as
`tiff-zip-channel-pages-canvas-krokicki-137` does for small files, would fetch the dataset (16 GB of TIFF members)
at every open.

The deposit states the sizes itself: `preprocessing_reports/raw_inventory.csv`, one row per TIFF with its member
name, height, width, samples per pixel and dtype. `open_array` reads the zip's directory and that table (26 MB in
all for the example, once per job) and no TIFF. What the table says is then **checked on every file that is
read**: a file whose page is not the table's height, width, sample count and uint8 raises and names both.

## What it reads

- **URLs.** Each is `<zip url>::<member name or glob>`, all in one zip (`fnmatch` syntax; `*` also crosses `/`).
  The snippet takes globs and matches them against the zip's directory itself. The matches of all urls are sorted
  by member name as strings; a member matched twice raises. With member urls the harness's `fetch` fetches the
  matched files and not the zip (39 GB in the example).
- **The table** (`inventory`, default `preprocessing_reports/raw_inventory.csv`). A CSV member of the same zip
  with the columns `path` (the member name), `height`, `width`, `stored_channels` (3 or 4) and `dtype` (`uint8`);
  other columns are ignored and a UTF-8 byte order mark is dropped. Every member the urls match must have a row.
- **Files.** One page of uint8, photometric RGB, samples interleaved (tifffile page axes `YXS`), 3 or 4 samples
  per pixel, any compression tifffile decodes. The page is read, not the OME series: in two files of the example
  the OME-XML states 3 samples where the page has 4, and tifffile's series of them warns.
- **Alpha.** A 4th sample is dropped. It must be 255 at every pixel: a file where it is not raises when it is
  read and gives its range, since the colours of a picture that is not opaque are not the picture (an associated
  alpha multiplies them). Files of 3 and of 4 samples may share an array.
- **Array.** `zcyx` with c = R, G, B, or `zyx` with `sample`. z is a stack of independent pictures in name
  order, not depth. dtype uint8. `access` is `plane`: a file is fetched whole when a region of it is read, and
  the last one is kept, so the channels and patches of one file cost one fetch and one decoding.
- **Voxel size** `None`. The table has none, and a file's tags lie behind its pixels, so nothing a file states is
  known at open. See the example for what some of its files state.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the deposit's README.

- **urls**: a glob that matches no member raises and lists the names of the folders that hold the table's files,
  each with its number of files and a first file, e.g. `Bright_Field (1335 files, e.g.
  raw_data/EXP01_M001/LPS/Brain/Cortex/Bright_Field/FOV001_40X_BF.tif), DAPI (1335 files, ...)`. Mind that `*`
  crosses `/`: where a folder name is also the name of a folder above it, anchor the pattern further up. In the
  example `raw_data/*/CD206/*.tif` matches 1,061 files, among them the brightfield and DAPI files under
  `Dura/CD206/`; `raw_data/*/Dura/*/CD206/*.tif` matches the 701 CD206 files.
- **`size`**: bind without it once. The error states what the urls match, e.g. `the 701 files the urls match, in
  folders named CD206 (701), have 2 sizes [height, width]: [1200, 1600] (446 files: 445 of 3 samples, 1 of 4
  samples), [1200, 1920] (255 files: 255 of 3 samples)`. Give one array per size. The folder names in that
  statement show a glob that matched more than it was meant to.
- **`sample`**: for a pseudocoloured picture of one fluorescence channel, the sample that holds the signal, as
  the deposit says (the example's README: `DAPI=2 (blue), CD206=1 (green), IBA1/LYVE1/Neutrophil=0 (red)`; its
  `pairs.csv` has it as `target_channel`). A value other than 0, 1, 2 raises with the three choices. Without it
  the array keeps all three samples; say in `reasons` which was chosen and why.
- **`inventory`**: only where the table has another name. The error for a name the zip does not have lists the
  zip's CSV members (top level and one folder down).
- **`count`**: the number of planes, from the `size` error or smoke's `shapes`. Open fails on another number, so
  a glob that matches more than it seems to, or a changed zip, is noticed at open.

## Known limits

- It needs the table. A zip of TIFFs without one, or with other column names, is not read; nothing is measured
  from the TIFFs at open.
- The table is trusted until a file is read: a file that differs from its row raises at that read, in the middle
  of a job, not at open. In the example 147 files were read and none differed.
- Each read of a plane fetches the whole file (2 to 5.5 MB stored in the example), also for a 256x256 region.
- uint8 only; one page; RGB with interleaved samples. Palette, grey, planar and multi-page files raise when read.
- A file whose alpha is not 255 throughout raises when read; there is no param that keeps or applies alpha.
- One zip per array. Pictures of differing size are never put on a common canvas: files of a size the binding
  gives no array are in no array.
- No labels, no pairing of arrays: that a brightfield plane and a fluorescence plane show the same field is in
  the member names and the deposit's `pairs.csv`, not in the binding.
- Read from the real deposit: deflated members, little-endian classic TIFF, uncompressed strips, a table with a
  byte order mark. Stored members, a table without the mark or under another name, a file that differs from its
  row, alpha that is not 255 and the other error paths were exercised on synthetic data only.

## Example

`examples/hf-yibinliu-mouse-brain-dura-virtual-staining.yaml`: `mouse_brain_dura_virtual_staining_v1.0.0.zip`
on Hugging Face (39,128,146,260 bytes, 147,166 members), brightfield pictures of mouse brain and dura mater and
fluorescence pictures of the same fields, 4,526 TIFF files under `raw_data/`.

From the zip's directory and its table (all 4,526 files):

- every TIFF member is deflated; the table's `path` values are exactly the zip's TIFF members and its `bytes`
  their sizes;
- five sizes: 875x1400 (72 files), 891x1188 (360), 891x1426 (933), 1200x1600 (2,037), 1200x1920 (1,124). The
  brain files (875 and 891 rows) have 4 samples, the dura files (1,200 rows) 3, except two with 4:
  `raw_data/EXP01_M007/LPS/Dura/CD206/CD206/FOV001_40X_IF.tif` and
  `raw_data/EXP01_M010/LPS/Dura/Neutrophil_CD206/Neutrophil/FOV002_00X_Neutrophil.tif`.

Bound as 18 raws, one per folder name and size:

| raws | files | glob | sample | sizes (files) |
|---|---|---|---|---|
| 0-4 | Bright_Field, 1,335 | `raw_data/*/Bright_Field/*.tif` | R, G, B as c | 875x1400 (24), 891x1188 (120), 891x1426 (311), 1200x1600 (564), 1200x1920 (316) |
| 5-9 | DAPI, 1,335 | `raw_data/*/DAPI/*.tif` | 2 | the same five |
| 10-12 | IBA1, 455 | `raw_data/*/IBA1/*.tif` | 0 | 875x1400 (24), 891x1188 (120), 891x1426 (311) |
| 13-14 | CD206, 701 | `raw_data/*/Dura/*/CD206/*.tif` | 1 | 1200x1600 (446), 1200x1920 (255) |
| 15 | LYVE1, 279 | `raw_data/*/Dura/*/LYVE1/*.tif` | 0 | 1200x1600 (279) |
| 16-17 | Neutrophil, 421 | `raw_data/*/Dura/*/Neutrophil/*.tif` | 0 | 1200x1600 (184), 1200x1920 (237) |

Tested from `huggingface.co` under a job cap of 5 GB:

- `harness smoke` passes with no warning (26 MB: the zip's directory, the table, one file).
- 147 files were read through the snippet, whole and as a 256x256 patch: the two the issue names, in its order
  (`.../EXP01_M001/LPS/Brain/Cortex/Bright_Field/FOV001_40X_BF.tif`, RGBA 875x1400, then
  `.../EXP01_M009/LPS/Dura/Neutrophil_CD206/Bright_Field/FOV039_00X_BF.tif`, RGB 1200x1920), eight planes evenly
  spaced through each of the 18 arrays, and the two dura files of 4 samples (492 MB). Every plane equals a
  separate decoding of the same member (`tifffile.imread`), R, G, B or the bound sample, and the R, G and B
  means of every file equal the `mean_r`, `mean_g`, `mean_b` its row of the table states.
- Alpha is 255 at every pixel of the 75 four-sample files among them (73 tagged associated alpha, the two dura
  files unassociated). **The other 1,292 four-sample files were not read**: whether all are opaque is not
  measured, and one that is not raises when it is read.
- In those files the bound sample carries the signal: mean R, G, B of the DAPI files about 5, 3, 54; IBA1 67, 0.2,
  14; CD206 17, 69, 2; LYVE1 46, 5, 9; Neutrophil 27, 1, 6.
- `harness describe --binding --planes 12` passes (the middle plane of each array), and `harness crop --n 4`
  made 4 of 4 crops (0 draws rejected for content, 1 for overlap). `harness verify` has one objection to each,
  `crop.json has no licence`: the Record block of the issue, which the test used as the record, has no
  `license` section (the deposit's README says CC BY 4.0).

**Pixel size, found but not used.** The record and the deposit's README state none. Of the 147 files read, the
73 brain files have no calibration tag, and 72 of the 74 dura files carry an `OlympusSIS` tag (camera `DP74`)
with a pixel size: 465.08 nm in 51 files (magnification 12.6), 232.54 nm in 20 (25.2) and 930.16 nm in one
(6.3); the two dura files of 4 samples have none tifffile can read. The values differ between the files of one
size and one folder, and are known only after a file is fetched, so no array of this snippet has one pixel size
and `voxel_size_nm` is `None`. All files also state 96 dpi, which is not a calibration.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
