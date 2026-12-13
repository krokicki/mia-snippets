# png-zip-seed-overlay-hue-classes-krokicki-237

Reads **seed overlays** as class ids: PNGs that show a grey image with small marks of bright colours burned
in, one colour per class, one mark per object. One file is one z plane; the array is `zyx` `uint8`, 0 where
the file shows the image and a class id on every pixel of a mark.

Why it exists: in `bbbc026-hepatocyte-fibroblast-coculture` the ground truth is five such pictures. An
annotator put a 3x3 square on every nucleus of the Hoechst image (red, green, blue or yellow) and saved the
result as RGB or RGBA. No file says which pixels are marks, so the catalog's readers refused them:
`png-zip-grey-glob-krokicki-92` because R, G and B differ, `png-rgb-colour-class-ids` because it wants one
exact colour table and RGB only (the red here is `(255, 10, 10)` in one file, `(255, 9, 8)` in three and
`(255, 0, 0)` in the fifth), `png-tint-overlay-mask-glob` because it needs the image beside the overlay.

## What a pixel becomes

| pixel | what it is | id |
|---|---|---|
| R = G = B | the grey image | 0 |
| every sample >= 239 or <= 16, at least one of each: `(255, 9, 8)`, `(10, 255, 10)`, `(255, 255, 0)` | a **mark**; its hue is which samples are high | the place `classes` gives the hue; 0 for a hue in `background`; a hue in neither raises |
| not a mark, a sample 0 and the others equal: `(0, 47, 47)` | a **shade** of a hue: the image where a program zeroed a sample | 0 when `background` lists the hue, otherwise it raises |
| anything else: `(123, 119, 123)`, `(255, 128, 0)` | not known | always raises |

The hues are `red` (255, 0, 0), `green` (0, 255, 0), `blue` (0, 0, 255), `yellow` (255, 255, 0), `cyan`
(0, 255, 255) and `magenta` (255, 0, 255). 239 and 16 are `255 - tolerance` and `tolerance`. Nothing is
thresholded into a class by "the largest sample": a pixel is read only when it is exactly grey, clearly a
mark, or a shade the binding has named, and every error gives the colours the file holds (per hue: the pixel
count and the colours with their counts; per shade: the count, the brightness range and the x and y range),
so the params are chosen from the error and no other tool.

## Params and how they are chosen

- **URLs.** Each url is a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch`; `*` also crosses `/`).
  A glob is expanded with `io.expand`, sorted by name, and leaves out macOS sidecars (`__MACOSX/...`,
  `._name`), so `<zip>::*.png` names the pictures only; a zip glob that matches none lists the zip's files.
  Several urls are concatenated in binding order and a file named twice raises. The planes are in the urls'
  order, so a label pairs with a raw whose urls name the images in the same order; the snippet cannot check
  that across arrays, and the binding's `reasons` say why they pair.
- **`classes`** (needed): a list whose k-th entry is the hue of the marks of class id k, the first being id 1:
  `[red, green, blue]`. An entry may be a list of hues read as one class: `[[red, yellow], green]`.
  **How to choose it:** bind without it. `open_array` then raises with what up to five files spread through
  the urls hold, e.g. `plane 3 ('E01_s8.png'): green marks in 1872 pixels: (0, 255, 0) x 1872; red marks in
  234 pixels: (255, 0, 0) x 234; yellow marks in 48 pixels: (255, 255, 0) x 48; shades of cyan (0, v, v) in
  1007 pixels with v 2..113, at x 0..0, y 1..1039`. Give every hue of the marks a class; what a class is
  called comes from the record, and the `reasons` say so, or say that it is not stated. A plane with marks of
  a hue no entry lists raises when it is read, with the same account of that plane, so a hue the five files
  missed is added from that error. A hue is never dropped or folded into another silently.
- **`background`** (optional): hues read as 0 at any brightness, their shades and their marks: `[cyan]`.
  **How to choose it:** only from the error of a read, which says how many pixels are a shade, how bright
  and where. Shades along one edge of the picture, with the image's own values in the other samples, are the
  image and not an annotation; shades scattered over the objects are an annotation this snippet does not read.
  A hue cannot be both a class and background.
- **`tolerance`** (optional, 0 to 126, default 16): how far a mark's samples may be from 255 and 0.
  **How to choose it:** leave it out. A coloured pixel that is neither a mark nor a shade raises with its
  values and position (the first six); marks drawn paler, `(255, 40, 30)`, are read with a tolerance that
  admits them. Pixels of many in-between colours are a blended, antialiased or lossy overlay, which no
  tolerance reads.

## What the array is

- **Files.** 8 bit PNGs of colour type 2 (RGB) or 6 (RGB with alpha), mixed freely in one array. An alpha
  sample (stored, or made by the decoder from a `tRNS` chunk) must be 255 on every pixel and is then left out;
  a pixel that is not opaque raises. Every file must have the first file's height and width.
- **Axes.** Always `zyx`, also for one file. **Values.** `uint8` ids, 0 to the number of `classes` entries.
  A mark is returned as the file has it (here a 3x3 square, two that touch as one blob); the snippet does not
  reduce a mark to one point or grow it to the object.
- **Access.** `plane`: one file is one plane and any region costs the file. A stored member or a plain url is
  read by range, a deflated member is staged with `io.fetch` (one request for the member). The plane read
  last is kept, so the crops of one plane decode it once.
- **Voxel size.** `None`. The `pHYs` chunk is a print resolution (72 and 96 dpi in the example).
- `open_array` expands the urls and reads the first file's PNG header. Everything else is checked at `read`
  of a plane, on the whole plane whatever region is asked for.

## Known limits

- Only the first file's header is looked at when the array is opened. A later file of another size or colour
  type, with a pixel that is not opaque, or with a colour the params do not cover, raises at `read` of its
  plane; a binding is safe once every plane has been read.
- Marks are told by colour alone. A mark colour that is grey (white or black marks), or marks told apart by
  brightness or by a colour between two hues (orange), need another reader. Six hues, so six classes at most.
- A grey image pixel under a mark is gone; nothing is said about the object's extent. The ids are points
  with the footprint the annotator's tool drew.
- A shade of a hue that is also a class cannot be read (`background` would drop the class's marks with it).
- 8 bit only; grey, palette and 16 bit PNGs raise at open or read, naming the colour type.
- Each file is fetched and decoded whole (`imagecodecs`): for single fields of view, not for large images.

## Example

`examples/bbbc026-hepatocyte-fibroblast-coculture.yaml`: BBBC026, Hoechst images (1040 x 1392, 8 bit grey) of
co-cultured human hepatocytes and mouse fibroblasts, and `BBBC026_GT_images.zip` with a hand-marked overlay
for five of the 864 images. The label is `zyx` (5, 1040, 1392) `uint8`, `classes: [red, green, blue,
yellow]`, `background: [cyan]`; the raws are read by `png-zip-grey-glob-krokicki-92`.

All five overlays were decoded apart from the snippet and every coloured pixel counted. They differ from what
the issue expected:

| plane | file | PNG | red | green | blue | yellow | not a mark |
|---|---|---|---|---|---|---|---|
| 0 | `A03_s1.png` | RGBA, opaque | 531 px `(255, 10, 10)` | 1997 px `(10, 255, 10)` | 18 px `(10, 10, 255)` | | |
| 1 | `A07_s4.png` | RGB | 594 px `(255, 9, 8)` | 1963 px `(0, 255, 0)` | 37 px `(0, 0, 255)` | | 1007 px `(0, v, v)` at x 0 |
| 2 | `C09_s2.png` | RGB | 1044 px `(255, 9, 8)` | 1359 px `(0, 255, 0)` | 36 px `(0, 0, 255)` | | 1007 px `(0, v, v)` at x 0 |
| 3 | `E01_s8.png` | RGB | 234 px `(255, 0, 0)` | 1872 px `(0, 255, 0)` | | 48 px `(255, 255, 0)` | 1007 px `(0, v, v)` at x 0 |
| 4 | `M19_s6.png` | RGB | 1080 px `(255, 9, 8)` | 1689 px `(0, 255, 0)` | 9 px `(0, 0, 255)` | | 1007 px `(0, v, v)` at x 0 |

- **Only `A03_s1.png` is RGBA**; the other four are RGB. Each file has one exact colour per hue, but the
  colours differ between files.
- **Column x 0 of the four RGB files has its red sample zeroed** on rows 1 to 1039 except every 32nd (1007
  pixels a file), the green and blue samples keeping the image's value: `(0, v, v)` with v 2 to 190. It is a
  defect of how those files were written, on the picture's edge, not an annotation, and a rule by "dominant
  hue" would have read it as marks. `background: [cyan]` reads it as 0.
- **`E01_s8.png` has yellow marks**, 48 pixels in four blobs on small bright nuclei, which the record does not
  name (its classes are red hepatocyte, green fibroblast, blue other cell type). They are id 4; what yellow
  means is not stated in anything that could be read while this was written (the BBBC026 page was out of
  reach of the job).
- Marks are 3x3 squares: per file 26 to 120 red, 151 to 220 green, 0 to 5 blue blobs (8-connected; marks that
  touch count once). `A07_s4.png` has one single blue pixel at y 125, x 223 beside a green mark; it is read
  as id 3 like every blue pixel.
- The overlays lie on their images: on every grey pixel the overlay's value is one nondecreasing function of
  the raw image's value at the same position, the identity in `A07_s4` and `M19_s6` and a contrast stretch
  in the other three (no raw value maps to two overlay values in any file).

Tested through the loader and the harness's `io` on the real zip:

- every plane, whole and as a random 256 x 256 region, equals the ids computed from that file's own exact
  colours: ids 1, 2, 3 in planes 0, 1, 2 and 4, ids 1, 2, 4 in plane 3; the glob `<zip>::*.png` gives the same
  array as the five urls;
- without `classes` open raises with the colours of all five files; without `background` plane 1 raises
  naming the cyan shades at x 0; without `yellow` plane 3 raises naming the yellow marks. With the issue's
  expectation (`classes: [red, green, blue]` alone) plane 0 reads, which is all `smoke` reads;
- `harness smoke`: `ok`, raw (5, 1040, 1392) and (864, 1040, 1392), label (5, 1040, 1392), no warnings,
  3,525,527 bytes fetched into an empty cache;
- `harness crop --n 6` on a copy of the binding with raw 0 alone (crops of the whole binding fall on raw 1, which has no label) wrote six crops with labels, and `harness preview` shows the
  marks on the nuclei; `harness verify` reported only `crop.json has no licence` for each, the issue's record
  block having no licence;
- `harness describe --binding --planes 5`: 3 ids on every plane (1 to 3, and 1 to 4 on plane 3), 0.15% to
  0.19% of the pixels, the ids in many components each (median 17 to 90 per plane), as semantic ids look.

Not from real data, on zips written for the purpose and read over a local range server: stored and deflated
members, RGB and RGBA mixed, a glob beside macOS sidecars, binding order and a plain url, merged classes and
a mark hue named as background, a pale mark with and without `tolerance`, an off-grey pixel, an alpha that is
not opaque, a file of another size, grey, 16 bit and non-PNG files, a glob that matches nothing, and every
malformed param.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
