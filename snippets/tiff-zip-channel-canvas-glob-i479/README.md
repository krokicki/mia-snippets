# tiff-zip-channel-canvas-glob-i479

Reads a set of TIFF files that **differ in height and width**, one file per field of view, chosen by glob from
the members of a zip, as one array: one file per z plane on a canvas. It was written for a 7.3 GB zip of 100
fields of view, each a folder with a 6-channel image (26 to 134 MB), a 6-channel mask stack and an RGB class
map, all deflated in the zip. The readers that existed either took one file per array (700 binding entries),
read every file's header at open (not finished after 30 minutes against a host that limits requests), or staged
the whole zip for a 0.1 MB member.

It has three forms, chosen by params:

| form | params | files | array |
|---|---|---|---|
| channels | neither `channel` nor `classes` | grey pages, one per channel | `zcyx`, the files' dtype |
| one channel as a label | `channel` | the same | `zyx`, the files' dtype |
| class ids | `classes` | one RGB picture, 8 bits a sample | `zyx`, uint8 |

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is `canvas` (height,
width). A file's pixels sit unchanged in the centre of its plane, at row `(height - h) // 2` and column
`(width - w) // 2`; the rest of the plane is 0. Nothing is cropped, resampled or rescaled.

## What it reads

- **URLs.** Each url is a file or a glob the harness expands (`io.expand`): `<zip url>::<member glob>` (`*` also
  crosses `/`), `<zip url>::<member>`, a plain url, or `<dir url>/::<glob>`. This snippet takes globs. Every file
  is one z plane. A glob that matches nothing, a member the zip does not have and a file named twice raise.
- **Files of the channel forms.** A TIFF whose first page is grey (one sample per pixel, MINISBLACK) and whose
  pages are planes of one size: tifffile's shaped description `{"shape": [pages, height, width], ...}` (its
  `axes`, if given, one of `CYX`, `QYX`, `IYX`, `YX`), or, without one, a file of one series with those axes.
  Unsigned, signed and float samples, either byte order, strips or tiles, compressed or not. Channel names are
  read from the description's `channels` (a list of strings, or of objects with `name`), where it lists one
  distinct name per page; otherwise the pages have numbers only. A file whose description says `ZYX` or `TYX`,
  a palette file and a grey stack that tifffile stored as RGB planes raise, saying what the file is.
- **Files of the class form.** One RGB page, 3 samples of 8 bits. A colour is one class: the n-th colour of
  `classes` is id n, black is 0. Matching is exact, so white `[255, 255, 255]` is a class like any other and a
  pixel on several of the "channels" is not an error; a colour that is not listed raises.
- **One kind per array.** Every file must have the first file's number of pages and dtype and, unless `channel`
  is a name, its channel names in its order. A file that differs raises and names both.
- **Array.** `access` is `plane`. `voxel_size_nm` is `None`: no pixel size is read (the example's files state a
  resolution of 1/1 with no unit), so it comes from the record. z is a stack of independent images, not depth.

## What open and read cost

- **Open, with `canvas`:** the zip's directory (which the harness reads once and keeps), and the first image
  file directory (IFD) of the first file: the first 64 KiB of the member, inflated from a range read of the zip
  where the member is deflated, so the member is not fetched. That is one 1 MiB request for an array of any
  number of files. An RGB file without tifffile's description does not state its page count in its first IFD
  and is fetched whole instead (the example's class maps, 0.1 to 0.5 MB). Pairing (`pairs_suffix`) is checked
  from the directory.
- **Open, without `canvas`:** the same read for every file, one request each where the files lie apart in the
  zip. The example's host answers a few requests a minute when it is busy; its 100 raw headers took 17 minutes.
- **Read:** a plane not seen before costs its header (as above), which says where the file lies on the canvas
  and is checked against the canvas and the first file. A region that lies entirely on the fill then returns 0
  without fetching anything. Otherwise the plane's one member is fetched with `io.fetch` of `<zip>::<member>`
  (the harness inflates it into its cache and checks its CRC; the zip is never staged), and only the strips or
  tiles that the region meets are decoded. The last file stays open, so the channels of one crop cost one fetch.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the zip's listing
(`harness list`).

- **urls and `suffix`:** one glob per array, anchored at the folder, e.g.
  `<zip url>::images/Segmentation Analysis/*/*_raw.tiff` with `suffix: _raw.tiff`. `suffix` is what follows the
  image's name; planes are ordered by the name without it, which is the same order for a raw and its labels
  whatever their suffixes.
- **`pairs_suffix`** on every label: the raw's suffix. Open fails unless this array's files and the files its
  urls stand for with the raw's suffix are the same images, so the planes pair. Bind the raw with those urls.
  The check is of names; that a mask has its image's height and width, which centres both alike, is not
  checked across arrays (see the example for what was compared).
- **`channel`:** open a mask stack with any wrong value once (`channel: 99`); the error lists the pages and
  their names, e.g. `6 grey pages of 1970x2942 (height x width), uint16: channels 0 'tubule_gt', 1
  'tubule_auto', 2 'nuclei', 3 'brushborder', 4 'lumen', 5 'glomeruli'`. Give a name where the files have
  names (each file's own page of that name is read), else the 0-based number.
- **`classes`:** open the class maps without it once; the error lists the first file's colours with their pixel
  counts. Which class a colour is comes from the dataset's documentation. List every colour but black; if
  another file holds a colour that is not listed, the read raises and names it.
- **`canvas`:** `[height, width]` that holds the largest file, the same for a raw and its labels. Open one array
  of the set without `canvas` once and take y and x of the shape `harness smoke` reports; where the labels have
  their images' sizes, use an array of small files. A canvas that is too small raises when a larger file is
  read, naming the file and its size.
- **Size classes.** Where sizes spread widely, most of every plane is fill, and the harness's content filter
  drops a crop that lies on it. There is no size filter here (sizes are not known at open); bind one raw per
  group of names that share a shape, each with its own canvas, as the example does.

## Known limits

- With `canvas`, a file that does not fit, or is of another kind, is found when it is read, not at open. Bind
  the canvas as measured, not as guessed.
- The fill is 0 and cannot be told from data by its value (0 is the masks' background). The harness draws crops
  anywhere on a plane.
- A plane's file is fetched whole for any region on it: a deflated zip member cannot be read from its middle.
- RGB pictures are read as class ids only, never as raw; no colour tolerance, no fill other than 0.
- Pages as z planes or time points, several series, OME-TIFF and ImageJ hyperstacks are not read.
- A grey stack of exactly 3 or 4 pages that tifffile stored as one RGB page with separate planes raises.
- Deflated members of a plain zip url, tifffile shaped CYX uint16 files with deflate strips and RGB class maps
  without a description are the example's. Stored members, tiles, big-endian and uncompressed files, files
  without a description, single-page files, several urls, one flat folder and the error paths were exercised on
  synthetic data only (12 test cases over the harness's range server, not part of this directory).

## Example

`examples/zenodo-17329675-nori-kidney-tubule-segmentation.yaml`: Zenodo record 17329675, `nori_kidney_dataset.zip`
(7,296,116,366 bytes), whose `images/Segmentation Analysis/` holds 100 folders `<name>/` with `<name>_raw.tiff`,
`<name>_masks.tiff`, `<name>_tubule_class.tiff` and two CSV tables, every member deflated. The raws are
6,053,363,826 bytes in the zip, the masks 71,802,977 and the class maps 19,397,052.

Read from the first IFD of all 100 raws: each is a tifffile shaped file, `CYX`, 6 pages of uint16 with deflate
strips, channels `protein`, `lipid`, `endomucin`, `LTL`, `Ueomodulin` (so spelled), `AQP2` in that order, the 15
folders named `*_KIM1_*` included. Heights and widths are 1970 to 5858 and 1970 to 7820, thirteen sizes in all;
one canvas for all would be 5858x7820 and 84% fill. The folder names fall into three groups, bound as three
raws:

| raw | folders | files | sizes (height x width) | canvas | fill |
|---|---|---|---|---|---|
| 0 | `*_MAP[0-9]` | 71 | 1970x1970 (20), 2942x1970 (20), 1970x2942 (18), 1970x2456 (5), 2456x1970 (4), 3914x1970 (2), 3428x1970, 1970x3914 | 3914x3914 | 66% |
| 1 | `Fused_S*` | 11 | 2942x1970 to 5858x1970 | 5858x1970 | 19% |
| 2 | `*_translated` | 18 | 1970x7820 | 1970x7820 | 0% |

Each raw has seven labels: the six pages of `*_masks.tiff` by name, and `*_tubule_class.tiff` as class ids.

Tested from `zenodo.org`:

- `harness smoke` on the binding: ok, no warnings, 24 arrays opened, 10,404,392 bytes fetched, 3 min 21 s (the
  host limits requests). Its patch lay on the fill of plane 0, so it read no pixel of a file.
- Pixels were therefore compared separately. All 100 files of each kind opened as one array on a 5858x7820
  canvas (1 MiB and 3 s for the raws), and for `C10_Day1_MAP1` (1970x2942, the record's sample) and `IRI13_MAP3`
  (1970x1970) the whole plane of the raw, of each of the six mask channels (by number and by name) and of the
  class map equals a separate decoding of the fetched members (`tifffile.imread`) placed at the stated offset.
  `C10_Day1_MAP1` has 234 and 241 ids in `tubule_gt` and `tubule_auto` and 0/1 in the other four pages, as the
  record says, and the class map holds exactly black, red, green, blue and white.
- The first IFD of all 300 files was read separately through `io`: every mask stack and class map has its
  raw's height and width, so a label is centred as its raw is; every mask stack is 6 pages of uint16 with the
  channels `tubule_gt`, `tubule_auto`, `nuclei`, `brushborder`, `lumen`, `glomeruli`; every class map is one
  RGB page of uint8 without a description.
- `harness crop --n 4` (seed 1) on the binding: 4 of 4 crops, all from raw 0 (71 of the 100 planes, on the
  largest canvas), 6 draws rejected for content (boxes on the fill), none for overlap, no warnings;
  123,344,673 bytes fetched in 8 min 20 s.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
