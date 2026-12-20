# tiff-movie-imagej-roi-zip-member-lazy-i1494

Reads **a movie kept as one multi-page TIFF inside a zip** as one array with a `t` axis (`tyx`), without staging
the member, and **the ImageJ ROI zip that lies beside it in the same zip** as an instance label on every frame
of that movie (`tyx`), so the label has the extent of its raw.

Written for `zenodo-4515768-volpy-voltage-imaging-neuron-masks` (the VolPy corpus): `voltage_{L1,HPC,TEG}.zip`
hold, per movie, `<name>/<name>.tif` (a BigTIFF written by tifffile, 20000 or 10000 float32 frames, 0.9 to
5.9 GB, deflated in a zip of up to 17.5 GB) and `<name>/<name>_ROI.zip` (the neurons' outlines, a zip in the
zip). `tiff-multipage-zip-glob-lazy-i1142` reads the same member lazily but presents its frames as `z`, and
`imagej-roi-zip-tiff-grid` fills the same ROI zip as one `yx` plane, which the harness refuses beside a movie.

## Binding

One snippet, two forms, told apart by the urls. Every url is `<zip url>::<member>`, the member named in full (no
glob), and all urls of one array are in the same zip.

- **raw**: one url, the movie: `<zip url>::<name>/<name>.tif`.
- **label**: two urls in any order, the ROI zip and the movie it was drawn for:
  `<zip url>::<name>/<name>_ROI.zip` and `<zip url>::<name>/<name>.tif`. The member whose name ends in `.zip` is
  the ROI zip, the one ending in `.tif`/`.tiff` the movie. The movie gives the label its grid (y, x) and its
  frame count from its first IFD; none of its pixels are read.
- A member the zip does not hold raises with what it does hold: every TIFF and every `.zip` member by name, with
  its uncompressed size. Which ROI zip belongs to which movie is read off those names (here they share a folder
  and a stem).

### `pages`

`t` is its only value: every page of the TIFF is a frame of one movie, in the order the frames were taken.

- It is **needed where the file does not call its pages frames**: a tifffile shaped description
  (`{"shape": [20000, 128, 88]}`) and a plain multi-page TIFF name no axes, and ImageJ writes `slices=N` for any
  stack that was not saved as a time series. Without it on such a file the open raises with what the header
  says, the page count, the page size and the dtype.
- It is not needed for an ImageJ file that says `frames=N`.
- **How it is chosen**: from the record, never from a tool. The record's dimensionality is `2D+t` and its
  arrays are `tyx`, or its readme calls the file a movie. A file whose pages are the planes of a stack is not
  for this snippet. Set it on the raw and on the label alike, and give the reason in the binding.

No param needs `harness describe`.

## The arrays

**raw** `tyx (T, ny, nx)`, the file's dtype in native byte order, `access: plane`.

- **Frame order**: frame `i` is page `i` of the file, the order the pages lie in it. There is one file per
  movie, so no order is taken from names.
- `T` is counted from the first IFD: the pages lie in one run from the first strip to the second IFD, and a
  tifffile description's shape must give the same count.

**label** `tyx (T, ny, nx)`, `uint16` (`uint32` for more than 65,535 ROIs), `access: plane`.

- A pixel holds the id of the ROI that covers it, 0 where none does. **An ROI's id is its 1-based position among
  the `.roi` members of the ROI zip's directory**, the order the ROI Manager lists them in (not the order of
  their names). The opened array carries the number of ROIs as `count`.
- **The same plane at every `t`.** The ROIs are outlines of objects that hold for the whole movie (here:
  neurons of a motion-corrected movie), so label frame `i` is that plane beside raw frame `i`. The position an
  `.roi` header names (slice or frame) is ignored: here it is the plane of the summary-image stack the outline
  was drawn on (1 or 2), not a frame of the movie. An ROI set whose ROIs each belong to one frame is not for
  this snippet.
- **Fill**: ImageJ's convention. An integer coordinate is a pixel corner, pixel `(x, y)` spans
  `[x, x+1) x [y, y+1)`, and a pixel belongs to the ROI when the outline encloses its centre (even-odd rule).
  Where two ROIs overlap, the later one in the zip is kept: an instance label holds one id per pixel.
- **ROI types**: polygon, freehand and traced outlines (types 0, 7, 8), with the float coordinates when the
  header says they follow, else the int16 ones added to the bounding box corner, and plain rectangles. Anything
  else (oval, composite, line, point, rounded rectangle, ...) is refused at open with the ROI's name and type,
  as is an outline of fewer than 3 points. `.roi` files are parsed here (`struct`): no ImageJ ROI library is on
  the allowlist.
- **Wrong-movie guard**: an ROI that lies wholly outside the movie's frame is an error at open, with its
  bounds and the frame size. ROIs partly outside are clipped.

`voxel_size_nm` is `None` for both: these files state none (resolution tags 1.0, no unit), and ImageJ's
calibration is not read.

## What files it reads

Single-channel TIFFs (classic or BigTIFF, any integer or float dtype, either byte order) whose pages are
uncompressed and follow each other from the first strip: what tifffile writes for a stack (the first IFD, the
pixels, then the other IFDs) and ImageJ stacks, including those over 4 GB that have one IFD and count their
images in the description. The layout is checked from the first IFD and the member's size in the zip's
directory, not assumed; a file laid out otherwise is refused with the offsets found, as are compressed or tiled
pages, RGB, several channels, hyperstacks with planes and frames, OME-TIFF, and a first IFD behind the pixels.
Zip members may be deflated or stored; other methods (Deflate64, zstd) are refused by name.

## What a read costs

- **Opening** reads the zip's directory and the first block (1 MiB) of the movie's deflate stream, for a raw
  and for a label alike; a label also reads its ROI zip (a few KB), whole, into memory, checked against its
  length and CRC in the outer zip's directory.
- **A raw read** inflates the member from the nearest kept inflater state before the rows it wants, up to those
  rows, and fetches only the packed bytes that takes, in long ranges (8 MiB requests, four side by side). A
  state is kept every 8 MiB of inflated data (or 1/256 of the member, if that is more). So:
  - the first read of frame `t` costs the member's packed bytes from its beginning (or from as far as an
    earlier read came) up to frame `t`: frame 0 a block, the last frame the whole member;
  - a frame before one already read costs no further bytes and inflates at most one step.
- Neither the packed nor the inflated member is held whole, in memory or on disk.
- A read that ends on the last row of the last frame goes on to the member's end and checks its length and CRC
  against the zip's directory (when the member was inflated in order from its start).
- **A label read** costs nothing: the outlines are filled on the first read and kept as one plane.

## Limits

- One movie per array. No glob, no series of several files, no channels, no z.
- **A frame deep in a deflated movie costs the member up to it, once per job**: float32 voltage movies deflate
  little (the example's 907 MB are 735 MB packed), so the last frames of the 5.9 GB movies cost several GB
  against a job's byte cap. A deflate stream has no second entrance; a job that takes its crops from early
  frames, or from few frames, pays less.
- The inflater states live in the opened array: a new job starts from the member's beginning again, with the
  packed bytes the job's cache already holds.
- The fill is ImageJ's rule, not caiman's `nf_read_roi_zip`, which the dataset's readme names: that function
  fills with scikit-image's `polygon` on the vertices moved by one pixel, which samples a pixel at its lower
  right corner instead of its centre. The two differ on outline pixels only (numbers below).
- Overlapping ROIs lose the earlier one's pixels in the overlap.
- The centre rule is close to, but not always pixel for pixel, ImageJ's own filler where an edge passes exactly
  through pixel centres (a diagonal unit step does). This was not compared with ImageJ.
- Only polygon and freehand ROIs with integer coordinates were read on real data; float coordinates, traced
  outlines, rectangles, clipping at the frame's edge, ImageJ movies, stored members and the refusals were run on
  synthetic input only.
- No voxel size.

## Tested on

`examples/zenodo-4515768-volpy-voltage-imaging-neuron-masks.yaml`: `HPC.38.03/HPC.38.03.tif` (BigTIFF,
description `{"shape": [20000, 128, 88]}`, float32, first strip at byte 496; 907,040,200 B, 735,331,090 B packed)
and `HPC.38.03/HPC.38.03_ROI.zip` (five `.roi` files, version 227: two freehand, three polygon, integer
coordinates) in `voltage_HPC.zip`.

- `harness smoke`: raw `tyx [20000, 128, 88]`, label `tyx [20000, 128, 88]`, 9 s, 1.7 MB fetched. Its one
  warning is that the label's `uint16` is not the record's dtype `unknown`.
- `harness crop --n 4`: four crops of 88 x 88 (the frame is 88 wide) on frames 1449, 2725, 9660 and 16598, each
  with its label; 617 MB fetched in 10 minutes, the packed bytes up to frame 16598. `harness preview` of the
  crop on frame 16598 (the one looked at) shows the outlines around the cells as in the placement check below.
  `harness verify` reports one error for each crop, `crop.json has no licence`: the record block the test ran
  with carries no `license`, which is the record's matter and not this reader's.
- **Pixels.** Frames 0, 1, 2, 5, 300 (a box), 400, 777 and 1129 equal the same frames cut by hand from a plain
  `zlib` inflate of the member's first 40 MiB of packed bytes (page `t` at byte `496 + t * 45056`). The last
  frame (t 19999) was read after frames 0 to 2999: the whole member inflated in order, and its length and CRC
  agreed with the zip's directory (735 MB, 8 minutes from Zenodo); t 10000 after that cost no bytes and 0.02 s.
- **Label.** Ids 1 to 5 cover 766, 497, 366, 560 and 464 pixels (2,653 of 11,264); no pixel lies in two ROIs,
  and frame 19999 is frame 0. Filled as caiman's `nf_read_roi_zip` would, the five masks have 766, 497, 372, 562
  and 461 pixels and differ from these in 96, 74, 34, 44 and 33 outline pixels.
- **Placement.** The outlines were drawn over the mean of frames 100 to 2999 and over a local correlation
  image of the same frames (each pixel's high-passed trace against its 8 neighbours'): ROIs 1, 2 and 5 each
  enclose a bright cell body in the mean image, and ROI 1 follows the ring that the correlation image shows
  there; ROIs 3 and 4 lie on dimmer ground where the picture decides nothing. That is a look at one picture,
  not a measurement: the mean image inside the ROIs is 1.20 times the frame's mean as read and 1.12 to 1.20 with
  the label flipped, turned or moved by 3 to 10 pixels, which does not tell them apart, and the same holds for
  the correlation image (0.98 against 0.97 to 0.99). A transposition is ruled out by the ROI bounds (y reaches
  122 on a frame 88 wide and 128 high), a flip by eye only, and an offset of a pixel or two by nothing here.
- The other 23 movies (`voltage_L1.zip`, `voltage_TEG.zip`, the rest of `voltage_HPC.zip`) were not opened
  here; by the record they are files of the same kind, one raw and one label each, bound the same way.
- A synthetic zip served over the harness's range server, deflated and stored: a tifffile BigTIFF movie read
  frame by frame, in boxes and backwards against the array it was written from; an ROI zip of 40 random
  polygons (integer and float coordinates, the three outline types) and a rectangle against a per-edge even-odd
  reference at every pixel centre; ImageJ movies with `frames=N` (no param) and `slices=N` (refused without
  `pages: t`); and the errors for a missing member, a glob, compressed pages, an oval ROI, an ROI outside the
  frame and urls that fit neither form.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
