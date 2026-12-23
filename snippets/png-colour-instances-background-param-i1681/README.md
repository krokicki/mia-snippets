# png-colour-instances-background-param-i1681

Reads colour-rendered instance mask PNGs and presents them as one `uint32` array of **instance ids**: one integer
`yx` plane per file, one file per z plane, or no z axis for a single file.

Such a file is a picture of a label image, as a plotting library saves it: every object is drawn in a colour of
its own, taken from a colour ramp over the ids of that file, and the background is drawn in a colour too, the
ramp's first, which is not black. Two things follow, and they are why the other colour readers do not fit:

- **No colour table fits a set of files.** Each file has its own colours, as many as it has objects. A reader
  that maps one table to class ids (`png-rgba-colour-class-ids-i541`, `png-colour-class-masks-zip-canvas-i439`)
  cannot be given one, and its ids would be classes.
- **The background is not known from the pixels.** `png-colour-coded-instances-i324` takes black and has no
  param for another colour: on these files it reads the background as one more object, every pixel nonzero.

Here the binding names the background colour and the ids are made per file.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. Plane z is the z-th file. A label array pairs
  plane for plane with its raw array only when the two lists of files pair; the snippet cannot check that across
  arrays, so the binding's `reasons` must say why they do. Where not every image has a mask, or the directory
  index cannot be relied on (the example below is both), name the files as plain URLs in the order of their
  raws instead of using a glob.
- **Files.** PNG colour type 6 (RGBA) or 2 (RGB) at bit depth 8. Anything else raises at `open_array` (first
  file) or `read` (the others), naming the colour type and bit depth found. An alpha sample must be 255 on
  every pixel; a file where it is not raises at `read` and the error lists the alpha values with their pixel
  counts. Every file of one array must have the first file's height and width; one that differs raises at
  `read`. Files of different sizes are separate arrays (one `labels` entry each).
- **Colours.** A pixel's colour is its R, G, B triple, compared exactly. The background colour reads as 0. Every
  other colour is an object colour, black included; the snippet needs no colour table and does not care how
  many colours a file holds.
- **Ids.** Per file, numbered from 1 without gaps in the order of each id's first pixel (top row first, left to
  right within a row). **Ids are per file**: every plane starts again at 1, so an id means nothing across z. A
  file that holds only the background colour is an all-zero plane.
- **Axes.** `zyx`, or `yx` with one file; never a `c` axis. **dtype** `uint32` always: the number of ids is not
  known before a file is read. **Voxel size:** `None`; a PNG's pHYs chunk describes print size.
- **Access.** `plane`: one file is one z plane. An id depends on the ids before it, so the whole file is
  decoded and numbered whatever region is asked for, and `read` returns that region of it. `open_array` reads
  the first file's header only (the first 33 bytes) and no pixels, except to answer a binding without
  `background` (below); `read` fetches the file it needs and keeps the last file's ids, so the crops of one
  plane decode and number it once. A stored member or a Range-capable plain URL is read through `io.open`; a
  deflated member (or a server ignoring Range) raises `NeedsFetch` and is staged whole with `io.fetch`.
- **Cost.** The numbering works on the runs of one colour along each row, in numpy. A 1960x1960 mask of the
  example decodes in about 16 ms and is numbered in 4 ms with `ids: colour`, 28 ms with `ids: region` and
  connectivity 4, 43 ms with 8. Memory is at most about 30 bytes per pixel (`region`).

## Params

- **`background`** (needed): the colour of the pixels that belong to no object, as `[r, g, b]`, three integers
  0..255 (three also for files with alpha). One colour for all files of the array.

  How to choose it without any other tool: bind the masks without it. `open_array` then decodes the first file
  and raises an error that lists the colours the file holds with their pixel counts, the most frequent first
  (up to 32, and how many more there are):

  ```
  params.background is missing: ... The first of the 40 file(s), <url>, holds 21 colour(s): [68, 1, 84]
  (3724277 px), [40, 174, 127] (15093 px), [53, 183, 120] (11433 px), ...
  ```

  The background is the colour that is no object: in a mask of separate objects it is the one with most of the
  pixels, in every file. That a colour occurs in every file does not make it the background: the last colour
  of a ramp does too, as the colour of each file's last object. The binding's `reasons` must say why that
  colour is the background. The choice is checked at every `read`: **a file in which no pixel has the
  background colour raises**, and the error lists that file's colours and pixel counts. So a wrong colour, or a
  file drawn on another background, is never read as a plane that is all object; a file drawn on another
  background goes into a `labels` entry of its own with its own colour. (A wrong colour that happens to be an
  object colour of some files is not caught there: `harness describe --binding` then shows `fraction_nonzero`
  near 1.0 on those planes.) A value that is not three integers 0..255 raises and says so.
- **`ids`** (optional): `colour` (default) or `region`; any other value raises and names the two.
  - `colour`: every colour of a file but the background is one id, wherever its pixels lie. This is a file
    drawn with one colour per object. An object drawn in two pieces is one id with two components.
  - `region`: every connected region of one colour is an id of its own. This is a file in which a colour is
    used for several objects: a ramp with fewer colours than the file has objects, or a few colours used again
    for objects that do not touch.

  How to choose it without any other tool: bind the masks once with each and run `harness describe --binding`
  on both. Where a plane has the same number of `ids` either way, the choice makes no difference there. Where
  `region` has more, the question is what the extra regions are. With `colour`, `max_components` and
  `median_components` say how many pieces the ids have: pieces of a pixel or a few beside a large region of the
  same colour are fragments of that object, and `colour` is right (the example below); a colour whose regions
  are objects of like size lying apart is several objects, and `region` is right. A file that holds more
  objects than a colour ramp has colours (256 for the usual ramps) needs `region`. The binding's `reasons` must
  say what was compared.
- **`connectivity`** (optional, with `ids: region` only; with `ids: colour` it raises, as it would say nothing):
  `4` (default) or `8`; any other value raises and names the two. `4`: pixels of one colour that share an edge
  are one region, so every id is one 4-connected component, which is what `harness describe --binding` counts.
  `8`: pixels that share an edge or a corner, so a pixel that hangs on its object by a corner stays with it, and
  two objects of one colour that meet at a corner become one id. It is chosen as `ids` is: read with both and
  look at what the extra regions of `4` are.

## Known limits

- 8-bit RGBA and RGB only. A greyscale or palette PNG, a 16-bit PNG, and colour-rendered JPEG or TIFF masks
  raise. Only RGBA files were read from a real dataset; the RGB path (colour type 2) was tested on files written
  for the test. Interlaced files are whatever `imagecodecs.png_decode` makes of them and were not tested.
- One background colour per array, and it must occur in every file. A mask that its objects cover entirely
  raises; so does a mask drawn on a background of several colours (a gradient, an image under the objects).
- Opaque alpha only. A mask that marks its background by transparency raises; the snippet does not decide what
  a transparent pixel means.
- Exact colours only. A picture with anti-aliased or JPEG-blurred borders has in-between colours along every
  border, and each of them becomes an id; nothing here detects that. The error for a missing `background`
  shows it: a mask of flat colours holds about as many colours as objects.
- The ids are only as good as the picture. Two objects drawn in one colour are one id with `ids: colour`, and
  with `ids: region` as well where they touch; the ids of the label image that was drawn are not recovered, only
  told apart, and their order here (first pixel) is not their order there.
- No id is dropped or merged by size: specks of one pixel are ids like any other.
- Ids are not stable across files, `ids` or connectivities, and not unique along z.
- Each file is read, decoded and numbered whole in memory. No pyramid levels.
- With `background: [0, 0, 0]` and `ids: region` it reads what `png-colour-coded-instances-i324` reads, with
  the same ids, except that a file without a black pixel raises here. It does not supersede that snippet.

## Example

`examples/s-biad1878-hmsc-hydrogel-cell-masks.yaml`: BioImage Archive S-BIAD1878, confocal z-projections
(uint16, 1960x1960) of human mesenchymal stromal cells in hydrogels, with manually corrected Omnipose cell masks
of the TRITC (F-actin) channel. Raw by `image-tiles-glob-i403` over the TRITC projections, label by this snippet
over `ZProj/Masks/*_masks_corrected.png`, one raw and one label entry per day folder: eleven of each, `zyx`
with 34 to 79 planes, 464 pairs in all.

What the masks hold, counted over all 464 bound files: colour type 6, bit depth 8, not interlaced, chunks IHDR,
pHYs, tEXt, IDAT, IEND; alpha 255 everywhere; 2 to 72 colours per file (median 16). `[68, 1, 84]` is the most
frequent colour of every file, 84.9% to 99.99% of its pixels: the background. Two colours occur in every
file, the ends of the ramp: it and `[253, 231, 36]`, the colour of each file's last object. The first file (`same_mechanics/D03_Nor18HA_Nor40HA`, C1ROI1) holds it on 3,724,277 of 3,841,600
pixels and 20 other colours of 24 to 15,093 px.

`ids` is left at `colour`. Read that way the 464 masks hold 8,932 ids, 1 to 71 per file (median 15). As regions
they would hold 9,829 (connectivity 4) or 9,298 (8): in 215 files some colour has more than one region. On
`same_formulations/D07_Nor4PEG_Nor8HA` B4ROI1 the regions beyond the first are 1 to 6 px each, beside a cell of
6,090 to 12,867 px of the same colour: fragments of one cell, so the colour is the object, as the record says.
Small ids are returned as they are: 308 of the 464 files hold an id smaller than 25 px, down to 1 px, against a
median cell of about 9,700 px. The masks cover 0.01% to 15.1% of a field (median 4.1%); cells the annotators
did not mask are 0. On that B4ROI1 pair the ids' outlines, drawn over the projection, follow the cells, and the
raw's mean inside the labelled pixels is 8,441 against 682 outside.

`harness smoke` passes on the binding (11 raw and 11 label arrays of equal shape, no errors, 85 MB fetched; its
only warnings are that the labels' dtype uint32 is not the record's uint8, which describes the stored samples).
`harness describe --binding` on five planes of each label array, 55 planes, the central 1024x1024 of each:
`fraction_nonzero` 0.0 to 0.17 where the draft's reader measured 1.0 on every plane, 0 to 27 ids per plane,
442 in all, of which 404 are one 4-connected component; the most components an id has is 8 (a cell and its
fragments). One of the 55 planes has no id in its centre; every file holds at least one. The raws' middle planes
measure p50 214 to 1,614 and p99 6,109 to 61,752 (uint16).

Two things about this host and record decided how the files are bound, and both hold for any other binding of
it:

- **The directory index of `ftp.ebi.ac.uk` is not stable.** Listed three times within a few minutes,
  `same_mechanics/D03_Nor18HA_Nor40HA/ZProj/` held 38 TRITC projections and its `Masks/` 39 masks; a few minutes
  later, 40 and 40. The files missing from the index answered HEAD all the while. Two globs sorted by name over
  an index that drops a file from each would pair planes with the wrong masks and raise nothing, so the binding
  names every file as a plain URL.
- **The pairs come from the record's own file list**, `Files/masks_file_list.json`: 474 masks, each with a
  `Source` attribute that names its projection (always the mask's name without `_masks_corrected.png`, plus
  `.tif`, in the parent folder). Not every projection has a mask (the folders hold 40, 45 or 80 TRITC
  projections), and ten masks of the list are empty directories on the server, not files: A4ROI3, B3ROI1,
  B3ROI2, B4ROI2, B4ROI4 of `same_mechanics/D03_Nor4PEG_Nor8HA` and C1ROI2, C1ROI5, C2ROI5, C3ROI5, C4ROI3 of
  `same_mechanics/D07_Nor18HA_Nor40HA`. They and their projections are left out, which leaves the 464 pairs.

The numbering was checked against two references written for the test (a flood fill, and a pixel-by-pixel walk
that numbers colours as it meets them) on 62 planes of random colours, blocks, sparse pixels and a spiral, with
black and a colour one sample from the background among the object colours: the same ids, pixel for pixel, for
`colour` and for `region` with both connectivities. The errors (a missing background, a file without it, a
param that does not fit, alpha, size, colour type), zip members, globs, RGB files and a server without Range
were tested through the harness loader over a local server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
