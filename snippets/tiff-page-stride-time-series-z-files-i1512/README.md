# tiff-page-stride-time-series-z-files-i1512

Reads **a time series** that is kept as one multi-page TIFF (or BigTIFF) per z plane, and per channel: every file
is the time series of one plane and its pages are the frames. The array has a `t` axis that holds every page:

- one url: `tyx`;
- several urls, the planes of one volume: `tzyx` (`params.z_after`), `tcyx` (`params.c_after`) or `tczyx` (both).

The urls are plain urls, one per file, no glob. It finds a page **without walking the IFD chain**, from the first
IFD alone, and reads only the rows a read asks for.

Why it exists: a plain multi-page TIFF has no table of its pages. Each IFD points at the next, and in these files
an IFD lies behind its page's pixels, so a reader that opens the URL with `io.open` and lets `tifffile` list the
pages asks for nearly every 1 MiB block of the file before it can read one. The files of
`zenodo-21912409-sdt4d-simulated-calcium-denoising` are 720,507,008 bytes with 1500 pages each, on zenodo.org,
which limits requests. `tiff-page-stride-timepoint-z-files-i894` reads the same layout but presents one page of
each file (`t: 0` gave `[1, 490, 490]`, one frame of 1500), which is not how a record with time is bound (SPEC
§2); this snippet replaces it. Opening an array here costs one block of the first file (1 MiB; two where the
first IFD lies in another block than the header), and a frame costs its rows.

## How a page is found

The pages of these files lie evenly: a page's pixels, then its IFD, then the next page's pixels. Of the **first
file** of the array (the lowest channel's lowest plane) `open_array` reads the header and the first IFD, one
block, and takes from them:

- **the page**: ImageWidth, ImageLength, BitsPerSample and SampleFormat, and StripOffsets: where the pixels of
  page 0 start (byte 8 in the tested files);
- **the stride**: the offset of the next IFD, which the first IFD names, minus its own (960,546 - 480,208 =
  480,338 bytes: 480,200 of pixels and 138 of IFD);
- **the number of pages**: the file's size from the first page's first byte on, divided by the stride
  ((720,507,008 - 8) / 480,338 = 1500). It must divide without a rest. That is the length of `t`.

Page `i` then starts at page 0's start + `i` x stride, and its IFD lies at the first IFD + `i` x stride. The
places are computed, so they are **checked for every page of every file, at the first read of it**: the read
takes the page's IFD along (in the same run of bytes when it lies within 1 MiB of the rows asked for, which it
does for any page of that size or less; as a second small read otherwise), and the IFD found at the computed
place must describe a page of the same width, height and type, with its pixels at the computed offset, and must
name the IFD one stride further as the next one (none, 0, for the last page). Later reads of that page take only
the rows asked for.

## Frames: their order, and which belongs to which

**Frame `i` is page `i` of the file**, 0-based: the order the file holds its pages in, which is the order they
were written. No name is sorted to get it, and nothing else in these files says a time (no ImageDescription, no
time stamps). Frame `i` of one file is therefore frame `i` of every other file with as many pages: of the other
planes of the same array, and of an array bound beside it (the noisy and the noise-free series of the tested
record, which its `alignment_notes` pair by depth). All files of one array must have the first file's size, so
they have the same number of frames.

That the pages are frames, and not z planes or channels, is what choosing this snippet states; the binding's
reason says where it comes from (the record's axes, `1500frames` in a name).

## Which file is which plane: `z_after` and `c_after`

One url needs no param: the array is `tyx`. Several urls are told apart by a number in each file name, and the
binding says which number by the text that stands right before it:

- **`z_after`** (str): the text right before the **z plane number**. `depth` for
  `clean_depth160um_scale0.80_1500frames_preprocessed.tif` (plane number 160), `slice` for `..._slice007.tif`.
  The array then has a `z` axis: the files in the order of that number, as a number (95 before 100), whatever
  order the urls come in; z 0 is the lowest. With one url and `z_after` the array is `tzyx` with one plane.
- **`c_after`** (str): the text right before the **channel number** (`ch` for `ch1_...tif`), for files that are
  the planes of several channels. The array then has a `c` axis, the channels in the order of their numbers,
  each with the same planes.

The text must stand right before digits at **exactly one place** of every file name, and the digits from there
on are the number. `a` stands before a number twice in `..._sigma040_a500.00_b1600.tif` and is refused; `_a` is
the one place. The name is taken as the url writes it (percent escapes are not decoded), and everything else in
it is ignored, so the names may differ in other numbers: the noisy files of the tested record each carry their
own SNR (`_-3.11dB_`).

**How they are chosen**: from the file names in the binding's own urls and from what the record says the files
are (which number is the depth, which the channel). No tool has to look at a file. When several urls come
without either param, or a param fits no place or several, `open_array` fails before it asks the host anything
and lists every number the names hold with the text before it:

```
3 urls and neither params.z_after nor params.c_after: ... The file names hold these numbers, each after the text
given with it (a param is that text or the end of it, 'depth' for 'noisy_depth'): 'clean_depth': 155..165 by 5;
'um_scale': 0; '.': 80; '_': 1500
```

The number that differs between the files and counts planes is the one to name. Also refused, with the numbers
found: a url listed twice, two files with the same plane (of one channel), channels with different planes, and
**plane numbers that are not evenly spaced** (100, 105, 110, 120): a volume with a plane left out is not on an
even z grid. Any even step is taken (the tested depths are 5 apart).

## What the array is

- **Axes and shape**: `t`, then `c` and `z` where their param is set, then `y`, `x`: pages, (channels,)
  (planes,) ImageLength, ImageWidth. **dtype and values** as stored (8, 16, 32 or 64 bit integers, 32 or 64 bit
  floats; either byte order, returned in the native one). Nothing is converted.
- **`read`** takes `t` as an index, one frame a read (a slice of `t` is read frame by frame as well). Along z
  and c it takes an index or a slice, with a step; a box several planes deep is one page of each file under it,
  and what it needs of those files is asked for in one call (`io.read_many`, four requests at a time; a read at
  a time on a harness without it).
- **`access`** is `plane`. A read takes only the rows of the page that it covers, by range; `io` reads in 1 MiB
  blocks, so a 490 x 490 int16 page (480,200 bytes) costs one or two blocks whatever part of it is asked for.
- **`voxel_size_nm`** is `None`. The tested files have no resolution tags and none are read; a z spacing is in
  no TIFF tag (the tested names give the depth of each file in um, 5 apart, and no lateral pixel size). A
  binding that knows a voxel size states it outside this snippet.
- `array.planes` and `array.channels` are the numbers taken from the names, in the order of z and c.

## Requests

zenodo.org limits requests, so the snippet makes few. `open_array` opens **only the first file**: one HEAD (its
size) and one range request (header and first IFD, one block). Every other file is opened when a page of it
is first read: one HEAD and one range request for the rows with the page's IFD. Opening a volume of 41 files
costs 2 requests, not 82. A frame of a 490 x 490 file is one request of one or two blocks.

What follows from that:

- **The other files are read as laid out like the first.** A file is not asked for its own header. Its size must
  equal the first file's, and the IFD at the computed place of each page read must agree as above, which also
  holds the page's width, height, type and byte order to the first file's. A file that differs is refused **at
  its first read**, not at open, with what was found: the shape `open_array` reports is the first file's pages
  and the count of urls.
- A url that does not exist is likewise found at its first read.

## What it refuses, with what the file has in the message

- a file that is not a TIFF or BigTIFF, or one that cannot be read by range (a deflated zip member);
- pages it cannot read by range: compressed (Compression other than 1), tiled, in more than one strip, with
  more than one sample per pixel, or of a type other than the above;
- **a file whose pages are not evenly spaced**: the next IFD nearer than the first page and its IFD are long
  (as `tifffile` writes a stack: all pixels, then the IFDs), a size that is not a whole number of strides, or an
  IFD at the computed place that is none, describes another page, or names another next IFD. The message gives
  the first page's offset, the two IFD offsets and the file's size, and says that the file needs a snippet that
  walks the IFD chain;
- urls whose names give no volume, as above.

## Limits

- The check is of each page read, and of the file's size. A page that is never read is never looked at: a file
  that is uneven somewhere is refused when a page from there on is read, or at open where its size is off.
- Only the first file's header is read; see Requests.
- Whole numbers only for planes and channels (`depth160`, not `z1.5`); no labels drawn from anything, no voxel
  size, no zip members that are deflated, no globs (zenodo.org's `/files/` has no directory index).
- ImageDescription, ImageJ and OME metadata are not read. A file that says by them that its pages are z planes
  or channels is read as frames all the same: that the pages are frames is the binding's statement, with its
  reason.

## For bindings of tiff-page-stride-timepoint-z-files-i894

This snippet reads the files that one reads, with the same page arithmetic and checks, and presents the series
instead of one page of it. That one took the last run of digits of a name as the plane and the rest of the name
as the channel; here the binding names both. Its tested binding (`zenodo-24297361-sdt4d-immune-cells-two-photon`,
26 urls `ch{1,2}_..._slice{001..013}.tif`, three raws at `t` 999, 0 and 1997) becomes one raw of the same 26 urls
with `z_after: slice`, `c_after: ch` and no `t`: `tczyx` (1998, 2, 13, 512, 512) int16. (`slices13` earlier in
those names is no match for `slice`: an `s` stands between the text and the digits.)

## Tested on

`zenodo-21912409-sdt4d-simulated-calcium-denoising` (Zenodo 21912409 noise-free, 21960236 noisy): the depth-160
pair the record names, two plain little-endian TIFFs of 720,507,008 bytes, each 1500 uncompressed one-strip
490 x 490 int16 pages; bound as two raws `tyx` (1500, 490, 490).

- `harness smoke`: ok, both shapes `[1500, 490, 490]`, no warnings, 2 MiB fetched. `harness crop --n 4`: 4 crops,
  5 MiB.
- Frames 0 to 15 read through the snippet have minimum -197 and maximum 8988 (noisy) and 0 and 6548 (noise-free):
  the record's `value_range`, which its probe measured on the same 16 frames.
- At frames 0, 400, 749, 1100 and 1499 the noisy frame correlates with the noise-free frame of the same index
  more than with any of the other four (0.275 to 0.300 against 0.260 to 0.289; the noise is strong, and the
  field of view is the same in every frame), and frame 1499's IFD names no next: the last page.
- Several files, not in the example (the record lists one url per array): the noise-free files of depths 165,
  155 and 160, given in that order with `z_after: depth`, open as `tzyx` (1500, 3, 490, 490) with planes 155,
  160, 165; a box of frame 749 three planes deep has the depth-160 file's pixels at z 1, and neighbouring
  planes are alike (correlation 0.87 and 0.89, 0.74 across two).
- The 26 BigTIFFs of `zenodo-24297361-sdt4d-immune-cells-two-photon` (1,047,998,968 bytes, 1998 pages of
  512 x 512 int16, stride 524,524) with `z_after: slice`, `c_after: ch` open as `tczyx` (1998, 2, 13, 512, 512);
  frames 0 and 999 of channel 0, plane 0 have minimum -1003 and maximum 13103 together, the values
  `tiff-page-stride-timepoint-z-files-i894` and that record's probe found on the same two pages.
