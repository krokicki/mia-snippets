# jpeg-amfinder-zip-tiles-krokicki-414

Reads **one JPEG image per array**, and reads **one of the tile tables AMFinder keeps for that image** as a
label array on the image's pixel grid.

[AMFinder](https://github.com/SchornacklabSLCU/amfinder) (`amf`, `amfbrowser`) cuts an image `X.jpg` into
square tiles and stores what was annotated in `X.zip` beside it:

```
X.jpg
X.zip
├── settings.json          {"tile_edge": 126}: the edge of a tile in pixels of X.jpg
├── col.tsv                row, col, Y, N, X      one class per tile (CNN1: colonisation)
├── myc.tsv                row, col, A, V, H, I   several per tile (CNN2: fungal structures); not in every zip
├── annotations/*.caml     amfbrowser's own copy of the same annotations (not read)
└── predictions/*.tsv      a model's probabilities per tile (not read)
```

`jpeg-tile-class-csv-i290` reads a tile class table too, but only a `.csv` beside its image in one folder or
zip, with the tile size as a param, and it refuses a table whose lines set several classes. Here the table is a
member of another file than the image, the tile size is in that file, and it differs from image to image.

- **URLs.** An image array takes one url, the JPEG, a plain URL ending `.jpg` or `.jpeg`. A label array takes
  two: that JPEG and a table of its zip, `<image url without its extension>.zip::<member>.tsv`. A zip that is
  not the image's own raises. No globs: images differ in size, so each is its own array.
- **Image** (one url, no params). An 8-bit JPEG, baseline or progressive, decoded by libjpeg (`imagecodecs`):
  a colour file is `cyx` (c = R, G, B), a grey file `yx`; `uint8`. The shape is read from the frame header at
  open; a file that decodes to another shape raises at `read`. EXIF orientation is not applied.
- **Tile labels** (two urls, and exactly one of `classes` and `column`). `yx`, `uint8`, the image's height and
  width.
  - **Tile edge.** `tile_edge` of the zip's `settings.json`, a whole number of pixels. Nothing in a binding
    sets it. One zip of the example's record holds a Python dict's repr there (`{'tile_edge': 40}`), which is
    not JSON; it is read too.
  - **Geometry.** Tile (row, col) is the pixels of rows `[row * edge, (row + 1) * edge)` and columns
    `[col * edge, (col + 1) * edge)` of the image as libjpeg decodes it: tiles are counted from the top left
    corner, `row` down and `col` to the right, without gaps or overlap. The strip right of and below the last
    whole tile belongs to no tile.
  - **The table** is tab-separated text (UTF-8) whose first line names `row`, `col` and the class columns.
    Every other line is one tile: `row` and `col` are whole numbers from 0, a class cell is 0 or 1.
  - **`classes`**: every class column of the table, in class id order. A tile's pixels hold the 1-based
    position in `classes` of the column that is 1 in its line. For a table with one class per tile (`col.tsv`).
    A line with several classes set raises, naming the line.
  - **`column`**: one class column. A tile's pixels are 1 where that column is 1. For a table whose tiles may
    have several classes (`myc.tsv`: one array per structure).
  - **0 means nothing is recorded**: a tile without a line, a line with no class set (or, with `column`, with
    that column 0), and the strip beyond the last whole tile. With `classes`, a class such as background (`X`)
    has its own nonzero id.
  - Checked at open, on the whole table: the header; every line has the header's number of fields; `row` and
    `col` are whole and the tile lies inside the image (a table or `tile_edge` of another image fails here);
    no tile has two lines; the cells read are 0 or 1 (a `predictions/` table holds probabilities and raises).
- **Access.** An image is `plane`: any region costs fetching the file (`io.fetch`) and decoding it whole, 3
  bytes a pixel. The last decoded image is kept, one for all arrays of the snippet, so the three `c` planes of
  an image decode it once and a binding with many images holds one of them in memory. A label region is made
  from the table's tile grid: nothing is fetched or decoded after open, and only the region asked for is
  built. It still reports `plane`, like its image, so that the harness searches the whole label for annotated
  tiles and can place a crop on one; with `chunk` it tests only the box it drew, which for a structure on a
  fraction of a percent of the tiles (hyphopodia) is nearly always empty.
- **Open.** The frame header is read by range from the image's first bytes (64 KiB at a time until it is
  found; about 1 MiB of network per image, the piece `io` reads). A label also reads the zip's directory and
  fetches two members, the table and `settings.json`. Opening the example's 69 raws and 289 labels took 93 MB
  and 14 minutes, most of it waiting on Zenodo's rate limit.
- **Voxel size.** `None`: neither the JPEG nor the zip gives a pixel size.

## Choosing the params

Nothing has to be known about the file beforehand: open the label without params (or with a wrong name) and
the error lists the table's class columns and says whether its lines set one class each or several, e.g.

```
ValueError: a tile label takes exactly one of params.classes and params.column, got classes None, column None.
….zip::myc.tsv has the class columns ['A', 'V', 'H', 'I']; 124 of its 219 lines set several of them, so a
tile has no single class id: give params.column, one of ['A', 'V', 'H', 'I'], for the mask of that column
```

A member that is not in the zip raises with the zip's `.tsv` members. `harness list <zip url>` shows them as
well.

- One class per line (`col.tsv`): `classes` with all the class columns. Their order is the binding's choice of
  ids; the header's order (`[Y, N, X]`) is the obvious one.
- Several per line (`myc.tsv`): one label array per `column`, each `segmentation_type: binary`.

What the letters mean is AMFinder's, not the file's: in `col.tsv` Y = colonised root, N = non-colonised root,
X = background (no root); in `myc.tsv` A = arbuscules, V = vesicles, H = hyphopodia, I = intraradical hyphae.
`myc.tsv` has lines only for tiles that `col.tsv` marks Y, and only where at least one structure was seen.

## Known limits

- One image per array: no z stack, no globs. A dataset is one binding entry per image and per table column.
- The image is a plain URL, not a zip member, and its zip is `<same name>.zip` beside it.
- JPEG only (AMFinder also takes TIFF). No 12-bit or CMYK JPEG.
- The tile edge comes from `settings.json` only; a zip without it, or without `tile_edge` in it, raises.
- Square tiles from the top left corner. The column names `row` and `col` are fixed.
- `column` does not tell "this structure is absent" (a line with the column 0) from "nothing annotated" (no
  line): both are 0.
- `annotations/*.caml` and `predictions/*.tsv` are not read.
- At most 255 classes (`uint8` ids).
- A raw read decodes the whole image into memory (3 bytes a pixel: 1.1 GB for the largest image of the
  example, 18208 x 20004), and the harness keeps the plane it read last while the next is decoded.

## Example

`examples/zenodo-5118948-amfinder-mycorrhiza-roots.yaml`: the AMFinder training set on Zenodo, ink-stained
*Nicotiana benthamiana* roots colonised by *Rhizophagus irregularis*. 69 images (the record's 87 without 18
byte-identical copies), each bound as one raw (`cyx`, 3 to 364 megapixels), one semantic label of the three
colonisation classes and, for the 55 images with a `myc.tsv`, four binary labels, one per fungal structure.
Tiles are 126, 256 or 40 pixels depending on the image.
