# tiff-swc-blocks-nested-zip-canvas-glob-i1538

Many small 3D blocks, each a multi-page grey TIFF with the SWC trace made in it, where the blocks are members of
a zip that is itself a member of another zip. One array holds the blocks of one inner zip (or of several): the
images, or their traces drawn as a label on the same layout. Written for Zenodo 10992710 (HiNeuron):

```
HiNeuron-Specimen5.zip                      outer zip (10 of them, 0.2-4.5 GB)
  HiNeuron-Specimen5/Neuron1.zip            inner zip, deflated in the outer one (39 in all, 31 MB-1.9 GB)
    Neuron1/Level1/image/124.tif            block: 61 pages x 61 rows x 146 columns, uint16, LZW
    Neuron1/Level1/image_isotropic/124.tif  the same block resampled along z: 191 pages
    Neuron1/Level1/swc/124.swc              its trace
    Neuron1/Level1/direction_level1.txt, Level1_id.txt     not read
```

## urls and params

- **urls**: each is one inner zip, `<outer zip url>::<inner zip member>`. Several urls, or a glob over the outer
  zip's members (`...Specimen5.zip::HiNeuron-Specimen5/Neuron*.zip`, resolved by `io.expand`), put the blocks of
  several inner zips into one array, zips in the order of their urls with numbers compared as numbers. A plain
  zip url works too. A third `::` part is refused with the url and `glob` to write instead. `harness list
  <outer zip url>` gives the inner zips.
- **glob** (always needed): an fnmatch pattern over the member names of each zip (`*` also crosses `/`). Every
  match is one block's file. All matches are TIFFs (`*/image/*.tif`, `*/image_isotropic/*.tif`) for an array of
  images, or all are SWC files (`*/swc/*.swc`) for an array of traces. No other tool lists a nested zip, so the
  snippet does: without `glob`, or with one that matches nothing in a zip, the error lists that zip's folders as
  patterns with their numbers of files (`'Neuron1/Level1/image/*.tif' (18 files)`, ...). Choose from that list.
- **grid** (traces only, default `image`): the folder beside the SWC folder whose TIFFs give the label its
  pages, rows and columns. `image` pairs the label with the raw of `*/image/*.tif`; `image_isotropic` pairs it
  with the raw of `*/image_isotropic/*.tif`. A folder that holds no TIFF of an SWC's name is refused with the
  folders that are there.

## Layout

A block is `<folder>/<kind>/<id>.<ext>`: the files of one `<folder>` and `<id>` in the kind folders beside each
other (`image`, `image_isotropic`, `swc`). The blocks follow each other along z, ordered by zip, `<folder>` and
`<id>` with numbers compared as numbers (`9` before `15`, `Level1` before `Level2`), each with its own pages, on
a canvas as high and as wide as the largest block. A block's voxel (page, row, column) is array voxel (start +
page, row, column); the array is 0 beyond a block's rows and columns. The order does not depend on the kind
folder, so a raw and a label whose globs differ in the kind folder and extension only hold the same blocks in
the same places. Neuron1.zip of Specimen5: 19 blocks, `image` (1505, 153, 146), `image_isotropic` (4711, 153,
146).

To keep it so, a TIFF beside a `swc` folder that has no `<id>.swc` for it is refused at open, and so is an SWC
without its TIFF: a block without its trace would be a raw whose label says "nothing here". Planes at a border
between two blocks are neighbours in the array and not in the tissue.

Axes are zyx: the pages are z (the isotropic copy has pages x 1 um / 0.32 um of them). `voxel_size_nm` is None:
no file states a voxel size (the isotropic TIFFs carry 72 dpi print tags). The paper gives 0.35 x 0.35 x 1 um
for specimens 1-3 and 0.32 x 0.32 x 1 um for 4-7.

## Cost

An inner zip that is deflated in its outer zip cannot be read by range and is staged whole with `io.fetch` when
the array opens (once a job: the arrays of one zip share it); `access` is then `file`. Opening also inflates
every TIFF that gives a block its grid, to walk its page directories (pages, rows, columns, type; no pixel is
decoded), and for a label parses every SWC. A read inflates the TIFFs of the blocks it touches and decodes the
pages asked for. A zip that can be read by range (a stored inner zip, a plain zip url) is, with `access: plane`,
but opening still reads every chosen TIFF. One array per inner zip keeps an open at 31 MB to 1.9 GB.

## The traces

Lines `id type x y z radius parent`, parent -1 at a root. The type column holds arbitrary numbers (216554352, 0,
3, ...) and the radius 0, 0.5 or 1; neither is read. What the coordinates mean was measured on the 76 blocks
(6,621 nodes) of four inner zips: Specimen5 Neuron1 and Neuron3, Specimen6 Neuron7 (0.32 um) and Specimen2
Neuron1 (0.35 um).

- **x, y, z are column, row, page of `image/<id>.tif`, unmirrored.** Of the 144 combinations of grid (image,
  isotropic, isotropic with z scaled by the page ratio), axis order and mirror, the raw under the traces is
  brightest for this one and for the same nodes scaled onto the isotropic copy: 344 and 350 times the block's
  median on Specimen5 Neuron1, against 55 for the next (z mirrored). z is in pages of `image/`, not of the
  isotropic copy: 124.swc has z 29-31 in a block of 61 pages.
- **Counted from 0, whole numbers at voxel centres: voxel = floor(coordinate + 0.5).** The raw sampled along the
  traces and shifted along one axis is brightest at a shift of 0 to -0.25 voxels in x and y and at 0 in z, in
  all four zips; whole numbers at voxel corners would put that at -0.5 and counting from 1 at -1. The raw under
  floor(c + 0.5) is brighter than under floor(c) in all four (0.69 / 0.63, 0.68 / 0.64, 1.32 / 0.95, 0.91 / 0.79
  of the block's 99.9th percentile), and lower still under floor(c) - 1 (0.17, 0.21, 0.18, 0.53). Of the z
  values 17 to 39 % are whole numbers, the page a node was set on.
- **No offset to the block's origin.** The block is cut around its trace: coordinates run from 0.0 to n (the
  number of columns, rows or pages), no `#` line is in any file, and in Specimen5 Neuron1 the three numbers
  after the id on each `direction_level<L>.txt` line are a node of that block's SWC (19 of 19 blocks).
- **A trace is cut at the box of its block, 0 to n.** No node of the four zips lies outside that box. A node
  outside it is refused at open, with its line, its coordinates and the box: it was not made in this block.
  Inside the box, the half voxel between n - 0.5 and n is past the centre of the last voxel, so a cut end there
  (12 of the 6,621 nodes, e.g. x = 120.0 in a block of 120 columns) names voxel n, which the TIFF does not have.
  It is not drawn and never moved onto the grid; the line to it is drawn as far as the grid goes.
- **Drawing.** Each node marks its voxel, and the straight line to its parent marks every voxel it passes,
  connected face to face. The value is the number of the node's tree in the file: 1 for the first root's tree,
  2 for the next (uint8, at most 255). 75 of the 76 files are one tree; Specimen2 Neuron1 `182.swc` has a second
  root, a single node. A voxel on two trees keeps the lower number. A trace is a centre line one voxel wide:
  most planes of a block hold none of it. A number says which tree of its block a voxel is on, and block by
  block the numbers start at 1 again.
- **`grid: image_isotropic`.** The copy has the rows and columns of the block and ceil(pages x 1 um / pixel size)
  pages (61 -> 191, 120 -> 343). Fitting each page of the copy to the block interpolated along z gives page j of
  the copy at z = (j + 0.5) x n / m - 0.5 of the block (n, m the two page counts): a fitted slope of n / m and
  an offset of -0.31 to -0.33 on 12 blocks of two specimens, and a lower error there than the corner-aligned and
  origin-aligned maps. So a node
  is drawn at page floor((z + 0.5) x m / n) of the copy, with its row and column unchanged, and lines are drawn
  between the moved nodes. The raw under the label is as bright on this grid as on the block's (0.66 / 0.63 of
  the 99.9th percentile on Specimen5 Neuron1). A copy whose rows or columns differ from its block's is refused.

## Checked

On the four zips above, through `open_array`: every block of the image and isotropic arrays equals
`zipfile` + `tifffile`'s read of its member and is 0 beyond it; region reads (single planes, stepped slices
across blocks) equal the same region of the whole array, raw and label; the voxel of every node inside its grid
is marked, on both grids; a two-zip array (Specimen5 Neuron1 + Neuron3, also as a url glob) lays Neuron1's blocks
before Neuron3's.

## Limits

- Grey pages of whole numbers, one size and type per block, one type per array.
- A block needs its trace and a trace its TIFF (above); `glob` narrows an array to the blocks that have both.
- The frame of the traces is measured on four of the 39 inner zips. A zip whose traces are in another frame
  would either fail at open (a node outside its block) or be dark under its label: compare the raw under the
  label (`harness describe --binding`, or a preview) before trusting a zip that was not checked.
- The trace's radius is not drawn: the files state 0, 0.5 or 1 for every node, not the width of the fibre.
