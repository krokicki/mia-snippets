# image-yolo-polygons-zip-canvas-krokicki-561

Reads a YOLO segmentation set whose pictures are **mixed in format and in size**: the pictures as one array, one
picture per z plane on a canvas (`zcyx`, c = R, G, B, `uint8`; `z` is kept for a single picture too), or the
**YOLO segmentation files** that belong to them as a label array on the same planes (`zyx`, `uint16`).

It was written for `zenodo-18934358-stomataquant-stomata-pavement-cells` (leaf epidermis pictures collected from
many microscopes, with stomata and pavement cells outlined), where one folder holds `.tif`, `.jpg`/`.JPG`, `.png`
and `.bmp` files of many sizes. What it reads that `yolo-polygons-glob` with a picture snippet refuses:

1. **Mixed formats.** A picture is a TIFF, JPEG, PNG or BMP by its **first bytes**, whatever its name says.
2. **A TIFF with a thumbnail.** The first page is the picture. Further pages are passed over when each is smaller
   than the picture both ways (camera programs write a thumbnail as a second page, which tifffile lists as a
   second series: `[1200, 1600, 3]` and `[120, 160, 3]`). A further page of the picture's size or larger raises:
   that file is a stack.
3. **Differing sizes.** An array has one shape, so every plane is `params.canvas` (height, width). A picture's
   pixels lie unchanged at the **top left** of its plane and the rest of the plane is 0, **pixels the file does not
   hold**; its polygons are on the same pixels. Nothing is cropped or resampled. Urls whose pictures share a size
   can be a raw of their own with that size as canvas, and then nothing is fill (the example does this).
4. **Differing samples.** The array is always `zcyx` with three samples: a grey picture gives its one sample as
   R, G and B (values unchanged); an alpha sample is dropped and must be 255 at every pixel, else the file raises.
5. **Folders.** A label file belongs to the picture with the same file name stem (the name without its last
   extension; names may hold spaces and dots), wherever the two are: `images/val/a.png` and `labels/val/a.txt`,
   `imgs/9.01.2.1.tif` and `groundtruth_labels/9.01.2.1.txt`, in one zip or two.

## URLs

A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob over an HTTP
directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`), expanded with `io.expand`. A url whose
file name ends in `.txt` is a label file; every other url is a picture.

- **Raw:** the picture urls. z is binding order, and name order within a glob.
- **Labels:** *the picture urls of the raw, in the raw's order*, and the urls of their label files, anywhere in
  the list. z follows the pictures: plane k is the label file of picture k, found by stem. Open fails, counting
  and listing the files, when a picture has no label file, when a label file has no picture, and when two
  pictures or two label files share a stem (bind such folders, `train` and `val`, as separate arrays).

## Pictures

| first bytes | read with | what is read |
|---|---|---|
| `II*\0`, `MM\0*` (and BigTIFF) | tifffile | first page, `uint8`, min-is-black grey or RGB, with or without alpha, samples interleaved or in planes, any compression tifffile decodes |
| `FF D8 FF` | imagecodecs (libjpeg) | 8 bit, 1 or 3 components |
| `89 PNG` | imagecodecs (libpng) | 8 bit grey, RGB, grey + alpha, RGB + alpha |
| `BM` | the snippet | uncompressed 24 bit (BI_RGB), bottom-up or top-down |

Anything else raises and says what the file is: 16-bit and palette pictures, min-is-white TIFFs, CMYK JPEGs,
compressed or 8/32-bit BMPs, a file that is none of the four formats (with its first bytes). Pixels are returned
as stored; an Exif or TIFF orientation is not applied (see labels).

## Label files

One text file per picture, one outline per line: `<class id> <x1> <y1> <x2> <y2> ...`, x as a fraction of the
picture's width and y of its height. The picture's size is read from **its own file's header** (PNG `IHDR`, JPEG
frame header, BMP header, TIFF first page); no pixel is decoded for a label plane.

- **Which pixels.** `x * width` and `y * height` are pixel indices (column, row), the convention of the tools
  that write these files from masks (the largest fraction in the example is 0.999614 = 2591/2592). A pixel is
  labelled when its index point lies inside the polygon (even-odd rule) or on its outline, so a contour traced
  from a mask gives the mask back. A fraction within `1e-6 x size` pixels of a whole pixel is that pixel (the
  text keeps 6 decimals).
- **Overlap.** Polygons are painted largest first (by area), so where two overlap the smaller one is on top;
  file order breaks ties.
- **Two-point lines.** A line of two points (4 values) in a file of polygons is the trace of a speck of one or
  two pixels, and is read as the pixels on the segment between the points (`1 0.000000 0.000000 0.000000
  0.001302` on a 768 x 1024 picture: pixels (0, 0) and (1, 0)). A file in which **every** line has 4 values is a
  box table (`x_center y_center width height`) and raises.
- **Empty file.** A file without lines is an all-background plane; its picture is not read.
- **Refused**, naming file and line: a line that is not numbers, one point or an odd number of coordinates, a
  negative class id, a fraction outside 0..1; more than 65,535 lines; a picture whose Exif or TIFF orientation is
  2..8 (stored turned: a label file does not say which picture its fractions are of).

## Params

None of them needs `harness describe`: the errors of `harness smoke` say what the files offer.

- **`canvas: [height, width]`** (every array; give a label array the canvas of its raw). At least the largest
  height and the largest width among the array's pictures. Bind a raw without it and the error states the first
  picture (`The first of the 16 pictures, ...imgs/9.01.2.1.tif, is a TIFF of 1200 x 1600 (height x width)`). A
  size is in its file only and is read when its plane is, because where the pictures are deflated zip members a
  header costs its whole file: a picture larger than the canvas raises at `read`, naming the file and its size,
  so a canvas that is too small is found by the first plane that does not fit, never by a cropped picture. To
  bind a set without fill, read every picture once (bind each naming group with its first picture's size and let
  the errors name the files that differ, or survey the headers outside the snippet as was done for the example)
  and give each size its own raw.
- **`fill`** (label arrays, required): `instance` fills each polygon with its 1-based number among the lines of
  its file (blank lines are not counted; ids restart in every plane); `semantic` fills it with its class id + 1.
  0 is background. Bind the label files without it and the error gives the class ids of the first file with the
  number of polygons of each (`has the class ids {0: 2, 1: 337} (id: polygons)`).
- **`classes`** (required with `fill: semantic`, refused with `instance`): the class names in class id order,
  the first is id 0. The files hold ids only; the names are in a `data.yaml` or the dataset's description, and
  the binding says where it took them from. A polygon whose class id has no name raises at `read` and lists
  the file's ids.

## Access and cost

`access` is `plane`: one file is one plane. A stored member or Range-capable URL is read through `io.open`; a
deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (one request).

- `open_array` reads the listings and no file (one file when a param is missing, for the error).
- A raw plane costs its picture. A label plane costs its label file and its picture (for the size; `io` keeps
  the file, so the raw plane of the same crop costs no more).
- The last plane made is kept, so the regions a crop reads from one plane decode it once. In the example a label
  plane takes 0.05 to 0.4 s to paint (64 to 444 polygons).
- **dtype** `uint8` for pictures, `uint16` for labels. **Voxel size** `None`: a picture's resolution tags are
  print sizes (96, 72 and 87.7 per inch in the example), and a label file has none.

## Known limits

- The canvas is not measured by the snippet (see `canvas`), and a picture smaller than it gets a 0 margin
  without notice: only the binding's survey says that a group is of one size.
- A label file's lines are checked at `read`, not at open.
- YOLO box tables, oriented boxes, pose rows and `data.yaml` are not read. A hole can only be written as a second
  outline joined to the first by a bridge; under the even-odd rule the hole stays empty and the bridge is a line.
- A picture without a label file raises at open; there is no param to read it as background.
- A grey picture and a colour picture look alike in the array (three samples); which files are grey is not
  reported.
- Tested on real data on deflated zip members: TIFF (uncompressed, LZW, deflate; with and without a thumbnail
  page), JPEG of 3 and of 1 component, RGB PNG. BMP, PNG with alpha, grey and planar TIFFs, stored members and
  every refusal were exercised on synthetic files through an in-memory `io`.

## Example

`examples/zenodo-18934358-stomataquant-stomata-pavement-cells.yaml`: the stomata + pavement cell test set of
`Supplementary Dataset S2.zip` (1.5 GB, every member deflated), 45 pictures in `imgs/` and 45 label files in
`groundtruth_labels/`, as eight raws and eight `fill: instance` labels, one per picture size, so no plane has fill.

What was found in the files (all 90 were read):

- **Pictures.** 39 TIFF, 4 JPEG, 2 PNG, all `uint8`, in 8 sizes: 16 of 1200 x 1600 (`9.*.tif`, uncompressed,
  each with a 120 x 160 second page), 10 of 1024 x 1024 (`wt*.tif`, LZW, written by ZEN), 13 of 1944 x 2592
  (11 TIFF, 2 JPEG), 2 of 1536 x 2048, and four singles (734 x 977, 2270 x 2052, 707 x 972, 1308 x 1758). 44 hold
  three samples; `fsq_0054.jpg` is a JPEG of one component. None has alpha, and none an orientation other than 1.
- **Label files.** 9,193 lines, 64 to 444 per file, each a class id and 3 or more points; fractions 0 to
  0.999614, six decimals, the vertices whole pixels of their picture (the first 20 lines of each file). Class 0: 1,138 polygons (none in 8
  files); class 1: 8,055. Nothing in the deposit names the classes; by number and size 0 is the stomata and 1 the
  pavement cells.
- **Check.** Every plane of the eight raws was compared with a separate reading of its file (`tifffile.imread`
  of series 0, `imagecodecs.imread`): equal, whole planes and 256 x 256 regions. Every one of the 9,193 polygons
  keeps pixels of its own; 306 of them (every sixth or so of each file) were compared with a brute-force
  point-in-polygon test: no pixel of an id lies outside its polygon, and a pixel inside it carries another id
  only where a smaller polygon is on top. Drawn on `gp15-012_003.png` and on crops of the 1944 x 2592 pictures,
  the outlines run along the cell walls and around the stomata.
- **The issue's order.** `S1-3 ...zip::images/val/0429_vf_0429_vf_RL_200_2h_peel_13.tif` (768 x 1024, one series)
  and then `imgs/9.01.2.1.tif` (two series) as one array on a `[1200, 1600]` canvas: both planes equal their
  files, the first with its margin of 0.
- **The training set** (`Supplementary Dataset S1-3_...zip`, 613 pictures, not bound: see the binding's reasons).
  All 613 label files parse with this snippet (74,297 lines, 57 of them two-point lines in 35 files, no fraction
  outside 0..1), and `labels/train/0429_vf_0429_vf_RL_200_2h_peel_12.txt` was painted on its picture.

`harness smoke` passes (raws `[16, 3, 1200, 1600]`, `[10, 3, 1024, 1024]`, `[13, 3, 1944, 2592]`,
`[2, 3, 1536, 2048]` and four of one plane; one warning per label, its `uint16` against the record's `unknown`
dtype of a polygon text file). `harness crop --n 4` made four crops, and `harness verify` found nothing wrong with
them but the missing licence of the test record.
The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
