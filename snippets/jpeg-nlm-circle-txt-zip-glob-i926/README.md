# jpeg-nlm-circle-txt-zip-glob-i926

A label only. Reads the annotation text files that the NLM malaria thick-smear sets keep, in a folder tree
parallel to their JPEG images, in one zip, and draws them on the images' grid: each `Circle` line as the filled
disc of its own radius, each `Polygon` line filled, as per-image object numbers. The images themselves are read
by `jpeg-zip-glob`; this snippet takes the same urls and the same `glob`, so plane `k` of the label is the
annotation of plane `k` of that raw.

`jpeg-nlm-gt-txt-zip-glob-krokicki-55` reads the same line format for the thin-smear sets, but looks for
`GT/<stem>.txt` beside an `Img/` folder and accepts only `Polygon` and `Point` lines, one shape per array. This
set has parallel trees, annotation names that drop the underscore of the image name, and `Circle` lines with a
few `Polygon` lines among them in the same files.

## The format

```
<a>/All_PvTk/<patient>/<stem>.jpg           the image          (image_folder: All_PvTk)
<a>/All_annotations/<patient>/<stem>.txt    its annotation     (annotation_folder: All_annotations)
```

The annotation of an image is the member whose path is the image's with `image_folder` replaced by
`annotation_folder` and the extension by `.txt`. Where there is no such member, it is the one whose name is the
stem **without its underscores**: `All_PvTk/PvTk21/20190502_110341.jpg` is annotated by
`All_annotations/PvTk21/20190502110341.txt`.

An annotation file is comma-separated text with no header row:

```
17,4032,3024                                              line 1: n,width,height
8-1,Parasitized,No_Comment,Circle,2,2180,1320,2227,1320   id,class,comment,Circle,2,centre x,centre y,x,y of a point on the circumference
3-2,Parasitized,No_comment,Polygon,8,1627,1401,1690,1408,...   id,class,comment,Polygon,n_points,x1,y1,x2,y2,...
```

`x` is the column and `y` the row, in pixels of the image **as stored** (the JPEG frame header's width and
height; EXIF orientation not applied). A circle's radius is the distance from its centre to its second point.
`id` and `comment` are not used: the id is a string that is not a number and is not unique within a file.

## What it returns

- **URLs.** Each url names one zip: a plain URL or `<outer zip url>::<inner zip member>` (an outer
  `<zip>::<glob>` over several inner zips is expanded). Several zips are concatenated in binding order. This is
  how `jpeg-zip-glob` takes its urls.
- **Planes.** The members matching `params.glob` (`fnmatch`; `*` also crosses `/`), sorted by member name
  within each zip, one per `z` plane; `z` is dropped when there is one image. `glob` matches the **images**, not
  the annotation files, so that the order is the raw's. The array is `zyx` (`yx`), `uint16`, on the grid of the
  first image, read from its JPEG frame header.
- **Values.** A pixel of an object holds the object's number: the 1-based position of its line among the object
  lines of its annotation file (file line 2 is object 1). Numbers restart in every plane and do not depend on
  `classes` or `skip`: an object that is not drawn keeps its number. 0 is no object.
- **Circle.** The filled disc of the circle's own radius: a pixel belongs to it when its centre is no further
  from the circle's centre than the radius. Pixel (row `r`, column `c`) spans `[c, c + 1) x [r, r + 1)`, so its
  centre is `(c + 0.5, r + 0.5)` in the file's coordinates. A disc that reaches past the image border is cut
  there. A circle too small to hold a pixel centre (radius under 0.71, a radius of 0 included) marks the pixel
  its centre lies in. The disc is the circle the annotator drew around a parasite: a rough extent that holds
  the parasite with a margin, not its outline.
- **Polygon.** The outline is filled: a pixel belongs to it when its centre lies inside the closed polygon (a
  nonzero winding number). The last corner is joined to the first; a line that repeats its first corner at the
  end, as the lines of the example do, draws the same.
- **Overlaps.** Where shapes overlap, the one with the smaller area is on top (the later line when areas are
  equal), so a small object is not hidden by a large neighbour.
- **Region reads.** `read` returns the region it is asked for and draws only the objects that reach into it; a
  region is the same pixels as that cut of the whole plane. An annotation file is text and is read whole for
  any region of its plane (the last plane's objects are kept).
- **Access.** `plane`. `open_array` reads each zip's directory and the first image's frame header. `read` reads,
  for each plane, its annotation member and, the first time, the start of its image up to the frame header (32
  KiB of the inflated member at a time: the header lies 23 to 80 KB into the example's files, behind an EXIF
  thumbnail). No pixel of an image is decoded. The zip is read by range through `io.open`; one that cannot be
  (a deflated inner zip, a server without Range) is staged whole with `io.fetch`.
- **Voxel size.** `None`: neither the annotation files nor the JPEGs state one.

## Params and how each is chosen

None of them needs `harness describe`: the record and the zip's member listing (`harness list <zip url>`) give
`glob`, and the snippet's own errors name the rest.

| param | how it is chosen |
|---|---|
| `glob` | the glob of the raw this label pairs with, e.g. `NIH-NLM-ThickBloodSmearsPV/All_PvTk/*/*.jpg`. End it in `.jpg`: the image folders also hold `Thumbs.db`. |
| `image_folder` | the folder name in the images' paths that the annotations' paths replace (`All_PvTk`). Without it, or without `annotation_folder`, the error at open gives the first image's name and, for each of its folders that has a sibling holding `.txt` files under the same sub-folders, those siblings: `{'All_PvTk': ['All_annotations']}`. |
| `annotation_folder` | the folder name that replaces it (`All_annotations`); from the same error. |
| `classes` | the class names to draw, as the files spell them (`[Parasitized]`). From the record's classes; without it the error at open names the classes and shapes of the first annotation file with their line counts. |
| `skip` | class names that are left out, whatever their shape, for a label of some classes only. |

## What it does with a file that does not fit

Checked at open (the zip's directory):

- **An image without an annotation file raises**, with the count, the first names and the folders beside the
  image's that hold `.txt` files: it was not annotated, and an empty plane would say that it holds no object.
  Narrow `glob` to the annotated images.
- **An image with two annotation files** (`<stem>.txt` and the stem without underscores), or **two images
  with one annotation file**, raises: which belongs to which is not known.
- **An image whose path does not hold `image_folder` exactly once** raises and lists its folders.

Checked at `read`, on each plane read, each raising a `ValueError` that names the zip member and the line:

- **An image of another size than the first** (its frame header): raises; the array has one grid.
  `jpeg-zip-glob` raises for the same image.
- **A size on line 1 that is not the image's stored width and height**: raises. Line 1 is what says which
  pixels the coordinates are in. A file written on the EXIF-rotated view of a photo (width and height swapped)
  is refused here and not drawn transposed.
- **An object count that disagrees with line 1**: raises; a file cut short is not drawn as far as it goes.
  `0,<width>,<height>` with no object lines is an empty plane.
- **A class in neither `classes` nor `skip`**: raises and names the file's classes and shapes with their line
  counts, so a class the record does not know (the NLM sets also mark white blood cells) is found, not dropped.
- **A line of a class in `classes` that is neither a `Circle` of 2 points nor a `Polygon` of 3 or more** (a
  `Point`, say): raises and names the file's shapes; a class this snippet cannot draw goes in `skip`.
- **A point count that disagrees with `n_points`**, a count or coordinate that is not a finite number: raises.
- **A circle whose centre lies outside the image, a polygon corner outside it**: raises (a corner may lie on
  the far edge, `x = width`, `y = height`). A circle's second point only gives the radius and may lie anywhere.

Blank lines, a UTF-8 BOM, CRLF line ends, spaces around fields and a trailing comma are accepted.

## Known limits

- The grid is the first image's; an image of another size raises when its plane is read, not at open.
- EXIF orientation is not applied (neither does `jpeg-zip-glob`): the label is on the stored pixel grid, which
  is what the annotation files of the example are written on.
- A disc is the annotator's circle, not a segmentation: it holds the parasite and some background, and two
  circles drawn around neighbouring parasites overlap.
- Whether the files count pixel corners or pixel centres from 0 is not stated; the two readings differ by half
  a pixel. Coordinates are used as written, pixel `(r, c)` covering `[c, c + 1) x [r, r + 1)`.
- Only `Circle` and `Polygon` lines are drawn. There is no class-id (semantic) output: the example has one
  class.
- A comment that holds a comma moves the fields and raises.
- A polygon so thin that it holds no pixel centre draws nothing, and an object wholly covered by smaller ones
  leaves no pixel; its number is then absent from the plane (neither happens in the example).
- At most 65,535 objects in a file.
- The checks of an annotation file are made when its plane is read, not at open: a zip of thousands of files is
  not read through to open the array. A file that raises fails the reads of its plane only.
- Member names are matched as the zip spells them, `.txt` in lower case; only underscores are left out when
  the stems differ.

## Example

`examples/nlm-thick-smear-p-vivax-parasite-circles.yaml`: the NIH-NLM thick blood smear set of *P. vivax* (one
zip, 4.98 GB, every member deflated): 3,014 smartphone photos of 150 patients, each with one annotation file.
What was read on the whole set while testing, not on one file:

- **Images.** The frame headers of all 3,014 JPEGs give 4032 wide, 3024 high, 8 bit, three components. Their
  EXIF orientation is 8 in 3,013 files and 6 in one (`PvTk4/20190410_170828.jpg`), so a viewer that applies it
  shows them upright as 3024 x 4032; the annotations are on the stored grid all the same (below).
- **Pairing.** 1,804 annotation files have the image's stem and 1,210 (all files of 60 patient folders) the
  stem without its underscore. Every image has exactly one, and no annotation file is left over.
- **Annotation files.** Line 1 is `n,4032,3024` in all 3,014, and `n` is the number of object lines in each. 1
  to 98 objects per file (median 10), none with 0; 43,101 lines, all of class `Parasitized`: 43,042 `Circle`
  lines and 59 `Polygon` lines (8 to 23 corners, the first repeated at the end) in 45 files, 44 of which also
  hold circles. Radii are 6 to 144 pixels (median 40). All coordinates are whole numbers, every centre and
  corner lies inside the image, and no disc reaches the border.
- **The drawing.** Every plane was read whole and equals, pixel for pixel, a drawing written independently
  (discs by distance, polygons by even-odd crossing counts). Each of the 43,101 objects has pixels in its
  plane. 0.08 % of the labelled pixels lie in two shapes. 2,416 region reads (offsets, steps, reversed slices,
  single rows, negative indices) equal the same cuts of the plane.
- **Placement.** Overlays on four images (the first sampled one, the one with EXIF orientation 6, one with a
  polygon, one paired by the name without underscore) show each circle around a parasite and the polygon on
  one. On 40 planes spread over the set, the purple stain (mean of red and blue minus green) under the labels
  is 46.8 against 26.0 to 28.6 under the same labels mirrored in x, in y, rotated 180 degrees or moved 150
  pixels, and 27.7 over the field of view; the labels as placed are the highest on all 40.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
