# json-corner-boxes-svs-grid-krokicki-351

A label only. Reads the **boxes of one per-slide annotation JSON** of the
[gbm-db](https://github.com/h26liu/gbm-db) repository (Glioblastoma TCGA-WSI-Annotations: mitotic figures on TCGA
H&E slides) and presents them as filled rectangles on the pixel grid of that slide's **Aperio SVS**.

```json
{"created": 1717379741144,
 "name": "TCGA-06-0130-01Z-00-DX1.0391b65f-4e1d-4444-abb0-e5804606d461.svs",
 "data": [{"isFalse": false, "isNew": false, "className": "atypical",
           "tl": {"x": 5043.5, "y": 4835}, "tr": {"x": 5100.5, "y": 4835},
           "bl": {"x": 5043.5, "y": 4898}, "br": {"x": 5100.5, "y": 4898}}, ...]}
```

The catalog's other box readers take MS COCO JSON (`svs-coco-boxes-i308`), CSV, YOLO txt or XML. This file is
none of them: it has no image size, no numeric class ids, and four named corners per box.

## Urls: the JSON and its slide

`urls` holds exactly two files, in either order, told apart by their first bytes: a JSON object (`{`) and a TIFF
(`II*`, `MM*`, or BigTIFF). Neither url needs a file extension (a GDC data url has none).

- **The slide gives the grid.** The JSON states no width or height, so the `yx` shape is the `ImageLength` x
  `ImageWidth` of the TIFF's **first page**, which in an SVS is the full-resolution level. Only that page's tags
  are read (two 1 MiB blocks of the 22 MB sample slide, three of a 2.5 GB one); no pixel of the slide is
  decoded, and the lower levels, thumbnail, label and macro pages are not looked at. Bind the slide's pixels
  with a raw snippet (`wsi-czi-svs-rgb`), and pair this label with it.
- **Coordinates** are pixels of that first page as stored, x to the right and y down from its corner. An Aperio
  header such as `6120x7450 [0,100 6000x7350]` says the stored image is a cut of a larger scan; the boxes are in
  the stored 6000 x 7350 image, with no offset added (checked on the pixels, see Example).
- **Voxel size** is the slide's: `MPP = <µm per pixel>` of the first page's Aperio description, times 1000, for
  `y` and `x`; `None` when the description has no positive `MPP`. The JSON states none.

## Params

- **`slide_name`** (required): the file name of the slide at the TIFF url. The JSON's `name` must equal it, or
  open fails and the error quotes the JSON's name. This is the check that the boxes belong to the slide: the SVS
  header itself does not carry the TCGA name (`Filename = 7392`), and a GDC data url is a file id. Choose it
  **from the slide's side**: the `file_name` the GDC files API gives for the url's file id
  (`https://api.gdc.cancer.gov/files/<file_id>?fields=file_name`), or the name the record gives the slide.
  Copying it from the JSON makes the check say nothing.
- **`boxes`** (required): `instance` or `semantic`.
  - `instance` (`uint32`): each box is filled with its 1-based number in `data[]`, whatever its className.
  - `semantic` (`uint8`): each box is filled with the 1-based position of its `className` in `classes`.
- **`classes`** (with `semantic` only, and required for it): the className values in class id order. 0 is
  background, so ids start at 1. `null` in the list stands for boxes whose `className` is null (or absent).
  Values that the file does not use may be listed, so one list serves every slide of a dataset. A box whose
  className is not listed raises: it has no semantic value, and dropping it would turn a marked figure into
  background. Without `harness describe`: leave `classes` out (or list one name) and the error lists the
  classNames the file's boxes have with their counts, e.g.
  `the boxes of <url> have 'atypical': 2, 'normal': 1`; the ids come from the record's classes.
- **`count`** (optional): the number of boxes `data[]` must hold, so that a changed file fails at open instead
  of renumbering the instance ids. `0` states that a slide annotated with no box is meant.

## How a box becomes pixels

- A box is the rectangle from `tl` to `br`: the pixels `[floor(tl.y), ceil(br.y)) x [floor(tl.x), ceil(br.x))`.
  Half-pixel and other fractional corners occur (`x: 5043.5`, `y: 2127.545454545454`); a fractional edge is moved
  outwards, so the box covers every pixel it touches.
- **Overlap.** Background is 0. Boxes are painted largest first, so where two overlap the smaller one is on top;
  among boxes of one size the later one in `data[]` is on top. A box lying wholly under smaller ones would leave
  no pixel (184 of the 6,083 boxes of gbm-db meet another box; none is wholly hidden).
- **An empty `data[]`** is an all-zero label, not an error: 9 of gbm-db's 77 files hold no box, and `name` has
  already said the file is this slide's.
- **Access `chunk`.** The JSON is read whole at open (the largest of the set is 398 kB); a read paints only the
  boxes that meet its region and costs no bytes.

## `isFalse`, `isNew`, and boxes with no className

- **`isFalse` and `isNew` are refused when set.** Every one of the 6,083 boxes in gbm-db's `annotations/` has
  both `false`, and the repository does not say what they mean (they look like the review state of a detection:
  rejected, or newly added). A box flagged as false would probably not be a mitotic figure at all, so painting
  it and dropping it are both guesses. A box whose `isFalse` or `isNew` is anything but `false` (or absent)
  therefore fails the open and names the box; reading such a file is a decision for a new snippet.
- **A box with no className** (`"className": null`: 4 boxes of the set, in TCGA-02-0003-DX1 and
  TCGA-08-0386-DX1) is a box like any other for `instance` and keeps its number. For `semantic` it needs an id of its
  own: list `null` in `classes`; otherwise the open fails and says so.

## Refused at open, with the reason

Anything but one JSON object and one TIFF in `urls`; a JSON that is not an object with a string `name` and a list
`data` (an MS COCO JSON, for one); a `name` other than `slide_name`; `count` not met; a box with `isFalse` or
`isNew` set; a corner that is not `{x, y}` of finite numbers; corners that are not those of an axis-aligned
rectangle (`tl.x = bl.x`, `tr.x = br.x`, `tl.y = tr.y`, `bl.y = br.y`: true of every box in the set; a rotated
outline is not read); a box that is empty or reversed; a box that reaches outside the slide's grid (the grid
comes from another file, so this is the sign of a wrong pairing; no box of the set does on its own slide);
`classes` given with `instance`, or missing, repeated or not names for `semantic`; a className not in `classes`.

## Known limits

- Tested on the pixels of two slides (the 20x sample slide and one 40x slide, see Example). All 77 annotation
  files of gbm-db were opened in both modes against the first-page size of their own slides, read from the GDC:
  every box is inside its slide. The slides' pixels were not looked at beyond those two.
- This snippet reads no slide pixels, so the slide's compression does not matter to it. For the raw side it
  does: 58 of the 77 slides have JPEG tiles (compression 7, as the sample), 19 have Aperio JPEG 2000 (33003),
  which the raw reader of a binding has to be able to decode.
- The labels are **boxes, not masks**: a rectangle drawn around a mitotic cell (a median 67 x 67 px; one box of
  the set, a `granular` one in TCGA-02-0070-DX1, is 1075 x 2120 px), not the cell's outline. And the annotation
  marks mitotic figures only: background 0 means "no box", which is nearly the whole slide.
- A read with a slice step builds the region's bounding box first, so a strided read of a whole slide needs the
  whole plane in memory. The harness reads boxes.
- One slide per array. Binding the dataset means one raw and its label entries per slide.
- `ambiguous/*.svs_ambiguous.json` of the same repository (model detections per tile) is another layout and is
  not read.
- If the TIFF cannot be read by range, `io.fetch` takes it whole, which only a small file survives.

## Example

`examples/github-h26liu-gbm-db-tcga-mitotic-figures.yaml`: the record's sample slide
(TCGA-06-0130-01Z-00-DX1, 6000 x 7350, H&E, 0.5015 µm per pixel) read by `wsi-czi-svs-rgb`, and the 3 boxes of
`annotations/TCGA-06-0130-DX1.json` twice: by instance (ids 1..3) and by class (`normal` = 1, `atypical` = 2 on
this slide). While testing, the boxes were laid over the slide's pixels: each of the three frames one cell in
mitosis (a metaphase plate, an anaphase pair) with a few pixels of margin, and so do the three boxes looked at
on TCGA-02-0047-01Z-00-DX1 (40x, 87647 x 73939, 63 boxes). The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
