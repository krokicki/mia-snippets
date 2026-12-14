# tiff-tiled-multiple-points-json-i329

Reads **page 0 of one tiled TIFF or BigTIFF** at a plain URL (a pyramidal whole-slide image, or the mask
pyramid written for it), tile by tile, and, as its label form, the **grand-challenge "Multiple points" JSON
annotations** written for that slide, marked on its pixel grid as class ids. Written for the MONKEY challenge
training data (`images/pas-cpg/<case>_PAS_CPG.tif`, `images/tissue-masks/<case>_mask.tif`,
`annotations/json_pixel/<case>_{monocytes,lymphocytes,inflammatory-cells}.json`):

```json
{"name": "monocytes", "type": "Multiple points",
 "points": [{"name": "Point 0", "point": [8949.29102, 52716.7695]}, ...],
 "rois": [{"name": "ROI 0", "polygon": [[10203.123, 50568.4492], ...]}], "area_rois": 8672845.83}
```

One file holds one class, which is its `name` (and part of its file name); `point` is `[x, y]` in pixels of
page 0 of the slide, x to the right and y down; `rois` are the polygons inside which the cells were annotated.

The label is a points table, not a mask: it says where each cell is and what class it has, not which pixels
the cell covers.

Urls are plain URLs (or zip members, `<zip url>::<member>`); globs are not expanded. A url ending in `.json`
is an annotation file, any other the TIFF. Their order does not matter.

## Image form: `urls: [<one .tif>]`

- **Array.** `cyx` when page 0 has several samples per pixel (c 0..2 = R, G, B; YCbCr JPEG tiles are decoded
  to RGB by tifffile), `yx` when it has one (a mask). Values and dtype are the file's own.
- **Only page 0** is read, from its own tags: the further pages, the smaller levels of a pyramid, are never
  listed or fetched. A read fetches and decodes only the tiles that overlap the region asked for; tiles that
  lie within 1 MiB of each other in the file come by one read, and decoded tiles are kept (128 MiB) so the c
  planes of one box cost one decode. `access` is `chunk`. A server without Range has the file staged whole
  (`access: file`).
- **Voxel size** from page 0's `XResolution`, `YResolution` and `ResolutionUnit` (inch or centimetre), `None`
  when the unit is absent or not a length. These tags are a pixel size in a slide scanner's files; in a TIFF
  written by an image editor they are a print size (72 dpi), so check the value against the record.
- **Refused:** a page stored in strips, with depth, or with its samples in separate planes.

## Label form: `urls: [<one .json per class>, <the .tif>]`, `params.classes`

- **Grid.** `yx`, the height, width and voxel size of page 0 of the TIFF, read from its tags; no pixel of the
  TIFF is read. Name the slide the annotations were made on (for MONKEY, `<case>_PAS_CPG.tif`): the files
  cannot be paired by name, so the binding states the pairing by listing them together.
- **Values.** The pixel holding a point is the 1-based position of its file's `name` in `params.classes`
  (`uint8`, `uint16` from 256 classes; bind as `semantic`), every other pixel 0. 0 is "no point here", not
  "background". Files and classes pair one to one: a file whose name is not listed, a class without a file,
  or two files of one name raise, and the error lists each file's name.
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: pixel `(i, j)` covers
  y in `[i, i + 1)` and x in `[j, j + 1)`. A `point` may have a third number (z), which is ignored. Two points
  in one pixel: the one of the later class in `classes` is kept, within a class the later in the file.
- **A point outside the page raises**, naming the point: it means the file was not written for this TIFF.
- **Access** is `plane`: the files are read whole at open (they are small) and any region is painted from
  memory, so a read costs no bytes and never makes a plane larger than the region asked for.
- A file of another `type` (a polygon, a single point), or one that is not such an object, raises saying
  what it is.

## `roi`: only the annotated part

In these files the cells are annotated only inside the `rois` polygons, a few megapixels of a slide of
several thousand. Outside them the slide is full of cells without a point, so a crop drawn there pairs them
with an empty label. `params.roi: k` presents only the bounding box of polygon `rois[k]`: rows
`floor(min y)..floor(max y)` and columns `floor(min x)..floor(max x)` of page 0, cut to the page; index 0 of the
array is the box's first row and column.

- Give a raw and every label paired with it the same `roi`. A label takes the box from its own annotation
  files; an image or a mask bound with `roi` lists one annotation file of the case after its TIFF
  (`urls: [<the .tif>, <one .json>]`) to take the box from. When several annotation files are bound together,
  `rois[k]` must give the same box in each.
- A slide with several ROIs is bound once per ROI (one raw and its labels each).
- A point outside the box is not in the array (in the MONKEY case A_P000001, 1 of 1240 points lies 3 columns
  outside its ROI's box). Inside the box but outside the polygon nothing was annotated either: for MONKEY the
  tissue mask, bound beside the points with the same `roi`, is the polygon.
- Without `roi` the array is the whole page, in every form.

The box is a fixed part of the file that the file itself states and the binding names; the snippet does not
sample or choose anything, and the harness draws every crop inside the array it is given.

## Params and how each is chosen

Neither needs `harness describe`: the snippet's own errors list what the files offer.

- `classes` (label form): the `name` of each annotation file bound, in id order. Bind the files with any
  `classes`, e.g. `[x]`, and the error lists every file's name: `... (name 'monocytes') has 1 roi(s): ...`.
  Bind a union file (MONKEY's `inflammatory-cells`) alone or not at all, since it repeats the points of the
  class files.
- `roi`: a 0-based position in `rois`. An `roi` out of range (try `99`), or annotation files bound without
  `classes` and `roi`, raises listing each file's rois with their boxes:
  `0 ('ROI 0': rows 86279..88379, columns 9531..14098, 2101x4568 pixels); 1 ('ROI 1': ...)`.

## Known limits

- Page 0 only. A mask stored on a smaller grid than its slide cannot be paired by this snippet
  (`tiff-pyramid-level` names a page).
- Opening page 0 fetches its tile offsets and byte counts, 3.5 to 10 MB per file for these slides and masks
  (10,790 to 142,494 tiles); the label form opens the same TIFF, a cache hit when the slide is bound as raw.
- The ROI polygons give a bounding box only; the polygon itself is not rasterised.
- `json_mm` (millimetres) is not read, nor the ASAP XML; both hold the same points as `json_pixel`.
- One pixel per point. The files state no cell size, so nothing larger is drawn.
- Transient request failures are left to `io`'s own retries.

## Tested on

`aws-monkey-kidney-transplant-inflammatory-cells` (examples/): cases D_P000019 and A_P000001, real data from
`monkey-training.s3.us-west-2.amazonaws.com`.

- **Files.** Slides: 7- and 9-page BigTIFF, page 0 66560x42240 and 95744x97536, RGB uint8 as YCbCr JPEG in
  256 px tiles with JPEGTables. Masks: the same page-0 shapes, uint8, LZW in 512 px tiles, values 0 and 1.
  Both state 41,322 px/cm, 242.0 nm per pixel.
- **Points.** D_P000019: 177 monocytes and 104 lymphocytes, all in ROI 0's box (2951x3591) and on 281 pixels;
  the `inflammatory-cells` file marks exactly the same 281 pixels. A_P000001: 771 and 469, on 1240 pixels of
  the whole page; 782 in ROI 0's box (2101x4568), 457 in ROI 1's (1318x1845), one outside both.
- **Frame.** Mean of R, G, B at the marked pixels against the same points displaced: 77.1 at the points of
  D_P000019, 147 to 151 moved 40 px, 154 to 163 mirrored, 157 with x and y exchanged, 162 over the ROI tissue;
  A_P000001 99.4 and 98.7 against 188 to 196, 194 to 200, 198 to 203 and 198 to 200. Drawn on the slide, the
  points sit on nuclei. 280 of 281 and 1233 of 1239 points lie on the tissue mask.
- **Masks.** 1 covers 82 %, 73 % and 79 % of the three boxes; D_P000019's 8,672,953 pixels are the file's
  `area_rois` (8,672,845.8), so the mask is the ROI polygon.
- **Windows.** A box read through the `roi` arrays equals the same pixels read through the whole-page arrays,
  for slide and points; a 256x256 region equals that part of the whole box.
- **Harness.** `smoke` ok, no warnings, 14,088,360 bytes from an empty cache. `crop --n 4`: 4 crops, none
  rejected, 22,476,968 bytes, each with points and mask; `preview` drew them. `verify` passed every check but
  one, `crop.json has no licence`: the record block of the issue carries no `license`.
- **Synthetic** (local range server, through the loader): YCbCr JPEG and LZW pyramids against tifffile's own
  decode over slices, steps, negative steps and ints; only the touched tiles fetched; a server without Range;
  class order, colliding points, more than 255 classes, `roi` boxes, and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
