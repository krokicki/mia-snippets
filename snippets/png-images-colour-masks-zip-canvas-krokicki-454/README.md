# png-images-colour-masks-zip-canvas-krokicki-454

Reads a zip of **PNG images that differ in height and width** and their **colour-coded mask PNGs** as a raw array
and a label array that pair plane for plane: one image per z plane, and on the same plane of the label the
**class ids** of that image's mask. One snippet reads both, so both are placed and ordered by the same code.

- **Raw form** (no `masks`, no `colours`): the images, R, G, B as c (`zcyx`, `uint8`).
- **Label form** (`masks` and `colours`): each image's mask as class ids (`zyx`, `uint8`).

What it has that the snippets before it do not have together:

- **Colour to class id**, as `png-rgb-colour-class-ids`: the id of a pixel is the position of its colour in the
  binding's `colours` table, and a colour the table does not list raises. That snippet needs one size per array.
- **A canvas**, as `jpeg-png-zip-canvas-glob-krokicki-65`: every plane is `params.canvas` (height, width), a
  file's pixels are unchanged in the centre of its plane and the rest is 0. `png-zip-canvas-glob-krokicki-73` has
  a canvas and a mask form too, but returns a mask's stored R, G, B samples and refuses RGBA images.
- **The label's planes follow the images, not the mask names.** `glob` chooses the *images*, sorted by name as
  strings, and `masks` says what an image's mask is called. Sorting the masks themselves gives another order
  whenever the names differ by more than a folder: `Images/1.png` sorts before `Images/10.png` (`.` is before
  `0`), but `Masks/1_Mask.png` after `Masks/10_Mask.png` (`_` is after `0`).
- **An alpha sample that is not opaque can be dropped** (`alpha: drop`), a choice the binding makes and gives a
  reason for. `jpeg-png-zip-canvas-glob-krokicki-65` raises on such an image, and so does this snippet without
  the param; 12 of the example's 774 images have one.

**This snippet adds pixels the files do not hold**: the 0 around an image and around a mask. See *What the fill means*.

## What it reads

- **URLs.** Each URL names one zip that holds the images and their masks: a plain `<zip url>`, or `<outer zip
  url>::<inner zip member>` for a zip nested in another (an outer member glob is expanded with `io.expand`).
  Several URLs are concatenated in binding order; a zip named twice raises. The patterns are params and not a
  `::<glob>` part of the URL so that the URL is the zip, the same URL as the raw's: the harness's `fetch` and
  `stage` fetch every binding URL, and one zip is one download where a member glob is one request per file. A URL
  with two `::` raises with that explanation.
- **`glob`** chooses the images: an `fnmatch` pattern over member names (`*` also crosses `/`), matches sorted by
  name within a zip, as strings. Folder entries are left out. Give the glob of the raw this label pairs with.
- **Images** (raw form). 8-bit PNGs: RGB, RGBA, grey or grey+alpha, interlaced or not, stored or deflated in
  the zip. Plane k is the k-th image, R, G, B as c. **A grey image is given as R = G = B.** Palette, 16-bit and
  1/2/4-bit PNGs and files that are not PNGs raise when `read` reaches them (for JPEG images bind the raw with
  `jpeg-png-zip-canvas-glob-krokicki-65`, which places them the same way; the label form reads the size of a
  JPEG image too).
- **`alpha`** (raw form). An alpha sample that is 255 at every pixel is dropped: it says nothing. An image with
  any other alpha value raises at `read`, and the error gives the number of such pixels, the rows and columns
  they lie in and the lowest value. `alpha: drop` returns the stored colour samples of every image whatever
  alpha says: nothing is blended with a background and no pixel is blanked. An RGB PNG with a transparent colour
  (`tRNS`) decodes with an alpha sample and is treated the same way.
- **`masks`** (label form) names an image's mask: a member name with `{stem}` once, where the image's file name without its
  folder and its last extension goes. `Masks/{stem}_Mask.png` gives `Masks/828_Mask.png` for `Images/828.png`.
  Every image must have its mask in the same zip; two images may not share one.
- **Masks** (label form). PNG colour type 2 (RGB) at bit depth 8, interlaced or not, stored or deflated in the zip. Any other
  file raises when `read` reaches it and says what it is (palette, grey, RGBA, 16 bit, not a PNG).
- **`colours`** (label form). The colour table: a list of `[r, g, b]` colours, integers 0..255, at most 256, none twice. A
  pixel of `colours[k]` is read as id `k`. The first colour is id 0, which the harness treats as unlabelled and
  which is also the value around a mask, so put the background or "not annotated" colour first; where the masks
  have no such colour, put one that does not occur (`[0, 0, 0]`) first so that every class has an id above 0.
  The table is the binding's and not collected from each file, so a colour has the same id in every mask.
- **A colour that is not in the table raises** at `read`, and the error lists each such colour with its pixel
  count (up to 16 colours; a file with more is reported as not being a one-colour-per-class mask, e.g. a mask
  with anti-aliased edges). Nothing is mapped to a nearest colour or to a catch-all id.
- **`canvas: [height, width]`** (both forms, the same value). The shape of every plane. A file of `h x w`
  occupies rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. A
  file higher or wider than the canvas raises when `read` reaches it: nothing is cropped.
- **A mask must be on its image's grid.** When a mask is read, the header of its image is read too (a PNG's IHDR
  or a JPEG's frame header: the member's first bytes are inflated, never the image), and a mask whose height and
  width are not its image's raises. The image is centred by its own size and the mask by its own, so only
  equal sizes put a mask's pixels on its image's.
- **Axes.** `zcyx` (raw, c = 0, 1, 2 for red, green, blue) and `zyx` (label); `z` is there for one image too. The
  z axis is a stack of independent pictures in the order of the image names, not depth. **dtype** `uint8`; label
  ids are `0 .. len(colours) - 1`. **Voxel size:** `None`; a PNG's `pHYs` is a print size.
- **Access.** `plane`: a file is inflated and decoded whole whatever the region. The last plane built is kept, so
  the crops of one plane, and the three c planes of an image, decode it once. A zip that `io.open` can read by range (a plain URL, a stored member of
  an outer zip) is read that way: its directory at open, each file's bytes when `read` asks (in `io`'s 1 MiB blocks; for a
  mask also its image's first bytes), which `zipfile` inflates and CRC-checks. A deflated inner zip,
  or a server ignoring Range, raises `NeedsFetch` and the whole zip is staged with `io.fetch` at open.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors (`harness smoke` shows them) say what the zip
offers, one param at a time.

Raw and label take the same urls, `glob` and `canvas`. The label form is selected by `masks` or `colours` and
needs both.

1. Bind the zip's URL with no params. The error lists the zip's folders with the number of files of each
   extension and one file name of each (`Images/ (780 .png; e.g. 1.png); Masks/ (776 .png; e.g. 100_Mask.png);
   ...` in the example, sidecars counted; `__MACOSX` folders last). Choose `glob` from it: the image folder, anchored at the folder and the start
   of the file name, so that neither the masks nor macOS sidecars (`__MACOSX/Images/._1.png`) match. It is the
   same glob for the raw and the label.
2. Label: with `colours` and no `masks`, the error names the first image and its stem and lists the folders again; write
   `masks` from the mask folder's file name. A `masks` that some image has no file for fails at open, with the
   number of such images and one of them (`Images/1.png -> Masks/1_mask.png, which is not in the zip`).
3. Label: with `masks` and no `colours`, open decodes the first image's mask and the error lists the colours it holds with their
   pixel counts. That is a start, not the table: take the table from the dataset's legend where it has one and
   say in `reasons` where the order comes from. A mask with a colour the table lacks raises when it is read and
   names the colour; appending it keeps the ids already given.
4. With no `canvas`, open reads the header of every file and the error gives the range of heights and widths,
   the highest and the widest file, and the canvas that holds them all. Measure with the **label** binding: it
   reads the masks' headers, and masks are small and lie together, so it costs about the bytes of the mask
   folder (88 MB in the example), where the raw form reads one 1 MiB block per image, up to the whole zip. A
   mask has its image's size (checked at every read), so the canvas is the raw's too.
5. Raw: bind without `alpha`. An image whose alpha is not opaque raises when it is read and says how many pixels
   and where. Decide from that and from the dataset whether the stored samples under those pixels are picture
   (`alpha: drop`) or not (this snippet then does not fit). Alpha is not in a header, so only reading every image
   finds every such file; an image that was never read can still raise in a later job.

With all of them, open reads the zip's directory and nothing else.

## What the fill means

- The 0 around an image is not data, and the 0 around a mask is not an annotation. Inside a mask, id 0 is `colours[0]`; outside, it is fill. The two
  cannot be told apart by value, only by the mask's height and width.
- Raw and label have the same frame, so a crop that reaches into the fill shows black in
  the raw and unlabelled in the label, at the same pixels.
- Keep the canvas tight: the largest height and the largest width, no more.
- The planes are independent pictures. Position on the canvas means nothing.

## Known limits

- **`alpha: drop` reads pixels the file marks transparent as picture**, with whatever samples are stored under
  them, and applies to every image of the array. It does not blend, blank or mark them, and the label knows
  nothing of alpha: a mask's ids under transparent pixels are returned as stored.
- A grey image is three equal c planes; there is no one-plane form.
- 8-bit PNG images only in the raw form. 8-bit RGB masks only. An RGBA mask, an RGB mask with a `tRNS` chunk, a 16-bit mask and colour-coded JPEG or
  TIFF masks raise. A palette PNG's ids are its stored indices and a grey PNG's its values; this snippet does not
  read them.
- Exact colours only: no tolerance and no "other" id. One colour per id, at most 256 colours.
- With all params given nothing but names is checked at open. A mask of a kind not read, of another size than
  its image, larger than the canvas or with an unlisted colour raises when `read` reaches it, on that plane.
- The pairing is by construction, not checked across arrays: the raw and the label must be bound with the same
  urls, `glob` and `canvas` (to this snippet, or the raw to `jpeg-png-zip-canvas-glob-krokicki-65`, which sorts
  and centres the same way).
- One mask per image, in the same zip, named from the image's stem. Masks in another zip, several masks per
  image and masks named by a table are not read.
- Reading a mask costs its bytes and the first 1 MiB block of its image (for the size check). In a crop job the
  raw of the same plane reads that block anyway.
- Each file is decoded whole and each plane is a full canvas in memory (`height x width` bytes for a label,
  three times that for a raw); reading a z range stacks that many canvases.
- RGB, grey and grey+alpha images, JPEG images (for the label's size check), stored members, nested zips and a
  server without Range were exercised on synthetic data only. The example holds deflated, non-interlaced 8-bit
  RGBA images and RGB masks in a plain zip URL.

## Example

`examples/zenodo-21931379-hcci-sem-phase-segmentation.yaml`: SEM micrographs of high-chromium cast iron with
phase masks (Zenodo 21931379), one zip of 4,300,445,667 bytes with 1,570 deflated members: `Images/<n>.png` and
`Masks/<n>_Mask.png` for 774 numbers, `Classes.txt` (the palette), a metadata spreadsheet, and macOS sidecars,
some of them inside the picture folders (`Images/._8.png`, `Masks/._91_Mask.png`), which is why the glob is
`Images/[0-9]*.png` and not `Images/*.png`.

- raw 0: the 774 images, array `(774, 3, 2019, 2889)`; label 0: their masks, array `(774, 2019, 2889)`, ids 1..7.
- Plane order: `Images/1.png`, `100`, `101`, ... (the masks alone would sort `Masks/100_Mask.png` first).

The whole zip was downloaded and every image and mask decoded separately (`imagecodecs`, no snippet code):

- **Images**: all 774 are 8-bit RGBA, not interlaced, and R = G = B at every pixel of every image (grey
  micrographs saved as RGBA), so the three c planes of the raw are equal.
- **Sizes**: 12 sizes, 1762x2476 to 2019x2764 (height x width), heights 1762 to 2019 and widths 1959 to 2889, 60
  to 66 images of each; the numbers of one size do not form runs (1922x2860 is among 1..356, 1810x2697 among
  7..362). Every mask has its image's size. On the canvas `[2019, 2889]` 13.8% of the array is fill.
- **Alpha**: 762 images have alpha 255 everywhere. **12 do not**: 99, 100, 158, 163, 188, 189, 196, 198, 273,
  426, 433 and 434, with 112 to 12,036 such pixels each (0.002% to 0.26% of the image, 60,358 pixels in all).
  Every one of these pixels lies within 18 pixels of its image's border (within 7 in all but image 158), in a
  band along one or more edges. In 8 of the images the lowest alpha is 0: the fully transparent pixels hold 255
  in 7 of them and mostly 0 in image 426, and the partly transparent ones hold grey values in the image's range.
  The binding gives `alpha: drop`, so these pixels read as stored; without it
  those 12 planes raise, here and in `jpeg-png-zip-canvas-glob-krokicki-65`. The deposit does not say what the
  transparent pixels are, and the masks give them classes like any other pixel.
- **Masks**: all 774 are 8-bit RGB, not interlaced, and hold only the 7 colours of `Classes.txt` (2 to 4 per
  mask): no black, no in-between colour. `[0, 0, 0]` is first in the table as id 0, which no mask pixel has, so
  id 0 is the fill alone. Share of the mask pixels per id 1..7: 15.8%, 7.8%, 27.6%, 24.3%, 2.2%, 16.6%, 5.6%;
  id 3 (eutectic carbides) is in all 774 masks, the others in 254 to 260.

What was tested:

- All 774 planes of both arrays were read through the snippet from the downloaded zip and compared with that
  decoding: each raw plane holds its image's R, G, B at rows `(2019 - h) // 2`, columns `(2889 - w) // 2` and 0
  elsewhere, each label plane the ids of its image's mask there (mapped by a separate comparison per colour) and
  0 elsewhere, with no difference; a 256x256 region of each label plane likewise. Without `alpha` the same 12
  planes raise and the other 762 equal the planes of `jpeg-png-zip-canvas-glob-krokicki-65`.
- From zenodo.org through the harness's `io`: `harness smoke` (ok, both shapes, 7,575,523 bytes), `harness
  crop --n 4` (4 crops, none rejected, 10,721,251 bytes), and the
  pairs 828 (1792x1959, an ordinary one), then 1 (1922x2860, plane 0, another size), 99 and 434 (non-opaque
  alpha) and 830 compared with the downloaded copy, raw and label, with no difference. Opening both arrays cost
  235,491 bytes (the zip's directory); a label plane 1 to 3 MiB, a raw plane 2 to 5 MiB.
- The snippet's own errors on the downloaded zip, one missing param at a time: the folder list, the first
  image and its stem, the colours of `Masks/1_Mask.png` (3 of the 7), and the canvas `[2019, 2889]`, the same
  from the 774 mask headers (label form) and from the 774 image headers (raw form). Against zenodo.org the
  measuring open of the label form was stopped after 19 minutes, at 35 of the about 85 blocks of 1 MiB the mask
  folder lies in: the host's 429 answers (below), not an error.
- Synthetic zips over the harness's range server cover the rest: the order of planes against the mask names,
  regions, every error and its list, the kinds of file not read, nested zips, a server without Range.

zenodo.org answers many range requests with 429 and the harness waits as told: smoke took 3.5 and 4.5 minutes and the
five pairs 9.5 minutes for 32 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
