# napari-class-points-csv-tiff-zip-planes-i854

A label only. It reads one **napari points table** that annotates a stack of pictures, and draws its points as a
class label on the grid of that stack: one single-page TIFF member of a zip per plane.

```
index,axis-0,axis-1,axis-2,label
0,0.0,60.95015081955989,440.0045311472697,round
1,0.0,78.89577020661208,449.5755281536977,round
```

- The **url** of the label is the table (CSV, comma-separated, a first line of column names, one point per line).
- `images` are the urls of the picture array, as its binding lists them, and `key` is that array's key. The label
  is `zyx` with one plane per chosen member, in the order of the members' numbers, which is the order
  `tiff-zip-staged-glob-krokicki-53` gives the same urls with the same key: plane k of the label lies on plane k of
  that array. With one picture there is no z axis (`yx`), as that reader has it.
- A point marks **one pixel**, with the 1-based position of its class in `classes`; every other pixel is 0
  (`uint8`, a semantic label). Background means "no point here", not "no cell here".

Written for BBBC054 (LPS-activated mouse microglia, `Replicate1annotation.csv` on the 60 members
`Replicate 1/IMG_20x_<n>.tif` of `Replicate_1.zip`).

## What the columns mean

The columns are placed by name. `index` is not used. The table must have exactly the three coordinate columns
`axis-0`, `axis-1`, `axis-2`; every other column is a feature column, one of which holds the class.

| column | meaning | how it is known |
|---|---|---|
| `axis-0` | the **number of the picture**, written as a float: `12.0` is the member whose key is 12 (`IMG_20x_12.tif`) | measured, below |
| `axis-1` | the row (y), in pixels | napari's order of data coordinates, and measured |
| `axis-2` | the column (x), in pixels | the same |

Coordinates are napari data coordinates: a whole number is the centre of a pixel, so a point marks the pixel
`(floor(axis-1 + 0.5), floor(axis-2 + 0.5))`. This is napari's convention and not a param. Rounding and flooring
differ by at most one pixel, which cells some twenty pixels across do not tell apart.

### How axis-0 was settled (BBBC054)

The deposit does not say how `axis-0` (0.0 .. 59.0) maps to the 60 files `IMG_20x_0.tif` .. `IMG_20x_59.tif`: by
number, or by position in the name order as text (0, 1, 10, 11, ...). The pixels say it is the number.

For each of the 60 values of `axis-0`, its points were laid on each of the 60 pictures and the local contrast under
them was averaged (the standard deviation in a 9 x 9 window, as a z-score within the picture; the cells are
textured and the background is flat):

- on the picture whose **file number** is the value: 0.71 on average, at least 0.39;
- on any other picture: 0.02 on average, at most 0.30;
- on the picture at that **position in name order as text**: 0.04 on average (it is the same picture for 0 and 1
  only);
- for all 60 values the best of the 60 pictures is the one with that file number. Mean brightness under the points
  gives the same 60 of 60.

With axis-1 and axis-2 exchanged the points that still fall inside read 0.05, so axis-1 is the row and axis-2 the column, as napari
writes them. The BBBC054 page calls axis-1 x; the file does not agree with it.

So a row belongs to the picture whose number its `axis-0` holds, and the snippet joins them by that number, not by
position: a binding of fewer pictures, or a set with a gap in its numbers, cannot shift the planes. It is refused
instead (see the limits).

## Params

All are chosen from this snippet's own errors; none needs `harness describe`.

| param | how it is chosen |
|---|---|
| `images` | The picture array's `urls`, copied: `<zip url>::<member or glob>` (fnmatch; `*` also crosses `/`). Members are chosen as `tiff-zip-staged-glob-krokicki-53` chooses them, macOS AppleDouble copies (`__MACOSX/`, `._*`) passed over. All must be in one zip. A glob that matches nothing raises with the zip's folders, file counts and first names. |
| `key` | The picture array's `key`, copied: a regular expression searched in each member's name whose one group (or whole match) is the digits of the picture's number, e.g. `IMG_20x_(\d+)\.tif$`. Without it the error lists the chosen members. A member without a number, or a number two members share, raises. |
| `class_column` | The feature column that holds the class as text. Without it, or with a name the table lacks, the error lists the feature columns with their values and row counts. |
| `classes` | The values of that column in the order of their ids: the first is 1. Without it, or when the column holds a value the list lacks, the error lists the column's values with their row counts; take the names from there, not from a deposit's page (BBBC054's page says "stratified", its file `ramified`). A class the list has and the table lacks keeps its id and marks no pixel. At most 255. |
| `outside` | `error` (default), `clip` or `drop`: what becomes of a point whose pixel is outside its picture. The default raises with the number of such points by their distance past the edge, the farthest one and the ranges of axis-1 and axis-2. `clip` marks the point on the edge pixel nearest to it; `drop` leaves it out. |
| `margin` | Needed with `clip` or `drop`, and only then: the farthest past an edge, in pixels, at which a point is still clipped or dropped. A point farther out raises, because a table far outside its pictures is on another grid. The default error names the number that takes every point. |

### Points outside the picture (BBBC054)

51 of the 58,186 points round to a pixel outside the 1080 x 1280 picture: 31 by 1 pixel, 10 by 2, 6 by 3, 1 by 4,
1 by 5 and 2 by 6 (axis-1 runs -3.65 .. 1080.26, axis-2 -5.65 .. 1284.05). napari lets a point be placed off the
image, and these are cells cut by the picture's edge: the standard deviation of the 9 x 9 window at the edge pixel
nearest to them has a median of 5092 grey levels, against 4221 under the points inside and 2169 at random edge
pixels of the same pictures, and 44 of the 51 lie above that last median. The example binding therefore sets `outside: clip` with `margin: 6`, which
keeps every annotated cell. `drop` with the same margin leaves 58,070 marked pixels instead of 58,121.

## What is read

At open: the table whole (3.2 MB here), the zip's directory (a tail read, or nothing when the zip is already
staged), and **one picture**, the first in plane order, for the height and width every plane has. These files
keep their TIFF tags behind the pixels in a deflated member, so a header costs its member (2.6 MB); when the
picture array's reader has staged the zip the member comes from that file and costs no bytes (the label alone,
with nothing staged, costs 6.2 MB). No pixel is decoded.
From a server that ignores Range the zip is staged whole, the file `tiff-zip-staged-glob-krokicki-53` stages.

`read` draws the points of the region it is asked for from the table held in memory. `access` is `plane`.

## Limits

- **One picture is measured.** The grid is the first picture's height and width. The picture array's reader
  refuses a set of pictures of several sizes, and the harness refuses a label whose shape is not its raw's.
- **The table and the pictures must name the same pictures.** A value of `axis-0` without a picture, or a picture
  without a row, raises with both lists. A stack in which some pictures carry no point is not read by this
  snippet.
- **Two points in one pixel** are one mark when they have the same class (BBBC054 has 65 such pixels, 62 of them
  the same coordinates twice). With different classes they raise: the snippet does not choose between two.
- **`axis-0` must be a whole number** and every coordinate a number; a row that is not raises with its line.
- **A point is a pixel, not a cell.** The table states a position and no extent.
- **No voxel size.** The table states none. The TIFFs carry a MetaMorph calibration (`UIC1tag`: XCalibration and
  YCalibration 0.65 um, SpatialCalibration on); this label does not read it.
- Pictures are single-page TIFF members of one zip. A multi-page member raises: there `axis-0` would count pages.
- A table with two or four `axis-` columns (one picture, or a stack of volumes) is not read.
