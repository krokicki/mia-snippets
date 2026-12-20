# tiff-zip-time-series-inflate-i1285

A time series kept as multi-page TIFFs inside one zip, presented as **one array with a `t` axis** and read
without staging any member. Written for zips whose members are Deflate-compressed and too large to fetch whole
(a 5.6 GB movie in a 32.8 GB zip on a slow host), where a member can only be read from its beginning.

## What it reads

- **urls**: `<zip url>::<member>` or `<zip url>::<glob>` (fnmatch; `*` also crosses `/`), one or several, all in
  the same zip. The snippet resolves a glob itself from the zip's directory. Members may be deflated or stored.
- **files**: single-channel TIFFs (grey, any integer or float dtype, either byte order) with uncompressed pages
  that follow each other from the first strip: ImageJ stacks, including those over 4 GB that have one IFD and
  count their images in the description, and what tifffile writes (the first IFD, the pixels, then the other
  IFDs). The layout is checked from each file's first IFD and the file's size in the zip directory, not
  assumed: the pages must fit in one run between the first strip and the second IFD (or the end of the file),
  and a file that is laid out otherwise is refused with the offsets found.
- **the array**, by `params.pages`:

  | `pages` | a file is | array | `access` |
  |---|---|---|---|
  | `t` | a run of frames, every page one frame | `tyx`: the pages in page order; several files end to end | `plane` |
  | `z` | one time point, its pages the planes | `tzyx`: a file per frame | `frame` |

  The dtype is the file's, in native byte order. `voxel_size_nm` is always `None` (see Limits).

## Frame order

- Within a file, frames (or planes) are the pages in the order they lie in the file.
- Several files are ordered by **the one number in their names that differs from file to file, read as a
  number** (`stack_2` before `stack_10`, `stack_500` before `stack_1000`), never by name as text. Files whose
  names differ in anything but one number (other text, two numbers, the same number twice as `01` and `1`) do
  not say their order and are refused, with the name patterns the urls match.
- **Frame `i` of a `tzyx` array is the file with the i-th smallest number, not the time point with that
  number.** Where files exist only for some time points, the frames of the array are not consecutive in time.
  The numbers are on the opened array as `numbers` and are quoted in the error for a `t` outside the array.

## Params

- `pages` (`t` or `z`): what the pages of a file are. It is chosen from the record's documents (a readme that
  calls a file "a stack of 600 images", one per time point; a record whose axes are `tyx`), not from a tool:
  - left out, an ImageJ header decides: `frames=N` gives `t`; `slices=N`, or `images=N` alone, gives `z`;
  - a file that does not say (tifffile's shaped description, a plain multi-page TIFF) makes the open raise
    with what the header says, the page count, the page size and dtype, and both choices;
  - set it against the header where the header is wrong: ImageJ writes `slices=N` for any stack that was not
    saved as a time series, also for one whose images are frames. The binding gives the reason.

An url that matches nothing, or matches files that are not TIFFs, raises with what the zip holds: its TIFF
files by name pattern (every number as `#`) with their count, sizes and an example, and its other members.
No param needs `harness describe`.

## What a read costs

- **Opening** reads the zip's directory and the first block (1 MiB) of one file of each uncompressed size among
  those the urls match: files of one size are taken to be laid out alike, and each file's own first IFD is
  checked against that when a frame of it is first read (a file that differs raises there).
- **A read** inflates its member from the nearest kept inflater state before the rows it wants, up to those
  rows, and fetches only the packed bytes that takes, in long ranges. States are kept every 8 MiB of inflated
  data (or 1/256 of the member, if that is more), so:
  - the first read of frame `t` of a `tyx` file costs the member's packed bytes from its beginning (or from as
    far as an earlier read came) up to frame `t`; frame 0 costs a block, the last frame the whole member;
  - a frame before one already read costs no further bytes and inflates at most one step;
  - in a `tzyx` series a read costs its time point's file up to the last plane it wants, at most that file.
- Neither the packed nor the inflated member is held whole, in memory or on disk. A read that ends on the last
  row of a file's last page goes on to the member's end and checks its length and CRC against the zip directory
  (when the whole member has been inflated in order; a read that starts from the middle cannot check it).
- The inflater states live in the opened array: a new job starts from each member's beginning again, with the
  packed bytes the job's cache already holds.

## Limits

- No voxel size. ImageJ's calibration is not read: these stacks carry its default (1 pixel per unit) or
  nothing, and a default is not a measurement. A dataset whose TIFF headers state a real voxel size needs
  another reader.
- One run of pages per file: an ImageJ hyperstack with both `frames` and `slices` above 1 in one file,
  channels, RGB, OME-TIFF, compressed or tiled pages, and files whose first IFD lies behind the pixels are
  refused with the reason.
- With `pages: z` every file has the same number of pages; with `pages: t` they may differ.
- All files share a page size and dtype.
- Zip members packed with a method other than Deflate or Stored (Deflate64, zstd) are refused by name.
- A zip in a zip is not read.

## Tested on

`zenodo-8024696-xlfm-zebrafish-2d-3d` (`Datasets.zip`, 32.8 GB, every member deflated), fish `GCaMP6s_Tg_1`:

- `SLNet_preprocessed/XLFM_stack/XLFM_stack_*.tif` with `pages: z`: 30 tifffile volumes (description shape
  `[1, 100, 600, 600]`) as `tzyx` (30, 100, 600, 600) float32. **The 30 time points are not consecutive**: the
  files are numbered 0, 50, 100, ..., 450 (every 50th frame of the training range) and 500 to 519 without a
  gap, so frames 0 to 9 of the array are 50 frames apart and frames 10 to 29 follow each other. By the
  dataset's readme `XLFM_stack_nnn.tif` is the 3D reconstruction of frame `nnn` of the same fish's
  `XLFM_image_stack.tif`; the snippet reads the number for the order only and pairs nothing.
- `SLNet_preprocessed/XLFM_image/XLFM_image_stack.tif` with `pages: t`: one big-endian ImageJ stack of 5.6 GB
  with a single IFD (`images=600 slices=600`), as `tyx` (600, 2160, 2160) uint16. The header calls the pages
  slices; the readme and the record call them 600 images in time, hence the param.

The other two fish (`GCaMP6s_NLS_1`, `GCaMP7f_Tg_1`) and the `raw/XLFM_image/XLFM_image_stack.tif` stacks are
bound the same way, one array per file or per folder of volumes.
