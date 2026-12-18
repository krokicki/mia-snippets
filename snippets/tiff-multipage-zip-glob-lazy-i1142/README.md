# tiff-multipage-zip-glob-lazy-i1142

Reads **plain multi-page TIFF videos that are members of one zip**, one file or every file a glob matches, as one
`zyx` array of pages, without inflating a member that no read touches.

Written for `figshare-22193590-drosophila-heart-ocm` (figshare 22193590): one zip of 41.4 GB holds 213 sample
folders with four deflated TIFFs each, 2000 or 4000 frames of 600 x 128 or 128 x 128 uint8 (up to 307.9 MB a
file, 113.7 GB in all). `tiff-timelapse-nested-zip-glob-i887` reads these files correctly but opens every plain
TIFF through tifffile's series, which inflates each chosen member once at open: all of the zip for a glob over the
samples. This snippet opens the same glob for the zip's directory and one block of one file.

## Binding

- **URL.** One url, the zip that holds the TIFFs. The TIFFs are named by `params.member`, never in the url. (A
  zip inside a zip, `<outer zip url>::<inner zip member>`, is taken too: by range when it is stored, staged whole
  with `io.fetch` when it is deflated.)
- **`member`** (always needed). The full name of one TIFF in the zip, or an fnmatch glob over the zip's member
  names (`*` also crosses `/`): `*/*_resize_img.tiff`. A glob takes every matching file, sorted by name; macOS
  sidecars (`__MACOSX/`, `._*`) are never taken. Left out, or matching nothing, or matching a file not named
  `.tif`/`.tiff`, the error lists the zip's TIFF files by name pattern, every number written `#`, with their
  count, uncompressed sizes and an example (`'#_AD/#_AD_full_img.tiff': 104 files of 153,932,090 B, e.g.
  '000_AD/000_AD_full_img.tiff'`): the glob is read off that list.

There is no other param, and none needs `harness describe`. One array holds files of one page size and dtype
(here: one glob for the 600 x 128 videos, one for the 128 x 128 ones, and one each for their masks).

## The array

`zyx (N, ny, nx)`: the pages of the files end to end, files in name order, pages in file order. `N` is the sum of
the files' page counts; files of different lengths make one array.

- **z is the page axis**, whatever the pages are. For videos (one frame a page) z is time, and the last frame of a
  file is followed by the first frame of the next: a crop of one plane is one frame of one file, and depth along
  z is depth in time, not in the specimen. Say so in the binding's reasons.
- **Values and dtype** are the stored ones (any integer or float sample type, either byte order, returned native).
  A mask kept as 0 and 255 is returned as 0 and 255.
- **`voxel_size_nm`** is None: a plain TIFF states no pixel size (its resolution tags are a print size), and only
  one file's header is read at open.
- **`access`** is `plane`: what a read costs is the way to its plane, and any box of that plane costs the same.

Two raw globs paired with two label globs line up frame by frame when the files sort alike and have the same
lengths; the harness checks the total, and the per-sample sizes are in the zip directory (and in this snippet's
error list).

## What files it reads

Single-channel TIFFs (classic or BigTIFF) whose pages are uncompressed and follow each other from the first
strip, with the IFDs of the further pages behind the pixels: what `tifffile.imwrite` writes for a stack (the
files here, description `{"shape": [2000, 128, 128]}`), and ImageJ for a stack under 4 GB. Page `k` of such a file
is at `first strip + k * page bytes`, so a read takes the rows it is asked for.

Refused, each with what the file is: compressed pages, pages in several runs, RGB or several samples a pixel, an
IFD before each page, one IFD for many planes (an ImageJ stack over 4 GB), OME-TIFF (its plane order is in its
XML), ImageJ stacks of several channels, and a tifffile description with more than one axis before y and x.
`tiff-timelapse-nested-zip-glob-i887` reads most of these, at the price of a pass over each file at open.

## How it reads

- **Opening** reads the zip's directory (the last block of the zip) and the first IFD of the first file (the
  first block of its deflate stream): page size, dtype, where the first strip starts and where the second IFD
  is. Pages are counted from the first strip to the second IFD; what lies behind them, divided by the further
  pages, is the bytes one IFD takes (166 here). **Every other file's page count is what its uncompressed size in
  the zip directory makes it**, laid out alike; a size that is not a whole number of pages within 1 KiB (room for
  a longer description: 43 files here say `[2000, 128, 128, 1]` and are 16 B longer) is refused at open with the
  kinds of files the glob matches, which is also how a glob that mixes page sizes is caught. When the first file
  is a single page, the layout is taken from the first file of another size. 3 s and 2 MiB for the 213 videos of
  one glob here, 5.1 MB for the four arrays of the example.
- **A file is checked when a plane of it is first read**: its own first IFD must give the page size, dtype and
  page count it was taken for, else the read fails with both. Its own first-strip offset is used from then on.
- **A deflated member** can only be read from its start, so a read inflates the member it touches up to the rows
  it wants and no other member: the first read of frame `k` of a file costs the packed bytes before it (on
  average half the member: 15 to 30 MB for a 128 x 128 video here, 55 to 110 MB for a 600 x 128 one, about 1 MB
  for a mask). The stream is inflated in 1 MiB blocks and a copy of the inflater's state is kept every 8 MiB (or
  1/256 of the file), so later reads in that file, before or behind, cost at most one step and no network (`io`
  keeps the blocks). The streams of the 8 files read last stay open.
- **Long ranges.** The packed bytes a read needs are estimated from the member's own ratio and asked of the zip
  in one read of up to 32 MiB, which `io` fetches as 8 MiB range requests, four at a time; a stream read on and
  on asks an eighth of what is behind it ahead. On the example host, where every request is a redirect and the
  rate is limited, the last frame of a 307.9 MB video (219 MB packed) came in 7 s.
- **Integrity.** A read of a file's last page inflates on to the member's end (the IFDs, a few hundred KB) and
  checks the length and CRC of the zip directory; a deflate stream that breaks earlier fails where it breaks.
- **Stored members** are read by range at their offset, rows of a page a read.

## Limits

- One channel, one page size, dtype and layout per array; no voxel size.
- A frame deep in a deflated file costs the file up to it, once per job: a job that samples many files of the
  600 x 128 videos pays about 80 MB a file against its byte cap. Nothing a reader can do about it: a deflate
  stream has no second entrance.
- A file whose size fits the count but whose header says otherwise is found at its first read, not at open; the
  planes after it would be misplaced, so the read fails and the glob has to leave that file out.
- A file laid out as the model file with trailing bytes of exactly a page and an IFD would be counted a page too
  long; the check at its first read refuses it.

## Tested on

`examples/figshare-22193590-drosophila-heart-ocm.yaml`: the four globs over all 213 samples, `zyx (608000, 600,
128)` and `(608000, 128, 128)` with their masks; smoke in 6 s for 5.1 MB. Planes were compared with
`tifffile.imread` of the members fetched whole: `000_AD/000_AD_resize_img.tiff` (2000 frames; first, middle and
last frame, a box over the last 40, 25 random frames), then `104_EP/104_EP_resize_img.tiff`, the first
4000-frame file after it (z 208000 to 211999), its mask, `047_AD/047_AD_resize_img.tiff` (the longer header) and
`001_AD/001_AD_full_img.tiff`; the last frame of the 4000-frame `104_EP/104_EP_full_img.tiff` passed the CRC.
`harness crop --n 4` made its four crops in 20 s for 336 MB and 53 requests.
