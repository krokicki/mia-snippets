# tiff-zstacks-canvas-glob-i918

Reads a set of **independent grey z stacks**, one multi-page TIFF per stack (pages = z, never joined across
files), that differ in depth, height and width, as one `zyx` array. The files are chosen by a glob over an HTTP
directory index. It is for a folder of 3D crops of many sizes, and for two such folders that pair file by file (a
synthetic low-resolution input and its high-resolution target under the same names): bound with the same
`shapes`, both arrays have one layout, voxel for voxel.

**This snippet adds voxels the files do not hold.** An array has one shape, so the stacks follow each other along
z, each with its own planes, on a canvas as high and as wide as the largest of them: a stack's voxels unchanged at
the canvas origin, 0 beyond its height and width. See *What the layout means*.

- **URLs.** `<dir url>/::<glob>` over an HTTP directory index (`fnmatch` syntax), which stands for every matching
  file, or plain file urls; several urls follow each other in binding order. A file named twice raises.
- **Order.** The files of a glob are sorted by name **as text** (`io.expand`), not by the numbers in the names and
  not in the order of the index page: `..._z120-170.tif`, `..._z142-165.tif`, `..._z95-160.tif`. Two folders with
  the same names therefore have the same order, which is all the pairing needs.
- **`shapes: [[depth, height, width], ...]`**, one entry per file in that order. File k is the z planes from
  `start = shapes[0][0] + ... + shapes[k-1][0]`, `shapes[k][0]` of them; its voxel (p, y, x) is array voxel
  (`start + p`, y, x). The array is (sum of the depths, largest height, largest width); no plane is fill only.
  - **A file that is not its entry raises** when it is read (the first file at open), naming the file, its shape
    and the entry, so a list that is wrong, in another order or copied to a folder whose files differ cannot
    shift or misalign voxels unnoticed. A list of another length than the files raises at open.
  - **Several files without `shapes` raise** an error that gives the list: `24 files (...) and params.shapes is
    missing. By their headers ... the files are [13, 46, 70] to [116, 352, 248] (depth, height, width), dtype
    uint16, voxel size nm {...}. ... zyx [1135, 352, 248]. Give this array, and an array of the same names and
    shapes that pairs with it, shapes: [[36, 69, 124], [46, 133, 215], ...]`. That reads the first 1 MiB block of
    every file, so `shapes` is chosen by running smoke once without it and copying the list from the error. It
    also says which files differ from the first in dtype or voxel size; those go into another array.
  - **One file needs no params**: the array is that file at its own shape, without fill.
- **Files.** One grey stack per file.
  - An **ImageJ stack** (classic TIFF, either byte order, uncompressed, 8/16/32-bit integers or floats, a
    description with `images=N` planes along z and no channels or frames) is read as ImageJ reads its own files:
    from the first IFD, with the planes one after another from the first strip offset. Only the IFD, the
    description, the strip table and the resolutions are parsed; the `IJMetadata` tag and the IFDs of the other
    planes at the end of the file are never asked for.
  - **Any other TIFF** is opened with tifffile: one series of single-sample pages, axes `YX` (depth 1) or `ZYX`,
    or pages the file gives no axis (`QYX`, `IYX`); any compression tifffile decodes, BigTIFF included. A plane
    is then decoded whole.
  - A file with channels, time points or colour samples (`ZCYX`, `TYX`, `YXS`) or several series raises an error
    that states its axes and shape; it is not a z stack. A hyperstack at a plain url is read by
    `tiff-zip-member-timepoint`.
  - The first file decides the dtype and the voxel size; a file of another dtype or voxel size raises when it is
    read. Values are the stored ones, in native byte order.
- **Axes.** `zyx`, always.
- **Voxel size.** From an ImageJ header that names a unit of length: y and x are `unit / YResolution` and
  `unit / XResolution` (ImageJ's calibration: 1.68951 pixels per micron is 591.89 nm), and z is `spacing` when
  the description has it. A file without `spacing` states no z, and the key is left out; a file without a unit
  gives `None`.
- **Access.** `plane`. Files are read by range (`io.open`) in the harness's 1 MiB blocks: `open_array` lists the
  folder and reads the first block of the first file; a read costs the first block of each file it touches and
  the blocks its rows lie in (only the rows asked for are read). A host that serves no ranges has its files
  staged whole (`io.fetch`), and access is then `file`. The file last read stays open.

## What the layout means

- **z is not depth across files.** Within a file's planes, neighbours in z are neighbours in the sample; the last
  plane of a file and the first of the next belong to different stacks. A reader of the array as a volume must cut
  it at the running sums of the depths in `shapes`. The harness draws a plane crop on one plane, which never
  mixes files; a crop with a size along z can.
- **The fill is not data.** The 0 beyond a file's height and width is black the image does not hold. Which part
  of a plane is the file is not in the array: it is rows `0..shapes[k][1]-1` and columns `0..shapes[k][2]-1`.
  With a canvas above the crop size a crop can lie mostly or wholly in the fill; the harness's content filter
  drops a crop in which one value fills more than 95%.
- **Pairing is by `shapes`.** Two arrays given the same list over folders with the same file names hold file k at
  the same planes, rows and columns, and each checks every file it reads against the list. Nothing else ties
  them: the harness knows them as two raws.
- To have no fill at all, bind one file per array (a plain url, no params).

## Choosing params

`shapes` only, and without `harness describe`: leave it out, run `harness smoke`, and copy the list from the error
(above). Give the same list to the array that pairs with it; if that folder's files differ, its own open or read
says so, and its own list is measured the same way.

## Known limits

- The fill and the stacking along z, above.
- Measuring costs 1 MiB and two requests per file, one file after another: from
  `ftp.ebi.ac.uk` 24 files took 3 to 4 minutes and 208 files 25 to 28, the four folders measured side by side
  (about 0.25 MB/s on a connection, dropped requests asked again by `io`). It is
  done once, when the binding is written; an open with `shapes` reads one file.
- `shapes` is long: three numbers per file (2.8 kB for 208 files), in every array that takes it.
- A wrong entry is noticed only when its file is read, unless it is the first.
- The files of a glob are those the index lists when the array is opened. The length of `shapes` notices a file
  added or removed; a file replaced by another is noticed by its shape, its dtype or its validators only.
- Grey stacks only: no channels, time points, colour, pyramid levels or OME multi-file sets. No zip members.
- A file read through tifffile (not an ImageJ stack as above) is opened with all its first IFD's tags and its
  page chain, and its planes are decoded whole.
- In a file whose metadata is longer than its pixels (below) the first block is nearly all metadata, so a plane
  costs about the whole file whatever is done; reading by rows saves little there.

## Example

`examples/s-biad2266-expansion-sr-glioblastoma-2p.yaml`: BioStudies S-BIAD2266 on `ftp.ebi.ac.uk`, 464 ImageJ
stacks (uint16, big-endian, uncompressed, 0.5919 µm pixels) in four folders: `synthetic_data/train/synth_crop`
and `train/original_crop` (208 files each), `val/synth_crop` and `val/original_crop` (24 each), the same names
in `synth_crop` and `original_crop`. Each file is 1.5 to 3 MB of which 1.4 MB or more is one `IJMetadata` tag (the
source CZI's metadata as text) in front of the pixels. The binding reads each folder as one array, 9719 x 326 x 422
(train) and 1135 x 352 x 248 (val), the two folders of a split with the same `shapes`; the fifth raw, the
2-channel composite `real_data/...tif`, is read by `tiff-zip-member-timepoint`.

Tested on the data: `shapes` are the lists the snippet's error gave for each of the four folders (the first block
of all 464 files); the lists of `synth_crop` and `original_crop` are equal in both splits, and every file has
one dtype and one pixel size. Three pairs (six files: the training file
of 51x89x144, `..._zstack1.tif_z120-170.tif`, the file sorted after it, `..._zstack1.tif_z142-165.tif` of
24x117x135, and the validation file of 13x244x162) were downloaded apart and decoded with tifffile: each array
holds exactly those voxels at its file's planes from the canvas origin and only 0 beyond, input and target at the
same planes, also in a stepped, reversed region. `harness smoke` on the example binding passes (five raws, 6.5 MB
fetched), and `harness crop --n 4` over the four folders made 4 crops, each a stack's plane at the top left of
the fill (8 draws were dropped by the content filter as fill: the stacks hold 15% of the train array's voxels and
23% of the val array's). The other layouts, the errors, the region reads, the files tifffile
reads and the host without ranges were exercised on synthetic files over the harness's range server. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
