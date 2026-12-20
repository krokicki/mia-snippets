# tiff-swc-task-blocks-zip-canvas-i1228

Many small 3D blocks in a zip, each a multi-page grey TIFF with the SWC trace made in it, presented as **one**
`zyx` array per set of blocks: the images, or their traces as a binary label on the same layout. Written for
Zenodo 20501092 (12,903 blocks in five zips), where a reader of one TIFF per array would need 12,903 raw and
12,903 label arrays.

```
<id>.zip/<id>/<n>/taskinformation.txt     one JSON object a line: a block's files and its box
<id>.zip/<id>/<n>/3D/image/<k>.tif        the block: uint16, LZW, one strip a page
<id>.zip/<id>/<n>/3D/swc/<k>.swc          its trace: id type x y z radius parent
```

## urls

Zip members, each a name or a glob (`<zip url>::<glob>`, fnmatch, `*` crosses `/`). What they match decides
the array:

| the urls match | the array |
|---|---|
| only `.tif` / `.tiff` | the image blocks, in the type of the first block (uint16 here) |
| only `.swc` | the traces of those blocks, uint8: 1 on a trace, 0 elsewhere |

`<zip>::*/3D/image/*.tif` and `<zip>::*/3D/swc/*.swc` are a raw and its label for a whole zip;
`<zip>::<id>/<n>/3D/image/*.tif` and `<zip>::<id>/<n>/3D/swc/*.swc` for one folder. Several urls (several zips)
make one array. A mix of TIFFs and SWCs, or any other file, is refused with what the urls matched. There are no
params.

## Layout: from `taskinformation.txt`, not from the TIFFs

The zips deflate their members and a TIFF's page count is only known at its end, so measuring the blocks would
download the dataset (28 GB). Each `<id>/<n>` folder states them instead, in `taskinformation.txt`:

```
{"index":"3", "Imagerange":"14173*14292*14658*14934*5653*5713", "point_direction":"14262.42*14904.76*5683.88*...",
 "swcpath":"/Data/CSDataresult/230119/1/3D/swc/3.swc", "imagepath":"/Data/CSDataresult/230119/1/3D/image/3.tif", ...}
```

- A member belongs to the nearest folder above it that holds a `taskinformation.txt`, and to the lines whose
  `imagepath` (a TIFF) or `swcpath` (an SWC) ends with the member's path below that folder (`3D/image/3.tif`).
  A block has several lines (one per task); they must agree.
- `Imagerange` is `x0*x1*y0*y1*z0*z1` in voxels of the whole brain, both ends included: the block has
  `z1 - z0 + 1` pages of `y1 - y0 + 1` rows x `x1 - x0 + 1` columns (above: 61 pages of 277 x 120).
- The other file of the pair is the one the same lines name. It must be in the zip: a TIFF without its SWC, or
  an SWC without its TIFF, is refused at open, as is a member that no line names or a zip without the task file.
  The error says which file and which line.
- **Order**: by the block's TIFF name, with the numbers in it compared as numbers, so `image/2.tif` comes before
  `image/16.tif` and folder `2` before folder `10` (sorted as text they would not). The label is ordered by the
  TIFF names of its blocks too, not by its own.
- The blocks follow each other along z, each with its own pages, on a canvas as high and as wide as the largest
  block: block voxel (page, row, column) is array voxel (start + page, row, column), `start` being the pages of
  the blocks before it, and the array is 0 beyond a block's rows and columns.

Raw and label of the same blocks are therefore one layout, voxel for voxel. Opening reads the zip's directory
and one task file per folder; the raw also reads its first block (for the data type).

A read takes the files of the blocks its region touches and no others: a block's TIFF (whole, since the zip
deflates it: 0.4 to 12 MB in 230119.zip; only the pages asked for are decoded), or its SWC. `access` is `plane`: a read costs
the block file its plane lies in. A region that lies beyond a block's rows and columns reads nothing.
**A TIFF that is not what its line states raises when it is read** (another page count, another rows x columns,
another type than the first block): the layout is the task file's, and a block that does not fit it is not
placed silently.

## Traces

`id type x y z radius parent`, parent -1 at a root, `#` comments. The label is 1 at the voxel of every node and
at every voxel that the straight line from a node to its parent passes through (connected face to face), within
the block's own pages. `type` and `radius` are not used.

A trace may go on beyond the image that was cut out for it: `220726/1/3D/swc/585.swc` has 18 of its 232 nodes
outside its 155 x 150 x 150 block (x from -8.84). What lies outside the block is not drawn: a node there marks
nothing, a line is drawn where it passes through the block, and nothing is moved onto the block's faces. A file
with no node in its block (or with coordinates far from it) is refused when the block is read: it was not made
in that block.

No file states how the coordinates map to the TIFF; this is what was checked:

**x is the column, y the row, z the page, none mirrored.** The first node of each SWC is the task line's seed
point less the box's origin (`16.swc` starts 89.42 246.76 30.88 = 14262.42 - 14173, 14904.76 - 14658,
5683.88 - 5653; all 14 traces compared), so x, y, z are along `Imagerange`'s x, y, z, whose extents are the TIFF's
columns, rows and pages. Against the image, the mean raw value under the nodes, for all 6 axis orders x 8
mirrors:

| block | shape (pages, rows, columns) | block mean | x col, y row, z page | best other reading |
|---|---|---|---|---|
| 230119/1/…/16 | 61 x 277 x 120 | 52 | 157 | 67 (z mirrored) |
| 230119/1/…/2 | 101 x 101 x 101 | 68 | 1015 | 835 (z mirrored) |
| 230119/1/…/17 | 61 x 103 x 282 | 52 | 147 | 84 (x row, y page, z column) |
| 230119/3/…/10 | 120 x 149 x 153 | 61 | 331 | 76 (x row, y page, z column) |
| 230119/5/…/99 | 120 x 120 x 120 | 36 | 69 | 44 (z mirrored) |

**voxel = floor(coordinate)**: voxel i spans i to i + 1 and a whole number is a voxel corner. The image does not
settle half a voxel (the brightness under floor and under floor(c + 0.5) differs by a few percent, either way
from block to block), the task files do: a cubic block is cut so that its seed point keeps a margin of 17
voxels on both sides, and the seeds of all 298 cubes of 120 in 230119.zip lie in [17.0, 102.97] of their box,
those of 1,089 cubes of 150 in 220726.zip in [17.0, 132.98]: `[17, size - 17)`, which is `floor(seed)` kept 17
voxels from both faces. Rounding to the nearest voxel would give `[16.5, size - 17.5)`.

In the 14 traces surveyed (230119/1) every file has one root, no edge is longer than 2 voxels and no node lies
outside its block; elsewhere some do (above).

## Not stated by the files

- **Voxel size**: `None`. The TIFFs carry no calibration and the task files count voxels.
- The label is binary. An SWC's `type` column (1 and 3 occur) is not presented as classes.

## Limits

- Blocks are grey, one sample a pixel; all blocks of an array have the type of its first.
- The canvas is the largest block of the array: where blocks differ much in rows and columns (230119.zip: 61 to 309
  rows, 48 to 310 columns) most of a small block's planes is 0.
- A zip without `taskinformation.txt`, or whose lines do not name its files, is not read: use a reader that
  takes shapes from the binding (`tiff-zstacks-canvas-glob-i918`).

## Tested on

`zenodo-20501092-neuron-reconstruction-blocks`: all five zips, one raw and one label each
(`examples/zenodo-20501092-neuron-reconstruction-blocks.yaml`).
