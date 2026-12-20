# tiff-imagej-movie-btrack-coords-points-i1351

Reads the time-lapse movie of the UCL MDCK H2B-GFP lineage deposit on figshare ("MDCK H2B-GFP time-lapse movie
with ground-truth cell lineage trees") and the tables of tracked cell positions made on it. One snippet, two
kinds of array, told apart by the urls:

| urls | array |
|---|---|
| one TIFF | **raw**: the movie as `tyx`, every page a frame |
| the tables and the TIFF (any order, told apart by their first bytes) | **label**: the tables' rows as `tyx` instance points (uint32) on the movie's grid |

The tables are given as a glob over a zip's members
(`<zip url>::BT_object_coords/LinTree_Root_*_Btrack_Object_Coords.txt`) or as single urls; `io.expand` resolves
the glob. A url that is a deflated zip member, or whose first four bytes are not a TIFF's, is a table.

## Raw: an ImageJ stack whose pages are frames

`GFP_GV0800_Pos12_aligned.tif` (2,292,752,329 bytes) is a classic big-endian TIFF written by ImageJ 1.53c:
1194 pages of 1200 x 1600 uint8, uncompressed, each page one strip of 1,920,000 bytes, the first IFD and the page
labels at the start of the file and the other 1193 IFDs together in its last MiB. It is read by range and never
whole: the TIFF is parsed here (no `tifffile`), open reads the two 1 MiB blocks that hold the IFDs and the page
labels, and a read takes the rows of the one page that the box touches. `access` is `chunk`.

The reader takes a single-channel stack of pages of one size and type (8/16/32 bit integers, 32/64 bit floats;
TIFF or BigTIFF, either byte order), uncompressed, each page one run of bytes. It refuses, saying what it found:
compressed or tiled pages, pages of several samples, an ImageJ hyperstack (`channels` > 1, or slices and frames),
a stack whose IFDs lie throughout the file (finding its pages would read more than 16 MiB), and an ImageJ stack
over 4 GB that lies behind one IFD.

**What `t` is: the page index.** Frame `i` of the array is page `i` of the file, and the pages are in the order
the frames were taken. The file says both through its page labels, the names Micro-Manager gave the images when
it saved them, which ImageJ keeps for each page: `img_channel001_position012_time000000000_z000.tif`,
`...time000000001_z000.tif`, ... `...time000001199_z000.tif`. Open reads them and checks that every page has
one, that channel, position and z are the same on all of them, and that the time number increases from page to
page; a page out of order is an error. So the ImageJ header's `slices=1194` is a misnomer and no param is needed
for this file.

**`t` is not the time number of the labels.** The labels count 1200 acquisitions, 0..1199, and the file holds
1194 of them: the numbers **47, 138, 300, 326, 487 and 889** are missing. Page 46 is time 46 and page 47 is time
48; from page 884 on, page `i` is time `i + 6`. The array has no place for the time number, so the frames are
presented in page order, 0..1193, and at those six places two neighbouring frames are 8 minutes apart, not the
4 of the record. The tables count pages too (below).

**`pages_are_frames`.** A stack says that its pages are frames through an ImageJ header with `frames=N`, or
through page labels as above. One that does neither (`slices=N` or no header, and no such labels) makes open
raise with what the header says and the first and last page labels, until the binding sets
`pages_are_frames: true`, on the raw and on a label made on it. Set it where the record says that the stack is a
time-lapse. It is never the way to read a z-stack. Not needed for the tested movie.

**Pixel size**: 1 / XResolution and 1 / YResolution in the unit of the ImageJ header, as ImageJ reads them;
`None` where the header names no unit of length or states one pixel per unit. The tested movie has neither
resolution tags nor a unit: `None` (the record found no pixel size either).

## Label: headerless ID, x, y, t tables on their movie

`GT_detections.zip` holds 25 tables, `BT_object_coords/LinTree_Root_<id>_Btrack_Object_Coords.txt`, one per
lineage tree (named by the ID of its founder cell). A table has no header line; a row is four tab-separated
numbers, **ID, x, y, t**: `27	1052.6168212890625	1101.478271484375	0`. Any other line (a header, other
separators, another number of fields, a value that is not a number) is an error that shows the line.

The label has the movie's shape and all the tables together are one label: frame `i` holds the rows with
`t == i` of every table, each marking one pixel with its ID; every other pixel is 0. Bind the tables together
with the movie they were made on, and pair the label with the raw of that movie. The tables (about 2 MB in the
zip, 6 MB inflated) are fetched and read whole at the first read; `access` is `plane`, since a plane then costs no
bytes and the harness may search one for a mark.

A row marks **row `round(x)`, column `round(y)`**: the tables' x runs down the frame (the 1200 axis) and their y
along it (the 1600 axis), the reverse of the usual naming. What was established on the files (all 25 tables,
138,659 rows; pixels of the GFP movie at pages 20, 100, 200, 310, 400, 600, 1000 and 1150 and the 8 pages either
side of each):

- **x is the row, y the column.** x spans 29.0..1198.75 and y 0.68..1593.71: y does not fit the 1200 rows. On the
  pixels, the mean of the movie in the 3x3 pixels at (row x, column y) is 92..124 on the eight pages, against a
  frame mean of 70..92; at (row y, column x), where that lies inside the frame, it is 71..95, the frame mean
  within 5 grey levels.
  The reader refuses rows that lie outside the frame, with the span of both columns.
- **t is the page index, from 0.** t spans 0..1192. For the rows of a t, the median distance from the row's
  position to the centroid of the bright pixels around it was measured on page `t + d`, d = -8..8. It is least
  at d = 0 or next to it on every page tested, also after the skipped time numbers: at t = 1000 (six numbers
  skipped before it) 2.03 pixels at d = 0, rising evenly to 3.71 at d = -6 and 3.85 at d = +6; at t = 1150, 1.93
  at d = 0 and 3.42 at d = -6. Were t the time number of the page labels, the least would lie at d = -6 there,
  and at -1, -2, -3, -4 and -5 for t = 100, 200, 310, 400 and 600; it lies at 0, 0, 0, -1 and 0 (t = 400: 2.02
  at d = -1, 2.19 at d = 0, 3.57 at d = -4). So frame `i` of the
  label is frame `i` of the raw, both counting pages. A t beyond the movie's last page is an error that names
  both ranges and what the page labels count.
- **The nearest pixel.** The positions are centroids with fractions. Against the centroid of the thresholded
  nucleus under each row (677 rows), the tables' positions lie 0.44 pixels low in the row and 0.31 high in the
  column on average: within a pixel either way, and rounding lands nearer than cutting the fraction. In the test
  crops every marked pixel lies on a nucleus (5x5 mean 80..114 against crop medians of 66..94).
- **IDs are unique across the tables.** The 25 tables hold 661 IDs and none is in two tables, so one label holds
  them all without two cells sharing an ID. The reader checks this at the first read and refuses tables that
  share an ID (they would number their cells each for itself). No ID has two rows in one frame and no pixel of
  a frame gets two IDs; either is an error.

What the label is and is not:

- **Sparse.** The tables hold the cells of 25 lineage trees, 25 marks in frame 0 and 320 in frame 1192, and the
  field holds more nuclei than those (the test crops show unmarked nuclei beside the marked ones). A pixel of 0
  is "not marked", never "no cell here".
- **Frame 1193 is empty.** The tables end at t = 1192; the movie's last page has no row and reads as zeros.
- **The IDs are the tables' own**, the track numbers of the tracker (btrack) whose object coordinates these
  are: an ID is one run of frames (4 of the 661 lack one frame inside their run). They are the cell IDs of the
  deposit's lineage tables (`GT_LBEP.zip`, below) only in part: in 8 of the 25 trees the IDs here are the lineage
  table's cells, each with a row at every frame from the cell's first to its last; in the other 17 some cells of
  the lineage table have no row here, or a track here ends or runs on where the lineage table's cell does not
  (tree 27: IDs 865 and 866 here, cells 975 and 976 there). The record's README
  says the positions are "as located by the segmentation algorithm". The label marks where a tracked nucleus is
  and which track it belongs to; it is not a corrected lineage.

## Not read

- `BF_GV0800_Pos12_aligned.tif`, the brightfield movie, has no URL in the record. It would be read as a second
  raw the same way, if its page labels number the same times (not looked at).
- `GT_LBEP.zip::GT_data_files/LinTree_Root_<id>_Ground_Truth.txt`, the lineage tables (cell ID, first frame,
  last frame, parent ID, root ID, and three more columns that read as the two daughters' IDs and the
  generation): they hold no positions and are not a label array. Their frames are 0..1192 as the detection
  tables' are.

## Params

| param | chosen how |
|---|---|
| `pages_are_frames` | Leave out. Set `true` only when open raises "does not say that they are frames": the error gives the ImageJ header's counts and the page labels, and the record says whether the stack is a time-lapse. |

Nothing here needs `harness describe`: every error names what the file holds (the header's counts, the page
labels, the first bytes of each url, the offending table row and the spans of the columns).

## Limits

- One movie per array; a label needs the movie among its urls for the grid, which costs the same 2 MiB of
  header once per job.
- A read of a box costs the 1 MiB blocks that hold its rows (a 256 x 256 box of this movie: one or two blocks).
- The whole label is held in memory once read (138,659 rows here).
- Tested on one deposit: big-endian uint8 from figshare. Little-endian, 16 bit, BigTIFF and `frames=N` stacks,
  and each refusal, were tried on files written with `tifffile`.
