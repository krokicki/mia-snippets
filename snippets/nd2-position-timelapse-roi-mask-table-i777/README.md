# nd2-position-timelapse-roi-mask-table-i777

Reads one XY position of a multi-position time-lapse Nikon ND2 file as an array of its timepoints, and the
per-cell ROI masks that a table places on those frames as a label on the same grid. Written for
`idr0109-melanoma-phase-contrast-metastatic-efficiency` (issue 777): 54 ND2 files of tens of GB, each a time
lapse of 9 to 21 stage positions, and 1,681,749 mask TIFFs of 217 x 217 pixels whose place on the frames only
a table states.

## What it reads

**Frames** (`read: frames`, the default). `urls` is one ND2 file by its plain url: the NIS-Elements "Ver3.0"
chunk container with uncompressed 8- or 16-bit frames. The array is `zcyx`: z is the timepoints of the position
`params.position` in order, c the file's components. Which stored frame is which timepoint of which position is
read from the file's experiment (`ImageMetadataLV!`), a chain of loops from the outermost in: a time loop
(eType 1, or eType 8 with the timepoints of its valid periods) and an XY position loop (eType 2, its valid
points). Frames are stored in loop order, so with time outside and P positions, timepoint t of position p
(from 0) is `ImageDataSeq|t*P+p!`. A file with any other loop of more than one step (a z stack, a spectral
loop), or whose loops do not multiply to its frame count (`uiSequenceCount`), is refused with the loops it
states. `voxel_size_nm` is y and x from `ImageCalibrationLV|0!` when the file states a valid pixel size; z is
time and has none. A read asks for the rows of its region as one byte range of the frame; `access` is `plane`.

**Masks** (`read: masks`). `urls` is the same ND2 file, the raw array's: the grid, the number of timepoints and
the file's name come from it. The array is `zyx`, uint8, 1 where a mask has a cell pixel and 0 elsewhere.
`params.table` is a tab-separated table with a header line and one row per mask, of which these columns are
read:

| column | meaning |
| --- | --- |
| `rawImageSourceFile` | the ND2 file's name; the rows of the array are those that name its url's file |
| `locationStr` | the XY position, from 1 (`01`); the rows of `params.position` |
| `ts` | the timepoint, from 1: the row's plane is z = ts - 1 |
| `xs`, `ys` | the centre of the mask's window, MATLAB pixel coordinates (from 1, fractional) |
| `imageFilePathMask` | the mask TIFF, looked up below `params.masks` |

A mask is a single-page TIFF of odd height and width (h x w, 217 x 217 in idr0109). It covers the rows
`round(ys) - 1 - h//2 ... + h` and the columns `round(xs) - 1 - w//2 ... + w` of its frame (0-based, halves
rounded up), clipped at the frame's edges. Its cell pixels are the samples that are 0 when the page is
MINISWHITE (as in idr0109, where tifffile returns the stored bit 1 for the background) and the nonzero samples
when it is MINISBLACK. The windows of one frame are united. The table is staged whole once per job at open
(576 MB for idr0109; its rows are not grouped by file); a mask file is read only when a region that meets its
window is read, so a 256 x 256 crop costs the few masks around it and a timepoint without rows costs nothing.

## How the params are chosen

- `position`: required when the file has more than one position. Leave it out (or give 0) and the error gives
  the file's loops with their counts, e.g. `time (periods) 721 x XY position 10`, and for a label array the
  positions the table has masks for, each with its number of masks and its range of `ts`. Give the label the
  position of its raw.
- `read: masks`, `table`, `masks`: on a label array only. `table` is the url of the table, from the dataset's
  listing (`20210416-ftp/ImageFileTable_roiMask_15APR2021.txt`). `masks` is the url of the folder the mask
  files lie below, from the listing (`20210421/mask/`): its last folder (`mask`) must be one of the folders of
  the table's paths (`data/mask/na/a375/...`), and the rest of a path is appended to it. A table without the
  columns raises with the columns it has; one without rows for the ND2 file with the file names it has; a path
  without the folder with the path.

No param needs `harness describe`.

## How the table's conventions were established (idr0109)

- **Loops.** `140609_A375.nd2`: time (eType 8, one valid period of 721) outside XY position (10 valid points),
  7210 frames. The per-frame stage positions (`CustomData|X!`, `|Y!`) repeat with period 10 and equal the
  loop's ten points, and the acquisition times come in runs of ten per minute. All 54 files open: 241 to 1441
  timepoints of 9 to 21 positions, time outside, the product equal to `uiSequenceCount`.
- **Timepoint and window.** The dataset's own crops of the raw (`20210408-ftp/ROI/png/`, the 217 x 217 window
  resampled to 256 x 256) were compared with the frames: the crop of a row is the frame z = ts - 1 at the
  rows and columns above, with correlation 0.9996-0.9997 for six frames of one track whose `xs` and `ys` have
  fractions on both sides of .5; one pixel off in any direction gives 0.987, one timepoint off 0.957-0.985.
  `frame` is the row's number within its track (`ts` = the track's first `ts` + `frame` - 1) and is not used.
- **Position.** `locationStr` counts from 1: `140604_MV3.nd2` has 10 positions and rows `01`-`10`; and the
  frames of position `locationStr` hold the cells under the masks, those of the next position do not.
- **Polarity.** The stored bit is 1 on 94% of a window, around the cells; the 0 samples lie on the textured
  cell (mean |dx| of the raw 110 inside the label, 39 outside).

## Known limits

- The label is partial. A mask holds the foreground of its whole window (overlapping windows of one frame agree
  on all but a few dozen pixels), so it is a binary foreground, not instance ids; and a pixel outside every
  window is 0 because nothing annotates it, not because it is background. Only tracked cells have windows (0
  to 7 per frame in `140609_A375.nd2`), and only the timepoints `ts` 60-308 (or 60-239) have any.
- One position per array: a dataset is bound as one raw and one label per (file, position). A position the
  table has no mask for is refused for a label array (the error lists those it has).
- Opening a label array stages the whole table (once per job) and scans it for the file's rows.
- A mask is its own small file: a whole label plane costs one or two requests per mask on it.
- The windows of one array must be of one odd size (that of the position's first mask); a mask of another size
  raises.
- ND2: only the Ver3.0 container with uncompressed unsigned 8- or 16-bit frames; a time loop, an XY position
  loop or one of each. An acquisition stopped early (fewer frames than the loops say) is refused, since the
  frames of its last timepoint are not known. The pixel size is the file's own: 14 of the 54 files of idr0109
  state 0.0325 um where the others state 0.325.
