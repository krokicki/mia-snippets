# coco-json-normalised-boxes-krokicki-44

Reads the **bounding boxes** that a **COCO-style JSON** holds for one of its images and rasterises them on that
image's pixel grid as filled boxes, `yx`. The boxes are **`bbox: [x_center, y_center, width, height]`, each
normalised by the image's width and height** (0..1). Written for the U-2 OS time-lapse cell tracking dataset
(PUBLISSO frl:6526608), whose `annotations.json` (966,899,095 bytes, one line) holds 2,957,758 such boxes for
51,150 frames of 275 videos and no `segmentation`. `svs-coco-boxes-i308`, the catalog's other COCO box reader,
takes pixel boxes only (on this file it would draw every box inside the first pixel) and parses the JSON whole.

The raw is not this snippet's: a frame is a TIFF member of a tar.gz and is read by `tiff-targz-members`. The two
pair through `file_name`, which is the frame's member name in its archive (`001/images/142.tif`).

## What a box becomes

- **Geometry.** `x0 = (x_center - width / 2) * W`, `x1 = (x_center + width / 2) * W`, the same in y with `H`;
  `W` and `H` are the `width` and `height` of the image's own `images[]` entry, which are also the array's
  shape `(H, W)`. The box covers the pixels `[y0, y1) x [x0, x1)`, x to the right and y down. An edge within
  1e-6 of a whole pixel is that pixel (float noise of centre ± half); any other fractional edge is moved
  outwards (every pixel the box touches). In annotations.json every edge of every box is a whole pixel.
- **`boxes: instance`** (`uint32`): each box is filled with its `cell_id`, which is one cell's id in every frame
  of a video, so the ids of a frame are neither dense nor from 1 (frame 142 of video 001 has 47 cells with ids
  3..80). Two annotations of the image with one `cell_id` raise.
- **`boxes: semantic`** (`uint8`, or `uint16` when an id used is above 255): each box is filled with its
  `category_id`, the file's own id, not renumbered (here 1 `living_cell`, 2 `dead_cell`). An id that
  `categories[]` does not list raises.
- **Overlap.** Background is 0. Boxes are painted largest first (by the area stated, before clipping), so where
  two overlap the smaller one is on top; among equals the later one in `annotations[]`. A box lying wholly
  under others leaves no pixel.
- **Boxes over the edge are clipped** to the grid. (No box of annotations.json reaches over it.)
- **Refused**, with the reason: a `bbox` that is not four finite numbers, a centre outside 0..1 or a size
  outside (0, 1] (pixel boxes are not read: the error names `svs-coco-boxes-i308`), a `cell_id` or
  `category_id` that is not a whole number above 0.
- Only `bbox`, `image_id` and `cell_id` or `category_id` are read. `centroid` (a human annotator's point, which
  may lie off the box's centre), `parent_label`, `time_of_death`, `time_of_division` and `area` are not.
- **Voxel size** is `None`: the JSON states none. **Access** is `chunk`: everything is read at open, and a read
  paints the boxes that meet its region and costs no bytes.

## Params, and how each is chosen

- **`file_name`** (required): the `file_name` of exactly one `images[]` entry, as the JSON spells it. For this
  dataset it is `<video>/images/<frame>.tif`, the name of the frame as a member of its `video_<a>-<b>.tar.gz`,
  so it is the `member` param of the paired `tiff-targz-members` raw. Annotated frames are 049..234 of a video. A
  name the file does not have raises with what it offers: the number of images, the first five `file_name`s,
  and five of the same folder as the name asked for.
- **`boxes`** (required): `instance` or `semantic`, see above. A binding usually binds the JSON twice.

Neither needs `harness describe`: the names come from the error above and from the record's layout.

## How the file is read

`annotations.json` cannot be parsed whole within a job's memory, and fetching it costs 967 MB per job. So:

1. **The head, streamed.** The top-level object is walked through a moving window (4 MiB reads), an array one
   element at a time: `categories[]` is kept, of `images[]` only the entry with `file_name` (plus a few names for
   the error), and the walk stops at the `[` of `annotations`. Here that is byte 10,153,004. Key order does not
   matter: an `annotations[]` that comes before `images[]` is passed element by element, which costs its bytes.
2. **The annotations, by bisection.** If the image's entry states `num_annotations`, the image's annotations are
   looked for as if `annotations[]` were sorted by `image_id`: a probe reads 64 KiB at the middle of the byte
   range, takes the first element that starts there, and halves the range by its `image_id`, down to 1 MiB; from
   there the elements are streamed until one of a later image. **The run is accepted only if it has exactly
   `num_annotations` elements.** Nothing else proves the order, so the file's own count is the check.
3. **Otherwise, the whole array.** With no `num_annotations`, or another number found, `annotations[]` is
   streamed from its start to its end (32 MiB reads), keeping the elements of the image. If the count is stated
   and still not met, open fails with both numbers. A file longer than the job's byte cap fails here with the
   harness's `BudgetExceeded`.

Positions are byte offsets because the window is decoded as latin-1, one character per byte; `file_name` and
the top-level keys are turned back into UTF-8 before they are compared. A single value that is not streamed (an
array element, a top-level scalar or object such as `info`) may be 64 MiB at most.

**Cost on annotations.json**, measured through the harness: 22,020,096 bytes for `001/images/142.tif` and for
`001/images/049.tif`, 24,229,271 for the file's last image `279/images/234.tif`, 20 to 40 s each. The cache is
per job, so two labels of one JSON in one job cost it once.

## Tested

- **The whole file, once** (a local copy, 2026-12-07): `annotations[]` is sorted by `image_id` throughout;
  `num_annotations` equals the number of annotations for all 51,150 images; no image has a repeated `cell_id`;
  every `bbox` is in range and every edge a whole pixel inside the 1024 x 1024 grid; `area` is width x height
  of the box in pixels. For 305 images (the first and last two, 300 at random, the example's) both modes
  returned exactly the `cell_id`s and `category_id`s that the full pass had collected, touching 21 to 24 blocks
  of 1 MiB.
- **Against the dataset's own rendering.** `001/ctc_files/man_track142.tif` (a member of the same archive, read
  outside the harness) is a `uint16` mask of frame 142 with the same 47 ids as the JSON's `cell_id`s. Each id is
  a filled rectangle with the same top-left corner as this snippet's box; its far edge is the same where the
  box's size is even and one pixel short where it is odd (that rendering halves the size in whole pixels).
  100% of the mask's pixels lie under a box and 99.7% under the same id (the rest is where boxes overlap).
- **Against the pixels** of `001/images/142.tif`: channel 0 means 408 inside the boxes and 222 outside; with y
  flipped 269, x mirrored 251, transposed 280.
- **Synthetic files** (not real data): shuffled `annotations[]` and missing `num_annotations` (both take the
  whole-array path), `annotations` before `images`, `categories` last, indented JSON, elements longer than a
  probe, non-ASCII strings with braces, clipping, fractional edges, ids above 255, `NeedsFetch`, and each
  refusal above.

## Known limits

- **The labels are boxes, not outlines**: the bounding box of each cell, filled. Whether a binding may call
  that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- One image per array. A time series is one raw and its label entries per frame; each open costs the head and
  the probes again in a new job.
- Bisection trusts `num_annotations`. A file that is not sorted and states a count that an unsorted run happens
  to meet would be read wrong; a file without the count is always read to the end of `annotations[]`.
- A probe takes the first `{` that decodes to an object with a whole-number `image_id` and is followed by `,` or
  `]` as an element's start. Annotations with nested objects that have an `image_id` of their own could mislead
  it; the count check then sends the read to the whole array.
- An image without annotations is an all-zero label, not an error.
- A read with a slice step builds the region's bounding box first.
- A zip member or a server without ranges is staged whole (`io.fetch`) and read from disk; only tested with a
  stand-in for `io`.
- Polygons, RLE masks and pixel boxes are not read.

## Example

`examples/publisso-6526608-u2os-timelapse-cell-tracking.yaml`: frame 142 of video 001, the first image member of
`video_1-20.tar.gz`, as the raw (`tiff-targz-members`), and its 47 boxes out of `annotations.json` by cell id
and by class. `harness smoke`: `ok`, shapes 1024 x 1024 x 3 and twice 1024 x 1024, 30,408,704 bytes in 42 s.
The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
