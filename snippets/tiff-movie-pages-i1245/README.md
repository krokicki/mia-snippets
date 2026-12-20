# tiff-movie-pages-i1245

Reads a **multi-page TIFF movie as one array with a t axis**. Every page of the file is one frame, in page
order. One file per array: a plain URL or a zip member (`<zip url>::<member>`), classic TIFF or BigTIFF, either
byte order. No params. A glob url is taken when it matches exactly one file; when it matches several, the error
lists them, for the binding to name each as a raw of its own.

- **Axes** are `t` and then the page's own: `tyx` for one sample per pixel, `tyxc` for pages with samples (RGB),
  `tcyx` when the samples are stored in separate planes.
- **Shape**: the number of frames is the number of pages the file has, never what a description or a file name
  states.
- **dtype and values** as stored, in the native byte order; nothing is converted.
- **A read names one frame** (`t` is an index, SPEC §2) and returns the box of it that it asks for.

It supersedes `tiff-pages-staged-frame-i853`, which read the same files one frame per bound array (`params.t`,
array `yx`) from when an `Array` had no time axis, and always staged the file whole.

## The order of the frames

Frame `t` is page `t` of the file: the order of the IFD chain, which is the order the pages were written in. That
is the only order a plain TIFF has, and nothing is sorted. Where the file numbers its frames it is checked: a
ScanImage file gives each page a `frameNumbers = N` line in its ImageDescription, and the numbers must rise with
the pages or the open raises with the numbers it found. Where they count up by one (page k is first + k, as in
the tested file: 1..210) every frame read later is checked to carry exactly its number.

## How the file is read

A plain multi-page TIFF has no table of its pages: each IFD points at the next, and the IFDs lie between the
pages' data. Walking that chain by range costs a 1 MiB block per page, which for pages of 2 MiB is half the file
before anything is read. Recording software writes regular files, though, and this snippet uses that:

1. **Regular file, read by range** (`access: chunk`). Page 0 is uncompressed strips, and the IFDs are evenly
   spaced: the first three are read by following the chain, IFD 2 must point one spacing on, and the IFD that
   the spacing puts last in the file must be there, look like page 0 (same size, bits, sample format, strips)
   and end the chain. Page 0 may sit at any distance from page 1 (a file whose first page alone carries a
   description). That is four small reads, each one 1 MiB block of the harness's. Later, frame `t`'s IFD is read
   where the spacing puts it and checked before its pixels are used: it must link to where frame `t + 1` is
   expected (0 for the last), have page 0's layout and, in a ScanImage file, frame number first + t. A page that
   fails raises; no frame is ever taken from a guessed place unchecked. Of a frame only the rows a read covers
   are fetched (the strips' byte ranges, one request where they follow each other), then the columns are cut.
   Files of one to three pages are indexed by the chain itself.
2. **Any other file, staged whole** (`access: file`): compressed or tiled pages, samples in separate planes,
   IFDs that are not evenly spaced, a deflated zip member. `io.fetch` takes the file once (8 MiB pieces), the
   pages are counted on disk with `tifffile`, every page must have page 0's shape and dtype, ScanImage frame
   numbers must rise over all pages, and a read decodes its page whole and cuts it.

Which of the two applies is decided by the file, not by a param, and is the same in every job.

## What it refuses, at open, with what the file has in the message

Read from page 0 alone, before anything else is fetched:

- an **ImageJ** hyperstack with `channels` or `slices` above 1, and an ImageJ stack kept behind one IFD (over
  4 GB);
- an **OME-TIFF** with several images, `SizeZ` above 1, or `SizeC` above 1 that is not the page's samples;
- a **tifffile shape** description that gives the pages more than one axis or names their axis something other
  than T, I or Q;
- a **ScanImage** file whose header saved several channels (`SI.hChannels.channelSave = [1;2]`) or several
  slices per volume (`SI.hStackManager.actualNumSlices`, else `numSlices`): its pages take turns between
  channels and slices. Only these keys are read (those of the tested file, written by ScanImage 2022); a
  ScanImage file that has none of them is read as a plain file.

And from the pages: pages that differ in shape or dtype (a pyramid, a thumbnail page; the message lists each
kind with its page count and first page), ScanImage frame numbers that do not rise with the pages, more than one
file (the urls, or what a glob matches, are listed), a file that is not a TIFF.

A file that says nothing about its pages, or says frames (ImageJ `frames`, OME `SizeT`, a tifffile shape
`[t, y, x]`, ScanImage with one channel and one slice), is read. For a file that says nothing, that its pages
are frames and not z planes is the binding's statement, from the record.

## Voxel size

`y` and `x` in nm, from the first of: OME `PhysicalSizeY/X` with units; a real ImageJ header's `unit` with
`X/YResolution`; in a ScanImage file, `X/YResolution` with `ResolutionUnit` centimetre or inch, which ScanImage
writes from its field of view. Otherwise `None`: a plain TIFF's resolution tags describe print size. The frame
interval is not reported (an `Array` has no entry for time).

## Params

None. There is nothing to choose: one file, every page, page order. A binding that sets a param is refused by
the loader. What the file offers is in the opened array (`shape[0]` is the number of frames) and in the errors
above.

## When to bind it

A record with time (`2D+t`, axes `tyx`) whose file is a multi-page TIFF with one frame per page. Each file is a
movie of its own and is bound as a raw of its own.

## Known limits

- One file per array. A movie split over several files (ScanImage starts a new file every `logFramesPerFile`
  frames) is not joined: `urls` of several raise.
- Only t. A file with channels or z planes in its pages is refused, not unravelled; there is no `axes` override
  and no dtype conversion.
- A file that is not regular is fetched whole in `open_array`, against the job's byte cap, and a compressed or
  tiled page is decoded whole for any region of it.
- The regular index trusts the spacing between the four IFDs it reads at open; a page that is out of place is
  found when that frame is read (the read raises), not at open.
- ScanImage's frame numbers are checked to count by one only where the pages read at open (0, 1, 2 and the last)
  do; a file whose numbers rise in larger steps (averaged or dropped frames) is read in page order without the
  per-frame check.
- ScanImage headers that name their channels and slices by other keys than `SI.hChannels.channelSave` and
  `SI.hStackManager.actualNumSlices` / `numSlices` are not interpreted.
- `voxel_size_nm` units other than nm/µm/mm (OME, ImageJ) are treated as unknown.

## Example

`examples/figshare-27854442-cellpose3-two-photon-denoising.yaml`: the record's one file URL,
`denoise_00002_00001.tif` of the Cellpose3 two-photon deposit, bound whole as `tyx`.

What the file is (read through the harness's `io`; the whole file was also staged once, in a separate workspace,
to compare against):

| | |
|---|---|
| container | BigTIFF, little-endian, 440,923,956 bytes |
| pages | 210, each 1024 x 1024 int16, uncompressed, MINISBLACK, one strip of 2,097,152 bytes |
| layout | ScanImage header (2022.1.0, `TIFF_FORMAT_VERSION = 4`) in bytes 16..21,395; IFD 0 at 21,396; every IFD 2,099,536 bytes after the one before (IFD 376 bytes, ImageDescription padded to 2,001 bytes, then the strip); 21,396 + 210 x 2,099,536 is the file size |
| says about its pages | `SI.hChannels.channelSave = 1`, `SI.hStackManager.actualNumSlices = 1`, `numVolumes = 210`; on the pages `frameNumbers` 1..210 in page order, `acquisitionNumbers = 1` on all, `frameTimestamps_sec` 0 to 13.944 in steps of 0.06671 s |
| resolution | `X/YResolution` 1073741824/33973 per centimetre: 316.40 nm per pixel (`SI.hRoiManager.imagingFovUm` gives 324 µm over 1024 pixels, 316.41 nm) |

`harness smoke`, from ndownloader.figshare.com (which redirects to s3.us-east-1.amazonaws.com), in a fresh
workspace:

```
{"ok": true, "shapes": {"raw": [[210, 1024, 1024]], "labels": []}, "warnings": [], "errors": [],
 "bytes_fetched": 4194304}
```

4 MiB of 441 MB: the blocks that hold the header with IFD 0, IFD 1, IFD 2 and the last IFD; the patch lies in
the first of them. The command took 42 s; the open itself took 1.5 s when timed in a run of its own.

Checked on the real file through this snippet:

- the array is `tyx (210, 1024, 1024)` int16, `voxel_size_nm` `{y: 316.398, x: 316.398}`, `access` chunk;
- all 210 frames, each whole, as a 256x256 patch at a random place, as a stepped and reversed sub-read and as
  one pixel, equal what `tifffile` decodes from the same page of the staged copy;
- by range in a fresh workspace, a 256x256 patch of frames 0, 1, 104 and 209 equals the staged copy, each new
  frame costing 1 to 3 MiB (11.0 MB in all with the open);
- a read without `t`, with a slice for `t`, with `t` 210 or -1, or naming `z` raises and says why;
- `harness crop --n 4` wrote 4 crops (frames 141, 119, 187 and 40; 12,582,912 bytes fetched, 58 s), none
  rejected. `harness verify` passes 4 of 4 when the record copy carries a licence; with the issue's Record block
  as it is, which has no `license`, its only error is `crop.json has no licence`. The crops show ring-shaped
  cell bodies in shot noise, as a single frame of ribosome-tethered GCaMP should.

For a person, from the same look at the file:

- values are -1309 to 21603 (p1 -43, p50 8, p99 2226). The frames differ much in brightness: the mean is 3.2 at
  frame 0, climbs to 54 by frame 12, and swings between 3 and 820 over the movie. The order is not in doubt (the
  frame numbers and timestamps rise with the pages); this is what was recorded. The time averages of the first
  and the second half of the movie correlate 0.95: one field of view.
- the file states a frame rate of 14.99 Hz (`SI.hRoiManager.scanFrameRate`, and the timestamps agree); the
  record's notes say 30 Hz.
- this file is one acquisition at one stage position. The record names a URL for this one of the deposit's 7
  files only; the other six (about 300 and 1,000 frames each by their sizes, if they are spaced as this one)
  would each be a raw of their own with this snippet once their URLs are known.

Checked against files written by `tifffile`, over the harness's local range server, through the loader and the
real `IO` (23 tests): plain pages of int16 in classic and BigTIFF, little- and big-endian, read by range with at
most four blocks fetched at open and at most two for a 64-row read, against the source for whole frames,
patches, single rows and pixels, stepped, reversed and empty slices; a stack whose first page alone carries a
description; files of 1 to 5 pages; several strips per page; uint8, uint16, int32, float32 and float64; RGB
pages as `tyxc` and planar ones as `tcyx`; LZW, deflate with predictor and tiled pages staged whole and fetched
once for two opens; unevenly spaced IFDs staged, also where the spacing only changes late in the file; mixed
page shapes refused with their list; ImageJ `TYX` and OME `TYX` read with their voxel sizes, ImageJ `ZYX`,
`CYX` and `TZYX`, OME `ZYX` and `CYX`, a shaped `ZYX` and a shaped `[10, 4, y, x]` refused without staging;
ScanImage-like files with padded descriptions read by range with the resolution tags as voxel size, descending
frame numbers refused at open, a page whose number is out of place refused when it is read, numbers in steps of
three read, `channelSave = [1;2]`, `actualNumSlices = 5` and `numSlices = 3` refused, unpadded descriptions
staged with the order checked on every page; a stored zip member by range and a deflated one staged; a glob
that matches one member read; two urls, a glob that matches two members (both listed), a file that is not a
TIFF, and a param refused; `smoke` and `crop --n 4` of the harness on a 12-frame
movie.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
