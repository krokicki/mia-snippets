# png-patch-zip-geojson-box-class-canvas-i1432

Reads patches that were cut from slides along annotated rectangles, and the class of each patch, from two zips:

- a zip of PNG patches named `<folder>/<class>/<folder>_<x>_<y>.png` (any folders above; `<folder>` is the slide,
  `<class>` the class folder, `x` and `y` whole numbers): 8 bit RGB, with alpha or without, of differing height
  and width;
- a zip of GeoJSON files, one `<folder>.geojson` per slide (QuPath annotations): every feature is one
  axis-aligned rectangle in slide pixels with `properties.classification.name`, the class.

A patch is the rectangle of its slide's GeoJSON file whose smallest corner, rounded down, is the `(x, y)` of the
patch's name, and it is as high and as wide as the rectangle's sides rounded down. So the size of every patch is
known from the GeoJSON zip, and **no PNG is read to open an array**. That is what this snippet is for: the
readers of PNGs of differing size in the catalog learn the sizes from a PNG header per file, which on a host that
serves a few requests a minute (Zenodo, for the example's 7,398 patches) never ends.

One patch is one z plane. `read` says what the array holds, on the same planes:

- **`read: image`**: the picture, `zcyx` `uint8`, c = R, G, B. Alpha is never a channel (see *Transparency*).
- **`read: class`**: a semantic label, `zyx` `uint8`: the id `classes` gives the patch's class folder on the
  pixels the patch occupies in its plane, 0 around them. One class per patch; nothing is drawn inside a patch.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A patch's pixels sit unchanged in the centre of its plane, at rows
`(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; the rest of the plane is `fill` (0 unless
given) in a picture and 0 in a class plane. Nothing is cropped or resampled, and the fill is not data: the class
label is 0 exactly there.

The z axis is a stack of independent patches in member name order (sorted as strings), not depth, and not time.
**Voxel size:** `None`; neither the PNGs' `pHYs` chunks nor the GeoJSON files are asked for one. **Access:**
`plane`.

## URLs and params

- **URLs.** The two zips, each named once, in any order: the snippet tells them apart by their members (the one
  with `.geojson` members holds the rectangles). The pattern for the patches is `glob`, not a `::<glob>` part of
  a URL. Every array, picture or class, takes both.
- **`read`**: `image` or `class`. Without it the error names the two.
- **`glob`**: an `fnmatch` pattern over the member names of the patch zip (`*` also crosses `/`). Left out, every
  member named as above is a patch. A matched member that is not named that way raises.
- **`canvas: [height, width]`**: the shape of every plane. Chosen from the error of a binding without it, which
  states the smallest canvas that holds the array's patches, its share of fill, the spread of the heights and
  widths, the tallest and the widest patch, and the canvas and fill of each class of longer side. A patch larger
  than the canvas makes open fail, naming it.
- **`min_side`, `max_side`**: divide the patches into arrays by the longer of height and width
  (`min_side <= longer side < max_side`), see *Dividing a set*.
- **`classes`** (`read: class`): class folder -> id from 1 to 255. Without it, or when it leaves out a class
  folder of the array's patches, the error lists every class folder of the zip with the number of its patches.
  The ids are the binding's choice, by the record's class order.
- **`geojson_for`**, **`patches_without_box`**, **`boxes_without_patch`**: see *The two zips are checked against
  each other*.
- **`transparent: zero | keep`**, **`fill`** (`read: image`): see *Transparency* and above.
- **`count`**: the number of planes the array must have. Open fails on another number and says the one it found.

A class array is bound with the same urls, `glob`, `min_side`, `max_side`, `canvas`, `count`, `geojson_for`,
`patches_without_box` and `boxes_without_patch` as the picture array it pairs with, so that plane k of one is
plane k of the other. No param needs `harness describe`: each is chosen from this snippet's own errors.

## What open reads, and what a read costs

`open_array` reads the directory of each zip (`io.list`; 1.7 MB for the 8,433 entries of the example's patch
zip), which is how it tells the two apart, and then the GeoJSON zip whole (`io.fetch`; 0.6 MB, 470 files of 8.9 MB
inflated, parsed in about a second at each open). `io` keeps all of it, so the twelve arrays of the example
binding cost it once: 2.9 MB from a cold job. A cold `harness smoke` of the example, which opens the twelve
arrays and reads one patch, took 1 minute 39 seconds, 3.0 MB and seven requests that Zenodo served (HEADs
included; it answered 27 more with 429, which `io` waits out).

A read of a picture is one `io.fetch` of its member: local header and data in one request for a member under
8 MiB (the generic transport's rule), inflated and checked against the directory's length and CRC by the harness.
The PNG is then decoded whole whatever the region; the last plane built is kept, so the three channels and the
boxes of one plane cost one request and one decoding.

**Before a picture is decoded its own header is checked against the rectangle**: a PNG whose height and width are
not the ones its plane was laid out for raises, naming both sizes. The sizes the arrays are built on are therefore
never trusted where a pixel is read.

A read of a class plane touches no file. A class plane is drawn for a patch whose PNG was never looked at; the
picture array of the same plane is what raises when the PNG disagrees with its rectangle.

## Dividing a set

Patches of very different sizes in one array make planes that are mostly fill, and a crop placed in such a plane
may hold no patch. `min_side` and `max_side` divide the patches of one glob into arrays whose canvases are close
to their patches. Bind one array per class, e.g. `max_side: 256`, then `min_side: 256, max_side: 512`, ..., and a
last one with `min_side` only: every patch is in exactly one array of such a chain. A binding without `canvas`
gives each class's canvas, number of patches and share of fill, for the classes at 256 doubled and halved; any
other edges may be bound, and are answered the same way. All of it comes from the rectangles, at the cost of an
open.

The longer side leaves the aspect ratio free, so a class still mixes shapes: the example's hand-drawn rectangles
give 37% to 70% fill per class, against 98% for one array of all patches.

## The two zips are checked against each other

At every open, over every patch of the zip whatever the glob:

- **A patch without a rectangle** (no GeoJSON file of its folder's name, or no rectangle in it at the patch's
  corner) has no known size and is in no array. **A rectangle without a patch** is not read. Open fails unless
  their numbers are `patches_without_box` and `boxes_without_patch` (0 and 0 unless given), and its error states
  both numbers, the patches and the rectangles concerned (the first 8 of each), and what the two zips hold.
- **`geojson_for: {<folder>: <GeoJSON name>}`** reads the rectangles of a GeoJSON file named otherwise as a
  folder's. The error proposes it where a folder has no file of its name and a file that no folder takes holds a
  rectangle at the corner of every patch of that folder. In the example, `patches/11B2235241P/` (5 patches) and
  `geojson/11B2235251P.geojson` (5 rectangles at those 5 corners, with those patches' classes) are one slide
  written two ways; with `geojson_for: {"11B2235241P": "11B2235251P"}` all 7,398 patches have a rectangle and all
  7,398 rectangles a patch.
- **A patch whose class folder is not its rectangle's `classification.name`** makes open fail, with how many
  there are and the first 8. The files then give a patch two classes, and this snippet reads neither.

## How a rectangle gives a size

Checked on the example's files: the name of a patch writes the rectangle's smallest corner rounded down, and the
PNG is `floor(y1 - y0)` high and `floor(x1 - x0)` wide. 7,309 of the 7,398 rectangles have whole-numbered
corners, where that is the plain difference. 89 have one fractional coordinate (`72466.67` to `73094`); the PNG
headers of seven of them were read and all follow the rule (627 wide for that one, not 628; `21591` to `21904.4`
is 313 wide, not 314; `45701.5` to `46138` is 436 high, not 437). A file in which the rule does not hold raises
at the read of that patch.

Two rectangles of one file whose smallest corners round down to the same point raise at open, as does a feature
that is not one axis-aligned rectangle of at least one pixel.

## Transparency

Alpha is the fourth sample of an RGB picture (or what a `tRNS` chunk gives one colour). It is never returned.
`transparent: zero` reads R, G, B as 0 where alpha is 0; `keep` reads the colour the file stores there. A pixel
of alpha 1 to 254 keeps its stored colour either way; nothing is multiplied or blended. Without `transparent`, a
patch that has a pixel of alpha under 255 raises at read, with the number of pixels of alpha 0 and of alpha 1 to
254 and the colours stored under alpha 0, from which it is chosen. Patches whose alpha is 255 throughout (the
nine of the example that were looked at) read the same whatever it says.

## Known limits

- The names carry the correspondence. A zip whose patches are not named `<folder>/<class>/<folder>_<x>_<y>.png`,
  or whose GeoJSON files are not named after the folders (beyond `geojson_for`), is not read.
- Rectangles only: a polygon, a multi-part geometry or a rotated rectangle raises at open. The geometry is used
  for its smallest corner and its side lengths; nothing is rasterised.
- The class label is the class folder, one id for the whole patch. Where the folder and the rectangle's
  classification differ, open fails instead of choosing.
- Grey, palette and 16 bit PNGs raise when read, naming the file's kind, as does a member that is not a PNG.
- The sizes come from the rectangles and are checked against a PNG only when that PNG is read: a wrong size in
  the GeoJSON zip is found at the read of its plane, not at open.
- A picture is decoded whole for any region (up to 5187 x 7755 in the example, 161 MB with alpha while it is
  decoded).
- The PNGs and the GeoJSON files say no pixel size; `voxel_size_nm` is `None`.

## Tested on

`zenodo-20763900-breast-fnac-cytology-c1-c5` (`examples/`): `patches.zip` (9.6 GB, 7,398 RGBA PNGs of 97 x 110
to 5187 x 7755 in 447 slide folders, classes I to V) and `geojson.zip` (470 files, 7,398 rectangles), six picture
arrays by longer side and their six class arrays.
