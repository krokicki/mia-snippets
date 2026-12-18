# h5sc-single-cell-stack-i685

Reads the single-cell image stack of scPortrait `.h5sc` files: AnnData HDF5 files at plain URLs (https, `s3://`
public buckets), opened by range with h5py's file-object driver over `io.open`. Written for S-BIAD3897 (SPARCS,
STING and autophagy screens): 242 files of 7.8 to 52 GB, each holding 10^5 to 10^6 cells.

An `.h5sc` file keeps every cell's crop in one dataset, `obsm/single_cell_images`: float16, stored
`(cell, channel, y, x)`, chunks of one channel of one cell (`1 x 1 x H x W`), LZF. The channels of a cell are its
segmentation masks first and its image channels after them. The dataset's own attributes say which is which:

| attribute | S-BIAD3897, Autophagy files | STING files |
|---|---|---|
| `channel_names` | seg_all_nucleus, seg_all_cytosol, Hoechst, WGA-Alexa488, mCherry | seg_all_nucleus, seg_all_cytosol, Hoechst, WGA-Alexa647, hsSTING1–mNeon |
| `channel_mapping` | mask, mask, image_channel, image_channel, image_channel | the same |
| crop size | 128 x 128 | 320 x 320 |

No existing HDF5 snippet can bind such a file correctly: read as one array, the two masks come out as raw
channels 0 and 1, and as a label the dataset is float16, which a label may not be.

## What an array is

- **A raw** (`params.channels`): the chosen image channels, in the order given, as `czyx`, shape
  `(len(channels), cells, H, W)`, in the stored dtype (float16) with the stored values. The image channels are
  already rescaled to [0, 1] per cell by scPortrait; nothing is rescaled here.
- **A label** (`params.mask`): one mask channel as `zyx`, shape `(cells, H, W)`, uint8, 1 where the stored
  value is above `threshold` and 0 elsewhere. `segmentation_type: binary`. Each mask is its own label entry,
  bound with the urls of the raw it pairs with.
- **z is the cell index.** The stack has no z: each plane is an independent crop centred on one cell. The
  harness samples 2D crops on planes, which is what these are. A crop with a size along z would stack unrelated
  cells; nothing in the array stops a plan from asking for one.
- **`voxel_size_nm`** is `None`: an `.h5sc` file states no pixel size.
- **`access`** is `chunk`. A chunk is one channel of one cell, whole in y and x, so any box of a plane costs
  that plane's chunk and no other cell's. `file` only when a host serves no ranges and the files were fetched
  whole (not something to hope for with files this size: the byte cap refuses it).

### Several files

`urls` may list several files and globs over an HTTP directory index (`<dir url>/::*.h5sc`, resolved with
`io.expand`). The array is then the cells of those files one after another along z: the urls in the order
given, a glob's files sorted by name, a file named twice taken once. Every file is opened in `open_array`
(its cell count is part of the shape). The files of one array must have

- crops of one size (an array has one size in y and x), and
- the same names for the chosen channels (so that index 3 is not WGA-Alexa488 in one file and WGA-Alexa647 in
  the next).

Files that differ are refused with the groups listed, e.g. `128x128 crops: 14 file(s), e.g. <url>; 320x320
crops: 20 file(s), e.g. <url>`: each group is then bound as its own raw with its own labels. A label is bound
with exactly the urls of its raw, so that both count cells the same way.

## How a float mask becomes a label

The mask channels are not 0 and 1: they have soft edges, a few hundred distinct values per crop, about 2 to 6 %
of the pixels strictly between 0.05 and 0.95. What they are was measured on the files, since nothing in the
file states it (the attributes say `mask` and no more):

For 16 masks (both masks of cells 0, 1, 2, 59887 and 119773 of
`Autophagy/training/..._T_2.3_unstim_screen.h5sc` and of cells 0, 68932 and 206797 of
`STING/training/..._T03.1h.h5sc`), the mask was thresholded and the result smoothed with a Gaussian of sigma 1
pixel (kernel cut at 4 sigma, edges replicated), then compared with the stored floats:

| threshold | largest difference | mean difference |
|---|---|---|
| > 0.5 | 0.0002 in 4 masks (float16 rounding); 0.16 to 0.37 at a few single pixels in the other 12 | 1e-6 to 4e-4 |
| > 0 | 0.99 | 0.007 to 0.086 |
| > 0.25, > 0.75 (Autophagy file only) | 0.35 to 0.51 | 0.004 to 0.014 |

So the stored mask is a binary mask smoothed with a Gaussian of sigma 1, and `> 0.5` gives that binary mask
back, exactly in a quarter of the masks and up to a few isolated pixels in the rest (0.159 is the centre weight
of that Gaussian: a difference of that size is one pixel of a one-pixel-wide feature that smoothing took below
0.5). That is the default. `> 0` would instead keep everything the smoothing reached, about three pixels beyond
the outline, and merge the nucleus mask with its halo.

scPortrait's source was not read for this: the sandbox this was written in could not reach GitHub. The rule
rests on the measurement above. `threshold` is a param so that a binding can state another rule for files whose
masks were made otherwise (a later scPortrait writing plain 0/1 masks needs no change: 0.5 separates those too).

A file's `channel_mapping` decides what may be read how: `channels` takes only `image_channel` channels and
`mask` only `mask` channels, so a mask cannot be handed out as a raw channel or an image thresholded into a
label by a slip of an index. A file without that attribute is not checked (see limits).

## Params and how they are chosen

Exactly one of `channels` and `mask` is set. Neither needs `harness describe`: bind the file with no params (or
any wrong value) and run `harness smoke`; the error lists the file's channels, e.g.

```
ValueError: set exactly one of params.channels (...) and params.mask (...); channels of
https://.../STING_screen_single_cell_images_T01.0h.h5sc (index name (kind), 308682 cells of 320x320):
0 seg_all_nucleus (mask), 1 seg_all_cytosol (mask), 2 Hoechst (image_channel), 3 WGA-Alexa647 (image_channel),
4 hsSTING1–mNeon (image_channel)
```

| param | for | value | how it is chosen |
|---|---|---|---|
| `channels` | raw | list of channels, by name or by index from 0: `[Hoechst, WGA-Alexa488, mCherry]`, `[2, 3, 4]` | every `image_channel` of the error's list, in file order, unless the record says the raw is fewer. By index where a name is awkward to write (the en dash, U+2013, in `hsSTING1–mNeon`; smoke's JSON shows it as `–`) |
| `mask` | label | one channel, by name or index: `seg_all_nucleus`, `0` | one label entry per `mask` channel of the list that the dataset should carry |
| `threshold` | label | number in [0, 1); absent: 0.5 | leave it out, unless there is evidence that the file's masks are not a smoothed binary mask (see above) |

A name is matched exactly as the file writes it. An index is a whole number (`2.0` from JSON is taken as 2).

Refused, each with the file's channel list unless noted: neither or both of `channels` and `mask`; a name or
index the file does not have; a `mask` channel in `channels` or an `image_channel` as `mask`; a channel named
twice; `channels` that is not a list, or empty; `mask` that is a list; `threshold` without `mask`, or outside
[0, 1) (with the rule it stands for); files of different crop size or different names for the chosen channels
(with the groups); a file without `obsm/single_cell_images` (with the names at its root and under `obsm`) or
whose dataset is not 4-D numbers; a file h5py cannot open (with its url); a glob that matches nothing.

## What it costs

`io` reads in 1 MiB blocks. Measured on ftp.ebi.ac.uk:

- opening a file: 2 MiB (the superblock and the dataset's header lie in two blocks) and 3 to 5 s; an array of
  the 20 STING training files opens in about 100 s. A second array over the same files in the same job (the
  labels of a raw) reads the cached blocks and costs no network bytes;
- a cell: 1 to 4 MiB the first time, for the chunk index nodes on the way to it and the blocks its chunks lie
  in; the five channels of a cell are stored together, so a raw and its two masks of one cell share blocks;
- `harness smoke` of the example (34 files, 6 arrays): 74 MB, 2 min; `harness crop --n 4`: 90 MB, 1 min.

## Known limits

- One dataset path, `obsm/single_cell_images`, the one scPortrait writes. A file that keeps its stack
  elsewhere (the older SPARCSpy `.h5` layout) is refused with the names it holds, and needs another snippet.
- `obs` (cell ids, per-cell condition strings such as `obs/treatment`) is not read: a per-cell class is not a
  pixel label. Which cell a plane is can be recovered from z and the order of the urls: z counts the cells of
  the files in order, each file's cells in stored order.
- A file whose dataset has no `channel_names` offers its channels by index only, and one without
  `channel_mapping` is not checked for mask against image: the binding's reasons then have to say where the
  channel order comes from. Neither was met in S-BIAD3897 (34 training files opened).
- Every file of an array is opened at `open_array`. The two screen directories of S-BIAD3897 (109 and 99
  files) would take roughly 9 and 8 minutes to open per job at the speed measured.
- The mask rule was measured on 16 masks of two files, not on every file.
- Random single cells are an expensive way to read these files in bytes per pixel (1 to 4 MiB of blocks for a
  plane of 32 kB to 0.2 MB before LZF); a run of consecutive cells (`z` as a slice) shares blocks.
- NaN in a mask reads as 0 (not above any threshold).

## Example

`examples/s-biad3897-sparcs-sting-autophagy-single-cell-images.yaml` binds the two training directories of
S-BIAD3897 as two raws (their crop sizes differ), each with its nucleus and its whole-cell mask:

| array | urls | params | axes, shape, dtype |
|---|---|---|---|
| raw 0 | `Autophagy/training/::*.h5sc` (14 files) | `channels: [Hoechst, WGA-Alexa488, mCherry]` | czyx (3, 5295230, 128, 128) float16 |
| raw 1 | `STING/training/::*.h5sc` (20 files) | `channels: [2, 3, 4]` | czyx (3, 6083206, 320, 320) float16 |
| labels 0, 1 | as raw 0 | `mask: seg_all_nucleus`, `mask: seg_all_cytosol` | zyx (5295230, 128, 128) uint8 |
| labels 2, 3 | as raw 1 | the same | zyx (6083206, 320, 320) uint8 |

`harness smoke` (`MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk`): ok, no errors, 74,460,118 bytes; warnings only
that the labels' dtype uint8 is not the record's `unknown` (the record's label entry is `obs/treatment`, which
is not bound). `harness crop --n 4`: 4 crops made, none rejected, 90,188,758 bytes; `harness verify` found
nothing but the missing licence of the record block the test was run with. In the previews the nucleus outline
lies inside the cell outline, on the cell at the centre of the crop.

Beyond the harness runs: reads of the real Autophagy file through the snippet (a run of cells, a box of one
channel, both masks, a run asked for backwards) were compared with h5py reading the dataset directly, and 2100
regions of a three-file synthetic stack (ints, slices with steps, negative steps, runs across file borders,
empty runs) with numpy.
