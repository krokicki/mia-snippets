# hdf5-masks-crop-manifest-zip-canvas-glob-i1553

Reads **per-object masks kept in one HDF5 file per slide as a label on the PNG crops cut around the objects**:
one plane per crop on a canvas (`zyx`, `uint8`), 1 on the crop's object and 0 elsewhere. The planes are those of
`jpeg-png-zip-sizes-glob-i565` bound with the same `urls`, `glob` and `canvas`, which reads the crops.

Written for the Pollen AI Atlas (Zenodo 20690944), whose whole-slide images are not released. Its one zip holds

| member | what it is |
|---|---|
| `<root>/pollen_grain_crops/<origin>/<slide>/<slide>_<grain>_x<x1>_y<y1>_w<w>_h<h>.png` | the crop of one grain (the raw) |
| `<root>/pollen_grain_crops/<origin>/<slide>/<slide>_manifest.csv` | a row per crop: its box and its window in the slide |
| `<root>/filtered_detections/<origin>/<slide>_filtered.h5` | `results/mask` N x M x M, `results/topleft` N x 2, `results/bbox` N x 4 |

Masks, boxes and crops are all stated in whole-slide pixels, and a mask (M x M, 395 to 1112 in the files read) is
a window of the slide around its grain, larger than the crop and elsewhere. This snippet cuts each mask to its
crop's window.

## What the files say (measured, not taken from the record)

On five slides of the four origins (Pinus, Picea, `cedrus_2_edf`, `mediterranean_pollen_plantago_reference`,
`Ambrosia-Iva_reference_10l_1m_Iva_edf`): all 22,480 manifest rows against the HDF5 tables, and 4,046 masks.

- **The `_x<x>_y<y>` of a crop's name is the corner of the grain's box, not of the crop.** It equals the
  manifest's `bbox_x1`, `bbox_y1` and `results/bbox[:, :2]`. The crop's window is the manifest's `crop_x0`,
  `crop_y0`, `crop_w`, `crop_h` (the name's `_w<w>_h<h>` are `crop_w`, `crop_h`): the box with 5 pixels before
  it and 4 after it in 22,465 rows (`crop_x0 = x1 - 5`, `crop_w = x2 - x1 + 10`), and cut off or shifted at the
  slide's edge in the 15 others (`crop_y0 = 0` with `y1 = 0`, for example). The issue took the name's x and y for the window's corner, which
  would put every mask 5 pixels off; the window is therefore read from the manifest.
- **The number in a crop's name is the index of its mask.** Row `<grain>` of `results/bbox` and
  `results/topleft` equals the manifest row's `bbox_*` and `wsi_topleft_x`, `wsi_topleft_y` in every row. In
  each of the 80 crop folders the numbers run from 0 without a gap (from the zip's directory).
- **`results/topleft` is (x, y).** `bbox` is [x1, y1, x2, y2] with x2 and y2 the last column and row. Each mask
  read, placed with `topleft` as (x, y), is nonzero in exactly the columns x1 to x2 and rows y1 to y2 of its
  bbox; placed as (y, x), none is.
- Mask values are 0 and 1 (`uint8`). 20 crops decoded (13 of Pinus, 7 of Picea, 3 of them cut at the slide's
  edge) have the size the manifest states, 8-bit RGB.

## What it reads

- **URLs.** The zip, as the raw has it (no `::`). Several zips are concatenated in binding order.
- **`glob`**: the raw's glob, an `fnmatch` pattern over the zip's member names (`*` also crosses `/`). The
  matches, sorted by name as strings, are the planes: the order `jpeg-png-zip-sizes-glob-i565` gives them.
  Every match must be a crop as named above: the folder also holds the manifest, so the pattern ends `.png`.
  **Left out, or matching nothing, open raises with the zip's crop folders and the number of crops in each**
  (the first 12 by name and how many more).
- **`canvas: [height, width]`**: the raw's canvas. A crop of `h x w` lies at rows `(height - h) // 2` to `+ h`
  and columns `(width - w) // 2` to `+ w`, the placement of `jpeg-png-zip-sizes-glob-i565`; the mask is drawn
  there and the rest is 0. **Left out, or smaller than a crop, open raises with the largest height and the
  largest width the matched names state (and the crops that have them), the canvas that holds them all and
  the share of it that would be fill.** Give that canvas to the raw and to the label.
- **The slide's files** are found from the crops' folder: `<slide>_manifest.csv` in it, and
  `<root>/filtered_detections/<origin>/<slide>_filtered.h5`. Open raises when the zip lacks one, naming the
  files of that kind beside where it looked.
- **A plane.** For crop `<slide>_<grain>_x<x1>_y<y1>_w<w>_h<h>.png`: its manifest row gives the window; mask
  `<grain>` is read where the window meets it (`mask[grain, crop_y0 - top : .. + h, crop_x0 - left : .. + w]`,
  `left, top = topleft[grain]`) and nonzero becomes 1.
- **Checked on every plane read**, each raising with both sides of the comparison: the manifest has exactly one
  row for the file name; the row's `bbox_x1`, `bbox_y1`, `crop_w`, `crop_h` are the name's x, y, w, h; `<grain>`
  is below N; row `<grain>` of `results/bbox` and `results/topleft` equals the manifest row's box and
  `wsi_topleft`; the window holds the box; and the mask as cut and placed is nonzero in exactly the box's first
  and last columns and rows. The last check is what shows a `topleft` in the other order or a mask of another
  grain. A manifest without the columns, or an HDF5 file without the three datasets in these shapes, raises
  with the header or the datasets the file has.
- **Axes** `zyx`, z the crops in name order (independent pictures, not depth). **dtype** `uint8`, values 0
  and 1: a plane holds the one grain its crop was cut for. **Voxel size** `None` (the files state none; the
  pixel size differs per slide, `metadata/slide_manifest.json`).
- **Access** `plane`. Open reads the zip's directory (`io.list`) and nothing else. The first plane read of a
  slide takes that slide's manifest and HDF5 file with `io.fetch` (deflated members here: 0.2 MB to 208 MB for
  the HDF5, up to 12 MB for the manifest; a stored HDF5 member is read by range); the tables of three slides
  stay open. A read then decodes the chunks of one mask under the crop's window. No PNG is read.

## Choosing params

Nothing here needs `harness describe`.

1. Bind the zip with no params and run `harness smoke`: the error lists the crop folders. `glob` is
   `<folder>/*.png` for one slide, or a pattern over several, the same on raw and label.
2. Run again with `glob`: the error names the canvas. Put it on both arrays, and say in `reasons` how much is
   fill. The label's error costs the zip's directory only, where the raw's reads every PNG header.
3. One raw and one label per slide keeps the fill low: slides differ much in grain size (the canvas is
   [135, 125] for `urtica_edf` and [608, 621] for `Corylus_avellana_40x_11_steps_merged_reference`), and one
   canvas for all 80 folders, [608, 621], would be 96% fill.

## Known limits

- The crop's size is taken from its name and manifest row, not from the PNG, which this snippet never reads. A
  PNG of another size would be centred differently by the raw's snippet; none of the 20 decoded was.
- The checks run when a plane is read, not at open; a slide whose tables disagree raises there.
- Only the crop's own grain is drawn. A neighbouring grain that reaches into the crop is not, although it has
  a mask and a crop of its own; a plane is not a full segmentation of what the crop shows. The masks are machine
  made (SAM), filtered by the authors.
- The fill of a canvas, as for the raw: 0 around the crop is not "no grain", it is no picture.
- The zip's directory is large (1,530,377 entries, about 292 MB from zenodo.org once per job when the cache
  does not hold it; about 1.4 GB of memory while open). zenodo.org answered most requests with 429 during the
  tests and served 3 to 6 a minute.
- `ground_truth/*.geojson` against `ground_truth_crops/` (QuPath polygons, the same kind of crop window) is not
  read: other files and another encoding. The folder names `pollen_grain_crops` and `filtered_detections` and
  the dataset and column names are this release's and fixed in the snippet.
- A stored (not deflated) HDF5 member, several zips, and every error were exercised on synthetic zips only.

## Example

`examples/zenodo-20690944-pollen-ai-atlas.yaml`: the Pinus slide, 42 crops, raw `zcyx (42, 3, 354, 332)` by
`jpeg-png-zip-sizes-glob-i565`, label `zyx (42, 354, 332)`.

What was tested:

- `harness smoke` of the example from zenodo.org: ok, the two shapes above, no warning; 2,097,152 bytes fetched
  in a workspace that already held the zip's directory and the slide's tables (292,339,335 bytes for the
  directory, 462,426 + 9,460 uncompressed for the tables, fetched before it). `harness crop --n 4`:
  4 crops, none rejected as unlabelled, no warning, 294,436,487 bytes fetched (the directory and the four
  planes); `harness verify` passes its checks of the PNGs and boxes and reports only `crop.json has no
  licence` (the issue's record block carries none); in `harness preview` the label's outline follows the grain.
- All planes of Pinus (42), Picea (71), `cedrus_2_edf` (308) and the Mediterranean Plantago slide (552), and
  406 evenly spaced planes of the Hungarian Iva slide (21,507), read through the snippet on the real zip's
  directory equal a placement computed without it (each nonzero mask pixel moved to its slide pixel, then to
  the crop and the canvas). Every mask lies wholly inside its crop.
- The errors on the real zip: no params lists `1511390 crops in 80 folders`; the Pinus glob without canvas
  names `[354, 332], of which 40% would be fill`; `.../swedish/*` names the manifest it matched; a
  `ground_truth_crops` glob is refused as not a crop. Opening all 1,511,390 crops takes about 6 s once the directory is
  loaded and no byte beyond it.
- Synthetic zips over the harness's range server (not part of the PR, which may add the snippet only): the
  label against masks drawn on a known slide with grains at its edges, and against the rows and columns the
  raw's snippet fills; deflated and stored members; regions; a `topleft` swapped in the HDF5 alone and in both
  tables, tables rolled by one grain, a missing manifest row, a window that misses its box, missing members,
  datasets and columns, each raising as described.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
