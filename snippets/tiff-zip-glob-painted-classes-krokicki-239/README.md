# tiff-zip-glob-painted-classes-krokicki-239

Reads a set of single-page 8-bit RGB TIFF files that are **a grey image with sparse class annotations painted
over it in colour**, and presents it as one array of class ids: one file per z plane in name order (`zyx`,
`uint8`), or `yx` for a single file.

Such files come from annotating in ImageJ: the grey image is converted to RGB and the annotator paints a few
strokes per class in a pure colour, red for one class and blue for another. ImageSURF's
`training-annotated/` images are of this kind. A pixel is then either

- **grey**, its three samples equal (`r = g = b`): the image showing through, unlabelled, **id 0**, whatever
  its value, black `(0, 0, 0)` and white `(255, 255, 255)` included; or
- **paint**, its samples not all equal: its id is the place `classes` gives its exact colour, the first entry
  being id 1.

A painted colour that `classes` does not list raises; its class is never guessed and it is never read as
unlabelled.

The other snippets for RGB label TIFFs each assume something these files do not have:
`tiff-zip-glob-rgb` (`samples: onehot`) wants every pixel set in at most one sample, and a grey pixel is set in
three; `tiff-zip-staged-glob-hue-classes-krokicki-223` wants every pixel black or one pure hue, and reads grey
as the hue white, which must then be a class.

## Params

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`, case-sensitive; `*` also crosses `/`), e.g.
  `https://.../example.zip::example/training-annotated/t[0-9][0-9].tif`. A glob is expanded with `io.expand` and its matches are taken in name order, without macOS sidecars
  (`__MACOSX/...`, `._name`); several URLs are concatenated in binding order. **How to choose them:** bind a
  glob. When it matches nothing, or a member named in full is not in the zip, the error lists what the zip or
  directory holds, per folder the number of files and the first six names, and the folder of the painted
  images is read from it.
- **`classes`** (needed): a list whose k-th entry is the painted colour `[r, g, b]` of class id k, the first
  being id 1. The colours are the exact stored samples, integers 0..255: `[[255, 0, 0], [0, 0, 255]]` reads
  pure red as 1 and pure blue as 2. An entry may be a list of colours that are one class:
  `[[[255, 0, 0], [255, 128, 0]], [0, 0, 255]]`. A grey colour is refused, since grey is the image; so is a
  colour listed twice. A class that no pixel has is fine. **How to choose it:** bind the label without
  `classes`. `open_array` then raises and counts the colours of five planes spread through the stack:
  `plane 1 ('t02.tif'): (255, 0, 0) in 2333 pixels, (0, 0, 255) in 2087 pixels, grey (r = g = b, unlabelled)
  in 3995580 pixels, of 4000000 pixels; plane 3 ...`. Give every colour found a class. Which class a colour
  is comes from the record or the deposit, and the binding's `reasons` say where. A plane with a painted
  colour that no entry lists raises when it is read, counting that plane's colours, so a colour the five
  planes missed is added from that error. It is declared `required: false` only so that a binding without it
  reaches this snippet's error instead of the loader's.
- **`pair_urls`** (optional): the `urls` of the array this one pairs with, the label's raw, as that array's
  binding lists them. `open_array` resolves them as it resolves its own and raises unless both give the same
  file names, without folders and extension, plane for plane; the error lists the names found on one side
  only and the first plane that differs. No file of the other array is opened. Without it the pairing rests
  on the binding's `reasons`, since the harness compares shapes only. The array it pairs with must take its
  files in name order too, as a snippet does that expands a glob with `io.expand`.

## What the array is

- **Files.** Every file must be a TIFF of exactly one page: RGB, 3 samples of `uint8`, stored per pixel or as
  separate planes, in any compression tifffile and imagecodecs decode. The first file is checked at open and
  gives the array its shape; each other file is checked when its plane is first read, and one of another
  shape raises there. A grey page (no colours, so no paint), RGBA, 16-bit RGB, palette, multi-page and
  non-TIFF files are refused, naming the file and what it is.
- **Axes.** `zyx`, z being the files in the order above; `yx` for one file.
- **Values.** `uint8` class ids: 0 for grey pixels, `1..len(classes)` for paint.
- **Access.** `plane`: a file is one plane. A stored zip member or a plain URL on a server that honours Range
  is read through `io.open`; a deflated member, or a server without Range, raises `NeedsFetch` and is staged
  whole with `io.fetch`. `open_array` reads the first file's header and decodes no pixels. A read decodes its
  file's page whole, classifies the whole plane and returns the region asked for; the plane classified last
  is kept, so the crops of one plane cost one decode. Classifying the whole plane is deliberate: a colour
  without a class anywhere in a plane fails every read of that plane, not only the crops that touch it.
- **Voxel size:** `None`, always. No calibration is read from the TIFF.

## Known limits

- **Paint in a grey colour is not seen.** A class painted in white, black or any grey cannot be told from the
  image by its colour, and `classes` refuses such a colour. Whether a set has one is found by comparing the
  painted images with the unpainted ones, which this snippet does not read; for the example that comparison
  was made apart from the snippet (below).
- **A coloured image under the paint is not read.** Every pixel that is not grey must be paint of a listed
  colour. A paint that is blended with the image (a transparent overlay), antialiased, or saved through JPEG
  gives many colours; the error then lists the twelve most frequent and sums the rest.
- The colours of a plane are checked when it is read, not at open: an unlisted colour in a plane no crop
  touches is not found. All planes of the example were read (below).
- 255 classes at most; 8-bit RGB only; one page per file; no pyramid levels.
- Memory: one decoded page (3 bytes a pixel) and its ids. A page too large for the job raises `MemoryError`.
- Over HTTP each deflated member costs a header request and its compressed bytes, per plane read. Zenodo
  answered many of these requests with 429 while this snippet was written; the harness waits and asks again.

## Example

`examples/zenodo-819511-imagesurf-moab2-amyloid.yaml`: the ImageSURF MOAB2 example (Zenodo 819511), confocal
images of amyloid immunolabelling in mouse cortex. `imagesurf-moab2-example.zip` (156,324,701 bytes, 60 TIFF
members, all deflated) holds `training-raw/t01 ... t10.tif` (grey `uint16`, 2000 x 2000, LZW),
`training-annotated/t01 ... t10.tif` (RGB `uint8`, 2000 x 2000 x 3, uncompressed pages in 32 strips,
120,005,890 bytes that the zip deflates to 30,988,787) and
`training-unannotated/t01 ... t10.tif` (grey `uint8`, the intensity-scaled image the annotator painted on),
besides ten unannotated images and ImageSURF's own outputs.

- Raw 0 and raw 1 are read by `tiff-zip-glob-rgb`, as the match found: `zyx` (10, 2000, 2000) `uint16` each.
- Label: `training-annotated/t[0-9][0-9].tif` with `classes: [[255, 0, 0], [0, 0, 255]]` and `pair_urls`
  naming raw 0: `zyx` (10, 2000, 2000) `uint8`, id 1 signal (amyloid, red), id 2 background (blue), id 0
  unlabelled.

**All ten label members were read and counted.** Of 40,000,000 pixels, 33,539 are red `(255, 0, 0)`, 26,828
are blue `(0, 0, 255)` and 39,939,633 are grey; no pixel has any other colour, so the paint is not blended or
antialiased. 0.15% of the pixels are labelled:

| member | red, id 1 | blue, id 2 | member | red, id 1 | blue, id 2 |
|---|---|---|---|---|---|
| t01 | 4,905 | 3,798 | t06 | 3,519 | 1,945 |
| t02 | 2,333 | 2,087 | t07 | 2,350 | 2,000 |
| t03 | 3,314 | 3,079 | t08 | 1,330 | 1,796 |
| t04 | 1,155 | 2,308 | t09 | 3,471 | 2,314 |
| t05 | 6,338 | 3,644 | t10 | 4,824 | 3,857 |

**The colours alone are enough here.** Apart from the snippet, each `training-annotated/tNN.tif` was compared
with `training-unannotated/tNN.tif`: in all ten every grey pixel equals the unannotated image, so the painted
pixels are exactly the pixels where the two differ (the record's definition of a label) and no label is
painted in a grey colour. `training-unannotated/` is therefore not bound.

Tested on the real files, through the loader:

- every label plane, whole and as a random 256 x 256 crop, equals ids computed apart from the snippet (1 where
  the annotated pixel is `(255, 0, 0)`, 2 where `(0, 0, 255)`, labelled exactly where annotated and
  unannotated differ); every plane of raw 0 equals `tifffile.imread` of `training-raw/tNN.tif` for the same
  NN, so the two arrays pair plane for plane;
- the red strokes lie on bright raw and the blue ones on dark raw: the median raw value under id 1 is 341 ...
  1272 per image, under id 2 it is 123 ... 153, and the image median is 130 ... 140;
- `harness smoke`: `ok`, raw (10, 2000, 2000) twice and label (10, 2000, 2000), no warnings, 13,900,777
  bytes fetched;
- `harness crop --n 8 --seed 4` made eight crops, seven of raw 0 (z 4 and z 9) with their label and one of raw
  1 without; the four crops placed on an annotation all hold id 1 and three of them id 2 as well (1,691 and
  465 pixels in the first), and in `harness preview` the id 1 outlines lie on the plaques and the id 2
  outlines on dark background.
  `harness verify` reported only `crop.json has no licence` for each, the issue's record block having no
  licence. With raw 1 in the binding the sampler draws either raw: with seed 239 (`--n 4`) and seed 7
  (`--n 8`) every crop came from raw 1, which has no label, so a test run may show no label at all;
- `harness describe --binding`: 2 ids (1 and 2) at z 1, 5, 7 and 9, only id 2 in the central window at z 3,
  `fraction_nonzero` 0.0014 ... 0.0037;
- bound without `classes`, with `classes: [[255, 0, 0]]` and with a glob that matches nothing, smoke failed
  with the three errors described above: the colours of planes 1, 3, 5, 7 and 9; `3798 pixels are painted in
  a colour that params.classes [[[255, 0, 0]]] does not list: (0, 0, 255)`; the zip's five folders with their
  file counts.

Not from real data, on zips and a directory index written for the purpose and served by the harness's range
server: stored and deflated members; LZW pages, separate sample planes and 7-row strips; one member (`yx`);
members named one by one in binding order; a plain URL with and without Range; a directory glob; black and
white grey pixels; three colours, reordered and merged `classes`; a plane without paint; an unlisted colour at
read; a full-colour page; malformed, grey and repeated `classes`; `pair_urls` that pair, that miss a file and
that differ in order; macOS sidecars in and out of a glob; a missing member; a file named twice; grey, RGBA,
16-bit, two-page, palette and non-TIFF members; a second file of another shape.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
