# imagej-roi-zip-tiff-movie-frames-i1566

A label only. It reads one **ImageJ ROI zip** (a RoiSet as the ROI Manager saves it: one `.roi` per object or
event) and draws its ROIs on the frames of the **ImageJ TIFF movie** they were made on, as one array with a t
axis: `tyx`, every frame of the movie, each ROI on the frame its own header names. Frame i of the label is frame
i of the movie.

Bind the movie itself as raw with a TIFF movie snippet (`tiff-imagej-shaped-movie-i1458`, no params for a file
whose header states `frames=N`). `imagej-roi-zip-tiff-stack-planes-i872` reads the same zips onto a stack and
calls the planes z, which the harness refuses against a `tyx` raw; it also refuses ROIs that are on slice k of a
movie without slices, which this record has. For a movie, use this snippet; for a z stack, that one. No ImageJ
ROI library is on the harness allowlist, so `snippet.py` parses the `.roi` files itself (`struct`).

Written for Zenodo 7586394 (DeXtrusion: cell extrusions, divisions and sensory organ precursors in movies of
the Drosophila pupal notum): per movie `NNN[_aug].tif` and up to four zips `NNN[_aug]_<class>.zip` of
single-point ROIs, one per event.

## `urls: [<ROI zip>, <its movie>]`

Exactly two urls, in any order, no globs. The one whose file name ends in `.zip` is the ROI zip, the other is
the TIFF. Each is a plain URL or a zip member (`<zip url>::<member>`). One zip is one label array: a movie with
a zip per class is bound with one label per zip, the same TIFF url in each.

### The movie gives the grid, from its first page

The number of frames, the y and x size and the pixel size. No pixel is read: the open asks for the file's first
block (1 MiB), which holds the first IFD and ImageJ's description. A file that cannot be read by range (a
deflated zip member) is staged whole.

- The frame count is the ImageJ header's: `images=39 frames=39` is a movie of 39 frames. `channels=C` beside
  the frames is passed over (a label has no `c` axis; an ROI on any channel of a frame marks that frame). A
  header of one image is a movie of one frame, `tyx` with t of length 1.
- A header that calls the pages slices (`slices=N`, or `images=N` with nothing else, which ImageJ opens as
  slices), one with slices and frames, and a TIFF without an ImageJ header raise with what the first page
  states. The label takes the header's word for the count; it is the raw's reader that counts the pages, and
  the harness refuses a label whose extent is not its raw's.
- Pixel size: ImageJ `unit` with `X/YResolution`, for y and x; `None` when the file states none. It is the
  file's statement, the same one the raw's reader reports: 001.tif states 1 µm per pixel, which the record
  calls a default (the paper's scale is 0.275 µm).

### The ROI zip

Read whole at open (a few kB to 100 kB). Members not ending in `.roi`, and macOS AppleDouble copies
(`__MACOSX/`, `._*`), are passed over. An ROI's **name** is its member's name without `.roi`; its **number** is
its 1-based position among the `.roi` members of the zip's directory.

**Which frame.** From the ROI's own header, as ImageJ places it. A movie has one page a frame (per channel), so
every form below names a page, and page k is frame index k - 1:

1. the hyperstack position (channel, slice, frame; 1-based, 0 for "any") when one of them is set:
   - `channel 1, slice 1, frame t`: frame t;
   - `channel 1, slice k, frame 1`: frame k. Such ROIs were made while ImageJ counted the movie's pages as
     slices (001.tif still carries `spacing=5.0` beside `frames=60`); slice k of that reading is page k, the
     same picture that the header now calls frame k;
   - a slice past 1 together with a frame past 1, or a position past the movie's frames or channels, raises:
     the movie has no such page, so it is not the one the ROIs were drawn on;
2. else the stack position (1-based, ImageJ's stack order, channels fastest): frame
   `(position - 1) // channels`;
3. a point of a multi-point ROI that carries its own stack position (the counter block of version 228 and
   later) lies on that frame.

An ROI that names no frame of a movie of several (`slice 1, frame 0`, or no position at all) raises with the
list of ROIs. ImageJ shows such an ROI on every frame; whether it annotates every frame is not something the
file says, so it is not drawn that way (`exclude` leaves it out).

**The name places nothing.** The ROI Manager names an ROI `<stack position>-<y>-<x>` when it is added
(`0003-0141-0131`) and keeps the name when the ROI is moved. In the 13 zips looked at (523 ROIs) the number a
name starts with is the header's page for all but one ROI, which settles that it is 1-based like the header's.
The exception is `0012-0037-0123` of `008_nothing.zip`: its header puts it on stack position 9 at x 35, y 116,
so its name fits neither its frame nor its pixel, and other names of that zip are `<position>-<x>-<y>`. A name
is therefore not read and not checked: the header is what ImageJ itself shows the ROI by.

**What is drawn.**

| ROI type | drawn as |
|---|---|
| point (type 10), one or several points | each point marks the pixel it lies in, `(floor(y), floor(x))`, or with `radius` a disc about it. Sub-pixel coordinates (126.5, 148.5) are used where the header says they follow. |
| polygon, freehand, traced (types 0, 7, 8) | filled. An integer coordinate is a pixel corner (ImageJ's convention) and a pixel belongs to the ROI when the outline encloses its centre (even-odd rule). |
| rectangle (type 1) | the pixels `left <= x < right`, `top <= y < bottom` of its bounding box. |

Anything else (oval, line, polyline, angle, a composite shape, a rounded rectangle, the ellipse, rotated
rectangle, text, arrow and image subtypes) raises at open with the ROI's name and type and the list of ROIs,
unless `exclude` names it. A point outside the grid, or an area wholly outside it, raises (wrong image); an
area partly outside is clipped.

**Values.** `uint16` (`uint32` past 65,535 ROIs), 0 where no ROI is. A pixel holds its ROI's number, so the ids
are one per ROI (an instance label) and mean another event in every zip. Where two ROIs of a frame overlap, the
later one in the zip is kept.

**Access `plane`.** A read costs no bytes: it names one frame (`t` is an index) and paints that frame's marks
in the box it asks for. A frame without ROIs is zeros.

The opened array also carries `rois`: for every ROI of the zip its `number`, `name`, `type`, `position` (the
header's words), `frames` (0-based) and `id` (0 when left out).

## Params

None is needed for the record's files, and none needs `harness describe`: each is chosen from this snippet's
own errors, which list every ROI of the zip as
`<number>: '<name>' <type>, <position>, x <left>..<right>, y <top>..<bottom>`.

- `radius`: 0 (default) marks one pixel per point; `r` from 1 to 64 marks the disc of pixels whose centres are
  within `r` pixels, clipped at the edge, on the point's own frame only. A disc is a marker of where the point
  is, chosen in the binding; a point ROI holds no extent in space or in time.
- `exclude`: names of ROIs to leave out, exactly as stored. For an ROI that is not an annotation, or one the
  open refuses (a type that is not read, no frame). **How to choose:** the refusal names the ROI and lists the
  zip's; or put any name the zip cannot have (`exclude: ['?']`) and read them from the error. The other ROIs
  keep their numbers.

## Known limits

- One ROI zip and one TIFF per array. Which movie a zip belongs to is the binding's statement (the record
  pairs `NNN_<class>.zip` with `NNN.tif`): a zip opens on any movie that has its frames and its grid, and
  `008_cell_death.zip` opens on `001.tif`, which has the same 297 x 590 pixels and more frames.
- A point marks one pixel of one frame. An event that lasts several frames is marked where the annotator put
  the point, nowhere else.
- Movies only: a TIFF whose header calls its pages slices is refused, not read as time. ROIs without a frame
  are refused on a movie of several frames, not drawn on every frame.
- The fill is close to, but not pixel for pixel, ImageJ's own where an edge passes exactly through a pixel
  centre. Names stored in the `.roi` header, colours, groups and point counters are not read.
- What was read through the harness on real data is in "Tested on": single-point ROIs of version 228 with
  sub-pixel coordinates, in all three forms of position, on one-channel movies whose header states frames. Run
  on synthetic input only (hand-encoded `.roi` files, tifffile-written ImageJ stacks, a mock `io`, through the
  harness loader): outlines and rectangles, multi-point ROIs with per-point positions, a movie with channels,
  a movie of one frame, files staged whole, the pixel size, and every refusal but `exclude`'s.

## Tested on

`zenodo-7586394-dextrusion-notum-extrusion-events` (examples/): movies 008 (`images=39 frames=39`, 297 x 590
uint16, no unit) and 001 (`images=60 frames=60`, 297 x 590, `unit=micron`), each with its class zips.

- **What the files hold.** Looked at: the headers of 001, 001_aug, 008 and 008_aug, and 13 of the record's 126
  zips, every zip of those four movies: 523 ROIs, each a single point, opened by this snippet; those of the 10
  zips whose bytes were also dumped are version 228 with float coordinates, in deflated members. The record's
  other 113 zips and 40 movie headers were not looked at: Zenodo answered about two requests a minute
  (HTTP 429) while this was written. A zip there that holds something else (an ROI without a frame, a point
  outside the grid, another type) raises at open with the ROI named.
- **Three forms of position in one record.** `008_cell_death` (40 ROIs): `channel 1, slice 1, frame t`, t 2 to
  38. `001_cell_death`/`_division`/`_sop` (36, 74, 60 ROIs) and the `_aug` zips of both movies (262 ROIs):
  `channel 1, slice k, frame 1`, k up to 60 on the 60 frames of 001 and up to 39 on the 39 of 008_aug.
  `008_nothing` (11 ROIs): 7 by frame, 4 by plain stack position. 23 ROIs are on `slice 1, frame 1`, frame 1
  in either form. The largest position equals the frame count
  and 0 never occurs, so positions are 1-based.
- **On the movie.** Raw windows of 48 x 48 pixels about five events, at the labelled frame and two and four
  frames before and after it: for three divisions of 001 (ROIs 5, 30, 60; slice form) a large rounded cell
  before, a new junction through it at the marked pixel on the labelled frame, two cells after; for two
  extrusions of 008 (ROIs 3, 20; frame form) a shrinking cell before, a bright spot at the marked pixel on the
  labelled frame, closed junctions after. Frame, y/x order and corner are the raw's. Points reach x 557, past
  the height 297, so they do not fit transposed.
- **The labels.** One pixel per ROI and one id per ROI in each: 008 death 40 pixels on 24 frames, division 3
  on 3, sop 37 on 5, nothing 11 on 10; 001 death 36 on 28, division 74 on 35, sop 60 on 28. With `radius: 3`
  a point of 008 is a disc of 29 pixels on its frame; with `exclude: ['0003-0141-0131']` frame 2 of
  `008_cell_death` is empty and the other ROIs keep their ids.
- `harness smoke`: raws `[39, 297, 590]` and `[60, 297, 590]`, labels `[39, 297, 590]` four times and
  `[60, 297, 590]` three times, ok, 68,979 bytes fetched with the files' first blocks in the job's cache;
  opening one label from nothing costs the TIFF's first block and its zip, 1.06 MB. `harness crop --n 4`:
  4 crops, two on each movie, one of each placed on an annotation at the first draw, no errors, 6.5 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
