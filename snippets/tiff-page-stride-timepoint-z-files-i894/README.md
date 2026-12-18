# tiff-page-stride-timepoint-z-files-i894

Reads **one time point of a volume** that is kept as one multi-page TIFF (or BigTIFF) per z plane, and per
channel: every file is the time series of one plane, its pages the time points. `params.t` chooses the page; that
page of every file is the volume, `zyx` for one channel and `czyx` for several. The urls are plain urls, one per
file, no glob.

It finds page `t` **without walking the IFD chain**, from the first IFD alone, and reads only that page.

Why it exists: a plain multi-page TIFF has no table of its pages. Each IFD points at the next, and in these files
an IFD lies behind its page's pixels, so a reader that opens the URL with `io.open` and lets `tifffile` list the
pages asks for nearly every 1 MiB block of the file before it can read one. The files of
`zenodo-24297361-sdt4d-immune-cells-two-photon` are 1,047,998,968 bytes with 1998 pages each, on zenodo.org, which
answers most requests of a job with 429 when it is busy: `tiff-zip-member-timepoint` (`axes: tyx`, `t: 999`) did
not open one file in 560 s, and the walk of `tiff-movie-frame-track-table-i739` broke off at page 110. Staging
such a file whole (`tiff-pages-staged-frame-i853`) is 1 GB for one page, 27 GB for a volume of both channels.
This snippet reads 3 MiB of the first file and at most 2 MiB of each further file it is asked a plane of.

## How a page is found

The pages of these files lie evenly: a page's pixels, then its IFD, then the next page's pixels. Of the **first
file** of the volume (the first channel's lowest plane) `open_array` reads the header and the first IFD, one
block, and takes from them:

- **the page**: ImageWidth, ImageLength, BitsPerSample and SampleFormat, and StripOffsets: where the pixels of
  page 0 start (byte 16 in the tested files);
- **the stride**: the offset of the next IFD, which the first IFD names, minus its own (1,048,828 - 524,304 =
  524,524 bytes: 524,288 of pixels and 236 of IFD);
- **the number of pages**: the file's size from the first page's first byte on, divided by the stride
  ((1,047,998,968 - 16) / 524,524 = 1998). It must divide without a rest.

Page `t` then starts at page 0's start + `t` x stride, and its IFD lies at the first IFD + `t` x stride. The
places are computed, so they are **checked on every file, at the first read of it**: the read takes the bytes
from the first row asked for through the page's IFD in one request (the IFD lies right behind the pixels, in a
block the page needs anyway), and the IFD found at the computed place must describe a page of the same width,
height and type, with its pixels at the computed offset, and must name the IFD one stride further as the next
one (none, 0, for the last page). Later reads of the file take only the rows asked for.

## Which file is which plane

The name of a file says it, by one rule: **the last run of digits of the file name (without its extension) is
the z plane number, and the rest of the name is the channel.** `ch1_..._gain0.6V-23_slice007.tif` is plane 7 of
the channel `ch1_..._gain0.6V-23_slice#`. The planes of a channel are in the order of their numbers (as numbers:
`slice2` before `slice10`), whatever order the urls come in, and z 0 is the lowest number. The channels are in
the order of their names (numbers in them by value: `ch2` before `ch10`), so channel 0 of the tested data is
`ch1`.

- One channel: `zyx`. Several: `czyx`. One url alone: `zyx` with one plane (its name needs no number).
- Every channel must have the same plane numbers, and the numbers must be consecutive: a volume with a plane left
  out is not on an even z grid. Both are refused with each channel's planes in the message.
- A file whose number is not its z plane (a name that ends in the channel's number, say) is not for this snippet.

## Params

- **`t`** (int): the 0-based page presented of every file. Required when the files have more than one page. Without it
  `open_array` raises and names the range (`0..1997` for the tested files); a `t` outside the range, or one that
  is not a whole number, raises and names it too. How it is chosen: any page is a sample of the series, so pick
  the time points to draw crops from and bind the volume once per `t` (the same urls, another `t`: files and
  blocks already read are not asked for again). No tool has to look at the file first: the error names the range,
  and it is also the file's size divided by the stride, as above. The reason in the binding says why the pages
  are time points (the record; these files never say so themselves).

## What the array is

- **Shape**: (channels,) planes, ImageLength, ImageWidth. **dtype and values** as stored (8, 16, 32 or 64 bit
  integers, 32 or 64 bit floats; either byte order, returned in the native one). Nothing is converted.
- **`access`** is `plane`. A read takes only the rows of the page that it covers, by range; `io` reads in 1 MiB
  blocks, so a 512 x 512 int16 page costs one or two blocks whatever part of it is asked for.
- **`voxel_size_nm`** is `None`. The tested files have no resolution tags and none are read; a z spacing is in
  no TIFF tag (the tested names say `dz2um`, and the record's 2 um comes from the paper). A binding that knows a
  voxel size states it outside this snippet.

## Requests

zenodo.org limits requests, so the snippet makes few. `open_array` opens **only the first file**: one HEAD (its
size) and one range request (header and first IFD). Every other file is opened when a plane of it is first read:
one HEAD and one range request for the page with its IFD. Opening the tested volume of 26 files costs 2 requests,
not 52, and several bindings of the same urls at other `t` share them.

What follows from that:

- **The other files are read as laid out like the first.** A file is not asked for its own header. Its size must
  equal the first file's, and the IFD at the computed place must agree as above, which also holds the page's
  width, height, type and byte order to the first file's. A file that differs is refused **at its first read**,
  not at open, with what was found: the shape `open_array` reports is the first file's page and the count of
  urls.
- A url that does not exist is likewise found at its first read.

## What it refuses, with what the file has in the message

- a file that is not a TIFF or BigTIFF, or one that cannot be read by range (a deflated zip member);
- pages it cannot read by range: compressed (Compression other than 1), tiled, in more than one strip, with
  more than one sample per pixel, or of a type other than the above;
- **a file whose pages are not evenly spaced**: the next IFD nearer than the first page and its IFD are long
  (as `tifffile` writes a stack: all pixels, then the IFDs), a size that is not a whole number of strides, or an
  IFD at the computed place that is none, describes another page, or names another next IFD. The message gives
  the first page's offset, the two IFD offsets and the file's size, and says that the file needs a snippet that
  walks the IFD chain (`tiff-zip-member-timepoint`) or stages the file (`tiff-pages-staged-frame-i853`);
- urls whose names give no volume: a url listed twice, two files with the same plane of one channel, a name
  without a number among several urls, channels with different planes, plane numbers with gaps.

## Limits

- The check is of page `t` of each file read, and of the file's size. Pages other than 0 and `t` are not looked
  at: a file that is uneven only between them is caught where its page `t` or its size is off, and a file uneven
  only after page `t` reads correctly.
- Only the first file's header is read; see Requests.
- No time axis, no labels, no voxel size, no zip members that are deflated, no globs.
- ImageDescription, ImageJ and OME metadata are not read. A file that says by them that its pages are z planes
  or channels is read as pages all the same: that the pages are time points is the binding's statement, with its
  reason.

## Tested on

`zenodo-24297361-sdt4d-immune-cells-two-photon` (Zenodo 24297361): 26 BigTIFFs, little-endian,
`ch{1,2}_highNA_zoom4_avg1_dz2um_slices13_energy8%_gain0.6V-23_slice{001..013}.tif`, each 1998 uncompressed
one-strip 512 x 512 int16 pages; bound as `czyx` (2, 13, 512, 512) at `t` 999, 0 and 1997. Pages 0 and 999 of
`ch1 ... slice001` read through the snippet have minimum -1003 and maximum 13103 together, the values the
record's probe found on the same two pages by walking the chain.
