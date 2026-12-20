# tiff-imagej-movie-ilastik-track-points-i1257

Reads the time-lapse movies of BioStudies S-BIAD2275 ("Single cells can resolve graded stimuli") and the
ilastik tracking tables made on them. One snippet, two kinds of array, told apart by the urls:

| urls | array |
|---|---|
| one TIFF | **raw**: the movie as `tyx`, every page a frame |
| a CSV and a TIFF (either order, told apart by their first bytes) | **label**: the table's tracked objects as `tyx` instance points (uint32) on the movie's grid |

## Raw: a multi-page TIFF movie

A single-channel stack of pages of one size and type (8/16/32 bit integers, 32/64 bit floats; TIFF or BigTIFF,
either byte order), stored in strips, uncompressed or PackBits. Frame `i` is page `i`. The TIFF is parsed here
(no `tifffile`), so that open reads the IFDs and nothing else. The deposit holds two layouts:

- **ImageJ stacks** (`Main15Rep*`: big-endian, uncompressed, the pixels in one run and every IFD together at the
  end of the file). Read by range: open costs the 2 or 3 MiB that hold the header and the IFDs, a read the rows of
  the one frame that the box touches. `access` is `chunk`.
- **Stacks with an IFD after every page** (`Main20Rep*`: little-endian, 32 PackBits strips of 16 rows a page, no
  ImageJ header; what MATLAB's `imwrite(..., 'WriteMode', 'append')` writes). The record calls them uncompressed;
  they are not. A TIFF has no index of its pages: each IFD holds the offset of the next, so finding the pages of
  such a file reads a block of every MiB of it. Open notices that (the walk passes 16 MiB of IFD blocks) and takes
  the file whole with `io.fetch`: **1.33 GB for each Main20Rep Nuclei or ERKKTR movie**, 74 MB for an OptoFGFR
  one. `access` is `file`; reads then unpack the strips under the box from disk. The nine Main20Rep stacks are
  8.2 GB together, more than a 5 GB job may fetch, so one binding cannot hold all of them.

**Frame order.** The frames are the pages in file order. For the ImageJ stacks the file says so: the header says
`frames=1700` and every page carries a label with its position (`c:1/2 t:1/1700 - Stage2 "pos331"`,
`t:2/1700`, ...), which open checks against the page order (a label out of order is an error). The OptoFGFR stacks'
labels are `slice:2`, `slice:8`, `slice:14`, ...: increasing, checked the same way. The Main20Rep stacks carry no
labels; their page order is the order in which the pages were appended, and the table made on the Nuclei movie
agrees with it frame by frame (below).

**`pages_are_frames`.** A stack says that its pages are frames only through an ImageJ header with `frames=N`.
The OptoFGFR stacks say `slices=105` (they were saved as a substack), and the Main20Rep stacks say nothing. For
these open raises, with what the header says and the first page labels, until the binding sets
`pages_are_frames: true`. Set it where the record or the study says that the stack is a time-lapse; here the
study page describes every raw stack as a time-lapse. It is never the way to read a z-stack. An ImageJ hyperstack
(`channels` > 1, or slices and frames) is refused.

**Pixel size**: 1 / XResolution and 1 / YResolution in the unit of the ImageJ header, as ImageJ reads them. `None`
where the header names no unit of length (`unit=pixel`, no header) and where it states exactly one pixel per unit:
the Nuclei and ERK stacks say `unit=micron` with a resolution of 1, which is ImageJ's pixel width of an image that
was never calibrated (the study gives no pixel size; 20x on an EMCCD is not 1 µm).

## Label: an ilastik tracking table on its movie

`Main<NN>Rep_StagePos<k>_NucleiIDs.csv` is ilastik's tracking export of the nuclei movie
`Main<NN>RepStagePos<k>_Nuclei.tif`: one row per object per frame, 48 columns. Four are read, by name: `frame`,
`trackId`, `Center_of_the_object_0`, `Center_of_the_object_1`. A table without them is refused at open with the
columns it has (only the header line is read at open). The label has the movie's shape; frame `i` holds the rows
with `frame == i`, each marking one pixel, **column `Center_of_the_object_0`, row `Center_of_the_object_1`**, with
its `trackId`; every other pixel is 0. Bind the table together with the movie it was made on, and pair the label
with the raw of that movie.

What was established on the files (all five tables; pixels of the three movies in the example binding):

- **Axis order and frames, from the pixels.** The table states each object's bounding box and maximum intensity.
  With index 0 as the column and index 1 as the row, the maximum of page `frame` inside the box is exactly
  `Maximum_intensity_0` for 97 to 99% of the rows of seven frames spread over each movie (Main15Rep StagePos1 and
  2, Main20Rep StagePos1); with the axes swapped for 1 to 6%, on page `frame - 1` or `frame + 1` for at most 3%.
  So `_0` is x, `_1` is y, and `frame` is the 0-based page. The movies have as many pages as their tables have
  frames (1700, 1700, 2516).
- **Which centre.** `Center_of_the_object_0/1` (whole pixels) is set on every row and no two rows of a frame share
  a pixel. `Object_Center_0/1` is the same point with a fraction (its floor is `Center_of_the_object` on every row
  where it is set) but is `0, 0` on the rows ilastik resolved out of a merged detection (`mergerLabelId` ≠ 0:
  1,934 to 3,930 rows in four of the tables), so it is not used.
- **Rows of no track.** `trackId` starts at 2. Two tables (Main20Rep StagePos2 and 3) hold rows with `trackId` and
  `lineageId` -1 (519 and 754 rows, at most 3 a frame): objects that ilastik assigned to no track. They are a
  third of the size of a tracked nucleus (median 120 to 132 pixels against 407 to 439), dimmer, mostly present for
  a single frame, and only 1 to 3% of them lie within 5 pixels of a tracked object in the neighbouring frames:
  detections the tracker rejected, not nuclei that lost their track. They are left unmarked (any `trackId` below 1
  is), since they have no id to mark.
- **Refused**, when the table is read: a table whose last frame is not the movie's last page or that has a frame
  without rows (it is of another movie, or a blank frame would claim that there are no nuclei), a centre outside
  the frame, a `trackId` on two rows of one frame, two tracked rows in one pixel. None occurs in the five tables.

The table has no index of its frames, so it is fetched whole (40 to 66 MB) at the first read of the label and
held; `access` is `plane`, as a plane then costs no bytes and the harness may search it whole. Of the movie the
label needs only the shape: for an ImageJ stack its header, for a Main20Rep stack the whole file, which the raw
of the same binding has fetched already.

The label images that `labelimageId` refers to are not deposited, so the label is points, not masks.

## Limits

- One channel, one page per frame. No tiles, no compression but PackBits, no predictor, no hyperstacks.
- A file whose IFDs are spread through it is fetched whole, whatever its size.
- ImageJ's one-IFD layout of stacks over 4 GB is read as ImageJ reads it (the images follow the first), but was
  not met in the tested files.
- Tested over plain https; zip members were not tried.
