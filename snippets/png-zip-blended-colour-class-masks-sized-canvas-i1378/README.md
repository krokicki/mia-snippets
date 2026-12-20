# png-zip-blended-colour-class-masks-sized-canvas-i1378

Reads **colour-coded class masks whose edges are smoothed** (anti-aliased), one 8 bit RGB or RGB-with-alpha PNG
per picture, members of a zip, as one plane of class ids per picture (`zyx`, `uint8`), on the planes on which
`png-tiff-jpeg-zip-mask-sized-canvas-i1181` reads the pictures (`array: pictures`). It reads no pictures.

It was written for 500 crops of G-banded chromosome pairs on Mendeley Data (`Images/<n>.png` with
`Labels/<n>.png`, 62x42 to 364x363 pixels): white background, one chromosome red, the other green, their
overlap blue, and 2.6% of the pixels some other colour, where two regions meet. The readers of colour masks that
exist refuse such files (`png-colour-class-masks-zip-canvas-i439`, `png-rgba-colour-class-ids-i541`: every
colour must be listed), make instances of them (`png-antialiased-masks-i430`) or read TIFFs.

**This snippet decides what a blended pixel is; the files do not say.** A pixel of `colours[k]` is id `k + 1`
and a pixel of `background` is 0. A pixel of any other colour is read as **the listed colour nearest to its own**
(Euclidean distance over R, G, B), and as the lowest id among several that are equally near. That reads the
smoothed edge between two classes as one of the two. It is a reading, so it is bounded and counted:

| what | happens |
|---|---|
| a pixel farther than `far` (240) from every listed colour: black, a pure hue that is not listed | the read raises |
| a pixel of an unlisted colour with no pixel of a listed colour within `reach` (8) rows and columns: a region, not an edge | the read raises |
| more than `max_blended` (0.5) of a mask is unlisted colours | the read raises |
| alpha that is not 255 on every pixel (also a `tRNS` colour) | the read raises |
| a mask that is not as high and wide as its picture (the picture's PNG header) | the read raises, naming both |

Each error names the file, the colours with their pixel counts and the rows and columns they lie in. The opened
array's `blended` (a dict by z, plain data) holds for every plane decoded so far `member`, `pixels`, `blended`
(pixels that are not a listed colour), `tied` (of those, the ones equally near two or more listed colours) and
`farthest` (the largest distance of a pixel from its nearest listed colour).

**It adds pixels the files do not hold**: every plane is `params.canvas`, the mask unchanged in its centre at row
`(height - h) // 2` and column `(width - w) // 2`, and 0 around it. Nothing is cropped or resampled.

## What it reads

- **URLs**: each names one zip (`<zip url>`, or `<outer zip>::<inner zip member>`); several are concatenated in
  binding order. The pattern for the pictures is `params.glob`, not a `::<glob>` part of the URL.
- **Selection, order and placement are i1181's**, param for param: `glob` chooses the *pictures*, `masks: [old,
  new]` names each picture's mask (`old` replaced by `new` in the picture's member name), the masks' headers give
  the heights and widths at open, `skip_fitting`, `canvas`, `skip_larger`, `unpaired` and `count` select and
  check them, and the planes follow the pictures' member names with digit runs as numbers (`9.png` before
  `10.png`). A label bound with the `glob`, `masks`, `canvas`, `skip_larger`, `skip_fitting`, `unpaired` and
  `count` of its raw has the raw's planes.
- **Masks**: PNG by their first bytes, RGB or RGB with alpha, 8 bits a sample, stored or deflated in the zip.
  Palette, grey and 16 bit PNGs make open fail, and one error names them (the first 20).
- **Array**: axes `zyx` (z is the order of the names, not depth), `uint8`, `access` `plane`, voxel size `None`.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); none needs `harness
describe`.

- `glob`, `masks`, `canvas`, `skip_larger`, `skip_fitting`, `unpaired`, `count`: those of the raw. Bound without
  them, open fails and lists in turn the zip's folders with their file counts, every `[height, width]` with its
  number of pictures, and the smallest canvas with its share of fill. Where that share is high, bind size
  classes as i1181's README says (`canvas: [H, W], skip_larger: true`; `canvas: [H2, W2], skip_fitting: [H, W]`).
- `colours`, `background`: bound without `colours`, open fails and lists the most frequent colours of the first
  mask with their pixel counts, for the example `[255, 255, 255] (15879 px), [255, 0, 0] (3635 px), [0, 255, 0]
  (1353 px), [0, 0, 255] (927 px), [255, 120, 120] (15 px), ... (419 colours)`. The colours that fill regions
  are the classes and the background; the colours of a few pixels each are the edges and are not listed. Which
  colour is which class, and so the order, comes from the record or the deposit's documents, and the binding's
  reasons say from where. A mask of another file may hold a class the first lacks: its read then raises one of
  the errors above with that colour.
- `far`, `reach`, `max_blended`: leave them out. Change one only after its error, when the pixels the error
  names are edges all the same (a softer brush than the example's), and say so in the reasons. `far: 0` makes
  every unlisted colour raise.

## What a read costs

Open reads the zip's directory and the first 4096 bytes of each mask; members closer together than 1 MiB are
read in one piece, so a folder of small masks is one read of its part of the zip (2.7 MB for the example's 500).
A read inflates and decodes the masks of the planes it is asked for, each whole (the last one is kept), and
reads the start of each one's picture for its header; a region that lies on the fill reads nothing.

## Known limits

- **Nearest colour is a choice.** An edge pixel between two classes goes to one of them at about half coverage;
  a pixel between a class and the background likewise. Nothing in a file says the annotator meant that.
- A blend between two classes can lie nearest to a third listed colour (a dark pixel between red and green is as
  near blue): it is then read as that third class. In the example the id of a blended pixel is the id of a
  pure pixel beside it (within 1 pixel) for 99.3% of them and within 2 pixels for 99.8%.
- Equally near colours go to the lowest id (to the background before a class), which is arbitrary.
- The checks see single files. A thin line of an unlisted colour that is nearer than `far` to a listed one and
  lies beside listed colours is read as an edge. A class whose colour is absent from `colours` is found only if
  its regions are farther than `far` from the others or wider than `reach`.
- `far` is one number for all classes and suits colours that are corners of the colour cube; for classes
  painted in colours close to each other nearest colour is not a safe reading.
- A mask's size is checked against its picture when the mask is read, not at open, and only for a picture that
  is a PNG (any other picture raises there). i1181 reads TIFF and JPEG pictures too; this snippet pairs with it
  for PNG pictures only.
- Each mask is inflated and decoded whole. No voxel size (a PNG's `pHYs` is not read). The fill cannot be told
  from background by its value.
- Nested zips, several URLs and a server without Range take i1181's code and were not run here.

## Example

`examples/mendeley-h5b3zbtw8v-overlapping-g-banded-chromosomes.yaml`: the issue's draft with the labels read by
this snippet, and raws and labels bound as four size classes instead of one `[364, 363]` canvas (76% fill):

| canvas | pictures | fill |
|---|---|---|
| 128x128 (`skip_larger`) | 61 | 34% |
| 192x192 (`skip_fitting` 128x128, `skip_larger`) | 243 | 36% |
| 256x256 (`skip_fitting` 192x192, `skip_larger`) | 151 | 36% |
| 364x363 (`skip_fitting` 256x256) | 45 | 47% |

Ids: 0 background (white), 1 chromosome 1 (red), 2 chromosome 2 (green), 3 overlap region (blue), from the
record's classes.

Measured outside the snippet on **all 500 masks** (zipfile and `imagecodecs` on the zip's members):

- Every mask is an 8 bit RGB-with-alpha PNG without `tRNS`, its alpha 255 on every pixel, and has exactly its
  picture's height and width. Every mask holds all four ids.
- 407,631 of the 15,904,880 pixels (2.6%) are none of the four colours: 0.9% (`332.png`) to 15.4% (`023.png`,
  79x42) of a mask, 2.6% in the median.
- The farthest pixel lies 232.7 from its nearest listed colour. 2,134 pixels in 317 masks are darker than any
  mix of the four colours (`[20, 20, 35]` between green and blue in `005.png`, `[59, 28, 37]` between red and
  blue in `007.png`): the edges are not plain mixes of their two colours, so black is not far off (255) and `far`
  cannot be much lower than 240 here.
- 407,248 of the blended pixels touch a pixel of a listed colour; the others have one within 2 (256), 3 (50),
  4 (39), 5 (25), 6 (12) or 7 (1) pixels, and those beyond 2 are within 84 of a listed colour (a slightly
  off-colour patch inside a region).
- 259 pixels in 134 masks are equally near two or three listed colours (greys such as `[84, 84, 84]`, where red,
  green and blue meet); they are read as chromosome 1.

Tested on the real zip from `data.mendeley.com`:

- Through the loader and the harness's `IO` from an empty cache: the three open errors (no `glob`, no `canvas`,
  no `colours`), then `Labels/250.png` and after it `Labels/001.png` (the read that failed before: 606 of its
  22,400 pixels blended, farthest 204.6; ids 0 to 3 on 16,117, 3,823, 1,456 and 1,004 pixels of the mask) on a
  `[364, 363]` canvas, a region with a step, and then **every plane of the four size classes**, 500 masks: each
  equal to a separate decoding of its member (nearest of the four colours, placed in the centre), each class of
  the shape of its raw opened through i1181, the 500 members each read once. `blended` summed to the numbers
  above. 10,899,160 bytes, 8 s.
- `harness smoke` on the example binding from an empty cache: ok, 0 warnings, 4,607,704 bytes; shapes of raws
  and labels `[61, 128, 128]`, `[243, 192, 192]`, `[151, 256, 256]`, `[45, 364, 363]`.
- `harness crop --n 4`: 4 crops, none rejected for content or for lacking labels; `harness preview` shows the
  class outlines on the chromosomes. `harness verify` found nothing but `crop.json has no licence`, which is the
  issue's record block (it carries no licence), not the crops.

Synthetic zips over the harness's local range server covered what the example does not hold: RGB masks without
alpha, stored members, the order `1, 2, 9, 10`, size classes against i1181's shapes, regions with steps and
single rows, an empty z range, ties (lowest id), no `background`, and every refusal: black, a fifth hue, a
region of an unlisted colour (and `reach` raised to admit it), a mask that is mostly blends, `far: 0`, alpha
254, a mask and a picture of two sizes, a picture that is no PNG, grey and 16 bit masks, a TIFF named `.png`,
and each malformed param.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
