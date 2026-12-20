# png-zip-frame-masks-threshold-raw-grid-tyx-i1578

Reads **the masks of a time-lapse, one small rendered PNG per frame**, as **one binary label with a t axis on the
pixel grid of the photographs** the masks were drawn for: `tyx` uint8, 1 where the mask is white.

Written for `zenodo-8131123-whim-bc-mcf7-wound-healing` (Zenodo 8131123, `WHiM-BC Dataset.zip`, 842.6 MB): 24
wells of a wound healing assay, each a folder with seven photographs (`original/`, 1532 x 2048 RGB), seven masks
(`gray/`, 231 x 310 RGBA) and seven overlays (`rgb/`).

| files | array |
|---|---|
| `<zip>::WHiM-BC Dataset/Monolayer/Monolayer_7/gray/*.png` (7 masks) | `tyx [7, 1532, 2048] uint8`, 0 and 1 |
| `<zip>::WHiM-BC Dataset/Sphere/Sphere_3/gray/*_[1-6].png` (6 of the 7 masks) | `tyx [6, 1532, 2048] uint8` |

The photographs stay with `jpeg-png-frame-files-zip-time-series-i1523` (`order: number`), which gives each well as
`tcyx [7, 3, 1532, 2048]`. That snippet and `png-tiff-frame-files-zip-tyx-i1216` read these masks as a series too,
but as stored: on the 231 x 310 grid, with the anti-aliased grey values. This snippet supersedes nothing.

## What a read does, in this order

1. **Order.** The frames are ordered by the last run of digits of their file names before the extension
   (`Monolayer_7_type_0_segmentation_3.png` is 3), compared as a number. Frame `i` is the file with the `i`-th
   lowest. Not the zip's member order (no folder of this zip is stored in order; `Monolayer_7/gray` is stored 1,
   3, 2, 6, 7, 5, 4) and not the names as text. `pair_urls` names the photographs; their names must end in the
   same numbers, so label frame `i` is the mask of raw frame `i`.
2. **Threshold.** The mask's grey sample at half scale: 1 from 128, 0 below. White is 1.
3. **Grid.** The thresholded mask is put on the photograph's grid by nearest neighbour, the mask pixel under the
   centre of each photograph pixel. No value is mixed, since the threshold comes first.

## Where a mask lies on its photograph

The deposit does not say; it was measured (below). A mask of `h x w` is its photograph of `H x W` **shrunk by one
factor, `w / W`** (width to width), **and cut to whole rows**: 1532 rows by 310 / 2048 are 231.9, and the mask
has 231. It keeps the photograph's bottom edge and lacks its top rows (5.9 photograph rows of 1532). So, for
photograph pixel `(y, x)`:

- column `floor((x + 0.5) * w / W)`;
- row, counted up from the mask's last row, `floor((H - 1 - y + 0.5) * w / W)`;
- the photograph rows above the mask's first row (0 to 5) take that first row.

This is **not the rule the issue gave** (the photograph's whole field of view with a factor per axis, 6.632 in y
and 6.606 in x). The two agree along x and at the bottom edge and differ by up to 6 photograph pixels at the top,
which is less than one mask pixel (6.6 photograph pixels).

A mask whose height is not the whole rows of `H * w / W` (`h * W <= H * w < (h + 1) * W`) is refused at open, or
at the read of its frame, with both sizes: where a crop, a padded copy or a mask drawn another way lies on its
photograph is not known here. A mask of its photograph's own size is read as it is.

## Urls

A zip member glob (`io.expand` resolves it; `*` also crosses `/`, and `[1-6]` is a character class), member urls
or plain urls; several urls are one series. One array is one well: a glob over several wells is refused, because
its names differ in more than the last number. A glob that matches nothing is answered with what the zip holds,
its names grouped by pattern with every number written `#`, the patterns of the most files first:
`'WHiM-BC Dataset/Monolayer/Monolayer_#/gray/Monolayer_#_type_#_segmentation_#.png' x84 (e.g. ...)`.

## Params

Neither needs `harness describe`: both are chosen from the record, `harness list` of the zip, or the error this
snippet raises.

- **`pair_urls`** (every array needs it): the urls of the photographs, as the raw's binding writes them (a list,
  or one url). Open reads their numbers from their names and raises unless they are the masks' numbers, listing
  those on one side only: `1 only in the urls (7), 0 only in pair_urls (none)`. The height and width in the PNG
  header of the first photograph are the grid. Left out, open raises with the zip's names grouped by pattern,
  from which the photographs' folder is read (`.../original/..._complete_image_#.png` beside
  `.../gray/..._segmentation_#.png`).
- **`count`** (optional): the number of frames the urls must name. Open raises with the number found and their
  numbers when it is another.

There is no param for the threshold, the order or the placement: they are what this source's files need.

## The array

- **Axes** `tyx`, **dtype** uint8, values 0 and 1. The opened array carries `names` (the mask files in t order),
  `numbers`, `pair_names` (the photographs in t order), `grid` and `mask_shape`.
- **Mask files**: 8 bit PNGs, grey or RGB, with or without an alpha (colour types 0, 2, 4, 6). An alpha must be
  255 throughout and R, G and B must be equal at every pixel; a file that fails either is refused with the
  count and the first such pixel, so an overlay bound by mistake is not thresholded into a label. Palette PNGs
  and other bit depths are refused with what the file is.
- **`voxel_size_nm`** `None`: neither the masks nor the photographs state a pixel size.
- **`access`** `plane`: one file is one frame and a PNG does not decode in part. `read` takes `t` as an index
  (one frame a read, SPEC §2), fetches that frame's mask with `io.fetch` (0.2 to 17 kB, one request, checked
  against the zip's CRC), decodes and thresholds it, and takes from it only the pixels under the box asked for:
  the photograph-sized plane is never built for a box. The last decoded frame is kept.
- **Opening reads no pixels**: the zip's directory, the first mask's file (for its header) and the first
  photograph's header. That photograph is a deflated member here, which cannot be read by range (`NeedsFetch`),
  so it is fetched whole (3.6 to 6.1 MB): the file its raw's reader fetches at open as well, once per job.
  The photographs of the other frames are not opened; that all frames of a raw have one size is checked by the
  raw's reader when it reads them.

## Measured on the record (zenodo.org, 2026-12-19)

With the zip fetched whole once through `io` (842,583,873 bytes; its members are then served from that copy):

- **The zip.** 1,162 entries, 1,063 files, all deflated: 84 files in each of `original/`, `gray/` and `rgb/` of
  Monolayer and of Sphere, numbered 1 to 7 in every one of the 72 folders, none of them stored in number order;
  the rest are `.DS_Store` and `__MACOSX/` files. All 168 photographs are 1532 x 2048 8 bit RGB, all 168 masks
  and 168 overlays 231 x 310 8 bit RGBA.
- **The masks.** In all 168, R = G = B and alpha is 255. 78.8% of their pixels are 0, 19.5% are 255 and 1.7% lie
  between (anti-aliased edges; 0.05% within 120..135, so the threshold decides little).
- **Every bound frame.** All 156 frames of the example binding's 24 labels, read whole through the snippet
  (loaded by the harness loader), equal the member read with `zipfile`, thresholded and placed by the rule
  written from the top edge in floating point; boxes, strided boxes, single rows and pixels equal the same cut;
  five masks decoded without a PNG library (zlib and the row filters by hand) equal the decoder's. Label frame
  `i` and raw frame `i` (through i1523) are the files of one number in every well.
- **Where the masks lie.** The `rgb/` overlays are the photographs shrunk onto the masks' grid with the mask
  drawn over them: fitted to the shrunk photograph where the mask is black, the overlay's lightening correlates
  0.92 to 0.98 with the mask at shift 0 and less at every other shift (4 frames). The overlay's texture was then
  registered against the photograph in 13 frames of 10 wells. With one factor, 2048 / 310 = 6.606 along both
  axes, the correlation is 0.99 when the mask starts 6 or 7 photograph rows down (the rule above says 5.9) and
  0.35 to 0.56 when it starts at row 0; the top and the bottom third of the picture each prefer 6 or 7. With the
  issue's rule (6.632 along y) it is 0.74 to 0.83, and 0.93 to 0.95 at its best offset, 3 or 4 rows, with the top
  third preferring 6 rows and the bottom third 1: a factor that drifts. Along x both have offset 0.
- **The masks against the photographs.** The photograph's texture (its gradient, averaged over the pixels under
  each mask pixel) is 0.16 to 0.40 times as strong under the white of a mask as beside it in the 96 frames
  numbered 1 to 4, whose wounds are wide (it is about 1 where a mask lies on cells). The masks are the deposit's
  annotation and are rough:
  - Monolayer_2 and Monolayer_3 number 5 are about twice as wide as the wound (white on 33% and 29% of the
    frame, 15% and 13% in number 4; texture ratio 0.84 and 0.74);
  - **Sphere number 7 is not a time point.** In each of the 12 Sphere wells photograph 7 has exactly the pixels
    of photograph 6, and `readme.txt` documents six time points for Sphere (0 to 15 h; Monolayer seven, 0 to
    27 h). Its mask is white on 41 to 46% of that photograph of a closed wound (mask 6: 0 to 2%), texture ratio
    0.92 to 1.07. The snippet opens all seven (the frames are the files there are); the example binding leaves
    number 7 of the Sphere wells out of raw and label with `*_[1-6].png`.
- **Fraction of 1 per frame**, whole frames: Monolayer_7 0.356, 0.314, 0.293, 0.251, 0.239, 0.069, 0.001;
  Sphere_3 0.405, 0.356, 0.316, 0.181, 0.040, 0.007 (number 7: 0.414).
- **`harness describe --binding --planes 7`** on Monolayer_7 and Sphere_3 (the central 1024 x 1024 pixels, where
  the wound is): one id, 1, in every plane; `fraction_nonzero` 0.718, 0.630, 0.597, 0.505, 0.503, 0.113, 0.003
  and 0.820, 0.705, 0.628, 0.365, 0.119, 0.008.
- **`harness crop --n 4`** on those two wells: 4 crops made, no warnings, no errors; `harness verify` reports
  one thing per crop, `crop.json has no licence` (the issue's record block has no `license`); in the previews
  the label's outline follows the wound's edge in steps of one mask pixel.
- **Refused**, each with the error described above: no `pair_urls`, a wrong `count`, photographs of other
  numbers, a glob that matches nothing, a glob over twelve wells, the overlays bound as masks (71,598 of 71,610
  pixels coloured), a picture of other proportions than its photograph, a name without a number, `t` as a slice.

From zenodo.org, the zip read by range:

- **`harness smoke`** on the example binding (24 raws, 24 labels), empty cache: ok, raws `[7, 3, 1532, 2048]`
  (Monolayer) and `[6, 3, 1532, 2048]` (Sphere), labels `[7, 1532, 2048]` and `[6, 1532, 2048]`, no warnings, no
  errors, 106,445,727 bytes: the zip's directory, the first photograph of each well (which the raw's reader
  takes at open; the labels' opens add the 24 first masks to it) and the patch's frame.
- **Time.** Zenodo answers many requests of a run with 429, which `io` waits out: that smoke took about 35 min,
  almost all of it waiting.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.

## Limits

- The placement is this deposit's: one factor from the widths, the bottom edge shared, the top cut. It was
  measured on overlays of 10 wells to about one photograph pixel, not read from a document, and the photograph's
  top 6 rows repeat the mask's first row.
- The label has the mask's resolution: its edges are steps of 6.6 photograph pixels, and it is as rough as the
  deposit's masks are.
- The photographs must be PNGs (their header gives the grid) and the order is the last number of the file name;
  a date and time in the name, or a number elsewhere in it, is not read.
- 8 bit masks drawn in black and white only; classes drawn as several grey values are not separated.
- A read of a frame fetches its mask's file, one request each; Zenodo limits requests, so a job that reads many
  frames waits.
