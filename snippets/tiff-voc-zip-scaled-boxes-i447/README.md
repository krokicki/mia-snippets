# tiff-voc-zip-scaled-boxes-i447

Reads single-page TIFF images of one shape and the Pascal VOC XMLs (as labelImg writes them) that annotate some
of them, all members of one zip. One array is either

- **the images**, one per z plane: `zyx` for grey TIFFs, `zcyx` for RGB ones (c = R, G, B, the samples kept), in
  the files' own dtype; or
- **the boxes** of the XMLs, rasterised on the grid of the image each XML is named after: `zyx`, `uint16`, each
  `<object>` box filled with an object number (`boxes: instance`) or a class id (`boxes: semantic`), 0 elsewhere.

It differs from the two catalog snippets that read VOC XML in three things:

1. **The planes are chosen by the XMLs' file names.** `annotations` matches a folder of XMLs and `images` a
   folder of TIFFs; the planes are the XMLs' names (without folder and extension), sorted, each with the image
   of its name. An image that has no XML there is no plane. So one image folder of 1,207 files serves an
   annotation folder of 1,087 and another of 120, which a glob over the images cannot do and which
   `jpeg-voc-zip-canvas-krokicki-28` refuses (it wants both patterns to match the same names).
2. **The boxes are placed on the image, not on `<size>`.** The picture an annotator drew on need not be the
   image: here it is the image at half its resolution, alone (`<size>` 540x540) or with a second picture of the
   field to its right (`<size>` 1080x540), for a 1080x1080 image. See *Boxes* below.
3. **A box reaching past the image is cut to it**, where `tiff-jpeg-voc-zip-glob` raises.

## URL and params

- **`urls`**: one url, the zip itself (a plain url, no `::member`). The member patterns go in the params: the
  snippet reads the zip's directory and its members by range, and the XMLs, which lie together in the zip, cost a
  few blocks instead of a request each.
- **`images`** and **`annotations`** (both needed by every array): `fnmatch` patterns over the zip's member
  names (`*` also crosses `/`). Leave them out, or give one that matches nothing, and the error lists what the
  zip holds as one pattern per folder and extension with its file count
  (`'CTC_CCA_dataset/Annotations/trainval/*.xml' (1087)`, ...): choose from that list. A pattern must stay in
  one folder (two matches of one file name raise). An XML whose name no matched image has raises and names
  them; images without an XML are left out silently, that is what the param is for. A raw and its labels take
  the same `images` and `annotations`, and are then plane for plane the same files.
- **`boxes`**: leave it out for the images; `instance` or `semantic` for the boxes.
- **`classes`** (with `boxes`): every `<name>` the matched XMLs use, in class id order. Open reads every XML,
  and a missing list or a name that is not listed raises with all the names used and their object counts
  (`'G' (27834), 'R' (25623), 'U' (27710)`): choose from that. The list may hold names these XMLs do not use,
  so that a test folder with one class keeps the numbering of the training folder.

No param needs `harness describe`.

## Images

Every image must be a single-series, single-page `YX` or `YXS` TIFF (not palette), and all images of one array
must have the first one's shape and dtype. `open_array` parses the first image's header; a later file that
differs raises at `read` and names itself. Nothing is padded, cropped or resampled.

## Boxes

- **Frame.** For each XML, `factor = image height / <size> height`, which must be a whole number, and
  `<size> width * factor` must be the image width once or a whole number of times (pictures side by side, the
  image being the first). Anything else raises and names the file and both sizes. Every box coordinate is
  multiplied by `factor`, and a box covers the image pixels `[factor * xmin, factor * xmax)` x
  `[factor * ymin, factor * ymax)`. The image's size is taken from the first image of the array.
- **Why the height.** In the dataset this was written for, 1,036 of the 1,087 training XMLs declare
  `<size>` 1080x540 (width x height) and 51 declare 540x540, with the same spread of coordinates in both (x and
  y from 1 to about 540): the boxes are in a 540x540 frame either way, and `image width / <size> width` would
  put the 1080x540 ones at half their width. The dataset's own single-cell crops, cut by its authors from the
  1080x1080 images and named after their box, settle it: for a 1080x540 XML and a 540x540 one, every crop
  equals the image at `[2 * ymin, 2 * ymax) x [2 * xmin, 2 * xmax)`, cut at the image edge. The test XMLs of
  `test/Unioned` declare 1080x1080 and are in image pixels (factor 1).
- **Cut.** labelImg lets a box end past the picture (`xmax` 543 of 540; up to 579 where a second picture lay to
  the right). The part beyond the image is no pixel of it and is dropped. A box that keeps no pixel (empty, or
  wholly outside the image) raises.
- **Values.** `instance`: the 1-based number of the `<object>` in its file; ids restart in every plane.
  `semantic`: the 1-based position of its `<name>` in `classes`. Background is 0.
- **Overlap.** Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller is
  on top; file order breaks ties, the later on top. An overlapped pixel carries one value.
- **The labels are boxes, not masks**: filled rectangles around cells, not their outlines.
- Refused: a `DOCTYPE` or entity declaration, a root other than `<annotation>`, an object without `<name>`, a
  coordinate that is not a whole number, more than 65,535 objects in one file. `<filename>`, `<path>`,
  `truncated`, `difficult` and `pose` are not read; the XML is paired with its image by its own file name.

## Access, dtype, voxel size

- **Access** `plane`: a region of a plane costs its whole file, since the members are deflated and a member is
  inflated whole before any of it can be decoded. The last plane built is kept, so the three `c` planes of an
  RGB file decode it once. A zip that cannot be read by range (`NeedsFetch`) is staged whole with `io.fetch`.
- **Open** reads the zip's directory, the first image (inflated whole; only its header is parsed) and, for
  boxes, every matched XML. `read` of a box plane reads nothing more.
- **dtype**: the images' own; `uint16` for boxes.
- **Voxel size**: `None`. VOC XML has none, and a TIFF resolution tag is not taken for a sample-plane pixel size
  (in the example's brightfield files it says 1550.3 px/cm, which its record judged implausible; the
  fluorescence files have none).

## Known limits

- One zip, TIFF images only; no canvas for images of differing shape (see `tiff-png-zip-canvas-glob-i393`,
  `jpeg-voc-zip-canvas-krokicki-28`), no multi-page, planar or palette TIFF.
- Opening reads the whole central directory of the zip through `zipfile` (27.6 MB for the example's 166,228
  members), once per job: `io` keeps the blocks.
- The image grid of a box array is the first image's; the other images are not opened for it. An image of
  another shape is found when the image array reads it.
- The factor rule covers pictures that are the image reduced by a whole number, with further pictures to the
  right. An annotated picture that is larger than the image, reduced by a fraction, or has the image anywhere
  but first raises.

## Example

`examples/figshare-19960232-cca-organoid-cells-bf-fluorescence.yaml`: a 3.4 GB zip (166,228 members, all
deflated) of cholangiocarcinoma organoid cells. 1,207 fields, each a brightfield TIFF (1080x1080 `uint16`) and
a fluorescence TIFF (1080x1080x3 `uint8`) of the same name; 1,087 have a labelImg XML in
`Annotations/trainval/` (81,167 boxes named R, G or U) and the other 120 one in `Annotations/test/Unioned/`
(3,338 boxes, all R). Four raws (brightfield and fluorescence, for each annotation folder) and the boxes of each
as `instance` and `semantic`. All 2,414 images were read through the snippet while testing (each is 1080x1080 in
its folder's dtype), and all 1,207 XMLs are parsed at open. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
