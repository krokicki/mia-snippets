# jpeg-nlm-gt-txt-zip-glob-krokicki-55

A label only. Reads the ground-truth text files that the NLM malaria thin-smear sets keep beside their JPEG
images in one zip, and draws them on the images' grid: filled cell outlines (`Polygon` lines) or cell points
(`Point` lines), as per-image cell numbers or as class ids. The images themselves are read by `jpeg-zip-glob`;
this snippet takes the same urls and the same `glob`, so plane `k` of the label is the annotation of plane `k`
of that raw. No earlier snippet reads this format: `jpeg-yolo-polygons-zip-glob` looks for
`images/` + `labels/` folders and fractions of the image size, `jpeg-zip-glob-points-csv` for one table with a
header for the whole zip.

## The format

```
<dir>/Img/<stem>.jpg      the image
<dir>/GT/<stem>.txt       its annotation
```

A GT file is comma-separated text with no header row:

```
196,5312,2988                                                      line 1: n_cells,width,height
2-1,Parasitized,No_comment,Polygon,12,3017.2,1980.2,2978.75,...    id,class,comment,shape,n_points,x1,y1,x2,y2,...
2-1,Uninfected,No_Comment,Point,1,3570.8,880.9                     (a Point Set file)
```

`x` is the column and `y` the row, in pixels of the image, with fractions. `id` (`2-1`) and `comment` are not
used: the id is a string that is not a number, and the comment is `No_comment` or `No_Comment` in every line
of the files this was written on.

## What it returns

- **URLs.** Each url names one zip: a plain URL or `<outer zip url>::<inner zip member>` (an outer
  `<zip>::<glob>` over several inner zips is expanded). Several zips are concatenated in binding order. This is
  how `jpeg-zip-glob` takes its urls.
- **Planes.** The members matching `params.glob` (`fnmatch`; `*` also crosses `/`), sorted by member name
  within each zip, one per `z` plane; `z` is dropped when there is one image. `glob` matches the **images**,
  not the GT files, so that the order is the raw's. The array is `zyx` (`yx`) on the grid of the first image,
  read from its JPEG frame header.
- **Values.** `label: instance`: a pixel of a cell holds the cell's number, the 1-based position of its line
  among the cell lines of its GT file (file line 2 is cell 1), `uint16`. Numbers restart in every plane and do
  not depend on `classes` or `skip`: a cell that is not drawn keeps its number. `label: class`: the 1-based
  position of the cell's class in `params.classes`, `uint8`. 0 is no cell.
- **`shape: Polygon`.** Each outline is filled: a pixel belongs to it when its centre lies inside the closed
  polygon. Pixel (row `r`, column `c`) spans `[c, c + 1) x [r, r + 1)`, so its centre is `(c + 0.5, r + 0.5)`
  in the file's coordinates. Inside means a nonzero winding number, so a patch that a hand-drawn outline goes
  around twice is still inside (the even-odd rule would cut it out; for an outline that does not cross itself
  the two are the same). Where outlines overlap, the one with the smaller area is on top (the later line when
  areas are equal), so a small cell is not hidden by a large neighbour. The last corner is joined to the
  first; a file that repeats the first corner at the end draws the same.
- **`shape: Point`.** Each point marks the pixel it lies in, `(floor(y), floor(x))`. With `radius: r` every
  pixel whose centre is within `r` pixels of that pixel's centre is marked too, a disc `2r + 1` pixels across,
  cut at the image border; a pixel in reach of several points takes the nearest, the earlier line on a tie.
  Two points in one pixel leave the earlier one. The file gives a point no size: a disc is a **marker**, not
  the cell's extent, and a consumer must not take it for an outline.
- **Region reads.** `read` returns the region it is asked for and draws only the cells that reach into it; a
  region is the same pixels as that cut of the whole plane. A GT file is text and is read whole for any region
  of its plane (the last plane's cells are kept).
- **Access.** `plane`. `open_array` reads each zip's directory and the first image's frame header (the first
  64 KiB of the member, more only when a long EXIF block pushes the header further; no pixel is decoded).
  `read` reads one GT member per plane. The zip is read by range through `io.open`; one that cannot be (a
  deflated inner zip, a server without Range) is staged whole with `io.fetch`.
- **Voxel size.** `None`: neither the GT files nor the JPEGs state one.

## Params and how each is chosen

None of them needs `harness describe`: the record and the zip's member listing (`harness list <zip url>`)
give `glob`, and the snippet's own errors name the rest.

| param | how it is chosen |
|---|---|
| `glob` | the glob of the raw this label pairs with, e.g. `Polygon Set/*/Img/*.jpg`. Anchor it at `Img/`: the folders also hold `Thumbs.db`. |
| `shape` | `Polygon` or `Point`, the fourth field of the cell lines. Without it the error at open names the shapes and classes of the first GT file with their line counts. A set holds one shape; a file with a line of the other raises at read. |
| `label` | `instance` or `class`: what the binding's label is to be (`segmentation_type` instance or semantic). Every line has both. |
| `classes` | the class names to draw, as the files spell them; with `label: class` their order is the id order. From the record's classes; without it the error at open names the classes of the first GT file. |
| `skip` | class names that are left out, for a label of some classes only. |
| `radius` | `Point` only, default 0 (the one pixel). A marker size to be chosen smaller than a cell. |
| `line1_sizes` | only after the error that asks for it: `[width, height]` pairs that line 1 may give besides the image's size. |

## What it does with a file that does not fit

Checked at open (the zip's directory): every image matched by `glob` lies in a folder named `Img` and has
`GT/<stem>.txt` beside that folder. **An image without a GT file raises**, with the count and the first names:
it was not annotated, and an empty plane would say that it holds no cell. Narrow `glob` to the annotated images.

Checked at `read`, on the whole GT file of each plane read, each raising a `ValueError` that names the zip
member and the line:

- **A shape other than `params.shape`**: raises and names the file's shapes and classes with their line
  counts. Nothing of the file is drawn: an array of filled outlines with a few points in it, or the other way
  round, would mix two kinds of label. A shape word other than `Polygon` or `Point` raises too.
- **A class in neither `classes` nor `skip`**: raises and names the file's classes with their line counts, so
  a class the record does not know is found, not dropped.
- **A point count that disagrees with `n_points`** (the line does not hold `2 x n_points` numbers), a
  `Polygon` of fewer than 3 points, a `Point` of other than 1, a count or coordinate that is not a finite
  number: raises.
- **A cell count that disagrees with line 1** (`n_cells` is not the number of cell lines): raises; a file cut
  short is not drawn as far as it goes. `0,<width>,<height>` with no cell lines is an empty plane.
- **A size on line 1 that is not the image's**: raises and names the `[width, height]` to add to
  `line1_sizes`. Line 1 is what says which pixels the coordinates are in, so a mismatch is not ignored by
  default; a pair listed in `line1_sizes` is let through, and the file is then read as pixels of the image.
- **A coordinate outside the image**: raises (also for a file let through by `line1_sizes`). A polygon corner
  may lie on the far edge (`x = width`, `y = height`); a point must lie in a pixel.

Blank lines, a UTF-8 BOM, CRLF line ends, spaces around fields and a trailing comma are accepted.

## Known limits

- The grid is the first image's. The other images' headers are not read (line 1 of each GT file is checked
  against the grid in their place); `jpeg-zip-glob` raises at read for an image of another shape.
- EXIF orientation is not applied (neither does `jpeg-zip-glob`).
- Whether the files count pixel corners or pixel centres from 0 is not stated; the two readings differ by
  half a pixel. Coordinates are used as written, pixel `(r, c)` covering `[c, c + 1) x [r, r + 1)`.
- A comment that holds a comma moves the fields and raises (the shape word is then not in the fourth field).
- A polygon so thin that it holds no pixel centre draws nothing, and its number is then absent from the plane.
- At most 65,535 cells in a file with `label: instance`, 255 classes, `radius` at most 255.
- The checks of a GT file are made when its plane is read, not at open: a zip of many files is not read
  through to open the array. A file that raises fails the reads of its plane only.
- Member names are matched as the zip spells them: `Img`, `GT` and `.txt` in that case.

## Example

`examples/nlm-thin-smear-p-falciparum-rbc-polygons-points.yaml`: the NIH-NLM thin blood smear set of
*P. falciparum* (one zip, 690 MB): 165 images with polygon files and 800 with point files, all 2988 x 5312 RGB.
While testing, every plane of the label arrays was read whole (34,264 outlines and 162,670 points, 74 to 327
cells per file): every outline holds pixels, every pixel's class is its cell's class, region reads equal cuts of
the plane, and on all 165 polygon planes the fill equals an independently written even-odd scanline fill pixel
for pixel (no outline of this set goes around a pixel twice, so the winding rule changes nothing here). 1.1 %
of the outlined pixels lie in two outlines. Three point files give `5312,29888` on line 1 (`line1_sizes` in the
binding). Overlays on the images show outlines and points on the cells, and the images are darker under the
labels than under the same labels moved or mirrored, in those three files as well (the binding's `reasons`). The example binding's `snippets_commit` is the commit before this
snippet's own (a binding cannot name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
