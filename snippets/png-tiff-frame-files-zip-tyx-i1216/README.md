# png-tiff-frame-files-zip-tyx-i1216

A movie kept as **one picture file per frame**, as one array with a time axis: `tyx`.

Written for TissueAnalyzer / TissueMiner movie folders (Zenodo 22760592, Drosophila wing discs), where a zip
holds per time point a raw projection `Segmentation/<movie>_NNN.png` (or `.tif`) and a folder
`Segmentation/<movie>_NNN/` with `handCorrection.tif` (boundary mask) and `tracked_cells_resized.tif` (cells
coloured by track). `png-zip-grey-glob-krokicki-92` and `tiff-zip-glob-rgb` read such files as z planes of one
time point; this snippet reads them as the frames of a series.

## What it reads

- **urls**: zip member globs (`<zip url>::<glob>`), HTTP directory globs (`<dir url>/::<glob>`), member urls or
  plain urls, in any order and any mix. Together they name the files of **one** series, one file per frame.
- **files**: PNG (grey or RGB, with or without alpha, 8 or 16 bit) and single-page TIFF (grey, or RGB with or
  without alpha; any sample type tifffile decodes), told apart by their first bytes, not their extension.
- **array**: `tyx`, the dtype of the files (`uint32` with `samples: rgb24`), `access` `plane` (a file per frame:
  a box of a frame costs fetching and decoding that frame's file, which is kept for the next box of the same
  frame). `voxel_size_nm` is `None`: see the limits.

`open_array` expands the urls and reads the header of the first frame's file; pixels are read in `read`, one
frame per call (`t` an index; a slice of `t` is also answered, frame by frame).

## Where the frame order comes from

From the number in the names, never from the order of the names (`frame1`, `frame10`, `frame2`) or of the urls:

- where the files have **different names**, the number is the digits that end the file's stem:
  `Ecd_20141010_P2_017.png` is number 17;
- where **every file has the same name**, it is the digits that end the name of the folder that holds the file:
  `Ecd_20141010_P2_017/handCorrection.tif` is number 17.

Frame `i` of the array is the file numbered `first + i`. So a raw and a label whose files carry the same numbers
are the same frames, index for index, which is the pairing rule of such a folder (the label of `<movie>_NNN.png`
is in the folder `<movie>_NNN/`). To make that hold, open refuses:

- a file without such a number, and two files with the same number;
- names that differ in more than the number (a glob that takes two series, e.g. `*/*.tif` over
  `handCorrection.tif` and `tracked_cells_resized.tif`): the error lists the series, with `#` where the number is;
- numbers that are not one run (`0-56, 58-159`): the error lists the runs, and `first` / `last` take one.

The harness checks only that a label and its raw have the same number of frames. That both start at the same
number is the binding's to see: `harness list <glob url>` shows the names of both, and where they differ give
both arrays the same `first` and `last`.

## Params and how each is chosen

None is needed for a grey series or a mask saved as grey or as RGB with equal samples.

- `samples`: what the plane of a **colour** frame is. Absent, it is the one value the three samples share, and
  a frame whose samples differ raises at its read, saying on how many pixels, showing the first and naming the
  choices. `red`, `green`, `blue` take that sample as stored. `rgb24` takes the colour as one number,
  `R*65536 + G*256 + B` (`uint32`), so that every colour is an id and black is 0: for a label painted with a
  colour per object. On a grey file `samples` raises at open.
- `background` (with `rgb24`): colours that are no object, as rgb24 numbers, read as 0 in every frame, e.g.
  `[16777215]` for white lines between cells. Chosen by looking at the label: bind it with `samples: rgb24`
  alone and `harness describe --binding` counts its ids and the components of each (the lines are one id of many
  thin components); where a boundary mask exists, the colour under its pixels is the one.
- `edge_background` (with `rgb24`): `true` reads as 0, in every frame, **every colour that touches the picture's
  edge** in that frame: the colours on its outermost rows and columns, inside any frame of `background` colours
  drawn around the picture (rows and columns that hold nothing else). For a label whose surroundings of the
  sample are filled with colours that are no object and are not the same from frame to frame, so that
  `background` cannot list them. It is the usual clearing of the border, so an object that the picture's edge
  cuts goes with them in the frames where it touches the edge. Chosen when `describe --binding` shows ids that
  cover the picture's surroundings (far more pixels than an object) and whose numbers differ between planes.
- `first`, `last`: frame numbers as the names have them, inclusive; default the lowest and highest. A number no
  file has raises with the numbers there are.

## Zenodo 22760592 (the example binding)

Five movies, each its own raw (their sizes differ): `Ecd_20141010_P2`, `Ecd_20150310_P2`, `Ecd_20150418_P1`
(160 PNG frames each, grey saved as RGB), `Ecd_20150608_P1` (148 TIFF frames) and `Ecd_20161213_F0` (180 TIFF
frames). Every listing has the numbers 000 to the last without a gap, for the raw and both labels.

- `handCorrection.tif`: grey saved as RGB, 0/255, read as stored: the cell boundaries (and the one-pixel white
  frame TissueAnalyzer draws around the picture).
- `tracked_cells_resized.tif`: one colour per cell, the same colour on a cell from frame to frame (seen at
  frames 0 and 1 of two movies), white on exactly the pixels of the boundary mask, and further colours on the
  regions around the tissue. Those regions are one where the tissue lies clear of the picture's edge (movies 1,
  4 and 5 in the frames read) and several where it reaches the edge (movies 2 and 3), each with a colour of its
  own that is not always the same in the next frame. Bound as `samples: rgb24`, `background: [16777215]`,
  `edge_background: true`: an instance label whose id is the track's colour, without the surroundings and
  without the cells the picture's edge cuts (about ten of some 2,000 in frame 80 of movie 3). The id is the
  colour's number; whether it equals a cell id of the movie's TissueMiner database was not checked.

## Limits

- **No voxel size.** A PNG's `pHYs` chunk is a print resolution, and the TIFF frames this was written for carry
  no resolution tags, so `voxel_size_nm` is always `None` and a calibration a TIFF does state is not read. For
  Zenodo 22760592 the pixel size is on the record's page (0.208 µm movies 1-4, 0.196 µm movie 5); frame times
  are in `Segmentation/cumultimesec.txt`, which this snippet does not read.
- **A frame's file is taken and decoded whole**, also an uncompressed TIFF in a stored member: frames are single
  2D pictures (about 1-2 MB here), and a deflated member or a PNG cannot be read in part anyway.
- Every frame must have the first frame's height, width, sample type and kind (grey or colour); one that differs
  raises at its read, naming both files. PNG and TIFF frames may be mixed if they agree in these.
- Not read: palette PNGs and TIFFs, 1/2/4 bit PNGs, MINISWHITE and multi-page TIFFs, frames with a pixel that is
  not opaque, and series numbered anywhere but the end of the stem or of the folder's name
  (`t001_ch0.tif`). Each raises with what the file is.
- No channels and no z: one grey plane per frame. Several series (channels) are several arrays.
- `edge_background` knows the surroundings only by their touching the picture's edge: a region that is no
  object and lies wholly inside the sample (a hole) stays an id, and objects cut by the edge are lost with the
  surroundings. Ids are not checked for being one connected region. In Zenodo 22760592 a few regions inside
  the tissue are several times a cell's size (2,900 to 7,800 pixels in the frames read, cells being a few
  hundred) and stay ids.
