# tiff-svg-contours-7z-glob-krokicki-187

Reads two kinds of member of one **7z archive**, chosen by a glob over member names and told apart by their
first bytes:

- **TIFF members** are an image stack: one member per z plane (no z axis for a single member), a colour
  TIFF's samples a `c` axis (`zcyx`).
- **SVG members** are instance labels (`uint32`, `zyx`): the region that each selected `<path>` encloses is
  filled with the path's number in its file, on the pixel grid of the TIFF member with the same stem.

It exists for image windows published in a `.7z` with hand-traced contours beside them as SVG (drawn in GIMP or
Inkscape). The catalog's other 7z reader (`jpeg-png-7z-glob-krokicki-11`) reads JPEG and palette PNG members
only, and its SVG reader (`svg-paths-circles-glob`) reads zip members, gives class ids and refuses curves,
groups and transforms.

## Params, and how each is chosen

- **`urls`** is the one plain URL of the archive. `<url>::<member>` is refused: that is a zip member's address.
- **`members`** (required): a glob over the full member names (`fnmatch` syntax, case-sensitive, `*` also
  crosses `/`), or one member's full name. Give the image array the TIFF glob and the label array the SVG
  glob. A glob that matches nothing raises with the archive's directories and extensions and how many members
  each has (`klf14/klf14_b6ntac_training_v2/*.tif: 177`, ...), which is how the names are found: `harness list`
  cannot list a 7z.
- **`pair_members`**: the `members` glob of the other array of the pair, in the same archive. The array then
  holds only the members whose **stem** (name without directories and extension) both globs match, ordered by
  stem, so the two arrays hold the same planes in the same order. It is required on SVG members, which take
  their pixel grid from the paired TIFF. On TIFF members it is optional and leaves out the images that have no
  SVG; without it the array is every match, in name order. Members matched by one glob only are left out
  without an error (an image nobody traced); no common stem at all raises with the counts and first stems of
  both sides, and two members of one glob with the same stem raise.
- **`contours`** (SVG members only, and required for them): the names of the paths to fill, as a list or one
  string. A path's name is its `id` attribute without a trailing ` #<n>` (GIMP numbers the paths of one name
  `Cell`, `Cell #1`, `Cell #2`, ...). An entry may be a glob over the names; `*` takes every path, with or
  without an id. Every entry must match a path of some file. Opening without `contours`, or with an entry that
  matches nothing, raises with every name and its number of paths over all the SVG members of the array, e.g.
  `{'Other': 217, 'Background': 24, 'Damaged': 481, 'Cell': 1903, 'Edge Cell': 527, 'Brown': 15}`; what the
  names mean is for the dataset's own description to say.

## What it does

- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`): signature header,
  header (plain or packed), folders, the streams packed in each folder with sizes and CRC32s, file names.
  Directories and empty files are not members. A folder is unpacked when it has one coder, **Copy, LZMA or
  LZMA2**; a wanted member in any other folder (BCJ or Delta filter chains, PPMd, BZip2, Deflate, AES) raises
  at open with the codec ids. Every member read is checked against the archive's CRC32.
- **Cost: the header and the folders of the chosen members, by range.** A 7z folder is one compressed stream
  that only unpacks from its first byte, but folders are independent and the header at the end of the archive
  says which folder holds which member. The archive is opened with `io.open`: the header and the packed bytes
  of the folders that hold chosen members are read (32 MiB at a time), and no other folder is. A server that
  cannot serve ranges (`NeedsFetch`) gets the archive staged whole with `io.fetch` instead. The harness keeps
  range blocks for one command only, so every command (smoke, crop, stage) fetches those folders again; an
  archive that is already whole in the dataset cache is read in place, with no network. `read` unpacks a
  folder forward from where the array's last read left it; the array's own members it passes are kept as
  stored (1 GiB at most per array, the oldest dropped first), so a folder is unpacked once per array whatever
  order the planes are asked in.
- **TIFF.** One image per member (one page, one series), read with `tifffile`, values unchanged: `(Y, X)` is
  `zyx`, `(Y, X, S)` or `(S, Y, X)` is `zcyx` with `c` in the file's sample order. Shape and dtype come from
  the first member's tags; a member that differs raises at `read`. Multi-page and palette TIFFs raise.
- **SVG.** The grid is the height and width of the TIFF paired with the first SVG. Each file must state that
  one of its units is one pixel of that grid: `viewBox="0 0 <width> <height>"` (GIMP writes this, with `width`
  and `height` as a print size, which is not read), or no `viewBox` and `width`/`height` in pixels, or none of
  the three. Anything else raises. All SVG members are parsed at open for this check and for the path names;
  that unpacks their folders once and the files are kept for the reads.
- **Paths.** Every `<path>` of the file, in `<g>` groups at any depth or not, in document order. All path
  commands are read: `M L H V C S Q T A Z` and their relative forms, implicit repeats, numbers in exponent
  form, compact arc flags. Curves and arcs are cut into straight pieces that stay within 0.05 pixel of them.
  `transform` attributes on `<svg>`, `<g>` and `<path>` are applied (`matrix`, `translate`, `scale`, `rotate`,
  `skewX`, `skewY`). `<defs>`, `<title>`, `<desc>`, `<metadata>`, `<style>` and elements of other namespaces
  (Inkscape's, RDF) are skipped. Any other SVG element (`rect`, `circle`, `ellipse`, `polygon`, `polyline`,
  `line`, `use`, `image`, `text`, a nested `svg`) raises, so nothing drawn goes unseen. A file that declares
  XML entities raises.
- **Fill.** A path's region is the inside of its subpaths under the nonzero winding rule (SVG's default), each
  subpath closed whether or not it ends with `Z`. Pixel (row, col) covers `[col, col+1) x [row, row+1)` in SVG
  units and is painted when its centre (col + 0.5, row + 0.5) lies inside; a centre exactly on a left or top
  edge is inside, on a right or bottom edge outside. `fill`, `stroke`, `fill-rule`, `style` and visibility are
  not read: a traced outline (`fill="none"`) is filled like any other.
- **Ids.** The i-th selected path of a file, in document order, is id i on that file's plane, from 1; 0 is
  background. Ids restart on every plane. A path that covers no pixel centre (an empty `d`, fewer than three
  points, or off the grid) keeps its number, so ids on a plane can have gaps. Where regions overlap, the one
  with fewer pixels is painted on top (document order between equals), so a small contour inside a large one
  stays whole.
- **Access** `plane`: one member is one plane, and any region of it costs the whole member; the last plane made
  is kept, so the `c` planes of one TIFF decode once. **Voxel size** `None`: a TIFF's resolution tags describe
  a print size in general, and SVG units are pixels (see the example for what these files state).

## Known limits

- One archive per array, in one file: no multi-volume archives, no header that keeps folders or names in an
  external stream, no encrypted header. Both arrays of a pair are in the same archive.
- A member late in a large folder costs unpacking everything before it in that folder, once per array.
- The label's grid is the first paired TIFF's; the other TIFFs are not opened by the label array. A TIFF of
  another size raises in the image array when its plane is read, and an SVG whose `viewBox` is not the grid
  raises at open.
- The fill is this snippet's rule, not a renderer's: another rasteriser (antialiasing, a polygon filler that
  takes coordinates as pixel indices) can differ by a pixel along outlines. One id per pixel: where contours
  overlap, the larger region loses the overlap.
- Paths are chosen by name only, not by colour, layer or group. Shapes other than `<path>` are not read.
- liblzma takes LZMA streams with `lc + lp <= 4` only (7-Zip's own settings are within that).
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour TIFF yields single-sample
  crops.

## Example

`examples/zenodo-5137433-deepcytometer-klf14-adipocytes.yaml`: H&E windows of mouse white adipose tissue with
hand-traced adipocyte contours (DeepCytometer's training set). `klf14.7z` (2,303,184,074 bytes) has 18 LZMA2
folders (16 MiB dictionary, about 37 GB unpacked) and 17,294 members with bytes. The 177 TIFF, 131 SVG and 131
XCF windows of `klf14/klf14_b6ntac_training_v2/` all lie in the last folder (432,549,036 bytes packed,
1,378,551,738 unpacked), so a job reads 0.43 GB of the 2.3 GB (`harness smoke` fetched
434,621,642 bytes); unpacking that folder takes about 9 s, and all
members read pass their CRC32.

- Raw: the 131 windows that have an SVG, `zcyx` (131, 3, 1001, 1001) `uint8`; every TIFF is 1001 x 1001 RGB,
  deflate, written by tifffile. The 46 TIFFs without an SVG are left out by `pair_members`.
- Label: `zyx` (131, 1001, 1001) `uint32`, `contours: [Cell, Edge Cell]`. Every SVG is a GIMP path export with
  `viewBox="0 0 1001 1001"`; its paths are `M ... C ... Z` outlines of cubic curves, no groups and no
  transforms; about 98% of the curves have their control points on their end points (straight edges) and the
  rest bend. Over the 131 files the paths are named Cell (1,903), Edge Cell (527), Damaged (481), Other (217),
  Background (24) and Brown (15). The folder's README calls the set "hand traced white adipocytes"; Cell and
  Edge Cell (a cell at the window's border: 379 of the 527 reach within a pixel of it, 23 of the 1,903 Cell
  paths do) are bound as the white adipocyte instances, and the regions of other tissue, background, brown and
  damaged cells are not filled. 60 windows hold such cells (up to 127 on one plane, 2,430 paths, of which 2,429
  cover a pixel centre and one has an empty `d`); the other 71 windows show other tissue and their planes are
  empty. On an overlay the filled contours lie on the cell membranes. Only part of the cells of a window are
  traced, so unlabelled adipocytes are background.
- These files do state a pixel size, though the snippet reports none: the TIFFs carry 22035 x 22037 pixels per
  centimetre and the SVGs a width of 0.454277 mm for 1001 units, both 453.8 nm, the record's 454 nm.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
