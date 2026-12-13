# tiff-json-cell-cores-zip-glob-krokicki-313

Reads a set of **single-page TIFF images**, one file per z plane, and, as its label form, the **JSON cell centre
annotations written beside them one file per image**. Written for NeuroCellCentreDB
(`<split>/<day>/<chip>/Chip03-000.tif` with `Chip03-000.json` in the same folder):

```json
{"scaling": 2, "cell_cores": [[1170, 180], [1574, 438], [482, 1140]]}
```

`cell_cores` is a list of `[x, y]` pairs, one per cell; `scaling` is one number. The label is a points table, not
a mask: it says where each cell's centre is, not which pixels the cell covers.

It differs from `tiff-json-class-points-glob-i311` in three ways: the JSON layout (that snippet reads an object
of class keys holding `{x, y}` fractions and refuses `scaling` as an unlisted class); the coordinates, which are
pixels, not fractions; and the pairing, which is by folder and name, not by bare name. NeuroCellCentreDB has
`Chip03-000.tif` in three folders.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no params

- **Array.** `zyx` for grey files, `zcyx` for colour ones (the samples of an RGB TIFF are `c` 0..2 = R, G, B);
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file and both shapes. A set of several image
  sizes is bound as one array per size: NeuroCellCentreDB has one size per folder, hence a glob per folder.
- **What is refused.** A TIFF with more than one page or series, or whose axes are not `YX`, `YXS` or `SYX`.
- **Access** is `plane`: a region costs its whole file. A stored member or a plain file is read by range; a
  deflated member is staged whole with `io.fetch`, once per dataset cache.
- **Voxel size** is `None`. The files of NeuroCellCentreDB are ImageJ TIFFs without a calibration (see Tested
  on), and a plain TIFF's resolution tags are a print size.

## Label form: `urls: [<JSON files or globs>]`, `params.images` and `params.coordinates`

- **Planes.** The images `params.images` names, in that order, each with the annotation file whose url is the
  image's with another extension: the same zip, folder and name (`.../Chip03_15dbm_20perc/Chip03-000.tif` and
  `.../Chip03_15dbm_20perc/Chip03-000.json`). Give `images` the urls of the image array exactly as its binding
  lists them, and plane k of the label is the annotation of plane k of that array. An image without an
  annotation file, or an annotation file without an image, raises at open and names up to three of each.
- **Array.** `zyx` `uint8`, each plane on the grid of its own TIFF, whose height and width are read from that
  TIFF's header (no pixel is decoded). All images must have the first one's height and width.
- **The file.** One JSON object with exactly the keys `scaling` (a number above 0) and `cell_cores` (a list of
  `[x, y]` pairs of numbers; an empty list is an image without cells). Anything else raises and says what the
  file holds, so nothing in a file is dropped unseen.
- **Placement.** x runs right and y down from the top-left corner: a pair marks pixel `(row, column) =
  (floor(y * f), floor(x * f))`, where `f` is 1 for `coordinates: pixels`, the file's `scaling` for
  `times-scaling` and `1 / scaling` for `over-scaling`. Pixel `(i, j)` covers x in `[j, j + 1)` and y in
  `[i, i + 1)`; a product within 1e-6 below a whole number is that whole number. **A point outside its image
  raises**, at open for the first file and when its plane is read for the others; the error names the file, the
  point, how many of the file's points are outside, and the extent of the file's points under each choice.
- **Values.** The pixel holding a cell centre is 1, every other pixel 0 (bind as `semantic`: one class, id 1).
  0 is "no centre here", not "background". Two centres in one pixel mark it once.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a cell centre's
  pixel (a disc, cut at the image's edge), for a consumer that needs more than one pixel per cell. The files
  state no cell size, so a disc is a drawing aid, not the cell's extent.

## Choosing params (label form only)

Every choice can be made from this snippet's own errors, which `harness smoke` shows; nothing needs
`harness describe`.

- `images`: the `urls` of the raw the label pairs with, copied. It is what makes the array a label.
- `coordinates`: `pixels`, `times-scaling` or `over-scaling`. The files do not say what `scaling` is for, so the
  binding states the choice and its reason. Bind without it and the error states what the first file offers:

  ```
  params.coordinates must be one of ['pixels', 'times-scaling', 'over-scaling'], got 'None'. It says how an
  [x, y] pair of cell_cores maps to a pixel (column, row), which the files do not state: 'pixels' takes the
  pair as written, 'times-scaling' multiplies it by the file's scaling, 'over-scaling' divides it by that. The
  first annotation file, https://zenodo.org/.../train/20190524/Chip03_15dbm_20perc/Chip03-000.json, has
  scaling 2 and 17 [x, y] pair(s), its image is 2106 wide and 1779 high (columns 0..2105, rows 0..1778). The
  pairs as pixels under each choice - 'pixels': columns 482..1574, rows 180..1140, all inside;
  'times-scaling': columns 964..3148, rows 360..2280, NOT all inside; 'over-scaling': columns 241..787, rows
  90..570, all inside
  ```

  A choice that puts points outside the image is excluded by that. Between the rest, the extent decides: cells
  lie all over an image, so the choice whose points reach across it is the one (`over-scaling` above would
  leave every cell in the top-left quarter). For NeuroCellCentreDB it is `pixels`; Tested on gives the
  evidence from the pixels.
- `radius`: leave it out unless a consumer needs discs.

## Known limits

- The label form reads every image's header to size its plane. For a deflated zip member that stages the whole
  member; in a binding that also binds the images as raw it is a cache hit.
- Shape and dtype are checked against the first file when a plane is read, not at open, so a set of mixed
  shapes opens and fails at the first file that differs.
- An annotation file must lie beside its image under the image's name. Annotations kept in another folder or
  zip are not paired.
- A pair is taken as (x, y) = (column, row), 0-based from the top-left corner. Tested on shows it for
  NeuroCellCentreDB; the snippet has no param for another order.
- `scaling` is one number per file and is applied to x and y alike. A file is parsed whole in memory.
- RGB and planar-sample TIFFs, stored zip members, plain URLs, an HTTP directory glob, `radius`,
  `times-scaling` and `over-scaling` were run on synthetic files over a local range server only; the real files
  are grey, in deflated zip members, and read with `pixels`.

## Tested on

`zenodo-7615827-neurocellcentredb` (examples/): `NeuroCellCentreDB.zip` on Zenodo, 293 TIFFs and 293 JSON files
under `sequence_independent/data_and_cell_center_annotations/<split>/<day>/<chip>/`, every member deflated, so
every file is staged whole. The binding has one raw and one label per folder, because the image size differs
between folders. Every plane of all 16 arrays was read through the snippet, with no error.

- **Images.** All 293 TIFFs are single-page uint8 `YX`, values 0..255 in every folder, one size per folder:

  | raw | folder | planes | height x width | points | per image |
  |---|---|---|---|---|---|
  | 0 | `train/20190420/Images_Part_1_Adhesion` | 160 | 1864 x 2331 | 8,624 | 48..63 |
  | 1 | `train/20190420/Images_Part_3_DcAMP` | 18 | 1864 x 2331 | 2,049 | 79..129 |
  | 2 | `train/20190524/Chip03_15dbm_20perc` | 13 | 1779 x 2106 | 277 | 17..27 |
  | 3 | `val/20190515/Chip02_18dbm_20perc_links_t1` | 21 | 1704 x 2042 | 750 | 26..40 |
  | 4 | `val/20190515/Chip03_15dbm_20perc_links_t1` | 20 | 1639 x 1964 | 1,338 | 58..77 |
  | 5 | `test/20190511/Chip02_15dbm_30perc_links` | 18 | 1487 x 1352 | 190 | 8..13 |
  | 6 | `test/20190511/Chip03_18dbm_30perc_links` | 21 | 1524 x 1354 | 547 | 25..28 |
  | 7 | `test/20190511/Chip04_Referenz` | 22 | 1582 x 1356 | 418 | 16..21 |

  The TIFF tags were looked at on 84 of the files, some from every folder: ImageJ 1.52n or 1.52o, not
  compressed, and no resolution tags or calibration, hence no voxel size.
- **Annotations.** All 293 JSON files are an object with the two keys, `scaling` 2 in every one, and 8 to 129
  pairs of whole, even numbers; no file is empty. They hold 14,193 points, and the label planes hold 14,193
  marked pixels: every point is inside its image and in a pixel of its own. x ranges over 14..2230 and y over
  58..1758.
- **Pairing.** 12 file names (`Chip03-000`, `Chip03-010`, ...) exist in three folders (raws 2, 4 and 6) and 9
  more in two; each is read as an image of its own folder with that folder's annotation file.
- **`coordinates: pixels`, and x before y.** The repository of the baseline code
  (github.com/EIHW/CellCenterDetection) could not be reached from the job that wrote this snippet, so the
  reading rests on the data. `times-scaling` puts 11,354 of the 14,193 points outside their images, some in every file. For the
  rest, the standard deviation of the 21 x 21 pixel window about a point (cells are textured, the chip between
  them is flat), averaged over all points that have a whole window: 20.4 at the points as written, against 9.6
  with the coordinates halved (`over-scaling`), 6.5 with x and y exchanged, 4.8 and 5.1 with x or y mirrored,
  5.2 to 6.5 with the points moved 60 px up, down, left or right, and 9.5 at random positions. The points as
  written have the highest value in each of the 8 folders (16.7 to 33.7). Drawn on the crops, the points sit on the dark centres of the cells. The
  even coordinates with `scaling` 2 fit positions marked on a half-size view and doubled when written.
- **Harness.** `smoke` ok on the 8 raws and 8 labels (warnings only: the record gives the label no dtype).
  `crop --n 4` made 4 crops, two of them placed on an annotation, with their points in
  `labels/unknown-cell-points.png`, and `preview` drew them. Reading all 586 files costs about the zip's
  542 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
