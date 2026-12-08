# png-zip-xy-class-points-krokicki-85

Reads RGB or RGBA PNG tiles from one zip, one tile per z plane, and the keypoint text files that belong to them,
marked on the tiles' grid as class ids. Written for EndoNuke (`https://ispras.ru/conf/endonuke/data.zip`): 1,780
tiles of immunohistochemistry slides and, for each, one or seven annotators' nuclei as `x y class` lines.

## What it reads

```
data.zip
  data/dataset/images/<n>.png                               the tiles: 8 bit RGBA, 200x200 or 400x400 pixels
  data/dataset/labels/bulk/<annotator>/<n>.txt              one annotator's points for tile <n>
  data/dataset/labels/agreement/<subset>/<annotator>/<n>.txt   seven annotators' points for the same tile
```

- **The url** is the zip: a plain URL read by range, or `<outer zip>::<inner zip member>`. Exactly one url; it
  takes no glob url. The files inside the zip are chosen by the params.
- **A tile image** is an 8 or 16 bit PNG with colour type RGB or RGB with alpha. The array is `zcyx`, c being
  red, green, blue as stored. The alpha sample is dropped (see Limits). Any other PNG kind raises at open.
- **A points file** is headerless text, one line per point: `x y class`, three whole numbers separated by spaces
  (`35 43 2`). x is the pixel column and y the pixel row of the tile, counted from 0; class is a class id from 0.
  Blank lines are passed over; any other line raises at open, with the file and the line.
- **A points file belongs to the image of the same file name**, without folders and extension:
  `labels/bulk/ptg1/1033.txt` to `images/1033.png`.
- **The label** (`params.points`) is `zyx` uint8 on the planes of the raw: 0 where there is no point and
  **class id + 1** at a point's pixel `[y, x]`, so class 0 is 1 and is not lost in the background. With
  `classes: [stroma, epithelium, other]` the values are 1 stroma, 2 epithelium, 3 other. Bind it as
  `segmentation_type: semantic`.

`open_array` reads the zip's directory, the PNG header (IHDR) of every tile that `images` and `tiles` choose and,
for a label, its points files. `read` inflates and decodes the tile of each plane it is asked for (`access` is
`plane`); a label plane is painted from the points held in memory.

## Which tiles an array holds

An annotator's folder covers only some of the tiles (`bulk/ptg1` has 90 of 1,780), and the tiles are of two sizes.
An array has one shape and nothing is padded, so:

1. `images` matches the tile images.
2. `tiles` keeps the images whose name a file under that pattern has. It is a pattern over the points files, and
   only their names are used. Without it every image is kept.
3. `size` keeps the tiles of one height and width.

The planes are the tiles that are left, in the order of their member names sorted as strings (`1033.png` before
`108.png`). **A label takes its raw's `images`, `tiles`, `size` and `count`** and adds `points`, `classes` and
perhaps `radius`, so both hold the same tiles in the same order. `points` then names the files that are read,
exactly one per tile.

## Params and how each is chosen

None needs `harness describe`: every one is chosen from `harness list <zip url>` or from the error this snippet
raises at open (`harness smoke` shows it).

| param | chosen from |
|---|---|
| `images` | The folder of the tile images in the zip's listing, e.g. `data/dataset/images/*.png`. Without it, or when it matches nothing, the error lists the zip's folders with the number of files of each extension. It must match one folder: two images of one name raise (`images*/` would also match `images_context/`). |
| `tiles` | The folder or folders of the points files whose tiles are wanted, e.g. `data/dataset/labels/bulk/*/*.txt` (the tiles any annotator did), `.../bulk/ptg1/*.txt` (one annotator's), `data/dataset/labels/agreement/*/*/*.txt`. A file it matches that has no image raises. |
| `size` | `[height, width]`. Leave it out first: when the tiles chosen by name are of several sizes, the error lists each size, the number of tiles of it and the first, e.g. `1566 of 200x200 (size: [200, 200], ...); 174 of 400x400 (size: [400, 400], ...)`. One binding entry per size. |
| `count` | The number of planes smoke reports for the array, stated so that a changed zip is noticed. |
| `points` | Label only, and what makes the array a label: the pattern of the points files to read. Every tile of the array needs exactly one. A tile without one raises (the tiles must then be chosen with `tiles`, in the raw too); a tile with several raises and lists the folders the pattern matches (narrow it to one annotator, e.g. `data/dataset/labels/agreement/*/ptg1/*.txt`). |
| `classes` | Needed with `points`: the class names in id order. The files hold ids only, so the names come from the dataset's description (EndoNuke's project page: 0 stroma, 1 epithelium, 2 other). A list shorter than the ids in the files raises and states every id with its number of points. |
| `radius` | Optional, label only; 0 by default: a point marks its one pixel. With `radius: r` every pixel within r pixels of it is marked, a pixel in reach of several points taking the nearest (the earlier line of two equally near). It is a mark size the binding chooses, not the size of a nucleus: the files state positions only. |

One tile with several annotators (EndoNuke's agreement subsets) is one raw and one label per annotator, all with
the raw's `tiles`:

```yaml
raw:
  - snippet: png-zip-xy-class-points-krokicki-85
    urls: ["https://ispras.ru/conf/endonuke/data.zip"]
    params: {images: "data/dataset/images/*.png", tiles: "data/dataset/labels/agreement/*/*/*.txt", count: 40}
labels:
  - snippet: png-zip-xy-class-points-krokicki-85
    urls: ["https://ispras.ru/conf/endonuke/data.zip"]
    params: {images: "data/dataset/images/*.png", tiles: "data/dataset/labels/agreement/*/*/*.txt", count: 40,
             points: "data/dataset/labels/agreement/*/ptg1/*.txt", classes: [stroma, epithelium, other]}
    pairs_with: 0
    # ... and the same with .../stud2/*.txt and so on, each under its own label_key
```

## What was checked on EndoNuke

All 1,780 tiles and all 2,020 points files were extracted separately and compared with what the snippet returns.

- Every plane of the two arrays of the example binding and of their labels equals the separately decoded file
  (1,566 tiles of 200x200 and 174 of 400x400; 210,222 marked pixels: 170,833 stroma, 37,688 epithelium, 1,701
  other). The same for the 40 agreement tiles with each of the seven annotators' files.
- All tiles are 8 bit RGBA, not interlaced. Their size is what `metadata/<n>.json` says (`size`), and a slide has
  one size; the snippet reads the size from the PNG header and does not read the metadata.
- All 245,120 lines are three whole numbers; no file is empty; classes are 0, 1, 2. x runs 0 to 199 (399) and so
  does y, so the points are 0-based pixels of the tile and none lies outside it.
- x is the column and y the row: the tiles are darkest at the points read this way (grey value 1.50 standard
  deviations below the tile's mean, averaged over all files) and not with x and y swapped (0.06) or either axis
  mirrored (0.05, 0.04). Nuclei are the dark objects of these stains.
- 260 lines repeat the pixel of an earlier line of their file, always with the same class (197 of them in the
  bulk subset). One pixel holds one value, so a label has that many marked pixels fewer than its files have lines.
- Every tile of the bulk subset has exactly one points file (1,740 tiles over seven annotator folders); each of
  the 40 agreement tiles has seven and is in no bulk folder.

## Limits

- **Alpha is dropped.** In EndoNuke 1,773 tiles are fully opaque. Seven (741 to 744, 941 to 943) reach past the
  lower edge of their slide: the rows below it (124 to 199, or 188 to 199) have alpha 0 and red, green, blue 0.
  The array holds those zeros; no point lies there.
- **Voxel size is `None`.** The PNGs carry no pixel size and the snippet reads none from elsewhere. The project
  page says a tile covers 100x100 um, which would be 500 nm per pixel for the 200 pixel tiles and 250 nm for the
  400 pixel ones; that statement is not in the files.
- A label says where a point is, not what a nucleus covers: a plane is nearly all 0. Which annotator made a
  tile's file is in the file's folder and not in the array; bind one annotator's folder to keep them apart.
- One zip per array. The zip is read by range: its directory, the points files (they lie together at its end,
  about 3 MB with the directory) and the 1 MiB blocks that hold the chosen tiles. A smoke of the example binding
  fetches 225 MB in half a minute; the 2 GB of `images_context/` are not touched. A job that fetches every
  binding url whole (`harness fetch`) takes the whole zip, 2.19 GB.
- All tiles of one array must have one bit depth. Grey and palette PNGs, and points with fractions, are not read.
