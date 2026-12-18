# txt-class-xy-points-planes-i732

Reads **headerless tables of classed points in text files, one file per image**, as a class label on the grid
of the images: one file is one z plane. Written for `txt/imageN.txt` of OIADB
(`gitlab.citius.gal/analyser/oiadb`), the cell positions that odontology experts kept in immunohistochemical
images of oral tissue, which lie at plain GitLab raw URLs beside the images and the ROI masks:

```
3 2094 283      one point per line: three whole numbers separated by spaces or tabs,
3 3114 323      the point's class id, then its x (pixel column), then its y (pixel row);
1 1019 345      no header line, no image size, no class names, no word on what x and y count from
```

The label is a points table, not a mask: it says where each cell is and which class it has, not which pixels
the cell covers. `txt-points-planes-i398` reads such files only with two numbers per line and reads them by
range, which GitLab's raw files do not allow; `png-zip-xy-class-points-krokicki-85` wants `x y class` lines in
the zip of its PNG tiles. This snippet takes the tables alone and does not open the images.

## What it reads

- **URLs.** One per table, each a plain URL or a zip member `<zip url>::<member>`; a glob (`<zip url>::<glob>`,
  `<dir url>/::<glob>`) stands for its matches in name order (`image10.txt` before `image2.txt`: list numbered
  files one by one instead). The planes are the urls in the binding's order, so list them in the order of the
  raw's images. A url named twice raises.
- **Transport.** Every table is taken whole with `io.fetch`, once: one plain GET for a plain URL. Nothing is read
  by range, so a server that answers a range request with the whole file (GitLab raw files; a read by range raises
  `NeedsFetch` there) and a deflated zip member are read like any other. A table is a few kB.
- **Table.** UTF-8 text (a byte order mark is skipped), LF or CRLF lines. Every line that is not blank is one
  point: three whole numbers separated by spaces or tabs, `class x y`, with nothing else on the line. A header
  line, a comma or semicolon, two or four columns or a fractional number raises with the line and its number.
  Blank lines are skipped. A file without points is an image without points. At most 4 MiB per file.
- **Array.** `zyx` `uint8`, shape `params.shape`; z is the image, a stack of independent images and not depth.
  With `shape: [height, width]` and one url it is `yx`, for a raw that has no z.
- **Placement.** A line `c x y` is the pixel in column `x - origin` and row `y - origin`. Rows count down from
  the top row, columns right from the left one, as the images are stored.
- **Values.** The pixel of a point holds the point's class id as the file states it; every other pixel is 0.
  0 is "no point here", not a class and not background. Of several lines for one pixel the first is kept.
- **Access** is `plane`. `open_array` makes no request (but lists a glob's container): it checks the params
  and the number of urls. A table is fetched and checked when a region of its plane is first asked for;
  `read` then places only the points inside the region.
- **Voxel size** is `None`: the tables state none.

## Choosing the params

The files hold three numbers per point and nothing about them, so all three params are required and each needs
a reason in the binding. They are declared optional in `snippet.yaml` only so that the snippet's own error can
answer instead of the loader's: with one missing or wrong, `open_array` raises naming each, and says what the
first file holds. No other tool is needed:

```
... The first of the 1 files starts with the lines '3 2094 283', '3 3114 323', '3 1019 345'. image1.txt has 540
points; its first numbers, the class ids, are 1 (55 points), 2 (64 points), 3 (421 points); its second numbers
(x) run from 330 to 3966 and its third (y) from 171 to 1193
```

- **`shape`**: the shape of the raw the label pairs with, without its channels: `[images, height, width]`, or
  `[height, width]` for one table and a raw without z. Take it from the raw: the record's shape, or the shape
  `harness smoke` reports for the raw. The number of images must be the number of urls (the error gives both).
  The harness checks the label's shape against the raw's, so a wrong height or width fails there.
- **`origin`**: `0` when x and y are pixel indices from 0, `1` when the first column and row are 1 (MATLAB). A 0
  in a file's x or y means 0, an x equal to the width or a y equal to the height means 1; otherwise the program
  that wrote the files decides, or something else in the dataset drawn from the same numbers (see *Tested on*).
- **`classes`**: the class ids the tables may hold, each once, whole numbers from 1 to 255, e.g. `[1, 2, 3]`: the
  record's classes, or the dataset's description. What an id means is not in the files and not in the label;
  the binding's reasons say it. The param does not change a value. It is there so that a table with another
  id raises instead of being marked: an unknown class, a class 0 (which the label could not tell from "no
  point"), or a file whose lines are not `class x y`, whose first numbers are then coordinates.

A table that does not fit raises when its plane is read:

```
image1.txt: 421 of its 540 points have a class id that params.classes [1, 2] does not name; the first is line 1,
'3 2094 283'. image1.txt has 540 points; its first numbers, the class ids, are 1 (55 points), 2 (64 points), 3
(421 points); its second numbers (x) run from 330 to 3966 and its third (y) from 171 to 1193. ...

image1.txt: 6 of its 540 points are outside the grid 3900 wide and 3072 high (params.shape) with origin 0; the
first is line 72, '3 3902 716'. ... Neither origin puts every point on this grid: params.shape is not the height
and width of the image the points were marked on
```

The second error ends with the origin under which every point of the file is on the grid, when there is one,
and says when the points would fit with x and y exchanged (`class y x` lines, which this snippet does not read).
A file with more than 12 class ids has the 12 most frequent listed.

## Known limits

- **A wrong `origin` is silent where the points still fit.** With points away from the border both origins fit
  and differ by one pixel in x and y; nothing in the files or in this snippet can tell. The binding's reasons
  carry the evidence.
- **Whether a table belongs to its image is not checked.** The snippet does not open the images. In OIADB
  `txt/image21.txt` is a copy of `txt/image16.txt` (see *Tested on*); only a look at the image shows that.
- **Tables are checked when their plane is read, not at open.** `harness smoke` reads plane 0 only, so a
  malformed line, an unnamed class or a point off the grid in a later file is met by `crop` or `stage`. Reading
  every table at open would be one request per file before anything is known to be needed.
- `class x y` only, whole numbers only. `x y class`, `class y x`, a header, further columns (a radius, a
  score) and fractional positions are other snippets'.
- Class ids from 1 to 255. A point is one pixel; the snippet draws no disc around it.
- One table per image and one size for all images.
- Zip members, globs, tabs, CRLF, a byte order mark, `origin: 1`, the `[height, width]` form and the errors
  for malformed files were run on synthetic files only (through the harness's `IO` over a local range server,
  with and without range support); the example uses plain URLs, LF lines, spaces and origin 0.

## Tested on

`gitlab-citius-oiadb-oral-ihc-cells` (examples/): 40 of the 41 tables `txt/image1.txt` .. `txt/image41.txt`
(3,916 to 26,490 bytes, LF lines, single spaces, 334 to 2,252 points, 41,824 in all) as one `zyx`
`(40, 3072, 4080)` label beside the ROI masks `mask/imageN.jpg`, both paired with the raw `images/imageN.tif`.

- **`class x y`.** The dataset's `README.md`: "Each row is one cell and the first column is its class, second
  and third columns are the x and y coordinates of its position in the image", and for the XML the tables were
  made from: "1 for cells highly stained, 2 for cells middle stained and 3 for cells without staining". On the
  data: x reaches 4,053 and y 3,016 on images 4,080 wide and 3,072 high, so x is the column. Under the points
  of `image1.txt` the image has a mean RGB of (14, 2, 2) for class 1, (79, 81, 95) for class 2 and
  (99, 119, 158) for class 3, against (149, 154, 169) over the region of analysis, and a point is among the
  darkest pixels of the 41x41 around it (a median of 0 %, 8 % and 11 % of them are darker, by class). Every
  point of `image1.txt` and `image16.txt` is on its ROI mask.
- **`classes: [1, 2, 3]`.** All 41 tables hold these three ids and no other; the 40 bound ones 6,082, 6,908 and
  28,834 points.
- **`origin: 0`.** The numbers (x 17 to 4,053, y 34 to 3,016) fit either origin. The dataset's own ROI masks
  decide. `mask/imageN.jpg` was drawn from the `FreeHand` contour of `xml/imageN.xml`, the file whose `Point`
  elements are the table's rows (the table is the points with `VISIBLE="1"`, in the XML's order: 540 of 1,184
  for image1, 946 of 955 for image16). The mask's pixels, counted from 0, span exactly the contour's numbers:
  columns 284 to 4,006 and rows 114 to 1,211 for image1, columns 1,733 to 3,755 and rows 707 to 2,089 for
  image16, in the contour as in the mask, with the pixel at each of the four extreme vertices set and the next
  one outward clear. So the dataset's authors use these numbers as pixel indices from 0.
- **`image21` is not bound.** `txt/image21.txt` and `mask/image21.jpg` are byte for byte `txt/image16.txt` and
  `mask/image16.jpg`, and `xml/image21.xml` is `xml/image16.xml` with the file name changed, while
  `images/image21.tif` is another picture than `images/image16.tif`. On image21 the points lie anywhere (a
  median of 46 to 52 % of the 41x41 pixels around a point are darker than it; 0 to 8 % on image16). The example
  binding leaves image21 out of the raw and of both labels.
- **Repeated lines.** 8 lines repeat the pixel and class of the line before them (image15: 4, image20: 2,
  image25: 2), so the 41,824 lines mark 41,816 pixels: 6,082 of class 1, 6,908 of class 2, 28,826 of class 3.
- **Every plane was read** through the harness's `IO` from the real host: each of the 40 planes equals its table
  painted by hand (`plane[y, x] = class`), whole and on a 256x256 region; so does a block of three planes.
- **Harness, on the real host.** `smoke` ok, 21,359,785 bytes (`image1.tif`, `mask/image1.jpg` and
  `txt/image1.txt`: the record's sample), no warnings. `crop --n 8` made 8 crops of planes 6 (image7) and 25
  (image27), four of them placed on an annotation; each crop's `labels/unknown-cell-points.png` equals its table
  painted by hand (10 to 73 cells in those four, every one on the ROI label of the same crop). `verify` on the
  issue's record block reports only `crop.json has no licence` for each crop: that block has no `license`.
  `preview` drew them. `describe --binding` gives 3 ids on each of 3 planes, each id in many
  components (a median of 19 to 66 per id), as class ids of points look.
- GitLab answered each table in 0.4 to 0.8 s. The 40 tables are 485,900 bytes; the label never costs more.
- The synthetic runs (see *Known limits*) covered: a server with and without range support (each table is one
  plain GET either way, and only the plane asked for is fetched), tabs and spaces, LF and CRLF, a byte order
  mark, blank lines, several lines for one pixel, an empty file, regions by slice, step, negative step and
  single index against a brute-force plane, stored and deflated zip members, a glob, and each error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
