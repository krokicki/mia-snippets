# jpeg-png-rgba-yolo-boxes-zip-shape-i1129

A YOLO **detection** set in one zip whose images are 8-bit JPEGs and PNGs under names that tell neither the
format nor the size, with one box table per image.

Written for a blood smear set (issue 1129) put together from four sources: 1,260 members named `<hash>.png`, of
which 1,160 are JPEG streams and 100 are RGBA PNGs, in five shapes, with tables whose boxes end a rounding
error past the image edge. No one reader took all of it: `jpeg-png-yolo-boxes-zip-canvas-i489` tests each table
against the pixel grid of its image and refuses alpha, `png-yolo-boxes-zip-canvas-i562` refuses a JPEG,
`jpeg-yolo-boxes-2` and `jpeg-yolo-boxes-zip-shape-i481` want one shape or JPEGs only.

## What it reads

- **One url: the zip** (a plain URL, read by range; no `::member` and no glob in the url). `params.images` and
  `params.tables` are `fnmatch` patterns over its member names (`*` also crosses `/`).
- **Images**: each is read as what its **first bytes** say it is, whatever its name: an 8-bit JPEG (grey or
  three components) or an 8-bit PNG of colour type 0, 2, 4 or 6 (grey or RGB, with or without an alpha sample).
  A palette PNG, a 16-bit PNG, a four-component JPEG and any other file raise at open, naming the file.
- **An alpha sample is not a channel.** RGB and RGBA are both `zcyx` with c = R, G, B; grey with or without
  alpha is `zyx`. A pixel of alpha 0 is 0 in every colour sample, every other pixel keeps the colour the file
  stores (not multiplied by alpha), as `png-rgba-coco-boxes-zip-i768` reads it. Where the alpha is 255
  throughout, as in the example, the array is the file's R, G, B unchanged. A `tRNS` chunk is read the same way.
- **Tables**: text files with one row per box, `class x_center y_center width height`, the four numbers as
  fractions of the image's width and height. An empty file is an image without boxes (an all-background plane).
  A row with more or fewer fields (a polygon, an oriented box) raises.
- **Pairing by file name stem alone.** An image and a table belong together when their names agree without
  folder and extension. Every matched image must have exactly one matched table and every table one image:
  several of one stem, an image without a table and a table without an image raise at open and are named. There
  is no test of whether the boxes lie on the pixel grid of the image: tables of pictures annotated at another
  size do not, and here that is no sign of a wrong pair.
- **Planes**: the images of one shape, sorted by member name, one per z. An array has one shape, so a set of
  several shapes is bound as **one raw and one label per shape**, all with the same url, `images` and `tables`.
  Nothing is padded or resampled.
- Without `boxes` the array is the images, `uint8`. With `boxes` it is the tables of the same images painted
  on their grids: `zyx`, `uint16`, 0 = background.

## Params

| param | for | how it is chosen |
|---|---|---|
| `images` | every array | Pattern for the images. Leave it out and the error lists the zip's folders and extensions with their file counts (`'TXL-PBC/images/train/*.png' (882)`, ...); `harness list <zip>` shows the same members. |
| `tables` | every array | Pattern for the box tables, chosen from the same error. |
| `shape` | every array of a set with several shapes | `[Y, X]`. Open without it: the error lists every stored shape with how many images have it and what they are, the most frequent first: `[575, 575] (500 images: 500 JPEG), [363, 360] (486 images: 486 JPEG), ..., [256, 256] (100 images: 100 RGBA PNG)`. Bind one raw and one label per listed shape. A shape no image has raises with the same list. |
| `boxes` | labels | `instance`: each box filled with its 1-based row number in its table (ids restart in every plane). `semantic`: with its class id + 1. Where boxes overlap the smaller is on top (file order breaks ties). |
| `classes` | labels | Class names in id order, the first is id 0. The tables hold ids only, so the names come from the dataset's description. Leave it out, or name too few, and open lists the ids the kept tables use with their box counts, and the `nc` and `names` lines of the zip's `data.yaml` when it has one. |
| `overhang` | labels | Pixels a box may reach past its image (it is clipped). Default 0: open raises with a count of boxes per overhang in pixels and the furthest box. Set it to the largest overhang listed, not higher. See *Painting* for what is not an overhang. |
| `count` | every array | Planes the array must have (the images of its shape), from a complete listing. On another number open lists the shapes with their counts. |

Give a raw and its labels the same `images`, `tables`, `shape` and `count`: plane k of both is then the same
image. No param needs `harness describe`: each is chosen from the snippet's own errors.

## Painting

A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to pixel
boundaries. **An edge within the rounding of the table's numbers of a pixel boundary is on that boundary.** The
rounding is read from the table: when all its numbers have the same count `d` of decimals (up to 12) they are
rounded to `d` decimals, each is within 0.5e-d of what was meant, and an edge within 1.5 times that (times the
image size, and at most 0.005 px); otherwise the numbers are written in full and exact (1e-6 px is allowed for
arithmetic).

This is what the "boxes 1 px past the image edge" of the example are: a box drawn from x 0 to 105 on a 575 px
image is written `0.091304 0.182609`, which multiplies back to -0.0003..105.0002. Read to the pixel it touches
that is -1..106, one pixel too many on each side and one past the image; read with the rounding it is 0..105.
Clipping would mend the edge at the image border only, and by a param that says the boxes overhang, which they
do not. `overhang` is for boxes that do.

A box that keeps no pixel of its image raises at open whatever `overhang` is. Boxes are painted largest first.
In `instance` mode a box that a smaller or later one covers altogether (a row written twice) has no pixel.

## Checked at open

`open_array` reads the zip's directory and the header of **every** matched image (the first 4 KiB of each, more
only when a JPEG's frame header lies behind a long Exif block; nothing is decoded), so the shapes, the formats
and the grey or colour of all images are known before a plane is read. A label array also reads every table of
its images and checks every row: five fields, a whole class id within `classes`, finite numbers, width and
height above 0, the box on its image. A defect in file 300 is an error of `open_array` (and so of
`harness smoke`), not of some later crop.

A JPEG is returned as stored. A label array raises at open when an image with an Exif orientation of 2..8 has
boxes: the table does not say whether its fractions are of the stored or of the displayed picture.

## Cost

Open reads the header of every matched image, which for a zip of small images is the zip (44 MB for the
example, once per job: `io` keeps the blocks, and the other arrays of a binding open from them). Before the
headers are read the snippet reads ahead in long reads over the parts of the zip the header and table reads
will ask for, so that a remote zip comes in a few large requests and not one per 1 MiB block; ranges are joined
only where less than a block lies between them. `access` is `plane`: one image is one plane, decoded whole, and
the last plane is kept for its other channels. A label plane is painted from the rows read at open and fetches
nothing. A server without Range has the zip staged whole (`io.fetch`); a zip `io` already holds whole is read
in place.

## Limits

- One zip, plain URL. No HTTP directory, no nested zip, no member urls.
- 8-bit only; no palette PNG, no CMYK JPEG. The images of one image array must all be grey or all colour.
- One array per shape: a set with very many shapes makes a long binding (`jpeg-png-yolo-boxes-zip-canvas-i489`
  pads to a canvas instead, but tests tables against the pixel grid and reads no alpha).
- The labels are boxes, not outlines: where a box was drawn, and overlapping boxes hide each other.
- The alpha sample is not in the array; the 0 of a pixel of alpha 0 cannot be told from a black pixel.
- A PNG's `eXIf` orientation is not read. Pixel size is not reported (JPEG and PNG densities describe print
  size, and a box table has none).
- Pairing is by name only: a table put beside the wrong picture under the right name is painted on it.

## Tested on

`figshare-27073186-txl-pbc-blood-cell-detection`, read in full through the snippet over the network (44 MB,
the ten arrays of the binding open in about 6 s):

- 1,260 images: 1,160 JPEG streams named `.png` (500 of 575x575, 486 of 363x360, 160 of 480x640, 14 of
  369x366, as Y x X) and 100 RGBA PNGs of 256x256 with alpha 255 at every pixel. Every image plane equals a
  separate decode of the member the listing expects at that z (the PNGs by a decoder written for the test, without
  libpng; the JPEGs by `imagecodecs` on the bytes of a copy of the zip fetched whole).
- 1,260 tables, 18,143 boxes, all with 6 decimals. Every label plane equals a rasterisation in exact rational
  arithmetic written for the test. 71,123 of the 72,572 box edges lie within the rounding of a whole pixel, so the
  boxes were drawn in whole pixels; 29,590 edges would lie one pixel further out without the rounding rule, 867
  of them past the image edge (the "overhang 1" of the issue). With the rule no box leaves its image and
  `overhang` stays 0.
- The planes the issue names: `images/test/00552f60c43350a0bf516cfbc13db058.png` (575x575, z 0),
  `images/train/9337f342b8295fb2a2048b773a1bdc35.png` with its table (363x360, z 257, 17 boxes),
  `images/train/04ac2bddecd4555eb3714d75b1e5e760.png` (480x640, z 19),
  `images/train/b9ad8bf9c23955ab9c9e6f37c9da4f42.png` (RGBA 256x256, z 60) and
  `labels/val/e8edb51990c158e1989cce98330c8273.txt` (575x575, z 492; its box 4 is x 0..105, y 225..370).
- `harness smoke` and `harness describe --binding --planes 40` pass; `harness crop --n 12` makes 12 crops and
  `harness verify` passes them once the record has its licence (the issue's record block carries none, and
  `crop.json has no licence` is then verify's one finding).
- Synthetic zips over the harness's range server: grey JPEG and PNG, grey with alpha, RGBA with alpha 0 and
  partial alpha, `tRNS`, a JPEG whose frame header lies behind 69 KiB of Exif, an Exif-turned JPEG, palette, 16-bit
  and CMYK refusals, stored members, a server without Range, a zip held whole, real overhangs with and without
  `overhang`, tables written in full, every pairing error and every param error.
