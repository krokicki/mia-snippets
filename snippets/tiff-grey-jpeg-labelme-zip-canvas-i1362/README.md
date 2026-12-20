# tiff-grey-jpeg-labelme-zip-canvas-i1362

Pictures in a zip, grey TIFFs and grey or colour JPEGs mixed and of differing sizes, each with a LabelMe JSON of
the same name beside it, read by one snippet so that a picture and its annotation lie on one grid:

```
cell_all_labeled/1-202.tif       cell_all_labeled/1-202.json       4096x6144, grey TIFF
cell_all_labeled/008KO_08.jpg    cell_all_labeled/008KO_08.json    3216x3716, colour JPEG
```

- `read: image`: the pictures, `zcyx` uint8, R, G, B along c; a grey picture's one sample as each of the three.
- `read: grey`: the pictures, `zyx` uint8, for an array whose pictures are all grey.
- `read: instance`: each shape of a picture's JSON filled with its 1-based number in that file, `zyx` uint16.
- `read: semantic`: each shape filled with the id `classes` gives its label, `zyx` uint16.

One picture is one z plane. The planes, their order and their place on the canvas depend only on `urls`, `glob`,
`exclude`, `canvas`, `skip_larger` and `skip_fitting`, never on `read`: bind a raw and its labels with the same
values of those (and of `count` and `staged`) and plane k of the label is the JSON of plane k's picture.

## What it reads

**Pictures.** A file is a TIFF or a JPEG by its first bytes, whatever its name. All are 8 bits a sample:

| format | read | given as |
|---|---|---|
| TIFF, one page, photometric MINISBLACK, 1 sample a pixel | yes | the grey sample (`image`: as R = G = B) |
| TIFF, one page, photometric RGB, 3 samples a pixel | yes, `image` only | R, G, B as stored |
| JPEG, 1 component | yes | the grey sample (`image`: as R = G = B) |
| JPEG, 3 components | yes, `image` only | R, G, B as the decoder converts them |
| other TIFFs (several pages, ImageJ stacks, 16 bit, MINISWHITE, palette, alpha), anything else | no | open fails and names each file with what it is |

A TIFF's pixels may be uncompressed or compressed in any way `tifffile` decodes (PackBits and none were met).
Nothing is converted: `read: grey` does not make a colour picture grey. It fails the open and names the colour
files of the array, which are then bound as another array with `read: image` (the size params or `exclude` keep
them apart) or together with the grey ones as `read: image`.

**Annotations.** A picture's annotation is the member of the same folder and name with the extension `.json`.
The JSON's `imagePath` holds a name the picture had elsewhere (`000000.tif` for `000000-StageVI.tif`) and is not
used. The copy of the picture a JSON embeds as base64 (`imageData`, most of the file) is cut out before the file is
parsed and never decoded. Every picture the glob chooses must have its JSON, for the pictures too, so that both
sides have the same planes; a JSON without a picture is no plane.

A shape is filled over the pixels whose centres (x + 0.5, y + 0.5) lie inside it:

- `polygon`: its points, 3 or more, by the even-odd rule;
- `rectangle`: the box between two opposite corners, or its four corners as a polygon;
- `circle`: its first point is the centre, its second a point on the circle.

Shapes are painted largest first, so a shape drawn inside another stays visible (file order breaks ties): a
mitochondrion stays on top of the cell outline that holds it. Outlines that leave the picture are cut at its edge.
`read: instance` refuses a shape with a `group_id`, since it gives each shape its own id.

**Shapes that enclose no area.** A polygon of one or two points (an outline that was begun and saved) and the
shape types `point`, `line` and `linestrip` own no pixel. A label's open fails and lists each one with its file,
number, label and point count, because nothing else is left out of a file. `skip_no_area: true` leaves them out
and fills the others, which keep their numbers (`instance` ids then have gaps). Any other `shape_type` (`mask`)
always fails the open.

**The grid a JSON declares.** A JSON's points are in the pixels of its `imageHeight` x `imageWidth`. Open compares
that with the picture's header, for every file, and fails with both sizes of each file where they differ: this
snippet scales nothing. Such pictures are left out with `exclude`.

**The canvas.** An array has one shape and the pictures differ in size, so every plane is `canvas`, [height, width].
A picture of h x w has its first row at (height - h) // 2 and its first column at (width - w) // 2; the shapes of
its JSON are placed by the same offsets. The rest of the plane is 0 in the picture and 0 (background) in the
label. Nothing is cropped or resampled.

## How each param is chosen

Nothing here needs `harness describe`: bind with what is known, run `harness smoke`, and the error says the rest.

- `read`: `image` or `grey` for the raw; `instance` or `semantic` for a label. Without it the error names the four.
- `glob`: without it the error lists the zip's folders with the number of files of each extension and a first
  file. Match by folder (`cell_all_labeled/*`). Matches that end `.json` are never planes.
- `exclude`: only for files an error names. The same pattern on the raw and its labels.
- `canvas`, `skip_larger`, `skip_fitting`: without `canvas` the error states the formats with their grey and colour
  counts, the range of heights and widths, how many pictures fit 64x64, 128x128, ..., the sizes several pictures
  share with their counts, the size classes and the smallest canvas that holds them all with the share of it that
  would lie outside the pictures. Where that share is small give that canvas. Otherwise bind one raw and its labels
  per size class: `skip_larger: true` leaves out the pictures that do not fit `canvas`, `skip_fitting: [[h, w]]`
  those that fit a smaller size, which another array holds. Every picture then is in exactly one array.
- `grey` or `image`: `grey` where every picture of the array is grey; its error names the colour files otherwise.
- `count`: the number of planes smoke's `shapes` reports, so that a changed zip fails the open.
- `classes` (semantic): without it the error lists the labels of every JSON the glob chooses, as JSON strings
  with their shape and file counts, e.g. `"ER" (15031 shapes in 44 files)`. The list is in class id order and may
  name labels a zip does not use, so one list serves every array of a binding; an entry that is a list of labels
  gives them one id.
- `skip_no_area`: only when a label's open lists shapes without area, and after looking at them: stray clicks
  among polygons are left out, a structure drawn as a line would be lost.
- `staged: true`: where the arrays need most of the zip, as where the JSONs embed their pictures.

## What it costs

`open_array` reads the zip's directory and the first 4 KiB of every picture the glob chooses: a JPEG's frame
header and a grey TIFF's first IFD are there. A JPEG whose frame header lies later, and a TIFF whose start does not
say all of it (its IFD follows its pixels, RGB, BigTIFF, an ImageJ description that counts images), is read whole.
A label's open also reads every JSON the glob chooses, which is what lets it check the declared grids and the
shapes and list the labels of the whole set before any plane is read; within one job a JSON is inflated and parsed
once, whatever the number of arrays that bind its zip. `read` decodes the pictures of the planes it is asked for
(the last one is kept, so the three channels cost one decoding) or fills the shapes that meet the region; a region
that lies outside the picture reads nothing. `access` is `plane`.

## Tested on

`figshare-deepcontact-er-mito-lipid-em`, three zips whose members are all deflated:

| zip | pictures | sizes | shapes |
|---|---|---|---|
| tem_data.zip (108 MB) | 67 colour JPEG | 1071x1236 | 2,800 polygons: ER, Mito, Plasma Membrane |
| sem_data.zip (852 MB) | 73 grey TIFF (50 PackBits with the IFD behind the pixels, 15 uncompressed, 8 ImageJ) | 4, 1024x1536 to 2999x2999 | 5,432 polygons, 6 of them of one or two points: Mito, ER, Plasma Membrane |
| cell_data.zip (2.07 GB) | 95 grey TIFF (16 with the IFD behind the pixels), 12 colour and 2 grey JPEG | 15, 2040x2121 to 4096x6144 | 21,709 polygons (1 of one point) and 3 points: ER, Mito, LD |

Every JSON declares its picture's size and embeds the picture (as PNG, TIFF or JPEG), so the JSONs are about half
of each zip. The example binding reads them as 9 raws and 9 labels: tem as one array, sem as 3 size classes, cell
as 5, the 12 colour JPEGs of cell an array of their own.

`harness smoke` passes on the example binding (`ok: true`, 3,029,105,738 bytes fetched, the three zips staged once,
1 min 42 s from an empty cache), and `harness crop --n 4` writes four crops. Read by range instead (`staged`
absent), the raw open of tem took the whole zip (its members lie closer together than a range read's 1 MiB blocks)
and that of sem 472 MB, each with a plane read equal to the staged one; a label's open adds the JSONs, so these
zips are bound staged.

Checked on those zips, beyond `harness smoke`:

- all 249 planes of the 9 raws equal the member decoded independently (`tifffile`, `imagecodecs`), in its place on
  the canvas with 0 around it, and every picture is in exactly one array;
- the header read from the first 4 KiB (102 TIFFs) equals `tifffile`'s of the whole file for all 168 TIFFs; the
  other 66 are read whole;
- `read: instance` and `read: semantic` of three planes of each array (27 files) equal, on 40,000 random pixels
  each, a test of the pixel's centre against every outline edge by edge, and are 0 outside the picture;
- regions equal the same region cut from the whole plane: with steps, across the picture's edge, single rows and
  columns, one channel;
- the semantic ids drawn over two pictures (cell 1-232.tif, sem 121.tif) lie on the mitochondria and the cell
  they outline.

On made-up files only, since the zips have none: RGB TIFFs (contiguous and with separate planes), the headers of LZW, big-endian
and BigTIFF grey TIFFs, the refusal of a 16 bit, a MINISWHITE, an RGBA, a two-page TIFF and an ImageJ stack, and a
rectangle and a circle against a test of every pixel centre.

## Limits

- 8 bit pictures only; TIFFs of one page, grey MINISBLACK or RGB without alpha. PNGs are not read
  (`png-jpeg-tiff-labelme-zip-canvas-i1278` reads PNG, JPEG and RGB TIFF with LabelMe JSONs, without grey TIFFs).
- A JSON whose declared grid is not its picture's size is not read (no `rescale`).
- A label's open inflates every JSON the glob chooses: 1.29 GB for cell_data.zip, about 10 s from a staged zip.
  By range the same bytes are half the zip, so stage a zip whose JSONs embed their pictures.
- Every open reads every header: 3 s for a staged zip in which TIFFs have to be inflated whole for it.
- No voxel size: a LabelMe JSON has none, and these TIFFs and JPEGs state no calibration.
