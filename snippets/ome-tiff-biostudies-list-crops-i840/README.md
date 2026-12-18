# ome-tiff-biostudies-list-crops-i840

Reads single-object **OME-TIFF crops** (one series, one page per plane: `CZYX`, `ZCYX`, `ZYX`, `CYX` or `YX`) and
their **one-plane masks** as the rows of one tab-separated **BioStudies file list** pair them. It is for a deposit
of very many small files in folders too large to list: here 982,332 nucleus crops (3 channels x 5 z, height and
width differing per file) in `Files/raw_data/`, each with a 2D mask in `Files/segmentation_masks/`, named by
`Annotation list.tsv` (columns `Files`, the mask, and `source_image`, the crop it belongs to).

**This snippet repeats a 2D mask along z, and with several rows it adds pixels the files do not hold.** See
*What the layout means*.

- **URL.** One plain url: the list as `.tsv` (first line the column names, tab separated). No glob, no zip
  member, no folder; the `.json` form of a list is refused with a message that says so.
- **`column`** (needed). The column whose cell is the path of each row's file, below `root`: `source_image` for
  the crops, `Files` for their masks. Left out or wrong, the error lists the list's columns, each with its number
  of distinct cells and the first of them.
- **`rows`, `drop`.** `{column: pattern}` or `{column: [patterns]}`, `fnmatch`, case-sensitive, `*` also crossing
  `/`; a pattern without `*`, `?` or `[` is a whole cell. A row is kept when its cell in every column `rows` names
  matches one of that column's patterns; `drop` then leaves out the rows that match one of its patterns. The
  columns may be any of the list. The kept rows stay in the list's order, so **two arrays with the same url,
  `rows` and `drop` hold the same rows in the same order**: that is how a crop array and its masks pair. A pattern
  that matches no row raises and shows the cells.
- **Slots.** Each kept row is one slot of `depth` z planes, `depth` being the z planes of the crops (1 for a
  file without z): row k is z = `k * depth` to `k * depth + depth - 1`, plane p of its file at `k * depth + p`.
  The crops of one array share channels, depth and dtype (those of the first row's file); a file that differs
  raises when it is read, names itself and says to `drop` it. Height and width may differ:
  - **one kept row** needs no canvas: the array is that file at its own shape, e.g. `czyx` 3 x 5 x 195 x 206;
  - **several rows** need **`canvas: [height, width]`**: every slot has that height and width, pixel (y, x) of a
    file is pixel (y, x) of its slot and the rest of the slot is 0. A file larger than the canvas raises when it
    is read (the first at open) and names the canvas that would hold it; nothing is cropped.
  - **Several rows without a canvas raise** an error that names it, measured from the files: `65 rows are chosen
    (...) and params.canvas is missing ... Their masks, by their headers, are 194 to 258 high and 183 to 212 wide
    (42 different shapes): give canvas: [258, 212] ...`. That opens every chosen file (two requests each, and the
    file whole), so it is done for at most 200 rows; above that the error says so and measures nothing. Measure
    on the masks' array (2 kB a file here, against 450 kB a crop): the masks have their crops' height and width.
- **`mask_of`.** Makes the array the masks of the crops in another column: `column: Files, mask_of:
  source_image`. Each mask is one plane (`YX`, whole numbers, no channels, no z); the array is `zyx` and **the
  mask is repeated on each z plane of its crop**. The crop's header gives the number of planes and must state
  the mask's height and width, which is checked for each row when it is read (the crop's file is fetched for it,
  from the cache when the crop array read it first). A mask file with z planes of its own is bound without
  `mask_of`, like a crop. (The param is not called `on`: YAML reads a bare `on` as `true`.)
- **`count`.** The number of kept rows (slots, not planes). Open fails on another number, so a list that
  changed is noticed instead of shifting the slots.
- **`root`.** The folder the paths lie below; by default the url up to its last `/Files/`, as BioStudies writes
  its lists, else the list's own folder. Paths are percent-encoded; a cell with `..`, an empty segment or a
  scheme raises.
- **Axes.** `czyx` when the crops have a channel axis, else `zyx`; a `mask_of` array is `zyx`. **dtype** as
  stored. **Voxel size:** what the first row's crop states as OME `PhysicalSizeX/Y/Z` (with their units), else
  `None`. The files this was written for state none (the study's text gives 0.102 um and 1 um planes).
- **Access.** `plane`: a plane is one page of its file. Every file is fetched whole, once (`io.fetch`; a crop
  is below the 1 MiB block a range read costs), and only the pages asked for are decoded. `open_array` fetches
  the list and the first row's files. A fetch that fails in transit (a timeout, a cut connection, a proxy's 502,
  a 5xx or 429) is tried again 8 times over three minutes, after `io`'s own tries; then the error names the url.

## What the layout means

- **The mask's z is the snippet's statement, not the files'.** A mask file says only that it is `YX` of its
  crop's height and width. The study says the nuclei were segmented with Cellpose on the SiR-DNA channel of
  each frame; it does not say on which plane or projection. The snippet puts the one outline on all planes of
  the crop: a label of the nucleus's footprint in the 5 planes (4 um), not a 3D segmentation. Measured on the two
  record samples, the nucleus signal thresholded midway between the mask's inside and outside overlaps the mask
  with IoU 0.87 to 0.91 on the middle planes and 0.68 to 0.83 on the first and last (channels 0 and 2; channel 1
  carries no signal in these two G1 cells).
- **z is not depth across slots.** Planes of one slot are neighbours in z; the last plane of a slot and the
  first of the next belong to different crops. The harness draws a crop on one plane; a reader of the array as a
  volume must cut it at multiples of the depth.
- **The fill is not data.** The 0 beyond a file's extent is black the image does not hold (the crops' own
  background is the detector offset, about 100 here, so the fill shows as an edge), and in a mask array it reads
  as background although nothing is known there. A slot's file extent is not in the array. To have no fill, bind
  one row per array.
- A canvas above the harness's crop size (256) in either direction lets the harness draw crops that are fill
  only, which its content filter drops; under it every crop is the whole plane.

## Choosing params

- `column`, `mask_of`: from the list's first line; the error of a missing `column` shows the columns and their
  first cells (for an annotation list, `source_image` holds the crops and `Files` their masks).
- `rows`: what to bind is the binding author's choice among the list's cells, which the same error and the
  record's sample urls show. One crop: its whole cell. A set: a pattern over the names; the canvas then comes
  from the error raised without `canvas` (above), and `count` from the same error's number of rows.
- No param needs `harness describe`; `harness describe <list url> --text FILE` only helps to read a long list.

## Known limits

- **Not the whole deposit in one array.** A canvas must hold the largest chosen file, and that is known only by
  opening every file: about 3 s each on `ftp.ebi.ac.uk` (0.4 to 6 s over 12 masks), so 200 rows are measured in
  about ten minutes and a million are not. A canvas given without measuring fails at the first larger file that is read. Of 299 masks
  drawn at random from this deposit, heights were 62 to 398 and widths 80 to 368 (median 194 x 194).
- The list is fetched whole and parsed at every open (111 MB and about 2 s here, once per array; the file comes
  from the cache after the first).
- The file urls are not binding urls: they are made from the list. Provenance names the list (with its
  validators), the params and the plane; the file of plane z is row `z // depth` of the kept rows.
- The list is trusted for which files exist and which mask belongs to which crop. `count` notices rows added or
  removed; the check of a mask's height and width against its crop notices a wrong pair only when they differ.
- A mask is checked against its crop at every slot, which fetches the crop (450 kB here) even when only the
  label is read.
- One series per file, one page per plane; no time points, no samples per pixel (RGB), no multi-file OME sets,
  no pyramid levels. Such a file raises an error that states its axes and shape.
- Crops of one array share channels, depth and dtype; a canvas that is too small is noticed when the file that
  does not fit is read.

## Example

`examples/s-biad1659-hela-nuclei-cell-cycle.yaml`: BioStudies S-BIAD1659, HeLa Kyoto nuclei (PIP-FUCCI and
SiR-DNA), 982,332 crops written by aicsimageio/tifffile as BigTIFF OME-TIFF, deflate, uint16, `CZYX` 3 x 5 x
height x width, each with a uint16 `YX` mask of values 0 and 1. The binding reads the two crops the issue names
at their own shapes (3 x 5 x 195 x 206 and 3 x 5 x 206 x 171) and, as a third array, the 65 crops of one track
of the same field (`raw_data/r04c04f04_n000*`) on the canvas the snippet's error named, each with its masks.

Tested on the data. The canvas `[258, 212]` is the one the snippet's error gave after reading the 65 mask headers
(194 to 258 high, 183 to 212 wide, 42 shapes); the 65 rows the pattern keeps are the 65 files File list.tsv gives
for Field r04c04f04, Track 0. Seven pairs (the two named crops and slots 0, 1, 17, 40 and 64 of the track, five
different shapes) were downloaded apart with curl and decoded with tifffile: every channel and plane of each
crop equals its slot at the origin with only 0 beyond it, each mask equals all 5 planes of its slot, region reads
(one channel, one plane, strided x) return the same pixels, and the two named crops bound one per array have the
files' own shapes and voxels. `harness smoke` passes from an empty cache (112 MB, of which the list is 111 MB),
and `harness crop --n 4` made 4 crops whose mask outline lies on the nucleus. Both lists were read whole: 982,332
rows each, every mask named `segmentation_masks/<stem>_mask.tiff` for `raw_data/<stem>.tiff`, no path twice. The
other layouts (`ZYX`, `CYX`, masks with z of their own, stated pixel sizes), the errors, the row choices and the
retry of a failing fetch were exercised on synthetic files over the harness's range server. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
