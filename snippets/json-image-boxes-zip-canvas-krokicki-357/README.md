# json-image-boxes-zip-canvas-krokicki-357

Reads the boxes that a zip states per picture as a label: one z plane per picture, `zyx`, uint16, 0 where no
box is. It reads no picture. It is the label for the array that a picture snippet makes of the same zip
(`jpeg-png-zip-canvas-glob-krokicki-65`), and its planes are that array's planes.

## The format

Each picture `<folder>/<name>.jpg|.png` has a JSON of its name in another folder of the zip:

```json
{"image": "labelme_CNN1_Keyence_Nbenth_myc_7_r0000_c0013.jpg", "width": 768, "height": 768, "source": "labelme",
 "instances": [{"class_id": 1, "class_name": "arbuscule", "bbox": [95.0, 682.0, 154.0, 709.0], "has_mask": true}]}
```

- `width`, `height`: the size of the frame the boxes are in. The boxes can be placed only when this is the
  picture's own size (see "The size check").
- `bbox` is `[x0, y0, x1, y1]`, corners in pixels, x to the right and y down. Pixel (row y, column x) is the
  square `[x, x + 1) x [y, y + 1)`, and a box covers the pixels whose centre lies in `[x0, x1) x [y0, y1)`:
  columns `x0 .. x1 - 1` and rows `y0 .. y1 - 1` for whole-number corners. A box is cut to `width` x `height`;
  one that keeps no pixel (empty, corners the other way round, wholly outside) raises at open.
- `class_id` (a whole number from 1) and `class_name` must name each other the same way in every JSON read.
- `source`, `tile_size` and `has_mask` are not read. No mask or polygon is read: the JSONs hold boxes only.

## Planes

`params.glob` picks the pictures. The members it matches, sorted by name as strings with the extension, are the
z planes: the order `jpeg-png-zip-canvas-glob-krokicki-65` gives the same glob. (Sorting by the name without the
extension is another order where a name has a character below `.`, such as `-` or a space.) A picture's JSON is
the member `params.annotations` matches that has the picture's file name, folder and extension apart.

Every plane is `params.canvas` (height, width). A picture that its JSON states to be h x w has its boxes moved
down by `(height - h) // 2` rows and right by `(width - w) // 2` columns, which is where
`jpeg-png-zip-canvas-glob-krokicki-65` puts the picture on a plane of that canvas. When every JSON states one
size, `canvas` may be left out and the planes have that size (nothing is moved).

A plane is filled largest box first, by the area the corners give, so the smaller of two overlapping boxes is on
top, and the later of two equal ones.

## Params and how to choose them

Every choice can be made from this snippet's own errors (`harness smoke` shows them); nothing needs
`harness describe`.

- `glob`: the raw array's `glob`, unchanged. Left out, the error lists the zip's folders as patterns with their
  file counts (`'dataset_final_export/images/*.png' (430)`).
- `annotations`: the pattern of the JSONs, from the same list (`'dataset_final_export/annotations/*.json' (610)`).
  It may match more JSONs than there are pictures; the others are not read. A picture without a JSON raises at
  open, named.
- `canvas`: the raw array's `canvas`, unchanged. Left out when the JSONs state several sizes, the error lists
  the sizes with the number of pictures of each and the canvas that holds them all.
- `ids`: `instance` (a box's 1-based number in its JSON's `instances`, counted over every class, so a box keeps
  its number under `class`; numbers restart in every plane) or `semantic` (its `class_id`). Left out, the error
  lists the classes: `1 'arbuscule' (1001 boxes in 279 pictures), 2 'vesicle' (...), 3 'hypha' (...)`.
- `class`: one `class_name`; the array then holds that class's boxes only. A name that no box of the array has
  raises with the same list. It is required when boxes of different classes cover exactly the same pixels (a
  tile that is both arbuscule and vesicle): open then says how many boxes one plane would hide. Bind one label
  per class.

Label keys and `segmentation_type` are the binding's: `instance` for `ids: instance`, `semantic` for
`ids: semantic`.

## The size check

A JSON's boxes are pixels of the picture only if the JSON's `width` and `height` are the picture's. In the
example they are not for 110 of 610 pictures: the JSON describes a 504x504 window of a picture of up to
6070x20004 pixels and does not say where the window lies. Painted at the picture's corner, such boxes would be
labels in the wrong place.

So before the first read of a plane whose JSON holds a box, `read` reads the header of the plane's picture (PNG
`IHDR` or JPEG frame header, told apart by the first bytes; the start of one zip member, 1 MiB by range, which
the raw read of the same plane needs anyway) and raises unless height and width are the JSON's. The error names
both sizes. Such pictures must be left out of `glob`, of this array and of the raw it pairs with. Open does not
make this check: it would cost a request per picture (about 600 MB for the example's 610).

A plane whose JSON holds no box at all is background whatever its picture's size and is not checked.

## Known limits

- Boxes, not outlines: a plane holds filled rectangles around the objects. `has_mask: true` in the example says
  that masks existed where the boxes were made; the zip holds none.
- Whatever is not in a box is 0, annotated or not.
- Where boxes overlap, one id is kept per pixel (the smaller box's). Boxes of different classes on exactly the
  same pixels are refused without `class`; a box of one class wholly under equal boxes of the same class is
  hidden without notice.
- A picture whose JSON states another size than the picture's raises at read, not at open (above). A binding
  that matches such pictures opens and smokes if plane 0 is not one of them, and fails when a crop reaches one.
- `class` with a name that no box of the array has raises, also when other pictures of the zip have the class:
  an array without boxes of a class gets no label for it.
- uint16: at most 65535 instances in one JSON and class ids up to 65535.
- One url, a zip (a plain URL, or a zip inside a zip, which is staged whole when deflated). Deflated and stored
  members are read. The JSONs of the matched pictures are read at open through the zip's directory: in the
  example they lie together in the first 255 kB of the zip, one 1 MiB request; JSONs scattered between large
  members cost a block each.
- EXIF orientation is not applied (nor by the raw snippet): boxes are placed on the pixels as stored.
- A nested zip, a server without Range, corners that are not whole numbers and boxes cut to the picture were
  not met in the example; the last two were exercised on synthetic zips, the first two not at all. JPEG headers
  were read by the snippet on the example's 70 JPEG tiles and three of its whole JPEGs.

## Example

`examples/zenodo-22293818-micoscan-amf-instance-seg.yaml`: MicoScan, `DATASET MICOSCAN.zip` (7.07 GB, 610
pictures in `dataset_final_export/images/`, 610 JSONs in `dataset_final_export/annotations/`, classes 1 arbuscule,
2 vesicle, 3 hypha).

- Bound: the 500 pictures that are 768x768 and whose JSONs state 768x768: all 430 PNGs (raw 0) and the 70 JPEG
  tiles `labelme_*_r<row>_c<column>.jpg` (raw 1), with one instance label per class (arbuscule, vesicle, hypha
  for raw 0; arbuscule and hypha for raw 1, whose JSONs hold no vesicle). 3,068 boxes, all `source: labelme` and
  `has_mask: true`.
- Not bound: the 110 whole Keyence pictures `amfinder_CNN2_Keyence_Nbenth_myc_<N>.jpg` and
  `labelme_CNN2_Keyence_Nbenth_myc_<N>.jpg` (55 each; 2220x4832 to 6070x20004). Their JSONs state 504x504 (or
  an edge window such as 312x504) with boxes on a 126 px grid: one window of the picture, at a place the JSON
  does not give. The zip's README counts 1,650 AMFinder records, 30 per picture, of which one JSON per picture
  name is in the zip.

What was tested is listed in the binding's `reasons`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
