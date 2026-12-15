# svs-corner-boxes-json-i468

Reads the **boxes of one per-slide annotation JSON** as a label on the full-resolution pixel grid of the
**Aperio SVS** slide they were drawn on: filled rectangles, `yx`, as instance ids or class ids. Written for
`h26liu/gbm-db` (Glioblastoma TCGA-WSI-Annotations: mitotic figure boxes on TCGA-GBM diagnostic slides, which
come from the GDC). The catalog's other box readers take COCO JSON, CSV, YOLO txt or XML; `svs-coco-boxes-i308`
refuses this file as "not a COCO JSON".

The JSON is one object:

```json
{"created": 1717379741144,
 "name": "TCGA-06-0130-01Z-00-DX1.0391b65f-4e1d-4444-abb0-e5804606d461.svs",
 "data": [{"isFalse": false, "isNew": false, "className": "atypical",
           "tl": {"x": 5043.5, "y": 4835}, "tr": {"x": 5100.5, "y": 4835},
           "bl": {"x": 5043.5, "y": 4898}, "br": {"x": 5100.5, "y": 4898}}, ...]}
```

## Urls and what is read

`urls: [<the SVS>, <the JSON>]`, in any order: exactly one TIFF and one JSON, told apart by their first bytes
(`II`/`MM`, `{`), not by their names (a GDC url is `/data/<file_id>`).

- **The SVS gives the grid and the pixel size, nothing else.** The shape is ImageLength x ImageWidth of its
  first page, which in an SVS is the full-resolution level; the voxel size is that page's Aperio `MPP` times
  1000 for `y` and `x` (`None` without a positive `MPP`), the value the raw readers of the same slide report.
  Only that page's tags are read, by range: 2.1 to 3.2 MB (the harness's 1 MiB blocks) for slides of 22 MB
  to 840 MB. No tile is read. A TIFF whose first page is not an Aperio page is refused. Bind the raw of the same
  url with an SVS reader (`wsi-czi-svs-rgb` reads this dataset's).
- **The JSON is read whole at open** (0.8 to 103 kB in this dataset). A read fetches nothing.
- **The array** is `yx`, `access` `plane`: everything was read at open, so a whole plane costs only its memory
  and a region only its own. A read paints the boxes that meet its region; no plane is built unless one is
  asked for.

## How boxes become pixels

- **Frame.** Corner coordinates are pixels of the slide's full-resolution level, x to the right and y down from
  the image corner. A box covers the pixels `[floor(top), ceil(bottom)) x [floor(left), ceil(right))`: every
  pixel it touches. Top, bottom, left and right are the smallest and largest y and x of the four corners.
- **Upright rectangles only.** Each named corner must lie within 1 pixel of the corner of that rectangle its
  name says (`tl` at the smallest x and y). A slanted or mirrored box, an empty one, or a corner that is not
  `{x, y}` with two finite numbers fails the open and names the entry.
- **The slide's edge.** A box over the edge is clipped. A box wholly outside the grid fails the open: the grid
  comes from another file than the boxes, so such a box means the JSON is not this slide's.
- **`boxes: instance`** (`uint32`): a box is filled with its 1-based position in `data[]`. An entry that is left
  out (below) keeps its number unused, so an id names the same entry whatever the other params.
- **`boxes: semantic`** (`uint8`): a box is filled with the 1-based position of its `className` in `classes`.
- **Overlap.** Background is 0. Boxes are painted largest first, so where two overlap the smaller one is on
  top; among boxes of one size the later one in `data[]` is.
- **`isFalse`.** An entry whose `isFalse` is true is not read by default: the open fails, names the entries and
  asks for `is_false`, `drop` (leave them out) or `keep` (fill them as any other box). Neither the files nor
  the repository say what the flag means, and it is false in all 639 entries of the 8 files read while writing
  this, so the snippet does not guess. An absent `isFalse` is false. `isNew` and `created` are not looked at.
- **A missing `className`** (absent, `null` or `""`; one of the 639 entries, `data[]` entry 142 of
  `TCGA-02-0003-DX1.json`). The instance form fills such a box like any other: it is a box. The semantic form
  has no value for it and fails the open until the binding names it: `null` in `classes` gives it an id of its
  own, `null` in `drop_classes` leaves it out.

## Params and how each is chosen

No param needs `harness describe`: every error of the open that concerns a param ends with what the file holds,
e.g. `3 data[] entries for slide 'TCGA-06-0130-...svs'; className: 'atypical': 2, 'normal': 1; isFalse true: 0`.
A binding without params gets exactly that.

| param | meaning | chosen from |
|---|---|---|
| `boxes` | `instance` or `semantic`, always needed (it is not marked `required` in `snippet.yaml`, so that the snippet's own error can list what the file holds) | what the label is for; a binding usually has one entry of each |
| `classes` | `semantic` only, and required for it: the `className` strings in id order, the first being 1; `null` stands for entries without a `className`. A name that no entry of this file has is allowed, so one list serves every slide of a dataset and keeps its ids the same. Refused with `instance` | the dataset's classes (the record's `classes`); a `className` of the file that is neither here nor in `drop_classes` fails the open with the file's names and counts |
| `drop_classes` | `className`s whose boxes are left out, in either form; `null` stands for entries without one | the same list in the error; e.g. `[null]` for the semantic form of a file with an unnamed box |
| `is_false` | `drop` or `keep`, for entries whose `isFalse` is true; a file with such an entry fails the open without it | the error names the entries; what the flag means is the binding's to find out and give as its reason |
| `count` | the number of `data[]` entries (all of them, left out or not); another number fails the open, so a changed file is noticed instead of renumbering the ids | the count in the error, or the record |
| `slide_name` | the SVS file name that the JSON's `name` must give | the JSON's `name` (in the error); it is the `file_name` GDC states for the slide's file id, which is how the two urls are paired |

## Known limits

- **Boxes, not masks.** A label pixel says "inside a box drawn around a mitotic figure", not "mitotic figure":
  the boxes are 21 to 205 px on a side (about 50 px, 25 µm, typically) and take in the cell around the figure.
  Whether a binding may call that `instance` or `semantic` is a human's decision (see the example's `reasons`).
- **The pairing is the binding's.** The snippet checks only that no box lies outside the grid, and
  `slide_name` against the JSON. It cannot read the slide's file name: a GDC url does not show it and the SVS
  does not hold it.
- **Sparse.** A slide holds a few to a few hundred boxes (360 on the 2.5 gigapixels of `TCGA-02-0033`). The
  harness looks over a label plane for annotations only when the plane has at most 2^28 pixels (the sample
  slide has 44 million; the three other slides opened have 1.3 to 2.5 thousand million), so on a larger slide
  crops are placed without regard to the boxes and nearly all are background.
- Tested on real data: the record's sample pair (3 boxes, 22 MB slide) through `harness smoke`, `crop`,
  `verify` and `preview`, and the label opens of three more pairs whose GDC file ids were looked up by the
  JSON's `name` (`TCGA-06-0141`, `TCGA-02-0033`, `TCGA-02-0003`; slides of 458 to 840 MB, 4 to 360 boxes). On
  three of the four slides boxes were laid over the pixels read by `wsi-czi-svs-rgb`: 15 of 15 looked at frame
  a mitotic figure. All 8 annotation files that could be fetched were painted in both forms and compared with
  an independent painting. `is_false`, clipping, refusals, `null` in `classes`, a BOM, staging on `NeedsFetch`
  and strided reads were run on synthetic files only. The other 69 annotation files were not read (the job
  cannot list `github.com`), so a variant among them (a true `isFalse`, a slanted box) fails the open with its
  reason instead of being read.
- A read with a slice step other than 1 builds the region's bounding box first. The harness reads boxes.
- The `ambiguous/*.svs_ambiguous.json` files of the same repository (model detections per tile) are another
  format and are not read.
- An SVS that cannot be read by range (`NeedsFetch`) is staged whole for its header.

## Example

`examples/github-h26liu-gbm-db-tcga-mitotic-figures.yaml`: the record's sample slide
(`TCGA-06-0130-01Z-00-DX1`, 7350 x 6000, 0.5015 µm per pixel) read by `wsi-czi-svs-rgb` as the raw, and its 3
boxes twice: by instance (ids 1..3) and by class (`classes: [normal, atypical, granular, uncertain]`, ids 1 and
2 on this slide). The example binding's `snippets_commit` is the commit before this snippet's own (a binding
can't name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
