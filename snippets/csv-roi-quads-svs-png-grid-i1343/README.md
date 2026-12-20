# csv-roi-quads-svs-png-grid-i1343

Reads the regions of interest (ROIs) of one slide from a CSV table of one row per ROI, as a label (`yx`). It was
written for PAIR-BST (`Sarcoma_WSI_and_ROI_Metadata.csv`, 2252 rows over 470 slides):

```
slide_name,patient_idx,roi_idx,diagnosis_raw,diagnosis,differentiation,growth_pattern,top_left_x,top_left_y,top_right_x,top_right_y,bottom_left_x,bottom_left_y,bottom_right_x,bottom_right_y
012945da-…,658cfc46-…,3,Myxofibrosarcoma,Myxofibrosarcoma,Myxoid,Epithelioid,16902,19693,20410,21718,14877,23201,18385,25226
```

Each ROI is a quadrilateral, four corners in eight columns, in pixels of the slide's full-resolution level, x
right and y down. About 30% of the rows are squares turned by some angle, so they are polygons and not boxes.

`urls` are two, in any order, told apart by their first bytes: the table, and the image the label is on.

| the image | the label |
|---|---|
| an Aperio SVS | the ROIs of `slide_name` on the grid of the SVS's first page (ImageLength x ImageWidth), voxel size from the Aperio `MPP`. A pixel belongs to a ROI when its centre lies inside the quadrilateral (corners at whole numbers a, b fill the pixels [a, b)). `rois: instance`: the ROI's `roi_column` number, uint32. `rois: semantic`: the 1-based position of its `class_column` value in `classes`, uint8. 0 is background; where two ROIs overlap the later row is on top; a part of a ROI outside the slide is cut off |
| a PNG that is one ROI cut out of its slide (`<slide_name>_roi_<n>.png`) | the class of the row `slide_name`, `roi_idx` over the whole PNG grid (`rois: semantic` only, uint8), no voxel size (the PNG states none, and `png-image` gives none) |

It pairs with `wsi-czi-svs-rgb` (the SVS) and `png-image` (the PNG). Of the SVS only the first page's tags are
read and of the PNG only the header; the table (433 KB) is read whole at open. A read paints the ROIs its region
touches and fetches nothing; `access` is `plane` for that reason (a plane small enough to hold can be looked
over whole).

## Params, and how each is chosen

No param needs `harness describe`: left out or wrong, each raises an error that lists what the table holds.

- `rois` (always): `instance` or `semantic`. Without it the error lists the table's columns.
- `slide_name` (always): the `name_column` value of the slide's rows. The files do not say it: a figshare
  `ndownloader` url shows no file name and the SVS header's `Filename` is anonymised. It comes from a listing
  that names each url's file; for PAIR-BST, `https://api.figshare.com/v2/articles/<article id>/files?page_size=1000`
  gives `name` and `download_url` per file, and the slide name is the SVS's name without `.svs`, or a PNG's
  name before `_roi_<n>.png`. Left out or in no row, the error says how many names the table has, with examples.
  On an SVS a ROI whose centre is outside the slide's grid fails the open; a wrong slide of a fitting size is not
  noticed.
- `roi_idx` (a PNG only): the `n` of `<slide_name>_roi_<n>.png`. Left out or not one of the slide's, the error
  lists the slide's ROI numbers with their classes.
- `class_column`, `classes` (`rois: semantic`): the column with the class as text, and its values in class id
  order. `classes` must be exactly the values the column takes in the whole table, so every slide and PNG bound
  with the same list gets the same ids. Without `class_column` the error lists the columns with their values;
  without or with other `classes` it lists the column's values with their row counts, which are not named and
  which no row has.
- `name_column` (default `slide_name`), `roi_column` (default `roi_idx`), `corner_columns` (default the eight
  headers above, in the order top left x, y, top right x, y, bottom left x, y, bottom right x, y): for a table
  that names its columns otherwise. A header that lacks one fails the open with the table's columns.

## What was checked on the pixels

On slide 012945da-7814-4a9f-8fa9-00a3d6f70e5a (SVS figshare file 67921830, 32968 x 50400, 5 ROIs):

- **Upright ROIs are exactly the pixels the row names.** The PNGs of ROIs 1 and 2 match the slide region
  [top_left, bottom_right) resampled to 4096 x 4096, at no shift (best match within 4 px; Pearson r of grey
  values in 16 px blocks 0.62 to 0.64, against 0.13 at most for the mirrored and turned readings). So the
  corners are full-resolution pixels of the SVS's first page, x right, y down, with no offset.
- **A turned ROI's PNG is not the turned quadrilateral.** The PNGs of ROI 3 (corners turned 30.0 degrees) and
  ROI 4 (11.9 degrees) match the slide only as the *upright* square of the same side about the same centre
  (r 0.64 and 0.61 at no shift), and not in the frame of their corners (r 0.04). The table and the PNG agree
  on the ROI's centre and size and differ in the angle. This snippet fills what the table says on the slide,
  and the whole grid of a PNG. Which of the two the pathologist drew is not something the files say.

## Known limits

- The labels are regions a pathologist chose, each with the class of its tissue: filled quadrilaterals of
  about 4050 px, not outlines of anything in the image, and tissue outside them is unlabelled, not background.
- On the PNG of a turned ROI the label covers the whole image, whose corners lie outside the table's
  quadrilateral (see above); for a ROI turned by 45 degrees that is 17% of the image.
- 32 pairs of ROIs of one slide overlap in the table; the later row is on top.
- A row whose corners do not go once around a convex quadrilateral, a ROI number that is not a whole number
  from 1 or occurs twice in a slide, and an empty class cell fail the open; none occurs in this table.
- Only comma-separated UTF-8 tables with one header row, at most 64 MiB; only Aperio SVS (another TIFF is
  refused, never tested) and PNG. Plain urls only: a zip member was never tested.
- It offers no `scales`: the label is drawn, not stored.
