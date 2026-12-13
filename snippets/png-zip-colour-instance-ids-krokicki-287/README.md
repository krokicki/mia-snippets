# png-zip-colour-instance-ids-krokicki-287

Reads instance masks that were saved as pictures: 8-bit RGB PNGs in which every object is filled with one flat
colour on black, the colours chosen file by file. Each file becomes one z plane of integer instance ids
(`zyx`, `uint16`), never its R, G, B samples.

Why it exists: in `zenodo-6657260-aitslab-hoechst-nuclei` the hand-drawn nuclei of each image are stored as
`annotations/<image>_objects.png`, one colour per nucleus. The colours mean nothing beyond their own file (one
mask uses steps of 64 per sample, the next arbitrary colours), a mask holds up to 84 objects, and some masks use
a colour for two or three nuclei. `png-rgb-colour-class-ids` wants one colour table for all files and reads a
colour as a class; `png-zip-grey-glob-krokicki-92` wants grey pictures; `jpeg-png-zip-rgb-glob` returns the
colour samples as a `c` axis. None gives a label.

## What a file becomes

The ids of a plane are made from its file alone. There is no colour table, in the binding or anywhere else.

- Black `[0, 0, 0]` is 0, the background.
- A **piece** is a set of pixels of one colour that hang together, where two pixels touch by an edge or by a
  corner. Two objects that touch stay apart because their colours differ.
- When every colour of a file is one piece, each colour is one object and gets one id.
- When a colour has several pieces, the file does not say whether they are several objects or one, and
  `same_colour` decides: `split` gives every piece its own id, `merge` gives the pieces of one colour one id.
  Without the param such a file raises at `read`.
- Ids run from 1 with no gaps, in the order in which a row by row reading of the file first meets each object.
  They are unique within a plane and say nothing across planes: id 7 of one plane and id 7 of the next are
  unrelated objects.

The colours are compared exactly: a colour that differs by one step in one sample is another object. The
snippet does not smooth, threshold or drop small pieces; a stray pixel of a colour is an object of one pixel.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in
  binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
  and their file counts.
- **Pairing.** A raw read by `png-zip-grey-glob-krokicki-92` over `images/*.png` and this snippet over
  `annotations/*_objects.png` pair plane for plane when the mask names, with the suffix removed, are the image
  names in the same order. Both lists are sorted by the whole file name, so this holds when no image name is
  the beginning of another (`a.png`, `a_b.png` sort the other way round once `_objects` is appended); the
  snippet cannot check it across arrays, so the binding's `reasons` say why the planes pair. Where the orders
  differ, name the files as urls of their own, in the raw's order.
- **Axes.** Always `zyx`, also for one file (a stack of one plane), as `png-zip-grey-glob-krokicki-92` reads
  the images.
- **Dtype.** `uint16`. A file with more than 65535 objects raises; that is not a mask of flat colours.
- **Access.** `plane`: an id depends on every pixel of its file, so any region of a plane costs fetching and
  decoding the file and numbering its objects. A stored member or a plain url is read by range through
  `io.open`; a deflated member raises `NeedsFetch` and is staged with `io.fetch`, one request for the member.
  The last file read is kept as ids, so the patches of one plane cost one file.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

`open_array` expands the urls and reads the first file's PNG header, nothing else. Every file must be an 8-bit
RGB PNG of the first file's height and width; one that is not raises at `read` of its plane, saying what it is.

## Params and how they are chosen

- **`same_colour: split | merge`**, optional. Bind without it first. A file in which some colour has several
  pieces then raises at `read`, and the error is what the choice is made by: how many of the file's colours
  have several pieces, and for the first of them the colour and the pixel count and bounding box (`y`, `x`
  ranges) of each piece, e.g.

  ```
  ..._I10f05d0_objects.png: params.same_colour 'split' or 'merge' is needed: 8 of the 35 colours have several
  pieces, [5, 155, 153]: 1771 px at y 5..61, x 799..839; 1950 px at y 853..902, x 148..203 | [11, 8, 62]:
  1492 px at y 0..43, x 849..890; 41 px at y 939..946, x 348..354 | ...
  ```

  Choose `split` when the pieces of a colour are whole objects in different places: the painter had fewer
  colours than the picture has objects, or drew them at random, and a colour came back. Choose `merge` when
  the pieces belong together: one object cut by an occluder or drawn in parts, typically small pieces close
  to a large one of the same colour. Files in which every colour is one piece read the same with `split`,
  with `merge` and without the param. Say in `reasons` what the pieces looked like.

  `smoke` reads plane 0 only, and a colour may have several pieces in a later file only (in the example,
  plane 0 has none and planes 1, 2, 5, 7 and 9 of the development masks do). Read more planes before leaving
  the param out: `harness describe --binding ... --planes N` reads N planes of each label array through the
  snippet and reports this snippet's error for each plane that raises (cut to its first 300 characters, which
  hold the file, the number of colours with several pieces and the first of them; a crop round gives the
  whole error).

No other param: the background colour is black, and nothing about the file has to be known before binding.

## Known limits

- Two objects of one colour that touch are one piece and get one id under either choice. Where colours are
  reused this can happen by chance, and nothing in the file shows it.
- `same_colour` is one choice for the whole array. A set of masks where some colours with several pieces are
  several objects and others one object is not read correctly by either.
- Only black is background. A mask on a white or grey ground reads the ground as one large object.
- Masks with blended edges (anti-aliased outlines, JPEG-like noise, a picture resized with interpolation)
  have a rim of many colours around each object; each becomes a small object, and the ids are not usable.
  The number of objects in a plane, against the number expected, shows it.
- Only the first file is looked at when the array is opened. A later file of another size or kind, or with a
  colour in several pieces while `same_colour` is absent, shows at `read` of its plane.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise (a grey or palette mask stores its ids
  as its values and belongs to another reader), and so does an RGB file with a `tRNS` chunk, for which the
  decoder makes an alpha sample.
- An array has one height and width; files of another size are bound as an array of their own.
- Each file is fetched and decoded whole (`imagecodecs`) and held as 24-bit colours and as ids, a few tens
  of bytes a pixel, so this is for tiles and fields of view, not for whole slides.
- Over HTTP every deflated member is its own request, made when its plane is first read.

## Example

`examples/zenodo-6657260-aitslab-hoechst-nuclei.yaml`: 50 fields of Hoechst-stained U2OS nuclei (1104x1104,
8-bit grey PNG) with hand-drawn outlines of nuclei, nuclear fragments and micronuclei, in three zips
(development 10 images, test 10, training 30). Three raws read by `png-zip-grey-glob-krokicki-92` and three
labels read by this snippet, all `zyx`, `(10 | 10 | 30, 1104, 1104)`.

While the snippet was written the three zips were staged whole and every file of them was looked at:

- all 50 images are 8-bit grey and all 50 masks 8-bit RGB, 1104x1104, with no chunks besides `IHDR`, `IDAT`
  and `IEND`; in each zip the mask names without `_objects` are the image names in the same order;
- every plane of the three label arrays, read through the snippet, equals a flood fill of the same file
  decoded on its own (2113 objects, 18 to 84 a mask, 286 of them under 100 pixels), and every raw plane
  equals its decoded file;
- 35 colours have several pieces, all in 5 of the 10 development masks (44 pairs of pieces of one colour).
  The pieces are whole nuclei or micronuclei at least 94 pixels apart, so the binding sets `same_colour:
  split`. In the test and training masks every colour is one piece;
- no piece hangs together by corners only (4-connected pieces are the same 2113), and 62 pairs of objects
  share an edge, kept apart by their colours;
- the mean image value under the labelled pixels is 5.7 to 18 times the mean elsewhere in each of the 50
  pairs, which is what a mask that lies on its own image gives.

`harness smoke` on the binding is `ok` (2.8 MB fetched for the six first planes; it warns that the label dtype
`uint16` is not the record's `uint8`, which describes the stored RGB samples). `harness describe --binding
--planes 10` finds one 4-connected component for every id on the planes it reads, and `harness crop --n 4`
with `harness preview` draws the outlines around the nuclei of the raw crops.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
