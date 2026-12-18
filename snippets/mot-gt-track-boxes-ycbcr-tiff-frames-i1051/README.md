# mot-gt-track-boxes-ycbcr-tiff-frames-i1051

Reads **one sequence of a MOT (Multiple Object Tracking) folder**: its track table `gt/gt.txt` as a label stack
of filled boxes, one z plane per frame, each box holding its track id; and, where the frames are YCbCr TIFFs
that tifffile does not decode, the frames themselves as the raw.

It was written for issue 1051, the LiveCellTrack preview (Mendeley `cgwcpz34mr`), one zip of 20 sequences:

```
Cell_imaging/HeLa/data/<sequence>/           x10   Burst1_A1_1_VesselID-29_0-1, ...
    gt/gt.txt                                      1093 to 3845 lines
    img1/00001.tiff ... 00050.tiff                 346 x 468, YCbCr 2x2 subsampled, PackBits (written by ffmpeg)
Cell_imaging/scratch_wound/data/<sequence>/  x10   C2_3, C2_4, ..., F2_5
    gt/gt.txt                                      6052 to 15221 lines
    img1/00001.tif ... 00100.tif                   400 x 294 (F2_1 and F2_5: 424 x 294), RGB with equal samples
```

No snippet read the tables. The draft binding read the HeLa frames with `tiff-rgb-zip-sizes-glob-i412`, which
opens them (with `size` it reads no file at open) and refuses them at the first read (`photometric YCBCR`);
`harness smoke` reads its patch from the first raw only, so the draft passed it. tifffile raises on these files
(`chroma subsampling not supported with PACKBITS`), so no snippet built on its decoder reads them.

## The urls decide what is read

- **The table and the frames**: the label. One url that stands for the table (`<zip url>::<sequence>/gt/gt.txt`)
  and the urls of the frames, in either order. The frame urls are the urls of the raw entry the label pairs
  with, unchanged, e.g. the glob `<zip url>::<sequence>/img1/*.tif`.
- **The frames alone**: the raw (YCbCr frames only, see below).

A file whose name ends in `.tif` or `.tiff` is a frame, any other file is the table. No frame, or more than one
other file, raises with what the urls stand for. A glob that matches nothing raises with the container's folders
of `.tif`, `.tiff` and `.txt` files and their counts, which are the sequences to choose from. Globs are
`fnmatch` patterns over the members of a zip or the names of an HTTP directory (`io.expand`); anchor them at the
sequence's `img1` folder (this zip also holds `__MACOSX/.../img1/._00001.tif` sidecars, which a bare `*.tif`
would match).

There are no params.

## The label

`gt.txt` is text without a header, one box per line, the cells separated by a comma (the scratch-wound tables
put a space after it, the HeLa tables do not):

```
<frame>,<id>,<bb_left>,<bb_top>,<bb_width>,<bb_height>,<conf>,<x>,<y>,<z>
1,1,40.26,87.25,23.67,25.5,1,-1,-1,-1
1, 4528, 26.42, -7.89, 25, 25, 1, -1, -1, -1
```

- **Planes.** `zyx`, one plane per frame file, in the order of the frame urls (a glob's files sorted by name):
  the order in which `tiff-grey-rgb-zip-glob-i400` and this snippet's raw stack the same urls. z is there for a
  single frame too.
- **`<frame>`** is the number in the name of a frame file: `00001.tif` is frame 1. A line goes on the plane of
  the file with its number, so the label does not depend on where the numbering starts or on gaps in it. A
  frame file whose name is no number raises, and so do two files with one number. A line whose frame has no
  file raises with the frames that have none and the numbers the files have: every line must be on a plane.
  A frame without lines is a plane of background.
- **Box.** `bb_left`, `bb_top` are the left and upper edge in pixels of the frame, x across (columns) and y down
  (rows), from 0 at the top left corner of the image; the box reaches `bb_width` to the right and `bb_height`
  down. The numbers are fractional. A pixel belongs to a box when its centre lies inside: column `c` when
  `bb_left <= c + 0.5 < bb_left + bb_width`, row `r` likewise. That the edges count from 0 is what the tables
  show: over the ten HeLa tables `bb_left` and `bb_top` go down to 0.00 and `bb_left + bb_width`,
  `bb_top + bb_height` up to 468.01 and 346.01 on frames 468 wide and 346 high. A box that reaches over the edge
  of the plane keeps its part on the plane (the scratch-wound boxes are 25 x 25 around a cell's centre point, and
  the centres go up to the edges). A box that holds no pixel of the plane raises: the table is then not of
  these frames. A width or height of 0 or less raises.
- **Values.** A box is filled with its line's `<id>`, the track id, so a cell keeps its value through the planes:
  an instance label along z. `uint16`, or `uint32` when an id of the table is above 65535. The ids are not
  renumbered: the scratch-wound tables use ids from one numbering of the whole dataset (4528 to 6580 in C2_4).
  An id must be a whole number from 1; a detection table (id -1) raises.
- **Overlap.** Where boxes of one frame overlap, a pixel takes the box whose **centre is nearest** to the
  pixel's centre. Each box keeps the part around its own centre, and the result does not depend on the order of
  the lines. This matters here: a frame of C2_4 has 89 to 168 boxes of 25 x 25 on confluent cells, and they
  cover each other widely. Of boxes at the same distance the smaller one stays, and of those the one on
  the later line.
- **`<conf>`** must be 1 on every line, as in all 20 tables. In MOT ground truth another value marks a box
  that is not to count; which of those to draw is not decided by this snippet, so such a table raises with its
  values and their counts. The cells after `<conf>` (-1, -1, -1 here) are not read. A line has 7 to 10 cells, the
  same number on every line; a header line or a word raises with the line.
- **Grid.** The table states no image size. Height and width are read from the TIFF header of the first frame
  file (any TIFF tifffile opens; nothing is decoded), which is the size the frames' reader takes. The sequences
  of one set do not all share a size (F2_1 and F2_5 are 424 x 294, the other scratch-wound sequences 400 x 294),
  so the size is not a param.
- **Array.** Access `plane`: the boxes are in memory after open, and a region is painted from the boxes that
  touch it. `voxel_size_nm` is `None` (neither the table nor the frames state a pixel size).

## The raw

For frames in the one layout met here that tifffile does not decode: a **single-page 8-bit YCbCr TIFF**
(photometric 6, three samples a pixel, interleaved) with **subsampled chroma**, in **PackBits or uncompressed
strips**, as ffmpeg's TIFF encoder writes it (`Software: Lavc58.18.100`). The HeLa frames are such files,
subsampled 2 x 2, in strips of 12 rows.

- **Values.** `zyx` `uint8`, each frame its **luma samples as stored**. A strip is unpacked into its data units,
  each the luma samples of a block of pixels followed by the one Cb and the one Cr the block shares (TIFF 6.0
  section 21), and the luma samples are put back in their rows. Nothing is computed from them.
- **Grey only.** The luma is the whole picture only where the chroma says no colour. Every chroma sample of the
  strips that are read must be the neutral code (the black of Cb and Cr in the file's `ReferenceBlackWhite`, 128
  here and by default); otherwise the read raises with the counts and the ranges of Cb and Cr. The snippet does
  not convert YCbCr to RGB. The tested frames are grey: Cb and Cr are 128 at every sample of the 12 frames
  looked at (the first frame of each of the ten sequences and two later ones).
- **Not rescaled.** The files' `ReferenceBlackWhite` says luma 15 is black and 235 white, which is what ffmpeg
  always writes; the luma of these frames spans 0 to 249. A viewer built on libtiff shows
  `(Y - 15) * 255 / 220`, clipped (495 pixels of the first frame are below 15 or above 235). The stored values
  lose nothing, and a reader does not normalise, so they are returned as they are.
- **Access** `plane`: one file per plane. A stored member or a plain file is read by range, a deflated member
  (these are) is staged whole; either way only the strips that hold the rows asked for are unpacked. Every frame
  read is checked against the first frame's height and width.
- **What it refuses**, saying what the file holds: several pages, another photometric (grey and RGB frames are
  `tiff-grey-rgb-zip-glob-i400`'s; the scratch-wound sequences are read by it), a planar or tiled layout, a
  compression other than none or PackBits (a JPEG-compressed YCbCr TIFF is decoded by tifffile and is other
  snippets'), a subsampling factor other than 1, 2 or 4.

## Choosing the urls

Nothing has to be known beforehand, and nothing has to be asked of `harness describe`. The sequences are the
folders that hold `gt/gt.txt` and `img1/`; `harness list <zip url>` names them, and so does the error of a glob
that matches nothing. Bind one sequence per raw entry (the frames of different sequences are different movies)
and its `gt.txt` with the same frame urls as the label. Which reader takes the frames is said by the error of
this snippet's raw form: it reads the YCbCr frames and names what the others are.

## What open and read cost

- **Label, open:** the table (45 kB to 771 kB here, deflated in the zip), the zip's directory, and the first
  frame for its header (a deflated member is staged whole: 49 kB to 353 kB here). **Read:** nothing.
- **Raw, open:** the first frame. **Read:** the files of the planes asked for.

## Known limits

- The labels are **filled rectangles**, not outlines of cells. A HeLa box bounds a cell and includes the
  background in its corners; a scratch-wound box is a 25 x 25 square around a cell's centre point and says
  nothing of the cell's extent.
- Two lines of one frame with the same box are indistinguishable on the plane: the later line's id fills it. E2_6
  has 75 such pairs and E2_2 two (two tracks at one spot); every id of every table still appears in its label.
- A track id may be on two boxes of one frame (51 times in C2_4): both are filled with it.
- The grid is the first frame's. A later frame of another size is not noticed by the label; the frames' reader
  refuses it when it reads it.
- The label's plane order is the raw's only while the frame urls are the raw's. The harness compares shapes,
  not names.
- A frame number is the whole file name without its extension. Names with a prefix (`frame_00001.tif`) raise.
- Only the neutral-chroma case of YCbCr is read. Chroma subsamplings other than 2 x 2 were tested on files made
  with ffmpeg, not met in a dataset.

## Example

`examples/mendeley-cgwcpz34mr-livecelltrack.yaml`: one sequence of each set. Raw 0 is the scratch-wound sequence
C2_4 (`tiff-grey-rgb-zip-glob-i400`, `zyx` 100 x 400 x 294 `uint8`) and raw 1 the HeLa sequence
Burst1_A1_1_VesselID-29_0-1 (this snippet, `zyx` 50 x 346 x 468 `uint8`); labels 0 and 1 are their `gt.txt`
(this snippet, `uint16`): 13217 boxes of 333 tracks, and 1964 boxes of 40 tracks.

What was checked:

- `harness smoke` on the example: ok, shapes as above, 1,229,444 bytes fetched from an empty cache; the two warnings
  are that the record gives no dtype for a table. `harness crop --n 6` and `harness preview`: three crops from each raw, none
  rejected for content or for missing labels; in the overlays the HeLa boxes frame single cells and the
  scratch-wound label covers the cell sheet and leaves the wound empty.
- The label, on all 20 tables of the zip with the real first frame of each sequence: equal at every pixel to an
  independent rasterisation written pixel by pixel; every id of a table is in its label; every line's box
  shows its id except the repeated boxes named above. Read through 150 random regions (single indices, negative
  indices, steps, reversed and empty ranges) against the same part of the whole array.
- The raw, on 12 HeLa frames: equal to the luma plane that ffmpeg decodes from the same file, as a deflated
  member and as a stored one; libtiff (`tiff2rgba`) shows the same picture, R = G = B =
  `(Y - 15) * 255 / 220` truncated and clipped. On files written by ffmpeg with chroma subsampled 2x2, 2x1,
  1x1, 4x4, 4x1 and 1x2, at even and odd sizes down to 5 x 3, PackBits and uncompressed: equal to the luma that
  went in, and a frame with colour raises.
- Every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
