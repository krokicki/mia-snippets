# tiff-zip-member-movie-or-page-lazy-i1549

Reads **one single-channel TIFF that is a member of a zip**, deflated or stored, without staging it, and
presents it **as the binding says what its pages are, never by the header alone**:

| binding | array | for |
| --- | --- | --- |
| `pages: t` | `tyx (pages, ny, nx)`, frame `i` = page `i` | a time-lapse: one file that holds every frame |
| `page: k` | `yx (ny, nx)`, page `k` (0-based) | a stack whose pages are not time: repeated acquisitions of one fixed field of view |
| no param, file of one page | `yx (ny, nx)` | a single image |
| no param, file of several pages | error with the header, the page count and both choices | |

Written for `zenodo-22877255-resolft-denoising-upsampling` (DeepL-RESOLFT), whose zips keep two kinds of
multi-page file under **the same header** (`ImageJ images=N frames=N`, tifffile axes `TYX`):

- `*_live_tl_*.zip::<subset>/preprocess/recon/{train,val,test}/cNN_tNN.tif`: live time-lapses, one file per
  time-lapse holding every frame (31 to 50 frames of 1200 x 1200 float32). These are time: `pages: t`.
- `*_fixed_multi_snr.zip::<subset>/preprocess/recon/inp_mltpl_snr/*/cNN.tif`: 5 acquisitions of one fixed
  field of view "spanning multiple SNR levels" (the subset's readme). The sample is fixed and the pages differ in
  signal level, not in time: each is an image of its own, `page: k`.

The same zips hold single planes (`gt_avg`, `gt_snr0`, `inp_single`, the `gag_live_*_eval` scans; tifffile
description `{"shape": [1200, 1200]}`), read with no param.

The readers that take the axes from the header (`tiff-movie-zip-member-i1275`,
`tiff-imagej-movie-zip-member-dtype-i1294`) open both kinds as `tyx`; those that take every multi-page file as
a stack (`tiff-multipage-zip-glob-lazy-i1142`, `tiff-timelapse-nested-zip-glob-i887`) open both as `zyx`. Here
the header decides nothing, so a binding cannot turn the multi-SNR stacks into time, or the time-lapses into
depth, by leaving a param out.

## Binding

- One url per array: `<zip url>::<member>`, the member named in full. No glob: every file is an array of its
  own (each time-lapse is its own series with its own length).
- A member the zip does not hold raises with what it does hold: its TIFF files by name pattern, every number
  written as `#` (`'gag_live_tl_lowON/preprocess/recon/train/c#_t#.tif' (6 files, ...)`), each with its file
  count, uncompressed sizes and one name in full. The member to bind is read off that list and the record's
  `path_pattern`s.

### `pages`

`t` is its only value: every page of the TIFF is a frame of one time-lapse, in the order the frames were taken;
the array is `tyx`.

- **Needed for every time-lapse**, also where the ImageJ header says `frames=N`. This snippet does not take
  time from the header, because this record's pipeline writes the same header for stacks that are not time.
- **How it is chosen**: from the record's documents, never from a tool. The record's dimensionality is `2D+t`
  and the array is described as a time-lapse (here: `technical.arrays` "Live RESOLFT time-lapses", the subset
  readmes' "Fully sampled RESOLFT timelapses", folders named `*_live_tl_*`, file names `cNN_tNN` giving the
  frame count).
- Give the reason in the binding.

### `page`

The 0-based index of one page, presented as a `yx` plane.

- **For a multi-page file whose pages are neither time nor depth**: repeated acquisitions of one fixed field
  of view, each an image of its own on the same grid (here `inp_mltpl_snr`: 5 acquisitions at several
  signal-to-noise levels of a fixed cell).
- **How it is chosen**: the record's documents say that the pages are not a time course (here the subset
  readme and the record's `alignment_notes`), and the pages are numbered in file order, 0 to pages - 1. A file
  is bound once for each page that is wanted, as raws of their own; they share the grid of the single planes
  with the same sample id (`gt_avg/val/c16.tif` beside `inp_mltpl_snr/val/c16.tif`).
- Out of range, or not a whole number, raises with the range, the page size and the dtype.
- Not needed for a file of one page. Not together with `pages`.
- Give the reason in the binding.

A file of several pages with neither param raises:

> neither params.pages nor params.page is set, and the file has 5 pages. ...::vim_fixed_multi_snr/preprocess/recon/inp_mltpl_snr/val/c16.tif:
> 5 pages of 1200 x 1200 (y, x) float32, ImageJ images=5 frames=5. The header calls its pages frames, and this
> snippet does not take what the pages are from the header: the binding says it, from the record's documents.
> Set pages: t (... tyx [5, 1200, 1200], frame i being page i) or page: k, k being 0 to 4 (that one page as a yx
> plane [1200, 1200], ...)

No param needs `harness describe`: the error above gives the page count, page size, dtype and what the header
says, and the choice between the two params is made from the record.

## The arrays

- **`pages: t`**: `tyx (T, ny, nx)`. **Frame order**: frame `i` is page `i` of the file, the order the pages
  lie in it (the ImageJ frames axis). There is one file per time-lapse, so no order is taken from names; the
  `tNN` of a name is the frame count.
- **`page: k`** and single images: `yx (ny, nx)`.
- `dtype` is the file's own, in native byte order (float32 stays float32, negatives included: these are
  reconstructed RESOLFT images). No value is changed. A float image is a raw: a stage writes no float label, so
  the denoising targets (`gt_avg`, `gt_snr0`) are bound as raws, not as labels.
- `access`: `plane` for a deflated member (a read costs the way to its page), `chunk` for a stored one (the
  rows a box covers, by range).
- `voxel_size_nm` is `None`: these files state none (resolution tags 1/1, unit none; no ImageJ spacing), and
  ImageJ's calibration is not read. The subsets' readmes give the pixel size (30 nm for the two sampled here).

## What files it reads

Single-channel TIFFs (classic or BigTIFF, any integer or float dtype, either byte order) whose pages are
uncompressed and follow each other from the first strip: what tifffile writes for a stack (the first IFD, the
pixels, then the other IFDs) and ImageJ stacks, including those over 4 GB that have one IFD and count their
images in the description. The layout is checked from the first IFD and the member's size in the zip's
directory, not assumed; a file laid out otherwise is refused with the offsets found, as are compressed or tiled
pages, RGB, several channels, hyperstacks with planes and frames, OME-TIFF, and a first IFD behind the pixels.
Zip members may be deflated or stored; other methods (Deflate64, zstd) are refused by name.

## What a read costs

- **Opening** reads the zip's directory and the first block (1 MiB) of the member's deflate stream, whatever
  the zip's size (16 GB here).
- **A read** inflates the member from the nearest kept inflater state before the rows it wants, up to those
  rows, and fetches only the packed bytes that takes, in long ranges (8 MiB requests, four side by side). A
  state is kept every 8 MiB of inflated data (or 1/256 of the member, if that is more). So:
  - the first read of page `k` costs the member's packed bytes from its beginning (or from as far as an earlier
    read came) up to page `k`: page 0 a block or two, the last page the whole member;
  - a page before one already read costs no further bytes and inflates at most one step.
- Neither the packed nor the inflated member is held whole, in memory or on disk.
- A read that ends on the last row of the last page goes on to the member's end and checks its length and CRC
  against the zip's directory (when the member was inflated in order from its start).

## Limits

- One file per array: no glob, no series of several files, no channels, no z.
- **A frame deep in a deflated time-lapse costs the member up to it, once per job**: float32 images deflate
  little (the example's 178.6 MB are 165.2 MB packed), so a crop on the last frame costs the whole member
  against the job's byte cap. A deflate stream has no second entrance.
- The inflater states live in the opened array: a new job starts from the member's beginning again, with the
  packed bytes the job's cache already holds. A file bound once per page (`page: 0`, `page: 4`) is opened once
  per binding entry, each with its own inflater; the packed bytes are fetched once.
- A page read short of the member's end is not checked against the zip's CRC (only its deflate stream's own
  consistency and the TIFF's layout are).
- What the pages of a multi-page file are is the binding's word. The snippet cannot tell a time-lapse from a
  stack of repeated acquisitions and does not try.
- No voxel size.

## Tested on

`examples/zenodo-22877255-resolft-denoising-upsampling.yaml`, four raws: the live time-lapse
`gag_live_tl_lowON/preprocess/recon/val/c00_t31.tif` (`pages: t`), pages 0 and 4 of the fixed multi-SNR stack
`vim_fixed_multi_snr/preprocess/recon/inp_mltpl_snr/val/c16.tif` (`page`), and the single plane
`vim_fixed_multi_snr/preprocess/recon/gt_avg/val/c16.tif` (no param). All four members are deflated.

- `harness smoke`: ok, no warnings; raw shapes `[31, 1200, 1200]`, `[1200, 1200]`, `[1200, 1200]`,
  `[1200, 1200]`; 7.2 MB fetched (the two zips' directories and the first block of each member).
- **Pixels.** Each member was also taken whole with Python's `zipfile` (which checks its CRC) and decoded with
  `tifffile` (series axes `TYX` (31, 1200, 1200), `TYX` (5, 1200, 1200), `YX` (1200, 1200)). All 31 frames of
  the time-lapse, read whole through the snippet in reverse order after boxes of frames 0, 12 and 30, equal
  that decode; so do the 5 pages of the multi-SNR stack, whole and as boxes, and the planes of `gt_avg`,
  `gt_snr0` and `inp_single` of sample c16.
- **Cost.** Opening the time-lapse: 2.0 MB. A 256 x 256 box of frame 0: 1.0 MB more. A box of frame 12:
  70.2 MB in all (12.5/31 of the member's 165.2 MB packed). The whole of frame 30: 166.7 MB in all, the member
  to its end, where its length and CRC agreed with the zip's directory. Frame 3 after that: no bytes.
- **Frame order.** The mean of the time-lapse's frames falls step by step from 2.48 on frame 0 to -3.62 on
  frame 30, never rising: the pages lie in the order of a slow drift in signal, as frames taken one after the
  other do. That fits page order being acquisition order; it is a look at one file, not a proof.
- **The multi-SNR stack is not bound as time for a reason the data shows too.** Its pages fall in mean (11.2,
  8.1, 5.4, 3.2, 1.7) and standard deviation (67.9, 59.5, 52.2, 46.9, 42.9) from page 0 to page 4: the signal
  level drops from acquisition to acquisition, which is what the readme says the stack is for. Page 0 equals
  `gt_snr0/val/c16.tif` pixel for pixel, so the example does not bind `gt_snr0` beside it. `gt_avg` is not the
  mean of the stack's first 3 pages (it differs by up to 166): the readme's "first 3 high-SNR acquisitions" are
  not three pages of this file.
- `harness crop --n 4`: four 256 x 256 crops, all placed on frame 1 of the time-lapse (raw 0), 17.7 MB
  fetched, no warnings; the one looked at shows bright puncta on noise, as a low-ON frame of Gag assemblies
  should. `harness verify` reports one error for each crop, `crop.json has no licence`: the record block the
  test ran with carries no `license`, which is the record's matter and not this reader's. No crop fell on the
  three `yx` raws in that run; they were read through smoke and the pixel comparison above.
- Zenodo answered most requests of these runs with 429 (its rate limit); the harness waited them out, so the
  times of the runs say nothing about the reader.
- The other subsets (`vim_live_tl_highON`, `mito_live_tl_*`, `gag_live_tl_highON`, `actin_fixed_multi_snr`,
  the `gag_live_*_eval` scans) were not opened here; by the record they come from the same preprocessing and
  are bound the same way: `pages: t` for `cNN_tNN.tif`, `page: k` for `inp_mltpl_snr`, no param for the
  single planes. A file there that is laid out otherwise is refused at open with what was found.
- A synthetic zip served over the harness's range server, deflated and stored: an ImageJ `frames=40` float32
  movie read frame by frame, in boxes, forwards and backwards against the array it was written from; `page`
  on an ImageJ `frames=5` stack and on a tifffile shaped stack; `pages: t` over an ImageJ `slices=N` header
  and a shaped description; a single plane with and without params; a big-endian file; an 86 MB movie whose
  open and first frame cost under 4 MiB and whose frame 30 of 60 cost under 0.62 of the member; a member with
  a flipped byte, caught at its last page; and the errors for a multi-page file without params, both params,
  a wrong value of either, a missing member (with the zip's name patterns), a glob, a member that is not a
  TIFF, LZW pages, RGB, a hyperstack, channels, a url without `::` and two urls.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
