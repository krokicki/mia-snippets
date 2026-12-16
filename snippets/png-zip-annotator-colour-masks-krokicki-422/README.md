# png-zip-annotator-colour-masks-krokicki-422

Reads the instance masks of the images in a zip where the masks are pictures named after their image and the
person who drew them: 8-bit RGB PNGs in which every object is filled with one flat colour on black, the colours
chosen file by file, as `annotations/<image>_<annotator>.png` beside `original_png/<image>.png`. It gives one z
plane **per image** (`zyx`, `uint16` instance ids), so the array pairs plane for plane with the raw that reads
the images, whatever the number of mask files.

Why it exists: in `zenodo-12193890-egfp-galectin3-u2os-cells` the hand-drawn cell outlines are stored as
`<split>_cells/annotations/<image>_<XX>.png`, XX being the initials of one of four annotators (RA, MA, SK, SA),
and some images were drawn by two or three of them: 39 masks for 36 training images, 15 for 12 test images. A
glob over `annotations/*.png` therefore has more planes than the raw, in an order that slips after the first
image with two masks. `png-zip-colour-instance-ids-krokicki-287` reads such masks as ids but takes the mask
files as its urls, one plane a file, so a binding would have to name every mask by hand in the raw's order;
`png-rgb-colour-class-ids` wants one colour table for all files and reads a colour as a class. This snippet
takes the images' urls and finds each image's mask by name.

## What the urls and params say

- **URLs: the images**, exactly as the raw array names them: zip member globs `<zip url>::<pattern>` or members
  `<zip url>::<member>` (`fnmatch` syntax; `*` also crosses `/`). A glob is expanded with `io.expand` and
  sorted by name as strings; several urls are concatenated in binding order, as `png-zip-grey-glob-krokicki-92`
  does, so plane k here is the mask of plane k there. The images are never fetched: only their names are used
  (a named member that the zip does not hold raises). Two images of one file name in one zip raise, as does an
  image named twice.
- **`masks`** (needed): the member name of one image's mask, in the zip that holds the image, as literal text
  with `{stem}` for the image's file name without folders and extension and `{annotator}` for who drew it:
  `train_cells/annotations/{stem}_{annotator}.png`. Choose it from the zip's listing: without the param, or
  when it names no member for any image, open raises with the zip's folders, the number of files in each and
  one file name of each, e.g.

  ```
  params.masks is needed, the member name of an image's mask.
  https://zenodo.org/records/12193890/files/development_cells.zip has development_cells/annotations/ (12
  files, e.g. MFGTMPcx7_170624160001_C23f08d1_RA.png); development_cells/normalized_png/ (12 files, e.g.
  MFGTMPcx7_170624160001_C23f08d1.png); development_cells/original_C01/ (12 files, ...
  ```

  `{annotator}` may stand before `{stem}` or be a folder (`masks/{annotator}/{stem}.png`). A pattern without
  `{annotator}` (`annotations/{stem}_objects.png`) gives every image the one mask it names, and `annotators`
  is then left out.
- **`annotators`** (needed with `{annotator}`): the names whose masks are read, in the order of preference. An
  image gets the mask of the first name in the list that it has; its masks by the others are not read. One
  name gives that annotator's masks alone. Choose it from the error that open raises without it, which lists
  what the masks of the images offer:

  ```
  params.annotators is needed: ... The masks of the 12 images name 'SK' (8 images), 'MA' (4 images),
  'RA' (2 images), 'SA' (1 image); 2 images have masks of several (MFGTMPcx7_170607050001_I02f15d1:
  ['RA', 'SA', 'SK'], MFGTMPcx7_170731090001_I12f05d1: ['MA', 'SK']) and 0 have none
  ```

  The file does not say whose mask is better, so the order is the binding's decision and its `reasons` give
  it (the record or its paper may name a reference annotator; where they do not, the annotator who drew the
  most masks keeps the labels as uniform as they can be). A name of which no image has a mask raises with the
  same list, so a misspelt name does not silently change the order.
- **`without_mask: leave_out | empty`**, optional: what an image becomes that has no mask of the `annotators`.
  Without it open raises, naming those images and the annotators each does have, and the remedy is usually
  another name in `annotators`. `leave_out` makes such an image no plane: the planes are the images that have
  a mask, in the urls' order, and **the raw must leave the same images out** (for
  `png-zip-grey-glob-krokicki-92`, its `skip`, or the images named as urls of their own), or the arrays do not
  pair; the harness sees it only when the plane counts differ. This is how one annotator's masks alone are
  bound. `empty` makes it a plane of zeros, which states that the image shows no object: right only where
  that is what a missing mask means, wrong for an image that nobody of the list annotated.
- **`same_colour: split | merge`**, optional. Bind without it first. A mask in which some colour has several
  pieces then raises at `read`, and the error is what the choice is made by: how many of the file's colours
  have several pieces, and for the first of them the colour and the pixel count and bounding box (`y`, `x`
  ranges) of each piece, e.g.

  ```
  ..._B14f07d1_MA.png: params.same_colour 'split' or 'merge' is needed: 1 of the 35 colours have several
  pieces, [0, 128, 128]: 2339 px at y 1049..1103, x 229..303; 4295 px at y 1051..1103, x 76..225. ...
  ```

  Choose `merge` when the pieces belong together: one object drawn as one outline and cut by a neighbour
  drawn over it or by the picture's edge, typically a few pixels beside a large piece, or pieces that all end
  at the border. Choose `split` when the pieces of a colour are whole objects in different places: the
  painter had fewer colours than the picture has objects and a colour came back. Masks in which every colour
  is one piece read the same with `split`, with `merge` and without the param. Say in `reasons` what the
  pieces looked like.

  `smoke` reads plane 0 only, and a colour may have several pieces in a later file only. Read more planes
  before leaving the param out: `harness describe --binding ... --planes N` reads N planes of each label
  array through the snippet and reports this snippet's error for each plane that raises.

No param needs anything but the zip's listing and this snippet's own errors.

## What a mask becomes

The ids of a plane are made from its mask file alone. There is no colour table, in the binding or anywhere else.

- Black `[0, 0, 0]` is 0, the background.
- A **piece** is a set of pixels of one colour that hang together, where two pixels touch by an edge or by a
  corner. Two objects that touch stay apart because their colours differ.
- When every colour of a file is one piece, each colour is one object and gets one id.
- When a colour has several pieces, `same_colour` decides: `split` gives every piece its own id, `merge` gives
  the pieces of one colour one id. Without the param such a file raises at `read`.
- Ids run from 1 with no gaps, in the order in which a row by row reading of the file first meets each object.
  They are unique within a plane and say nothing across planes or annotators: id 7 of one plane and id 7 of
  the next are unrelated objects.

The colours are compared exactly: a colour that differs by one step in one sample is another object. The
snippet does not smooth, threshold or drop small pieces.

- **Axes.** Always `zyx`, also for one image, as `png-zip-grey-glob-krokicki-92` reads the images.
- **Dtype.** `uint16`. A file with more than 65535 objects raises; that is not a mask of flat colours.
- **Shape.** The number of images (less those left out) and the height and width of the first mask. A mask of
  another size raises at `read` of its plane. The images' own size is not read; the harness compares the
  label's shape with the raw's.
- **Access.** `plane`: an id depends on every pixel of its file, so any region of a plane costs fetching and
  decoding the mask and numbering its objects. A stored member is read by range through `io.open`; a deflated
  member raises `NeedsFetch` and is staged with `io.fetch`, one request for the member. The last mask read is
  kept as ids, so the patches of one plane cost one file.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

`open_array` expands the urls, lists each zip and reads the first mask's PNG header, nothing else.

## Known limits

- The masks are members of the zip that holds their image. Masks in another zip, in an HTTP directory or as
  plain urls are not found; `png-zip-colour-instance-ids-krokicki-287` reads mask files named as urls.
- One mask per image. Where several annotators drew an image, the array holds the first of the list; the
  others are not read and are not compared. Binding a second array for a second annotator needs a raw of the
  same images (`without_mask: leave_out`), which shows those images twice to whatever samples the raws.
- A mask is found by its exact name. Where one image's name followed by an annotator's is also another
  image's name followed by another annotator's (`a` + `b_RA` and `a_b` + `RA`), the list of names in the
  error shows both readings; a binding whose `annotators` makes one file the mask of two images raises.
- A mask file that belongs to no image the urls name is ignored, without notice.
- Two objects of one colour that touch are one piece and get one id under either choice of `same_colour`,
  which is one choice for the whole array.
- Only black is background. A mask on a white or grey ground reads the ground as one large object.
- Masks with blended edges (anti-aliased outlines, JPEG-like noise, a picture resized with interpolation)
  have a rim of many colours around each object; each becomes a small object, and the ids are not usable.
  The number of objects in a plane, against the number expected, shows it.
- Only the first mask is looked at when the array is opened. A later mask of another size or kind, or with a
  colour in several pieces while `same_colour` is absent, shows at `read` of its plane.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise (a grey or palette mask stores its ids
  as its values and belongs to another reader), and so does an RGB file with a `tRNS` chunk.
- Each mask is fetched and decoded whole (`imagecodecs`) and held as 24-bit colours and as ids, a few tens of
  bytes a pixel, so this is for tiles and fields of view, not for whole slides.
- Over HTTP every deflated member is its own request, made when its plane is first read.

## Example

`examples/zenodo-12193890-egfp-galectin3-u2os-cells.yaml`: 60 fields of U2OS cells expressing EGFP-Galectin-3
(1104x1104, 8-bit grey PNG) with hand-drawn cell outlines, in three zips (development 12 images and 12 masks,
test 12 and 15, train 36 and 39). Three raws read by `png-zip-grey-glob-krokicki-92` and three labels read by
this snippet, all `zyx`, `(12 | 12 | 36, 1104, 1104)`, with `annotators: [SK, MA, RA]` and `same_colour:
merge`.

While the snippet was written the three zips were staged whole and every file of them was looked at:

- all 60 images are 8-bit grey and all 66 masks 8-bit RGB, 1104x1104, with no chunks besides `IHDR`, `IDAT`
  and `IEND`, every member deflated; every mask is `<image>_<XX>.png` of an image in `original_png/` of its
  zip, and every image has a mask. SK drew 30 masks, MA 25, RA 10 and SA 1; five images have several
  (train G15f03d1, I12f07d1 and K05f07d1: MA and SK; test I02f15d1: RA, SA and SK; test I12f05d1: MA and SK);
- the masks hold 5 to 75 colours each, with samples in steps of 64 (three masks in steps of 32), on black;
- every plane, for every mask an order of the annotators can choose (all 66), read through the snippet with
  `split` and with `merge`, equals a labelling of the same file made another way (the smallest pixel index
  spread over neighbours of the same colour), and a region read equals the region of the plane;
- 9 of the 66 masks have one colour with several pieces. In 8 of them the pieces are a cell and one to four
  bits of 1 to 7 pixels, 2 to 10 pixels from it (13 bits in all, 11 of them with nothing but black around
  them: loose pixels of a thin tip of the cell's outline); in the ninth (train B14f07d1_MA) two pieces of
  2339 and 4295 pixels, 4 pixels apart, both end at the bottom edge of the picture, one cell whose outline
  dips below the edge. Each colour is one drawn outline, so the binding sets `same_colour: merge`; `split`
  would add 14 objects, 13 of them of a few pixels;
- the 60 planes the binding reads hold 1961 objects, 5 to 75 a plane (30 planes from SK's masks, 21 from MA's,
  9 from RA's); plane k of each label is the mask of the image that is plane k of its raw, by name, and the
  mean image value under the labelled pixels is 2.1 to 4.5 times the mean elsewhere in each of the 60 pairs.

On Zenodo itself, with `MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke` on the binding is `ok`: three raws and three labels of `(12 | 12 | 36, 1104, 1104)`, 2.5 MB
  fetched for the six first planes. It warns that the label dtype `uint16` is not the record's `uint8`, which
  describes the stored RGB samples.
- `harness describe --binding --planes 12` is `ok` and reads 12 planes of each label, all 12 development
  planes among them: plane 0 is `..._C23f08d1_RA.png` (11 colours) and plane 1 `..._B23f07d1_MA.png` (37
  colours), the mask that a colour table of the first one fails on. On the central 1024x1024 pixels it counts
  1101 ids, 1079 of them one 4-connected component. The 22 others are no second objects: describe counts
  pieces that touch by an edge, so pixels that hang on to their cell by a corner only (one piece here, under
  `split` as well) count as components there, as do the pieces of the colours that `merge` joins and a cell
  that the edge of the central region cuts in two.
- `harness crop --n 4` makes 4 crops with no rejection, and `harness preview` draws the outlines along the
  edges of the cells in the raw crops. `harness verify` then finds each crop whole and reports only that
  `crop.json` has no licence, which the record block of the issue does not carry.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
