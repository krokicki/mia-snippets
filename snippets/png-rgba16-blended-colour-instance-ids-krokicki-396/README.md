# png-rgba16-blended-colour-instance-ids-krokicki-396

Reads instance masks that were exported as smooth pictures: RGB or RGBA PNGs, 8 or 16 bit, in which every object
is a filled shape of one flat colour on a background colour, with anti-aliased outlines. Each file becomes one
plane of integer instance ids (`uint16`; `yx` for one file, `zyx` for several), never its colour samples.

Why it exists: in `mendeley-gtjrgwbntc-sinus-her2-singular-nuclei` the nuclei of each image are stored as
`Image <n>_MultiColour Mask_<ens|ins>.png`, a 16-bit RGBA PNG rendered from the annotation polygons with one
colour per nucleus on black. Because the outlines are anti-aliased, a rim of blended colours a few
pixels wide lies around every nucleus: Image 1 has 21 nuclei and 7971 distinct colours. `png-rgb-colour-class-ids`
and `png-zip-colour-instance-ids-krokicki-287` read 8-bit RGB only and compare colours exactly, so every rim
colour would be a class or an object of its own; `png-field-sample-geojson` returns one sample plane.

## What a file becomes

The ids of a plane are made from its file alone. There is no colour table, in the binding or anywhere else.

- **Background.** The pixels of the background colour (`background`, black when absent) are 0.
- **Flat block.** A 3x3 block of pixels of one colour other than the background colour. The filled inside of
  an object has such blocks; a blended rim, where the colour changes from pixel to pixel, has none.
- **Object.** A set of pixels of one colour that touch by an edge (4-connected) and hold a flat block. Each
  is one object and gets one id. Ids run from 1 with no gaps, in the order in which a row by row reading of the
  file first meets each object. They are unique within a plane and say nothing across planes.
- **Edge pixels**: every other pixel, i.e. the blended rims and any stray pixel. The objects grow over them
  ring by ring: an edge pixel that touches an object by an edge joins it when its colour is nearer, as a
  distance in R, G, B, to the object's colour than to the background colour. For a pixel that is a blend of one
  object and the background this means that the object covers more than half of it, which is where a rendering
  without anti-aliasing would have put the outline. Where an edge pixel touches several objects it joins the
  one with the nearest colour (the lower id when two are equally near), and a pixel as near to the background as
  to the object stays 0. A ring is chosen as a whole before it is added, so the result does not depend on any
  order of the pixels within it. An edge pixel that joins nothing reads 0.

Two objects that touch stay apart, because their colours differ and each rim pixel between them goes to the
nearer colour or, when it is nearer to the background colour than to either, to 0. A colour that is used for
two objects in one file gives two ids, since they are two sets of pixels; nothing is merged by colour.

The colours are compared exactly when the objects are found: there is no tolerance, no smoothing and no
smallest size besides the 3x3 block.

- **URLs.** Each url is a plain PNG url, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax). A
  glob is expanded with `io.expand` and sorted by name; several urls are concatenated in binding order, and a
  file named twice raises.
- **Axes.** `yx` for one file, `zyx` for several, one file per z plane. A label of several files pairs with a
  raw of as many files in the same order; the snippet cannot check that across arrays, so the binding's
  `reasons` say why the planes pair.
- **Dtype.** `uint16`. A file with more than 65535 objects raises.
- **Files.** PNG colour type 2 (RGB) or 6 (RGB with alpha) at bit depth 8 or 16, interlaced or not. The alpha
  sample must be one value in the whole file, and is then ignored; a file whose alpha varies raises with the
  values, because what a partly transparent colour looks like depends on what lies under it. Grey and palette
  PNGs raise at `open_array` (first file) or `read`: their ids are their values or indices, another reader's
  work. Every file must have the first file's height and width.
- **Access.** `plane`: an id depends on every pixel of its file, so any region of a plane costs fetching and
  decoding the file and finding its objects. A plain url or a stored member is read through `io.open`; a
  deflated member raises `NeedsFetch` and is staged with `io.fetch`. The last file read is kept as ids, so the
  patches of one plane cost one file. `open_array` reads the first file's 33-byte PNG header and no pixels.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

## Params and how they are chosen

Neither is needed for a mask on black, and neither needs anything but this snippet's own errors.

- **`background: [r, g, b]`**, optional, black when absent. The colour between the objects, in the file's own
  samples: 0..255 for an 8-bit file, 0..65535 for a 16-bit one (white is `[65535, 65535, 65535]` there). A
  file that has no pixel of the background colour raises at `read`, and the error lists the file's most
  frequent colours with their pixel counts:

  ```
  w.png: no pixel has the background colour [0, 0, 0] (params.background, black when absent). The file has 60
  colours; the most frequent, as [r, g, b]: pixels, are [255, 255, 255]: 4434, [200, 30, 30]: 304, ...
  ```

  A file with pixels of other colours than the background's but no flat block raises in the same way (outlines
  without a filling, a picture without flat colours, or another background); a file that is all background is
  an empty mask and reads 0.

  The ground of a mask is the colour with by far the most pixels. A file where no colour stands out so (a
  photograph, an overlay of the outlines on the image) is not an instance mask and is not bound.
- **`objects: [n, ...]`**, optional: a check, not a choice. The number of objects each file holds, one integer
  for each file of the array in its order (`[21]` for one file). A file that holds another number raises at
  `read`, and the error is the snippet's report of the file: the number of objects and of colours, the
  background, how many edge pixels there are and how many of them joined an object, and for each object (the
  first 40) its id, its colour, its pixel count (flat and edge) and its bounding box:

  ```
  ...: the file holds 21 objects in 21 colours, params.objects says 0. Background [0, 0, 0]; 9724 edge pixels
  (blended colours), of which 6154 joined the object they touch and 3570 read 0. The objects, colours as
  [r, g, b] in the file's 16 bit samples: id 1 [1542, 1542, 64764] (8 bit [6, 6, 252]) 1550 px (1228 flat, 322
  edge) at y 67..108, x 1292..1337 | id 2 [0, 65535, 65535] (8 bit [0, 255, 255]) 1140 px (993 flat, 147 edge)
  at y 69..104, x 717..755 | ...
  ```

  To see what a file holds, bind it once with a list of zeros. Then either leave the param out, or set it to
  the numbers found once they are the numbers expected (from the record, a table of the deposit, or a look at
  the picture), so that a file that changes, or a rule that finds something else in it, shows as an error
  instead of as other ids. Say in `reasons` where the numbers come from. `harness describe --binding` counts
  the ids of the central 1024x1024 pixels of each plane, through the snippet, without this param.

## Known limits

- Two objects of one colour that touch by an edge are one object; nothing in the file tells them apart. An
  object drawn in parts that do not touch is as many objects.
- A shape with no 3x3 block of its colour (a line, a dot, a shape under 3 pixels in either direction) is not an
  object: its pixels are edge pixels, and read 0 unless they join an object they touch.
- A rim pixel between two objects whose colours lie on one line with the background colour (blue `[6, 6, 252]`
  beside dark blue `[0, 0, 139]` on black: half-covered blue looks like dark blue) goes to the nearer colour,
  which may be the wrong object. This concerns touching objects only, and one ring of pixels.
- Where two objects touch, some pixels of the seam are nearer to the background colour than to either object
  (a half and half blend of two unlike colours is like neither) and read 0, so a line of zeros one pixel wide
  can separate touching objects.
- The colours are exact. A mask whose flat areas are noisy (a JPEG saved as PNG, a resized photograph) has few
  flat blocks or thousands of small ones; the count in `objects` or in `harness describe --binding` shows it.
  A rendering whose ground is not quite flat (a few stray pixels one step off black, as Image 1 has) is read
  correctly as long as no 3x3 block of such a colour exists; one that does would be an object, with its colour
  in the report.
- Only one background colour. Alpha is not read as "outside": a mask whose ground is transparent raises.
- An array has one height and width; files of another size are bound as an array of their own.
- Each file is fetched and decoded whole (`imagecodecs`) and held as samples, as 48-bit colours and as ids, a
  few tens of bytes a pixel: this is for tiles and fields of view, not whole slides. Growing costs one pass over
  the remaining edge pixels for every ring, so a file that is mostly gradients is slow as well as wrong.

## Example

`examples/mendeley-gtjrgwbntc-sinus-her2-singular-nuclei.yaml`: SiNuS (Mendeley Data gtjrgwbntc v3), 39
brightfield Dual-ISH images of breast cancer sections, 1600x1200, with hand annotations of singular nuclei. The
binding covers Image 1, the one image whose files have a URL in the record: the raw JPEG
(`image-tiles-glob-krokicki-9`, `cyx`), its binary mask (`png-field-sample-geojson`, `yx`) and its MultiColour
mask read by this snippet as `yx (1200, 1600) uint16` instance ids.

What was looked at while the snippet was written, on Image 1's three files:

- the MultiColour mask is colour type 6, 16 bit, 1600x1200, alpha 65535 in every pixel; its text chunks name
  Adobe Illustrator as the tool it was made with, which is where the smooth outlines come from;
- it has 7971 distinct colours: black (1,886,144 pixels), 21 colours of 623 to 1828 pixels, each an 8-bit colour
  repeated to 16 bit and each one 4-connected area, and 7949 colours of at most 70 pixels on the rims. Only the
  21 colours have a 3x3 block, so the snippet finds 21 objects, and each id is one 4-connected component;
- of the 9724 edge pixels 6154 join a nucleus (147 to 370 each) and 3570 read 0;
- the binary mask of the same folder is another rendering of the outlines, 16-bit grey. It holds 13 of the 21
  nuclei. Over those 13 the ids cover 18390 pixels, all of which have a binary value above half (the least is
  32776 of 65535), and 57 further pixels above half read 0, where the two renderings differ along an outline:
  the ids are the binary mask cut at half, to 0.3%. Exact colours alone would give 14440 of these pixels;
- the outlines of the ids, drawn over the raw, run around nuclei, and the raw is darker under 19 of the 21 ids
  than on average (the other two are pale nuclei).

The 8 nuclei that the MultiColour mask has and the binary mask of the same folder has not (ids 2, 3, 6, 8, 9,
12, 13, 18) are a difference between the deposit's two files, not something the snippet makes; the binding's
`reasons` say so, since both are bound as labels of the same raw.

Rules that Image 1 does not exercise (a background other than black, a colour used for two objects, several
files, 8-bit files, deflated zip members, the errors) were checked on rendered test pictures: ellipses drawn with
8x8 supersampling, where the ids equal "covered more than half" in every pixel that one ellipse shares with the ground, but those
within 2% of half.

Not looked at: the other 38 images and the inclusive set. Their files have no URL in the record, and the
deposit's own file links (`data.mendeley.com/public-files/...`) answer with a Cloudflare challenge, so they
could not be read while this was written. A binding over them should set or check `objects`, or read
`harness describe --binding`, before trusting the ids of a file nobody has seen: 1,284 exclusive nuclei over 39
images is 33 an image.

`harness smoke` on the binding is `ok` with no warnings (315,822 bytes fetched for the three files), `harness
describe --binding` finds one 4-connected component for each of the 19 ids in the central 1024x1024 pixels, and
`harness crop --n 4` with `harness preview` draws the outlines around the nuclei of the raw crops.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
