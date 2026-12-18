# tiff-zip-member-threshold-i982

Reads one floating point TIFF (single page or multi-page) with `tifffile`, from a plain URL or a zip member
(`<zip url>::<member>`), and presents it as a binary mask: `uint8`, **1 where the stored value is at least
`threshold`, 0 elsewhere**. Exactly one URL per array, no glob.

Why it exists: segmentation networks save their output as probability maps, float32 between 0 and 1, and the
mask is the cutoff the authors applied afterwards. A label array has to be of an integer type (SPEC §2), and a
probability is not a whole number, so `tiff-zip-member-dtype-i351` rightly refuses it (`1098304 of 1098304 not
whole numbers ... none of uint8, uint16, uint32 holds them`). The catalog's two other thresholds are for PNG
members of a zip (`png-zip-threshold-masks-glob-i440`) and for the members of a 7z archive
(`tiff-7z-split-stacks-glob-i846`). That is `s-biad886-zebrafish-neuromast-nuclei-membranes`: per neuromast a
nucleus and a cell boundary probability map as plain float32 TIFFs at https URLs, binarized in the paper at
0.6 and 0.4.

- **The mask.** `stored >= threshold`, both numbers compared as float64, so the comparison is exact: a float32
  value is not rounded against the threshold, nor the threshold to float32. The array holds 0 and 1 only.
  Nothing is scaled, smoothed or filled.
- **The check.** Every value a read takes from the file must lie in 0..1. NaN, an infinity or a value outside
  raises a `ValueError` that counts them and gives the lowest and highest:

  `<url>: page 1 rows 150 to 405: of 153600 float32 values, 1 above 1 (highest 255.0). params.threshold reads a
  probability map, every value of which lies in 0..1, and refuses these: no cutoff says what they are.
  tiff-zip-member-dtype-i351 returns the file as stored`

  A file of 0.0 and 255.0, of logits or of distances is thus not thresholded as if it were probabilities. The
  check covers what a read takes (see Rows): every column of the rows from the first to the last asked for, or
  the whole page where the page is decoded whole. `open_array` reads no pixels and checks nothing.
- **Floating point only.** float16, float32 and float64 pages. An integer or 1-bit file fails at open, saying
  what the file has and naming `tiff-zip-member-dtype-i351`, which returns it as stored or in another unsigned
  integer type.
- **Axes.** tifffile's `series[0].axes` mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`; size-1
  axes other than y/x are dropped and the file's order is kept. A single page is `yx`, a multi-page file `zyx`
  with a page per z plane: a tifffile stack whose shape metadata is `[1, Z, Y, X]` (axes `QQYX`) is `zyx
  [Z, Y, X]`. Any other axis fails at open with the file's axes, shape and dtype; there is no `axes` override.
- **Rows.** Of an uncompressed page stored in strips, only the bytes of the rows from the first to the last a
  read asks for are read, by range (either byte order; a strip is not the unit, so a page saved as one strip is
  not read whole). Of a compressed page in strips (LZW, deflate, PackBits, predictors) the strips that hold
  those rows are read and decoded with tifffile's own segment decoder. A tiled page, a page with separate
  sample planes, a JPEG page and a page with a missing strip are decoded whole by `tifffile`. Columns are cut
  after the check. The values are the same either way.
- **Access.** A plain file on a server that honours Range, or a stored zip member, is opened with `io.open`
  (`access: plane`). A deflated member (or a server without Range / Content-Length) raises `NeedsFetch`; the
  snippet then stages the whole file with `io.fetch` (`access: file`).
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None`.

## Params

- `threshold` (needed; a number `t` with `0 < t < 1`): the array is 1 where the stored value is `>= t`.

  How to choose, with no other tool: it is the cutoff the dataset's authors state for this map, in the paper,
  the README or the code that made their masks; quote the sentence in the binding's `reasons`. Different maps
  of one dataset may have different cutoffs (here 0.6 for nuclei, 0.4 for cell boundaries), so each label
  array carries its own. Where no source states a cutoff, there is no mask to bind: 0.5 is not a default, and
  the snippet has none.

  It is not marked `required` in `snippet.yaml` so that the snippet's own error says what the file holds. A
  missing `threshold`, or one that is not a number between 0 and 1 (0, 1, 153, `'0.6'`, `true`), fails at
  open:

  `<url>: params.threshold is needed, a number t with 0 < t < 1: the array is 1 where the stored value is >= t
  and 0 elsewhere. It is the cutoff the dataset's authors give for this map (paper or README), not a default.
  The file has tifffile axes 'QQYX' (1, 90, 1048, 1048), float32; the array will be zyx (90, 1048, 1048) uint8`

  After a binding is written, `harness describe --binding` gives each mask's `fraction_nonzero` on a few
  planes: a fraction of 0 or 1 everywhere says that the cutoff, or the file, is not the one meant.

## Known limits

- `>=`, not `>`. A source that says "above t" differs only in the values equal to `t`; a float32 file holds
  none when `t` is not a float32 number (0.6, 0.4, 0.3; 0.5 and 0.25 are).
- One cutoff for the whole array, foreground above it. No inverted mask (`<`), no two-sided band, no
  hysteresis, no argmax over several maps, no instance labels: connected components and watershed are not a
  reader's work.
- Values outside 0..1 are refused, not rescaled: a map stored as 0..255 floats or as percentages is not read.
- The check covers what a read takes, not the whole file: a file with a few bad values reads until a read
  takes them, and then raises. `harness smoke` reads one patch; it does not prove the whole file.
- No `axes`, `channel` or `dtype` params; no one-IFD ImageJ stack over 4 GB (fails at open).
- Only `series[0]`. A generic multi-page TIFF makes tifffile read every IFD at open; where a writer put an IFD
  after each page, that is one 1 MiB block per page.
- A deflated zip member is staged whole, however large.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/s-biad886-zebrafish-neuromast-nuclei-membranes.yaml`: the three neuromasts of BioStudies S-BIAD886
(`ftp.ebi.ac.uk`), each a 3-channel OME-TIFF (`ome-tiff-staged-i576`, staged whole) with its nucleus map
(`threshold: 0.6`) and its cell boundary map (`threshold: 0.4`), the cutoffs of the paper (doi
10.1242/dev.202251, "Instance segmentation").

| array | file | stored | array |
|---|---|---|---|
| raw 0-2 | `<name>_wt.tiff` | OME-TIFF uint16, deflate | `czyx [3, 90 or 119, 1048, 1048]` uint16 |
| label, nucleus | `<name>_n_wt_struct_segmentation.tiff` | float32, uncompressed, one strip per page, `[1, Z, 1048, 1048]` | `zyx [Z, 1048, 1048]` uint8, `>= 0.6` |
| label, membrane | `<name>_m_wt_struct_segmentation.tiff` | the same | `zyx [Z, 1048, 1048]` uint8, `>= 0.4` |

The label files are written by tifffile.py with the pages' data in one run and the IFDs of pages 1 to Z-1
after it, at the end of the file, so an open costs the first and the last block (1.1 MB of a 395 MB file).
Measured on `20220813_1-OP1_n_wt_struct_segmentation.tiff` through the harness's `io`, whose range reads are
1 MiB blocks: a 256x256 patch 2 MiB (256 rows of 4,192 B), a box 8 planes deep 16 MiB, a whole plane 5 MiB
(4,393,216 B stored).

Checked on the OP1 pair, read whole through this snippet, the membrane map first and the nucleus map (the
file whose read failed in the issue) after it: every plane equals `stored >= threshold` computed from the
values tifffile returns for the same file, as do a 256x256 patch and an 8x256x256 box read before anything
else of the file. Both files hold values from 0.0 to 1.0 with no NaN, and no value equals its cutoff, so `>`
would give the same masks. The masks hold 0 and 1; foreground is 0.147 of the nucleus volume (0.0 at z 0
rising to 0.29 at z 56; four planes have none) and 0.062 of the membrane volume (at most 0.118, z 48). For
comparison the fractions at 0.3, 0.5 and 0.7 are 0.177, 0.157, 0.136 (nucleus) and 0.073, 0.052, 0.033
(membrane): the maps are steep, and the masks move little with the cutoff.

Against the raw (OP1, z 45, the central 512x512): the nucleus mask lies on the nuclei of channel 0 (DRAQ5;
mean 900 inside the mask, 424 outside) and off the membranes of channel 2 (247 inside, 636 outside); the
membrane mask lies on the cell outlines of channel 2 (membrane GFP; 1051 inside, 413 outside), one closed
line around each cell, with a few ragged patches where the membrane signal is diffuse. The two masks share
0.3 % of the pixels. Nothing is flipped or shifted between the maps and the raw.

`harness smoke` passes (all nine arrays open with the shapes above, 1.06 GB fetched, nearly all of it the
three raws staged whole), with the expected warning on each label that uint8 is not the record's float32: the
record describes the stored probabilities, the array is their mask. `harness crop --n 4` writes four crops
with both labels (two placed on annotation, none rejected), and their overlays lie on the nuclei and the cell
outlines of the raw.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
