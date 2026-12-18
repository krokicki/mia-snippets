# tiff-pages-staged-frame-i853

Reads **one frame** of a multi-page TIFF movie from a plain URL (or a zip member, `<zip url>::<member>`). The
file is **staged whole with `io.fetch`** and read from the local copy with `tifffile`. Every page of the file is
one frame, in file order; `params.t` chooses the page presented. Exactly one URL per array, no glob.

Why it exists: a plain multi-page TIFF has no table of its pages. Each IFD points at the next and they lie
between the pages' data, so a reader that opens the URL with `io.open` walks the chain by range requests before
it knows how many pages there are: one request for nearly every 1 MiB block of the file. The files of
`zenodo-21960236-sdt4d-simulated-two-photon-denoising` are 720,507,008 bytes with 1500 such pages each, and
zenodo.org answers most range requests of a job with 429: `tiff-zip-member-timepoint` (`axes: tyx`, `t`) did not
open one file in 40 minutes. `tiff-pages-staged-i383` stages such a file whole and opens it in minutes, but it
presents the pages as z planes (`zyx`), which a movie's frames are not. This snippet stages the file the same way
and presents one page as one frame.

- **Frames are pages.** The number of frames is the number of pages the file has, counted on disk, never what a
  description or a file name states. `tifffile`'s series is not used.
- **Axes.** An `Array` has no time axis, so the array is the page's own axes: `yx` for one sample per pixel,
  `yxc` for pages with samples (RGB), `cyx` when the samples are stored in separate planes. There is no `axes`
  override.
- **dtype and values** as stored, in the native byte order; nothing is converted.
- **What it refuses, at open, with what the file has in the message:**
  - pages that differ in shape or dtype (a pyramid, a thumbnail page): the message lists each shape with its
    page count and first page;
  - a file that itself says its pages are something other than frames: an ImageJ stack with `channels` or
    `slices` above 1, an OME-TIFF with several images, z planes or channels, an ImageJ stack kept behind one IFD
    (over 4 GB), a `tifffile` shape description that gives the pages more than one axis or names their axis
    something other than T, I or Q. `tiff-pages-staged-i383` reads pages that are z planes,
    `tiff-zip-member-timepoint` a file with several of channels, z and time.

  A file that says nothing (the Zenodo files: empty description, no software tag) or that says frames (ImageJ
  `frames`, OME `SizeT`, a `tifffile` shape `[t, y, x]`) is read.
- **Reads.** Only page `t` is touched. Of an uncompressed page stored in one run (the Zenodo files: one strip of
  490 rows), only the rows a read asks for are read from the staged file; columns are cut after. A compressed or
  tiled page, or one with samples in separate planes, is decoded whole by `tifffile` and then cut.
- **Access** is always `file`: the whole file is in the dataset cache after `open_array`, and a later open of the
  same file (another `t`, another job that shares the cache) fetches nothing.
- **Voxel size.** `y` and `x` from OME `PhysicalSize{X,Y}` (with units), or from a real ImageJ header's `unit` +
  `X/YResolution`. Otherwise `None`: the Zenodo files have no resolution tags at all. The frame interval is not
  read (an `Array` has no time axis).
- **429 answers** are the harness transport's to retry, and it does (SPEC §0: a wait the server names is waited,
  a 429 that names none backs off): the snippet makes one `io.fetch` call and adds no retry of its own. Staging
  whole is what makes that workable here: 86 requests of 8 MiB per file, four at a time, instead of about 690
  one after another.

## Params

- `t` (int): the 0-based page of the file that is the frame to present.
  - More than one page: **required**. Without it open raises, with the page count and the range, e.g.
    `the file has 1500 page(s), page 0 (490, 490) 'YX' int16: every page is one frame and an Array has no time
    axis; set params.t, the 0-based frame to present (0..1499, with a reason in the binding)`. A `t` outside the
    range raises with the same count and range; a `t` that is not an integer raises.
  - One page: may be left out (or `0`).

  How to choose it: nothing has to be known before a binding is written. Bind the file without `t` (or with
  `t: 0`) and run `harness smoke`: the error (or the opened shape) says how many pages there are, and the binding
  then spreads its frames over `0..n-1`. A file paired with another (a restoration target, a label) gets the same
  `t` as the array it goes with; the snippet opens one array and cannot check that. Give the reason for the
  chosen frames in the binding.

## When to bind it

A multi-page TIFF that is a time series (the record says `tyx`), that says nothing about its pages or says they
are frames, and that a range reader cannot open in usable time: many pages, each behind its own IFD, on a host
that limits or drops requests. Whether the pages of a plain file are frames (this snippet) or z planes
(`tiff-pages-staged-i383`) is the binding's statement, from the record: the file does not say. A movie with an
ImageJ or OME header on a host that serves ranges is better read by `tiff-zip-member-timepoint` or
`tiff-movie-frame-track-table-i739`, which fetch only the pages they read.

## Known limits

- The whole file is fetched in `open_array`, before the page count is known, against the job's byte cap: one frame
  of a 720 MB movie costs 720 MB the first time. A binding of the two tested files costs 1.44 GB.
- It cannot make a host answer. Each 8 MiB piece waits on 429s for at most 900 s in all (the harness's limit);
  a piece that is refused longer fails the open, and a rerun in the same workspace keeps the file that arrived.
- One frame per bound array. To crop several frames, list the file several times in `raw`, each with its own
  `t`, as the example does; each bound array opens the staged file again and walks its IFDs (0.3 s for 1500
  pages, local).
- Files are matched to each other by page index only.
- Pages are frames or the file is refused: no channel, z, series or pyramid-level selection, no `axes` override,
  no dtype conversion.
- A compressed or tiled page is decoded whole for any region of it.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/zenodo-21960236-sdt4d-simulated-two-photon-denoising.yaml`: simulated two-photon calcium imaging
(NAOMi) for SDT-4D, two Zenodo records of 41 files each, one file per imaging depth: a noisy recording
(`zenodo.org/records/21960236`) and its noise-free ground truth (`zenodo.org/records/21912409`). The binding
takes the depth 270 µm pair the record names and binds frames `t` 0, 750 and 1499 (first, middle, last of 1500)
of each: raws 0-2 the noisy file, raws 3-5 the clean one, raw `i` and raw `i + 3` being the same frame. The clean
file is a raw too, not a label: an int16 intensity target, not a segmentation.

What the two files are, read from the staged copies (the clean file's header had not been read before; its shape
and dtype were assumed from its size):

| file | bytes | pages | page | stored | says about itself |
|---|---|---|---|---|---|
| `noisy_depth270um_..._b1600.tif` | 720,507,008 | 1500 | (490, 490) int16 | little-endian classic TIFF, uncompressed, one strip of 490 rows per page, each page's IFD after its data | description `''`, no software tag, no resolution tags, not ImageJ / OME / shaped |
| `clean_depth270um_..._preprocessed.tif` | 720,507,008 | 1500 | (490, 490) int16 | the same, with the same page and IFD offsets | the same |

`harness smoke` on this binding, from zenodo.org through the job's proxy:

```
{"ok": true, "shapes": {"raw": [[490, 490], [490, 490], [490, 490], [490, 490], [490, 490], [490, 490]],
 "labels": []}, "warnings": [], "errors": [], "bytes_fetched": 0}
```

That was the second run, with both files already in the workspace's cache (16 s). The first run staged them:
`bytes_fetched` 1,441,014,016 in about 7 minutes, 172 pieces of 8 MiB (86 per file) answered 206 and 403
requests answered 429, every one of them recovered by the harness (654 s of waits the server named, over four
connections; none final). It opened all six arrays (the shapes above) and then failed its patch read with a
`TypeError` of this snippet's (this `tifffile`'s `is_contiguous` is a bool, not an offset pair), which was
fixed before the second run; nothing was fetched again.

Checked on the staged files through this snippet:

- each of the six arrays is `yx (490, 490)` int16, `voxel_size_nm` None, `access` file; opening one takes 0.3 s;
- frames 0, 1, 2, 749-751, 1498, 1499 and 30 more drawn at random of each file, whole, as four 256x256 patches
  each and as a stepped, reversed sub-read, equal what `tifffile` decodes from the same page;
- without `t`, with `t: 1500`, `t: -1` and `t: '0'` open raises the errors quoted under Params, for both files;
- values (min / p1 / p50 / p99 / max): noisy `t` 0: -181 / -87 / 29 / 1478 / 4521, `t` 750: -176 / -84 / 41 /
  1517 / 4973, `t` 1499: -159 / -85 / 40 / 1518 / 3544; clean `t` 0: 1 / 67 / 199 / 535 / 1681, `t` 750: 7 / 87 /
  249 / 669 / 1635, `t` 1499: 7 / 87 / 247 / 647 / 1776. Frame means agree between the files (217.6 and 218.5 at
  `t` 0, 271.0 and 271.8 at 750, 270.3 and 269.5 at 1499);
- pairing by page index: over frames 700-763 and 1400-1463, with each pixel's mean over the run removed, noisy
  frame `t` correlates with clean frame `t + k` 0.065 and 0.063 at `k = 0`, 0.032 to 0.036 at `k = ±1`, 0.008 to
  0.009 at `±2` and at most 0.002 at `±3` (the noise is strong: about -2 dB by the file name); of 26 frames
  spread over the recording (every 60th and the last) each noisy frame's best clean frame is its own. Clean
  frames 0, 750 and 1499 correlate 0.96 to 0.97 with each other (a field of view that barely changes), so the
  three bound frames differ in the cells that are active, not in what is where.

`harness crop --n 4` wrote 3 crops (the harness's count for six 490x490 arrays), none rejected for content, and
`harness verify` passed all 3 with a licence added to the record copy; with the issue's Record block as it is,
which carries no `license`, its only error is `crop.json has no licence`. A crop of the clean file shows ring
shaped cell bodies on a dark neuropil, a crop of the noisy file is dominated by noise, as it should be.

Checked against files written by `tifffile` over the harness's local range server (through the loader and the
real `IO`): every bound frame of a plain multi-page int16 file, little- and big-endian, against the source data
for whole frames, patches, single rows and pixels, stepped, reversed and empty slices; that a 10-row read of an
uncompressed page reads exactly those rows' bytes and decodes no page; a file of one page with and without `t`;
LZW, deflate with predictor, multi-strip and tiled pages; uint8, uint16, int32 and float32; RGB pages as `yxc`
and planar ones as `cyx`; ImageJ `TYX`, OME `TYX` (with voxel sizes) and shaped files read, ImageJ `ZYX` / `CYX`
/ `TZYX`, OME `ZYX` / `CYX`, a shaped `[2, 3, y, x]` and a shaped `ZYX` refused; mixed page shapes refused with
their list; a stored and a deflated zip member; a file fetched whole once for four opens (three 8 MiB requests);
and 429 answers to pieces retried by the transport with the file arriving complete.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
