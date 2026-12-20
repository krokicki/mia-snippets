# jpeg-labelme-json-sibling-folder-zip-canvas-i1354

JPEG pictures in one folder of a zip, each with a LabelMe / AnyLabeling JSON of the same file name in another
folder, read by one snippet so that the picture and its annotation lie on one grid:

```
data/segmentation/plasma cells/images/IMG01211_p_2.jpg    data/segmentation/plasma cells/masks/IMG01211_p_2.json
data/segmentation/plasma cells/images/IMG01182_p_3.jpg    (no JSON: no plane)
```

- `read: image`: the pictures, `zcyx` uint8, R, G, B along c.
- `read: instance`: each shape of a picture's JSON filled with its 1-based number in that file, `zyx` uint16.
- `read: semantic`: each shape filled with the id `classes` gives its label, `zyx` uint16.

One picture is one z plane. The planes, their order and their place on the canvas depend only on `urls`, `glob`,
`masks`, `exclude`, `unpaired`, `empty`, `canvas`, `skip_larger` and `skip_fitting`, never on `read`: bind a raw and
its labels with the same values of those (and of `count` and `staged`) and plane k of the label is the JSON of
plane k's picture.

## What it reads

**Pictures.** The members `glob` chooses. Each must be a JPEG by its first bytes, 8 bits a sample, with three
components (given as R, G, B as the decoder converts them) or one (grey, given as R = G = B). Anything else fails
the open, which names each such file with what it is.

**Annotations.** The members `masks` chooses, LabelMe JSON as labelme, AnyLabeling and X-AnyLabeling write it
(`shapes[]` with `label`, `points`, `shape_type`; `imageHeight`, `imageWidth`). A picture embedded as `imageData`
is not read, and `imagePath` is not used.

**Pairing.** A picture and a JSON are a pair when their file names without folders and extension are the same
(`images/a_1.jpg` and `masks/a_1.json`). The order of the two lists plays no part. A file name that two of the
pictures or two of the JSONs share fails the open (bind one array per folder then), as does a member both patterns
match. A JSON without a picture is no plane.

**What is no plane.** Two kinds of picture are left out of the array, for the pictures and for the labels alike,
and each only when the binding states how many there are, so that a missing annotation is noticed and is never an
all-background label plane:

- a picture without a JSON: `unpaired` (0 when absent);
- a picture whose JSON has an empty `shapes` list: `empty` (0 when absent).

Any other number fails the open, which names the files.

**Shapes.** A shape is filled over the pixels whose centres (x + 0.5, y + 0.5) lie inside it:

- `polygon`: its points, 3 or more, by the even-odd rule;
- `rectangle`: the box between two opposite corners (labelme), or its four corners as a polygon (X-AnyLabeling);
- `circle`: its first point is the centre, its second a point on the circle.

Shapes are painted largest first, so a shape drawn inside another stays visible (file order breaks ties). Any other
`shape_type` (`point`, `line`, `linestrip`, `mask`) encloses no area: open fails and counts them by type, as
nothing is left out of a file. `read: instance` refuses a shape with a `group_id`, since it gives each shape its
own id.

**The grid a JSON declares.** A JSON's points are in the pixels of its `imageHeight` x `imageWidth`. Open compares
that with the picture's header, for every pair, and fails where they differ, naming each file with both sizes.
Nothing is scaled.

**The canvas.** An array has one shape and the pictures differ in size, so every plane is `canvas`, [height, width].
A picture of h x w has its first row at (height - h) // 2 and its first column at (width - w) // 2; the shapes of
its JSON are placed by the same offsets. The rest of the plane is 0 in the picture and 0 (background) in the
label. Nothing is cropped or resampled. The canvas may be larger than every picture: single-cell crops smaller
than the 256 x 256 patch a job reads are bound on `canvas: [256, 256]`, each whole in the centre of its plane.

## How each param is chosen

Nothing here needs `harness describe`: bind with what is known, run `harness smoke`, and the error says the rest.

- `read`: `image` for the raw; `instance` or `semantic` for a label. Without it the error names the three.
- `glob`, `masks`: without them the error lists the zip's folders with the number of files of each extension and
  a first file. `glob` matches the JPEGs of one folder (`*/plasma cells/images/*.jpg`), `masks` their JSONs
  (`*/plasma cells/masks/*.json`).
- `unpaired`: bind without it. If pictures have no JSON, the error names them and states the number to give.
- `empty`: bind without it. If JSONs have an empty shapes list, the error names them and states the number.
- `exclude`: only for files an error names (a file that is no JPEG, a JSON of another grid). The same pattern on
  the raw and its labels.
- `canvas`, `skip_larger`, `skip_fitting`: without `canvas` the error states the range of heights and widths, how
  many pictures fit 64x64, 128x128, ..., the sizes several pictures share, the size classes and the smallest
  canvas that holds them all with the share of it that would lie outside the pictures. Where that share is small
  give that canvas. Otherwise bind one raw and its labels per size class: `skip_larger: true` leaves out the
  pictures that do not fit `canvas`, `skip_fitting: [[h, w]]` those that fit a smaller size, which another array
  holds. Every picture then is in exactly one array.
- `count`: the number of planes smoke's `shapes` reports, so that a changed zip fails the open.
- `classes` (semantic): without it the error lists the labels of every JSON read, as JSON strings with their
  shape and file counts, e.g. `"plasma_cell" (1601 shapes in 1597 files)`. The list is in class id order (id =
  position, from 1); an entry that is a list of labels gives them one id. It must name every label of the set and
  may name others, so one list serves several folders and an id means the same class in each.
- `staged: true`: where the binding's arrays need most of the zip anyway and it fits the byte cap.

## What it costs

`open_array` reads the zip's directory, the first 4 KiB of every paired picture (a JPEG whose frame header lies
later, whole) and every paired JSON, for `read: image` too: which pictures are planes depends on the JSONs. Members
that lie close together in the zip are read in one request of up to 64 MiB. `read` decodes the pictures of the
planes it is asked for (the last one is kept, so the three channels cost one decoding) or fills the shapes that
meet the region; a region that lies outside the picture reads nothing. `access` is `plane`.

## Tested on

`mendeley-3v2nrxpr9s-pcmmd-plasma-cells`, the segmentation part of the deposit's zip (read by range, the
data.mendeley.com link redirecting to a signed S3 URL): `plasma cells/` with 1615 JPEG crops and 1613 JSONs,
`non-plasma cells/` with 1931 and 1927 (AnyLabeling 0.4.15, polygons only, labels `plasma_cell` and
`non_plasma_cell`). 2 and 4 crops have no JSON (`unpaired`), 16 and 8 JSONs have no shape (`empty`); the other
1597 and 1919 crops, 33 x 39 to 897 x 839 pixels in nearly as many sizes, are bound as three size classes per
folder (canvas [256, 256], [512, 512] and the largest crops' own). Every JSON declares its crop's size.

`harness smoke` passes on the example binding (18 raws, 36 labels, no errors), which also holds the deposit's
detection part as the match agent bound it with `jpeg-yolo-boxes-zip-shape-i481`. The six segmentation raws and
their twelve labels alone open and pass smoke in 14 seconds on 23,728,077 bytes, read by range.

Checked on that zip, beyond `harness smoke`, on 23 planes of the four [256, 256] and [512, 512] arrays (first
planes, middle, last, files with two and three polygons, and `P_20221017_161510_p_1`, 220 x 215, read after crops
of other sizes):

- every plane of `read: image` equals the member taken from the zip and decoded independently of the snippet, in
  its place on the canvas, with 0 around it;
- `read: instance` equals, pixel for pixel, a brute-force test of every pixel centre against every polygon of the
  JSON, and `read: semantic` the same with the class ids;
- a region equals the same region cut from the whole plane: with steps, across the picture's edge, with a channel
  index and over a range of z.

## Limits

- JPEG only, 8 bits, three components or one. An EXIF orientation is not applied (the tested crops have none that
  matters: every JSON's grid is its picture's stored size).
- Rectangles, circles and grey JPEGs were tested on made-up files only: the tested dataset has polygons on colour
  crops.
- A picture whose JSON has no shape cannot be kept as a background plane; it is left out (`empty`).
- A JSON whose grid is not its picture's size is not scaled; the open fails.
- No voxel size: a LabelMe JSON has none, and the density a JPEG states is a print size.
