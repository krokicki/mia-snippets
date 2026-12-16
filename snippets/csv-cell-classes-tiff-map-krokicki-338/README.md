# csv-cell-classes-tiff-map-krokicki-338

Reads a **per-cell CSV table** (one row per segmented cell: its id, its class, its centroid, usually followed by
mean marker intensities) and returns the classes **painted on the cells of the instance map** the ids are
from: a `yx` array with the map's shape in which every pixel of a cell holds the class id of that cell.

It does not read the image, and it does not present the instance map itself; bind those with TIFF snippets
(`tiff-zip-channel-files-krokicki-104` and `tiff-zip-member-krokicki-17` in the example).

## URLs

Always **two**, in either order: the CSV table and the single-page TIFF instance map of the same image. Each is
a plain URL or a zip member `<zip url>::<member>`. They are told apart by their first bytes (TIFF magic;
anything else must be the table), never by name. No globs.

A member that cannot be read by range (a deflated one) is staged whole with `io.fetch`; `io` keeps it, so the
map costs nothing more when the same binding also binds it as an instance label, and a table shared by many
images is fetched once.

## The two files

- **Instance map.** One series of one page with axes `YX`, an integer dtype or a float dtype that holds whole
  numbers (deepcell maps saved as float32). Pixel value = the id of the cell the pixel belongs to, 0 = no cell.
  A value that is not whole, not finite or negative raises at the read that meets it.
- **Table.** Text with a header line, comma-separated, UTF-8 (a BOM is dropped), `\n` or `\r\n`. Fields may be
  quoted (the CODEX table quotes its names) but a quoted field must not hold a line break. Blank lines are
  skipped; a row whose number of fields is not the header's raises, naming the line. Four columns are used and
  every other column is ignored:

  | column | param | default | holds |
  |---|---|---|---|
  | cell id | `id_column` | `cellLabel` | the cell's value in the map, a whole number from 1 |
  | class | `class_column` | none, must be set | the cell's class as text |
  | centroid x | `x_column` | `X_cent` | along the width, in map pixels **counted from 1** |
  | centroid y | `y_column` | `Y_cent` | down the height, in map pixels counted from 1 |

## The array

`yx`, the map's shape. For a pixel whose map value is `k`:

```
label[y, x] = classes[ class of the row whose id is k ]     if the table has such a row
            = 0                                             otherwise (k == 0, or a cell without a row)
```

So the cell outlines are the map's, and the table only says which class each cell is. Nothing is drawn at the
centroids. `dtype` is `uint8` when every id of `classes` is below 256, else `uint16`, else `uint32`. Bind it
with `segmentation_type: semantic`.

**Cells without a row are 0.** The tables this was written for leave out some segmented cells (0.05% to 7.3%
of a map's cells in the five maps checked), so background and "cell with no class" are the same value; the instance map tells them apart.
A row whose id the map does not hold marks nothing and is not looked for (that would mean reading the whole
map); none of the tested tables has one.

## Params, and how each is chosen

No param needs another tool: leave it out or get it wrong and the error of `harness smoke` lists the choices.

- **`class_column`** (must be set). Without it, or with a name the header lacks, open raises with the header's
  columns.
- **`classes`** (must be set): `{class: id}`, e.g. `{B: 1, CD4 T: 2, Tumor: 14}`. Without it, or when a row
  holds a class it does not list, open raises with every value of the column in the rows read and its row
  count. Ids are whole numbers from 0; **0 leaves that class unmarked**. Classes that the rows do not use may
  be listed, so all images of a dataset can take one mapping. Class text is compared exactly, after dropping
  surrounding spaces (`Treg` and `TReg` are two classes; give both the same id if they are one).
- **`rows`** (optional): `{column: value}`, for a table that holds the cells of several images: only rows whose
  cell in that column is the value are read. Values are compared as text, so `7` and `'7'` are the same and
  `7.0` is not. A value no row has raises with the column's values and their row counts. When it is needed and
  missing, the cell ids repeat and open raises saying so, with the header's columns.
- **`id_column`, `x_column`, `y_column`** (optional, defaults above): a name the header lacks raises with the
  header's columns.

## What is checked

At open (the table is parsed whole there, so a wrong param fails before any read; the map's header only):

- every class of the rows read is in `classes`;
- cell ids are whole numbers from 1 and no two rows read share one;
- every centroid lies in the map (`1 <= x <= width`, `1 <= y <= height`), which catches a table of an image
  of another size, swapped columns on a non-square map, and most tables counted from 0.

At each read: the rows whose centroid pixel (`round(y) - 1`, `round(x) - 1`) is in the region read are looked
up in the map. When there are at least 20 and fewer than half of them have their own id at that pixel, the
read raises: the rows are another image's. On the five tested images 99.97% or more of the rows do (a cell bent around
its centroid does not), against under 1% with x and y swapped.

## Reading

`access` is `file`. A map stored uncompressed in one run of bytes (all tested ones) is read row-wise: a read
takes the rows it spans and nothing else, by range when the member is stored, from the staged file when it is
deflated. A compressed, tiled or scattered page is decoded whole at the first read and kept. The table is
parsed once, at open, and only the selected rows' four columns are kept.

## Voxel size

Always `None`: the table states none and the map's header is not consulted (the tested maps carry no
calibration).

## Known limits

- *Centroids counted from 1 only.* The tested tables are MATLAB `regionprops` output rounded to whole pixels
  (x reaches the width, never 0). A table counted from 0 is read one pixel off for the pairing test, which
  cells several pixels across still pass; it raises only if a centroid is 0. The painted classes do not depend
  on the centroids.
- *The pairing test needs centroids in the region.* A read holding fewer than 20 of them is not judged, and a
  table of another image whose cells happen to have the same ids at the same places would pass.
- *The whole table is parsed at open*, also when `rows` keeps a small part: about 5 to 10 s for the 1.1 GB
  table of the example (1.67 million rows), once per array that names it, after one fetch of its 479 MB.
- One class column; no way to combine columns or to map numbers by range. A numeric class column works with
  its values as text (`{'1': 1}`).
- Separators other than a comma, a table without a header, and quoted fields with line breaks are refused or
  fail the field count.
- One image per array: a dataset of many images needs one binding entry per image, each naming its map.

## Example

`examples/zenodo-10067010-maps-chl-multiplexed.yaml`: 39 fields of view of classical Hodgkin lymphoma, 32 + 6
MIBI and one CODEX, each with its channel TIFFs, its deepcell instance map and, through this snippet, its cell
types. Three table layouts are covered: `cHL_2_MIBI` (one table per image, default columns), `cHL_CODEX`
(quoted header, `cellType`) and `cHL_1_MIBI` (one 1.1 GB table for 32 images, `rows: {identifier: N}`,
`centroidX`/`centroidY`). All members are deflated.

Checked on these files (cHL2 images 1 and 3, cHL1 images 1 and 7, CODEX): the array equals an independent
recolouring of the map (`csv.DictReader` and a lookup table) over the whole image and for strided, single-row
and single-pixel regions; in every one of them each row's id is in the map and the table's `cellSize` equals
the pixel count of that id in the map, for all rows, which is what shows that `cellLabel` is the map's id.
The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
