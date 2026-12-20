# png-jpeg-tiff-labelme-zip-canvas-i1278

Pictures in a zip, each with a LabelMe JSON of the same name beside it, read by one snippet so that the picture
and its annotation lie on one grid:

```
raw/addtrain/01.png    raw/addtrain/01.json
raw/addtrain/51.jpg    raw/addtrain/51.json
raw/addtrain/85.png    raw/addtrain/85.json      (85.png is a TIFF)
```

- `read: image`: the pictures, `zcyx` uint8, R, G, B along c.
- `read: instance`: each shape of a picture's JSON filled with its 1-based number in that file, `zyx` uint16.
- `read: semantic`: each shape filled with the id `classes` gives its label, `zyx` uint16.

One picture is one z plane. The planes, their order and their place on the canvas depend only on `urls`, `glob`,
`exclude`, `canvas`, `skip_larger` and `skip_fitting`, never on `read`: bind a raw and its labels with the same
values of those (and of `count` and `staged`) and plane k of the label is the JSON of plane k's picture.

## What it reads

**Pictures.** A file is a PNG, a JPEG or a TIFF by its first bytes, whatever its name: a TIFF named `.png` and a
JPEG named `.png` are read as what they are. All are 8 bits a sample:

| format | read | given as |
|---|---|---|
| PNG, colour type 2 or 6 (RGB, RGB with alpha) | yes | R, G, B as stored |
| PNG, colour type 0 or 4 (grey, grey with alpha) | yes | the grey sample as R = G = B |
| JPEG, 3 components or 1 | yes | R, G, B as the decoder converts them; grey as R = G = B |
| TIFF, one page, photometric RGB, 3 or 4 samples | yes | R, G, B as stored |
| palette PNG, 16 bit PNG, other TIFFs, anything else | no | open fails and names each file with what it is |

An alpha sample is never returned. It is left out where it is 255 on every pixel of a picture; a picture with
other alpha values raises at read until the binding says `alpha: ignore`.

**Annotations.** A picture's annotation is the member of the same folder and name with the extension `.json`.
The JSON's `imagePath` holds a name the picture had elsewhere (`9-1.jpg` for `51.jpg`) and is not used, and a
picture the JSON embeds (`imageData`) is not read. Every picture the glob chooses must have its JSON, for
`read: image` too, so that both sides have the same planes; a JSON without a picture is no plane.

A shape is filled over the pixels whose centres (x + 0.5, y + 0.5) lie inside it:

- `polygon`: its points, 3 or more, by the even-odd rule;
- `rectangle`: the box between two opposite corners (labelme), or its four corners as a polygon (X-AnyLabeling);
- `circle`: its first point is the centre, its second a point on the circle.

Shapes are painted largest first, so a shape drawn inside another stays visible (file order breaks ties). Any other
`shape_type` (`point`, `line`, `linestrip`, `mask`) encloses no area: open fails and counts them by type, as
nothing is left out of a file. `read: instance` refuses a shape with a `group_id`, since it gives each shape its
own id.

**The grid a JSON declares.** A JSON's points are in the pixels of its `imageHeight` x `imageWidth`. Open compares
that with the picture's header, for every file. Where they differ, a label's open fails and names each file with
both sizes and the two ratios, because the outlines do not lie on the picture as they are. `rescale: true` scales
the outlines of each such file by height / imageHeight along y and width / imageWidth along x (a circle becomes
an ellipse where the two differ). That is right where the picture in the zip is a resampled copy of the whole
picture that was annotated and wrong where it is a part of it. The sizes do not tell which, so the binding says
what showed it: the picture a JSON embeds compared with the zip's, or the scaled outlines seen on the picture.

**The canvas.** An array has one shape and the pictures differ in size, so every plane is `canvas`, [height, width].
A picture of h x w has its first row at (height - h) // 2 and its first column at (width - w) // 2; the shapes of
its JSON are placed by the same offsets. The rest of the plane is 0 in the picture and 0 (background) in the
label. Nothing is cropped or resampled.

## How each param is chosen

Nothing here needs `harness describe`: bind with what is known, run `harness smoke`, and the error says the rest.

- `read`: `image` for the raw; `instance` or `semantic` for a label. Without it the error names the three.
- `glob`: without it the error lists the zip's folders with the number of files of each extension and a first
  file. Match by folder (`raw/addtrain/*`), not by extension. Matches that end `.json` are never planes.
- `exclude`: only for files an error names (a file that is no picture, a picture without a JSON, a picture to be
  left out). The same pattern on the raw and its labels.
- `canvas`, `skip_larger`, `skip_fitting`: without `canvas` the error states the formats, the range of heights and
  widths, how many pictures fit 64x64, 128x128, ..., the sizes several pictures share, the size classes and the
  smallest canvas that holds them all with the share of it that would lie outside the pictures. Where that share
  is small give that canvas. Otherwise bind one raw and its labels per size class: `skip_larger: true` leaves out
  the pictures that do not fit `canvas`, `skip_fitting: [[h, w]]` those that fit a smaller size, which another
  array holds. Every picture then is in exactly one array.
- `count`: the number of planes smoke's `shapes` reports, so that a changed zip fails the open.
- `classes` (semantic): without it the error lists the labels of every JSON the glob chooses, as JSON strings
  with their shape and file counts, e.g. `"ABO\u2083" (5805 shapes in 52 files)`. Copy them into the binding as
  they are written (a JSON string is a YAML string). The list is in class id order; an entry that is a list of
  labels gives them one id, for one class spelled several ways. It must name every label of the whole set, also
  those of pictures the size params leave to another array, so that one list serves every size class.
- `rescale`: only when a label's open names files whose declared grid is not their picture's size, and after
  checking that those pictures are resampled copies (see above).
- `alpha: ignore`: only when a read raises for alpha values other than 255, and the stored colours under them are
  picture content.
- `staged: true`: where the arrays need most of the zip. A label's open reads every JSON, and JSONs that embed
  their pictures are most of such a zip.

## What it costs

`open_array` reads the zip's directory and the first 4 KiB of every picture the glob chooses (a TIFF, and a JPEG
whose frame header lies later, whole). A label's open also reads and parses every JSON the glob chooses, which
is what lets it check the declared grids and shape types and list the labels of the whole set before any plane
is read. `read` decodes the pictures of the planes it is asked for (the last one is kept, so the three channels
cost one decoding) or fills the shapes that meet the region; a region that lies outside the picture reads
nothing. `access` is `plane`.

## Tested on

`zenodo-21263625-perovskite-sem-segmentation`: one zip of 86 pictures and 86 JSONs in `raw/addtrain/`. By their
first bytes the pictures are 58 PNG (46 RGB, 6 RGB with alpha, 6 grey), 27 JPEG (two of them named `.png`) and 1
TIFF named `85.png` (RGB with alpha, LZW), in 34 sizes from 203x290 to 974x1260. The JSONs (labelme 5.x and
X-AnyLabeling 3.3.1) hold 12,032 polygons and 39 circles with five label strings. Six JSONs declare a larger grid
than their 768x1024 picture has and are read with `rescale: true`; the binding's reasons give the evidence.

`harness smoke` passes on the example binding (the zip staged: one download of 77,066,383 bytes) and on the same
binding with `staged` taken out of every array (read by range: the same bytes, in 15 minutes).

Checked on that zip, beyond `harness smoke`:

- every plane of `read: image` equals the member decoded independently (PNG, JPEG, TIFF; grey as three equal
  channels), in its place on the canvas, with 0 around it; `18.png` (RGB), then `85.png` (TIFF), then `50.png`
  (grey) were read in that order, by whole plane and by region, with the zip staged and through a file object without a
  descriptor, which is how a zip read by range is held;
- `read: instance` of `51.json`, `76.json` (2 circles), `47.json` (8 circles, rescaled by 0.4) and `53.json`
  (rescaled by 0.1506 along y and 0.1333 along x) equals, pixel for pixel, a brute-force test of every pixel
  centre against every shape;
- a region of a label equals the same region cut from the whole plane, with steps and across the picture's edge.

## Limits

- TIFFs are read only as one RGB page of 8 bits a sample; grey or multi-page TIFFs fail the open, named.
- Rectangles were tested on made-up shapes only: the tested dataset has none.
- A label's open parses every JSON the glob chooses, embedded pictures included: 71 MB of JSON take about a
  second from a staged zip. By range the same bytes come as requests of 1 MiB; from a host that limits
  requests (Zenodo) that took 15 minutes, so stage such a zip.
- No voxel size: a LabelMe JSON has none.
