# imagej-roi-zip-tiff-stack-planes-i872

A label only. It reads one **ImageJ ROI zip** (a RoiSet as the ROI Manager saves it: one `.roi` per object) and
draws its ROIs on the planes of the **TIFF stack** they were made on: `zyx`, one plane per slice or frame of the
stack, each ROI on the plane its own header names.

Bind the TIFF itself as raw with a TIFF snippet (`tiff-zip-member-box-i733`). `imagej-roi-zip-tiff-grid` reads
such a zip onto one `yx` plane and outlines only, and `tiff-imagej-points` reads loose point `.roi` files onto a
single-plane TIFF; this snippet places ROIs through a stack and reads outlines, rectangles and points from one
zip. No ImageJ ROI library is on the harness allowlist, so `snippet.py` parses the `.roi` files itself
(`struct`).

Written for Zenodo 1220711 (axonal projections of layer 2/3 neurons of mouse barrel cortex): per mouse a
2-channel hyperstack of 52 to 67 coronal sections stored as frames, and two ROI sets that mark about eleven
projection areas, each on the section where it was found.

## `urls: [<ROI zip>, <its TIFF>]`

Exactly two urls, in any order, no globs. The one whose file name ends in `.zip` is the ROI zip, the other is
the TIFF. Each is a plain URL or a zip member (`<zip url>::<member>`), so the ROI zip may be a zip nested in a
zip.

### The TIFF gives the grid, from its header

The number of planes, the y and x size and the voxel size. No pixel is read.

- A plain file or a stored zip member is opened by range: tifffile reads the headers of `series[0]`.
- A **deflated zip member** cannot be read by range (`io.open` raises `NeedsFetch`). The snippet then opens the
  zip that holds it by range and inflates the member's first bytes only, as far as the first TIFF page needs
  them and never past 1 MiB. An ImageJ hyperstack says everything on that page (`channels`, `slices`,
  `frames`, and the page's height and width), so nothing more is fetched: the example's 2.47 GB stack, 674 MB
  deflated, costs 1.5 MB. tifffile's own `series` is not used there, because it looks for the second page,
  which ImageJ writes behind all the pixels.
- Where the first page does not settle the stack the way tifffile does (not an ImageJ file, samples per pixel,
  an `images` count that is not channels x slices x frames, compressed or tiled pixels, a file too short for
  its pixels, metadata longer than 1 MiB, or a zip that cannot be read by range), the member is staged whole
  with `io.fetch` and tifffile reads it. That costs nothing extra when the same member is the binding's raw
  and is staged anyway.
- The stack has at most one each of channels (tifffile `C`), slices (`Z`, or the pages `I`/`Q` of a plain
  multi-page TIFF) and frames (`T`), besides `Y`, `X` and RGB samples (`S`). **The label's z is the slices or
  the frames, whichever the file has more than one of.** A file with both is refused (a label has one plane
  axis). A file with neither gives a `yx` label.
- Voxel size: OME `PhysicalSize`, or ImageJ `unit` with `X/YResolution`; z (OME `PhysicalSizeZ`, ImageJ
  `spacing`) only when the planes are the file's slices. `None` when the file does not say.

### The ROI zip

Read whole at open (by range when stored, staged when it is a deflated member; a few kB). Members not ending in
`.roi`, and macOS AppleDouble copies (`__MACOSX/`, `._*`), are passed over. An ROI's **name** is its member's
name without `.roi`, which is what the ROI Manager lists; its **number** is its 1-based position among the
`.roi` members of the zip's directory.

**Which plane.** From the ROI's own header, as ImageJ places it:

1. the hyperstack position (channel, slice, frame; 1-based, 0 for "any") when one of them is set: the plane is
   `frame - 1` on a stack of frames, `slice - 1` on a stack of slices;
2. else the stack position (1-based, ImageJ's stack order, channels fastest): plane
   `(position - 1) // channels`;
3. a point of a multi-point ROI that carries its own stack position (the counter block of version 228 and
   later) lies on that plane.

The channel is not used: a label has no `c` axis, and an ROI on any channel of a section marks that section. A
position the stack does not have (frame 60 of 52, slice 40 of a stack of frames, channel 3 of 2) raises with
the ROI and the stack: the TIFF is not the one the ROIs were drawn on. An ROI that names no plane of a stack of
several raises too, with the list of ROIs. ImageJ shows such an ROI on every plane; whether it annotates every
plane is not something the file says, so it is not drawn that way (`exclude` leaves it out).

**What is drawn.**

| ROI type | drawn as |
|---|---|
| polygon, freehand, traced (types 0, 7, 8) | filled. An integer coordinate is a pixel corner (ImageJ's convention) and a pixel belongs to the ROI when the outline encloses its centre (even-odd rule). Float coordinates are used when the header says they follow (sub-pixel option, version 222 and later). |
| rectangle (type 1) | the pixels `left <= x < right`, `top <= y < bottom` of its bounding box. |
| point (type 10), one or several points | each point marks the pixel it lies in, `(floor(y), floor(x))`, or with `radius` a disc about it. |

Anything else (oval, line, polyline, angle, a composite shape, a rounded rectangle, the ellipse, rotated
rectangle, text, arrow and image subtypes) raises at open with the ROI's name and type and the list of ROIs,
unless `exclude` names it. An ROI wholly outside the grid, or a point outside it, raises (wrong image); an
area partly outside is clipped.

**Values.** `uint16` (`uint32` past 65,535 ids), 0 where no ROI is. Without `classes` a pixel holds its ROI's
number, with `classes` the 1-based position of its ROI's name in that list. Where two ROIs of a plane overlap,
the later one in the zip is kept.

**Access `plane`.** A read costs no bytes; outlines are filled at open (some thousand pixels each) and a read
paints the marks of the planes it asks for, in the box it asks for. A plane without ROIs is zeros.

The opened array also carries `rois`: for every ROI of the zip its `number`, `name`, `type`, `position` (the
header's words), `planes` and `id` (0 when left out).

## Params

None needs `harness describe`, which does not look inside a nested zip: each is chosen from this snippet's own
errors, which list every ROI of the zip as
`<number>: '<name>' <type>, <position>, x <left>..<right>, y <top>..<bottom>`.

- `exclude`: names of ROIs to leave out, exactly as stored (`bregma` and `Bregma` differ). For an ROI that is
  not an annotated object: in the example, `bregma`, a rectangle over the whole section that marks which
  section is at bregma. **How to choose:** bind without it and read the ROIs from the record, or put any name
  the zip cannot have (`exclude: ['?']`) and read them from the error. A name the zip does not hold raises
  with the list, so a binding per zip names that zip's own ROIs. Without `classes` the other ROIs keep their
  numbers.
- `classes`: ROI names in the order of their ids. Use it when the names say what the objects are (areas, cell
  types) and the same names recur in the dataset's other zips: the ids then mean the same in every array bound
  with the same list, and the label is semantic. Every ROI not excluded must be listed, else the error lists
  the zip's ROIs (no ROI is dropped silently); a name the zip lacks keeps its id and marks nothing. Without
  `classes` the ids are positions in the zip, which is right for a set of anonymous objects (cells) and makes
  the label an instance label.
- `radius`: 0 (default) marks one pixel per point; `r` from 1 to 64 marks the disc of pixels whose centres are
  within `r` pixels, clipped at the edge. A disc is a marker of where the point is, chosen in the binding; a
  point ROI holds no extent.

## Known limits

- One ROI zip and one TIFF (`series[0]`) per array. A stack with both slices and frames is refused, and the
  ROI's channel is ignored.
- ROIs without a position are refused on a stack, not drawn on every plane. The slice an older ROI Manager
  wrote only into the ROI's name (`0040-1324-0052`) is not read.
- The fill is close to, but not pixel for pixel, ImageJ's own where an edge passes exactly through a pixel
  centre. Ovals and the other types above are not read. Names stored in the `.roi` header, colours, groups and
  point counters are not read.
- A rectangle is its integer bounding box, also when it has sub-pixel bounds; ImageJ's mask is the same.
- With `classes`, two ROIs of one name (in different folders of the zip) get the same id.
- What was read through the harness on real data is in "Tested on". Run on synthetic input only (hand-encoded
  `.roi` files, tifffile-written stacks, a mock `io`): freehand and float outlines, multi-point ROIs and
  per-point positions, stack positions on a `ZCYX` stack and a plain multi-page TIFF, single-plane TIFFs
  (`yx`), `radius`, clipping, every refusal, stored members and plain files by range, the fall-back to staging
  (a multi-page TIFF whose headers lie through the file, a server without Range), and ImageJ voxel sizes. There
  the fill agrees with a per-pixel even-odd reference on 300 random polygons, and the stack read from a
  member's head equals tifffile's reading of the whole file for every hyperstack tried.

## Tested on

`zenodo-1220711-l23-axon-projections` (examples/), mouse AV203: `AV203_ROI_Box.zip` (1,952 bytes) and
`AV203_ROI_Point.zip` (2,032 bytes), zips of 12 deflated `.roi` members each that are themselves deflated
members of the record's `AV203.zip`, on
`AV203_stack.tif` (big-endian ImageJ 1.51 hyperstack, `images=104 channels=2 frames=52`, tifffile `TCYX`
52 x 2 x 2848 x 4172 uint16, no unit; a 674 MB deflated member).

- **The ROIs** (version 227, all with a hyperstack position `channel c, slice 1, frame t` and no stack
  position). Box set: 9 polygons of 4 or 5 integer vertices, the rectangle `wM1`, and `bregma`, a rectangle
  x 12..4158, y 6..2848 on frame 26. Point set: 11 single points with sub-pixel coordinates (whole numbers,
  e.g. `wS1` at x 692, y 304) and the same `bregma` rectangle. Names in both: TeA, PM, PP, PL1, PL2, AM, wS1,
  wS2, wM1, CM, striatum, bregma.
- **Frames are sections.** The ROIs lie on frames 15, 27, 33, 36, 40 and 50, and the atlas overlays in the
  same folder are named `s15_wM1.pdf`, `s27_AM.pdf`, `s33_striatum.pdf`, `s36_wS2_wS1_CM.pdf`,
  `s40_PM_PL1_PL2_TeA.pdf` and `s50_PP.pdf`: section number and areas agree with frame and names for all
  eleven. So frame `t` is plane `t - 1` (planes 14, 26, 32, 35, 39, 49), the plane the raw bound with
  `axes: zcyx` has it on.
- **y and x.** `bregma` spans the section: its bottom, 2848, is the stack's height and its right, 4158, lies
  within the width 4172. Transposed it would not fit.
- **The label.** Box set with `exclude: [bregma]` and `classes`: 1,196,861 labelled pixels on the six planes,
  47,456 to 221,524 per area. Only `CM` and `wS1` overlap (4,340 pixels of plane 35, which `CM`, the later
  one, keeps). Every point of the point set is on the plane of the box-set area of the same name; 9 of the 11
  lie inside that area, `PM` lies inside its bounding box beside the slanted quadrilateral, and `TeA` 32 pixels
  left of it. The two sets were drawn separately, so this ties them to one frame and one corner of the image,
  not to each other pixel for pixel. Bound without `exclude`, the box label has `bregma` cover 11.8 million
  pixels of plane 25.
- **The other four mice** (AV198, AV199, AV201, AV202; ROI zips and stack headers only, the raws were not
  fetched): each opens as `zyx` on its own grid (67 x 2824 x 4284, 61 x 2832 x 4256, 67 x 2751 x 4335,
  64 x 2700 x 4204) with the same eleven names. Their reference ROI is named `Bregma`, and in AV199's point set
  it is a point; the ROIs' channel is 1 or 2 with no pattern. Polygons there have up to 8 vertices.
- **On the tissue.** In a crop of plane 49 that the crop job aimed at the `PP` area (y 373, x 483), the
  polygon's edge from (452, 608) to (636, 456) runs along the brain's surface, the area on the tissue side:
  frame, corner and y/x order are the raw's.
- `harness smoke`: raw `[52, 2, 2848, 4172]`, labels `[52, 2848, 4172]` twice, ok, 675,784,748 bytes fetched,
  of which the raw's snippet stages the stack (674 MB); the two labels alone cost 1.5 MB (the zip's directory
  and the head of the stack member, two ROI zips of 2 kB). `harness crop --n 4`: 4 crops, 2 of them placed on
  an annotation after 30 draws on planes without one (6 of 52 planes are annotated), no errors.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
