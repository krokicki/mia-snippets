# png-zip-csv-box-crop-masks-i452

Reads a deposit that holds **crops** of its images and **masks of the whole images**, but no image on the masks'
grid (Zenodo 15374443, liver spheroids in brightfield):

- `images_labeled_cropped_0.2.zip`: a crop around each spheroid at acquisition resolution, grey 8-bit PNG;
- `images_labeled_masks.zip`: for each image a 1-bit PNG mask of the spheroid on the whole acquisition grid
  (3040x3040, 2400x2400 or 1992x1992), under the same file name;
- `data_labeled.csv`: one row per image with its file name (`location_in_bucket`), the acquisition size (`h`,
  `w`) and the spheroid's box as fractions of it (`xmin`, `xmax`, `ymin`, `ymax`).

The snippet gives two arrays over the same planes, one crop per z plane:

- **the crops** (raw), each file as it is;
- **the masks cut to the crops** (label): for each crop, the pixels of the same-named mask that the crop covers,
  as 0/1.

Nothing is resampled or padded by the snippet: a crop pixel and the mask pixel returned for it are the same pixel
of the acquisition. No catalog snippet could pair the two, because the mask is a larger image than the crop
(`png-zip-staged-glob-krokicki-20` reads either zip alone: `label 0 zyx [1734, 3040, 3040] does not match raw`).

## Where a crop sits on its image

The deposit does not say; the table's box is the spheroid's, not the crop's (box 740x728 pixels, crop 1216x1216,
for the first row). The files give this rule, and the snippet uses it:

```
top  = floor((ymin + ymax) / 2 * h - ch / 2)        ch x cw: the crop's own height and width,
left = floor((xmin + xmax) / 2 * w - cw / 2)        read from the crop file's header
```

A crop is a window of `ch x cw` centred on the box, and where the window passes the edge of the image the crop
file holds 0 (246 of the 2,359 crops; up to 219 columns or 203 rows). The label is 0 there too.

How it was established, on **every one of the 2,359 images**: the deposit also holds each whole image reduced to
256x256 (`images_labeled_256.zip`). A crop placed at a candidate (top, left), reduced as OpenCV's `INTER_LINEAR`
does (each 256 px pixel is the bilinear mix of the 4 acquisition pixels around `(j + 0.5) * h / 256 - 0.5`),
either reproduces the 256 px image where the two overlap or does not. All offsets within 2 pixels of the rule
were tried, in both directions. For the 1,734 + 245 images of 3040 and 1992 px the rule's offset reproduces it to
a mean absolute difference of 0.09 to 0.25 grey levels (rounding), and every other offset is off by 1.0 or more.
For the 380 thorlabs images (2400 px) the 256 px versions were made with other intensities (9 are the same), so
they are compared by correlation: 0.99915 or more at the rule's offset (0.9999 or more for 354 of them), which
is the best of the 25 offsets for every image, by 0.001 or more. A crop that passes the edge was compared the same way, with the window's
part outside the image left out, and the 0 columns and rows of the files are exactly those the rule gives.

Seen through the snippet: the mean grey value inside the cut mask is lower than outside it on all 2,359 planes
(a spheroid is dark on a bright field), and the mask's outline lies on the spheroid's in the overlays.

## URLs and params

- **URLs.** One table (a URL ending `.csv`) and the zips, each a plain `<zip url>`, in any order. The crops
  array needs the crops zip; the masks array needs the crops zip and the masks zip. The folders are params and
  not `::<glob>` parts of a URL, so that each URL is one file of the deposit: `harness fetch` and `stage` fetch
  every binding URL, and one zip is one download in a few large requests.
- **`crops`** (required): the folder of the crops inside its zip, `images_labeled_cropped_0.2`. A crop is the
  member `<crops>/<location_in_bucket>`. The label takes it too: it reads each crop's header (29 bytes of the
  member) for the size of the window it cuts.
- **`masks`** (optional): the folder of the masks inside its zip, `images_labeled_masks`. **With it the array is
  the label**, without it the raw.
- **`grid`** (optional): `[h, w]`, the acquisition size of the rows to read. The crops of one acquisition size
  have one size (0.4 of it: 1216, 960, 796) and an array has one shape, so a table with several sizes is bound
  as one array per size, the raw and its label with the same `grid`. With a table of one size it can be left out.

## Choosing params

No param needs `harness describe`: the errors say what the files offer.

- `crops`, `masks`: a folder that no zip holds, or that lacks a file for a row, raises with each zip's file
  counts by folder and extension, e.g. `.../images_labeled_masks.zip holds 'images_labeled_masks': 1 (no
  extension), 2359 .png`. The two cannot be swapped silently: a crop must be 8-bit and a mask a 1-bit PNG of the
  table's `h x w`, and the first file of each is checked at open.
- `grid`: open the array without it. A table with several sizes raises
  `Bind one array per size with params.grid ...: grid: [3040, 3040] (1734 rows; first: ...); grid: [2400, 2400]
  (380 rows; ...); grid: [1992, 1992] (245 rows; ...)`, each as the param takes it. A size no row has raises the
  same list.

## What it returns

- **Planes.** The table's rows of the chosen `grid`, ordered by file name (as strings), the same for both
  arrays, so plane k of the label is the mask of plane k of the raw. `harness smoke` checks that the shapes
  agree. A row whose crop (or, for the label, mask) is missing from the folder raises at open with the names.
  Files without a row are not read: the crops zip holds 71 `*_brightfield.png` crops of the ChromaLive subset
  that have no mask and no row, 3 macOS `._` sidecars, and the masks zip a `.DS_Store`.
- **Axes.** `zyx`; z is there for one row too. The z axis is a stack of separate images, not depth.
- **dtype.** `uint8` for both. A crop's values are the file's. A mask's stored samples are 0 and 1 (1-bit PNG)
  and are returned as 0 and 1: 1 is the spheroid. (The record calls the masks `bool`, so `harness smoke` warns
  about the dtype; `uint8` 0/1 is what the harness's binary labels are written from.)
- **Access.** `plane`: `zipfile` inflates the member and checks its CRC, `imagecodecs.png_decode` decodes it
  whole, whatever the region. The last plane built is kept, so the patches of one plane share one decode. The
  zips are read by range (`io.open`): the directory at open, a member's bytes when `read` asks; a server that
  does not serve ranges raises `NeedsFetch` and the file is staged whole with `io.fetch`. The table is read
  whole at open (558 KB). No pixel is decoded at open: only the first crop's header, for the shape, and for
  the label the first mask's.
- **Voxel size.** `None`: neither the PNGs nor the table state a pixel size (the record found none either).
- **Checks at read.** Every crop must be a grey 8-bit PNG of the array's height and width, and every mask a
  grey 1-bit PNG of the size its row gives as `h`, `w`; a file that is not raises with its name and what it is.
  The label makes the crop's check on the crop's header, so a label plane is never cut for a crop of another
  size.

## Known limits

- The rule above was found on this deposit's files, whose crops have even height and width; a crop of odd
  size raises at open rather than being placed half a pixel off. The table's columns are this deposit's
  (`location_in_bucket`, `h`, `w`, `xmin`, `xmax`, `ymin`, `ymax`); a table without them raises with its
  columns.
- The crop files are returned as they are, so the 0 they hold outside the image (246 crops) is in the raw, and
  cannot be told from data by its value (the images hold real 0 pixels). The label is 0 there.
- A crop shows a part of its image, and a mask pixel outside the crop's window is not in the label. For 5 of the
  2,359 images a part of the mask lies outside (125,252 of 641,564,904 mask pixels, 0.02%); the other masks are
  whole.
- How the masks were made is not stated (record). They are returned as stored.
- Each file is decoded whole: 1.5 MB for a crop, 9.2 MB for a 3040 px mask, of which the window is kept.
  Reading a z range stacks that many planes.
- One `grid` per array, so three arrays for this deposit. The ATP value, split and domain of each image are
  columns of the table and are not read.
- Stored (uncompressed) zip members, a server without ranges and the refused kinds of file and table were
  exercised on synthetic files over a local range server only; the deposit's members are all deflated.

## Example

`examples/zenodo-15374443-liver-spheroid-brightfield-atp.yaml`: three raws with their labels, one per
acquisition size.

| grid (h, w) | microscopes | planes | crop | crops passing the edge |
|---|---|---|---|---|
| 3040x3040 | echo_rebel, echo_revolve_v0 | 1,734 | 1216x1216 | 172 |
| 2400x2400 | thorlabs | 380 | 960x960 | 71 |
| 1992x1992 | cytation_v0 | 245 | 796x796 | 3 |

Tested from zenodo.org by range requests: `harness smoke` opened the six arrays and read a patch of raw 0 and
label 0 (6,562,755 bytes; the smoke summary is in the pull request), and `harness crop` made 4 crops of 4 and
6 of 6 with two seeds (11,805,635 and 9,708,483 bytes; 1 box rejected for overlap, none for content), which
`harness verify` passed once the test record carried a licence (the issue's record block has none). zenodo.org
answered most requests of these runs with 429 and a wait, which the harness waited out: a smoke took 2.5 to 4
minutes for 11 answered requests. Then, from a copy of the three files, all
2,359 planes of the raws and of the labels were read through the snippet and compared with a separate cut of
each mask at the offset found from the 256 px images: every plane agrees, every label holds 0 and 1 only and
none is empty (the spheroid is 10% to 41% of a plane). 30 label planes (9 of them passing the edge) and 9 raw
planes were also compared with a PNG decoding that uses `zlib` only, not `imagecodecs`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
