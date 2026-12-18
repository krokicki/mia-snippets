# jpeg-nlm-circle-point-txt-zip-glob-i1042

A raw and its label. Reads the JPEG images of a zip that have an NLM malaria annotation text file under the
same path in a folder beside them, and draws those files on the images' grid: each `Circle` line as the filled
disc of its own radius, each `Point` line as its pixel or a marker disc, as per-image object numbers.

One snippet reads both because some images have no annotation file: they were not annotated, and are left out
of the planes. A reader of every JPEG (`jpeg-zip-glob`) then has more planes than the label, so the raw is read
here too, with the same choice of images.

The two earlier readers of this line format do not fit these files. `jpeg-nlm-gt-txt-zip-glob-krokicki-55`
looks for `GT/<stem>.txt` beside an `Img/` folder and draws `Polygon` or `Point` lines, one shape per array.
`jpeg-nlm-circle-txt-zip-glob-i926` replaces one folder of the image's path by another, draws `Circle` and
`Polygon` lines, and raises for an image without a file and for a count on line 1 that is not the number of
lines.

## The format

```
TF100_CS39/20170829_205107.jpg               the image
GT_updated/TF100_CS39/20170829_205107.txt    its annotation     (annotations: GT_updated)
```

The annotation of an image is the member `<annotations>/<the image's member path, its extension replaced by
.txt>`. An annotation file is comma-separated text with no header row:

```
25,4032,3024                                                    line 1: n,width,height of the stored image
0-1,Parasite,No_Comment,Circle,2,2146.1,1191.3,2146.1,1210.15   id,class,comment,Circle,2,centre x,centre y,x,y of a point on the circumference
0-13,White_Blood_Cell,No_Comment,Point,1,2141.45,1114.9         id,class,comment,Point,1,x,y
```

`x` is the column and `y` the row, with fractions, in pixels of the image **as stored** (the JPEG frame header's
width and height; EXIF orientation not applied). A circle's radius is the distance from its centre to its second
point. `id` and `comment` are not used: the id is text (`0-1`, `0-10`, `0-2`, ...), not in line order and not
always unique within a file; the comment is `No_Comment` or, on 2 % of the example's lines, a free-text stage
(`troph`, `schizont`, `gam`, ...).

**Line 1 and the orientation.** The dataset's ReadMe calls the two numbers of line 1 height and width, and the
photos carry EXIF orientation 6, so a viewer shows them upright, 3024 wide and 4032 high. The files were written
by a tool that ignores the flag. Line 1 is `n,4032,3024` in every file, which is the stored width and height in
the order the other NLM sets write them, and the coordinates agree: x reaches 3877, past the 3024 of the upright
view. So line 1 is read as `n,width,height` of the stored image, and must be exactly that.

## What it returns

- **URLs.** Each url names one zip: a plain URL or `<outer zip url>::<inner zip member>` (an outer
  `<zip>::<glob>` over several inner zips is expanded). Several zips are concatenated in binding order. This is
  how `jpeg-zip-glob` takes its urls.
- **Planes.** The members matching `params.glob` (`fnmatch`; `*` also crosses `/`), sorted by member name
  within each zip, one per `z` plane; `z` is dropped when there is one. `glob` matches the **images**. An image
  without an annotation file is left out (`unannotated: drop`) or kept (`unannotated: empty`). Arrays bound with
  the same urls, `glob`, `annotations` and `unannotated` have the same planes in the same order, whatever their
  `read`. Where every image has a file, they are the planes of `jpeg-zip-glob` with the same urls and glob.
- **`read: image`.** The decoded JPEGs, `zcyx` with c = red, green, blue (`zyx` for grey JPEGs), `uint8`, as
  stored: EXIF orientation is not applied (the decoder is the one `jpeg-zip-glob` uses, and a plane equals its
  plane of the same image).
- **`read: instance`.** `zyx`, `uint16`, on the grid of the first image, read from its JPEG frame header. A
  pixel of an object holds the object's number: the 1-based position of its line among the object lines of its
  annotation file (file line 2 is object 1). Numbers restart in every plane and do not depend on `classes` or
  `skip`: an object that is not drawn keeps its number. 0 is no object.
- **Circle.** The filled disc of the circle's own radius: a pixel belongs to it when its centre is no further
  from the circle's centre than the radius. Pixel (row `r`, column `c`) spans `[c, c + 1) x [r, r + 1)`, so its
  centre is `(c + 0.5, r + 0.5)` in the file's coordinates. A disc that reaches past the image border is cut
  there. A circle too small to hold a pixel centre marks the pixel its centre lies in. The disc is the circle
  the annotator drew around an object: a rough extent that holds it with a margin, not its outline.
- **Point.** The pixel the point lies in, `(floor(y), floor(x))`. With `radius: r` every pixel whose centre is
  within `r` pixels of that pixel's centre is marked too, a disc `2r + 1` pixels across, cut at the image
  border. The file gives a point no size: such a disc is a **marker**, not the object's extent.
- **Overlaps.** Where discs overlap, the smaller is on top (the later line when they are equal), so a small
  object is not hidden by a large neighbour.
- **The same line twice.** A line whose class, shape and coordinates are those of an earlier line of the file
  is the same object written again and is not drawn a second time: the object has the first line's number. Two
  lines with the same id and different coordinates are two objects.
- **Region reads.** `read` returns the region it is asked for. A label draws only the objects that reach into
  it; a region is the same pixels as that cut of the whole plane. An annotation file is text and is read whole
  for any region of its plane, and a JPEG is decoded whole (the last plane's objects or pixels are kept).
- **Access.** `plane`. `open_array` reads each zip's directory and the first image's frame header (32 KiB of the
  inflated member at a time until it is found: within the first 32 KiB in 1,867 of the example's 1,883 files and
  within 96 KiB in the rest, behind an EXIF thumbnail); no pixel is decoded and no annotation file is read,
  except the first one to name the classes when `classes` is missing. `read` of a label reads, for each plane,
  its annotation member and, the first time, the start of its image up to the frame header. `io` fetches a zip
  in blocks of 1 MiB, so that header costs the block it lies in, which is a block the raw's read of the same
  plane fetches too. The zip is read by range through `io.open`; one that cannot be (a deflated inner zip, a
  server without Range) is staged whole with `io.fetch`.
- **Voxel size.** `None`: neither the annotation files nor the JPEGs state one.

## Params and how each is chosen

None of them needs `harness describe`: the record and the zip's member listing (`harness list <zip url>`) give
`glob`, and the snippet's own errors name the rest.

| param | how it is chosen |
|---|---|
| `glob` | the pattern of the images, e.g. `TF*/*.jpg`. Anchor it so that it matches nothing under the annotation folder, and end it in `.jpg`: the image folders also hold `Thumbs.db`. The same for the raw and its labels. |
| `read` | `image` for the raw, `instance` for a label. Without it the error names the two. |
| `annotations` | the folder that holds the annotation files under the images' own paths (`GT_updated`). Without it, or with a folder that holds no file for any image, the error at open gives the first image's name and every folder of the zip that holds `<image path>.txt` files, with the number of images it holds one for: `{'GT_updated': 1830}`. |
| `unannotated` | only where images have no annotation file; the error at open gives their number and the first names. `drop` where they were not annotated (the example: annotation stopped once 200 white blood cells were counted), `empty` only where an image without a file is known to hold no object. The same for the raw and its labels. |
| `classes` | `instance` only: the class names to draw, as the files spell them (`[Parasite]`). From the record's classes; without it the error at open names the classes of the first annotation file with their shapes and line counts. |
| `skip` | `instance` only: class names that are left out, for a label of some classes only. |
| `radius` | `instance` only, for `Point` lines: default 0 (the one pixel). A marker size, to be chosen smaller than the object. |
| `count_over` | `instance` only, and only after the error that asks for it: how many more objects line 1 may count than the file has lines. |

## What it does with a file that does not fit

Checked at open (the zip's directory):

- **No image has an annotation file under `annotations`**: raises and names the folders that do hold them.
- **Some images have none and `unannotated` is not set**: raises with their number and the first names. An
  image is never left out, and never read as an empty plane, without the binding saying so.
- **`read: image` with a param that draws** (`classes`, `skip`, `radius`, `count_over`): raises.
- **A first image that is not a grey or three-sample JPEG of 8 bits** (`read: image`): raises.

Checked at `read`, on each plane read, each raising a `ValueError` that names the zip member and the line:

- **An image of another size than the first**: raises (from its frame header for a label, from the decoded
  image for a raw); the array has one grid.
- **A size on line 1 that is not the image's stored width and height, in that order**: raises. Line 1 is what
  says which pixels the coordinates are in; a file written on the rotated view of a photo is refused, not drawn
  transposed.
- **A count on line 1 that is not the number of object lines**: raises and names the `count_over` that lets
  the file through. The example's files were edited after line 1 was written, and 20 of them count 1 to 3
  objects more than they hold (`count_over: 3`). A file with more lines than it counts always raises.
  `0,<width>,<height>` with no object lines is an empty plane.
- **A class in neither `classes` nor `skip`**: raises and names the file's classes with their shapes and line
  counts, so a class the record does not know is found, not dropped.
- **A line of a class in `classes` that is neither a `Circle` of 2 points nor a `Point` of 1** (a `Polygon`,
  say): raises and names the file's shapes; a class this snippet cannot draw goes in `skip`.
- **A point count that disagrees with `n_points`**, a count or coordinate that is not a finite number: raises.
- **A circle's centre or a point outside the image**: raises. A circle's second point only gives the radius and
  may lie anywhere.

Blank lines, a UTF-8 BOM, CRLF line ends, spaces around fields and a trailing comma are accepted.

## Known limits

- The grid is the first image's; an image of another size raises when its plane is read, not at open.
- EXIF orientation is not applied to the images or the labels (neither does `jpeg-zip-glob`): both are on the
  stored pixel grid, which is what the annotation files of the example are written on. A viewer that applies the
  flag shows the example's photos turned a quarter.
- A disc is the annotator's circle, not a segmentation: it holds the object and some background, and circles
  around neighbouring objects overlap. A point's disc is a marker of a chosen size.
- With `unannotated: drop` the planes are numbered along the annotated images only, so plane `k` is not plane
  `k` of `jpeg-zip-glob`.
- Whether the files count pixel corners or pixel centres from 0 is not stated; the two readings differ by half
  a pixel. Coordinates are used as written, pixel `(r, c)` covering `[c, c + 1) x [r, r + 1)`.
- Only `Circle` and `Point` lines are drawn. There is no class-id (semantic) output: a label of one class is
  bound with the others in `skip`.
- The comment field (a parasite stage on a few lines of the example) is not read.
- A comment that holds a comma moves the fields and raises.
- An object wholly covered by smaller ones leaves no pixel, and two points in one pixel leave the later one;
  the number of the other is then absent from the plane.
- At most 65,535 objects in a file, `radius` at most 255.
- The checks of an annotation file are made when its plane is read, not at open: a zip of thousands of files is
  not read through to open the array. A file that raises fails the reads of its plane only.
- Member names are matched as the zip spells them, `.txt` in lower case.

## Example

`examples/nlm-thick-smear-p-falciparum-parasites-wbc.yaml`: the NLM thick blood smear set of *P. falciparum*
(one zip, 3.92 GB, every member deflated): 1,883 smartphone photos of 150 patients, 1,830 of them with an
annotation file. What was read on the whole set while testing, not on one file:

- **Images.** The frame headers of all 1,883 JPEGs give 4032 wide, 3024 high, 8 bit, three components, and
  their EXIF orientation is 6 in every one.
- **Pairing.** 1,830 images have `GT_updated/<patient>/<stem>.txt`; no annotation file is without its image.
  The 53 images without one lie in 37 patient folders (1 to 3 each). The ReadMe in the zip says that annotation
  stopped once 200 white blood cells were counted for a patient and that an image without a file was not
  annotated, so they are not images without parasites: `unannotated: drop`.
- **Annotation files.** Line 1 is `n,4032,3024` in all 1,830. `n` is the number of object lines in 1,810 and 1
  to 3 more in 20. 8 to 366 lines per file (median 44); 119,958 lines: 84,509 of class `Parasite`, every one a
  `Circle` of 2 points, and 35,449 of class `White_Blood_Cell`, every one a `Point`. Radii are 1.5 to 95.6
  pixels (median 20.8). Every centre and point lies inside the stored image (x 584..3877, y 35..2998). One file
  (`TF26_15_33/20170714_172342`) repeats 25 of its lines word for word.
- **The drawing.** Every plane of both labels was read whole and compared with a drawing written independently
  (runs of columns per row from a square root, where the snippet compares squared distances); the numbers are
  in the binding's `reasons`, with those of the region reads.
- **The raw.** 40 planes spread over the set equal the planes of `jpeg-zip-glob` for the same images.
- **Placement.** Overlays on three images show each circle around a parasite and each point on the nucleus of a
  white blood cell (roughly 80 to 100 pixels across, so the markers of `radius: 12` lie inside it). The purple
  stain under the labels against the same labels mirrored, turned or moved is in the binding's `reasons`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
