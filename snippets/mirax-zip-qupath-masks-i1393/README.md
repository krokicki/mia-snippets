# mirax-zip-qupath-masks-i1393

A 3DHistech MIRAX slide whose files are members of one zip, and the QuPath mask PNGs drawn on it.

- **Raw**: `urls: [<zip url>::<slide>.mrxs]`. Level 0 of the slide as `cyx` uint8, c = red, green, blue.
- **Label**: `urls: [<zip url>::<slide>.mrxs, <masks zip>::<glob of mask PNGs>]` and `label: <name>`. One label of
  the slide's masks as binary `yx` uint8 (1 inside a mask, 0 outside) on the raw's grid.

Written for HunCRC (TCIA `hungarian-colorectal-screening`, Figshare collection 5927795): 13 slides as
`https://ndownloader.figshare.com/files/<id>` zips and `qupath_project_masks.zip` (file 34649801).

## What a slide is

```
137.mrxs             a JPEG thumbnail only; this snippet uses its name and never reads it
137/Slidedat.ini     UTF-8 with BOM: the tile grid, the zoom levels, the data file names
137/Index.dat        per zoom level a linked list of pages of (image number, offset, length, data file)
137/Data0000.dat ..  the tiles, one JPEG each, at the offsets Index.dat gives
```

`urls[0]` names the `.mrxs` member; the snippet finds the others beside it in the same zip (`<slide>/...`), so
they are not listed in the binding. Opening reads Slidedat.ini and, for a raw, Index.dat (1 to 5 MB); no tile.

Level 0 is a grid of `IMAGENUMBER_X` x `IMAGENUMBER_Y` tiles of `DIGITIZER_WIDTH` x `DIGITIZER_HEIGHT` pixels
(2131 x 2300 tiles of 256 x 256 in both slides tested: a frame of 545,536 x 588,800 pixels). Image number
`row * IMAGENUMBER_X + column` sits at `(column * 256, row * 256)`. Most of the grid has no tile (slide 137 stores
31,433 of 4.9 million) and reads as `IMAGE_FILL_COLOR_BGR`, white here. Voxel size is the level's
`MICROMETER_PER_PIXEL_X/Y` (121.27 and 121.32 nm).

**Only slides on a plain grid are read.** A slide straight from the scanner has overlapping camera tiles placed
by a position buffer; these slides were written out stitched (`OVERLAP_X = OVERLAP_Y = 0`,
`CameraImageDivisionsPerSide = 1`, no `VIMSLIDE_POSITION_BUFFER` or `StitchingIntensityLayer`). The snippet checks
each of these in Slidedat.ini and refuses a slide that says otherwise, naming the key, instead of placing its
tiles wrongly. Tiles are JPEG (PNG is decoded too; any other `IMAGE_FORMAT` is refused).

## What a mask is

`<slide>_<label>_(<downsample>,<x>,<y>,<w>,<h>)-mask.png`, 8-bit grey, 0 or 255. `x, y, w, h` are a box in level-0
pixels and the PNG is that box reduced by `downsample` (4, 8, 16, 32 or 64). The label array is 1 where any mask
of that label and slide is nonzero: level-0 pixel `(X, Y)` takes mask pixel `(floor((X - x) / ds), floor((Y - y) /
ds))`. Masks of other slides among the urls are ignored (the slide is the `.mrxs` name), so the glob may be
`<slide>_*-mask.png` or all of `*-mask.png`. A PNG is fetched only when a read touches its box, and is refused if
its size is not its name's `w / ds` x `h / ds` within a pixel.

**The frame of x and y** is the slide's full frame, tile column x 256 and row x 256 from the first tile of the
grid, as OpenSlide and QuPath count, not the bounds of what was scanned. This was checked on the data, not taken
from a document: with that placement the class masks of slide 041 follow the outlines of its tissue fragments
(seen at 1 um per pixel), and the `annotated` mask of slide 137 encloses one of its four sections. Relative to the
scanned bounds they would lie outside the tiles. So the masks were drawn on these scans.

Masks of different labels overlap (`annotated` holds all the others), so each label is its own binary array:
bind one label entry per label, `segmentation_type: binary`.

## Params

- `region` (optional, raw and label): `"x,y,w,h"`, a box in level-0 pixels of the full frame. The array is then
  the whole level-0 tiles that the box touches (its corner moves up and left to a multiple of the tile size, by
  less than one tile), not the full frame. Give a raw and each of its labels the same value; the harness refuses
  a label whose shape differs.
  **How to choose it:** the box in the file name of the slide's `annotated` mask, which `harness list
  <masks zip>` shows (each slide has one). Two reasons. The full frame is nearly all empty, so crops drawn from it
  find nothing. And a class mask covers only the area the pathologist annotated: tissue outside it has no mask
  because nobody looked, and an empty label there would say the opposite.
  Without `region` the array is the full frame.
- `label` (label form, required): the `<label>` of the file names. Left out or not among the slide's masks, the
  error lists the labels the slide has, with how many files and their boxes, e.g. `slide 041 has masks of
  label = annotated (1 file: 79508,131063,50713,55323); inflammation (2 files: ...); suspicious_for_invasion (5
  files: ...)`. A slide has masks only of the classes found on it (137 has `annotated` alone), so the labels
  differ per slide and each binding entry names one the slide has.
- `level` (not for a binding): the stored zoom level, set by the harness through `scales`.

Nothing here needs `harness describe`: the slide's labels come from the snippet's error or from `harness list`.

## What a read costs

`access` is `chunk`. A read decodes the tiles under its box and nothing else, but the bytes depend on the zip:

- data file members that are **stored** are read by range, the tiles' bytes only;
- **deflated** members cannot be, so the data file a tile lies in is staged whole the first time a read needs it.
  The Figshare zips are deflated, and level 0 fills one to three data files that hold nearly all of a zip: the
  first level-0 read of slide 137 takes Data0000.dat (196 MB of the 198 MB zip) and of slide 041 about 696 MB.
  Later reads of that file are local. The larger slides keep level 0 in two files (047, 094, 158, 170, 186) or
  three (093), each staged when a read first needs a tile of it, so a job on those must have the bytes for them.

## Scales

Zoom level k is level 0 reduced by 2^k on the same tile grid (`IMAGE_CONCAT_FACTOR = 1` per level, same tile
size, no overlap), so one level-k tile covers 2^k x 2^k level-0 tiles and a window of whole tiles starts on a
voxel of every level. The array offers levels 1 to 8 as `scales` (`params: {level: k}`), for the raw and for the
label, whose level-k voxel takes the mask pixel under its middle. Levels are offered up to the first whose
Slidedat.ini section breaks that pattern, and up to the factor that divides a tile.

On tissue the stored levels are level 0's block means at exactly the index declared (slide 041, a 2048 x 2048
box: mean absolute difference 2.1, 2.8, 3.4, 3.9 grey values for levels 1 to 4, against 4.0 to 10.5 one voxel
off in any direction). The harness's own check runs on its first crops, and where such a crop is bare glass (JPEG
noise, nothing to match) it drops the scale and reduces that level from level 0 itself, which costs time, not
correctness.

## Limits

- MIRAX slides with overlapping tiles or a position buffer are refused (above).
- Only the zip layout is read: `.mrxs` and its folder as members of the same zip.
- The glass around the tissue is stored as tiles too. Its JPEG noise passes the harness's content filter, so many
  crops of a `region` show background, as with any whole-slide image.
- Only 13 of the dataset's 200 slides are direct files (Figshare ids 034=34649708, 041=34649744, 047=34649735,
  052=34649747, 063=34649726, 093=34649711, 094=34649720, 128=34649723, 137=34649741, 139=34649738,
  158=34649714, 170=34649687, 186=34649729). Pixels were read of slides 041 and 137. The other 11 were opened
  only: each has the same 2131 x 2300 grid, passes the plain-grid checks, and has an `annotated` mask.
