# png-zip-glob-colour-instance-ids-krokicki-341

Reads **colour-coded object masks that have no colour table**: 8-bit RGB PNGs in which every object is painted
in a colour of its own on one background colour, one file per z plane (`zyx`). Each file becomes a plane of
integer ids: 0 on the background colour, and 1..n on the file's other colours.

Why it exists: `png-rgb-colour-class-ids` maps colours to ids through a table in the binding, which suits
classes (one colour means the same thing in every file) and not objects. In
`figshare-13102964-simulated-b-cell-nuclei` each ground-truth file paints up to 30 nuclei in 30 colours, the
colours say only "another nucleus", and a table of them would be a table of nothing. That reader also refuses a
file with more than 16 colours its table lacks.

## What a file becomes

- A pixel of the background colour (black, or `background`) is **0**.
- The other colours of the file, sorted by (r, g, b), are **1..n**. Exact colours only: two colours that differ
  in one sample are two ids.
- **Ids are per file.** Each file is numbered on its own, from the colours it holds. The same colour in two
  files is two different objects, and it gets the same id in both only when both files hold the same colours
  below it. Nothing links an object across planes.
- **A pixel is labelled where the file paints it, and nowhere else.** A file that fills its objects gives filled
  ids. A file that draws only the outline of each object, as the example's do, gives **outline ids: thin closed
  curves, not filled objects**. The snippet does not fill, close or thicken anything: where two outlines cross,
  the pixel has one colour in the file and one id here.

Details:

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`, so one glob can cover the same file names in several folders). A glob is expanded with `io.expand` and
  sorted by name as strings; several urls are concatenated in binding order, and a file named twice raises. A
  zip glob that matches nothing raises with the zip's folders and their file counts. Whether plane k of this
  array is the mask of plane k of the raw is for the binding's `reasons` to say: the snippet sees one array.
- **Axes** `zyx`, also for one file. **dtype** `uint16` always (a record that gives the PNG's `uint8` samples as
  the label's dtype gets a smoke warning; the ids are not the samples). **Voxel size** `None`: a PNG's `pHYs`
  chunk is a print resolution.
- **Files.** 8-bit RGB PNGs (colour type 2). An RGB file with an alpha sample (colour type 6, or a `tRNS`
  chunk) is read when every pixel is opaque, and raises otherwise. Grey, palette and 16-bit PNGs raise. Every
  file must have the first file's height and width.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file, because an id is the
  rank of a colour among all the colours of its file. `open_array` expands the urls and reads the first file's
  PNG header, no pixels; `read` fetches and decodes the file of each plane it is asked for and keeps the last
  one, so the crops of one plane decode it once. A stored member or a plain url is read by range through
  `io.open`; a deflated member raises `NeedsFetch` and is staged with `io.fetch`, one request for the member.
- **Memory.** A file is decoded whole (3 bytes per pixel) and mapped through a 2^24-entry lookup table (32 MB)
  in strips of about 4 million pixels; the ids kept are 2 bytes per pixel.

## Params and how they are chosen

Bind without params first: none is needed for masks on black with at most 255 objects per file. Each param
answers one error of `read`, and the error carries what is needed to choose it. `smoke` reads plane 0 only, so
read more planes before trusting a binding (`harness describe --binding ... --planes N`, or a crop round).

- **`background: [r, g, b]`**: the colour that is no object; its pixels are id 0. Absent: `[0, 0, 0]`. A file
  without one pixel of the background colour raises and lists the file's colours with their pixel counts, the
  most frequent first; the background of a mask is usually the first of them. This is what a mask on white
  bound without `background` does: it has no black pixel, so it raises instead of reading white as an object.
- **`max_ids: N`**: the most colours besides the background that one file may hold (1..65535). Absent: 255. A
  file with more raises, saying how many it has and naming its most frequent colours. Raise `max_ids` to the
  number in the error when the file really holds that many objects. Do not when the colours come from
  in-between shades at object borders (anti-aliasing, JPEG artefacts: many colours on few pixels each, close to
  the object colours), or when the file is a picture and not a mask: such a file is not for this snippet. The
  limit is a guard only: it cannot tell a mask of 200 objects from a soft-edged mask of 20 with 180 border
  shades, so look at the colour count (`ids` in `harness describe --binding`) against what the record says.

## Reading `harness describe --binding` for outline masks

`describe` counts the 4-connected components of each id and treats "many components per id" as the look of
semantic ids. A one pixel wide outline drawn with diagonal steps is one 8-connected curve but dozens of
4-connected pieces, so outline ids report a high `median_components` (57 to 62 in the example) and almost no
`one_component_ids` while being one object each. For this snippet, judge instance or semantic by what the
colours are (one per object here), and take a small `fraction_nonzero` (0.3% in the example) together with many
components per id as the sign of **outlines**: say so in the binding's `reasons` and in the label key, so that
nobody takes the label for filled objects.

## Known limits

- Outlines stay outlines. Filling them is not done and would not be a reading of the file: in the example,
  outlines of overlapping nuclei cross and hide each other's pixels, and nuclei cut by the image border have
  open outlines.
- Ids do not carry over from file to file, and the snippet gives no table of which colour got which id. An id
  can be turned back into its colour only with the file: it is the id-th of the file's colours besides the
  background, in (r, g, b) order.
- Exact colours only, no tolerance. A mask with soft edges has in-between colours that would each be an id;
  `max_ids` stops the clear cases (more than 255 colours), not all.
- A file with no background pixel raises, so a mask that objects cover completely cannot be read.
- A grey picture saved as RGB with at most 255 grey levels and a black pixel would be read as ids without an
  error: the snippet cannot know that a file is not a mask. Bind masks only.
- One background colour for all files; one height and width for all files. Only the first file's header is
  looked at when the array is opened; a later file that does not fit raises at `read` of its plane.
- Each file is fetched and decoded whole (`imagecodecs`). Over HTTP every deflated member is its own request,
  made when its plane is first read. No pyramid levels.

## Example

`examples/figshare-13102964-simulated-b-cell-nuclei.yaml`: 300 simulated fluorescence images of B cell nuclei
(1040 x 1392, grey saved as RGB) in ten folders of increasing overlap, 30 images each, with one ground-truth
PNG per image, all in one 476.8 MB zip on figshare. Raw by `png-zip-grey-glob-krokicki-92`, label by this
snippet without params, both `zyx` (300, 1040, 1392) from one glob over the ten folders.

What the 300 ground-truth files hold (every one was fetched and decoded while the snippet was written):

- all are 8-bit RGB, 1040 x 1392, not interlaced, 9 to 14 KB, deflated zip members;
- black plus 30 colours, the same 30 in every folder (30 saturated hues, `[0, 31, 255]` ... `[255, 248, 0]` in (r, g, b) order),
  and no in-between colour. A file holds 18 to 30 of them (185 files hold all 30): 8,660 coloured objects in
  all, on 1,153,659 of 434,304,000 pixels (0.27%), 1 to 172 pixels per colour;
- **each colour is the outline of one nucleus, one pixel wide, not a filled nucleus.** In folder `0.00` (no
  overlap) 850 of the 851 colours are one 8-connected curve; 773 of them are closed, enclosing 1,844 pixels on
  average around an outline of about 150, and the other 78 all touch the image border, where the nucleus is cut
  and its outline is open (down to 2 pixels). With overlap, outlines cross, the crossing pixel shows one colour,
  and only 403 (folder `0.62`) to 540 of about 870 colours per folder remain one curve;
- overlaid on the raw images, the outlines run along the edges of the nuclei (looked at in folders `0.00` and
  `0.62`, and in the previews of four test crops).

Tested through the harness loader and `io`: all 300 planes equal ids computed apart from the snippet (colours
sorted as rows with `numpy.unique`, black first), the ids recolour to each file's exact pixels, and a random
256 x 256 region of every plane equals the same region of the whole plane. The label globs' file list equals
the raw's with `nucleus` replaced by `nucleus_gt`, plane for plane. `harness smoke`: ok, raw and label
`[300, 1040, 1392]`, 2,352,451 bytes, one warning (`label 0: dtype uint16 is not the record's ['uint8']`: the
record's dtype is that of the PNG samples). `harness describe --binding --planes 10`: 21 to 27 ids per central
window, `fraction_nonzero` 0.0026 to 0.0033, `median_components` 56 to 62 (see above). `harness crop --n 4`
made 4 crops, two of them placed on an annotation.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
